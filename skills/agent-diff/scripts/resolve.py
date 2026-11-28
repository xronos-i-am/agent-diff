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

# База, голова, заголовок карты, строка диапазона, признак основной ветки и review — {kind: "pr"|"mr", number,
# host, repo} у PR/MR: их знает кнопка «В PR/MR», импорт обсуждений и публикация комментария агентом;
# у прочих целей review нет
Target = namedtuple("Target", "old head title span on_default review", defaults=(False, None))
WorktreeBase = namedtuple("WorktreeBase", "old on_default branch in_worktree base_name")
# Пустое дерево: у корневого коммита нет родителя, и все его файлы — новые
EMPTY_TREE = "4b825dc642cb6eb9a060e54bf8d69288fbee4904"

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
    """Основная ветка — <remote>/HEAD того remote, где лежит цель, иначе origin или первого remote, иначе
    main или master. Ветка от ветки решается через git remote set-head, а не ключом."""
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
        raise GitError(f"не нашёл основную ветку {remote}; задайте её: git remote set-head {remote} <ветка>")
    for name in ("main", "master"):
        if git(root, "rev-parse", "--verify", "-q", name, check=False).returncode == 0:
            return name
    return None


def need_default_branch(root, what, remote=None):
    b = default_branch(root, remote)
    if not b:
        raise GitError(f"не нашёл основную ветку для {what}; задайте её: git remote set-head <remote> <ветка>")
    return b


def empty_tree(root):
    """Пустое дерево, записанное в репозиторий: без записи git diff не знает его хеша."""
    return out(root, "hash-object", "-w", "-t", "tree", os.devnull)


def short(root, sha):
    """Уникальный префикс хеша, не короче 7 знаков."""
    return "пусто" if sha == EMPTY_TREE else out(root, "rev-parse", "--short=7", sha)


def span(root, label, old, head):
    return f"{label} ({short(root, old)}..{short(root, head)})"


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
    raise GitError(f"в репозитории нет remote для {host}/{path}; запустите в клоне {host}/{path}")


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


def merge_commit_of(root, head, base):
    """Коммит слияния, у которого второй родитель — head, если head уже в base и слит merge-коммитом, иначе None.
    Fast-forward, squash и rebase второго родителя не дают."""
    for line in out(root, "log", "--merges", "--ancestry-path", "--reverse", "--format=%H %P", f"{head}..{base}").split(
        "\n"
    ):
        if not line:
            continue
        sha, *parents = line.split()
        if len(parents) == 2 and parents[1] == head:
            return sha, parents
    return None


def head_name(root, remote, head, fallback):
    """Голова MR — ветка remote на том же коммите, если есть, иначе PR #N или MR !N."""
    names = out(root, "for-each-ref", "--format=%(refname:short)", "--points-at", head, f"refs/remotes/{remote}/")
    names = [n for n in sorted(names.split()) if n != remote and not n.endswith("/HEAD")]
    return names[0] if names else fallback


def review_meta(root, kind, path, n, remote, host=None):
    """Реквизиты PR/MR для страницы и API: вид, номер, хост и путь репозитория. У номера без ссылки хост
    берётся из remote, у которого нашёлся PR или MR."""
    if not host:
        repos = remote_repos(root, remote)
        host = repos[0][0] if repos else None
    return {"kind": kind, "number": int(n), "host": host, "repo": path}


def resolve_mr(root, kind, path, n, remote, host=None):
    """MR или PR без CLI: голова — fetch refs/pull/N/head или refs/merge-requests/N/head, база — основная ветка remote."""
    ref = f"refs/{kind}/{n}"
    review = review_meta(root, kind, path, n, remote, host)
    b = need_default_branch(root, f"{'PR' if kind == 'pr' else 'MR'} {n}", remote)
    head_ref = f"refs/pull/{n}/head" if kind == "pr" else f"refs/merge-requests/{n}/head"
    refspecs = [f"+{head_ref}:{ref}"]
    # Устаревшая база дала бы чужие коммиты из неё в карте MR
    if b.startswith(f"{remote}/"):
        branch = b[len(remote) + 1 :]
        refspecs.append(f"+refs/heads/{branch}:refs/remotes/{remote}/{branch}")
    git(root, "fetch", "-q", remote, *refspecs)
    label = f"PR #{n}" if kind == "pr" else f"MR !{n}"
    head = out(root, "rev-parse", ref)
    title = f"{label} {path}"
    # Влитый merge-коммитом MR уже лежит в основной ветке, и от неё голова давала бы пустой разбор:
    # база — первый родитель слияния, голова — последний коммит MR
    if git(root, "merge-base", "--is-ancestor", head, b, check=False).returncode == 0:
        found = merge_commit_of(root, head, b)
        if found:
            merge, parents = found
            # merge^1...merge^2: от общего предка, а не от первого родителя, иначе коммиты основной ветки,
            # ушедшей вперёд за время жизни MR, попали бы в разбор как удалённые
            old = out(root, "merge-base", parents[0], parents[1])
            return Target(old, head, title, f"{label} влит в {short(root, merge)}", review=review)
    old = out(root, "merge-base", b, ref)
    return Target(
        old, head, title, span(root, f"{b}...{head_name(root, remote, head, label)}", old, head), review=review
    )


def local_commit(root, sha):
    r = git(root, "rev-parse", "--verify", "-q", f"{sha}^{{commit}}", check=False)
    return r.stdout.strip() if r.returncode == 0 else None


def fetch_commit(root, host, path, sha):
    """Коммит из ссылки: локальный, а иначе из remote репозитория ссылки."""
    head = local_commit(root, sha)
    if head:
        return head
    remote = remote_for(root, host, path)
    # Сокращённый хеш git fetch не принимает, а полный GitHub и GitLab отдают и вне веток
    if git(root, "fetch", "-q", remote, sha, check=False).returncode != 0 or not (head := local_commit(root, sha)):
        raise GitError(f"нет коммита {sha} ни локально, ни в {remote}; дайте полный хеш")
    return head


def commit_target(root, head, label, title):
    """Коммит против первого родителя, а корневой — против пустого дерева."""
    old = local_commit(root, f"{head}^") or empty_tree(root)
    return Target(old, head, title, label)


def head_commit_target(root, head, path=None):
    """Коммит против первого родителя: последний коммит HEAD без правок или коммит по ссылке с путём репозитория."""
    return commit_target(
        root, head, f"коммит {short(root, head)}", f"Коммит {head[:10]}" + (f" {path}" if path else "")
    )


def resolve_commit(root, host, path, sha):
    """Коммит против первого родителя. Коммиту, который уже есть локально, remote не нужен:
    история та же, что в ссылке."""
    return head_commit_target(root, fetch_commit(root, host, path, sha), path)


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


def resolve_issue(root, kind, host, path, n):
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
        found = resolve(root, prs[0][0])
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
    first, last = (fetch_commit(root, host, path, sha) for sha in (shas[0], shas[-1]))
    old = local_commit(root, f"{first}^") or empty_tree(root)
    return Target(old, last, f"Issue #{n} {path}", span(root, f"issue #{n}", old, last))


def review_ref(root, n):
    """Вид и remote, у которого есть PR или MR с этим номером: git ls-remote по очереди у upstream, origin и остальных
    remote, первое совпадение. Какая ссылка нашлась, такой и вид. Сбой ls-remote — ошибка, а не «не нашлось»."""
    remotes = out(root, "remote").split()
    ordered = [r for r in ("upstream", "origin") if r in remotes] + [
        r for r in remotes if r not in ("upstream", "origin")
    ]
    pull, mr = f"refs/pull/{n}/head", f"refs/merge-requests/{n}/head"
    for remote in ordered:
        r = git(root, "ls-remote", remote, pull, mr, check=False)
        if r.returncode != 0:
            raise GitError(f"git ls-remote {remote} не ответил: {r.stderr.strip()}", ENV)
        refs = [line.split("\t")[1] for line in r.stdout.splitlines() if "\t" in line]
        if pull in refs:
            return "pr", remote
        if mr in refs:
            return "mr", remote
    return None


def repo_path(root, remote):
    """Путь репозитория remote для заголовка, а у локального remote — его имя."""
    repos = remote_repos(root, remote)
    return repos[0][1] if repos else remote


def branch_target(root, arg):
    """Локальная ветка или ветка remote от основной ветки; None — такой ветки нет."""
    remotes = out(root, "remote").split()
    for ref in (f"refs/heads/{arg}", f"refs/remotes/origin/{arg}", f"refs/remotes/{arg}"):
        if git(root, "rev-parse", "--verify", "-q", ref, check=False).returncode != 0:
            continue
        name = ref[len("refs/") :]
        remote = ref.split("/")[2] if ref.startswith("refs/remotes/") and ref.split("/")[2] in remotes else None
        b = need_default_branch(root, f"ветки {arg}", remote)
        old, head = out(root, "merge-base", b, ref), out(root, "rev-parse", ref)
        shown = name[len("heads/") :] if name.startswith("heads/") else name[len("remotes/") :]
        return Target(old, head, f"Ветка {arg}", span(root, f"{b}...{shown}", old, head))
    return None


def resolve_bare(root, arg):
    """Номер, ветка, тег или хеш. Голый номер — сначала MR или PR по git ls-remote; ветка — от основной ветки,
    без CLI; тег и хеш — один коммит против первого родителя."""
    if arg.isdigit():
        found = review_ref(root, arg)
        if found:
            kind, remote = found
            return resolve_mr(root, kind, repo_path(root, remote), arg, remote)
    found = branch_target(root, arg)
    if found:
        return found
    head = local_commit(root, arg)
    if head:
        if git(root, "rev-parse", "--verify", "-q", f"refs/tags/{arg}", check=False).returncode == 0:
            return commit_target(root, head, f"тег {arg} ({short(root, head)})", f"Тег {arg}")
        return commit_target(root, head, f"коммит {short(root, head)}", f"Коммит {head[:10]}")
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


def worktree_base(root):
    """База рабочего дерева без снимка (WorktreeBase)."""
    git_dir, common_dir = out(root, "rev-parse", "--path-format=absolute", "--git-dir", "--git-common-dir").split("\n")
    branch = out(root, "branch", "--show-current")
    if git_dir != common_dir:
        b = main_checkout_branch(root)
        if not b:
            raise GitError("основной чекаут не на ветке — не знаю, куда вольётся worktree; переключите его на ветку")
        return WorktreeBase(out(root, "merge-base", b, "HEAD"), False, branch or "HEAD", True, b)
    def_b = default_branch(root)
    rem = def_b.split("/", 1)[0] if def_b and "/" in def_b else ""
    def_name = def_b[len(rem) + 1 :] if rem and def_b.startswith(f"{rem}/") else def_b
    if not branch or not def_b or branch == def_name:
        return WorktreeBase(out(root, "rev-parse", "HEAD"), True, branch or def_name or "HEAD", False, def_b)
    return WorktreeBase(out(root, "merge-base", def_b, "HEAD"), False, branch, False, def_b)


def at_head(root, target, arg=None):
    """Цель можно переснять с рабочего дерева: её голова — HEAD, а локальная ветка — сама текущая ветка чекаута.
    На чужом коммите, диапазоне не до HEAD и ветке не из этого чекаута живой режим соврал бы."""
    if target.head != out(root, "rev-parse", "HEAD"):
        return False
    if arg is None:
        return True
    # Локальная ветка живёт только в своём чекауте: в другом worktree она может стоять на том же коммите,
    # но правки этого дерева к ней не относятся. Remote-ветка, выкачанная и стоящая на HEAD, — живая.
    if git(root, "rev-parse", "--verify", "-q", f"refs/heads/{arg}", check=False).returncode == 0:
        return out(root, "branch", "--show-current") == arg
    return True


def resolve_worktree(root, review_mode=False):
    """Рабочее дерево без цели. На основной ветке (или в отсоединённом HEAD) — незакоммиченные правки
    поверх HEAD, а когда их нет — последний коммит HEAD, чтобы разбор не был пустым; пустым он остаётся
    только у ревью: на основной ветке ревьюить нечего. На отдельной ветке — все её коммиты от общего
    предка с основной веткой и незакоммиченное. В worktree — коммиты от общего предка с веткой
    основного чекаута."""
    wt = worktree_base(root)
    head = snapshot(root)
    if wt.in_worktree:
        return Target(wt.old, head, f"Worktree {wt.branch}", f"{wt.base_name}...{wt.branch} + незакоммиченное")
    if wt.on_default and head == wt.old and not review_mode:
        return head_commit_target(root, head)
    if wt.on_default:
        return Target(wt.old, head, "Рабочее дерево", f"{wt.branch} + незакоммиченное", True)
    return Target(wt.old, head, f"Ветка {wt.branch}", f"{wt.base_name}...{wt.branch} + незакоммиченное")


# Что вычитывать без аргументов: *.md из корня и рекурсивно из docs/ и skills/
DOC_DEFAULTS = (":(glob)*.md", ":(glob)docs/**/*.md", ":(glob)skills/**/*.md")
GLOB_CHARS = re.compile(r"[*?\[]")


def doc_specs(root, specs):
    """Пути, каталоги и маски из аргументов — от текущего каталога — как пути от корня репозитория: сервер страницы
    выбирает файлы заново из другого каталога, и пути от текущего дали бы ему другие файлы или ошибку."""
    result = []
    for spec in specs:
        full = os.path.abspath(spec)
        # Симлинк самого файла остаётся файлом (CLAUDE.md → AGENTS.md), а симлинки каталогов раскрываются, как у root
        rel = os.path.relpath(os.path.join(os.path.realpath(os.path.dirname(full)), os.path.basename(full)), root)
        if rel == ".." or rel.startswith(f"..{os.sep}"):
            raise GitError(f"{spec} вне репозитория {root}; дайте путь или маску внутри него", USAGE)
        result.append(rel)
    return result


def doc_pathspec(root, spec):
    """Pathspec git для пути, каталога или маски от корня репозитория."""
    if GLOB_CHARS.search(spec):
        return f":(glob){spec}"
    return f":(literal){spec}{'/' if os.path.isdir(os.path.join(root, spec)) else ''}"


def doc_files(root, specs):
    """Файлы вычитки по путям от корня (doc_specs): отслеживаемые и новые, кроме игнорируемых, в порядке аргументов; без аргументов — DOC_DEFAULTS.
    Аргумент, под который не попал ни один файл, — ошибка: опечатка в пути не должна давать молча другой набор."""
    pathspecs = [doc_pathspec(root, s) for s in specs] if specs else list(DOC_DEFAULTS)
    files = []
    for spec, pathspec in zip(specs or pathspecs, pathspecs, strict=True):
        found = [
            f
            for f in git(root, "ls-files", "-z", "-co", "--exclude-standard", "--", pathspec).stdout.split("\0")
            if f and os.path.lexists(os.path.join(root, f))
        ]
        if specs and not found:
            raise GitError(f"по {spec} нет файлов: проверьте путь или маску", USAGE)
        files += [f for f in found if f not in files]
    return files


def doc_snapshot(root, files):
    """Коммит без родителя с файлами вычитки такими, какие они в рабочем дереве, вместе с незакоммиченными правками.
    Собирается во временном индексе, как snapshot; дата фиксирована, и те же файлы дают тот же хеш."""
    with tempfile.TemporaryDirectory() as tmp:
        env = {**os.environ, "GIT_INDEX_FILE": os.path.join(tmp, "index"), "GIT_LITERAL_PATHSPECS": "1"}
        # Порциями: список файлов каталога не должен упереться в предел длины команды
        for i in range(0, len(files), 200):
            git(root, "add", "-f", "-A", "--", *files[i : i + 200], env=env)
        tree = git(root, "write-tree", env=env).stdout.strip()
    date = git(root, "log", "-1", "--format=@%ct +0000", "HEAD", check=False).stdout.strip() or "@0 +0000"
    env = {**os.environ, "GIT_AUTHOR_DATE": date, "GIT_COMMITTER_DATE": date}
    return git(
        root,
        "-c",
        "user.name=agent-diff",
        "-c",
        "user.email=agent-diff@localhost",
        "commit-tree",
        tree,
        "-m",
        "файлы вычитки",
        env=env,
    ).stdout.strip()


def resolve_doc(root, specs):
    """Вычитка файлов целиком: база — пустое дерево, голова — снимок выбранных файлов рабочего дерева, и все их
    строки попадают в дифф как добавленные."""
    files = doc_files(root, specs)
    if not files:
        raise GitError("нет файлов для вычитки: без аргументов берутся *.md из корня, docs/ и skills/", USAGE)
    head = doc_snapshot(root, files)
    title = f"Вычитка: {files[0]}" if len(files) == 1 else f"Вычитка: файлов {len(files)}"
    return Target(empty_tree(root), head, title, f"файлов {len(files)}, рабочее дерево")


def resolve_live(m):
    """Цель живого разбора по настройкам разбора m: файлы вычитки или исходная цель (cfg["target"]) — ссылка,
    номер, ветка, тег, хеш или диапазон, — снятая заново теми же аргументами, с головой из снимка рабочего
    дерева: правки после разбора попадают на страницу. Без цели — само рабочее дерево.

    None — цель ушла от разбора: её голова больше не HEAD, а база — не база разбора (диапазон от HEAD сдвинулся
    вместе с ним, тег переставили)."""
    cfg = m["live"]
    root = cfg["root"]
    if cfg.get("doc") is not None:
        return resolve_doc(root, cfg["doc"])
    arg = cfg.get("target")
    if not arg:
        target = resolve_worktree(root, review_mode=cfg.get("review", False))
        # Разбор последнего коммита без незакоммиченного продолжается поверх него, как у цели-хеша:
        # правки рабочего дерева встают второй головой к его базе, а не заменяют разобранный коммит
        if (
            target.old == m["head"]
            and m["head"] == out(root, "rev-parse", "HEAD")
            and m["old"] == local_commit(root, f"{m['head']}^")
        ):
            return head_commit_target(root, m["head"])._replace(head=target.head)
        return target
    target = resolve(root, arg)
    if not at_head(root, target, arg) or target.old != m["old"]:
        return None
    return target._replace(head=snapshot(root))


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


def resolve(root, target, review_mode=False):
    """Цель разбора из ссылки, диапазона, номера, ветки, тега, хеша или рабочего дерева."""
    if not target:
        return resolve_worktree(root, review_mode)
    link = parse_link(target)
    if link and link[0] == "commit":
        return resolve_commit(root, *link[1:])
    if link and link[0] in ISSUE_CLI:
        kind, host, path, n = link
        return resolve_issue(root, kind, host, path, n)
    if link:
        kind, host, path, n = link
        return resolve_mr(root, kind, path, n, remote_for(root, host, path), host)
    if "..." in target:
        b, h = target.split("...", 1)
        old, head = out(root, "merge-base", b or "HEAD", h or "HEAD"), out(root, "rev-parse", h or "HEAD")
        return Target(old, head, target, span(root, target, old, head))
    if ".." in target:
        b, h = target.split("..", 1)
        old, head = out(root, "rev-parse", b or "HEAD"), out(root, "rev-parse", h or "HEAD")
        return Target(old, head, target, span(root, target, old, head))
    return resolve_bare(root, target)
