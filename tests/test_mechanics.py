"""Механика на настоящем git: один коммит, в котором есть каждый вид правки, и разбор его диффа."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts"))
import mechanics

BLOCK = [
    "def moved_function_alpha(value):",
    "    total_amount = value * 2 + 17",
    "    return total_amount - previous_total",
    "",
    "",
]
INDENTED = [
    "result_first = compute_something(alpha)",
    "result_second = compute_another(beta)",
    "result_third = combine_results(gamma)",
]


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def lines(*rows):
    return "\n".join(rows) + "\n"


class Base(unittest.TestCase):
    """Коммит base → head:

    same.txt → renamed.txt   переименован без правок
    old_name.py → new_name.py переименован с правкой
    removed.txt              удалён
    added.txt                новый
    logic.py                 смысловая правка
    spaces.txt               только пробелы и пустые строки
    fmt.py                   только форматирование
    image.bin                бинарный
    src.py → dst.py          блок BLOCK перенесён целиком: оба файла читаются
    host.py → nest.py        блок INDENTED перенесён с новым отступом, а в nest.py ещё удалён pass
    заметки.txt              правка в файле с не-ASCII именем
    """

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        cls.env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.path.join(cls.tmp, "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
        )
        cls.env.start()
        cls.repo = os.path.join(cls.tmp, "repo")
        sh("git", "init", "-q", "-b", "main", cls.repo)

        Base.write(
            cls.repo,
            {
                "same.txt": lines("неизменное содержимое", "вторая строка файла", "третья строка файла"),
                "old_name.py": lines(*[f"line_number_{i} = {i}" for i in range(10)]),
                "removed.txt": lines("этот файл удаляют целиком", "без замены"),
                "logic.py": lines("LIMIT = 10", "def check(x):", "    return x < LIMIT"),
                "spaces.txt": lines("первая", "вторая"),
                "fmt.py": lines("def f(a,b):", "    return [a,b]"),
                "image.bin": b"\x00\x01\x02 binary",
                "src.py": lines("header_of_source = 1", "", *BLOCK, "footer_of_source = 2"),
                "dst.py": lines("header_of_destination = 1"),
                "host.py": lines("host_start = 0", *INDENTED, "host_end = 1"),
                "nest.py": lines("def wrapper():", "    pass"),
                "заметки.txt": lines("было"),
            },
        )
        sh("git", "add", "-A", cwd=cls.repo)
        sh("git", "commit", "-q", "-m", "base", cwd=cls.repo)
        cls.base = sh("git", "rev-parse", "HEAD", cwd=cls.repo)

        os.rename(os.path.join(cls.repo, "same.txt"), os.path.join(cls.repo, "renamed.txt"))
        os.rename(os.path.join(cls.repo, "old_name.py"), os.path.join(cls.repo, "new_name.py"))
        os.remove(os.path.join(cls.repo, "removed.txt"))
        Base.write(
            cls.repo,
            {
                "new_name.py": lines(*[f"line_number_{i} = {i}" for i in range(9)], "line_number_9 = 99"),
                "added.txt": lines("совсем новый файл"),
                "logic.py": lines("LIMIT = 20", "def check(x):", "    return x <= LIMIT"),
                "spaces.txt": lines("первая   ", "", "", "вторая"),
                "fmt.py": lines("def f(a, b):", "    return [", "        a,", "        b,", "    ]"),
                "image.bin": b"\x00\x01\x02 binary, changed",
                "src.py": lines("header_of_source = 1", "", "footer_of_source = 2"),
                "dst.py": lines("header_of_destination = 1", *BLOCK),
                "host.py": lines("host_start = 0", "host_end = 1"),
                "nest.py": lines("def wrapper():", *[f"    {x}" for x in INDENTED]),
                "заметки.txt": lines("стало"),
            },
        )
        sh("git", "add", "-A", cwd=cls.repo)
        sh("git", "commit", "-q", "-m", "head", cwd=cls.repo)
        cls.head = sh("git", "rev-parse", "HEAD", cwd=cls.repo)

        cls.items = mechanics.entries(cls.repo, cls.base, cls.head, 30)
        cls.by_path = {e.path: e for e in cls.items}
        cls.moved = mechanics.moved_lines(cls.repo, cls.base, cls.head, 30)
        cls.olds, cls.news = cls.moved.olds, cls.moved.news

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        shutil.rmtree(cls.tmp)

    @staticmethod
    def write(repo, files):
        for name, content in files.items():
            with open(os.path.join(repo, name), "wb" if isinstance(content, bytes) else "w") as f:
                f.write(content)


class Entries(Base):
    def test_statuses_and_paths(self):
        got = {(e.status, e.old, e.new) for e in self.items}
        self.assertEqual(
            got,
            {
                ("R", "same.txt", "renamed.txt"),
                ("R", "old_name.py", "new_name.py"),
                ("D", "removed.txt", None),
                ("A", None, "added.txt"),
                ("M", "logic.py", "logic.py"),
                ("M", "spaces.txt", "spaces.txt"),
                ("M", "fmt.py", "fmt.py"),
                ("M", "image.bin", "image.bin"),
                ("M", "src.py", "src.py"),
                ("M", "dst.py", "dst.py"),
                ("M", "host.py", "host.py"),
                ("M", "nest.py", "nest.py"),
                ("M", "заметки.txt", "заметки.txt"),
            },
        )

    def test_rename_similarity_and_label(self):
        exact, edited = self.by_path["renamed.txt"], self.by_path["new_name.py"]
        self.assertEqual(exact.sim, 100)
        self.assertLess(edited.sim, 100)
        self.assertEqual(edited.label(), "old_name.py → new_name.py")
        self.assertEqual(self.by_path["logic.py"].label(), "logic.py")

    def test_line_counts(self):
        self.assertEqual((self.by_path["logic.py"].add, self.by_path["logic.py"].dele), (2, 2))
        self.assertEqual((self.by_path["new_name.py"].add, self.by_path["new_name.py"].dele), (1, 1))
        self.assertEqual((self.by_path["renamed.txt"].add, self.by_path["renamed.txt"].dele), (0, 0))
        self.assertEqual((self.by_path["removed.txt"].add, self.by_path["removed.txt"].dele), (0, 2))

    def test_binary(self):
        self.assertTrue(self.by_path["image.bin"].binary)
        self.assertEqual([e.path for e in self.items if e.binary], ["image.bin"])


class MovedLines(Base):
    def test_block_moved_between_files(self):
        olds = [(n, t) for p, n, t in self.olds if p == "src.py"]
        news = [(n, t) for p, n, t in self.news if p == "dst.py"]
        self.assertEqual(olds, [(3 + i, t.strip()) for i, t in enumerate(BLOCK)])
        self.assertEqual(news, [(2 + i, t.strip()) for i, t in enumerate(BLOCK)])

    def test_reindented_block_is_moved(self):
        self.assertEqual([n for p, n, _ in self.olds if p == "host.py"], [2, 3, 4])
        self.assertEqual([n for p, n, _ in self.news if p == "nest.py"], [2, 3, 4])

    def test_lines_of_file(self):
        src, dst = self.by_path["src.py"], self.by_path["dst.py"]
        block = len(BLOCK)
        self.assertEqual((self.moved.old_lines(src), self.moved.new_lines(src)), (list(range(3, 3 + block)), []))
        self.assertEqual(self.moved.counts(src), (0, block))
        self.assertEqual((self.moved.old_lines(dst), self.moved.new_lines(dst)), ([], list(range(2, 2 + block))))

    def test_ordinary_edit_is_not_moved(self):
        self.assertNotIn("logic.py", {p for p, _, _ in self.olds + self.news})

    def test_blocks_from_real_diff(self):
        pairs = mechanics.blocks(self.olds, self.news, 3)
        self.assertIn(("src.py", 3, 2 + len(BLOCK), "dst.py", 2, 1 + len(BLOCK), len(BLOCK)), pairs)
        self.assertIn(("host.py", 2, 4, "nest.py", 2, 4, 3), pairs)


class MovedAwkwardLines(unittest.TestCase):
    """Перенос в файлах, чей вывод git выглядит не как обычно: пути и строки ханка."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        self.env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
        )
        self.env.start()
        self.repo = os.path.join(self.tmp, "repo")
        sh("git", "init", "-q", "-b", "main", self.repo)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp)

    def commit(self, files):
        Base.write(self.repo, files)
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "c", cwd=self.repo)
        return sh("git", "rev-parse", "HEAD", cwd=self.repo)

    def moved(self, source, target):
        """Блок BLOCK едет из файла source в файл target: файлы по путям и группы механики."""
        base = self.commit(
            {source: lines("start_of_source_file", *BLOCK, "end_of_source_file"), target: lines("only_line_of_target")}
        )
        head = self.commit(
            {source: lines("start_of_source_file", "end_of_source_file"), target: lines("only_line_of_target", *BLOCK)}
        )
        items = mechanics.entries(self.repo, base, head, 30)
        moved = mechanics.moved_lines(self.repo, base, head, 30)
        return {e.path: e for e in items}, moved, mechanics.classify(self.repo, items, base, head, False)

    def test_file_with_space_in_path_is_moved(self):
        items, moved, groups = self.moved("my file.txt", "their file.txt")
        self.assertEqual(len(moved.old_lines(items["my file.txt"])), len(BLOCK))
        self.assertEqual(len(moved.new_lines(items["their file.txt"])), len(BLOCK))
        self.assertEqual(sorted(e.path for e in groups["read"]), ["my file.txt", "their file.txt"])

    def test_file_with_quoted_path_is_moved(self):
        name = 'tab\tname "q".txt'
        items, moved, groups = self.moved(name, "target.txt")
        self.assertEqual(len(moved.old_lines(items[name])), len(BLOCK))
        self.assertEqual(sorted(e.path for e in groups["read"]), sorted([name, "target.txt"]))

    def test_line_like_file_header_stays_in_hunk(self):
        block = ["-- first_moved_line_here", *BLOCK[:3]]
        base = self.commit({"a.txt": lines("start_of_a", *block, "end_of_a"), "b.txt": lines("only_b")})
        head = self.commit({"a.txt": lines("start_of_a", "end_of_a"), "b.txt": lines("only_b", *block)})
        olds = mechanics.moved_lines(self.repo, base, head, 30).olds
        self.assertEqual([(p, n) for p, n, _ in olds], [("a.txt", n) for n in range(2, 6)])


class Blocks(unittest.TestCase):
    """blocks() на заданных строках: пары «откуда → куда» без git."""

    def test_longest_match_wins(self):
        olds = [("a", 1, "x"), ("a", 2, "y"), ("b", 10, "x"), ("b", 11, "y"), ("b", 12, "z")]
        news = [("c", 5, "x"), ("c", 6, "y"), ("c", 7, "z")]
        self.assertEqual(mechanics.blocks(olds, news, 2), [("b", 10, 12, "c", 5, 7, 3)])

    def test_short_blocks_are_dropped(self):
        olds = [("a", 1, "x"), ("a", 2, "y")]
        news = [("b", 1, "x"), ("b", 2, "y")]
        self.assertEqual(mechanics.blocks(olds, news, 3), [])
        self.assertEqual(mechanics.blocks(olds, news, 2), [("a", 1, 2, "b", 1, 2, 2)])

    def test_gap_in_line_numbers_splits_run(self):
        olds = [("a", 1, "x"), ("a", 2, "y"), ("a", 4, "z")]
        news = [("b", 1, "x"), ("b", 2, "y"), ("b", 3, "z")]
        self.assertEqual(mechanics.blocks(olds, news, 1), [("a", 1, 2, "b", 1, 2, 2), ("a", 4, 4, "b", 3, 3, 1)])

    def test_one_new_run_from_two_sources(self):
        olds = [("a", 1, "x"), ("a", 2, "y"), ("b", 7, "p"), ("b", 8, "q")]
        news = [("c", 1, "x"), ("c", 2, "y"), ("c", 3, "p"), ("c", 4, "q")]
        self.assertEqual(mechanics.blocks(olds, news, 2), [("a", 1, 2, "c", 1, 2, 2), ("b", 7, 8, "c", 3, 4, 2)])

    def test_equal_sources_are_all_paired(self):
        """Одинаковый блок, удалённый в двух местах, связан с каждым из них, а не с первым найденным."""
        olds = [("a", 1, "x"), ("a", 2, "y"), ("b", 7, "x"), ("b", 8, "y"), ("c", 3, "x")]
        news = [("d", 5, "x"), ("d", 6, "y")]
        self.assertEqual(mechanics.blocks(olds, news, 2), [("a", 1, 2, "d", 5, 6, 2), ("b", 7, 8, "d", 5, 6, 2)])

    def test_overlapping_matches_in_one_run_are_one_source(self):
        olds = [("a", 1, "x"), ("a", 2, "x"), ("a", 3, "x"), ("a", 4, "x")]
        news = [("b", 1, "x"), ("b", 2, "x")]
        self.assertEqual(mechanics.blocks(olds, news, 2), [("a", 1, 2, "b", 1, 2, 2), ("a", 3, 4, "b", 1, 2, 2)])


class Classify(Base):
    def groups(self, has_difft):
        return {
            k: sorted(e.path for e in es)
            for k, es in mechanics.classify(self.repo, self.items, self.base, self.head, has_difft).items()
            if es
        }

    def test_without_difft(self):
        self.assertEqual(
            self.groups(False),
            {
                "renamed": ["renamed.txt"],
                "deleted": ["removed.txt"],
                "binary": ["image.bin"],
                "nocontent": ["spaces.txt"],
                # Файлы с переносом читаются: в новом месте у кода другие импорты и область видимости
                "read": [
                    "added.txt",
                    "dst.py",
                    "fmt.py",
                    "host.py",
                    "logic.py",
                    "nest.py",
                    "new_name.py",
                    "src.py",
                    "заметки.txt",
                ],
            },
        )

    @unittest.skipUnless(shutil.which("difft"), "нет difft")
    def test_with_difft_formatting_is_nocontent(self):
        groups = self.groups(True)
        self.assertEqual(groups["nocontent"], ["fmt.py", "spaces.txt"])
        self.assertNotIn("fmt.py", groups["read"])

    def test_notes_say_what_changed(self):
        mechanics.classify(self.repo, self.items, self.base, self.head, False)
        self.assertEqual(self.by_path["spaces.txt"].detail, "пробелы")
        self.assertIsNone(self.by_path["logic.py"].detail)

    def test_deleted_file_whose_code_moved_is_deleted(self):
        # Путь должен быть в base: у удалённого файла классификация читает старую сторону
        e = mechanics.Entry("D", "removed.txt", None, None)
        e.dele = 2
        groups = mechanics.classify(self.repo, [e], self.base, self.head, False)
        self.assertEqual(groups["deleted"], [e])

    def test_added_nonempty_file_is_read(self):
        # Файл должен быть в head: классификация читает его содержимое, чтобы узнать минификацию
        e = mechanics.Entry("A", None, "added.txt", None)
        e.add = 1
        e.new_mode = "100644"
        self.assertEqual(mechanics.classify(self.repo, [e], self.base, self.head, False)["read"], [e])

    def test_lock_logs_and_generated_files_are_generated(self):
        paths = [
            "yarn.lock",
            "sub/Cargo.lock",
            "Pipfile.lock",
            "package-lock.json",
            "pnpm-lock.yaml",
            "go.sum",
            "apm.lock.yaml",
            "bun.lockb",
            "run.log",
            "app.min.js",
            "app.js.map",
            "app.min.css",
            "app.css.map",
            "npm-shrinkwrap.json",
            "poetry.lock",
            "api.pb.go",
            "api_pb2.py",
        ]
        items = []
        for path in paths:
            e = mechanics.Entry("M", path, path, None)
            e.add = e.dele = 2
            items.append(e)
        groups = mechanics.classify(self.repo, items, self.base, self.head, False)
        self.assertEqual(groups["generated"], items)

    def test_similar_names_are_not_generated(self):
        for path in ["lock.py", "locksmith.md", "app.js", "go.mod", "sum.go", "blog.txt", "log/a.py"]:
            self.assertFalse(mechanics.is_generated(path), path)


class Fixture(unittest.TestCase):
    """Два коммита на настоящем git: files(base) → files(head); разбор их диффа."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.repo = os.path.join(self.tmp, "repo")
        sh("git", "init", "-q", "-b", "main", self.repo)

    def commit(self, files=None, remove=(), chmod=None, links=None, gitlinks=None):
        Base.write(self.repo, files or {})
        for name in remove:
            os.remove(os.path.join(self.repo, name))
        for name, mode in (chmod or {}).items():
            os.chmod(os.path.join(self.repo, name), mode)
        for name, target in (links or {}).items():
            os.symlink(target, os.path.join(self.repo, name))
        sh("git", "add", "-A", cwd=self.repo)
        for name, sha in (gitlinks or {}).items():
            sh("git", "update-index", "--add", "--cacheinfo", f"160000,{sha},{name}", cwd=self.repo)
        sh("git", "commit", "-q", "--allow-empty", "-m", "c", cwd=self.repo)
        return sh("git", "rev-parse", "HEAD", cwd=self.repo)

    def run_classify(self, base, head, has_difft=False):
        items = mechanics.entries(self.repo, base, head, 30)
        groups = mechanics.classify(self.repo, items, base, head, has_difft)
        return {e.path: e for e in items}, groups

    def category(self, groups, path):
        (key,) = [k for k, es in groups.items() if any(e.path == path for e in es)]
        return key

    def one(self, name, before, after, has_difft=False):
        """Файл name из before в after (before=None — новый): категория и пометка. Рядом неизменный файл."""
        files = {"keep.txt": lines("неизменное")}
        if before is not None:
            files[name] = before
        base = self.commit(files)
        head = self.commit({name: after})
        items, groups = self.run_classify(base, head, has_difft)
        return self.category(groups, name), items[name].detail


class WhitespaceRule(Fixture):
    """Строки равны, если совпадают без пробелов по краям; пустые строки пропускаются, пробелы внутри значимы."""

    def test_space_inside_line_is_an_edit(self):
        self.assertEqual(self.one("a.txt", lines('print("a b")'), lines('print("ab")'))[0], "read")

    def test_changed_spacing_inside_line_is_an_edit(self):
        self.assertEqual(self.one("a.txt", lines("x = 1"), lines("x  =  1"))[0], "read")

    def test_edges_and_blank_lines_are_whitespace(self):
        before = lines("первая", "вторая")
        after = lines("  первая  ", "", "", "вторая\t")
        self.assertEqual(self.one("a.txt", before, after), ("nocontent", "пробелы"))

    def test_indent_change_is_whitespace_in_any_format(self):
        py = (lines("def f():", "    return 1"), lines("def f():", "        return 1"))
        yml = (lines("a:", "  b: 1"), lines("a:", "    b: 1"))
        make = (lines("all:", "\tgo build"), lines("all:", "    go build"))
        tabs = (lines("if x:", "\ty = 1"), lines("if x:", "    y = 1"))
        for name, (before, after) in {"m.py": py, "c.yml": yml, "Makefile": make, "t.py": tabs}.items():
            with self.subTest(name):
                self.assertEqual(self.one(name, before, after), ("nocontent", "пробелы"))

    def test_without_difft_formatting_is_read_and_with_it_is_nocontent(self):
        before, after = lines("def f(a,b):", "    return [a,b]"), lines("def f(a, b):", "    return [", "a,", "b,", "]")
        self.assertEqual(self.one("f.py", before, after, has_difft=False)[0], "read")
        if shutil.which("difft"):
            self.assertEqual(self.one("g.py", before, after, has_difft=True), ("nocontent", "форматирование"))


class NoContent(Fixture):
    """Файлы, у которых нет содержимого для чтения: у каждого пометка, что поменялось."""

    def test_each_kind_has_a_note(self):
        sha1, sha2 = "1" * 40, "2" * 40
        base = self.commit({"run.sh": lines("echo run"), "mod": lines("sub")}, gitlinks={"dep": sha1})
        os.chmod(os.path.join(self.repo, "run.sh"), 0o644)
        head = self.commit(
            {"empty.txt": b""},
            chmod={"run.sh": 0o755},
            links={"link": "target/path.txt"},
            gitlinks={"dep": sha2},
        )
        _, groups = self.run_classify(base, head)
        self.assertEqual(
            {k: sorted((e.path, e.detail) for e in es) for k, es in groups.items() if es},
            {
                "nocontent": [
                    ("dep", f"сабмодуль {sha1[:7]} → {sha2[:7]}"),
                    ("empty.txt", "пустой файл"),
                    ("link", "симлинк → target/path.txt"),
                    ("run.sh", "режим 644 → 755"),
                ]
            },
        )

    def test_new_submodule_is_read(self):
        base = self.commit({"a.txt": lines("x")})
        head = self.commit(gitlinks={"dep": "3" * 40})
        _, groups = self.run_classify(base, head)
        self.assertEqual([e.path for e in groups["read"]], ["dep"])

    def test_mode_change_with_edit_is_read(self):
        base = self.commit({"run.sh": lines("echo 1")})
        head = self.commit({"run.sh": lines("echo 2")}, chmod={"run.sh": 0o755})
        _, groups = self.run_classify(base, head)
        self.assertEqual([e.path for e in groups["read"]], ["run.sh"])


class Minified(Fixture):
    """Собранный минификатором файл — механика с пометкой, как lock-файл: строки в нём не читаются."""

    def test_added_minified_file_is_generated_with_note(self):
        content = "".join(f"var a{i}=" + "x" * 400 + ";\n" for i in range(20))
        self.assertEqual(self.one("page.js", None, content), ("generated", "минифицирован"))

    def test_changed_minified_file_is_generated(self):
        before = "".join(f"var a{i}=" + "x" * 400 + ";\n" for i in range(20))
        after = "".join(f"var a{i}=" + "y" * 400 + ";\n" for i in range(20))
        self.assertEqual(self.one("page.js", before, after), ("generated", "минифицирован"))

    def test_deleted_minified_file_is_generated_with_note(self):
        content = "".join(f"var a{i}=" + "x" * 400 + ";\n" for i in range(20))
        base = self.commit({"page.js": content})
        head = self.commit({}, remove=["page.js"])
        items, groups = self.run_classify(base, head)
        self.assertEqual((self.category(groups, "page.js"), items["page.js"].detail), ("generated", "минифицирован"))

    def test_long_cyrillic_lines_are_read(self):
        """Длина строки считается в символах, а не в байтах: кириллица вдвое длиннее в UTF-8."""
        content = lines(*["текст " * 20 for _ in range(40)])
        self.assertEqual(self.one("заметки.md", None, content), ("read", None))

    def test_small_file_with_long_lines_is_read(self):
        """Меньше нескольких килобайт — обычный файл, даже если строки длинные."""
        content = "".join(f"var a{i}=" + "x" * 400 + ";\n" for i in range(5))
        self.assertEqual(self.one("page.js", None, content), ("read", None))

    def test_large_file_with_short_lines_is_read(self):
        content = lines(*[f"line_number_{i} = {i}" for i in range(600)])
        self.assertEqual(self.one("logic.py", None, content), ("read", None))


class Copies(Fixture):
    def test_copy_of_unchanged_file_is_new(self):
        text = lines(*[f"unique_line_{i} = {i}" for i in range(12)])
        base = self.commit({"orig.py": text})
        head = self.commit({"copy.py": text})
        items, groups = self.run_classify(base, head)
        self.assertEqual(items["copy.py"].status, "A")
        self.assertEqual(self.category(groups, "copy.py"), "read")
        self.assertNotIn("copied", groups)


class RenameThreshold(Fixture):
    """Порог переименований -M30% оставлен без замеров: оба случая — известное поведение, а не желаемое."""

    def test_shared_license_glues_unrelated_files(self):
        license_lines = [f"License clause number {i}: redistribution is permitted under conditions" for i in range(12)]
        base = self.commit({"old_module.py": lines(*license_lines, *[f"old_code_{i}()" for i in range(8)])})
        head = self.commit(
            {"unrelated.py": lines(*license_lines, *[f"fresh_code_{i}()" for i in range(6)])}, remove=["old_module.py"]
        )
        items, groups = self.run_classify(base, head)
        (e,) = items.values()
        self.assertEqual((e.status, e.old, e.new), ("R", "old_module.py", "unrelated.py"))
        self.assertGreaterEqual(e.sim, 30)
        self.assertEqual(self.category(groups, "unrelated.py"), "read")

    def test_rename_with_few_kept_lines_falls_apart(self):
        kept = [f"kept_line_number_{i:02d} = {i}" for i in range(10)]
        base = self.commit({"before.py": lines(*kept, *[f"dropped_line_number_{i:02d} = {i}" for i in range(30)])})
        head = self.commit(
            {"after.py": lines(*kept, *[f"another_line_number_{i:02d} = {i}" for i in range(30)])},
            remove=["before.py"],
        )
        items, _ = self.run_classify(base, head)
        self.assertEqual({(e.status, e.path) for e in items.values()}, {("D", "before.py"), ("A", "after.py")})


if __name__ == "__main__":
    unittest.main()
