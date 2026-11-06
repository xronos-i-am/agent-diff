"""Содержимое каталога разметки: данные страницы, дифф с номерами строк для агента, описание и коммиты."""

import os

import catalog
from gitcmd import out
from patch import numbered

# Правила аннотации проекта поверх раздела «Аннотация» SKILL.md, путь от корня репозитория MR:
# docs/agents/ — место правил агента в проекте, и один путь во всех проектах агент находит без настройки
RULES = "docs/agents/agent-diff-annotations.md"


def project_rules(root):
    """RULES, если файл есть в рабочем дереве репозитория root. Правка правил действует со следующего разбора
    без коммита, а MR по ссылке или диапазону, который их правит, разбирается по правилам рабочего дерева,
    а не своим."""
    return RULES if os.path.isfile(os.path.join(root, RULES)) else None


NUMBERED_HEADER = ("# Перед строкой два столбца номеров: левый — в старой версии файла, правый — в новой.\n"
                   "# У добавленной строки заполнен только правый, у удалённой — только левый.\n\n")


def prepare(root, path, desc, data, live=None):
    """Пишет в каталог разметки разбор data. live — как снова снять рабочее дерево: с ним сервер показывает правки
    после разбора, а без него разбор ссылки или диапазона не меняется. Возвращает путь к правилам проекта или None."""
    data["live"] = live
    data["rules"] = project_rules(root)
    reading = [numbered(f["patch"]) for f in data["files"] if f["category"] == "read"]
    other = [numbered(f["patch"]) for f in data["files"] if f["category"] != "read" and f["patch"]]
    log = out(root, "log", "--format=- %h %s", f"{data['old']}..{data['head']}")
    catalog.write_analysis(path, data, NUMBERED_HEADER + "\n".join(reading), NUMBERED_HEADER + "\n".join(other),
                           f"# Описание MR\n\n{desc or '(нет)'}\n\n# Коммиты\n\n{log}\n")
    return data["rules"]
