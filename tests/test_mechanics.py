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
    src.py → dst.py          блок BLOCK перенесён целиком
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
        return {e.path: e for e in items}, moved, mechanics.classify(self.repo, items, moved, base, head, False)

    def test_file_with_space_in_path_is_moved(self):
        items, moved, groups = self.moved("my file.txt", "their file.txt")
        self.assertEqual(len(moved.old_lines(items["my file.txt"])), len(BLOCK))
        self.assertEqual(len(moved.new_lines(items["their file.txt"])), len(BLOCK))
        self.assertEqual(sorted(e.path for e in groups["moved"]), ["my file.txt", "their file.txt"])

    def test_file_with_quoted_path_is_moved(self):
        name = 'tab\tname "q".txt'
        items, moved, groups = self.moved(name, "target.txt")
        self.assertEqual(len(moved.old_lines(items[name])), len(BLOCK))
        self.assertEqual(sorted(e.path for e in groups["moved"]), sorted([name, "target.txt"]))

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


class Classify(Base):
    def groups(self, has_difft):
        return {
            k: sorted(e.path for e in es)
            for k, es in mechanics.classify(self.repo, self.items, self.moved, self.base, self.head, has_difft).items()
            if es
        }

    def test_without_difft(self):
        self.assertEqual(
            self.groups(False),
            {
                "renamed": ["renamed.txt"],
                "deleted": ["removed.txt"],
                "binary": ["image.bin"],
                "whitespace": ["spaces.txt"],
                "moved": ["dst.py", "host.py", "src.py"],
                # В nest.py кроме перенесённого блока своя правка — удалён pass
                "read": ["added.txt", "fmt.py", "logic.py", "nest.py", "new_name.py", "заметки.txt"],
            },
        )

    @unittest.skipUnless(shutil.which("difft"), "нет difft")
    def test_with_difft_formatting_is_separate(self):
        groups = self.groups(True)
        self.assertEqual(groups["formatting"], ["fmt.py"])
        self.assertEqual(groups["read"], ["added.txt", "logic.py", "nest.py", "new_name.py", "заметки.txt"])

    def test_deleted_file_moved_elsewhere_is_moved(self):
        e = mechanics.Entry("D", "gone.py", None, None)
        e.dele = 4
        moved = mechanics.Moved([("gone.py", n, f"line{n}") for n in range(1, 5)], [])
        groups = mechanics.classify(self.repo, [e], moved, self.base, self.head, False)
        self.assertEqual(groups["moved"], [e])

    def test_added_empty_file_is_read(self):
        e = mechanics.Entry("A", None, "empty.txt", None)
        self.assertEqual(
            mechanics.classify(self.repo, [e], mechanics.Moved([], []), self.base, self.head, False)["read"], [e]
        )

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
        groups = mechanics.classify(self.repo, items, mechanics.Moved([], []), self.base, self.head, False)
        self.assertEqual(groups["generated"], items)

    def test_similar_names_are_not_generated(self):
        for path in ["lock.py", "locksmith.md", "app.js", "go.mod", "sum.go", "blog.txt", "log/a.py"]:
            self.assertFalse(mechanics.is_generated(path), path)


if __name__ == "__main__":
    unittest.main()
