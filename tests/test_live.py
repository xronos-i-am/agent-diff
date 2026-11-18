"""Правки рабочего дерева после разбора: серые строки, перенос аннотации и сообщений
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
# Паузы опроса сервера — ожидание без проверки: в тестах их нет, и подпроцессы наследуют переменную
os.environ.setdefault("AGENT_DIFF_POLL_SCALE", "0")
import live
import rules
from page import page_data
from server import EVENTS_WAIT


def sh(*args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, env=env).stdout.strip()


class LiveTest(unittest.TestCase):
    """Разбор рабочего дерева, после которого правят файл: страница видит правку без нового анализа."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-live-")
        self.env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
                # Личные правила разработчика не должны попасть в тест
                "XDG_CONFIG_HOME": os.path.join(self.tmp, "config"),
            },
        )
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
            json.dump(
                {
                    "summary": "",
                    "groups": [{"title": "g", "files": [{"path": "a.py", "role": "read"}]}],
                    "comments": comments,
                },
                f,
            )

    def lines(self, text):
        return "".join(f"{t}\n" for t in text.split())

    def test_head_commit_review_keeps_its_base_when_edits_come(self):
        # Без незакоммиченного разобран последний коммит: правка после разбора встаёт поверх него,
        # а не заменяет коммит — база остаётся его родителем
        self.write("a.py", self.lines("line1 FIX line2 line3 line4 line5 line6 line7 line8 line9 line10"))
        sh("git", "commit", "-qam", "b", cwd=self.repo)
        analyzed = self.prepare()
        self.assertTrue(analyzed["range"].startswith("коммит "))
        self.write("a.py", self.lines("line1 FIX EDIT line2 line3 line4 line5 line6 line7 line8 line9 line10"))
        self.assertTrue(live.refresh(self.dir))
        data, warnings = page_data(self.dir)
        self.assertEqual(warnings, [])
        self.assertEqual(data["range"], analyzed["range"])
        self.assertEqual(data["old"], analyzed["old"])
        self.assertIn("+FIX", data["files"][0]["patch"])
        self.assertIn("+EDIT", data["files"][0]["patch"])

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
        # Человеку страница показывает путь с домашним каталогом, заменённым на `~`
        sample = rules.display(os.path.realpath(rules.CHANGES.sample))
        self.write("a.py", self.lines("line1 FIX"))
        self.prepare()
        self.annotate([])
        self.assertEqual(page_data(self.dir)[0]["rules"], sample)

        # Правила, заведённые после разбора, действуют только со следующего
        self.write(rules.CHANGES.project, "- Миграции — первой группой.\n")
        self.assertTrue(live.refresh(self.dir))
        self.assertEqual(page_data(self.dir)[0]["rules"], sample)
        self.prepare()
        self.annotate([])
        project = os.path.join(os.path.realpath(self.repo), rules.CHANGES.project)
        self.assertEqual(page_data(self.dir)[0]["rules"], rules.display(project))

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

    def test_message_lines_follow_to_current_snapshot(self):
        self.write("a.py", self.lines("line1 FIX line3"))
        self.message(self.prepare()["head"], "a.py", 3, 3)
        self.write("a.py", self.lines("NEW line1 FIX line3"))
        live.refresh(self.dir)
        data, _ = page_data(self.dir)
        self.assertEqual([(n["start"], n["end"]) for n in data["messages"]], [(4, 4)])
        # В feedback.jsonl сообщение остаётся на своём снимке: агент читает код этого снимка
        with open(os.path.join(self.dir, "feedback.jsonl")) as f:
            self.assertEqual(json.loads(f.readline())["start"], 3)

    def message(self, snapshot, path, start, end):
        with open(os.path.join(self.dir, "feedback.jsonl"), "w") as f:
            f.write(
                json.dumps(
                    {
                        "id": 1,
                        "path": path,
                        "side": "new",
                        "start": start,
                        "end": end,
                        "text": "?",
                        "snapshot": snapshot,
                    }
                )
                + "\n"
            )

    def test_message_follows_renamed_file(self):
        body = "".join(f"line{n}\n" for n in range(1, 11))
        self.write("a.py", body + "FIX\n")
        self.message(self.prepare()["head"], "a.py", 10, 10)
        os.remove(os.path.join(self.repo, "a.py"))
        self.write("b.py", "NEW1\nNEW2\n" + body + "FIX\n")
        live.refresh(self.dir)
        data, _ = page_data(self.dir)
        self.assertEqual([(n["path"], n["start"], n["end"]) for n in data["messages"]], [("b.py", 12, 12)])

    def test_message_of_deleted_file_keeps_path_and_loses_lines(self):
        self.write("a.py", self.lines("line1 FIX"))
        self.message(self.prepare()["head"], "a.py", 2, 2)
        os.remove(os.path.join(self.repo, "a.py"))
        live.refresh(self.dir)
        data, _ = page_data(self.dir)
        self.assertEqual([(n["path"], n["start"], n["end"]) for n in data["messages"]], [("a.py", None, None)])
        self.assertTrue(data["discussions"][0]["anchor"]["lost"])

    def test_message_of_missing_snapshot_stays_in_place(self):
        self.write("a.py", self.lines("line1 FIX line3"))
        self.prepare()
        self.message("0" * 40, "a.py", 3, 3)
        self.write("a.py", self.lines("NEW line1 FIX line3"))
        live.refresh(self.dir)
        data, _ = page_data(self.dir)
        self.assertEqual([(n["path"], n["start"], n["end"]) for n in data["messages"]], [("a.py", 3, 3)])

    def test_comment_and_group_follow_renamed_new_file(self):
        body = "".join(f"new{n}\n" for n in range(1, 11))
        self.write("a.py", self.lines("line1 FIX"))
        self.write("n.py", body)
        self.prepare()
        with open(os.path.join(self.dir, "annotations.json"), "w") as f:
            json.dump(
                {
                    "summary": "",
                    "groups": [
                        {"title": "g", "files": [{"path": "a.py", "role": "read"}, {"path": "n.py", "role": "read"}]}
                    ],
                    "comments": [{"path": "n.py", "side": "new", "line": 4, "text": "о новом файле"}],
                },
                f,
            )
        os.remove(os.path.join(self.repo, "n.py"))
        self.write("m.py", "TOP\n" + body)
        self.assertTrue(live.refresh(self.dir))
        data, warnings = page_data(self.dir)
        self.assertEqual(warnings, [])
        m = [f["new"] for f in data["files"]].index("m.py")
        self.assertEqual([(c["file"], c["line"]) for c in data["ann"]["comments"]], [(m, 5)])
        self.assertEqual([g["title"] for g in data["ann"]["groups"]], ["g"])
        self.assertIn(m, [x["file"] for x in data["ann"]["groups"][0]["files"]])

    def test_discussion_anchors_follow_edit_and_keep_ids(self):
        self.write("a.py", self.lines("line1 FIX line3 FIX2"))
        self.message(self.prepare()["head"], "a.py", 3, 3)
        self.annotate(
            [
                {"path": "a.py", "side": "new", "line": 2, "text": "о FIX"},
                {"id": "fix2", "path": "a.py", "side": "new", "line": 4, "text": "о FIX2"},
            ]
        )
        before = [d["id"] for d in page_data(self.dir)[0]["discussions"]]
        # Строку FIX2 удалили, а выше вставили строку: FIX и сообщение едут вниз, у FIX2 строки больше нет
        self.write("a.py", self.lines("NEW line1 FIX line3"))
        self.assertTrue(live.refresh(self.dir))
        found = page_data(self.dir)[0]["discussions"]
        self.assertEqual([d["id"] for d in found], before)
        self.assertEqual(
            [(d["anchor"]["start"], d["anchor"]["lost"]) for d in found], [(3, False), (None, True), (4, False)]
        )

    def test_comment_of_file_deleted_after_review_goes_to_file_header(self):
        self.write("a.py", self.lines("line1 FIX"))
        self.prepare()
        self.annotate([{"path": "a.py", "side": "new", "line": 2, "text": "о FIX"}])
        os.remove(os.path.join(self.repo, "a.py"))
        self.assertTrue(live.refresh(self.dir))
        data, _ = page_data(self.dir)
        self.assertEqual([(f["old"], f["new"]) for f in data["files"]], [("a.py", None)])
        self.assertEqual([(c["file"], c["line"]) for c in data["ann"]["comments"]], [(0, None)])
        self.assertEqual([x["file"] for x in data["ann"]["groups"][0]["files"]], [0])

    def test_waiting_page_gets_edit_after_review(self):
        self.write("a.py", self.lines("line1 FIX"))
        analyzed = self.prepare()["head"]
        server = subprocess.Popen(
            [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "--serve", self.dir, "--no-open"],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            url = json.loads(server.stdout.readline())["url"]
            data, _ = page_data(self.dir)
            self.write("a.py", self.lines("line1 FIX2"))
            req = urllib.request.Request(
                url + "events",
                json.dumps(
                    {"cursor": 0, "version": data["version"], "keys": [f["key"] for f in data["files"]]}
                ).encode(),
                {"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=EVENTS_WAIT + 5) as r:
                ev = json.load(r)
        finally:
            # Фоновый --serve выходит сам, а сервер живёт потомком: kill бьёт по родителю, гасит --stop
            stopped = subprocess.run(
                [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "--stop", self.dir],
                capture_output=True,
                text=True,
                check=False,
            )
            server.wait()
            server.stdout.close()
        self.assertEqual(stopped.returncode, 0, stopped.stderr)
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
        self.assertEqual(warnings, ["annotations.json: от прошлого разбора — запиши аннотацию заново"])

    def run_prepare(self, *args, out_dir=None):
        """Запускает --prepare с заданными аргументами и возвращает ответ команды."""
        return json.loads(
            sh(
                sys.executable,
                "-B",
                os.path.join(SCRIPTS, "agent-diff"),
                *args,
                "--prepare",
                out_dir or self.dir,
                cwd=self.repo,
            )
        )

    def test_target_away_from_head_stays_snapshot(self):
        # Цель, с головой не на HEAD: диапазон не до HEAD и коммит из другой ветки
        for n in (1, 2, 3):
            self.write(f"c{n}.py", self.lines(f"c{n}"))
            sh("git", "add", f"c{n}.py", cwd=self.repo)
            sh("git", "commit", "-qm", f"c{n}", cwd=self.repo)
        sh("git", "checkout", "-q", "-b", "other", cwd=self.repo)
        self.write("o.py", self.lines("o1"))
        sh("git", "add", "o.py", cwd=self.repo)
        sh("git", "commit", "-qm", "other", cwd=self.repo)
        foreign = sh("git", "rev-parse", "HEAD", cwd=self.repo)
        sh("git", "checkout", "-q", "main", cwd=self.repo)
        for i, target in enumerate(("HEAD~3..HEAD~1", foreign)):
            with self.subTest(target=target):
                out_dir = os.path.join(self.tmp, f"snap-{i}")
                out = self.run_prepare(target, out_dir=out_dir)
                self.assertEqual(out["mode"], "snapshot")
                self.assertIn("фиксированный снимок", out["mode_display"])
                with open(os.path.join(out_dir, "map.json")) as f:
                    self.assertIsNone(json.load(f)["live"])
                self.write("a.py", self.lines(f"line1 FIX{i}"))
                self.assertFalse(live.refresh(out_dir))

    def test_targets_on_head_are_live(self):
        # Хеш HEAD, диапазон до HEAD, тег и выкачанная ветка на HEAD видят правку рабочего дерева
        sh("git", "checkout", "-q", "-b", "feature", cwd=self.repo)
        self.write("a.py", self.lines("line1 FIX"))
        sh("git", "commit", "-qam", "fix", cwd=self.repo)
        head = sh("git", "rev-parse", "HEAD", cwd=self.repo)
        sh("git", "tag", "v1", cwd=self.repo)
        remote = os.path.join(self.tmp, "remote.git")
        sh("git", "clone", "-q", "--bare", self.repo, remote)
        sh("git", "-C", remote, "symbolic-ref", "HEAD", "refs/heads/main")
        sh("git", "-C", remote, "update-ref", "refs/heads/shared", head)
        sh("git", "remote", "add", "origin", remote, cwd=self.repo)
        sh("git", "fetch", "-q", "origin", cwd=self.repo)
        for i, target in enumerate(
            (head, "HEAD~..HEAD", "v1", "feature", "origin/shared", f"https://github.com/o/r/commit/{head}")
        ):
            with self.subTest(target=target):
                out_dir = os.path.join(self.tmp, f"live-{i}")
                out = self.run_prepare(target, out_dir=out_dir)
                self.assertEqual(out["mode"], "live")
                with open(os.path.join(out_dir, "map.json")) as f:
                    self.assertEqual(json.load(f)["live"]["target"], target)
                self.write(
                    "a.py", self.lines("line1 FIX line3 line4 line5 line6 line7 line8 line9 line10") + f"EXTRA{i}\n"
                )
                self.assertTrue(live.refresh(out_dir))
                data, warnings = page_data(out_dir)
                self.assertEqual(warnings, [])
                self.assertEqual(data["analyzed"], out["revision"])
                self.assertNotEqual(data["head"], out["revision"])
                self.assertIn(f"+EXTRA{i}", data["files"][0]["patch"])

    def test_live_range_freezes_when_head_moves_base(self):
        self.write("a.py", self.lines("line1 FIX"))
        sh("git", "commit", "-qam", "fix", cwd=self.repo)
        out = self.run_prepare("HEAD~..HEAD")
        self.assertEqual(out["mode"], "live")
        self.write("a.py", self.lines("line1 FIX2"))
        self.assertTrue(live.refresh(self.dir))
        # Новый коммит сдвигает базу диапазона от HEAD: разбор уже не тот, живой режим замирает
        sh("git", "commit", "-qam", "next", cwd=self.repo)
        self.assertFalse(live.refresh(self.dir))

    def test_branch_and_pr_of_current_branch_stay_live(self):
        sh("git", "checkout", "-q", "-b", "feature", cwd=self.repo)
        self.write("a.py", self.lines("line1 FIX"))
        sh("git", "commit", "-qam", "fix", cwd=self.repo)
        # Имя текущей ветки оставляет live-режим
        out = self.run_prepare("feature")
        self.assertEqual(out["mode"], "live")
        with open(os.path.join(self.dir, "map.json")) as f:
            self.assertIsNotNone(json.load(f)["live"])
        self.write("a.py", self.lines("line1 FIX2"))
        self.assertTrue(live.refresh(self.dir))

        # PR с головой на текущем коммите ветки тоже оставляет live-режим
        sh("git", "checkout", "-q", "feature", "--", "a.py", cwd=self.repo)
        remote = os.path.join(self.tmp, "remote.git")
        sh("git", "clone", "-q", "--bare", self.repo, remote)
        sh("git", "-C", remote, "symbolic-ref", "HEAD", "refs/heads/main")
        sh("git", "-C", remote, "update-ref", "refs/pull/42/head", sh("git", "rev-parse", "HEAD", cwd=self.repo))
        sh("git", "remote", "add", "origin", remote, cwd=self.repo)
        sh("git", "fetch", "-q", "origin", cwd=self.repo)
        pr_dir = os.path.join(self.tmp, "pr-review")
        out = self.run_prepare("42", out_dir=pr_dir)
        self.assertEqual(out["mode"], "live")
        self.write("a.py", self.lines("line1 FIX3"))
        self.assertTrue(live.refresh(pr_dir))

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
