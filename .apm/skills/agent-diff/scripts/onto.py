"""Перенос групп аннотации и сообщений на другой снимок по Дельте между снимками."""

from patch import side_lines


def message(n, d, files=None, lines_cache=None):
    """Сообщение n (человека, вопрос или комментарий агента) на снимке, к которому ведёт дельта d от снимка сообщения.
    Файл удалён — прежний путь и строки None."""
    if n.get("side") != "new":
        return n
    was = n.get("path")
    if was is None:
        return n
    path = d.path(was)
    moved = {**n, "path": path if path is not None else was}
    if n.get("start") is None:
        return moved
    start, end = d.line(was, n["start"]), d.line(was, n["end"])
    start, end = (start if start is not None else end), (end if end is not None else start)
    # У комментария аннотации строка должна оставаться в диффе нового снимка
    if start is not None and n.get("origin") == "annotation" and files is not None:
        cache = lines_cache if lines_cache is not None else {}
        fidx = next((i for i, f in enumerate(files) if f.get("new") == moved["path"]), None)
        if fidx is not None:
            valid = cache.setdefault(fidx, side_lines(files[fidx].get("patch") or ""))["new"]
            if start not in valid:
                start = end = None
    # Выделенных строк на снимке нет — сообщение остаётся у файла и помечено потерявшим строки
    return {**moved, "start": start, "end": end, "lost": start is None}


def groups(ann_groups, was, files, d):
    """Группы аннотации разобранных файлов was на файлах files нового снимка, к которому ведёт дельта d:
    группы едут за файлом, а файл «читать», которого не было в разборе, — в группу «Без разбора»."""
    by_new = {f["new"]: i for i, f in enumerate(files) if f["new"]}
    by_old = {}
    for i, f in enumerate(files):
        if f["old"]:
            by_old.setdefault(f["old"], i)

    def where(i):
        new = d.path(was[i]["new"]) if was[i]["new"] else None
        # Файл без новой стороны остаётся в MR, только если был в базе: там он под старым путём
        return by_new.get(new) if new else by_old.get(was[i]["old"])

    seen, moved = set(), []
    for g in ann_groups:
        entries_ = []
        for x in g["files"]:
            i = where(x["file"])
            if i is not None and i not in seen:
                seen.add(i)
                entries_.append({**x, "file": i})
        moved.append({**g, "files": entries_})
    new = [i for i, f in enumerate(files) if f["category"] == "read" and i not in seen]
    if new:
        moved.append(
            {
                "title": "Без разбора",
                "description": "",
                "theme": "",
                "placeholder": True,
                "files": [{"file": i, "role": "read", "note": ""} for i in new],
            }
        )
    return moved
