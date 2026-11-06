"""Каталог разметки: данные страницы, дифф с номерами строк для агента, описание и коммиты."""

import contextlib
import json
import os
import shutil
from collections import defaultdict

from card import card_text
from gitcmd import DIFF, git, out
from mechanics import blocks, classify, moved_lines
from patch import numbered

# Данные страницы на снимке рабочего дерева новее разобранного: их пишет сервер страницы, а не агент
LIVE = "live.json"

# Правила аннотации проекта поверх раздела «Аннотация» SKILL.md, путь от корня репозитория MR:
# docs/agents/ — место правил агента в проекте, и один путь во всех проектах агент находит без настройки
RULES = "docs/agents/agent-diff-annotations.md"


def project_rules(root):
    """RULES, если файл есть в рабочем дереве репозитория root. Правка правил действует со следующего разбора
    без коммита, а MR по ссылке или диапазону, который их правит, разбирается по правилам рабочего дерева,
    а не своим."""
    return RULES if os.path.isfile(os.path.join(root, RULES)) else None


# Файлы, где отступ — синтаксис: смена отступа в них — правка, и дифф её показывает
INDENT_SYNTAX = {".py", ".pyi", ".yml", ".yaml", ".slim", ".haml", ".pug", ".jade", ".sass", ".styl",
                 ".coffee", ".nim", ".fs", ".fsx", ".elm", ".hs", ".nix", ".mk"}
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
    """Строки файла на head: из них страница раскрывает контекст, скрытый между ханками."""
    if not patch or e.status == "D":
        return []
    text = git(root, "show", f"{head}:{e.new}").stdout
    return text.split("\n")[:-1] if text.endswith("\n") else text.split("\n")


NUMBERED_HEADER = ("# Перед строкой два столбца номеров: левый — в старой версии файла, правый — в новой.\n"
                   "# У добавленной строки заполнен только правый, у удалённой — только левый.\n\n")


def analyze(root, title, old, head, items, renames, min_lines):
    """Механика файлов items: перенесённые строки и блоки, разделы карты и сама карта текстом."""
    by_old = {e.old: e for e in items if e.old}
    by_new = {e.new: e for e in items if e.new}
    olds, news = moved_lines(root, old, head, renames, by_old, by_new)
    pairs = blocks(olds, news, min_lines)
    has_difft = shutil.which("difft") is not None
    groups = classify(root, items, old, head, has_difft)
    card = card_text(title, old, head, items, olds, news, pairs, groups, has_difft, min_lines)
    return olds, news, pairs, groups, card


def map_data(root, title, old, head, items, groups, olds, news, pairs, card, renames):
    """Данные страницы и патчи с номерами строк: файлы «читать» и остальные."""
    category = {id(e): k for k, es in groups.items() for e in es}
    moved_old, moved_new = defaultdict(list), defaultdict(list)
    for p, n, _ in olds:
        moved_old[p].append(n)
    for p, n, _ in news:
        moved_new[p].append(n)

    files, reading, other = [], [], []
    for e in items:
        patch = "" if e.binary else patch_for(root, e, old, head, renames)
        files.append({
            "status": e.status, "old": e.old, "new": e.new, "sim": e.sim,
            "add": e.add, "del": e.dele, "binary": e.binary,
            "moved_add": e.moved_add, "moved_del": e.moved_del,
            "category": category[id(e)], "patch": patch, "lines": head_lines(root, e, head, patch),
            "moved_old": moved_old.get(e.old, []), "moved_new": moved_new.get(e.new, []),
        })
        if category[id(e)] == "read":
            reading.append(numbered(patch))
        elif patch:
            other.append(numbered(patch))

    data = {
        "title": title, "repo": os.path.basename(root), "old": old, "head": head,
        "files": files, "card": card,
        "pairs": [{"from": a, "from_start": a1, "from_end": a2, "to": b, "to_start": b1, "to_end": b2}
                  for a, a1, a2, b, b1, b2, _ in pairs],
    }
    return data, reading, other


def prepare(root, path, desc, title, old, head, items, groups, olds, news, pairs, card, renames, live=None):
    """live — как снова снять рабочее дерево: с ним сервер показывает правки после разбора, а без него
    разбор ссылки или диапазона не меняется. Возвращает путь к правилам проекта или None."""
    os.makedirs(path, exist_ok=True)
    data, reading, other = map_data(root, title, old, head, items, groups, olds, news, pairs, card, renames)
    data["live"] = live
    data["rules"] = project_rules(root)
    with open(os.path.join(path, "map.json"), "w") as f:
        json.dump(data, f, ensure_ascii=False)
    # Новый разбор — на новом снимке: прежние живые данные описывают правки после старого
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(path, LIVE))
    for name, chunks in (("read.diff", reading), ("other.diff", other)):
        with open(os.path.join(path, name), "w") as f:
            f.write(NUMBERED_HEADER + "\n".join(chunks))
    with open(os.path.join(path, "mr.md"), "w") as f:
        f.write(f"# Описание MR\n\n{desc or '(нет)'}\n\n# Коммиты\n\n")
        f.write(out(root, "log", "--format=- %h %s", f"{old}..{head}") + "\n")
    return data["rules"]
