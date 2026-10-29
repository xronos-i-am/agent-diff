"""Цель agent-diff — ссылка на MR, PR или коммит, номер, диапазон или ветка — как база и голова в git."""

import json
import re
import shutil
import subprocess
import sys

GIT = ["git", "-c", "core.quotepath=false"]

# Хвосты вроде /files, /diffs, ?…, #… после номера или хеша отбрасываются. Коммит внутри PR
# стоит раньше PR: ссылка …/pull/6/commits/<sha> ведёт на коммит, а не на весь PR
SHA = r"(?P<id>[0-9a-fA-F]{7,40})"
TAIL = r"(?:[/?#].*)?$"
LINKS = [
    ("commit", re.compile(rf"^https?://(?P<host>[^/]+)/(?P<path>[^/]+/[^/]+)/pull/\d+/commits/{SHA}{TAIL}")),
    ("commit", re.compile(rf"^https?://(?P<host>[^/]+)/(?P<path>[^/]+/[^/]+)/commit/{SHA}{TAIL}")),
    ("commit", re.compile(rf"^https?://(?P<host>[^/]+)/(?P<path>.+?)/-/commit/{SHA}{TAIL}")),
    ("pr", re.compile(rf"^https?://(?P<host>[^/]+)/(?P<path>[^/]+/[^/]+)/pull/(?P<id>\d+){TAIL}")),
    ("mr", re.compile(rf"^https?://(?P<host>[^/]+)/(?P<path>.+?)/-/merge_requests/(?P<id>\d+){TAIL}")),
]
# git@host:path, ssh://user@host:port/path, https://user:token@host/path — с .git и без
REMOTE_URL = re.compile(r"^(?:[a-z][a-z+]*://)?(?:[^@/]+@)?(?P<host>[^/:]+)(?::\d+)?[:/](?P<path>.+?)(?:\.git)?/?$")


def git(*args, check=True, text=True):
    r = subprocess.run(GIT + list(args), capture_output=True, text=text)
    if check and r.returncode != 0:
        err = r.stderr if text else r.stderr.decode(errors="replace")
        sys.exit(f"agent-diff: git {' '.join(args)}\n{err.strip()}")
    return r


def out(*args):
    return git(*args).stdout.strip()


def default_branch(remote):
    r = git("symbolic-ref", "--short", f"refs/remotes/{remote}/HEAD", check=False)
    if r.returncode == 0:
        return r.stdout.strip()
    for name in ("main", "master"):
        if git("rev-parse", "--verify", "-q", f"{remote}/{name}", check=False).returncode == 0:
            return f"{remote}/{name}"
    sys.exit(f"agent-diff: не нашёл ветку по умолчанию {remote}; укажите --base")


def parse_link(target):
    """(вид, host, путь репозитория, номер или хеш) для ссылки на MR, PR или коммит, иначе None."""
    for kind, pattern in LINKS:
        m = pattern.match(target)
        if m:
            return kind, m["host"], m["path"], m["id"]
    return None


def remote_repos(remote):
    """Репозитории (host, путь), на которые указывает remote: адрес после insteadOf и записанный
    в конфиге — короткий псевдоним вроде gh:owner/repo узнаётся по первому, локальное зеркало
    под адресом GitHub — по второму. Локальный путь репозиторием не считается."""
    urls = [git("remote", "get-url", remote, check=False).stdout.strip(),
            git("config", f"remote.{remote}.url", check=False).stdout.strip()]
    repos = []
    for url in urls:
        m = REMOTE_URL.match(url)
        if m and (m["host"].lower(), m["path"]) not in repos:
            repos.append((m["host"].lower(), m["path"]))
    return repos


def remote_for(host, path):
    for remote in out("remote").split():
        # GitHub и GitLab не различают регистр в пути репозитория
        if any(h == host.lower() and p.lower() == path.lower() for h, p in remote_repos(remote)):
            return remote
    sys.exit(f"agent-diff: в репозитории нет remote для {host}/{path}; "
             f"запустите в клоне {host}/{path} или укажите --remote")


def mr_info(kind, host, path, n):
    """Целевая ветка и описание MR или PR из gh или glab; без CLI — (None, "")."""
    if kind == "pr":
        cmd = ["gh", "pr", "view", n, "-R", f"{host}/{path}", "--json", "baseRefName,title,body"]
        keys = ("baseRefName", "body")
    else:
        cmd = ["glab", "mr", "view", n, "-R", f"https://{host}/{path}", "-F", "json"]
        keys = ("target_branch", "description")
    if not shutil.which(cmd[0]):
        return None, ""
    r = subprocess.run(cmd, capture_output=True, text=True)
    if r.returncode != 0:
        return None, ""
    d = json.loads(r.stdout)
    return d.get(keys[0]), f"{d.get('title', '')}\n\n{d.get(keys[1]) or ''}".strip()


def resolve_mr(kind, host, path, n, remote, base):
    ref = f"refs/{kind}/{n}"
    target_branch, desc = mr_info(kind, host, path, n)
    # PR может быть открыт не в ветку по умолчанию, поэтому база — из самого MR, если CLI её назвал
    b = base or (f"{remote}/{target_branch}" if target_branch else default_branch(remote))
    head_ref = f"refs/pull/{n}/head" if kind == "pr" else f"refs/merge-requests/{n}/head"
    refspecs = [f"+{head_ref}:{ref}"]
    # Устаревшая база дала бы чужие коммиты из неё в карте MR
    if b.startswith(f"{remote}/"):
        branch = b[len(remote) + 1:]
        refspecs.append(f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}")
    git("fetch", "-q", remote, *refspecs)
    label = f"PR #{n}" if kind == "pr" else f"MR !{n}"
    return out("merge-base", b, ref), out("rev-parse", ref), f"{label} {path}: {b}...{ref}", desc


def local_commit(sha):
    r = git("rev-parse", "--verify", "-q", f"{sha}^{{commit}}", check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def resolve_commit(host, path, sha, remote, base):
    """Коммит против первого родителя или --base; описание — сообщение коммита. Коммит, который
    уже есть локально, remote не нужен: история та же, что в ссылке."""
    head = local_commit(sha)
    if not head:
        remote = remote or remote_for(host, path)
        # Сокращённый хеш git fetch не принимает, а полный GitHub и GitLab отдают и вне веток
        if git("fetch", "-q", remote, sha, check=False).returncode != 0 or not (head := local_commit(sha)):
            sys.exit(f"agent-diff: нет коммита {sha} ни локально, ни в {remote}; дайте полный хеш")
    if base:
        old, b = out("merge-base", base, head), base
    else:
        old = local_commit(f"{head}^")
        if not old:
            sys.exit(f"agent-diff: у коммита {sha} нет родителя; укажите --base")
        b = f"{head[:10]}^"
    desc = out("log", "-1", "--format=%B", head)
    return old, head, f"Коммит {head[:10]} {path}: {b}..{head[:10]}", desc


def short_target(target):
    """Ссылка — как pr-<N>, mr-<N> или commit-<хеш>, остальное — как есть."""
    link = parse_link(target)
    if not link:
        return target
    kind, _, _, ident = link
    return f"{kind}-{ident[:10] if kind == 'commit' else ident}"


def resolve(target, remote, base):
    """База, голова, заголовок карты и описание (пустое, если цель — не MR и не коммит)."""
    link = parse_link(target)
    if link and link[0] == "commit":
        return resolve_commit(*link[1:], remote, base)
    if link:
        kind, host, path, n = link
        return resolve_mr(kind, host, path, n, remote or remote_for(host, path), base)
    remote = remote or "origin"
    if target.isdigit():
        repos = remote_repos(remote)
        if not repos:
            sys.exit(f"agent-diff: remote {remote} не указывает на GitHub или GitLab; дайте ссылку на MR")
        kind = "pr" if repos[0][0] == "github.com" else "mr"
        return resolve_mr(kind, *repos[0], target, remote, base)
    if "..." in target:
        b, h = target.split("...", 1)
        return out("merge-base", b or "HEAD", h or "HEAD"), out("rev-parse", h or "HEAD"), target, ""
    if ".." in target:
        b, h = target.split("..", 1)
        return out("rev-parse", b or "HEAD"), out("rev-parse", h or "HEAD"), target, ""
    b = base or default_branch(remote)
    return out("merge-base", b, target), out("rev-parse", target), f"{b}...{target}", ""
