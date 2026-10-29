"""Строки патча с номерами в старой и новой версии файла."""

import re

# Начало и число строк ханка в старой и новой версии; без числа строк в ханке одна строка
HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def hunk_lines(patch):
    """Строки патча с номерами: (знак, номер в старой версии, номер в новой, текст)."""
    ol = nl = 0
    in_hunk = False
    for line in patch.split("\n"):
        m = HUNK.match(line)
        if m:
            ol, nl, in_hunk = int(m[1]), int(m[3]), True
            yield "@", None, None, line
        elif line.startswith("diff --git "):
            in_hunk = False
            yield "h", None, None, line
        elif not in_hunk or not line or line[0] not in "-+ ":
            yield "h", None, None, line
        elif line[0] == "-":
            yield "-", ol, None, line
            ol += 1
        elif line[0] == "+":
            yield "+", None, nl, line
            nl += 1
        else:
            yield " ", ol, nl, line
            ol += 1
            nl += 1


def side_lines(patch):
    """Номера строк патча по сторонам: только на них страница ставит комментарий."""
    lines = {"old": set(), "new": set()}
    for _, lo, ln, _ in hunk_lines(patch):
        if lo:
            lines["old"].add(lo)
        if ln:
            lines["new"].add(ln)
    return lines


def numbered(patch):
    """Дифф с номерами строк обеих версий: агенту не нужно считать их по заголовкам @@."""
    rows = []
    for sign, o, n, text in hunk_lines(patch):
        if sign in "-+ ":
            rows.append(f"{o or '':>5} {n or '':>5} {text}")
        else:
            rows.append(text)
    return "\n".join(rows)
