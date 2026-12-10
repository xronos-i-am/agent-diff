"""Перенос групп аннотации и сообщений на другой снимок по Дельте между снимками."""

import annotate


def message(n, d, index=None):
    """Сообщение n (человека, вопрос или комментарий агента) на снимке, к которому ведёт дельта d от снимка сообщения.

    Сдвинутые и переписанные на месте строки переезжают без пометки; удалённые (весь диапазон целиком)
    остаются на границе удаления с признаком outdated=True. Файл удалён — прежний путь и строки None:
    карточка файла с тредом остаётся на странице. index — файлы нового снимка: контекст вокруг строки
    треда по ним раскрывает страница."""
    if n.get("side") != "new":
        # Строки старой стороны живут на базе разбора и между снимками не едут; копия — чтобы страница
        # могла обновить поля треда, не трогая журнал
        return {**n}
    was = n.get("path")
    if was is None:
        return {**n}
    path = d.path(was)
    moved = {**n, "path": path if path is not None else was}
    if path is None:
        # Файл удалён с диска: строк больше нет, но карточка файла с тредом остаётся на странице
        return {**moved, "start": None, "end": None, "outdated": True, "lost": False}
    if n.get("start") is None:
        return moved
    start_was = n["start"]
    end_was = n["end"] if n.get("end") is not None else start_was
    start, end, outdated = d.locate_range(was, start_was, end_was)
    return {**moved, "start": start, "end": end, "outdated": outdated, "lost": False}


def groups(ann_groups, was, files, d):
    """Группы аннотации разобранных файлов was на файлах files нового снимка, к которому ведёт дельта d:
    группы едут за файлом, а файл «читать», которого не было в разборе, — в группу «Без разбора»."""
    index = annotate.FileIndex(files)

    def where(i):
        new = d.path(was[i]["new"]) if was[i]["new"] else None
        # Файл без новой стороны остаётся в MR, только если был в базе: там он под старым путём
        return index.new_index(new) if new else index.old_index(was[i]["old"])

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
