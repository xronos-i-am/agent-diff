"""Правила подачи аннотации: какой файл читает агент перед записью аннотации.

Берётся первый найденный файл, и файлы не сливаются: проектный, личный, образец из assets скилла."""

import os
from typing import NamedTuple

SKILLS = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..")


class Kind(NamedTuple):
    """Один вид правил: где лежат файл проекта, личный файл и образец и какой скилл ставит образец."""

    project: str  # путь от корня репозитория: docs/agents/ — место правил агента, и один путь во всех проектах агент находит без настройки
    personal: str  # имя файла в ${XDG_CONFIG_HOME:-~/.config}/agent-diff/
    sample: str  # образец в assets скилла: без копий разбор идёт по нему и получает его улучшения с новой версией
    skill: str


# Разбор правок
CHANGES = Kind(
    "docs/agents/agent-diff-annotations.md",
    "annotations.md",
    os.path.join(SKILLS, "agent-diff", "assets", "rules.md"),
    "agent-diff",
)
# Вычитка файлов: замечания к тексту, а не к правкам, поэтому свои правила
READING = Kind(
    "docs/agents/agent-diff-read-annotations.md",
    "read-annotations.md",
    os.path.join(SKILLS, "agent-diff-read", "assets", "rules.md"),
    "agent-diff-read",
)
# Ревью ветки: Находки code-review в аннотации, поэтому свои правила подачи
REVIEW = Kind(
    "docs/agents/agent-diff-review-annotations.md",
    "review-annotations.md",
    os.path.join(SKILLS, "agent-diff-review", "assets", "rules.md"),
    "agent-diff-review",
)


def kind(mode="changes"):
    return {"changes": CHANGES, "reading": READING, "review": REVIEW}[mode]


def config_dir():
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "agent-diff")


def missing_sample(k):
    """Текст ошибки, когда образца вида k нет: что поставить."""
    return f"нет образца правил аннотации {os.path.normpath(k.sample)}: поставьте скилл {k.skill} целиком"


def find(root, mode="changes"):
    """Путь первого найденного файла правил: проекта root, личный, образец. Правка файла действует со следующего
    разбора без коммита, а MR по ссылке или диапазону, который их правит, разбирается по правилам рабочего дерева,
    а не своим. Образца нет — SystemExit с тем, что поставить."""
    k = kind(mode)
    for path in (os.path.join(root, k.project), os.path.join(config_dir(), k.personal), k.sample):
        if os.path.isfile(path):
            return os.path.realpath(path)
    raise SystemExit(missing_sample(k))
