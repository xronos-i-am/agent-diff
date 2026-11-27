"""Треды: комментарии агента, описания групп, summary, вопросы и сообщения человека в одной структуре.
У каждого сообщения сквозной целый номер #N, а ключ треда — номер его корневого сообщения."""

# Виды сообщений, которые не замечание к диффу: просьба разобрать заново и обращение владельцу скилла
REANALYZE = "reanalyze"
FEEDBACK = "feedback"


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


def _anchor(path, side, start, end, lost):
    return {"path": path, "side": side, "start": start, "end": end, "lost": lost}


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


def collect(journal, ann_groups, resolved=None, carried=None):
    """Треды страницы из журнала journal, групп ann_groups, статусов resolved и перенесённых якорей carried."""
    resolved = resolved or {}
    carried = carried or {}

    threads = {}
    for msg in journal.active_messages():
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
            out.append(_with_images(reply, m))
        return out

    found = []
    summary = journal.active_summary()
    if summary is not None:
        sid = summary["id"]
        found.append(
            {
                "id": sid,
                "author": "agent",
                "origin": "annotation_summary",
                "anchor": _anchor(None, None, None, None, False),
                "text": summary["text"],
                "replies": format_replies(sid),
                "status": resolved.get(sid, "open"),
            }
        )

    # Описание группы — первое сообщение треда под заголовком группы; группа без описания треда не имеет,
    # а синтетическая группа страницы («Без группы») — не группа агента
    for gi, g in enumerate(ann_groups):
        did = g.get("description_id")
        if did is None or g.get("placeholder") or journal.is_deleted(did):
            continue
        msg = journal.messages[did]
        found.append(
            {
                "id": did,
                "author": "agent",
                "origin": "annotation_group",
                "group": gi,
                "anchor": _anchor(None, None, None, None, False),
                "text": msg["text"],
                "replies": format_replies(did),
                "status": resolved.get(did, "open"),
            }
        )

    def make_thread(msg, author, origin):
        mid = msg["id"]
        n = carried.get(mid, msg)
        entry = {
            "id": mid,
            "author": author,
            "origin": origin,
            "anchor": _anchor(n.get("path"), n.get("side"), n.get("start"), n.get("end"), n.get("lost", False)),
            "text": msg.get("text", ""),
            **_extra(n, "start_col", "end_col", "code", "fragment", "client_id"),
            "replies": format_replies(mid),
            "status": resolved.get(mid, "open"),
        }
        if msg.get("kind"):
            entry["kind"] = msg["kind"]
        return _with_images(entry, msg)

    active = journal.active_messages()
    for origin in ("annotation", "agent_question"):
        for msg in active:
            if msg.get("origin") == origin:
                found.append(make_thread(msg, "agent", origin))

    for msg in active:
        if msg.get("author") == "human" and msg.get("thread") is None and msg.get("kind") != REANALYZE:
            found.append(make_thread(msg, "human", "human_question"))

    return found
