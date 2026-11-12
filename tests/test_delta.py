"""Дельта между снимками: куда уехали файл и строка и какие строки появились — на настоящем git;
таблицы remap — внутренний шов модуля."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts")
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
        self.assertEqual((d.missing, d.path("a.txt"), d.line("a.txt", 1), d.fresh()), (False, "a.txt", 1, {}))

    def test_line_follows_edits_above(self):
        d = self.delta({"a.txt": "one\ntwo\nthree\n"}, {"a.txt": "NEW\none\nTWO\nthree\n"})
        self.assertFalse(d.missing)
        self.assertEqual(d.path("a.txt"), "a.txt")
        self.assertEqual([d.line("a.txt", n) for n in (1, 2, 3)], [2, 3, 4])
        self.assertEqual(d.fresh(), {"a.txt": [1, 3]})

    def test_untouched_file_stays(self):
        d = self.delta({"a.txt": "a\n", "b.txt": "b\n"}, {"a.txt": "A\n"})
        self.assertEqual((d.path("b.txt"), d.line("b.txt", 1)), ("b.txt", 1))

    def test_deleted_line_is_gone(self):
        d = self.delta({"a.txt": "one\ntwo\nthree\n"}, {"a.txt": "one\nthree\n"})
        self.assertEqual([d.line("a.txt", n) for n in (1, 2, 3)], [1, None, 2])
        self.assertEqual(d.fresh(), {})

    def test_deleted_line_like_file_header_keeps_next_hunks(self):
        body = "".join(f"line{n}\n" for n in range(1, 8))
        d = self.delta({"a.txt": f"-- x\n{body}last\n"}, {"a.txt": f"{body}LAST\n"})
        self.assertEqual([d.line("a.txt", n) for n in (1, 2, 9)], [None, 1, 8])
        self.assertEqual(d.fresh(), {"a.txt": [8]})

    def test_path_with_space(self):
        self.assertEqual(self.delta({"my file.txt": "a\n"}, {"my file.txt": "b\n"}).fresh(), {"my file.txt": [1]})

    def test_quoted_path(self):
        name = "tab\tname.txt"
        d = self.delta({name: "a\nb\n"}, {name: "NEW\na\nb\n"})
        self.assertEqual((d.line(name, 2), d.fresh()), (3, {name: [1]}))

    def test_user_diff_prefix_does_not_change_paths(self):
        sh("git", "config", "diff.noprefix", "true", cwd=self.repo)
        self.assertEqual(self.delta({"a.txt": "a\n"}, {"a.txt": "b\n"}).fresh(), {"a.txt": [1]})

    def test_renamed_file_takes_its_lines_along(self):
        text = "".join(f"line{n}\n" for n in range(9))
        d = self.delta({"old.txt": text}, {"old.txt": None, "new.txt": "top\n" + text + "tail\n"})
        self.assertEqual(d.path("old.txt"), "new.txt")
        self.assertEqual(d.line("old.txt", 9), 10)
        self.assertEqual(d.fresh(), {"new.txt": [1, 11]})

    def test_file_renamed_without_edits(self):
        text = "".join(f"line{n}\n" for n in range(9))
        d = self.delta({"old.txt": text}, {"old.txt": None, "new.txt": text})
        self.assertEqual((d.path("old.txt"), d.line("old.txt", 9), d.fresh()), ("new.txt", 9, {}))

    def test_deleted_file_has_no_path_and_no_lines(self):
        d = self.delta({"keep.txt": "k\n", "gone.txt": "a\n"}, {"gone.txt": None})
        self.assertEqual((d.path("gone.txt"), d.line("gone.txt", 1), d.fresh()), (None, None, {}))

    def test_new_file_is_all_fresh(self):
        self.assertEqual(self.delta({"a.txt": "a\n"}, {"b.txt": "1\n2\n"}).fresh(), {"b.txt": [1, 2]})

    def test_missing_snapshot_is_told_and_keeps_paths_and_lines(self):
        head = self.commit({"a.txt": "a\n"})
        d = delta.delta(self.repo, "0" * 40, head, 50)
        self.assertTrue(d.missing)
        self.assertEqual((d.path("a.txt"), d.line("a.txt", 7), d.fresh()), ("a.txt", 7, {}))


if __name__ == "__main__":
    unittest.main()
