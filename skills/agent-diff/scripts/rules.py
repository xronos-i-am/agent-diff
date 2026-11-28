"""Правила подачи аннотации: какой файл читает агент перед записью аннотации.

Берётся первый найденный файл, и файлы не сливаются: проектный, личный, образец из assets скилла."""

import os
from typing import NamedTuple

SKILLS = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..")


class Kind(NamedTuple):
    """Один вид правил: где лежат файл проекта, личный файл и образец и какой скилл ставит образец."""

    project: str  # путь от корня репозитория: docs/agents/ — место правил агента, и один путь во всех проектах агент находит без настройки
    personal: str  # путь от ${XDG_CONFIG_HOME:-~/.config}/
    sample: str  # образец в assets скилла: без копий разбор идёт по нему и получает его улучшения с новой версией
    skill: str


# Разбор правок
CHANGES = Kind(
    "docs/agents/agent-diff-rules.md",
    "agent-diff/rules.md",
    os.path.join(SKILLS, "agent-diff", "assets", "rules.md"),
    "agent-diff",
)
# Вычитка файлов: замечания к тексту, а не к правкам, поэтому свои правила.
# Скилл переименован в agent-read-doc, а проектный и личный пути остались прежними: копии правил
# у людей уже лежат по этим путям, и переименование не должно их терять
READING = Kind(
    "docs/agents/agent-diff-read-rules.md",
    "agent-diff-read/rules.md",
    os.path.join(SKILLS, "agent-read-doc", "assets", "rules.md"),
    "agent-read-doc",
)
# Ревью ветки: чем ревьюить и как подавать Находки, поэтому свои правила
REVIEW = Kind(
    "docs/agents/agent-diff-review-rules.md",
    "agent-diff-review/rules.md",
    os.path.join(SKILLS, "agent-review-diff", "assets", "rules.md"),
    "agent-review-diff",
)


def kind(mode="changes"):
    return {"changes": CHANGES, "reading": READING, "review": REVIEW}[mode]


def config_dir():
    return os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")


def missing_sample(k):
    """Текст ошибки, когда образца вида k нет: что поставить."""
    return f"нет образца правил аннотации {os.path.normpath(k.sample)}: поставьте скилл {k.skill} целиком"


def display(path):
    """Путь для человека: домашний каталог заменён на `~`, чтобы в чате и шапке страницы не было чужого пути."""
    home = os.path.expanduser("~")
    if home and home != os.sep and (path == home or path.startswith(home + os.sep)):
        return "~" + path[len(home) :]
    return path


def find(root, mode="changes"):
    """Путь первого найденного файла правил: проекта root, личный, образец. Правка файла действует со следующего
    разбора без коммита, а MR по ссылке или диапазону, который их правит, разбирается по правилам рабочего дерева,
    а не своим. Образца нет — SystemExit с тем, что поставить."""
    k = kind(mode)
    for path in (os.path.join(root, k.project), os.path.join(config_dir(), k.personal), k.sample):
        if os.path.isfile(path):
            return os.path.realpath(path)
    raise SystemExit(missing_sample(k))
