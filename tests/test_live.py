"""Правки рабочего дерева после разбора: перенос строк по диффу между снимками, серые строки
и пересборка данных страницы на настоящем git."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import urllib.request
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
import live  # noqa: E402
import prepare  # noqa: E402
from page import page_data  # noqa: E402
from server import EVENTS_WAIT  # noqa: E402


def sh(*args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


class RemapTest(unittest.TestCase):
    # Ханки -U0: (начало в старой версии, строк, начало в новой, строк), как в заголовке @@
    def test_lines_before_hunk_stay(self):
        self.assertEqual(live.remap([(5, 1, 5, 1)], 4), 4)

    def test_insertion_shifts_lines_below(self):
        hunks = [(5, 0, 6, 2)]
        self.assertEqual(live.remap(hunks, 5), 5)
        self.assertEqual(live.remap(hunks, 6), 8)

    def test_deleted_line_is_gone(self):
        hunks = [(5, 2, 4, 0)]
        self.assertIsNone(live.remap(hunks, 6))
        self.assertEqual(live.remap(hunks, 7), 5)

    def test_rewritten_line_follows_its_place(self):
        hunks = [(5, 2, 5, 3)]
        self.assertEqual(live.remap(hunks, 6), 6)
        self.assertEqual(live.remap(hunks, 7), 8)

    def test_shorter_rewrite_keeps_last_line(self):
        self.assertEqual(live.remap([(5, 3, 5, 1)], 7), 5)

    def test_shifts_add_up(self):
        self.assertEqual(live.remap([(2, 0, 3, 1), (8, 1, 9, 3)], 20), 23)

    def test_fresh_lines(self):
        self.assertEqual(live.fresh([(2, 0, 3, 1), (8, 1, 9, 3), (12, 1, 14, 0)]), [3, 9, 10, 11])


class InterdiffTest(unittest.TestCase):
    """Ханки между двумя коммитами настоящего git по путям нового снимка."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-live-")
        self.env = mock.patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        })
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

    def interdiff(self, before, after):
        return live.interdiff({"root": self.repo, "renames": 50}, self.commit(before), self.commit(after))

    def test_deleted_line_like_file_header_keeps_next_hunks(self):
        body = "".join(f"line{n}\n" for n in range(1, 8))
        got = self.interdiff({"a.txt": f"-- x\n{body}last\n"}, {"a.txt": f"{body}LAST\n"})
        self.assertEqual(got, {"a.txt": [(1, 1, 0, 0), (9, 1, 8, 1)]})

    def test_path_with_space(self):
        got = self.interdiff({"my file.txt": "a\n"}, {"my file.txt": "b\n"})
        self.assertEqual(got, {"my file.txt": [(1, 1, 1, 1)]})

    def test_quoted_path(self):
        name = 'tab\tname.txt'
        self.assertEqual(self.interdiff({name: "a\n"}, {name: "b\n"}), {name: [(1, 1, 1, 1)]})

    def test_user_diff_prefix_does_not_change_paths(self):
        sh("git", "config", "diff.noprefix", "true", cwd=self.repo)
        self.assertEqual(self.interdiff({"a.txt": "a\n"}, {"a.txt": "b\n"}), {"a.txt": [(1, 1, 1, 1)]})

    def test_renamed_file_is_under_new_path(self):
        text = "".join(f"line{n}\n" for n in range(9))
        got = self.interdiff({"old.txt": text}, {"old.txt": None, "new.txt": text + "tail\n"})
        self.assertEqual(got, {"new.txt": [(9, 0, 10, 1)]})

    def test_deleted_file_is_under_old_path(self):
        got = self.interdiff({"keep.txt": "k\n", "gone.txt": "a\n"}, {"gone.txt": None})
        self.assertEqual(got, {"gone.txt": [(1, 1, 0, 0)]})

    def test_missing_snapshot_has_no_hunks(self):
        self.assertEqual(live.interdiff({"root": self.repo, "renames": 50}, "0" * 40, "1" * 40), {})


class LiveTest(unittest.TestCase):
    """Разбор рабочего дерева, после которого правят файл: страница видит правку без нового анализа."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-live-")
        self.env = mock.patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        })
        self.env.start()
        self.repo = os.path.join(self.tmp, "repo")
        sh("git", "init", "-q", "-b", "main", self.repo)
        self.write("a.py", "".join(f"line{n}\n" for n in range(1, 11)))
        sh("git", "add", "a.py", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "a", cwd=self.repo)
        self.dir = os.path.join(self.tmp, "review")

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp)

    def write(self, name, text):
        os.makedirs(os.path.dirname(os.path.join(self.repo, name)), exist_ok=True)
        with open(os.path.join(self.repo, name), "w") as f:
            f.write(text)

    def prepare(self):
        sh(sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "--prepare", self.dir, cwd=self.repo)
        with open(os.path.join(self.dir, "map.json")) as f:
            return json.load(f)

    def annotate(self, comments):
        with open(os.path.join(self.dir, "annotations.json"), "w") as f:
            json.dump({"summary": "", "groups": [{"title": "g", "files": [{"path": "a.py", "role": "read"}]}],
                       "comments": comments}, f)

    def lines(self, text):
        return "".join(f"{t}\n" for t in text.split())

    def test_edit_after_review_is_shown_with_fresh_lines_and_moved_comment(self):
        self.write("a.py", self.lines("line1 line2 line3 line4 FIX line6 line7 line8 line9 line10"))
        analyzed = self.prepare()["head"]
        self.annotate([{"path": "a.py", "side": "new", "line": 5, "text": "о правке"}])
        self.assertFalse(live.refresh(self.dir))

        # Агент вставил две строки выше и переписал строку с комментарием
        self.write("a.py", self.lines("line1 NEW1 NEW2 line2 line3 line4 FIX2 line6 line7 line8 line9 line10"))
        self.assertTrue(live.refresh(self.dir))
        self.assertFalse(live.refresh(self.dir))
        data, warnings = page_data(self.dir)
        self.assertEqual(warnings, [])
        self.assertNotEqual(data["head"], analyzed)
        self.assertEqual(data["analyzed"], analyzed)
        (f,) = data["files"]
        self.assertIn("+FIX2", f["patch"])
        self.assertEqual(f["fresh"], [2, 3, 7])
        self.assertEqual([(c["file"], c["side"], c["line"]) for c in data["ann"]["comments"]], [(0, "new", 7)])

    def test_live_file_is_written_with_fresh_lines_and_keys(self):
        self.write("a.py", self.lines("line1 FIX"))
        analyzed = self.prepare()
        self.write("a.py", self.lines("line1 FIX line3"))
        self.assertTrue(live.refresh(self.dir))
        with open(os.path.join(self.dir, "live.json")) as f:
            (file,) = json.load(f)["files"]
        self.assertEqual(file["fresh"], [3])
        self.assertRegex(file["key"], "^[0-9a-f]{16}$")
        self.assertNotEqual(file["key"], analyzed["files"][0]["key"])

    def test_page_names_rules_of_analysis_not_of_live_snapshot(self):
        self.write("a.py", self.lines("line1 FIX"))
        self.prepare()
        self.annotate([])
        self.assertIsNone(page_data(self.dir)[0]["rules"])

        # Правила, заведённые после разбора, действуют только со следующего
        self.write(prepare.RULES, "- Миграции — первой группой.\n")
        self.assertTrue(live.refresh(self.dir))
        self.assertIsNone(page_data(self.dir)[0]["rules"])
        self.prepare()
        self.annotate([])
        self.assertEqual(page_data(self.dir)[0]["rules"], prepare.RULES)

    def test_reverted_edit_brings_back_analyzed_snapshot(self):
        self.write("a.py", self.lines("line1 FIX"))
        analyzed = self.prepare()["head"]
        self.write("a.py", self.lines("line1 FIX2"))
        self.assertTrue(live.refresh(self.dir))
        self.write("a.py", self.lines("line1 FIX"))
        self.assertTrue(live.refresh(self.dir))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "live.json")))
        data, _ = page_data(self.dir)
        self.assertEqual(data["head"], analyzed)
        self.assertEqual(data["files"][0]["fresh"], [])

    def test_file_changed_only_after_review_is_unreviewed(self):
        self.write("a.py", self.lines("line1 FIX"))
        self.prepare()
        self.annotate([])
        self.write("b.py", self.lines("b1 b2"))
        self.assertTrue(live.refresh(self.dir))
        data, _ = page_data(self.dir)
        paths = [f["new"] for f in data["files"]]
        b = paths.index("b.py")
        self.assertEqual(data["files"][b]["fresh"], [1, 2])
        unreviewed = [g for g in data["ann"]["groups"] if any(x["file"] == b for x in g["files"])]
        self.assertEqual([g["title"] for g in unreviewed], ["Без разбора"])

    def test_note_lines_follow_to_current_snapshot(self):
        self.write("a.py", self.lines("line1 FIX line3"))
        analyzed = self.prepare()["head"]
        with open(os.path.join(self.dir, "feedback.jsonl"), "w") as f:
            f.write(json.dumps({"id": 1, "path": "a.py", "side": "new", "start": 3, "end": 3,
                                "text": "?", "snapshot": analyzed}) + "\n")
        self.write("a.py", self.lines("NEW line1 FIX line3"))
        live.refresh(self.dir)
        data, _ = page_data(self.dir)
        self.assertEqual([(n["start"], n["end"]) for n in data["notes"]], [(4, 4)])
        # В feedback.jsonl фрагмент остаётся на своём снимке: агент читает код этого снимка
        with open(os.path.join(self.dir, "feedback.jsonl")) as f:
            self.assertEqual(json.loads(f.readline())["start"], 3)

    def test_waiting_page_gets_edit_after_review(self):
        self.write("a.py", self.lines("line1 FIX"))
        analyzed = self.prepare()["head"]
        server = subprocess.Popen([sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "--serve", self.dir,
                                   "--no-open"], stdout=subprocess.PIPE, text=True)
        try:
            url = server.stdout.readline().split(" ", 1)[1].strip()
            data, _ = page_data(self.dir)
            self.write("a.py", self.lines("line1 FIX2"))
            req = urllib.request.Request(url + "events", json.dumps({
                "cursor": 0, "version": data["version"], "keys": [f["key"] for f in data["files"]]}).encode(),
                {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=EVENTS_WAIT + 5) as r:
                ev = json.load(r)
        finally:
            server.kill()
            server.wait()
            server.stdout.close()
        self.assertEqual(ev["data"]["analyzed"], analyzed)
        self.assertNotEqual(ev["data"]["head"], analyzed)
        (f,) = ev["data"]["files"]
        self.assertIn("+FIX2", f["patch"])

    def test_annotation_of_previous_review_is_not_shown(self):
        # Повторный анализ: --prepare уже переписал map.json, а агент ещё пишет новую аннотацию
        self.write("a.py", self.lines("line1 FIX"))
        self.prepare()
        self.annotate([{"path": "a.py", "side": "new", "line": 2, "text": "о FIX"}])
        self.write("a.py", self.lines("NEW line1 FIX"))
        self.prepare()
        data, warnings = page_data(self.dir)
        self.assertEqual(data["ann"]["comments"], [])
        self.assertEqual(warnings, ["annotations.json от прошлого разбора — запиши аннотацию заново"])

    def test_link_review_is_not_live(self):
        self.write("a.py", self.lines("line1 FIX"))
        sh("git", "commit", "-qam", "fix", cwd=self.repo)
        sh(sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "HEAD~1..HEAD", "--prepare", self.dir,
           cwd=self.repo)
        self.write("a.py", self.lines("line1 FIX2"))
        self.assertFalse(live.refresh(self.dir))

    def test_refresh_does_not_touch_process_directory(self):
        # Каталог общий у всех потоков сервера
        self.write("a.py", self.lines("line1 FIX"))
        self.prepare()
        self.write("a.py", self.lines("line1 FIX2"))
        with mock.patch.object(os, "chdir", side_effect=AssertionError("chdir")):
            self.assertTrue(live.refresh(self.dir))

    def test_file_keys_change_only_with_file(self):
        self.write("a.py", self.lines("line1 FIX"))
        self.write("b.py", self.lines("b1"))
        self.prepare()
        before = {f["new"]: f["key"] for f in page_data(self.dir)[0]["files"]}
        self.write("b.py", self.lines("b2"))
        live.refresh(self.dir)
        after = {f["new"]: f["key"] for f in page_data(self.dir)[0]["files"]}
        self.assertEqual(before["a.py"], after["a.py"])
        self.assertNotEqual(before["b.py"], after["b.py"])


if __name__ == "__main__":
    unittest.main()
