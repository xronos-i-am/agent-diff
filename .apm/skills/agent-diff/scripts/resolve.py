"""Цель agent-diff — ссылка на MR, PR или коммит, диапазон или рабочее дерево — как база и голова в git."""

import json
import os
import re
import shutil
import subprocess
import tempfile
from collections import namedtuple

from gitcmd import GitError, git, out

# База, голова, заголовок карты и описание (пустое, если цель — не MR и не коммит)
Target = namedtuple("Target", "old head title desc")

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


def default_branch(root, remote=None):
    target_remote = remote
    if not target_remote:
        remotes = out(root, "remote").split()
        target_remote = "origin" if "origin" in remotes else (remotes[0] if remotes else None)
    if target_remote:
        r = git(root, "symbolic-ref", "--short", f"refs/remotes/{target_remote}/HEAD", check=False)
        if r.returncode == 0:
            return r.stdout.strip()
        for name in ("main", "master"):
            if git(root, "rev-parse", "--verify", "-q", f"{target_remote}/{name}", check=False).returncode == 0:
                return f"{target_remote}/{name}"
    if remote:
        raise GitError(f"не нашёл ветку по умолчанию {remote}; укажите --base")
    for name in ("main", "master"):
        if git(root, "rev-parse", "--verify", "-q", name, check=False).returncode == 0:
            return name
    return None


def parse_link(target):
    """(вид, host, путь репозитория, номер или хеш) для ссылки на MR, PR или коммит, иначе None."""
    for kind, pattern in LINKS:
        m = pattern.match(target)
        if m:
            return kind, m["host"], m["path"], m["id"]
    return None


def remote_repos(root, remote):
    """Репозитории (host, путь), на которые указывает remote: адрес после insteadOf и записанный
    в конфиге — короткий псевдоним вроде gh:owner/repo узнаётся по первому, локальное зеркало
    под адресом GitHub — по второму. Локальный путь репозиторием не считается."""
    urls = [git(root, "remote", "get-url", remote, check=False).stdout.strip(),
            git(root, "config", f"remote.{remote}.url", check=False).stdout.strip()]
    repos = []
    for url in urls:
        m = REMOTE_URL.match(url)
        if m and (m["host"].lower(), m["path"]) not in repos:
            repos.append((m["host"].lower(), m["path"]))
    return repos


def remote_for(root, host, path):
    for remote in out(root, "remote").split():
        # GitHub и GitLab не различают регистр в пути репозитория
        if any(h == host.lower() and p.lower() == path.lower() for h, p in remote_repos(root, remote)):
            return remote
    raise GitError(f"в репозитории нет remote для {host}/{path}; "
                   f"запустите в клоне {host}/{path} или укажите --remote")


def mr_info(root, kind, host, path, n):
    """Целевая ветка и описание MR или PR из gh или glab; без CLI — (None, "")."""
    if kind == "pr":
        cmd = ["gh", "pr", "view", n, "-R", f"{host}/{path}", "--json", "baseRefName,title,body"]
        keys = ("baseRefName", "body")
    else:
        cmd = ["glab", "mr", "view", n, "-R", f"https://{host}/{path}", "-F", "json"]
        keys = ("target_branch", "description")
    if not shutil.which(cmd[0]):
        return None, ""
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=root)
    if r.returncode != 0:
        return None, ""
    d = json.loads(r.stdout)
    return d.get(keys[0]), f"{d.get('title', '')}\n\n{d.get(keys[1]) or ''}".strip()


def resolve_mr(root, kind, host, path, n, remote, base):
    ref = f"refs/{kind}/{n}"
    target_branch, desc = mr_info(root, kind, host, path, n)
    # PR может быть открыт не в ветку по умолчанию, поэтому база — из самого MR, если CLI её назвал
    b = base or (f"{remote}/{target_branch}" if target_branch else default_branch(root, remote))
    head_ref = f"refs/pull/{n}/head" if kind == "pr" else f"refs/merge-requests/{n}/head"
    refspecs = [f"+{head_ref}:{ref}"]
    # Устаревшая база дала бы чужие коммиты из неё в карте MR
    if b.startswith(f"{remote}/"):
        branch = b[len(remote) + 1:]
        refspecs.append(f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}")
    git(root, "fetch", "-q", remote, *refspecs)
    label = f"PR #{n}" if kind == "pr" else f"MR !{n}"
    return Target(out(root, "merge-base", b, ref), out(root, "rev-parse", ref), f"{label} {path}: {b}...{ref}", desc)


def local_commit(root, sha):
    r = git(root, "rev-parse", "--verify", "-q", f"{sha}^{{commit}}", check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def resolve_commit(root, host, path, sha, remote, base):
    """Коммит против первого родителя или --base; описание — сообщение коммита. Коммит, который
    уже есть локально, remote не нужен: история та же, что в ссылке."""
    head = local_commit(root, sha)
    if not head:
        remote = remote or remote_for(root, host, path)
        # Сокращённый хеш git fetch не принимает, а полный GitHub и GitLab отдают и вне веток
        if git(root, "fetch", "-q", remote, sha, check=False).returncode != 0 or not (head := local_commit(root, sha)):
            raise GitError(f"нет коммита {sha} ни локально, ни в {remote}; дайте полный хеш")
    if base:
        old, b = out(root, "merge-base", base, head), base
    else:
        old = local_commit(root, f"{head}^")
        if not old:
            raise GitError(f"у коммита {sha} нет родителя; укажите --base")
        b = f"{head[:10]}^"
    desc = out(root, "log", "-1", "--format=%B", head)
    return Target(old, head, f"Коммит {head[:10]} {path}: {b}..{head[:10]}", desc)


def snapshot(root):
    """Коммит поверх HEAD со всем рабочим деревом — индексом, неиндексированными правками и
    неотслеживаемыми файлами, кроме игнорируемых, — или сам HEAD, если правок нет. Снимок
    собирается во временном индексе, так что настоящий индекс и рабочее дерево не меняются,
    а git show <снимок>:<путь> работает, как для любого коммита."""
    head = out(root, "rev-parse", "HEAD")
    with tempfile.TemporaryDirectory() as tmp:
        index = os.path.join(tmp, "index")
        # Копия настоящего индекса хранит его сведения о файлах: git add не перечитывает все файлы
        real = out(root, "rev-parse", "--path-format=absolute", "--git-path", "index")
        if os.path.exists(real):
            shutil.copy(real, index)
        env = {**os.environ, "GIT_INDEX_FILE": index}
        git(root, "add", "-A", env=env)
        tree = git(root, "write-tree", env=env).stdout.strip()
    if tree == out(root, "rev-parse", "HEAD^{tree}"):
        return head
    # Дата снимка — дата HEAD, а не текущая: те же правки дают тот же хеш, и сервер страницы по хешу
    # узнаёт, что рабочее дерево изменилось
    date = out(root, "log", "-1", "--format=@%ct +0000", "HEAD")
    env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    return git(root, "-c", "user.name=agent-diff", "-c", "user.email=agent-diff@localhost",
               "commit-tree", tree, "-p", head, "-m", "незакоммиченные правки", env=env).stdout.strip()


def main_checkout_branch(root):
    """Ветка основного чекаута — первой записи git worktree list — или None, если он не на ветке."""
    for line in out(root, "worktree", "list", "--porcelain").split("\n"):
        if not line:
            return None
        if line.startswith("branch refs/heads/"):
            return line[len("branch refs/heads/"):]
    return None


def resolve_worktree(root, base):
    """Рабочее дерево без цели. На ветке по умолчанию (или в отсоединённом HEAD) — только незакоммиченные
    правки поверх HEAD. На отдельной ветке — все её коммиты от общего предка с веткой по умолчанию
    и незакоммиченное. В worktree — коммиты от общего предка с веткой основного чекаута."""
    git_dir, common_dir = out(root, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir").split("\n")
    head = snapshot(root)
    branch = out(root, "branch", "--show-current")
    base = base or git(root, "config", "agent-diff.base", check=False).stdout.strip() or None
    if base:
        b = base
        label = f"worktree {branch or 'HEAD'}" if git_dir != common_dir else (f"ветка {branch}" if branch else "рабочее дерево")
        return Target(out(root, "merge-base", b, "HEAD"), head, f"{label}: {b}...{head[:10]}", "")
    if git_dir != common_dir:
        b = main_checkout_branch(root)
        if not b:
            raise GitError("основной чекаут не на ветке — не знаю, куда вольётся worktree; "
                           "укажите --base")
        branch = branch or "HEAD"
        return Target(out(root, "merge-base", b, "HEAD"), head, f"worktree {branch}: {b}...{head[:10]}", "")
    def_b = default_branch(root)
    rem = def_b.split("/", 1)[0] if def_b and "/" in def_b else ""
    def_name = def_b[len(rem) + 1:] if rem and def_b.startswith(f"{rem}/") else def_b
    if not branch or not def_b or branch == def_name:
        return Target(out(root, "rev-parse", "HEAD"), head, f"рабочее дерево: HEAD..{head[:10]}", "")
    b = def_b
    return Target(out(root, "merge-base", b, "HEAD"), head, f"ветка {branch}: {b}...{head[:10]}", "")


def short_target(target):
    """Ссылка — как pr-<N>, mr-<N> или commit-<хеш>, без цели — worktree, остальное — как есть."""
    if not target:
        return "worktree"
    link = parse_link(target)
    if not link:
        return target
    kind, _, _, ident = link
    return f"{kind}-{ident[:10] if kind == 'commit' else ident}"


def resolve(root, target, remote, base):
    """Цель разбора из ссылки, диапазона или рабочего дерева."""
    if not target:
        return resolve_worktree(root, base)
    link = parse_link(target)
    if link and link[0] == "commit":
        return resolve_commit(root, *link[1:], remote, base)
    if link:
        kind, host, path, n = link
        return resolve_mr(root, kind, host, path, n, remote or remote_for(root, host, path), base)
    if target.isdigit():
        # В форке origin — свой репозиторий, а MR открыт в чужом: номер не говорит, в каком
        raise GitError(f"номер {target} не называет репозиторий; дайте ссылку на MR или PR")
    if "..." in target:
        b, h = target.split("...", 1)
        return Target(out(root, "merge-base", b or "HEAD", h or "HEAD"), out(root, "rev-parse", h or "HEAD"), target, "")
    if ".." in target:
        b, h = target.split("..", 1)
        return Target(out(root, "rev-parse", b or "HEAD"), out(root, "rev-parse", h or "HEAD"), target, "")
    # Свою ветку показывает запуск без цели из её worktree, а чужую — ссылка на её MR
    raise GitError(f"{target} — не ссылка и не диапазон; дайте ссылку на MR, PR или коммит, "
                   f"диапазон A...B или запустите без цели")
