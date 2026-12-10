"""Правки рабочего дерева после разбора: сервер страницы снимает рабочее дерево заново и показывает
новый дифф без нового анализа. Комментарии агента и сообщения человека переезжают на свои строки
нового снимка."""

import annotate
import catalog
import onto
import patch
from analysis import Analysis, file_key
from delta import delta, remap
from gitcmd import git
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
    data = Analysis(root, target, cfg["renames"], cfg["min_lines"]).data()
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
            # Копия: страница помечает Тред устаревшим, не трогая сообщение журнала
            out.append({**n})
    return out


def carry_groups(ann_groups, m, cur):
    """Группы аннотации разбора m на показанном снимке: cur — живые данные из load или None."""
    cfg = m.get("live")
    if cfg and cur:
        return onto.groups(
            ann_groups, m["files"], cur["files"], delta(cfg["root"], m["head"], cur["head"], cfg["renames"])
        )
    return ann_groups


def keep_threads(files, messages, head, root, was=None):
    """Файлы показанного снимка с Тредами, чьи строки ушли из патча.

    Вокруг строки Треда, которую правка сдвинула или стёрла из патча, раскрывается контекст неизменённых
    строк текущего снимка. Файл с Тредами, пропавший из диффа (правки откачены целиком или файл удалён
    с диска), остаётся на странице карточкой: тред не уезжает в шапку файла или «Вне диффа» и встаёт
    в порядке файлов разбора, а не в конец страницы."""
    batches = {}
    for n in messages:
        if n.get("side") not in ("new", "old") or not n.get("path"):
            continue
        batches.setdefault(n["path"], []).append(n)
    for path, threads in batches.items():
        i = _index(files, path)
        if i is not None:
            _extend(files[i], threads, path)
        else:
            _place(files, _card(path, threads, head, root, was or []), path, was or [])
    return files


def _index(files, path):
    """Индекс файла разбора по старому или новому пути; None — такого файла на странице нет."""
    return next((i for i, f in enumerate(files) if path in (f.get("old"), f.get("new"))), None)


def _place(files, card, path, was):
    """Карточка встаёт на место файла в порядке разбора, а не в конец страницы."""
    order = _rank(was, path)
    for i, f in enumerate(files):
        rank = _rank(was, f.get("old"), f.get("new"))
        if order is not None and rank is not None and rank > order:
            files.insert(i, card)
            return
    files.append(card)


def _rank(was, *paths):
    """Индекс файла в порядке разбора по любому из его путей; None — такого файла в разборе не было."""
    wanted = {p for p in paths if p}
    return next((i for i, x in enumerate(was) if wanted & {p for p in (x.get("old"), x.get("new")) if p}), None)


def _extend(f, threads, path):
    """Дополняет патч файла контекстом вокруг строк Тредов, которых в нём нет; ключ считается заново."""
    new_lines, old_pairs = _pairs(threads, f.get("patch") or "")
    if not new_lines and not old_pairs:
        return
    lines = f.get("lines") or []
    text = patch.ensure_context(f.get("patch") or "", lines, new_lines, path)
    f["patch"] = patch.context_hunks(text, lines, old_pairs, path) if old_pairs else text
    if "key" in f:
        f["key"] = file_key({k: v for k, v in f.items() if k != "key"})


def _pairs(threads, patch_text):
    """Строки новой стороны для контекста и пары (старая строка, новая) для старой; помечает устаревшие.

    Тред, чьей строки нет в патче, устаревает: участок диффа вокруг него правка стёрла, и страница
    раскрывает контекст заново. Новая сторона дополнительно едет по Дельте: её устаревание посчитал
    onto.message. Строка старой стороны между Снимками не меняется, но если удаление вокруг неё откатили,
    она тоже пропала из патча."""
    ranges = patch.side_lines(patch_text)
    hunks = patch.hunk_ranges(patch_text)
    new_lines, old_pairs = [], []
    for n in threads:
        lines = [x for x in (n.get("start"), n.get("end")) if x]
        if not lines:
            continue
        if n.get("side") == "new":
            # Страница ставит Тред после последней строки диапазона: она тоже должна быть в патче
            missing = [line for line in lines if line not in ranges["new"]]
            if missing:
                n["outdated"] = True
                new_lines += missing
            continue
        end = n.get("end") or n.get("start")
        if end in ranges["old"]:
            continue
        new = remap(hunks, end)
        if new is None:
            continue
        n["outdated"] = True
        old_pairs.append((end, new))
    return new_lines, old_pairs


def _card(path, threads, head, root, was):
    """Карточка файла с Тредами, пропавшего из диффа: откаченного целиком или удалённого с диска.

    Строк правок у неё нет: add и del нулевые, а патч — только контекст вокруг Тредов (или пустой
    у удалённого файла). Остальные поля повторяют файл разбора, чтобы карточка встала в свою группу."""
    meta = next((f for f in was if path in (f.get("old"), f.get("new"))), {})
    binary = bool(meta.get("binary"))
    there = _in_snapshot(root, head, path)
    lines = [] if binary or not there else _snapshot_lines(root, head, path)
    if lines:
        # Файл откачен к базе: номера старой и новой версии совпадают, обе стороны стоят на месте,
        # а все Треды файла устарели — их участков диффа больше нет
        pairs = [(x, x) for n in threads for x in (n.get("start"), n.get("end")) if x]
        patch_text = patch.context_hunks("", lines, pairs, path) if pairs else ""
    else:
        # Строк у карточки нет: файла на диске не осталось или он бинарный — держим только Треды
        for n in threads:
            if n.get("side") == "old":
                n.update(start=None, end=None, lost=False)
        patch_text = ""
    for n in threads:
        n["outdated"] = True
    card = {
        "status": "M" if there else "D",
        "old": path,
        "new": path if there else None,
        "sim": None,
        "add": 0,
        "del": 0,
        "binary": binary,
        "moved_add": 0,
        "moved_del": 0,
        "category": meta.get("category") or "read",
        "detail": "" if there else meta.get("detail") or "",
        "patch": patch_text,
        "lines": lines,
        "moved_old": [],
        "moved_new": [],
    }
    card["key"] = file_key(card)
    return card


def _in_snapshot(root, head, path):
    """Есть ли файл path на снимке head: у удалённого с диска карточка остаётся без строк."""
    return git(root, "cat-file", "-e", f"{head}:{path}", check=False).returncode == 0


def _snapshot_lines(root, head, path):
    """Строки файла path на снимке head; файла нет — пустой список."""
    r = git(root, "show", f"{head}:{path}", check=False)
    if r.returncode != 0:
        return []
    text = r.stdout
    return text.split("\n")[:-1] if text.endswith("\n") else text.split("\n")
