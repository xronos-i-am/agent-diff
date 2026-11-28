"""Обсуждения PR/MR: импорт открытых inline-тредов, их слияние при обновлении и публикация комментариев.

Модуль знает API GitHub и GitLab, ходит в каталог разметки за threads.json и журналом, а сеть и CLI
держит за своим адаптером: нет gh, glab или доступа — импорт пропускается с предупреждением, а страница
живёт дальше. Вызов CLI — инжектируемый адаптер runner: тесты подменяют его, не подкладывая скрипт gh в PATH.
"""

import contextlib
import shutil
import subprocess
import urllib.parse

import catalog
import discussions
from patch import side_lines
from resolve import parse_pages

# Курсорная пагинация reviewThreads: первая сотня тредов и первая сотня сообщений в каждом
GH_THREADS = (
    "query($owner:String!,$name:String!,$number:Int!,$cursor:String){"
    "repository(owner:$owner,name:$name){pullRequest(number:$number){"
    "reviewThreads(first:100,after:$cursor){pageInfo{hasNextPage endCursor}"
    "nodes{id isResolved isOutdated path line originalLine diffSide subjectType "
    "comments(first:100){nodes{id databaseId author{login __typename} body createdAt url}}}}}}}"
)
GH_REPLY = (
    "mutation($id:ID!,$body:String!){"
    "addPullRequestReviewThreadReply(input:{pullRequestReviewThreadId:$id,body:$body})"
    "{comment{url}}}"
)


def run_cli(root, cmd):
    """Запускает gh или glab в корне репозитория: (разобранный JSON, предупреждение); одно из двух — None."""
    if not shutil.which(cmd[0]):
        return None, f"нет {cmd[0]} — обсуждения PR/MR не импортированы"
    r = subprocess.run(cmd, cwd=root, capture_output=True, text=True, check=False)
    if r.returncode != 0:
        detail = (r.stderr or r.stdout).strip().splitlines()
        text = detail[-1] if detail else f"код {r.returncode}"
        return None, f"{cmd[0]} не вернул обсуждения: {text}"
    try:
        return parse_pages(r.stdout), None
    except ValueError:
        return None, f"{cmd[0]} ответил не JSON — обсуждения PR/MR не импортированы"


def _run(root, cmd, runner=None):
    """Вызов CLI через адаптер runner: в проде run_cli, в тестах — подменный."""
    return (runner or run_cli)(root, cmd)


def source_of(ext_id):
    """Провайдер внешнего id: github или gitlab."""
    return "github" if ext_id.startswith(discussions.GITHUB) else "gitlab"


def label_of(ext_id):
    """Человеческое имя провайдера для строк агента: GitHub или GitLab."""
    return "GitHub" if ext_id.startswith(discussions.GITHUB) else "GitLab"


def index_threads(threads):
    """Внешние треды по external_id: формат пачки --next читает файл один раз, а не на каждое сообщение."""
    return {t.get("external_id"): t for t in threads or [] if t.get("external_id")}


def _api(kind, host):
    if kind == "pr":
        return ["gh", "api", *(["--hostname", host] if host and host != "github.com" else []), "graphql"]
    return ["glab", "api"] + (["--hostname", host] if host else [])


def _repo(review):
    return review.get("repo") or ""


def _review_url(review):
    host, repo, n = review.get("host") or "", _repo(review), review.get("number")
    if review.get("kind") == "pr":
        return f"https://{host}/{repo}/pull/{n}"
    return f"https://{host}/{repo}/-/merge_requests/{n}"


def _github_page(root, review, cursor=None, runner=None):
    owner, _, name = _repo(review).partition("/")
    cmd = [*_api("pr", review.get("host")), "-f", f"query={GH_THREADS}"]
    cmd += ["-f", f"owner={owner}", "-f", f"name={name}", "-F", f"number={int(review['number'])}"]
    if cursor:
        cmd += ["-f", f"cursor={cursor}"]
    return _run(root, cmd, runner)


def _github_is_bot(comment):
    author = comment.get("author") or {}
    return author.get("__typename") == "Bot" or str(author.get("login") or "").endswith("[bot]")


def github_threads(data, review):
    """Нормализует открытые inline-треды из ответов GraphQL; боты и resolved отбрасываются."""
    page = data or {}
    for key in ("data", "repository", "pullRequest", "reviewThreads"):
        page = (page or {}).get(key)
    page = page or {}
    nodes = page.get("nodes") or []
    result = []
    for node in nodes:
        if node.get("isResolved") or node.get("subjectType") not in (None, "LINE"):
            continue
        if node.get("path") is None:
            continue
        comments = [c for c in ((node.get("comments") or {}).get("nodes") or []) if not _github_is_bot(c)]
        if not comments:
            continue
        first = comments[0]
        side = "old" if node.get("diffSide") == "LEFT" else "new"
        # Актуальная строка треда — line; originalLine нужна только когда line уже нет
        line = node.get("line") if node.get("line") is not None else node.get("originalLine")
        result.append(
            {
                "external_id": f"{discussions.GITHUB}{node['id']}",
                "source": "github",
                "url": first.get("url") or _review_url(review),
                "path": node.get("path"),
                "old_path": None,
                "side": side,
                "line": line,
                "outdated": bool(node.get("isOutdated")) or line is None,
                "resolved_externally": False,
                "lost": False,
                "reply_target": node["id"],
                "messages": [
                    {
                        "id": str(c.get("databaseId") or c.get("id") or ""),
                        "author": (c.get("author") or {}).get("login") or "?",
                        "body": c.get("body") or "",
                        "created_at": c.get("createdAt") or "",
                        "url": c.get("url") or "",
                    }
                    for c in comments
                ],
            }
        )
    return result, page.get("pageInfo") or {}


def _gitlab_is_bot(note):
    author = note.get("author") or {}
    return bool(author.get("bot") or author.get("type") == "Bot" or note.get("system"))


def _gl_position(note):
    pos = note.get("position") or {}
    if not pos or pos.get("position_type") not in (None, "text"):
        return None
    return pos


def gitlab_threads(data, review):
    """Нормализует открытые inline-дискуссии GitLab; боты, системные заметки и resolved отбрасываются."""
    notes = []
    for discussion in data or []:
        all_notes = discussion.get("notes") or []
        if not all_notes:
            continue
        first = all_notes[0]
        if any(note.get("resolved") for note in all_notes if not note.get("system")):
            continue
        pos = _gl_position(first)
        if pos is None:
            continue
        visible = [n for n in all_notes if not _gitlab_is_bot(n)]
        if not visible:
            continue
        side = "old" if pos.get("new_line") is None and pos.get("old_line") is not None else "new"
        line = pos.get("new_line") if side == "new" else pos.get("old_line")
        path = pos.get("new_path") or pos.get("old_path")
        if pos.get("deleted_file"):
            side, line = "old", pos.get("old_line")
        n = review["number"]
        host = review.get("host") or ""
        repo = _repo(review)
        discussion_id = discussion.get("id")
        notes.append(
            {
                "external_id": f"{discussions.GITLAB}{discussion_id}",
                "source": "gitlab",
                "url": f"https://{host}/{repo}/-/merge_requests/{n}#note_{first.get('id')}",
                "path": path,
                "old_path": pos.get("old_path"),
                "side": side,
                "line": line,
                "outdated": line is None,
                "resolved_externally": False,
                "lost": False,
                "reply_target": discussion_id,
                "messages": [
                    {
                        "id": str(note.get("id") or ""),
                        "author": (note.get("author") or {}).get("username") or "?",
                        "body": note.get("body") or "",
                        "created_at": note.get("created_at") or "",
                        "url": f"https://{host}/{repo}/-/merge_requests/{n}#note_{note.get('id')}",
                    }
                    for note in visible
                ],
            }
        )
    return notes


def _find_file(files, thread):
    """Файл разбора по паре путей треда: переименование ищется по старому и новому пути."""
    wanted = {p for p in (thread.get("path"), thread.get("old_path")) if p}
    for f in files or []:
        if wanted & {p for p in (f.get("old"), f.get("new")) if p}:
            return f
    return None


def anchor_threads(files, threads):
    """Привязывает треды к файлам разбора: нет файла — осиротевший, нет строки в патче — в шапку файла."""
    for thread in threads:
        f = _find_file(files, thread)
        if f is None:
            thread["lost"] = True
            thread["line"] = None
            continue
        thread["lost"] = False
        target = f.get("new") if thread.get("side") == "new" else f.get("old")
        if target:
            thread["path"] = target
        line = thread.get("line")
        if thread.get("outdated") or line is None:
            thread["outdated"] = True
            thread["line"] = None
            continue
        if line not in side_lines(f.get("patch") or "").get(thread.get("side"), ()):
            thread["outdated"] = True
            thread["line"] = None
    return threads


def fetch_threads(root, review, files=None, *, runner=None):
    """Открытые inline-треды PR/MR: (список, предупреждение) или (None, предупреждение) без CLI и сети."""
    if not review:
        return None, "разбор не по PR/MR — обсуждения не импортированы"
    kind = review.get("kind")
    if kind == "pr":
        threads, cursor = [], None
        while True:
            data, warning = _github_page(root, review, cursor, runner)
            if data is None:
                return None, warning
            page_threads, info = github_threads(data, review)
            threads += page_threads
            if not info.get("hasNextPage") or not info.get("endCursor"):
                break
            cursor = info["endCursor"]
    elif kind == "mr":
        project = urllib.parse.quote(_repo(review), safe="")
        cmd = [
            *_api("mr", review.get("host")),
            f"projects/{project}/merge_requests/{review['number']}/discussions",
            "--paginate",
        ]
        data, warning = _run(root, cmd, runner)
        if data is None:
            return None, warning
        threads = gitlab_threads(data, review)
    else:
        return None, f"неизвестный вид PR/MR {kind!r}"
    return anchor_threads(files or [], threads), None


def merge_threads(existing, fetched):
    """Свежие треды по external_id, а исчезнувшие из открытых остаются с пометкой «решён в PR/MR»."""
    existing = existing or []
    fresh_ids = {thread["external_id"] for thread in fetched}
    merged = [dict(thread) for thread in fetched]
    for old in existing:
        if old.get("external_id") in fresh_ids:
            continue
        kept = dict(old)
        kept["resolved_externally"] = True
        merged.append(kept)
    return merged


def _review_context(path, error="разбор не по PR/MR — обновлять нечего"):
    """Контекст обсуждений PR/MR из карты: (review, корень репозитория, файлы, голова снимка).

    error — текст ошибки для разбора не по PR/MR: у обновления и публикации он свой."""
    m = catalog.read_analysis(path)
    review = m.get("review")
    if not review:
        raise ValueError(error)
    root = m.get("root") or ((m.get("live") or {}).get("root"))
    if not root:
        raise ValueError("в карте нет корня репозитория — запустите --prepare заново")
    return review, root, m.get("files"), m.get("head")


def import_threads(path, root, review, files, *, runner=None):
    """Импорт обсуждений при --prepare: (слитый список, предупреждение).

    Сеть идёт вне замка; при сбое threads.json не трогается вовсе, поэтому прежние треды остаются."""
    threads, warning = fetch_threads(root, review, files, runner=runner)
    if threads is None:
        return None, warning
    _, merged = catalog.update_threads(path, lambda old: merge_threads(old, threads))
    return merged, None


def refresh_threads(path, *, runner=None):
    """Перечитывает открытые треды PR/MR, сливает их с threads.json и возвращает счётчики и предупреждение."""
    review, root, files, _head = _review_context(path)
    fetched, warning = fetch_threads(root, review, files, runner=runner)
    if fetched is None:
        return {"added": 0, "updated": 0, "resolved": 0, "total": 0, "warning": warning}
    old, merged = catalog.update_threads(path, lambda current: merge_threads(current, fetched))
    old_ids = {t.get("external_id") for t in old}
    fresh_ids = {t.get("external_id") for t in fetched}
    added = [t for t in fetched if t.get("external_id") not in old_ids]
    resolved = [t for t in old if t.get("external_id") not in fresh_ids and not t.get("resolved_externally")]
    return {
        "added": len(added),
        "updated": len(fetched) - len(added),
        "resolved": len(resolved),
        "total": len(merged),
        "warning": warning,
    }


def _publish_github(root, review, text, path, side, line, external_id, head, runner=None):
    host = review.get("host")
    api = _api("pr", host)
    if external_id:
        node = external_id.removeprefix(discussions.GITHUB)
        cmd = [
            *api,
            "-f",
            f"query={GH_REPLY}",
            "-f",
            f"id={node}",
            "-f",
            f"body={text}",
        ]
        data, warning = _run(root, cmd, runner)
        if data is None:
            return None, warning
        comment = (((data.get("data") or {}).get("addPullRequestReviewThreadReply") or {}).get("comment")) or {}
        url = comment.get("url") or _review_url(review)
        return {"url": url, "display": f"ответ в треде PR/MR опубликован: {url}"}, None
    api_rest = ["gh", "api", *(["--hostname", host] if host and host != "github.com" else [])]
    cmd = [
        *api_rest,
        "--method",
        "POST",
        f"repos/{_repo(review)}/pulls/{review['number']}/comments",
        "-f",
        f"body={text}",
        "-f",
        f"path={path}",
        "-F",
        f"line={int(line)}",
        "-f",
        f"side={'LEFT' if side == 'old' else 'RIGHT'}",
    ]
    if head:
        cmd += ["-f", f"commit_id={head}"]
    data, warning = _run(root, cmd, runner)
    if data is None:
        return None, warning
    url = (data or {}).get("html_url") or _review_url(review)
    return {"url": url, "display": f"комментарий в PR опубликован: {url}"}, None


def _gitlab_diff_refs(root, review, runner=None):
    project = urllib.parse.quote(_repo(review), safe="")
    data, warning = _run(
        root, [*_api("mr", review.get("host")), f"projects/{project}/merge_requests/{review['number']}"], runner
    )
    if data is None:
        return None, warning
    data = data or {}
    return data.get("diff_refs") or (data if "base_sha" in data else {}), None


def _publish_gitlab(root, review, text, path, side, line, external_id, head, runner=None):
    project = urllib.parse.quote(_repo(review), safe="")
    base = f"projects/{project}/merge_requests/{review['number']}"
    if external_id:
        discussion = external_id.removeprefix(discussions.GITLAB)
        cmd = [
            *_api("mr", review.get("host")),
            "--method",
            "POST",
            f"{base}/discussions/{discussion}/notes",
            "-f",
            f"body={text}",
        ]
        data, warning = _run(root, cmd, runner)
        if data is None:
            return None, warning
        note_id = (data or {}).get("id")
        url = f"{_review_url(review)}#note_{note_id}" if note_id else _review_url(review)
        return {"url": url, "display": f"ответ в треде MR опубликован: {url}"}, None
    refs, warning = _gitlab_diff_refs(root, review, runner)
    if refs is None:
        return None, warning
    pos = {
        "base_sha": refs.get("base_sha") or "",
        "head_sha": refs.get("head_sha") or head or "",
        "start_sha": refs.get("start_sha") or refs.get("base_sha") or "",
        "position_type": "text",
        "new_path": path,
    }
    if side == "old":
        pos["old_path"] = path
        pos["old_line"] = int(line)
    else:
        pos["new_line"] = int(line)
    cmd = [*_api("mr", review.get("host")), "--method", "POST", f"{base}/discussions", "-f", f"body={text}"]
    for key, value in pos.items():
        cmd += ["--raw-field", f"position[{key}]={value}"]
    data, warning = _run(root, cmd, runner)
    if data is None:
        return None, warning
    note_id = (((data or {}).get("notes") or [{}])[0]).get("id")
    url = f"{_review_url(review)}#note_{note_id}" if note_id else _review_url(review)
    return {"url": url, "display": f"комментарий в MR опубликован: {url}"}, None


def publish_comment(root, review, text, path=None, side=None, line=None, external_id=None, head=None, runner=None):
    """Публикует новый inline-комментарий или ответ в существующий тред: ({url, display}, предупреждение)."""
    if not review:
        return None, "разбор не по PR/MR — публиковать некуда"
    if not isinstance(text, str) or not text.strip():
        return None, "пустой текст комментария"
    if external_id is not None and not discussions.is_external_id(external_id):
        return None, f"некорректный внешний id треда {external_id!r}: ждали gh:<id> или gl:<id>"
    if not external_id and (path is None or line is None):
        return None, "для нового комментария нужны файл и сторона со строкой диффа"
    if review.get("kind") == "pr":
        return _publish_github(root, review, text, path, side, line, external_id, head, runner)
    if review.get("kind") == "mr":
        return _publish_gitlab(root, review, text, path, side, line, external_id, head, runner)
    return None, f"неизвестный вид PR/MR {review.get('kind')!r}"


def _thread_target(journal, thread):
    """Цель --thread: (внешний id или None, якорь (файл, сторона, строка) для локального треда).

    Внешний id берётся с корня переписки и с самого сообщения; у ответа в локальном треде своего якоря
    нет — он берётся с корня переписки, с фолбэком на сообщение."""
    msg = journal.messages.get(thread)
    if msg is None or journal.is_deleted(thread):
        raise ValueError(f"нет сообщения #{thread} или оно удалено")
    root = journal.messages.get(msg["thread"]) if msg.get("thread") is not None else msg
    root = root or msg
    external_id = root.get("external_id") or msg.get("external_id")
    if external_id:
        return external_id, None
    anchor = tuple(root.get(key) if root.get(key) is not None else msg.get(key) for key in ("path", "side", "start"))
    return None, anchor


def publish(
    path,
    text,
    *,
    thread=None,
    external_id=None,
    file=None,
    side=None,
    line=None,
    client=None,
    runner=None,
):
    """Публикует текст в PR/MR и обновляет импортированные треды.

    Ответ в тред ищется по внешнему id корня локальной переписки (--thread N) или приходит готовым
    (--external-id ID); без них текст становится новым inline-комментарием к файлу и строке."""
    review, root, _files, head = _review_context(path, "разбор не по PR/MR — публиковать некуда")
    if thread is not None:
        external_id, anchor = _thread_target(catalog.load_journal(path), thread)
        if anchor is not None:
            file, side, line = anchor
    res, warning = publish_comment(
        root,
        review,
        text,
        path=file,
        side=side,
        line=line,
        external_id=external_id,
        head=head,
        runner=runner,
    )
    if res is None:
        raise ValueError(warning or "комментарий не опубликован")
    # Открытая страница получает новый тред сразу; без сервера файл обновляется здесь же.
    # Сбой обновления после успешной публикации не отменяет её: человеку важна ссылка на комментарий
    if client is not None:
        try:
            client.post(path, "refresh-threads", {}, wake=False)
            return res
        except (OSError, ValueError):
            pass
    with contextlib.suppress(Exception):
        refresh_threads(path, runner=runner)
    return res


def compact_threads(threads):
    """Компактная сводка открытых внешних тредов для агента при --prepare."""
    out = []
    for thread in threads or []:
        # Сводка — только открытые: зарезолвленный в PR/MR тред агенту дублировать незачем
        if thread.get("resolved_externally"):
            continue
        messages = thread.get("messages") or []
        first = messages[0] if messages else {}
        out.append(
            {
                "external_id": thread.get("external_id"),
                "source": thread.get("source"),
                "path": thread.get("path"),
                "side": thread.get("side"),
                "line": thread.get("line"),
                "outdated": bool(thread.get("outdated")),
                "author": first.get("author") or "",
                "text": (first.get("body") or "")[:500],
                "url": thread.get("url"),
            }
        )
    return out
