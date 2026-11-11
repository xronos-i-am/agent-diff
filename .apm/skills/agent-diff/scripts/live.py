"""Правки рабочего дерева после разбора: сервер страницы снимает рабочее дерево заново и показывает
новый дифф без нового анализа. Строки, изменённые с разобранного снимка, страница помечает серыми
номерами, а комментарии агента и фрагменты человека переезжают на свои строки нового снимка."""

import catalog
import onto
from analysis import Analysis
from delta import delta
from resolve import resolve


def load(path, analyzed):
    """Данные страницы на снимке новее разобранного или None: живых нет или они от прежнего разбора."""
    data = catalog.read_live(path)
    return data if data and data.get("analyzed") == analyzed else None


def refresh(path):
    """Снимает рабочее дерево разбора path и пересобирает live.json, если снимок ушёл от показанного.

    True — данные страницы изменились; разбор ссылки или диапазона не живой и всегда False."""
    m = catalog.read_analysis(path)
    cfg = m.get("live")
    if not cfg:
        return False
    cur = load(path, m["head"])
    shown = cur["head"] if cur else m["head"]
    root = cfg["root"]
    target = resolve(root, None, cfg["remote"], cfg["base"])
    if target.head == shown:
        return False
    if target.head == m["head"]:
        catalog.remove_live(path)
        return True
    fresh = delta(root, m["head"], target.head, cfg["renames"]).fresh()
    data = Analysis(root, target, cfg["renames"], cfg["min_lines"]).data(fresh)
    data["analyzed"] = m["head"]
    data["live"] = cfg
    catalog.write_live(path, data)
    return True


def carry(ann, notes, m, cur):
    """Аннотация и фрагменты разбора m на показанном снимке: cur — живые данные из load или None.

    Фрагмент лежит на снимке, который человек видел, и дельта у каждого такого снимка своя.
    Снимка уже нет в репозитории — пути и строки остаются как есть."""
    cfg = m.get("live")
    if not cfg:
        return ann, notes
    head = (cur or m)["head"]
    between = lambda frm: delta(cfg["root"], frm, head, cfg["renames"])  # noqa: E731
    if cur:
        ann = onto.annotation(ann, m["files"], cur["files"], between(m["head"]))
    return ann, [onto.note(n, between(n["snapshot"])) if n.get("snapshot") else n for n in notes]
