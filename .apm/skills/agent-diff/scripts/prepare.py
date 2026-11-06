"""Каталог разметки: данные страницы, дифф с номерами строк для агента, описание и коммиты."""

import contextlib
import json
import os

from gitcmd import out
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


NUMBERED_HEADER = ("# Перед строкой два столбца номеров: левый — в старой версии файла, правый — в новой.\n"
                   "# У добавленной строки заполнен только правый, у удалённой — только левый.\n\n")


def prepare(root, path, desc, data, live=None):
    """Пишет каталог разбора data. live — как снова снять рабочее дерево: с ним сервер показывает правки
    после разбора, а без него разбор ссылки или диапазона не меняется. Возвращает путь к правилам проекта или None."""
    os.makedirs(path, exist_ok=True)
    data["live"] = live
    data["rules"] = project_rules(root)
    with open(os.path.join(path, "map.json"), "w") as f:
        json.dump(data, f, ensure_ascii=False)
    # Новый разбор — на новом снимке: прежние живые данные описывают правки после старого
    with contextlib.suppress(FileNotFoundError):
        os.remove(os.path.join(path, LIVE))
    reading = [numbered(f["patch"]) for f in data["files"] if f["category"] == "read"]
    other = [numbered(f["patch"]) for f in data["files"] if f["category"] != "read" and f["patch"]]
    for name, chunks in (("read.diff", reading), ("other.diff", other)):
        with open(os.path.join(path, name), "w") as f:
            f.write(NUMBERED_HEADER + "\n".join(chunks))
    with open(os.path.join(path, "mr.md"), "w") as f:
        f.write(f"# Описание MR\n\n{desc or '(нет)'}\n\n# Коммиты\n\n")
        f.write(out(root, "log", "--format=- %h %s", f"{data['old']}..{data['head']}") + "\n")
    return data["rules"]
