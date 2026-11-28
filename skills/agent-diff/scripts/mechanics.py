"""Механика диффа: файлы MR, перенесённые строки и блоки, файлы без смысловых правок."""

import fnmatch
import os
import re
import subprocess
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

from gitcmd import DIFF, git
from patch import parse_diff

LEAD = re.compile(r"^\x1b\[([0-9;]*)m")
OLD_MOVED, NEW_MOVED = "35", "36"
# Заголовок каждой категории — в CATEGORY страницы: файл с ключом не оттуда пропал бы со страницы молча
CATEGORIES = ("renamed", "nocontent", "deleted", "binary", "generated", "read")
MOVED_COLORS = [
    "color.diff.oldMoved=magenta",
    "color.diff.oldMovedAlternative=magenta",
    "color.diff.newMoved=cyan",
    "color.diff.newMovedAlternative=cyan",
    "color.diff.old=red",
    "color.diff.new=green",
    "color.diff.frag=normal",
    "color.diff.meta=normal",
    "color.diff.func=normal",
    "color.diff.context=normal",
]
# Lock-файлы, логи, минифицированные и прочие сгенерированные артефакты: при обновлении версий дают тысячи
# строк, читать их незачем. Маска проверяется по имени файла. Большинство lock-файлов (yarn.lock, poetry.lock,
# uv.lock, Cargo.lock, Gemfile.lock, Pipfile.lock и др.) закрывает *.lock, а в списке остальные
GENERATED_PATTERNS = (
    "*.lock",
    "package-lock.json",
    "npm-shrinkwrap.json",
    "pnpm-lock.yaml",
    "bun.lockb",
    "go.sum",
    "apm.lock.yaml",
    "*.log",
    "*.min.js",
    "*.min.css",
    "*.js.map",
    "*.css.map",
    "*.pb.go",
    "*_pb2.py",
)


def is_generated(path):
    name = os.path.basename(path)
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in GENERATED_PATTERNS)


# Минифицированный файл — вывод сборки с именем, не попавшим в маски: строки в нём идут по сотни символов,
# и в диффе это килобайты в одну-две строки. Границы: файл от нескольких килобайт, средняя строка — от 200 символов
MINIFIED_BYTES, MINIFIED_LINE = 4096, 200


def is_minified(content):
    """Файл собран минификатором: от нескольких килобайт и строки в среднем по сотни символов. Размер считается
    в байтах, а длина строки — в символах: кириллица занимает два байта и иначе ужала бы порог вдвое."""
    if len(content) < MINIFIED_BYTES:
        return False
    text = content.decode(errors="replace")
    return len(text) / (text.count("\n") + 1) >= MINIFIED_LINE


ZERO_MODE = "000000"
SYMLINK_MODE, SUBMODULE_MODE = "120000", "160000"


class Entry:
    def __init__(self, status, old, new, sim):
        self.status, self.old, self.new, self.sim = status, old, new, sim
        self.add = self.dele = 0
        self.binary = False
        # Сабмодуль (режим 160000) — ссылка на коммит другого репозитория: его объекта здесь нет,
        # и файл ни на одной из сторон прочитать нельзя
        self.submodule = False
        # Режимы и сокращённые хеши объектов сторон из git diff --raw; у отсутствующей стороны режим 000000
        self.old_mode = self.new_mode = ZERO_MODE
        self.old_sha = self.new_sha = ""
        # Что поменялось у файла категории nocontent или generated: «пробелы», «режим 644 → 755»,
        # «минифицирован», … У остальных None
        self.detail = None

    @property
    def path(self):
        return self.new or self.old

    def label(self):
        if self.status == "R" and self.old != self.new:
            return f"{self.old} → {self.new}"
        return self.path


class Moved:
    """Перенесённые строки разбора: olds и news — (файл, номер, текст) старой и новой стороны."""

    def __init__(self, olds, news):
        self.olds, self.news = olds, news
        self.by_old, self.by_new = defaultdict(list), defaultdict(list)
        for p, n, _ in olds:
            self.by_old[p].append(n)
        for p, n, _ in news:
            self.by_new[p].append(n)

    def old_lines(self, e):
        return self.by_old.get(e.old, [])

    def new_lines(self, e):
        return self.by_new.get(e.new, [])

    def counts(self, e):
        """Сколько строк файла перенесено: в новую версию и из старой."""
        return len(self.new_lines(e)), len(self.old_lines(e))


def entries(root, old, head, renames):
    raw = git(root, *DIFF, "-z", "--raw", f"-M{renames}%", old, head).stdout.split("\0")
    result, i = [], 0
    while i < len(raw) and raw[i]:
        old_mode, new_mode, old_sha, new_sha, st = raw[i][1:].split(" ")
        kind, sim = st[0], int(st[1:]) if st[1:].isdigit() else None
        if kind == "R":
            e = Entry(kind, raw[i + 1], raw[i + 2], sim)
            i += 3
        else:
            path = raw[i + 1]
            e = Entry(kind, None if kind == "A" else path, None if kind == "D" else path, sim)
            i += 2
        e.submodule = SUBMODULE_MODE in (old_mode, new_mode)
        e.old_mode, e.new_mode, e.old_sha, e.new_sha = old_mode, new_mode, old_sha, new_sha
        result.append(e)

    by_new = {e.path: e for e in result}
    raw = git(root, *DIFF, "-z", "--numstat", f"-M{renames}%", old, head).stdout.split("\0")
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


def moved_lines(root, old, head, renames):
    """Строки, которые git пометил как перенесённые, с файлом и номером строки."""
    args = [a for c in MOVED_COLORS for a in ("-c", c)]
    text = git(
        root,
        *args,
        *DIFF,
        "--color=always",
        "--color-moved=blocks",
        "--color-moved-ws=allow-indentation-change",
        "--ws-error-highlight=none",
        f"-M{renames}%",
        old,
        head,
    ).stdout
    olds, news = [], []
    for file in parse_diff(text, color=True):
        for hunk in file.hunks:
            for line in hunk.lines:
                lead = LEAD.match(line.raw)
                code = lead[1] if lead else ""
                if line.sign == "-" and code == OLD_MOVED:
                    olds.append((file.old, line.old_no, line.text[1:].strip()))
                elif line.sign == "+" and code == NEW_MOVED:
                    news.append((file.new, line.new_no, line.text[1:].strip()))
    return Moved(olds, news)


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
    """Пары «откуда → куда»: самые длинные совпадения новых отрезков со старыми. При равной длине в пару
    идёт каждый старый блок, а не первый найденный: одинаковый boilerplate, удалённый в двух местах,
    не связывается с одним случайным источником."""
    old_runs = runs(olds)
    index = defaultdict(list)
    for r, run in enumerate(old_runs):
        for j, (_, _, text) in enumerate(run):
            index[text].append((r, j))
    pairs = []
    for run in runs(news):
        i = 0
        while i < len(run):
            best, found = 0, []
            for r, j in index.get(run[i][2], ()):
                src = old_runs[r]
                n = 0
                while i + n < len(run) and j + n < len(src) and src[j + n][2] == run[i + n][2]:
                    n += 1
                if n > best:
                    best, found = n, [(r, j)]
                elif n == best:
                    found.append((r, j))
            if best == 0:
                i += 1
                continue
            if best >= min_lines:
                # Совпадения внутри одного отрезка, наползающие друг на друга, — один и тот же источник
                ends = {}
                for r, j in found:
                    if ends.get(r, -1) >= j:
                        continue
                    ends[r] = j + best - 1
                    src = old_runs[r]
                    pairs.append(
                        (src[j][0], src[j][1], src[j + best - 1][1], run[i][0], run[i][1], run[i + best - 1][1], best)
                    )
            i += best
    return pairs


def blob(root, rev, path):
    """Содержимое файла на ревизии, как байты."""
    return git(root, "cat-file", "blob", f"{rev}:{path}", text=False).stdout


def significant(content):
    """Строки без пробельных символов по краям; пустые пропущены, пробелы внутри строки значимы."""
    return [s for s in (line.strip() for line in content.decode(errors="replace").split("\n")) if s]


def whitespace_only(old, new):
    """Файлы совпадают построчно без пробелов по краям строк и без пустых строк: любая смена отступа
    в любом формате — пробелы."""
    return significant(old) == significant(new)


def formatting_only(root, e, old, head, tmp):
    a = os.path.join(tmp, "a", os.path.basename(e.old))
    b = os.path.join(tmp, "b", os.path.basename(e.new))
    for path, rev, name in ((a, old, e.old), (b, head, e.new)):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "wb") as f:
            f.write(git(root, "cat-file", "blob", f"{rev}:{name}", text=False).stdout)
    r = subprocess.run(["difft", "--check-only", "--exit-code", a, b], capture_output=True, check=False)
    return r.returncode == 0


def short_mode(mode):
    """Права файла: 100644 → 644."""
    return mode[-3:]


def nocontent_note(root, e, head):
    """Пометка файла без содержимого — пустой файл, симлинк, сдвиг сабмодуля, смена режима — или None. Новый
    сабмодуль — новая зависимость, и его читают."""
    if e.submodule and e.status == "M":
        return f"сабмодуль {e.old_sha[:7]} → {e.new_sha[:7]}"
    if e.status == "A" and e.new_mode == SYMLINK_MODE:
        target = git(root, "cat-file", "blob", f"{head}:{e.new}", text=False).stdout.decode(errors="replace")
        return f"симлинк → {target.rstrip(chr(10))}"
    if e.status == "A" and e.add + e.dele == 0:
        return "пустой файл"
    if e.status == "M" and e.add + e.dele == 0 and e.old_mode != e.new_mode:
        return f"режим {short_mode(e.old_mode)} → {short_mode(e.new_mode)}"
    return None


WORKERS = min(8, os.cpu_count() or 1)


def pmap(fn, items):
    """fn по items в потоках, порядок как у items: git и difft — отдельные процессы, и потоки их ждут параллельно."""
    with ThreadPoolExecutor(WORKERS) as pool:
        return list(pool.map(fn, items))


def classify(root, items, old, head, has_difft):
    """Категория каждого файла. Перенос кода категории не даёт: в новом месте у кода другие импорты,
    область видимости и порядок выполнения, и файл с переносом читается, а перенесённые строки
    страница подсвечивает."""

    def category(e):
        changed = e.add + e.dele
        if is_generated(e.path):
            return "generated"
        if e.binary:
            return "binary"
        # У сабмодуля объекта в этом репозитории нет, и содержимого не прочитать
        if e.submodule:
            new = content = None
        else:
            new = blob(root, head, e.new) if e.new else None
            content = new if new is not None else blob(root, old, e.old)
        if content is not None and is_minified(content):
            e.detail = "минифицирован"
            return "generated"
        if e.status == "R" and changed == 0:
            return "renamed"
        if e.status == "D":
            return "deleted"
        if note := nocontent_note(root, e, head):
            e.detail = note
            return "nocontent"
        if e.submodule:
            return "read"
        if e.status == "A" or changed == 0:
            return "read"
        if whitespace_only(blob(root, old, e.old), new):
            e.detail = "пробелы"
            return "nocontent"
        if has_difft:
            with tempfile.TemporaryDirectory() as tmp:
                if formatting_only(root, e, old, head, tmp):
                    e.detail = "форматирование"
                    return "nocontent"
        return "read"

    groups = {k: [] for k in CATEGORIES}
    for e, k in zip(items, pmap(category, items)):
        groups[k].append(e)
    return groups
