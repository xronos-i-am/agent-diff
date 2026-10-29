"""Каталог разметки: данные страницы, дифф с номерами строк для агента, описание и коммиты."""

import json
import os
from collections import defaultdict

from gitcmd import DIFF, git, out
from patch import numbered


def patch_for(e, old, head, renames):
    paths = list(dict.fromkeys(p for p in (e.old, e.new) if p))
    return git(*DIFF, "-U5", f"-M{renames}%", old, head, "--", *paths).stdout


def head_lines(e, head, patch):
    """Строки файла на head: из них страница раскрывает контекст, скрытый между ханками."""
    if not patch or e.status == "D":
        return []
    text = git("show", f"{head}:{e.new}", text=False).stdout.decode(errors="replace")
    return text.split("\n")[:-1] if text.endswith("\n") else text.split("\n")


NUMBERED_HEADER = ("# Перед строкой два столбца номеров: левый — в старой версии файла, правый — в новой.\n"
                   "# У добавленной строки заполнен только правый, у удалённой — только левый.\n\n")


def prepare(path, desc, title, old, head, items, groups, olds, news, pairs, card, renames):
    os.makedirs(path, exist_ok=True)
    category = {id(e): k for k, es in groups.items() for e in es}
    moved_old, moved_new = defaultdict(list), defaultdict(list)
    for p, n, _ in olds:
        moved_old[p].append(n)
    for p, n, _ in news:
        moved_new[p].append(n)

    files, reading, other = [], [], []
    for e in items:
        patch = "" if e.binary else patch_for(e, old, head, renames)
        files.append({
            "status": e.status, "old": e.old, "new": e.new, "sim": e.sim,
            "add": e.add, "del": e.dele, "binary": e.binary,
            "moved_add": e.moved_add, "moved_del": e.moved_del,
            "category": category[id(e)], "patch": patch, "lines": head_lines(e, head, patch),
            "moved_old": moved_old.get(e.old, []), "moved_new": moved_new.get(e.new, []),
        })
        if category[id(e)] == "read":
            reading.append(numbered(patch))
        elif patch:
            other.append(numbered(patch))

    data = {
        "title": title, "repo": os.path.basename(os.getcwd()), "old": old, "head": head,
        "files": files, "card": card,
        "pairs": [{"from": a, "from_start": a1, "from_end": a2, "to": b, "to_start": b1, "to_end": b2}
                  for a, a1, a2, b, b1, b2, _ in pairs],
    }
    with open(os.path.join(path, "map.json"), "w") as f:
        json.dump(data, f, ensure_ascii=False)
    for name, chunks in (("read.diff", reading), ("other.diff", other)):
        with open(os.path.join(path, name), "w") as f:
            f.write(NUMBERED_HEADER + "\n".join(chunks))
    with open(os.path.join(path, "mr.md"), "w") as f:
        f.write(f"# Описание MR\n\n{desc or '(нет)'}\n\n# Коммиты\n\n")
        f.write(out("log", "--format=- %h %s", f"{old}..{head}") + "\n")
