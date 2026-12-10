"""Дельта между снимками: куда уехали файл и строка — на настоящем git; таблицы remap — внутренний шов модуля."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
import delta


def sh(*args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


class RemapTest(unittest.TestCase):
    # Ханки -U0: (начало в старой версии, строк, начало в новой, строк), как в заголовке @@
    def test_lines_before_hunk_stay(self):
        self.assertEqual(delta.remap([(5, 1, 5, 1)], 4), 4)

    def test_insertion_shifts_lines_below(self):
        hunks = [(5, 0, 6, 2)]
        self.assertEqual(delta.remap(hunks, 5), 5)
        self.assertEqual(delta.remap(hunks, 6), 8)

    def test_deleted_line_is_gone(self):
        hunks = [(5, 2, 4, 0)]
        self.assertIsNone(delta.remap(hunks, 6))
        self.assertEqual(delta.remap(hunks, 7), 5)

    def test_rewritten_line_follows_its_place(self):
        hunks = [(5, 2, 5, 3)]
        self.assertEqual(delta.remap(hunks, 6), 6)
        self.assertEqual(delta.remap(hunks, 7), 8)

    def test_shorter_rewrite_keeps_last_line(self):
        self.assertEqual(delta.remap([(5, 3, 5, 1)], 7), 5)

    def test_shifts_add_up(self):
        self.assertEqual(delta.remap([(2, 0, 3, 1), (8, 1, 9, 3)], 20), 23)


class LocateTest(unittest.TestCase):
    """locate и locate_range — та же таблица ханков, что у remap, но с признаком удаления строки/диапазона."""

    def test_shift_keeps_line_actual(self):
        self.assertEqual(delta.locate([(5, 0, 6, 2)], 4), (4, False))

    def test_rewritten_line_stays_actual(self):
        self.assertEqual(delta.locate([(5, 2, 5, 3)], 6), (6, False))

    def test_deleted_line_stays_on_removal_boundary(self):
        self.assertEqual(delta.locate([(5, 2, 4, 0)], 6), (4, True))

    def test_shifts_add_up(self):
        self.assertEqual(delta.locate([(2, 0, 3, 1), (8, 1, 9, 3)], 20), (23, False))

    def test_range_partially_deleted_shrinks_without_outdated(self):
        # Удалили начало диапазона [10, 15]
        self.assertEqual(delta.locate_range([(10, 1, 9, 0)], 10, 15), (10, 14, False))
        # Удалили конец диапазона [10, 15]
        self.assertEqual(delta.locate_range([(15, 1, 14, 0)], 10, 15), (10, 14, False))
        # Удалили середину диапазона [10, 15]
        self.assertEqual(delta.locate_range([(12, 1, 11, 0)], 10, 15), (10, 14, False))

    def test_range_fully_deleted_is_outdated(self):
        self.assertEqual(delta.locate_range([(10, 6, 9, 0)], 10, 15), (9, 9, True))

    def test_range_rewritten_to_shorter_block_stays_actual(self):
        self.assertEqual(delta.locate_range([(10, 6, 10, 2)], 10, 15), (10, 11, False))


class DeltaTest(unittest.TestCase):
    """Дельта между двумя коммитами настоящего git."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-delta-")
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
        for name, text in files.items():
            path = os.path.join(self.repo, name)
            if text is None:
                os.remove(path)
            else:
                with open(path, "w") as f:
                    f.write(text)
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "c", cwd=self.repo)
        return sh("git", "rev-parse", "HEAD", cwd=self.repo)

    def delta(self, before, after):
        return delta.delta(self.repo, self.commit(before), self.commit(after), 50)

    def test_same_snapshot_changes_nothing(self):
        head = self.commit({"a.txt": "a\n"})
        d = delta.delta(self.repo, head, head, 50)
        self.assertEqual((d.missing, d.path("a.txt"), d.line("a.txt", 1)), (False, "a.txt", 1))

    def test_line_follows_edits_above(self):
        d = self.delta({"a.txt": "one\ntwo\nthree\n"}, {"a.txt": "NEW\none\nTWO\nthree\n"})
        self.assertFalse(d.missing)
        self.assertEqual(d.path("a.txt"), "a.txt")
        self.assertEqual([d.line("a.txt", n) for n in (1, 2, 3)], [2, 3, 4])

    def test_untouched_file_stays(self):
        d = self.delta({"a.txt": "a\n", "b.txt": "b\n"}, {"a.txt": "A\n"})
        self.assertEqual((d.path("b.txt"), d.line("b.txt", 1)), ("b.txt", 1))

    def test_deleted_line_is_gone(self):
        d = self.delta({"a.txt": "one\ntwo\nthree\n"}, {"a.txt": "one\nthree\n"})
        self.assertEqual([d.line("a.txt", n) for n in (1, 2, 3)], [1, None, 2])

    def test_deleted_line_like_file_header_keeps_next_hunks(self):
        body = "".join(f"line{n}\n" for n in range(1, 8))
        d = self.delta({"a.txt": f"-- x\n{body}last\n"}, {"a.txt": f"{body}LAST\n"})
        self.assertEqual([d.line("a.txt", n) for n in (1, 2, 9)], [None, 1, 8])

    def test_quoted_path(self):
        name = "tab\tname.txt"
        d = self.delta({name: "a\nb\n"}, {name: "NEW\na\nb\n"})
        self.assertEqual(d.line(name, 2), 3)

    def test_renamed_file_takes_its_lines_along(self):
        text = "".join(f"line{n}\n" for n in range(9))
        d = self.delta({"old.txt": text}, {"old.txt": None, "new.txt": "top\n" + text + "tail\n"})
        self.assertEqual(d.path("old.txt"), "new.txt")
        self.assertEqual(d.line("old.txt", 9), 10)

    def test_file_renamed_without_edits(self):
        text = "".join(f"line{n}\n" for n in range(9))
        d = self.delta({"old.txt": text}, {"old.txt": None, "new.txt": text})
        self.assertEqual((d.path("old.txt"), d.line("old.txt", 9)), ("new.txt", 9))

    def test_deleted_file_has_no_path_and_no_lines(self):
        d = self.delta({"keep.txt": "k\n", "gone.txt": "a\n"}, {"gone.txt": None})
        self.assertEqual((d.path("gone.txt"), d.line("gone.txt", 1)), (None, None))

    def test_missing_snapshot_is_told_and_keeps_paths_and_lines(self):
        head = self.commit({"a.txt": "a\n"})
        d = delta.delta(self.repo, "0" * 40, head, 50)
        self.assertTrue(d.missing)
        self.assertEqual((d.path("a.txt"), d.line("a.txt", 7)), ("a.txt", 7))


if __name__ == "__main__":
    unittest.main()
