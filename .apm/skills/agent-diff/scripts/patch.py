"""Чтение вывода git diff: файлы с путями, их ханки и строки с номерами в старой и новой версии."""

import re
from collections import namedtuple

# Начало и число строк ханка в старой и новой версии; без числа строк в ханке одна строка
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")

ESCAPE = re.compile(rb'\\([0-3][0-7]{2}|[abtnvfr"\\])')
ESCAPES = {
    b"a": b"\a",
    b"b": b"\b",
    b"t": b"\t",
    b"n": b"\n",
    b"v": b"\v",
    b"f": b"\f",
    b"r": b"\r",
    b'"': b'"',
    b"\\": b"\\",
}

ANSI = re.compile(r"\x1b\[[0-9;]*m")

# Строка ханка: знак (- + пробел или h у служебной), номера в старой и новой версии, текст со знаком
# без цвета и исходная строка
Line = namedtuple("Line", "sign old_no new_no text raw")
Hunk = namedtuple("Hunk", "old_start old_count new_start new_count header lines")


def unquote(path):
    """Путь в кавычках git — с экранированием как в C: восьмеричные коды — байты имени в UTF-8."""
    if len(path) < 2 or not (path.startswith('"') and path.endswith('"')):
        return path
    decoded = ESCAPE.sub(lambda m: ESCAPES.get(m[1]) or bytes([int(m[1], 8)]), path[1:-1].encode())
    return decoded.decode(errors="replace")


def header_path(line):
    """Путь из строки --- или +++ без префикса a/ или b/; у /dev/null пути нет. Git дописывает tab
    к имени с пробелом, и в кавычки он не входит."""
    name = unquote(line[4:].removesuffix("\t"))
    return None if name == "/dev/null" else name[2:]


class FilePatch:
    """Патч одного файла в выводе git diff. Пути берутся из строк --- и +++: у файла без ханков их нет."""

    def __init__(self):
        self.old = self.new = None
        self.headers = []
        self.hunks = []

    @property
    def path(self):
        return self.new or self.old


def parse_diff(text, color=False):
    """Файлы вывода git diff. Конец ханка — по счётчикам заголовка @@: внутри него строка `--- x`
    остаётся удалённой строкой, а не заголовком файла. color — вывод с --color: структура читается
    без цвета, а цвет остаётся в Line.raw. Без него escape-коды — часть текста файла."""
    files = []
    file = hunk = None
    ol = nl = left_old = left_new = 0
    for raw in text.split("\n"):
        line = ANSI.sub("", raw) if color else raw
        if left_old > 0 or left_new > 0:
            # Пустая строка без пробела — контекст при diff.suppressBlankEmpty
            sign = line[:1] or " "
            if sign == "-":
                hunk.lines.append(Line("-", ol, None, line, raw))
                ol += 1
                left_old -= 1
            elif sign == "+":
                hunk.lines.append(Line("+", None, nl, line, raw))
                nl += 1
                left_new -= 1
            elif sign == " ":
                hunk.lines.append(Line(" ", ol, nl, line, raw))
                ol += 1
                nl += 1
                left_old -= 1
                left_new -= 1
            else:
                hunk.lines.append(Line("h", None, None, line, raw))
            continue
        if file is None or line.startswith("diff --git "):
            file, hunk = FilePatch(), None
            files.append(file)
        m = HUNK.match(line)
        if m:
            left_old, left_new = int(m[2] or 1), int(m[4] or 1)
            ol, nl = int(m[1]), int(m[3])
            hunk = Hunk(ol, left_old, nl, left_new, line, [])
            file.hunks.append(hunk)
        elif hunk:
            hunk.lines.append(Line("h", None, None, line, raw))
        else:
            file.headers.append(line)
            if line.startswith("--- "):
                file.old = header_path(line)
            elif line.startswith("+++ "):
                file.new = header_path(line)
    return files


def hunk_lines(patch):
    """Строки патча с номерами: (знак, номер в старой версии, номер в новой, текст)."""
    for file in parse_diff(patch):
        for line in file.headers:
            yield "h", None, None, line
        for hunk in file.hunks:
            yield "@", None, None, hunk.header
            for line in hunk.lines:
                yield line.sign, line.old_no, line.new_no, line.text


def side_lines(patch):
    """Номера строк патча по сторонам: только на них страница ставит комментарий."""
    lines = {"old": set(), "new": set()}
    for _, lo, ln, _ in hunk_lines(patch):
        if lo:
            lines["old"].add(lo)
        if ln:
            lines["new"].add(ln)
    return lines


def numbered(patch, marks=()):
    """Дифф с номерами строк обеих версий: агенту не нужно считать их по заголовкам @@. marks — пометки
    (сторона old или new, первая и последняя строка блока, текст): пометка встаёт отдельной строкой без номеров
    над первой строкой блока, которая есть в патче, и номера не сдвигает."""
    pending = list(marks)
    rows = []
    for sign, o, n, text in hunk_lines(patch):
        if sign in "-+ ":
            for mark in [
                m
                for m in pending
                if (m[0] == "old" and sign == "-" and m[1] <= o <= m[2])
                or (m[0] == "new" and sign == "+" and m[1] <= n <= m[2])
            ]:
                pending.remove(mark)
                rows.append(mark[3])
            rows.append(f"{o or '':>5} {n or '':>5} {text}")
        else:
            rows.append(text)
    return "\n".join(rows)


def trim(patch, limit, anchors):
    """Патч, урезанный до limit строк целыми ханками, и сколько ханков и строк ушло: (патч, ханков, строк).

    Ханк с якорем остаётся сверх предела: на строку, к которой привязан комментарий или сообщение, страница
    должна показать диф. anchors — (сторона, строка) файла."""
    lines = patch.split("\n")
    starts = [i for i, line in enumerate(lines) if HUNK.match(line)]
    if len(lines) <= limit or not starts:
        return patch, 0, 0
    kept = lines[: starts[0]]
    used, dropped, dropped_lines = starts[0], 0, 0
    for k, a in enumerate(starts):
        body = lines[a : starts[k + 1] if k + 1 < len(starts) else len(lines)]
        m = HUNK.match(body[0])
        old = (int(m[1]), int(m[1]) + int(m[2] or 1))
        new = (int(m[3]), int(m[3]) + int(m[4] or 1))
        pinned = any(
            (old if side == "old" else new)[0] <= n < (old if side == "old" else new)[1] for side, n in anchors
        )
        if used + len(body) <= limit or pinned:
            kept += body
            used += len(body)
        else:
            dropped += 1
            dropped_lines += len(body)
    return "\n".join(kept), dropped, dropped_lines
