"""Содержимое каталога разметки: данные страницы и дифф с номерами строк для агента."""

import os

import catalog
from patch import numbered

# Правила аннотации проекта поверх раздела «Аннотация» SKILL.md, путь от корня репозитория MR:
# docs/agents/ — место правил агента в проекте, и один путь во всех проектах агент находит без настройки
RULES = "docs/agents/agent-diff-annotations.md"
# Те же правила для вычитки файлов: замечания к тексту, а не к правкам, поэтому свой файл
READ_RULES = "docs/agents/agent-diff-read-annotations.md"


def project_rules(root, rules=RULES):
    """rules (RULES или READ_RULES), если файл есть в рабочем дереве репозитория root. Правка правил действует со следующего разбора
    без коммита, а MR по ссылке или диапазону, который их правит, разбирается по правилам рабочего дерева,
    а не своим."""
    return rules if os.path.isfile(os.path.join(root, rules)) else None


NUMBERED_HEADER = (
    "# Перед строкой два столбца номеров: левый — в старой версии файла, правый — в новой.\n"
    "# У добавленной строки заполнен только правый, у удалённой — только левый.\n"
    "# Строка без номеров с `# ↰` или `# ↳` над блоком — пометка, а не строка файла: `↰ перенесено из` — блок\n"
    "# добавлен, и указан его источник, `↳ перенесено в` — блок удалён, и указано, куда он ушёл. Перенесённое\n"
    "# не комментируют как новое: комментарий — правке вокруг и смене контекста (импорты, область видимости).\n\n"
)


def span(path, start, end):
    return f"{path}:{start}–{end}"


def marks(f, pairs):
    """Пометки переноса файла по парам блоков: над добавленным блоком — его источники, над удалённым — назначения."""
    result = []
    for p in pairs:
        if f["new"] == p["to"]:
            text = f"# ↰ перенесено из {span(p['from'], p['from_start'], p['from_end'])}"
            result.append(("new", p["to_start"], p["to_end"], text))
        if f["old"] == p["from"]:
            text = f"# ↳ перенесено в {span(p['to'], p['to_start'], p['to_end'])}"
            result.append(("old", p["from_start"], p["from_end"], text))
    return result


def prepare(root, path, data, live=None):
    """Пишет в каталог разметки разбор data. live — как снова снять рабочее дерево: с ним сервер показывает правки
    после разбора, а без него разбор ссылки или диапазона не меняется. Возвращает путь к правилам проекта или None."""
    data["live"] = live
    data["rules"] = project_rules(root, READ_RULES if live and live.get("doc") is not None else RULES)
    pairs = data["pairs"]
    reading = [numbered(f["patch"], marks(f, pairs)) for f in data["files"] if f["category"] == "read"]
    other = [numbered(f["patch"], marks(f, pairs)) for f in data["files"] if f["category"] != "read" and f["patch"]]
    catalog.write_analysis(path, data, NUMBERED_HEADER + "\n".join(reading), NUMBERED_HEADER + "\n".join(other))
    return data["rules"]
