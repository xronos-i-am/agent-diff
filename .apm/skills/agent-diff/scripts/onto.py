"""Перенос аннотации агента и сообщений человека на другой снимок по Дельте между снимками."""

from patch import side_lines


def message(n, d):
    """Сообщение n на снимке, к которому ведёт дельта d от снимка сообщения: его фрагмент человек выделил строки
    на снимке, который тогда показывала страница. Файл удалён — прежний путь и строки None."""
    if n.get("side") != "new":
        return n
    was = n.get("path")
    path = d.path(was)
    moved = {**n, "path": path if path is not None else was}
    if n.get("start") is None:
        return moved
    start, end = d.line(was, n["start"]), d.line(was, n["end"])
    start, end = (start if start is not None else end), (end if end is not None else start)
    # Выделенных строк на снимке нет — сообщение остаётся у файла и помечено потерявшим строки
    return {**moved, "start": start, "end": end, "lost": start is None}


def annotation(ann, was, files, d):
    """Аннотация разобранных файлов was на файлах files нового снимка, к которому ведёт дельта d:
    группы и комментарии едут за файлом, строки правой стороны — за строкой. Файл «читать»,
    которого не было в разборе, — в группу «Без разбора»."""
    by_new = {f["new"]: i for i, f in enumerate(files) if f["new"]}
    by_old = {}
    for i, f in enumerate(files):
        if f["old"]:
            by_old.setdefault(f["old"], i)

    def where(i):
        new = d.path(was[i]["new"]) if was[i]["new"] else None
        # Файл без новой стороны остаётся в MR, только если был в базе: там он под старым путём
        return by_new.get(new) if new else by_old.get(was[i]["old"])

    seen, groups = set(), []
    for g in ann["groups"]:
        entries_ = []
        for x in g["files"]:
            i = where(x["file"])
            if i is not None and i not in seen:
                seen.add(i)
                entries_.append({**x, "file": i})
        groups.append({**g, "files": entries_})
    new = [i for i, f in enumerate(files) if f["category"] == "read" and i not in seen]
    if new:
        groups.append(
            {"title": "Без разбора", "description": "", "files": [{"file": i, "role": "read", "note": ""} for i in new]}
        )

    lines, comments = {}, []
    for c in ann["comments"]:
        i = where(c["file"])
        if i is None:
            continue
        line = c["line"]
        if line is not None and c["side"] == "new":
            line = d.line(was[c["file"]]["new"], line)
        if line is not None and line not in lines.setdefault(i, side_lines(files[i]["patch"]))[c["side"]]:
            line = None
        # Строка, которой на новом снимке нет, уводит комментарий в шапку файла, и он помечен потерявшим её
        lost = c.get("lost", False) or (c["line"] is not None and line is None)
        comments.append({**c, "file": i, "line": line, "lost": lost})
    return {**ann, "groups": groups, "comments": comments}
