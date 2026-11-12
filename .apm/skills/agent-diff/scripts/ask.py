"""Вопросы агента человеку: --ask кладёт вопрос в questions.jsonl, --withdraw снимает его. Вопрос — обсуждение
`q:<n>` (docs/discussions.md): ответ человека идёт обычным фрагментом с thread `q:<n>`."""

import catalog
import discussions
import live
from patch import side_lines


def _name(f, side):
    """Путь файла на стороне side: у удалённого или созданного — тот, что есть."""
    return (f["old"] or f["new"]) if side == "old" else (f["new"] or f["old"])


def _find_file(files, path, side):
    """Сторона и файл показанного снимка, который называется path. Без стороны — по точному пути: новому, а нет —
    старому, так что удалённый файл получает сторону old."""
    if side:
        return side, next((f for f in files if _name(f, side) == path), None)
    for side_, key in (("new", "new"), ("old", "old")):
        found = next((f for f in files if f[key] == path), None)
        if found:
            return side_, found
    return "new", None


def anchor(path, m, file, side, line):
    """Место вопроса на показанном снимке разбора m из path или ValueError, когда файла или строки в диффе нет."""
    cur = live.load(path, m.get("head"))
    shown = cur or m
    side_, f = _find_file(shown["files"], file, side)
    if f is None:
        raise ValueError(f"в диффе показанного снимка нет файла {file}; назовите путь из диффа в --path")
    if line is not None and line not in side_lines(f.get("patch") or "")[side_]:
        raise ValueError(f"{file}:{line} ({side_}) нет в диффе показанного снимка; укажите строку из диффа "
                         f"и сторону в --side")
    return {"path": _name(f, side_), "side": side_,
            "start": line, "end": line, "snapshot": shown["head"]}


def ask(path, text, file=None, side=None, line=None):
    """Записывает вопрос и возвращает его id `q:<n>`; нет файла или строки в диффе — ValueError, и вопроса нет."""
    # Каталога без разбора вопрос не нужен: страницы, где он появился бы, нет
    m = catalog.read_analysis(path)
    place = None if file is None else anchor(path, m, file, side, line)
    return discussions.question_id(catalog.add_question(path, text, place)["id"])


def withdraw(path, question):
    """Снимает вопрос `q:<n>`, как кнопка «✓ решено»; такого вопроса нет — ValueError."""
    known = {discussions.question_id(q["id"]) for q in catalog.read_questions(path)}
    if question not in known:
        raise ValueError(f"нет вопроса {question} в {catalog.questions_file(path)}; номер — в выводе --ask"
                         + (f", есть: {', '.join(sorted(known))}" if known else ""))
    catalog.set_status(path, question, "resolved")
