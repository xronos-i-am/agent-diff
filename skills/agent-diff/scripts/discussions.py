"""Треды: комментарии агента, описания групп, summary, вопросы и сообщения человека в одной структуре.
У каждого сообщения сквозной целый номер #N, а ключ треда — номер его корневого сообщения."""

# Виды сообщений, которые не замечание к диффу: просьба разобрать заново и обращение владельцу скилла
REANALYZE = "reanalyze"
FEEDBACK = "feedback"

# Действия, которые человек просит кнопкой: к виду сообщения они не относятся, поэтому отдельное поле
# publish — итог треда комментарием в PR/MR, create_issue — issue сразу, write_draft — черновик на просмотр
PUBLISH = "publish"
CREATE_ISSUE = "create_issue"
WRITE_DRAFT = "write_draft"

# Внешний id импортированного треда: префикс провайдера и payload за ним
GITHUB = "gh:"
GITLAB = "gl:"


def is_pos_int(value):
    """Положительное целое, а не bool: id сообщения, строки или треда."""
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def message_record(ev):
    """Событие создания сообщения как запись журнала: без type, с флагами отмены и удаления по умолчанию."""
    msg = {k: v for k, v in ev.items() if k != "type"}
    msg.setdefault("canceled", False)
    msg.setdefault("deleted", False)
    msg.setdefault("hidden", False)
    return msg


def is_external_id(value):
    """Внешний id импортированного треда: gh:<id> или gl:<id>."""
    return isinstance(value, str) and value.startswith((GITHUB, GITLAB)) and len(value) > 3


def parse_thread_key(value):
    """id треда: целый номер корневого сообщения #N или внешний gh:/gl:; иначе ValueError."""
    if is_pos_int(value):
        return value
    if is_external_id(value):
        return value
    raise ValueError("нет id треда")


def of_message(message):
    """Целочисленный id треда, в который входит сообщение message (номер корневого сообщения)."""
    return message["thread"] if message.get("thread") is not None else message["id"]


def feedback_root(message, records):
    """Корневое сообщение треда фидбека или None: такой может быть и сама message, и её корень по thread."""
    by_id = records if isinstance(records, dict) else {n["id"]: n for n in records}
    cur = message
    while cur is not None:
        if cur.get("kind") == FEEDBACK:
            return cur
        thread = cur.get("thread")
        cur = by_id.get(thread) if isinstance(thread, int) else None
    return None


def _anchor(path, side, start, end, lost, outdated=False):
    return {"path": path, "side": side, "start": start, "end": end, "lost": lost, "outdated": bool(outdated)}


def _extra(n, *names):
    """Поля сообщения, которые страница сверяет со своей отправкой, — только заданные."""
    return {k: n[k] for k in names if n.get(k) is not None}


def _images(n):
    """Ссылки на сохранённые вложения сообщения: страница получает их адресами, а не base64."""
    return [{"url": img["file"], "mime": img["mime"], "name": img["name"]} for img in n.get("images") or []]


def _with_images(entry, msg):
    """Добавляет вложения в запись, только когда они есть: сообщения без них остаются прежней формы."""
    images = _images(msg)
    if images:
        entry["images"] = images
    return entry


def collect(journal, ann_groups, resolved=None, carried=None, external=None):
    """Треды страницы из журнала journal, групп ann_groups, статусов resolved, перенесённых якорей carried
    и импортированных из PR/MR тредов external.

    Внешний тред — карточка из двух секций: ветка сообщений PR/MR и локальная переписка с агентом. Её id —
    внешний «gh:…» или «gl:…», поэтому локальный «решено» живёт отдельно от статуса в PR/MR."""
    resolved = resolved or {}
    carried = carried or {}
    external = external or []

    # Страница видит и мягко удалённые сообщения: они остаются серыми, а скрытые и отменённые не отдаются
    visible = journal.visible_messages()
    threads = {}
    for msg in visible:
        root = msg.get("thread")
        if root is not None and msg.get("kind") != REANALYZE:
            threads.setdefault(root, []).append(msg)

    def format_replies(root_id):
        out = []
        for m in threads.get(root_id, []):
            if m.get("author") == "human":
                reply = {"id": m["id"], "author": "human", "text": m.get("text", ""), **_extra(m, "client_id")}
            else:
                reply = {"id": m["id"], "author": "agent", "text": m.get("text", ""), "reply_to": m.get("reply_to")}
            if m.get("deleted"):
                reply["deleted"] = True
            out.append(_with_images(reply, m))
        return out

    # Текущие группы по описанию и по заголовку: мягко удалённое описание остаётся под своей группой, пока
    # та есть в новом снимке, а исчезнувшая группа отпускает его в «Общие»
    group_index = {}
    group_title_index = {}
    for gi, g in enumerate(ann_groups):
        if g.get("placeholder"):
            continue
        did = g.get("description_id")
        if did is not None:
            group_index.setdefault(did, gi)
        # Заголовок годится для поиска прежней группы, только если он непустой и не повторяется: иначе
        # старое описание приклеилось бы не к той группе, а «Общие» безопаснее
        title = g.get("title") or ""
        if title:
            group_title_index[title] = None if title in group_title_index else gi

    found = []
    # summary и описания групп — отдельные треды: прежний текст после замены остаётся на странице следом
    for msg in visible:
        if msg.get("thread") is not None:
            continue
        origin = msg.get("origin")
        if origin == "annotation_summary":
            entry = {
                "id": msg["id"],
                "author": "agent",
                "origin": "annotation_summary",
                "anchor": _anchor(None, None, None, None, False),
                "text": msg.get("text", ""),
                "replies": format_replies(msg["id"]),
                "status": resolved.get(msg["id"], "open"),
            }
        elif origin == "annotation_group":
            gi = group_index.get(msg["id"])
            if gi is None:
                gi = group_title_index.get(msg.get("group_title") or "")
            entry = {
                "id": msg["id"],
                "author": "agent",
                "origin": "annotation_group",
                "anchor": _anchor(None, None, None, None, False),
                "text": msg.get("text", ""),
                "replies": format_replies(msg["id"]),
                "status": resolved.get(msg["id"], "open"),
            }
            if gi is not None:
                entry["group"] = gi
        else:
            continue
        if msg.get("deleted"):
            entry["deleted"] = True
        found.append(entry)

    # Локальный корень импортированного треда: первое сообщение человека с привязкой к внешнему id
    local_roots = {}
    for msg in visible:
        ext_id = msg.get("external_id")
        if ext_id and msg.get("thread") is None and msg.get("author") == "human":
            local_roots.setdefault(ext_id, msg)

    for thread in external:
        ext_id = thread.get("external_id")
        if not ext_id:
            continue
        root = local_roots.get(ext_id)
        messages = [
            {
                "id": m.get("id"),
                "author": m.get("author") or "",
                "body": m.get("body") or "",
                "created_at": m.get("created_at") or "",
                "url": m.get("url") or "",
            }
            for m in thread.get("messages") or []
        ]
        first_body = messages[0]["body"] if messages else ""
        found.append(
            {
                "id": ext_id,
                "author": "human",
                "origin": "external",
                "anchor": _anchor(
                    thread.get("path"),
                    thread.get("side"),
                    thread.get("line"),
                    thread.get("line"),
                    thread.get("lost", False),
                ),
                "text": root.get("text", "") if root else first_body,
                **({"local_id": root["id"]} if root else {}),
                "replies": format_replies(root["id"]) if root else [],
                "status": resolved.get(ext_id, "open"),
                "external": {
                    "id": ext_id,
                    "source": thread.get("source"),
                    "url": thread.get("url"),
                    "outdated": bool(thread.get("outdated")),
                    "resolved_externally": bool(thread.get("resolved_externally")),
                    "messages": messages,
                },
            }
        )

    def make_thread(msg, author, origin):
        mid = msg["id"]
        n = carried.get(mid, msg)
        entry = {
            "id": mid,
            "author": author,
            "origin": origin,
            "anchor": _anchor(
                n.get("path"),
                n.get("side"),
                n.get("start"),
                n.get("end"),
                n.get("lost", False),
                n.get("outdated", False),
            ),
            "text": msg.get("text", ""),
            **_extra(n, "start_col", "end_col", "code", "fragment", "client_id"),
            "replies": format_replies(mid),
            "status": resolved.get(mid, "open"),
        }
        if msg.get("kind"):
            entry["kind"] = msg["kind"]
        if msg.get("deleted"):
            entry["deleted"] = True
        return _with_images(entry, msg)

    for origin in ("annotation", "agent_question"):
        for msg in visible:
            if msg.get("origin") == origin:
                found.append(make_thread(msg, "agent", origin))

    for msg in visible:
        if (
            msg.get("author") == "human"
            and msg.get("thread") is None
            and msg.get("external_id") is None
            and msg.get("kind") != REANALYZE
        ):
            found.append(make_thread(msg, "human", "human_question"))

    return found
