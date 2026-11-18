"""Обсуждения: комментарии агента из аннотации и ветки фрагментов человека в одной структуре.
Устройство модели, стабильность id и якоря описаны в docs/discussions.md репозитория скилла."""

import hashlib
import json

# 12 знаков hex — 48 бит: совпадение ключей двух комментариев одного разбора невероятно, а ключ короток
_HASH_LEN = 12

# Виды фрагментов, которые не замечание к диффу: просьба разобрать заново и обращение владельцу скилла
REANALYZE = "reanalyze"
FEEDBACK = "feedback"


def comment_id(c):
    """id комментария аннотации: явный от агента, а у старой аннотации без id — хеш пути, стороны,
    строки и текста. Хеш берётся по записи annotations.json, а не по перенесённой строке: живая
    правка двигает строку, а id остаётся."""
    if c.get("id") is not None:
        return c["id"]
    key = json.dumps([c.get("path"), c.get("side"), c.get("line"), c.get("text")], ensure_ascii=False)
    return "~" + hashlib.sha1(key.encode()).hexdigest()[:_HASH_LEN]


def human_id(note_id):
    """id обсуждения человека — номер его корневого фрагмента."""
    return f"h:{note_id}"


def question_id(number):
    """id обсуждения вопроса агента — номер его записи в questions.jsonl."""
    return f"q:{number}"


def is_question(thread):
    """thread — id обсуждения вопроса агента."""
    return isinstance(thread, str) and thread.startswith("q:")


def group_id(g):
    """id обсуждения группы: явный id группы или запасной ключ по хешу заголовка.

    Явный id переживает правку заголовка и описания, а запасной держится за заголовок: без id группа,
    переименованная при повторном анализе, начинает обсуждение заново."""
    if g.get("id"):
        return g["id"]
    return "~" + hashlib.sha1((g.get("title") or "").encode()).hexdigest()[:_HASH_LEN]


def is_group(thread):
    """thread — id обсуждения группы аннотации."""
    return isinstance(thread, str) and thread.startswith("g:")


def thread_id(thread):
    """id обсуждения, которому принадлежит фрагмент с thread: id обсуждения агента или номер корневого
    фрагмента человека."""
    return thread if isinstance(thread, str) else human_id(thread)


def of_note(note):
    """id обсуждения, в которое входит фрагмент note."""
    return human_id(note["id"]) if note.get("thread") is None else thread_id(note["thread"])


def feedback_root(note, records):
    """Корневая заметка ветки фидбека или None: такой может быть и сама note, и её корень по thread."""
    by_id = {n["id"]: n for n in records}
    cur = note
    while cur is not None:
        if cur.get("kind") == FEEDBACK:
            return cur
        thread = cur.get("thread")
        cur = by_id.get(thread) if isinstance(thread, int) else None
    return None


def _path(f, side):
    return (f["old"] or f["new"]) if side == "old" else (f["new"] or f["old"])


def _anchor(path, side, start, end, lost):
    return {"path": path, "side": side, "start": start, "end": end, "lost": lost}


def _extra(n, *names):
    """Поля фрагмента, которые страница сверяет со своей отправкой, — только заданные."""
    return {k: n[k] for k in names if n.get(k) is not None}


def collect(ann, files, notes, replies, resolved=None, questions=()):
    """Обсуждения страницы: ann — аннотация на показанных файлах files, notes — фрагменты на тех же
    файлах, replies — ответы агента из Переписки, resolved — статусы по id обсуждения (catalog.read_resolved),
    questions — вопросы агента человеку (catalog.read_questions) с якорем на показанном снимке."""
    resolved = resolved or {}
    answers = {}
    for r in replies:
        answers.setdefault(r["id"], []).append({"author": "agent", "text": r["text"]})
    # Фрагмент с thread — ответ человека в ветке: номер корневого фрагмента или id обсуждения агента
    threads = {}
    for n in notes:
        if n.get("thread") and not n.get("kind"):
            threads.setdefault(n["thread"], []).append(n)

    def thread(key, first=()):
        out = list(first)
        for n in threads.get(key, []):
            out.append({"author": "human", "text": n.get("text", ""), "note": n["id"], **_extra(n, "client_id")})
            out += answers.get(n["id"], [])
        return out

    found = []
    if ann.get("summary"):
        found.append(
            {
                "id": "a:summary",
                "author": "agent",
                "origin": "annotation",
                "anchor": _anchor(None, None, None, None, False),
                "text": ann["summary"],
                "replies": thread("a:summary"),
                "status": resolved.get("a:summary", "open"),
            }
        )
    # Описание группы — первая реплика ветки под заголовком группы; группа без описания ветки не имеет,
    # а синтетическая группа страницы («Без группы») — не группа агента
    for gi, g in enumerate(ann.get("groups", [])):
        if not g.get("description") or g.get("placeholder"):
            continue
        key = f"g:{group_id(g)}"
        found.append(
            {
                "id": key,
                "author": "agent",
                "origin": "annotation_group",
                "group": gi,
                "anchor": _anchor(None, None, None, None, False),
                "text": g["description"],
                "replies": thread(key),
                "status": resolved.get(key, "open"),
            }
        )
    for c in ann["comments"]:
        key = f"a:{c['id']}"
        found.append(
            {
                "id": key,
                "author": "agent",
                "origin": "annotation",
                "anchor": _anchor(
                    _path(files[c["file"]], c["side"]), c["side"], c["line"], c["line"], c.get("lost", False)
                ),
                "text": c["text"],
                "replies": thread(key),
                "status": resolved.get(key, "open"),
            }
        )
    for q in questions:
        key = question_id(q["id"])
        found.append(
            {
                "id": key,
                "author": "agent",
                "origin": "agent_question",
                "anchor": _anchor(q.get("path"), q.get("side"), q.get("start"), q.get("end"), q.get("lost", False)),
                "text": q["text"],
                "replies": thread(key),
                "status": resolved.get(key, "open"),
            }
        )
    for n in notes:
        # Просьба о повторном анализе — не обсуждение, а фрагмент с thread — ответ в чужой ветке
        if n.get("kind") == REANALYZE or n.get("thread"):
            continue
        entry = {
            "id": human_id(n["id"]),
            "author": "human",
            "origin": "human_question",
            "anchor": _anchor(n.get("path"), n.get("side"), n.get("start"), n.get("end"), n.get("lost", False)),
            "text": n.get("text", ""),
            **_extra(n, "code", "client_id"),
            "replies": thread(n["id"], answers.get(n["id"], [])),
            "status": resolved.get(human_id(n["id"]), "open"),
        }
        # Страница отличает ветку фидбека от вопроса по диффу: у заметки без якоря своего признака нет
        if n.get("kind"):
            entry["kind"] = n["kind"]
        found.append(entry)
    return found
