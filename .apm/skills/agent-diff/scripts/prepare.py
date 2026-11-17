"""Содержимое каталога разметки: данные страницы и дифф с номерами строк для агента."""

import catalog
import rules
from patch import numbered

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


def rules_mode(live):
    """Вид правил подачи по параметрам живого режима: вычитка, ревью ветки или разбор правок."""
    if live and live.get("doc") is not None:
        return "reading"
    if live and live.get("review"):
        return "review"
    return "changes"


def prepare(root, path, data, live=None):
    """Пишет в каталог разметки разбор data. live — как снова снять рабочее дерево: с ним сервер показывает правки
    после разбора, а без него разбор ссылки или диапазона не меняется.

    Возвращает правила аннотации тремя полями: mode — вид правил, path — абсолютный путь, по которому агент
    читает файл, display — тот же путь с домашним каталогом, заменённым на `~`, для человека."""
    data["live"] = live
    mode = rules_mode(live)
    path_rules = rules.find(root, mode)
    data["rules"] = {"mode": mode, "path": path_rules, "display": rules.display(path_rules)}
    pairs = data["pairs"]
    reading = [numbered(f["patch"], marks(f, pairs)) for f in data["files"] if f["category"] == "read"]
    other = [numbered(f["patch"], marks(f, pairs)) for f in data["files"] if f["category"] != "read" and f["patch"]]
    catalog.write_analysis(path, data, NUMBERED_HEADER + "\n".join(reading), NUMBERED_HEADER + "\n".join(other))
    return data["rules"]
