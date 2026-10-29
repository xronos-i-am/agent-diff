"""Правки рабочего дерева после разбора: сервер страницы снимает рабочее дерево заново и показывает
новый дифф без нового анализа. Строки, изменённые с разобранного снимка, страница помечает серыми
номерами, а комментарии агента и фрагменты человека переезжают на свои строки нового снимка."""

import json
import os

from gitcmd import DIFF, git
from mechanics import entries
from patch import HUNK, side_lines
from prepare import LIVE, analyze, map_data
from resolve import resolve


def remap(hunks, n):
    """Номер строки n старого снимка в новом по ханкам -U0 между ними; строка удалена — None.

    Переписанная строка остаётся на своём месте в переписанном куске: комментарий о ней ещё про него."""
    shift = 0
    for os_, ol, ns, nl in hunks:
        # У ханка без строк с одной стороны git пишет номер строки перед ним
        o, s = (os_ if ol else os_ + 1), (ns if nl else ns + 1)
        if n < o:
            break
        if n < o + ol:
            return s + min(n - o, nl - 1) if nl else None
        shift = s + nl - o - ol
    return n + shift


def fresh(hunks):
    """Строки нового снимка, которых не было в старом."""
    return [n for _, _, ns, nl in hunks for n in range(ns, ns + nl)]


# Дифф пары снимков не меняется, а нужен на каждый запрос страницы: пар за разбор столько, сколько
# раз правили рабочее дерево, и память кеша мала рядом с данными страницы
_interdiffs = {}


def interdiff(cfg, frm, to):
    """Ханки -U0 между снимками frm и to по путям нового снимка (у удалённого файла — по старому)
    в репозитории разбора cfg. Переименование — как в разборе: у переименованного файла ханки
    от прежнего пути, и строки едут за ним, а не становятся новым файлом."""
    if frm == to:
        return {}
    key = (cfg["root"], frm, to)
    if key not in _interdiffs:
        files, path = {}, None
        r = git("-C", cfg["root"], *DIFF, "-U0", f"-M{cfg['renames']}%", frm, to, check=False)
        # Снимка уже нет в репозитории — строки остаются, где были
        for line in (r.stdout if r.returncode == 0 else "").split("\n"):
            if line.startswith("--- "):
                path = line[6:] if line.startswith("--- a/") else None
            elif line.startswith("+++ "):
                path = line[6:] if line.startswith("+++ b/") else path
            elif (m := HUNK.match(line)) and path:
                files.setdefault(path, []).append(
                    (int(m[1]), int(m[2] or 1), int(m[3]), int(m[4] or 1)))
        _interdiffs[key] = files
    return _interdiffs[key]


def note_onto(note, cfg, head):
    """Фрагмент на строках снимка head: человек выделил строки на снимке, который тогда показывала страница."""
    snap = note.get("snapshot")
    if not cfg or not snap or snap == head or note.get("side") != "new" or note.get("start") is None:
        return note
    hunks = interdiff(cfg, snap, head).get(note.get("path"), [])
    start, end = remap(hunks, note["start"]), remap(hunks, note["end"])
    return {**note, "start": start if start is not None else end, "end": end if end is not None else start}


def load(path, analyzed):
    """Данные страницы на снимке новее разобранного или None: живых нет или они от прежнего разбора."""
    try:
        with open(os.path.join(path, LIVE)) as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if data.get("analyzed") == analyzed else None


def refresh(path):
    """Снимает рабочее дерево разбора path и пересобирает live.json, если снимок ушёл от показанного.

    True — данные страницы изменились; разбор ссылки или диапазона не живой и всегда False."""
    with open(os.path.join(path, "map.json")) as f:
        m = json.load(f)
    cfg = m.get("live")
    if not cfg:
        return False
    cur = load(path, m["head"])
    shown = cur["head"] if cur else m["head"]
    # Разбор цели и механика зовут git в текущем каталоге. Каталог общий у всех потоков сервера:
    # остальные его запросы ходят только по абсолютным путям и git -C
    cwd = os.getcwd()
    os.chdir(cfg["root"])
    try:
        old, head, title, _ = resolve(None, cfg["remote"], cfg["base"])
        if head == shown:
            return False
        target = os.path.join(path, LIVE)
        if head == m["head"]:
            os.remove(target)
            return True
        items = entries(old, head, cfg["renames"])
        olds, news, pairs, groups, card = analyze(title, old, head, items, cfg["renames"], cfg["min_lines"])
        data, _, _ = map_data(title, old, head, items, groups, olds, news, pairs, card, cfg["renames"])
    finally:
        os.chdir(cwd)
    data["analyzed"] = m["head"]
    data["live"] = cfg
    # Страница читает файл, пока сервер его пишет: она видит или прежний, или новый целиком
    with open(target + ".tmp", "w") as f:
        json.dump(data, f, ensure_ascii=False)
    os.replace(target + ".tmp", target)
    return True


def onto(ann, was, files, changes):
    """Аннотация разобранных файлов was на файлах files нового снимка: группы и комментарии — по путям,
    строки правой стороны — по ханкам changes. Файл «читать», которого не было в разборе, — в группу
    «Без разбора»."""
    index = {}
    for i, f in enumerate(files):
        for p in (f["new"], f["old"]):
            if p:
                index.setdefault(p, i)
    where = lambda i: index.get(was[i]["new"] or was[i]["old"])  # noqa: E731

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
        groups.append({"title": "Без разбора", "description": "",
                       "files": [{"file": i, "role": "read", "note": ""} for i in new]})

    lines, comments = {}, []
    for c in ann["comments"]:
        i = where(c["file"])
        if i is None:
            continue
        line = c["line"]
        if line is not None and c["side"] == "new":
            line = remap(changes.get(files[i]["new"], []), line)
        if line is not None and line not in lines.setdefault(i, side_lines(files[i]["patch"]))[c["side"]]:
            line = None
        comments.append({**c, "file": i, "line": line})
    return {**ann, "groups": groups, "comments": comments}
