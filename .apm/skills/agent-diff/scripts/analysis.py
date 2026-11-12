"""Разбор: от цели до карты и данных страницы. Порядок вызовов механики живёт здесь, а запись результата —
у того, кто его заказал: каталог разметки или живые данные сервера."""

import hashlib
import json
import os
import shutil

from card import card_text
from gitcmd import DIFF, git
from mechanics import blocks, classify, entries, moved_lines

# Файлы, где отступ — синтаксис: смена отступа в них — правка, и дифф её показывает
INDENT_SYNTAX = {
    ".py",
    ".pyi",
    ".yml",
    ".yaml",
    ".slim",
    ".haml",
    ".pug",
    ".jade",
    ".sass",
    ".styl",
    ".coffee",
    ".nim",
    ".fs",
    ".fsx",
    ".elm",
    ".hs",
    ".nix",
    ".mk",
}
INDENT_SYNTAX_NAMES = {"Makefile", "GNUmakefile", "makefile"}


def indent_syntax(path):
    name = os.path.basename(path)
    return name in INDENT_SYNTAX_NAMES or os.path.splitext(name)[1].lower() in INDENT_SYNTAX


def patch_for(root, e, old, head, renames):
    """Дифф файла для страницы и агента. Строка, у которой сменился только отступ, — контекст:
    иначе блок, вложенный на уровень глубже, выглядит удалённым и написанным заново."""
    paths = list(dict.fromkeys(p for p in (e.old, e.new) if p))
    space = [] if any(indent_syntax(p) for p in paths) else ["--ignore-space-change"]
    return git(root, *DIFF, "-U5", *space, f"-M{renames}%", old, head, "--", *paths).stdout


def head_lines(root, e, head, patch):
    """Строки файла на head: из них страница раскрывает контекст, скрытый между ханками.
    У сабмодуля строк нет: его git show читать не умеет — это ссылка на чужой коммит."""
    if not patch or e.status == "D" or e.submodule:
        return []
    text = git(root, "show", f"{head}:{e.new}").stdout
    return text.split("\n")[:-1] if text.endswith("\n") else text.split("\n")


def file_key(f):
    """Ключ файла разбора меняется только с ним: по ключу страница перерисовывает только изменившиеся файлы."""
    return hashlib.sha1(json.dumps(f, sort_keys=True).encode()).hexdigest()[:16]


class Analysis:
    """Разбор цели, разрешённой resolve: механика и карта готовы сразу, а данные страницы — по запросу.
    Патчи и строки git читает файл за файлом, а карте они не нужны, и карта печатается и без них."""

    def __init__(self, root, target, renames, min_lines):
        self.root, self.target, self.renames = root, target, renames
        self.items = entries(root, target.old, target.head, renames)
        self.moved = moved_lines(root, target.old, target.head, renames)
        self.pairs = blocks(self.moved.olds, self.moved.news, min_lines)
        has_difft = shutil.which("difft") is not None
        self.groups = classify(root, self.items, self.moved, target.old, target.head, has_difft)
        self.card = card_text(target, self.items, self.moved, self.pairs, self.groups, has_difft, min_lines)

    def file(self, e, category, fresh):
        """Файл разбора: fresh — его строки, которых не было в разобранном снимке."""
        old, head = self.target.old, self.target.head
        patch = "" if e.binary else patch_for(self.root, e, old, head, self.renames)
        moved_add, moved_del = self.moved.counts(e)
        f = {
            "status": e.status,
            "old": e.old,
            "new": e.new,
            "sim": e.sim,
            "add": e.add,
            "del": e.dele,
            "binary": e.binary,
            "moved_add": moved_add,
            "moved_del": moved_del,
            "category": category,
            "patch": patch,
            "lines": head_lines(self.root, e, head, patch),
            "moved_old": self.moved.old_lines(e),
            "moved_new": self.moved.new_lines(e),
            "fresh": fresh,
        }
        f["key"] = file_key(f)
        return f

    def data(self, fresh=None):
        """Данные страницы. fresh — строки файлов по новому пути, которых не было в разобранном снимке:
        их называет живой разбор."""
        category = {id(e): k for k, es in self.groups.items() for e in es}
        return {
            "title": self.target.title,
            "repo": os.path.basename(self.root),
            "old": self.target.old,
            "head": self.target.head,
            "files": [self.file(e, category[id(e)], (fresh or {}).get(e.new, [])) for e in self.items],
            "card": self.card,
            "pairs": [
                {"from": a, "from_start": a1, "from_end": a2, "to": b, "to_start": b1, "to_end": b2}
                for a, a1, a2, b, b1, b2, _ in self.pairs
            ],
        }
