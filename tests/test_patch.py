"""Номера строк патча: по ним агент ставит комментарии, а страница их проверяет."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts"))
from gitcmd import DIFF, GitError, git
from patch import ensure_context, hunk_lines, numbered, parse_diff, trim

PATCH = """diff --git a/a.py b/a.py
index 1111111..2222222 100644
--- a/a.py
+++ b/a.py
@@ -3,4 +3,5 @@ def f():
 keep
-old
+new
+added
 keep2

@@ -20 +21,2 @@
-gone
+one
+two
\\ No newline at end of file"""


class HunkLines(unittest.TestCase):
    def test_numbers_follow_hunk_headers(self):
        rows = [(s, o, n) for s, o, n, _ in hunk_lines(PATCH) if s in "-+ "]
        self.assertEqual(
            rows,
            [
                (" ", 3, 3),
                ("-", 4, None),
                ("+", None, 4),
                ("+", None, 5),
                (" ", 5, 6),
                (" ", 6, 7),
                ("-", 20, None),
                ("+", None, 21),
                ("+", None, 22),
            ],
        )

    def test_file_header_lines_are_not_changes(self):
        # --- a/… и +++ b/… начинаются с - и +, но стоят до первого @@
        header = [t for s, _, _, t in hunk_lines(PATCH) if s == "h"]
        self.assertEqual(
            header[:4], ["diff --git a/a.py b/a.py", "index 1111111..2222222 100644", "--- a/a.py", "+++ b/a.py"]
        )

    def test_hunk_header_without_count(self):
        # @@ -20 +21,2 @@ — одна строка в старой версии, счётчик опущен
        self.assertIn(("@", None, None, "@@ -20 +21,2 @@"), list(hunk_lines(PATCH)))

    def test_blank_line_in_hunk_is_context(self):
        # Пустая строка без пробела — контекст при diff.suppressBlankEmpty
        rows = {t: (s, o, n) for s, o, n, t in hunk_lines(PATCH)}
        self.assertEqual(rows[""], (" ", 6, 7))

    def test_marker_line_is_not_numbered(self):
        rows = {t: s for s, _, _, t in hunk_lines(PATCH)}
        self.assertEqual(rows["\\ No newline at end of file"], "h")

    def test_next_file_resets_hunk(self):
        two = PATCH + "\ndiff --git a/b.py b/b.py\n--- a/b.py\n+++ b/b.py\n@@ -1 +1 @@\n-x\n+y"
        rows = list(hunk_lines(two))
        i = rows.index(("h", None, None, "diff --git a/b.py b/b.py"))
        self.assertEqual([r[0] for r in rows[i:]], ["h", "h", "h", "@", "-", "+"])
        self.assertEqual(rows[-1], ("+", None, 1, "+y"))


class Numbered(unittest.TestCase):
    def test_columns(self):
        lines = numbered(PATCH).split("\n")
        self.assertEqual(lines[2], "--- a/a.py")
        self.assertEqual(lines[4], "@@ -3,4 +3,5 @@ def f():")
        self.assertEqual(
            lines[5:9],
            [
                "    3     3  keep",
                "    4       -old",
                "          4 +new",
                "          5 +added",
            ],
        )


class ParseDiff(unittest.TestCase):
    """Вывод настоящего git: файл меняется одним коммитом, читается дифф коммита."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-patch-")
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
        subprocess.run(["git", "init", "-q", "-b", "main", self.repo], check=True)

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp)

    def commit(self, files):
        for name, content in files.items():
            with open(os.path.join(self.repo, name), "w") as f:
                f.write(content)
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-q", "--allow-empty", "-m", "c")
        return git(self.repo, "rev-parse", "HEAD").stdout.strip()

    def diff(self, before, after, *args):
        old, new = self.commit(before), self.commit(after)
        return parse_diff(git(self.repo, *DIFF, *args, old, new).stdout)

    def test_git_failure_is_exception_with_command_and_stderr(self):
        with self.assertRaises(GitError) as e:
            git(self.repo, "rev-parse", "--verify", "нет-такой")
        self.assertIn("git rev-parse --verify нет-такой\n", str(e.exception))
        self.assertIn("fatal:", str(e.exception))

    def test_failure_without_check_is_exit_code(self):
        self.assertNotEqual(git(self.repo, "rev-parse", "--verify", "нет-такой", check=False).returncode, 0)

    def test_deleted_line_like_file_header_stays_in_hunk(self):
        body = [f"line{n}\n" for n in range(1, 8)]
        before = "".join(["-- x\n", *body, "last\n"])
        (f,) = self.diff({"a.txt": before}, {"a.txt": "".join([*body, "LAST\n"])}, "-U0")
        self.assertEqual(
            [(h.old_start, h.old_count, h.new_start, h.new_count) for h in f.hunks], [(1, 1, 0, 0), (9, 1, 8, 1)]
        )
        self.assertEqual([(s.sign, s.old_no, s.new_no, s.text) for s in f.hunks[0].lines], [("-", 1, None, "--- x")])

    def test_suppressed_blank_context_keeps_next_hunk(self):
        body = ["a\n", "\n", "b\n", *[f"line{n}\n" for n in range(9)], "c\n", "d\n", "\n", "e\n"]
        after = ["A\n", *body[1:-1], "E\n"]
        old, new = self.commit({"a.txt": "".join(body)}), self.commit({"a.txt": "".join(after)})
        text = git(self.repo, "-c", "diff.suppressBlankEmpty=true", *DIFF, old, new).stdout
        (f,) = parse_diff(text)
        self.assertEqual([h.old_start for h in f.hunks], [1, 13])
        self.assertEqual([(s.sign, s.old_no, s.new_no) for s in f.hunks[0].lines if not s.text], [(" ", 2, 2)])

    def test_path_with_space_has_no_tab(self):
        (f,) = self.diff({"my file.txt": "a\n"}, {"my file.txt": "b\n"})
        self.assertEqual((f.old, f.new), ("my file.txt", "my file.txt"))

    def test_quoted_path_is_decoded(self):
        name = 'tab\there "q" \\ файл.txt'
        (f,) = self.diff({name: "a\n"}, {name: "b\n"})
        self.assertEqual((f.old, f.new), (name, name))

    def test_octal_escapes_are_bytes_of_one_name(self):
        name = "tab\tфайл.txt"
        old, new = self.commit({name: "a\n"}), self.commit({name: "b\n"})
        text = subprocess.run(
            ["git", "-C", self.repo, *DIFF, old, new], capture_output=True, text=True, check=True
        ).stdout
        self.assertIn("\\321\\204", text)
        self.assertEqual(parse_diff(text)[0].new, name)

    def test_added_and_deleted_file_have_one_path(self):
        before = self.commit({"gone.txt": "a\n"})
        os.remove(os.path.join(self.repo, "gone.txt"))
        after = self.commit({"born.txt": "b\n"})
        files = parse_diff(git(self.repo, *DIFF, before, after).stdout)
        self.assertEqual([(f.old, f.new) for f in files], [(None, "born.txt"), ("gone.txt", None)])

    def test_rename_keeps_both_paths(self):
        lines = "".join(f"line{n}\n" for n in range(9))
        before = self.commit({"old.txt": lines})
        os.remove(os.path.join(self.repo, "old.txt"))
        after = self.commit({"new.txt": lines + "tail\n"})
        (f,) = parse_diff(git(self.repo, *DIFF, "-M50%", before, after).stdout)
        self.assertEqual((f.old, f.new), ("old.txt", "new.txt"))

    def test_no_newline_marker_does_not_end_hunk(self):
        (f,) = self.diff({"a.txt": "one\nlast"}, {"a.txt": "one\nLAST\nmore\n"})
        self.assertEqual(
            [(s.sign, s.old_no, s.new_no, s.text) for s in f.hunks[0].lines[:-1]],
            [
                (" ", 1, 1, " one"),
                ("-", 2, None, "-last"),
                ("h", None, None, "\\ No newline at end of file"),
                ("+", None, 2, "+LAST"),
                ("+", None, 3, "+more"),
            ],
        )

    def test_color_is_kept_only_in_raw(self):
        old, new = self.commit({"a.txt": "a\n"}), self.commit({"a.txt": "b\n"})
        text = git(self.repo, *DIFF, "--color=always", old, new).stdout
        (f,) = parse_diff(text, color=True)
        self.assertEqual(f.new, "a.txt")
        (removed, added) = f.hunks[0].lines[:2]
        self.assertEqual((removed.sign, removed.text, added.sign, added.text), ("-", "-a", "+", "+b"))
        self.assertTrue(removed.raw.startswith("\x1b["))

    def test_without_color_escape_codes_are_file_text(self):
        (f,) = self.diff({"a.txt": "a\n"}, {"a.txt": "\x1b[31mb\n"})
        self.assertEqual(f.hunks[0].lines[1].text, "+\x1b[31mb")

    def test_two_files_stay_apart(self):
        files = self.diff({"a.txt": "a\n", "b.txt": "b\n"}, {"a.txt": "A\n", "b.txt": "B\n"})
        self.assertEqual([(f.new, [h.old_start for h in f.hunks]) for f in files], [("a.txt", [1]), ("b.txt", [1])])


if __name__ == "__main__":
    unittest.main()


SHIFTED = """diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1,0 +1,2 @@
+top1
+top2
@@ -5 +7 @@
-old5
+new5
"""
LINES = [f"line{n}" for n in range(1, 41)]


class EnsureContext(unittest.TestCase):
    """Контекст вокруг строки Треда: только неизменённые строки текущего снимка, без пересечения ханков."""

    def test_empty_patch_gets_header_and_context(self):
        p = ensure_context("", LINES, [10], "a.py")
        self.assertTrue(p.startswith("diff --git a/a.py b/a.py\n--- a/a.py\n+++ b/a.py\n"))
        self.assertIn("@@ -7,7 +7,7 @@", p)
        self.assertIn(" line10", p)

    def test_old_start_follows_shift_of_insertions_above(self):
        p = ensure_context(SHIFTED, LINES, [30], "a.py")
        self.assertIn("@@ -25,7 +27,7 @@", p)
        self.assertIn(" line30", p)

    def test_hunks_stay_in_order_and_do_not_overlap(self):
        p = ensure_context(SHIFTED, LINES, [4, 30], "a.py")
        self.assertEqual(
            [line for line in p.split("\n") if line.startswith("@@")],
            ["@@ -1,0 +1,2 @@", "@@ -1,4 +3,4 @@", "@@ -5 +7 @@", "@@ -25,7 +27,7 @@"],
        )
        # Ханк изменённых строк не дублируется контекстом
        self.assertEqual(p.count("+new5"), 1)

    def test_line_already_in_patch_is_left_alone(self):
        self.assertEqual(ensure_context(SHIFTED, LINES, [7], "a.py"), SHIFTED)

    def test_context_is_idempotent(self):
        once = ensure_context("", LINES, [10], "a.py")
        self.assertEqual(ensure_context(once, LINES, [10], "a.py"), once)


def big_patch(hunks, size=10):
    """Патч из hunks ханков по size строк, ханк k — строки новой версии с 100*k+1."""
    out = ["diff --git a/x.lock b/x.lock", "--- a/x.lock", "+++ b/x.lock"]
    for k in range(hunks):
        start = 100 * k + 1
        out.append(f"@@ -{start},{size} +{start},{size} @@")
        out += [f"+line{start + n}" if n % 2 else f" line{start + n}" for n in range(size)]
        # Счётчик: добавленные строки не бывают контекстом, поэтому старая сторона короче — считаем честно
    return "\n".join(out)


class TrimTest(unittest.TestCase):
    def test_under_limit_untouched(self):
        p = "diff --git a/a b/a\n--- a/a\n+++ b/a\n@@ -1 +1 @@\n-a\n+b"
        self.assertEqual(trim(p, 100, []), (p, 0, 0))

    def test_drops_whole_hunks_over_limit(self):
        p = big_patch(10)
        trimmed, hunks, lines = trim(p, 3 + 2 * 11, [])
        self.assertEqual(trimmed.count("\n@@ "), 2)
        self.assertEqual(hunks, 8)
        self.assertEqual(lines, 8 * 11)

    def test_anchored_hunk_stays_over_limit(self):
        p = big_patch(10)
        trimmed, hunks, _ = trim(p, 3 + 11, [("new", 905)])
        self.assertIn("line905", trimmed)
        self.assertEqual(hunks, 8)
