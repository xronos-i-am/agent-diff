"""Механика диффа: файлы MR, перенесённые строки и блоки, файлы без смысловых правок."""

import os
import re
import subprocess
import tempfile
from collections import defaultdict

from gitcmd import DIFF, git
from patch import HUNK

ANSI = re.compile(r"\x1b\[[0-9;]*m")


LEAD = re.compile(r"^\x1b\[([0-9;]*)m")


OLD_MOVED, NEW_MOVED = "35", "36"


MOVED_COLORS = [
    "color.diff.oldMoved=magenta", "color.diff.oldMovedAlternative=magenta",
    "color.diff.newMoved=cyan", "color.diff.newMovedAlternative=cyan",
    "color.diff.old=red", "color.diff.new=green",
    "color.diff.frag=normal", "color.diff.meta=normal",
    "color.diff.func=normal", "color.diff.context=normal",
]


class Entry:
    def __init__(self, status, old, new, sim):
        self.status, self.old, self.new, self.sim = status, old, new, sim
        self.add = self.dele = 0
        self.binary = False
        self.moved_add = self.moved_del = 0

    @property
    def path(self):
        return self.new or self.old

    def label(self):
        if self.status in "RC" and self.old != self.new:
            return f"{self.old} → {self.new}"
        return self.path


def entries(old, head, renames):
    raw = git(*DIFF, "-z", "--name-status", f"-M{renames}%", old, head).stdout.split("\0")
    result, i = [], 0
    while i < len(raw) and raw[i]:
        st = raw[i]
        kind, sim = st[0], int(st[1:]) if st[1:].isdigit() else None
        if kind in "RC":
            result.append(Entry(kind, raw[i + 1], raw[i + 2], sim))
            i += 3
        else:
            path = raw[i + 1]
            result.append(Entry(kind, None if kind == "A" else path, None if kind == "D" else path, sim))
            i += 2

    by_new = {e.path: e for e in result}
    raw = git(*DIFF, "-z", "--numstat", f"-M{renames}%", old, head).stdout.split("\0")
    i = 0
    while i < len(raw) and raw[i]:
        add, dele, path = raw[i].split("\t", 2)
        if path:
            i += 1
        else:
            path = raw[i + 2]
            i += 3
        e = by_new.get(path)
        if e is None:
            continue
        if add == "-":
            e.binary = True
        else:
            e.add, e.dele = int(add), int(dele)
    return result


def unquote(path):
    if path.startswith('"') and path.endswith('"'):
        return path[1:-1]
    return path


def moved_lines(old, head, renames, by_old, by_new):
    """Строки, которые git пометил как перенесённые, с файлом и номером строки."""
    args = [a for c in MOVED_COLORS for a in ("-c", c)]
    text = git(*args, *DIFF, "--color=always", "--color-moved=blocks",
               "--color-moved-ws=allow-indentation-change", "--ws-error-highlight=none",
               f"-M{renames}%", old, head).stdout
    olds, news = [], []
    a_path = b_path = None
    in_hunk = False
    ol = nl = 0
    for raw in text.split("\n"):
        line = ANSI.sub("", raw)
        if line.startswith("diff --git "):
            in_hunk = False
            continue
        if not in_hunk:
            if line.startswith("--- "):
                a_path = None if line == "--- /dev/null" else unquote(line[4:])[2:]
            elif line.startswith("+++ "):
                b_path = None if line == "+++ /dev/null" else unquote(line[4:])[2:]
            elif line.startswith("@@ "):
                in_hunk = True
        if line.startswith("@@ "):
            m = HUNK.match(line)
            ol, nl = int(m[1]), int(m[2])
            in_hunk = True
            continue
        if not in_hunk or not line:
            continue
        lead = LEAD.match(raw)
        code = lead[1] if lead else ""
        if line[0] == "-":
            if code == OLD_MOVED:
                olds.append((a_path, ol, line[1:].strip()))
                if a_path in by_old:
                    by_old[a_path].moved_del += 1
            ol += 1
        elif line[0] == "+":
            if code == NEW_MOVED:
                news.append((b_path, nl, line[1:].strip()))
                if b_path in by_new:
                    by_new[b_path].moved_add += 1
            nl += 1
        elif line[0] == " ":
            ol += 1
            nl += 1
    return olds, news


def runs(lines):
    """Сплошные отрезки строк одного файла."""
    result = []
    for path, n, text in lines:
        if result and result[-1][-1][0] == path and result[-1][-1][1] == n - 1:
            result[-1].append((path, n, text))
        else:
            result.append([(path, n, text)])
    return result


def blocks(olds, news, min_lines):
    """Пары «откуда → куда»: самые длинные совпадения новых отрезков со старыми."""
    old_runs = runs(olds)
    index = defaultdict(list)
    for r, run in enumerate(old_runs):
        for j, (_, _, text) in enumerate(run):
            index[text].append((r, j))
    pairs = []
    for run in runs(news):
        i = 0
        while i < len(run):
            best = (0, None, None)
            for r, j in index.get(run[i][2], ()):
                src = old_runs[r]
                n = 0
                while i + n < len(run) and j + n < len(src) and src[j + n][2] == run[i + n][2]:
                    n += 1
                if n > best[0]:
                    best = (n, r, j)
            n, r, j = best
            if n == 0:
                i += 1
                continue
            if n >= min_lines:
                src = old_runs[r]
                pairs.append((src[j][0], src[j][1], src[j + n - 1][1],
                              run[i][0], run[i][1], run[i + n - 1][1], n))
            i += n
    return pairs


def whitespace_only(e, old, head):
    return git(*DIFF, "--quiet", "-w", "--ignore-blank-lines",
               f"{old}:{e.old}", f"{head}:{e.new}", check=False).returncode == 0


def formatting_only(e, old, head, tmp):
    a = os.path.join(tmp, "a", os.path.basename(e.old))
    b = os.path.join(tmp, "b", os.path.basename(e.new))
    for path, rev, name in ((a, old, e.old), (b, head, e.new)):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(git("cat-file", "blob", f"{rev}:{name}", text=False).stdout)
    r = subprocess.run(["difft", "--check-only", "--exit-code", a, b], capture_output=True)
    return r.returncode == 0


def classify(items, old, head, has_difft):
    groups = defaultdict(list)
    with tempfile.TemporaryDirectory() as tmp:
        for e in items:
            changed = e.add + e.dele
            fully_moved = changed > 0 and e.moved_add == e.add and e.moved_del == e.dele
            if e.binary:
                groups["binary"].append(e)
            elif e.status in "RC" and changed == 0:
                groups["renamed" if e.status == "R" else "copied"].append(e)
            elif fully_moved:
                groups["moved"].append(e)
            elif e.status == "D":
                groups["deleted"].append(e)
            elif e.status == "A" or changed == 0:
                groups["read"].append(e)
            elif whitespace_only(e, old, head):
                groups["whitespace"].append(e)
            elif has_difft and formatting_only(e, old, head, tmp):
                groups["formatting"].append(e)
            else:
                groups["read"].append(e)
    return groups
