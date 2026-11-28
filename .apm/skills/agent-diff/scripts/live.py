"""Правки рабочего дерева после разбора: сервер страницы снимает рабочее дерево заново и показывает
новый дифф без нового анализа. Строки, изменённые с разобранного снимка, страница помечает серыми
номерами, а комментарии агента и сообщения человека переезжают на свои строки нового снимка."""

import annotate
import catalog
import onto
from analysis import Analysis
from delta import delta
from resolve import resolve_live


def load(path, analyzed):
    """Данные страницы на снимке новее разобранного или None: живых нет или они от прежнего разбора."""
    data = catalog.read_live(path)
    return data if data and data.get("analyzed") == analyzed else None


def refresh(path):
    """Снимает рабочее дерево разбора path и пересобирает live.json, если снимок ушёл от показанного.

    True — данные страницы изменились; у разбора без живого режима и у цели, ушедшей от разбора, всегда False."""
    m = catalog.read_analysis(path)
    cfg = m.get("live")
    if not cfg:
        return False
    cur = load(path, m["head"])
    shown = cur["head"] if cur else m["head"]
    root = cfg["root"]
    target = resolve_live(m)
    if target is None or target.head == shown:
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


def carry_messages(messages, m, cur):
    """Записи с местом на снимке (сообщения человека, вопросы и комментарии агента) на показанном снимке:
    у каждой снимок свой, и дельта у него своя. Снимка уже нет в репозитории — пути и строки остаются как есть."""
    cfg = m.get("live")
    if not cfg:
        return messages
    shown = cur or m
    head = shown["head"]
    files = shown["files"]
    deltas = {}
    index = annotate.FileIndex(files)
    out = []
    for n in messages:
        snap = n.get("snapshot")
        if snap and snap != head:
            if snap not in deltas:
                deltas[snap] = delta(cfg["root"], snap, head, cfg["renames"])
            out.append(onto.message(n, deltas[snap], index))
        else:
            out.append(n)
    return out


def carry_groups(ann_groups, m, cur):
    """Группы аннотации разбора m на показанном снимке: cur — живые данные из load или None."""
    cfg = m.get("live")
    if cfg and cur:
        return onto.groups(
            ann_groups, m["files"], cur["files"], delta(cfg["root"], m["head"], cur["head"], cfg["renames"])
        )
    return ann_groups
