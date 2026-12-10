"""Текстовый протокол агента: разбор stdin, команды next и reply, блок `◆ agent-diff #N` и JSON ответов.

Операции, которые меняют каталог, идут через ServerClient: в проде это HttpClient, а в тестах —
InProcessClient поверх ReviewSession, поэтому весь протокол проверяется без подпроцессов."""

import contextlib
import shlex
import time

import catalog
import discussions
import external
from client import SERVER_GONE, TOOL, HttpClient, open_page
from gitcmd import OK
from session import Timings

# Состояния ответов next и reply: по ним агент решает, что делать дальше
STATE_MESSAGES = "messages"
STATE_EMPTY = "empty"
STATE_DONE = "done"
STATE_SUPERSEDED = "superseded"
STATE_WAITING = "waiting"


def done(display, page_closed=False):
    """Ответ разбора, который закончился: следующих сообщений не будет, окно само не возвращается."""
    payload = {"state": STATE_DONE, "messages": [], "display": display, "next_cmd": None}
    if page_closed:
        payload["page_closed"] = True
    return payload


# Длинное сообщение целиком лежит в journal.jsonl: в выводе агенту хватает начала
MESSAGE_CODE_LINES = 40
# Ответ в треде напоминает агенту его последний ответ в нём: начала хватает, чтобы узнать разговор
REPLY_LINES = 5


def wait_arg(wait):
    """Ключ --wait для команд, которые next и reply печатают агенту: цикл ждёт так же долго, как начатый.

    Без ограничения (`None` или `0`) подсказка ключа не несёт: следующее ожидание тоже не прерывается по времени."""
    return "" if wait is None or wait == 0 else f" --wait {wait:g}"


def annotate(path, ops, client=None):
    """Отправляет пачку операций annotate серверу (будит его, если спит) и возвращает ответ с выданными #N.

    Закрытая страница прекращает повторный анализ: сервер не будится и аннотация не пишется."""
    if catalog.page_closed(path):
        return {
            "page_closed": True,
            "display": "повторный анализ прекращён: страница закрыта",
        }
    client = client if client is not None else HttpClient()
    res = client.post(path, "annotate", {"ops": ops}, wake=True)
    ids = res.get("ids") or []
    shown = ", ".join(f"#{i}" for i in ids)
    display = f"аннотация записана: {shown}" if shown else "аннотация записана"
    return {**res, "display": display}


def delete_message(path, message_id, client=None):
    """Помечает сообщение агента #message_id удалённым через сервер: тред с живым ответом остаётся на странице."""
    client = client if client is not None else HttpClient()
    client.post(path, "delete", {"id": message_id}, wake=True)
    return {
        "deleted": message_id,
        "display": f"сообщение #{message_id} помечено удалённым",
    }


def ask_question(path, text, file=None, side=None, line=None, client=None):
    """Записывает вопрос агента через сервер и возвращает ответ команды ask.

    На закрытой странице вопрос не задаётся: сервер не будится, а агент спрашивает в чате."""
    if catalog.page_closed(path):
        return {
            "page_closed": True,
            "display": f"страница закрыта: вопрос не задан — задайте его в чате: {text}",
        }
    client = client if client is not None else HttpClient()
    res = client.post(path, "ask", {"text": text, "path": file, "side": side, "line": line}, wake=True)
    qid = res["id"]
    return {
        "id": qid,
        "text": res["text"],
        "display": f"вопрос #{qid} записан — он на странице, ответ придёт в next",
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
    """Команда `prepare` повторного анализа: те же цель и каталог, что у разбора path.
    По памяти агент мог бы их спутать, а `prepare` без --dir положил бы данные мимо страницы.
    None — разбор не живой: повторного анализа у него нет."""
    cfg = catalog.read_analysis(path).get("live")
    if not cfg:
        return None
    # --dir идёт до цели: после `--` (пути вычитки) разбор флагов уже не идёт
    args = [TOOL, "prepare", "--dir", path]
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


def external_thread_of(r, journal, threads):
    """Внешний тред импортированного обсуждения, к которому относится сообщение r: (id, запись) или None.

    threads — уже загруженные внешние треды по external_id: пачка next не перечитывает threads.json
    на каждое сообщение."""
    root = journal.root_of(r)
    ext_id = root.get("external_id") or r.get("external_id")
    if not ext_id:
        return None
    return ext_id, threads.get(ext_id)


def publish_cmd(path, external_id):
    """Команда публикации ответа в существующий тред PR/MR: текст агент подаёт в stdin."""
    return f"{TOOL} publish {shlex.quote(path)} --external-id {shlex.quote(external_id)}"


def external_lines(path, ext_id, thread):
    """Строки блока агента о внешнем треде: источник, ссылка, первые сообщения и команда ответа."""
    source = external.label_of(ext_id)
    lines = [f"  внешний тред {source}: {thread.get('url')}" if thread and thread.get("url") else ""]
    for msg in ((thread or {}).get("messages") or [])[:3]:
        body = (msg.get("body") or "").split("\n")[0][:300]
        lines.append(f"  {msg.get('author') or '?'}: {body}")
    lines.append(f"  ответ в PR/MR: {publish_cmd(path, ext_id)}")
    return [line for line in lines if line]


def message_block(path, r, journal, wait=None, threads=None, closed=False):
    """Блок `◆ agent-diff #N` сообщения r для агента; journal — состояние журнала, для тредов;
    wait — --wait, с которым ждёт команда ответа; threads — внешние треды по external_id;
    closed — страница закрылась, и ответ на сообщение идёт только в чат."""
    # Выделенный фрагмент точнее строк: он и печатается, когда он есть
    if r.get("fragment") is not None:
        lines = r["fragment"].split("\n")
    elif r.get("code") is not None:
        lines = (r["code"] or "").split("\n")
    else:
        lines = None
    # Якорь без строки — файл целиком: сторону и номера строк не называем
    if r.get("start") is None:
        where = "· файл целиком" if r.get("path") else ""
    elif r.get("side") is None:
        where = ""
    else:
        where = f"{r['side']}:{r['start']}" + (f"–{r.get('end')}" if r.get("end") != r["start"] else "")
        # Правые строки сообщения — на снимке, который показывала страница: после правок он новее
        # разобранного, а левые всегда на базе разбора
        where += f" · снимок {r['snapshot'][:10]}" if r.get("snapshot") and r.get("side") == "new" else ""
    thread = r.get("thread")
    source = catalog.journal_file(path)

    if r.get("kind") == discussions.FEEDBACK:
        # Обращение к владельцу скилла: у сообщения нет ни файла, ни строк — заголовок называет её вид.
        # action: "create_issue" — человек просит issue сразу, черновик на просмотр не нужен. Суффикс — только
        # у корня: в ответе треда уже есть черновик, о котором речь, а действие всё равно приходит в messages[]
        straight_to_issue = r.get("action") == discussions.CREATE_ISSUE and thread is None
        out_ = [f"◆ agent-diff #{r['id']} · фидбек" + (" · сразу в issue" if straight_to_issue else "")]
    elif r.get("kind") == discussions.REANALYZE:
        # Просьба без строк и комментария: агенту хватает её названия и команды разбора
        out_ = [f"◆ agent-diff #{r['id']} · повторный анализ", "  человек просит разобрать рабочее дерево заново"]
        cmd = prepare_cmd(path)
        if cmd:
            out_.append(f"  разобрать заново: {cmd}")
    elif thread is not None:
        root = journal.message(thread)
        if root is not None and root.get("author") == "agent":
            kind, owner = _AGENT_ORIGIN_LABELS.get(root.get("origin"), ("сообщение", "твоё"))
            anchor = " ".join(x for x in (r.get("path"), where) if x)
            out_ = [f"◆ agent-diff #{r['id']} · ответ на {kind} #{thread}" + (f" · {anchor}" if anchor else "")]
            out_.append(f"  {owner} {kind}:")
            out_ += quoted(root.get("text", ""), f"#{thread} в {source}")
        elif discussions.feedback_root(r, journal.snapshot_messages()):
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
    ext = external_thread_of(r, journal, threads or {})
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
        if closed:
            out_.append("  страница закрыта: ответьте в чате")
        else:
            out_.append(f"  ответ — текст в stdin: {reply_cmd(path, r['id'], wait)}")
    return "\n".join(out_)


def next_cmd(path, wait=None):
    """Команда ожидания в ответе `next`: цикл ждёт так же долго, как начатый."""
    return f"{TOOL} next {path}{wait_arg(wait)}"


def reply_cmd(path, message_id, wait=None):
    """Команда ответа на сообщение: та же, что стоит строкой «ответ — текст в stdin» блока."""
    return f"{TOOL} reply {path} {message_id}{wait_arg(wait)}"


def message(path, r, journal, wait=None, threads=None, closed=False):
    """Сообщение ответа next: данные строки и команда, которой на него отвечают.

    closed — страница закрыта: поле page_closed, а команды ответа на страницу нет."""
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
    kind = r.get("kind") or (
        discussions.FEEDBACK if discussions.feedback_root(r, journal.snapshot_messages()) else None
    )
    if kind is not None:
        item["kind"] = kind
    # Действие кнопки человек просит явно, а не текстом сообщения: страница передаёт его в action
    if r.get("action") is not None:
        item["action"] = r["action"]
    for key in ("start_col", "end_col", "fragment", "thread", "snapshot"):
        if r.get(key) is not None:
            item[key] = r[key]
    images = r.get("images") or []
    if images:
        item["images"] = [catalog.stored_image_file(path, img["file"]) for img in images]
    ext = external_thread_of(r, journal, threads or {})
    if ext is not None:
        ext_id, thread = ext
        item["external_id"] = ext_id
        item["source"] = external.source_of(ext_id)
        if thread and thread.get("url"):
            item["external_url"] = thread["url"]
        item["publish_cmd"] = publish_cmd(path, ext_id)
    if wants_reply(r) and not closed:
        item["reply_cmd"] = reply_cmd(path, r["id"], wait)
    if closed:
        item["page_closed"] = True
    return item


def _mark_delivered(path, last_id, client):
    """Фиксирует delivered через сервер (единая точка записи journal.jsonl)."""
    with contextlib.suppress(FileNotFoundError, OSError):
        client.post(path, "deliver", {"id": last_id}, wake=False)


def wait_page_reload(path, timings):
    """Даёт странице перезагрузиться: маркер закрытия, не снятый за page_close_wait, — настоящее закрытие.

    Срок считается по монотонным часам: подмена time.time в тестах не задерживает паузу навсегда."""
    deadline = time.monotonic() + timings.page_close_wait
    while catalog.page_closed(path) and time.monotonic() < deadline:
        time.sleep(max(0.01, timings.listen_poll))


def next_messages(path, wait=None, client=None, timings=None):
    """Ждёт сообщения человека, которые агент ещё не получил (id > delivered), и возвращает ответ `next`.

    Без ограничения времени (`wait is None` или `0`) ожидание прерывается только сообщениями, закрытием
    страницы, остановкой сервера или новым ожиданием: подсказка следующей команды ключа --wait не несёт."""
    client = client if client is not None else HttpClient()
    timings = timings if timings is not None else Timings()
    me = catalog.take_wait(path)
    deadline = None if wait is None or wait == 0 else time.time() + wait
    page_grace = False
    checked_at = 0.0
    catalog.touch_alive(path)
    try:
        # [BR-5] Пока цикл идёт, замок слушателя удерживается: сервер видит ожидание без отметки agent.alive
        with catalog.listener_lock(path):
            while True:
                catalog.touch_alive(path)
                # Страница закрылась: короткая пауза на перезагрузку, иначе сообщения идут агенту с page_closed.
                # Перезагрузка сняла маркер — пауза снова заряжена для следующего закрытия в этом же ожидании
                if catalog.page_closed(path):
                    if not page_grace:
                        page_grace = True
                        wait_page_reload(path, timings)
                else:
                    page_grace = False
                # Под замком: прежний вызов, ещё не заметивший нового, не напечатает то же сообщение второй раз
                with catalog.next_lock(path):
                    if not catalog.owns_wait(path, me):
                        return {
                            "state": STATE_SUPERSEDED,
                            "messages": [],
                            "display": "ожидание перешло к новому вызову next или reply: этот вышел, звать заново не нужно",
                            "next_cmd": None,
                        }
                    journal = catalog.load_journal(path)
                    seen = journal.delivered
                    fresh = [r for r in journal.human_messages() if r["id"] > seen]
                    closed = catalog.page_closed(path)
                    if fresh:
                        # Внешние треды читаются один раз на пачку, а не на каждое сообщение
                        threads = external.index_threads(catalog.read_threads(path))
                        blocks = [message_block(path, r, journal, wait, threads, closed) for r in fresh]
                        if closed:
                            blocks.append("страница закрыта: ответьте в чате — окно не откроется")
                        else:
                            blocks.append(
                                "ждать следующих: ответ на последнее сообщение ждёт сам, а без строки «ответ — текст в stdin» — "
                                f"{next_cmd(path, wait)}"
                            )
                        _mark_delivered(path, fresh[-1]["id"], client)
                        payload = {
                            "state": STATE_MESSAGES,
                            "messages": [message(path, r, journal, wait, threads, closed) for r in fresh],
                            "display": "\n".join(blocks),
                            "next_cmd": None if closed else next_cmd(path, wait),
                        }
                        if closed:
                            payload["page_closed"] = True
                        return payload
                # Страница закрыта, а сообщений нет: разбор окончен, окно само не возвращается
                if closed:
                    return done("разбор окончен: страница закрыта", page_closed=True)
                # Сообщения уже напечатаны: последний комментарий перед закрытием страницы не теряется
                if not client.has_server(path):
                    return done("разбор окончен: страница закрыта")
                now = time.time()
                if deadline is not None and now >= deadline:
                    if client.is_gone(path):
                        return done(f"разбор окончен: {SERVER_GONE}")
                    return {
                        "state": STATE_EMPTY,
                        "messages": [],
                        "display": f"сообщений нет — ждать дальше: {next_cmd(path, wait)}",
                        "next_cmd": next_cmd(path, wait),
                    }
                # Периодическая проверка падения сервера: при SIGKILL он сам не удаляет server.url
                if now - checked_at >= timings.server_check:
                    checked_at = now
                    if client.is_gone(path):
                        return done(f"разбор окончен: {SERVER_GONE}")
                time.sleep(timings.listen_poll)
    finally:
        # Свежая отметка на выходе сглаживает паузу до следующего next в синхронном режиме
        try:
            catalog.touch_alive(path)
        except OSError:
            pass


def send_reply(path, message_id, text, wait=None, client=None, timings=None):
    """Ответ агента на видимое сообщение #message_id через сервер; возвращает ответ команды reply.

    На закрытой странице ответ не пишется на страницу: сервер не будится, а агент отвечает в чате."""
    if catalog.page_closed(path):
        return done("страница закрыта: ответ не записан — ответьте в чате", page_closed=True)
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


def serve_page(path, reopen=False, wait=None, *, open_fn=None, client=None, timings=None):
    """Открывает страницу разбора (или переиспользует открытую) и сразу переходит в ожидание сообщений.

    agent.alive обновляется до открытия вкладки, поэтому страница с первой миллисекунды видит, что агент слушает.
    Повторный `serve` без --reopen закрытую страницу не открывает и сразу возвращает done(page_closed).
    open_fn — шов тестов вместо client.open_page; возвращает (код, ответ) как open_page."""
    client = client if client is not None else HttpClient()
    timings = timings if timings is not None else Timings()
    # Закрытую страницу автоматический serve не открывает: окно вернёт только явный --reopen
    if not reopen and catalog.page_closed(path):
        return done(
            f"страница закрыта — окно не открывается без --reopen; открыть заново: {TOOL} serve {path} --reopen",
            page_closed=True,
        )
    # [INV-1] Слушатель включается до открытия вкладки: страница не успевает показать «не ждёт»
    catalog.touch_alive(path)
    opener = open_fn if open_fn is not None else open_page
    code, opened = opener(path, auto=not reopen)
    if code != OK:
        # start уже напечатал причину в stderr: код выхода — его же
        raise SystemExit(code)
    if opened and opened.get("page_closed"):
        return done("страница закрыта: окно не переоткрывается без --reopen", page_closed=True)
    payload = next_messages(path, wait, client=client, timings=timings)
    # Ответ открытия несёт url, already, restarted или opened: агенту они не мешают, а ожидание главнее
    for key, value in (opened or {}).items():
        payload.setdefault(key, value)
    return payload
