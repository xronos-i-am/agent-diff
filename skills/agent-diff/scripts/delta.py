"""Дельта: изменения между двумя снимками одного разбора — куда уехал файл и куда уехала строка.
Форму ханков git знает только этот модуль."""

from gitcmd import DIFF, git
from patch import parse_diff


def remap(hunks, n):
    """Номер строки n старого снимка в новом по ханкам -U0 между ними; строка удалена — None.

    Переписанная строка остаётся на своём месте в переписанном куске: комментарий о ней ещё про него."""
    shift = 0
    for os_, ol, ns, nl in hunks:
        # У ханка без строк с одной стороны git пишет номер строки перед ним
        o, s = (os_ if ol else os_ + 1), (ns if nl else ns + 1)
        if n < o:
            break
        if n < o + ol:
            return s + min(n - o, nl - 1) if nl else None
        shift = s + nl - o - ol
    return n + shift


def locate(hunks, n):
    """Позиция строки n и признак устаревания (new_line, outdated) по ханкам -U0.

    Строка, которую правка только сдвинула, остаётся актуальной; изменённая встаёт на своё место
    в переписанном куске, а удалённая — на границу удаления: тред о ней остаётся в диффе и помечается
    устаревшим, а не уезжает в шапку файла."""
    shift = 0
    for os_, ol, ns, nl in hunks:
        # У ханка без строк с одной стороны git пишет номер строки перед ним
        o, s = (os_ if ol else os_ + 1), (ns if nl else ns + 1)
        if n < o:
            break
        if n < o + ol:
            if not nl:
                return max(1, s - 1), True
            return s + min(n - o, nl - 1), True
        shift = s + nl - o - ol
    return n + shift, False


class Delta:
    """Изменения от снимка к снимку. missing — снимка уже нет в репозитории: о правках ничего не известно,
    и пути и строки остаются как есть."""

    def __init__(self, moved=None, hunks=None, missing=False):
        # moved — новый путь переименованного файла по старому, у удалённого None; hunks — ханки -U0
        # по старому пути
        self._moved, self._hunks, self.missing = moved or {}, hunks or {}, missing

    def path(self, path):
        """Путь файла path старого снимка в новом; файл удалён — None."""
        return self._moved.get(path, path)

    def line(self, path, n):
        """Строка n файла path старого снимка в новом; строка или файл удалены — None."""
        if self.path(path) is None:
            return None
        return remap(self._hunks.get(path, []), n)

    def locate(self, path, n):
        """Позиция строки n файла path в новом снимке и признак устаревания; файла нет — (None, True)."""
        if self.missing:
            # Снимка нет в репозитории: о правках ничего не известно, строка остаётся как есть
            return n, False
        if self.path(path) is None:
            return None, True
        return locate(self._hunks.get(path, []), n)


# Дифф пары снимков не меняется, а нужен на каждый запрос страницы: пар за разбор столько, сколько
# раз правили рабочее дерево, и память кеша мала рядом с данными страницы
_deltas = {}


def _moves(root, frm, to, renames):
    """Новый путь по старому для переименованных файлов и None для удалённых; git не ответил — None.

    Отдельный вызов, а не пути из ханков: у файла, переименованного без правок, и у бинарного ханков нет."""
    r = git(root, *DIFF, "-z", "--name-status", f"-M{renames}%", frm, to, check=False)
    if r.returncode != 0:
        return None
    raw = r.stdout.split("\0")
    moved, i = {}, 0
    while i < len(raw) and raw[i]:
        if raw[i][0] == "R":
            moved[raw[i + 1]] = raw[i + 2]
            i += 3
        else:
            if raw[i][0] == "D":
                moved[raw[i + 1]] = None
            i += 2
    return moved


def delta(root, frm, to, renames):
    """Дельта от снимка frm к снимку to в репозитории root. renames — порог переименования в процентах,
    как в разборе: строки переименованного файла едут за ним, а не становятся новым файлом."""
    if frm == to:
        return Delta()
    key = (root, frm, to, renames)
    if key not in _deltas:
        r = git(root, *DIFF, "-U0", f"-M{renames}%", frm, to, check=False)
        moved = _moves(root, frm, to, renames) if r.returncode == 0 else None
        if moved is None:
            # Git не сравнил снимки — одного из них нет. Не в кеш: снимок может вернуться в репозиторий
            return Delta(missing=True)
        hunks = {}
        for f in parse_diff(r.stdout):
            if f.old and f.hunks:
                hunks[f.old] = [(h.old_start, h.old_count, h.new_start, h.new_count) for h in f.hunks]
        _deltas[key] = Delta(moved, hunks)
    return _deltas[key]
