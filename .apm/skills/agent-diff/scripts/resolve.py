"""Цель agent-diff — ссылка на issue, MR, PR или коммит, номер, ветка, тег, хеш, диапазон или рабочее дерево — как база
и голова в git."""

import json
import os
import re
import shutil
import subprocess
import tempfile
import urllib.parse
from collections import namedtuple

from gitcmd import ENV, USAGE, GitError, git, out

# База, голова и заголовок карты
Target = namedtuple("Target", "old head title")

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
    ("gh_issue", re.compile(rf"^https?://(?P<host>[^/]+)/(?P<path>[^/]+/[^/]+)/issues/(?P<id>\d+){TAIL}")),
    ("gl_issue", re.compile(rf"^https?://(?P<host>[^/]+)/(?P<path>.+?)/-/issues/(?P<id>\d+){TAIL}")),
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
    """(вид, host, путь репозитория, номер или хеш) для ссылки на issue, MR, PR или коммит, иначе None."""
    for kind, pattern in LINKS:
        m = pattern.match(target)
        if m:
            return kind, m["host"], m["path"], m["id"]
    return None


def remote_repos(root, remote):
    """Репозитории (host, путь), на которые указывает remote: адрес после insteadOf и записанный
    в конфиге — короткий псевдоним вроде gh:owner/repo узнаётся по первому, локальное зеркало
    под адресом GitHub — по второму. Локальный путь репозиторием не считается."""
    urls = [
        git(root, "remote", "get-url", remote, check=False).stdout.strip(),
        git(root, "config", f"remote.{remote}.url", check=False).stdout.strip(),
    ]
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
    raise GitError(f"в репозитории нет remote для {host}/{path}; запустите в клоне {host}/{path} или укажите --remote")


def parse_pages(text):
    """Вывод gh api и glab api --paginate — JSON-значения подряд, по странице на значение: страницы-списки
    склеиваются в один список."""
    decoder, pos, pages = json.JSONDecoder(), 0, []
    text = text.strip()
    while pos < len(text):
        page, pos = decoder.raw_decode(text, pos)
        pages.append(page)
        while pos < len(text) and text[pos].isspace():
            pos += 1
    if pages and all(isinstance(p, list) for p in pages):
        return [item for page in pages for item in page]
    return pages[0] if pages else None


def cli_json(root, cmd):
    """JSON-ответ gh или glab, запущенного в репозитории; без CLI, при его ошибке или без JSON — None."""
    if not shutil.which(cmd[0]):
        return None
    r = subprocess.run(cmd, capture_output=True, text=True, cwd=root, check=False)
    if r.returncode != 0:
        return None
    try:
        return parse_pages(r.stdout)
    except ValueError:
        return None


def mr_cmd(kind, host, path, n, fields):
    """Команда просмотра PR (fields — поля --json gh) или MR (glab отдаёт все поля сам)."""
    if kind == "pr":
        return ["gh", "pr", "view", n, "-R", f"{host}/{path}", "--json", fields]
    return ["glab", "mr", "view", n, "-R", f"https://{host}/{path}", "-F", "json"]


def mr_info(root, kind, host, path, n):
    """Целевая ветка MR или PR и коммит слияния, если он влит, из gh или glab; без CLI или при его ошибке — {}."""
    data = cli_json(root, mr_cmd(kind, host, path, n, "baseRefName,state,mergeCommit"))
    if not isinstance(data, dict):
        return {}
    if kind == "pr":
        merged, merge = data.get("state") == "MERGED", (data.get("mergeCommit") or {}).get("oid")
        return {"base": data.get("baseRefName"), "merge": merge if merged else None}
    merged = data.get("state") == "merged"
    return {"base": data.get("target_branch"), "merge": data.get("merge_commit_sha") if merged else None}


def merge_parents(root, remote, sha):
    """Родители коммита слияния, если он есть локально или у remote, иначе None."""
    if not local_commit(root, sha):
        git(root, "fetch", "-q", remote, sha, check=False)
    if not local_commit(root, sha):
        return None
    return out(root, "rev-list", "--parents", "-n1", sha).split()[1:]


def resolve_mr(root, kind, host, path, n, remote, base):
    ref = f"refs/{kind}/{n}"
    b = base
    # PR может быть открыт не в ветку по умолчанию, поэтому база — из самого MR, если CLI её назвал;
    # с --base целевая ветка не нужна, и запрос к gh или glab лишний
    info = {} if base else mr_info(root, kind, host, path, n)
    if not b:
        b = f"{remote}/{info['base']}" if info.get("base") else default_branch(root, remote)
    head_ref = f"refs/pull/{n}/head" if kind == "pr" else f"refs/merge-requests/{n}/head"
    refspecs = [f"+{head_ref}:{ref}"]
    # Устаревшая база дала бы чужие коммиты из неё в карте MR
    if b.startswith(f"{remote}/"):
        branch = b[len(remote) + 1 :]
        refspecs.append(f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}")
    git(root, "fetch", "-q", remote, *refspecs)
    label = f"PR #{n}" if kind == "pr" else f"MR !{n}"
    # Влитый merge-коммитом MR уже лежит в целевой ветке, и от неё голова давала бы пустой разбор:
    # база — первый родитель слияния, голова — последний коммит MR. Squash и rebase родителя не добавляют
    parents = merge_parents(root, remote, info["merge"]) if info.get("merge") else None
    if parents and len(parents) == 2:
        short = info["merge"][:10]
        return Target(parents[0], parents[1], f"{label} {path}: {short}^1...{short}^2")
    return Target(out(root, "merge-base", b, ref), out(root, "rev-parse", ref), f"{label} {path}: {b}...{ref}")


def local_commit(root, sha):
    r = git(root, "rev-parse", "--verify", "-q", f"{sha}^{{commit}}", check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def fetch_commit(root, host, path, sha, remote):
    """Коммит из ссылки: локальный, а иначе из remote репозитория ссылки."""
    head = local_commit(root, sha)
    if head:
        return head
    remote = remote or remote_for(root, host, path)
    # Сокращённый хеш git fetch не принимает, а полный GitHub и GitLab отдают и вне веток
    if git(root, "fetch", "-q", remote, sha, check=False).returncode != 0 or not (head := local_commit(root, sha)):
        raise GitError(f"нет коммита {sha} ни локально, ни в {remote}; дайте полный хеш")
    return head


def commit_target(root, head, label, base):
    """Коммит против первого родителя или --base; label — как разбор назван в подписи."""
    if base:
        old, b = out(root, "merge-base", base, head), base
    else:
        old = local_commit(root, f"{head}^")
        if not old:
            raise GitError(f"у коммита {head[:10]} нет родителя; укажите --base")
        b = f"{head[:10]}^"
    return Target(old, head, f"{label}: {b}..{head[:10]}")


def resolve_commit(root, host, path, sha, remote, base):
    """Коммит против первого родителя или --base. Коммит, который
    уже есть локально, remote не нужен: история та же, что в ссылке."""
    head = fetch_commit(root, host, path, sha, remote)
    return commit_target(root, head, f"Коммит {head[:10]} {path}", base)


ISSUE_CLI = {"gh_issue": "gh", "gl_issue": "glab"}
PR_STATE = {"OPEN": "открыт", "MERGED": "влит", "opened": "открыт", "locked": "открыт", "merged": "влит"}
# GraphQL: gh issue view в gh 2.46 падает на Projects classic
CLOSED_BY_QUERY = (
    "query($o:String!,$r:String!,$n:Int!){repository(owner:$o,name:$r){issue(number:$n)"
    "{closedByPullRequestsReferences(first:50,includeClosedPrs:true){nodes{url state}}}}}"
)


def issue_cmds(kind, host, path, n):
    """Команды CLI: закрывающие issue PR или MR и лента issue с упоминаниями коммитов."""
    if kind == "gh_issue":
        owner, name = path.split("/")
        api = ["gh", "api", *(["--hostname", host] if host != "github.com" else [])]
        closed_by = [*api, "graphql", "-f", f"query={CLOSED_BY_QUERY}", "-f", f"o={owner}", "-f", f"r={name}"]
        return [*closed_by, "-F", f"n={n}"], [*api, f"repos/{path}/issues/{n}/timeline", "--paginate"]
    api = ["glab", "api", "--hostname", host]
    project = f"projects/{urllib.parse.quote(path, safe='')}/issues/{n}"
    return [*api, f"{project}/closed_by"], [*api, f"{project}/notes?sort=asc&per_page=100", "--paginate"]


def issue_prs(kind, data):
    """[(ссылка, статус)] PR или MR, закрывающих issue; закрытые без слияния не в счёт."""
    if kind == "gh_issue":
        node = data
        for key in ("data", "repository", "issue", "closedByPullRequestsReferences"):
            node = (node or {}).get(key)
        items = [(n.get("url"), n.get("state")) for n in (node or {}).get("nodes") or []]
    else:
        items = [(m.get("web_url"), m.get("state")) for m in data]
    return [(url, PR_STATE[state]) for url, state in items if url and state in PR_STATE]


def issue_commits(kind, data):
    """Хеши коммитов, упомянутых в ленте issue, в порядке событий и без повторов."""
    if kind == "gh_issue":
        shas = [e["commit_id"] for e in data if e.get("event") == "referenced" and e.get("commit_id")]
    else:
        notes = (n.get("body") or "" for n in data if n.get("system"))
        shas = [m[1] for body in notes if (m := re.match(r"mentioned in commit ([0-9a-f]{7,40})\b", body))]
    return list(dict.fromkeys(shas))


def resolve_issue(root, kind, host, path, n, remote, base):
    """Issue → закрывающий PR или MR; несколько — ошибка со списком; ни одного — коммиты из ленты issue."""
    cli = ISSUE_CLI[kind]
    if not shutil.which(cli):
        raise GitError(
            f"ссылку на issue без {cli} не разобрать: поставьте {cli} или дайте ссылку на PR, MR или коммит", ENV
        )
    closed_by, feed = issue_cmds(kind, host, path, n)
    data = cli_json(root, closed_by)
    if data is None:
        raise GitError(f"{cli} не вернул закрывающих issue {n} PR или MR: проверьте доступ к {host}/{path}", ENV)
    prs = issue_prs(kind, data)
    if len(prs) == 1:
        found = resolve(root, prs[0][0], remote, base)
        return found._replace(title=f"Issue #{n} → {found.title}")
    if prs:
        lines = "\n".join(f"  {url} — {state}" for url, state in prs)
        raise GitError(f"issue {n} закрывают несколько PR или MR; дайте ссылку на нужный:\n{lines}", USAGE)
    events = cli_json(root, feed)
    if not isinstance(events, list):
        raise GitError(f"{cli} не вернул ленту issue {n}: проверьте доступ к {host}/{path}", ENV)
    shas = issue_commits(kind, events)
    if not shas:
        raise GitError(
            f"у issue {n} нет закрывающих PR или MR и упомянутых коммитов; дайте ссылку на PR, MR или коммит, "
            "диапазон A...B или запустите без цели",
            USAGE,
        )
    first, last = (fetch_commit(root, host, path, sha, remote) for sha in (shas[0], shas[-1]))
    old = out(root, "merge-base", base, last) if base else local_commit(root, f"{first}^")
    if not old:
        raise GitError(f"у коммита {shas[0]} нет родителя; укажите --base")
    return Target(old, last, f"Issue #{n} {path}: {(base or first[:10] + '^')}..{last[:10]}")


def find_review(root, arg, remote):
    """Ссылка на PR или MR, который gh или glab находит по аргументу в репозитории remote, иначе None."""
    repos = remote_repos(root, remote or "origin")
    if not repos:
        return None
    host, path = repos[0]
    kind = "pr" if host == "github.com" else "mr"
    data = cli_json(root, mr_cmd(kind, host, path, arg, "url"))
    return (data.get("url") or data.get("web_url")) if isinstance(data, dict) else None


def resolve_bare(root, arg, remote, base):
    """Номер, ветка, тег или хеш: PR или MR, который находит CLI, иначе ветка от ветки по умолчанию,
    а тег и хеш — как один коммит."""
    url = find_review(root, arg, remote)
    if url:
        return resolve(root, url, remote, base)
    for ref in (f"refs/heads/{arg}", f"refs/remotes/{remote or 'origin'}/{arg}", f"refs/remotes/{arg}"):
        if git(root, "rev-parse", "--verify", "-q", ref, check=False).returncode == 0:
            b = base or default_branch(root, remote)
            if not b:
                raise GitError(f"не нашёл ветку по умолчанию для {arg}; укажите --base")
            return Target(out(root, "merge-base", b, ref), out(root, "rev-parse", ref), f"ветка {arg}: {b}...{arg}")
    head = local_commit(root, arg)
    if head:
        is_tag = git(root, "rev-parse", "--verify", "-q", f"refs/tags/{arg}", check=False).returncode == 0
        return commit_target(root, head, f"тег {arg}" if is_tag else f"Коммит {head[:10]}", base)
    raise GitError(
        f"{arg} — не ссылка и не диапазон; дайте ссылку на issue, MR, PR или коммит, диапазон A...B, "
        "ветку, тег или хеш либо запустите без цели",
        USAGE,
    )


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
    return git(
        root,
        "-c",
        "user.name=agent-diff",
        "-c",
        "user.email=agent-diff@localhost",
        "commit-tree",
        tree,
        "-p",
        head,
        "-m",
        "незакоммиченные правки",
        env=env,
    ).stdout.strip()


def main_checkout_branch(root):
    """Ветка основного чекаута — первой записи git worktree list — или None, если он не на ветке."""
    for line in out(root, "worktree", "list", "--porcelain").split("\n"):
        if not line:
            return None
        if line.startswith("branch refs/heads/"):
            return line[len("branch refs/heads/") :]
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
        label = (
            f"worktree {branch or 'HEAD'}"
            if git_dir != common_dir
            else (f"ветка {branch}" if branch else "рабочее дерево")
        )
        return Target(out(root, "merge-base", b, "HEAD"), head, f"{label}: {b}...{head[:10]}")
    if git_dir != common_dir:
        b = main_checkout_branch(root)
        if not b:
            raise GitError("основной чекаут не на ветке — не знаю, куда вольётся worktree; укажите --base")
        branch = branch or "HEAD"
        return Target(out(root, "merge-base", b, "HEAD"), head, f"worktree {branch}: {b}...{head[:10]}")
    def_b = default_branch(root)
    rem = def_b.split("/", 1)[0] if def_b and "/" in def_b else ""
    def_name = def_b[len(rem) + 1 :] if rem and def_b.startswith(f"{rem}/") else def_b
    if not branch or not def_b or branch == def_name:
        return Target(out(root, "rev-parse", "HEAD"), head, f"рабочее дерево: HEAD..{head[:10]}")
    b = def_b
    return Target(out(root, "merge-base", b, "HEAD"), head, f"ветка {branch}: {b}...{head[:10]}")


def short_target(target):
    """Ссылка — как issue-<N>, pr-<N>, mr-<N> или commit-<хеш>, без цели — worktree, остальное — как есть:
    имя разбора — то, что ввёл человек."""
    if not target:
        return "worktree"
    link = parse_link(target)
    if not link:
        return target
    kind, _, _, ident = link
    kind = "issue" if kind.endswith("issue") else kind
    return f"{kind}-{ident[:10] if kind == 'commit' else ident}"


def resolve(root, target, remote, base):
    """Цель разбора из ссылки, диапазона, номера, ветки, тега, хеша или рабочего дерева."""
    if not target:
        return resolve_worktree(root, base)
    link = parse_link(target)
    if link and link[0] == "commit":
        return resolve_commit(root, *link[1:], remote, base)
    if link and link[0] in ISSUE_CLI:
        kind, host, path, n = link
        return resolve_issue(root, kind, host, path, n, remote, base)
    if link:
        kind, host, path, n = link
        return resolve_mr(root, kind, host, path, n, remote or remote_for(root, host, path), base)
    if "..." in target:
        b, h = target.split("...", 1)
        return Target(out(root, "merge-base", b or "HEAD", h or "HEAD"), out(root, "rev-parse", h or "HEAD"), target)
    if ".." in target:
        b, h = target.split("..", 1)
        return Target(out(root, "rev-parse", b or "HEAD"), out(root, "rev-parse", h or "HEAD"), target)
    return resolve_bare(root, target, remote, base)
