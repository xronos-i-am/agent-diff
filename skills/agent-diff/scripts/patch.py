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


def ensure_context(patch_text, file_lines, target_lines, path=None, context=3):
    """Дополняет патч контекстными ханками из file_lines вокруг target_lines.

    Ханк — только строки `' '` текущего снимка, поэтому таблица диффа по-прежнему показывает фактические
    строки файла: вокруг Треда, чьи строки правка сдвинула или стёрла из патча, раскрывается обычный
    контекст диффа. Пустой патч (все правки файла откачены) получает заголовок файла и контекстные ханки."""
    hunks = hunk_ranges(patch_text)
    targets = [(old_of_new(hunks, n), n) for n in target_lines]
    return context_hunks(patch_text, file_lines, [(old, new) for old, new in targets if old], path, context)


def old_of_new(hunks, n):
    """Номер строки n новой версии в старой по ханкам патча; добавлена или переписана — None."""
    shift = 0
    for _, old_count, new_start, new_count in hunks:
        start = new_start if new_count else new_start + 1
        if n < start:
            break
        if n < start + new_count:
            return None
        shift += new_count - old_count
    return n - shift


def context_hunks(patch_text, file_lines, targets, path=None, context=3):
    """Патч с контекстными ханками вокруг строк targets — пар (строка старой версии, строка новой).

    Место ханка задаёт новая строка пары, а начало нумерации старой стороны — их разница: у Треда
    старой стороны она равна сдвигу правок выше. Ханки не пересекают существующие и идут по возрастанию."""
    count = len(file_lines)
    if not count or not targets:
        return patch_text
    shown = side_lines(patch_text)["new"]
    taken = [(ns, ns + nl - 1) for _, _, ns, nl in hunk_ranges(patch_text) if nl]
    ranges = []
    for old, new in targets:
        if not new or new < 1 or new > count or new in shown:
            continue
        start, end = _clip(max(1, new - context), min(count, new + context), new, taken)
        if start > end:
            continue
        shift = new - old
        # Соседние диапазоны одного сдвига сливаются: между ними нет пропущенных строк
        if ranges and start <= ranges[-1][1] + 1 and shift == ranges[-1][2]:
            ranges[-1] = (ranges[-1][0], max(ranges[-1][1], end), shift)
        else:
            ranges.append((start, end, shift))
    if not ranges:
        return patch_text
    hunks = [_context_hunk(file_lines, start, end, start - shift) for start, end, shift in ranges]
    if patch_text:
        return _insert_hunks(patch_text, hunks)
    head = [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}"] if path else []
    return "\n".join([*head, *hunks])


def _clip(start, end, line, taken):
    """Диапазон контекста без строк существующих ханков: они уже нарисованы со своими номерами."""
    for first, last in taken:
        if last < start or first > end:
            continue
        if line > last:
            start = last + 1
        else:
            end = first - 1
    return start, end


def _context_hunk(file_lines, start, end, old_start):
    """Контекстный ханк @@ -old_start,count +start,count @@ без добавленных и удалённых строк."""
    count = end - start + 1
    body = [f" {file_lines[n - 1]}" for n in range(start, end + 1)]
    return "\n".join([f"@@ -{old_start},{count} +{start},{count} @@", *body])


def _insert_hunks(patch_text, hunks):
    """Ханки встают в патч по возрастанию старого номера строки, заголовок файла остаётся первым.

    При равном старом номере (вставка перед контекстом) порядок задаёт новый: таблица диффа идёт
    по строкам файла."""
    lines = patch_text.split("\n")
    starts = [i for i, line in enumerate(lines) if HUNK.match(line)]
    head = lines[: starts[0]] if starts else lines
    blocks = []
    for k, start in enumerate(starts):
        end = starts[k + 1] if k + 1 < len(starts) else len(lines)
        blocks.append((_start(lines[start]), "\n".join(lines[start:end])))
    for hunk in hunks:
        blocks.append((_start(hunk.split("\n")[0]), hunk))
    blocks.sort(key=lambda item: item[0])
    return "\n".join([*head, *(block for _, block in blocks)])


def _start(header):
    """Номера начала ханка в старой и новой версиях — ключ порядка ханков."""
    m = HUNK.match(header)
    return int(m[1]), int(m[3])


def hunk_ranges(patch):
    """Ханки патча четвёрками (старая строка, старых строк, новая строка, новых строк)."""
    return [(h.old_start, h.old_count, h.new_start, h.new_count) for f in parse_diff(patch) for h in f.hunks]
