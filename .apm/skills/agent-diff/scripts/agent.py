"""Текстовый протокол агента: разбор stdin, команды --next и --reply, блок `◆ agent-diff #N` и JSON ответов.

Операции, которые меняют каталог, идут через ServerClient: в проде это HttpClient, а в тестах —
InProcessClient поверх ReviewSession, поэтому весь протокол проверяется без подпроцессов."""

import contextlib
import json
import shlex
import time

import catalog
import discussions
import external
from client import SERVER_GONE, TOOL, HttpClient
from session import Timings, refresh_external_threads

# Состояния ответов --next и --reply: по ним агент решает, что делать дальше
STATE_MESSAGES = "messages"
STATE_EMPTY = "empty"
STATE_DONE = "done"
STATE_SUPERSEDED = "superseded"
STATE_WAITING = "waiting"

# Длинное сообщение целиком лежит в journal.jsonl: в выводе агенту хватает начала
MESSAGE_CODE_LINES = 40
# Ответ в треде напоминает агенту его последний ответ в нём: начала хватает, чтобы узнать разговор
REPLY_LINES = 5
# Сколько next ждёт сообщений без --wait, прежде чем выйти пустым: обычный вызов шелла у Codex ограничен
# 5 минутами, а висящую дольше команду харнесс убил бы, не дав ей сказать, что делать дальше.
# Фоновой команде SKILL.md велит --wait 540: каждый её выход будит агента, а фон у Kimi Code по умолчанию
# живёт 10 минут, у Claude Code — 30
NEXT_WAIT = 240


def wait_arg(wait):
    """Ключ --wait для команд, которые next и reply печатают агенту: цикл ждёт так же долго, как начатый."""
    return "" if wait is None else f" --wait {wait:g}"


def parse_annotate_stdin(raw):
    """Разбирает stdin команды --annotate: JSON-массив операций или JSONL (по операции на строку)."""
    text = raw.strip()
    if not text:
        raise catalog.AnnotateError(["stdin: нет операций"])
    if text.startswith("["):
        try:
            ops = json.loads(text)
        except json.JSONDecodeError as e:
            raise catalog.AnnotateError([f"stdin: невалидный JSON (строка {e.lineno}, столбец {e.colno})"]) from None
        if not isinstance(ops, list):
            raise catalog.AnnotateError(["stdin: ожидался JSON-массив или JSONL"])
        return ops
    ops = []
    lines = [line for line in text.splitlines() if line.strip()]
    for idx, line in enumerate(lines, 1):
        try:
            ops.append(json.loads(line))
        except json.JSONDecodeError as e:
            # Одиночный многострочный JSON-объект на stdin тоже принимаем
            if len(lines) > 1 and text.startswith("{"):
                with contextlib.suppress(json.JSONDecodeError):
                    obj = json.loads(text)
                    if isinstance(obj, dict):
                        return [obj]
            raise catalog.AnnotateError([f"stdin строка {idx}: невалидный JSON (столбец {e.colno})"]) from None
    return ops


def annotate(path, ops, client=None):
    """Отправляет пачку операций --annotate серверу (будит его, если спит) и возвращает ответ с выданными #N."""
    client = client if client is not None else HttpClient()
    res = client.post(path, "annotate", {"ops": ops}, wake=True)
    ids = res.get("ids") or []
    shown = ", ".join(f"#{i}" for i in ids)
    display = f"аннотация записана: {shown}" if shown else "аннотация записана"
    return {**res, "display": display}


def delete_message(path, message_id, client=None):
    """Удаляет сообщение агента #message_id вместе с тредом через сервер."""
    client = client if client is not None else HttpClient()
    client.post(path, "delete", {"id": message_id}, wake=True)
    return {"deleted": message_id, "display": f"сообщение #{message_id} удалено"}


def ask_question(path, text, file=None, side=None, line=None, client=None):
    """Записывает вопрос агента через сервер и возвращает ответ команды --ask."""
    client = client if client is not None else HttpClient()
    res = client.post(path, "ask", {"text": text, "path": file, "side": side, "line": line}, wake=True)
    qid = res["id"]
    return {
        "id": qid,
        "text": res["text"],
        "display": f"вопрос #{qid} записан — он на странице, ответ придёт в --next",
    }


def withdraw_question(path, question_id, client=None):
    """Снимает вопрос агента #question_id (статус resolved) через сервер."""
    client = client if client is not None else HttpClient()
    client.post(path, "withdraw", {"id": question_id}, wake=True)
    return {"question": question_id, "display": f"вопрос #{question_id} снят"}


def last_agent_reply(journal, root_id, before_id):
    """Последний ответ агента в треде root_id до сообщения before_id или None."""
    texts = [
        m["text"]
        for m in journal.active_messages()
        if m.get("author") == "agent"
        and m.get("origin") == "agent_reply"
        and m.get("thread") == root_id
        and m["id"] < before_id
    ]
    return texts[-1] if texts else None


def wants_reply(r):
    """Сообщение с комментарием или картинками ждёт ответа агента, а просьба о повторном анализе — нет."""
    return r.get("kind") != discussions.REANALYZE and (r.get("text") is not None or bool(r.get("images")))


def prepare_cmd(path):
    """Команда --prepare повторного анализа: те же цель и пороги, что у разбора path, и тот же каталог.
    По памяти агент мог бы их спутать, а --prepare без каталога положил бы данные мимо страницы.
    None — разбор не живой: повторного анализа у него нет."""
    cfg = catalog.read_analysis(path).get("live")
    if not cfg:
        return None
    args = [TOOL]
    args += ["-M", str(cfg["renames"]), "--min-lines", str(cfg["min_lines"]), "--prepare", path]
    # Вычитка — те же файлы и маски, что у первого разбора; пути после `--`, чтобы имя файла не стало ключом
    if cfg.get("doc") is not None:
        args += ["--doc", "--", *cfg["doc"]]
    elif cfg.get("review"):
        args.append("--review")
    elif cfg.get("target"):
        # Исходная цель разбора: без неё повторный анализ взял бы рабочее дерево
        args.append(cfg["target"])
    return f"cd {shlex.quote(cfg['root'])} && {shlex.join(args)}"


def quoted(text, source):
    """Строки текста агента для блока: первые REPLY_LINES, а об остальном — где их прочесть."""
    lines = text.split("\n")
    out = [f"  🤖 {line}" for line in lines[:REPLY_LINES]]
    if len(lines) > REPLY_LINES:
        out.append(f"  🤖 … ещё {len(lines) - REPLY_LINES} строк — {source}")
    return out


_AGENT_ORIGIN_LABELS = {
    "agent_question": ("вопрос", "твой"),
    "annotation_group": ("описание группы", "твоё"),
    "annotation_summary": ("summary", "твоё"),
    "annotation": ("комментарий", "твой"),
}


def external_thread_of(path, r, journal):
    """Внешний тред импортированного обсуждения, к которому относится сообщение r: (id, запись) или None."""
    root_id = discussions.of_message(r)
    root = journal.messages.get(root_id) or r
    ext_id = root.get("external_id") or r.get("external_id")
    if not ext_id:
        return None
    thread = next((t for t in catalog.read_threads(path) if t.get("external_id") == ext_id), None)
    return ext_id, thread


def publish_cmd(path, external_id):
    """Команда публикации ответа в существующий тред PR/MR: текст агент подаёт в stdin."""
    return f"{TOOL} --publish {shlex.quote(path)} --external-id {shlex.quote(external_id)}"


def external_lines(path, ext_id, thread):
    """Строки блока агента о внешнем треде: источник, ссылка, первые сообщения и команда ответа."""
    source = "GitHub" if ext_id.startswith("gh:") else "GitLab"
    lines = [f"  внешний тред {source}: {thread.get('url')}" if thread and thread.get("url") else ""]
    for msg in ((thread or {}).get("messages") or [])[:3]:
        body = (msg.get("body") or "").split("\n")[0][:300]
        lines.append(f"  {msg.get('author') or '?'}: {body}")
    lines.append(f"  ответ в PR/MR: {publish_cmd(path, ext_id)}")
    return [line for line in lines if line]


def message_block(path, r, journal, wait=None):
    """Блок `◆ agent-diff #N` сообщения r для агента; journal — состояние журнала, для тредов;
    wait — --wait, с которым ждёт команда ответа."""
    # Выделенный фрагмент точнее строк: он и печатается, когда он есть
    if r.get("fragment") is not None:
        lines = r["fragment"].split("\n")
    elif r.get("code") is not None:
        lines = (r["code"] or "").split("\n")
    else:
        lines = None
    # Тред без якоря — без стороны и строк: слова None в заголовке нет
    where = "" if r.get("side") is None else str(r["side"])
    # У сообщения без строк — файл удалён между снимками — только сторона, как where на странице
    if r.get("start") is not None and where:
        where += f":{r['start']}" + (f"–{r.get('end')}" if r.get("end") != r["start"] else "")
    # Правые строки сообщения — на снимке, который показывала страница: после правок он новее
    # разобранного, а левые всегда на базе разбора
    where += f" · снимок {r['snapshot'][:10]}" if r.get("snapshot") and r.get("side") == "new" else ""
    thread = r.get("thread")
    source = catalog.journal_file(path)

    if r.get("kind") == discussions.FEEDBACK:
        # Обращение к владельцу скилла: у сообщения нет ни файла, ни строк — заголовок называет её вид.
        # direct — человек выбрал отправку сразу в issue, черновик на просмотр не нужен; в ответе треда
        # флаг смысла не имеет — там уже есть черновик, о котором идёт речь
        direct = r.get("direct") and thread is None
        out_ = [f"◆ agent-diff #{r['id']} · фидбек" + (" · сразу в issue" if direct else "")]
    elif r.get("kind") == discussions.REANALYZE:
        # Просьба без строк и комментария: агенту хватает её названия и команды разбора
        out_ = [f"◆ agent-diff #{r['id']} · повторный анализ", "  человек просит разобрать рабочее дерево заново"]
        cmd = prepare_cmd(path)
        if cmd:
            out_.append(f"  разобрать заново: {cmd}")
    elif thread is not None:
        root = journal.messages.get(thread)
        if root is not None and root.get("author") == "agent":
            kind, owner = _AGENT_ORIGIN_LABELS.get(root.get("origin"), ("сообщение", "твоё"))
            anchor = " ".join(x for x in (r.get("path"), where) if x)
            out_ = [f"◆ agent-diff #{r['id']} · ответ на {kind} #{thread}" + (f" · {anchor}" if anchor else "")]
            out_.append(f"  {owner} {kind}:")
            out_ += quoted(root.get("text", ""), f"#{thread} в {source}")
        elif discussions.feedback_root(r, journal.messages):
            out_ = [f"◆ agent-diff #{r['id']} · фидбек · ответ в треде #{thread}"]
        else:
            anchor = " ".join(x for x in (r.get("path"), where) if x)
            out_ = [f"◆ agent-diff #{r['id']} · ответ в треде #{thread}" + (f" · {anchor}" if anchor else "")]
        answer = last_agent_reply(journal, thread, r["id"])
        if answer:
            out_.append("  твой последний ответ в треде:")
            out_ += quoted(answer, f"в {source}")
    else:
        anchor = " ".join(x for x in (r.get("path"), where) if x)
        out_ = [f"◆ agent-diff #{r['id']}" + (f" · {anchor}" if anchor else "")]
        if lines is not None:
            out_ += [f"  │ {line}" for line in lines[:MESSAGE_CODE_LINES]]
            if len(lines) > MESSAGE_CODE_LINES:
                out_.append(f"  │ … ещё {len(lines) - MESSAGE_CODE_LINES} строк — #{r['id']} в {source}")
    ext = external_thread_of(path, r, journal)
    if ext is not None:
        out_ += external_lines(path, *ext)
    if wants_reply(r):
        if r.get("text"):
            out_.append(f"  комментарий: {r['text']}")
        images = r.get("images") or []
        if images:
            out_.append("  изображения:")
            out_ += [f"  {catalog.stored_image_file(path, img['file'])}" for img in images]
        # Номер ответа — этого блока, а не треда: ответ закрывает в unanswered только это сообщение
        out_.append(f"  ответ — текст в stdin: {reply_cmd(path, r['id'], wait)}")
    return "\n".join(out_)


def next_cmd(path, wait=None):
    """Команда ожидания в ответе --next: цикл ждёт так же долго, как начатый."""
    return f"{TOOL} --next {path}{wait_arg(wait)}"


def reply_cmd(path, message_id, wait=None):
    """Команда ответа на сообщение: та же, что стоит строкой «ответ — текст в stdin» блока."""
    return f"{TOOL} --reply {path} {message_id}{wait_arg(wait)}"


def message(path, r, journal, wait=None):
    """Сообщение ответа --next: данные строки и команда, которой на него отвечают."""
    item = {
        "id": r["id"],
        "path": r.get("path"),
        "side": r.get("side"),
        "start": r.get("start"),
        "end": r.get("end"),
        "code": r.get("code"),
        "comment": r.get("text"),
    }
    # Вид треда: у ответа в треде фидбека своего kind нет, но агент должен видеть, куда он отвечает
    kind = r.get("kind") or (discussions.FEEDBACK if discussions.feedback_root(r, journal.messages) else None)
    if kind is not None:
        item["kind"] = kind
    if kind == discussions.FEEDBACK and r.get("direct"):
        item["direct"] = True
    for key in ("start_col", "end_col", "fragment", "thread", "snapshot"):
        if r.get(key) is not None:
            item[key] = r[key]
    images = r.get("images") or []
    if images:
        item["images"] = [catalog.stored_image_file(path, img["file"]) for img in images]
    ext = external_thread_of(path, r, journal)
    if ext is not None:
        ext_id, thread = ext
        item["external_id"] = ext_id
        item["source"] = "github" if ext_id.startswith("gh:") else "gitlab"
        if thread and thread.get("url"):
            item["external_url"] = thread["url"]
        item["publish_cmd"] = publish_cmd(path, ext_id)
    if wants_reply(r):
        item["reply_cmd"] = reply_cmd(path, r["id"], wait)
    return item


def _mark_delivered(path, last_id, client):
    """Фиксирует delivered через сервер (единая точка записи journal.jsonl)."""
    with contextlib.suppress(FileNotFoundError, OSError):
        client.post(path, "deliver", {"id": last_id}, wake=False)


def next_messages(path, wait=None, client=None, timings=None):
    """Ждёт сообщения человека, которые агент ещё не получил (id > delivered), и возвращает ответ --next."""
    client = client if client is not None else HttpClient()
    timings = timings if timings is not None else Timings()
    me = catalog.take_wait(path)
    deadline = time.time() + (NEXT_WAIT if wait is None else wait)
    while True:
        catalog.touch_alive(path)
        # Под замком: прежний вызов, ещё не заметивший нового, не напечатает то же сообщение второй раз
        with catalog.next_lock(path):
            if not catalog.owns_wait(path, me):
                return {
                    "state": STATE_SUPERSEDED,
                    "messages": [],
                    "display": "ожидание перешло к новому вызову --next или --reply: этот вышел, звать заново не нужно",
                    "next_cmd": None,
                }
            journal = catalog.load_journal(path)
            seen = journal.delivered
            fresh = [r for r in journal.human_messages() if r["id"] > seen]
            if fresh:
                blocks = [message_block(path, r, journal, wait) for r in fresh]
                blocks.append(
                    "ждать следующих: ответ на последнее сообщение ждёт сам, а без строки «ответ — текст в stdin» — "
                    f"{next_cmd(path, wait)}"
                )
                _mark_delivered(path, fresh[-1]["id"], client)
                return {
                    "state": STATE_MESSAGES,
                    "messages": [message(path, r, journal, wait) for r in fresh],
                    "display": "\n".join(blocks),
                    "next_cmd": next_cmd(path, wait),
                }
        # Сообщения уже напечатаны: последний комментарий перед закрытием страницы не теряется
        if not client.has_server(path):
            return {
                "state": STATE_DONE,
                "messages": [],
                "display": "разбор окончен: страница закрыта",
                "next_cmd": None,
            }
        if time.time() >= deadline:
            if client.is_gone(path):
                return {
                    "state": STATE_DONE,
                    "messages": [],
                    "display": f"разбор окончен: {SERVER_GONE}",
                    "next_cmd": None,
                }
            return {
                "state": STATE_EMPTY,
                "messages": [],
                "display": f"сообщений нет — ждать дальше: {next_cmd(path, wait)}",
                "next_cmd": next_cmd(path, wait),
            }
        time.sleep(timings.listen_poll)


def publish(path, text, thread=None, external_id=None, file=None, side=None, line=None, client=None):
    """Публикует текст в PR/MR и обновляет импортированные треды.

    Ответ в тред ищется по внешнему id корня локальной переписки (--thread N) или приходит готовым
    (--external-id ID); без них текст становится новым inline-комментарием к файлу и строке."""
    client = client if client is not None else HttpClient()
    m = catalog.read_analysis(path)
    review = m.get("review")
    if not review:
        raise ValueError("разбор не по PR/MR — публиковать некуда")
    if thread is not None:
        journal = catalog.load_journal(path)
        msg = journal.messages.get(thread)
        if msg is None or journal.is_deleted(thread):
            raise ValueError(f"нет сообщения #{thread} или оно удалено")
        root = journal.messages.get(msg["thread"]) if msg.get("thread") is not None else msg
        external_id = (root or msg).get("external_id") or msg.get("external_id")
        if not external_id:
            file, side, line = msg.get("path"), msg.get("side"), msg.get("start")
    root_dir = m.get("root") or ((m.get("live") or {}).get("root"))
    if not root_dir:
        raise ValueError("в карте нет корня репозитория — запустите --prepare заново")
    res, warning = external.publish_comment(
        root_dir,
        review,
        text,
        path=file,
        side=side,
        line=line,
        external_id=external_id,
        head=m.get("head"),
    )
    if res is None:
        raise ValueError(warning or "комментарий не опубликован")
    # Открытая страница получает новый тред сразу; без сервера файл обновляется здесь же
    try:
        client.post(path, "refresh-threads", {}, wake=False)
    except (OSError, ValueError):
        with contextlib.suppress(Exception):
            refresh_external_threads(path)
    return res


def send_reply(path, message_id, text, wait=None, client=None, timings=None):
    """Ответ агента на любое неудалённое сообщение #message_id через сервер; возвращает ответ команды --reply."""
    client = client if client is not None else HttpClient()
    res = client.post(path, "reply", {"id": message_id, "text": text}, wake=True)
    reply_id = res["id"]
    waiting = unanswered(path)
    if waiting:
        return {
            "id": reply_id,
            "replied": message_id,
            "state": STATE_WAITING,
            "messages": [],
            "display": f"ответ #{reply_id} на #{message_id} на странице\n"
            f"ждут ответа: {', '.join(f'#{i}' for i in waiting)} — ответ на последнее ждёт следующих сообщений",
            "next_cmd": None,
        }
    payload = next_messages(path, wait, client=client, timings=timings)
    payload["id"] = reply_id
    payload["replied"] = message_id
    payload["display"] = f"ответ #{reply_id} на #{message_id} на странице\n" + payload["display"]
    return payload


def unanswered(path):
    """Номера сообщений человека, которые агент получил и которые ждут его ответа, а он ещё не ответил.

    Ответ агента с reply_to=N закрывает в unanswered только конкретное #N."""
    journal = catalog.load_journal(path)
    delivered = journal.delivered
    answered = {
        m.get("reply_to")
        for m in journal.active_messages()
        if m.get("author") == "agent" and m.get("origin") == "agent_reply"
    }
    return [
        m["id"] for m in journal.human_messages() if m["id"] <= delivered and wants_reply(m) and m["id"] not in answered
    ]
