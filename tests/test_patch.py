"""Номера строк патча: по ним агент ставит комментарии, а страница их проверяет."""

import os
import sys
import unittest

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts"))
from patch import hunk_lines, numbered  # noqa: E402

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
        self.assertEqual(rows, [
            (" ", 3, 3), ("-", 4, None), ("+", None, 4), ("+", None, 5), (" ", 5, 6),
            ("-", 20, None), ("+", None, 21), ("+", None, 22),
        ])

    def test_file_header_lines_are_not_changes(self):
        # --- a/… и +++ b/… начинаются с - и +, но стоят до первого @@
        header = [t for s, _, _, t in hunk_lines(PATCH) if s == "h"]
        self.assertEqual(header[:4], ["diff --git a/a.py b/a.py", "index 1111111..2222222 100644",
                                      "--- a/a.py", "+++ b/a.py"])

    def test_hunk_header_without_count(self):
        # @@ -20 +21,2 @@ — одна строка в старой версии, счётчик опущен
        self.assertIn(("@", None, None, "@@ -20 +21,2 @@"), list(hunk_lines(PATCH)))

    def test_blank_and_marker_lines_are_not_numbered(self):
        rows = {t: s for s, _, _, t in hunk_lines(PATCH)}
        self.assertEqual(rows[""], "h")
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
        self.assertEqual(lines[5:9], [
            "    3     3  keep",
            "    4       -old",
            "          4 +new",
            "          5 +added",
        ])


if __name__ == "__main__":
    unittest.main()
