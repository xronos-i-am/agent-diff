"""Правки рабочего дерева после разбора: перенос аннотации и сообщений
и пересборка данных страницы на настоящем git."""

import base64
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
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts")
SERVER = os.path.join(SCRIPTS, "server.py")
sys.path.insert(0, SCRIPTS)
# Паузы опроса сервера — ожидание без проверки: в тестах их нет, и подпроцессы наследуют переменную
os.environ.setdefault("AGENT_DIFF_POLL_SCALE", "0")
import annotate
import catalog
import live
import rules
from page import page_data
from session import ReviewSession, Timings


def apply_annotate(journal, ops, files, head):
    return journal.transact(lambda current: annotate.plan(current, ops, files, head))


EVENTS_WAIT = Timings().events_wait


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
        sh(sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "prepare", "--dir", self.dir, cwd=self.repo)
        return catalog.read_analysis(self.dir)

    def annotate(self, comments, files=None):
        m = catalog.read_analysis(self.dir)
        j = catalog.Journal(self.dir)
        paths = files or [f["new"] or f["old"] for f in m["files"] if f.get("category") == "read"]
        ops = [{"op": "groups", "groups": [{"title": "g", "files": [{"path": p, "role": "read"} for p in paths]}]}]
        for c in comments:
            ops.append(
                {
                    "op": "comment",
                    "path": c["path"],
                    "side": c.get("side", "new"),
                    "line": c["line"],
                    "text": c["text"],
                }
            )
        apply_annotate(j, ops, m["files"], m.get("head"))

    def message(self, snapshot, path, start, end, **extra):
        j = catalog.Journal(self.dir)
        j.add_human_message(
            {"path": path, "side": "new", "start": start, "end": end, "text": "?", "snapshot": snapshot, **extra}
        )

    def lines(self, text):
        return "".join(f"{t}\n" for t in text.split())

    def test_head_commit_review_keeps_its_base_when_edits_come(self):
        self.write("a.py", self.lines("line1 FIX line2 line3 line4 line5 line6 line7 line8 line9 line10"))
        sh("git", "commit", "-qam", "b", cwd=self.repo)
        analyzed = self.prepare()
        self.assertTrue(analyzed["range"].startswith("коммит "))
        self.write("a.py", self.lines("line1 FIX EDIT line2 line3 line4 line5 line6 line7 line8 line9 line10"))
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        self.assertEqual(data["range"], analyzed["range"])
        self.assertEqual(data["old"], analyzed["old"])
        self.assertIn("+FIX", data["files"][0]["patch"])
        self.assertIn("+EDIT", data["files"][0]["patch"])

    def test_edit_after_review_is_shown_with_moved_comment(self):
        self.write("a.py", self.lines("line1 line2 line3 line4 FIX line6 line7 line8 line9 line10"))
        analyzed = self.prepare()["head"]
        self.annotate([{"path": "a.py", "side": "new", "line": 5, "text": "о правке"}])
        self.assertFalse(live.refresh(self.dir))

        # Агент вставил две строки выше и переписал строку с комментарием
        self.write("a.py", self.lines("line1 NEW1 NEW2 line2 line3 line4 FIX2 line6 line7 line8 line9 line10"))
        self.assertTrue(live.refresh(self.dir))
        self.assertFalse(live.refresh(self.dir))
        data = page_data(self.dir)
        self.assertNotEqual(data["head"], analyzed)
        self.assertEqual(data["analyzed"], analyzed)
        (f,) = data["files"]
        self.assertIn("+FIX2", f["patch"])
        self.assertEqual(
            [(d["anchor"]["path"], d["anchor"]["side"], d["anchor"]["start"]) for d in data["discussions"]],
            [("a.py", "new", 7)],
        )

    def test_live_file_is_written_with_keys(self):
        self.write("a.py", self.lines("line1 FIX"))
        analyzed = self.prepare()
        self.write("a.py", self.lines("line1 FIX line3"))
        self.assertTrue(live.refresh(self.dir))
        file = catalog.read_live(self.dir)["files"][0]
        self.assertNotIn("fresh", file)
        self.assertRegex(file["key"], "^[0-9a-f]{16}$")
        self.assertNotEqual(file["key"], analyzed["files"][0]["key"])

    def test_page_names_rules_of_analysis_not_of_live_snapshot(self):
        sample = rules.display(os.path.realpath(rules.CHANGES.sample))
        self.write("a.py", self.lines("line1 FIX"))
        self.prepare()
        self.annotate([])
        self.assertEqual(page_data(self.dir)["rules"], sample)

        self.write(rules.CHANGES.project, "- Миграции — первой группой.\n")
        self.assertTrue(live.refresh(self.dir))
        self.assertEqual(page_data(self.dir)["rules"], sample)
        self.prepare()
        self.annotate([])
        project = os.path.join(os.path.realpath(self.repo), rules.CHANGES.project)
        self.assertEqual(page_data(self.dir)["rules"], rules.display(project))

    def test_reverted_edit_brings_back_analyzed_snapshot(self):
        self.write("a.py", self.lines("line1 FIX"))
        analyzed = self.prepare()["head"]
        self.write("a.py", self.lines("line1 FIX2"))
        self.assertTrue(live.refresh(self.dir))
        self.write("a.py", self.lines("line1 FIX"))
        self.assertTrue(live.refresh(self.dir))
        self.assertIsNone(catalog.read_live(self.dir))
        data = page_data(self.dir)
        self.assertEqual(data["head"], analyzed)

    def test_file_changed_only_after_review_is_unreviewed(self):
        self.write("a.py", self.lines("line1 FIX"))
        self.prepare()
        self.annotate([])
        self.write("b.py", self.lines("b1 b2"))
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        paths = [f["new"] for f in data["files"]]
        b = paths.index("b.py")
        unreviewed = [g for g in data["ann"]["groups"] if any(x["file"] == b for x in g["files"])]
        self.assertEqual([g["title"] for g in unreviewed], ["Ещё не описаны агентом"])

    def test_message_lines_follow_to_current_snapshot(self):
        self.write("a.py", self.lines("line1 FIX line3"))
        self.message(self.prepare()["head"], "a.py", 3, 3)
        self.write("a.py", self.lines("NEW line1 FIX line3"))
        live.refresh(self.dir)
        data = page_data(self.dir)
        self.assertEqual([(d["anchor"]["start"], d["anchor"]["end"]) for d in data["discussions"]], [(4, 4)])
        # В journal.jsonl сообщение остаётся на своём снимке: агент читает код этого снимка
        with open(catalog.journal_file(self.dir)) as f:
            self.assertEqual(json.loads(f.readline())["start"], 3)

    def test_message_images_follow_to_current_snapshot(self):
        self.write("a.py", self.lines("line1 FIX line3"))
        png = base64.b64decode(
            "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGP4DwQACfsD/fteaysAAAAASUVORK5CYII="
        )
        image = {
            "url": f"data:image/png;base64,{base64.b64encode(png).decode()}",
            "mime": "image/png",
            "name": "shot.png",
        }
        self.message(self.prepare()["head"], "a.py", 3, 3, images=[image])
        self.write("a.py", self.lines("NEW line1 FIX line3"))
        live.refresh(self.dir)
        d = page_data(self.dir)["discussions"][0]
        self.assertEqual(d["anchor"]["start"], 4)
        self.assertEqual([i["name"] for i in d["images"]], ["shot.png"])
        self.assertRegex(d["images"][0]["url"], r"^images/[0-9a-f]{16}\.png$")

    def test_message_fragment_follows_current_snapshot(self):
        self.write("a.py", self.lines("line1 FIX line3"))
        self.message(self.prepare()["head"], "a.py", 3, 3, start_col=2, end_col=3, code="FIX", fragment="IX")
        self.write("a.py", self.lines("NEW line1 FIX line3"))
        live.refresh(self.dir)
        d = page_data(self.dir)["discussions"][0]
        self.assertEqual(
            (d["anchor"]["start"], d["start_col"], d["end_col"], d["fragment"], d["code"]),
            (4, 2, 3, "IX", "FIX"),
        )

    def test_message_follows_renamed_file(self):
        body = "".join(f"line{n}\n" for n in range(1, 11))
        self.write("a.py", body + "FIX\n")
        self.message(self.prepare()["head"], "a.py", 10, 10)
        os.remove(os.path.join(self.repo, "a.py"))
        self.write("b.py", "NEW1\nNEW2\n" + body + "FIX\n")
        live.refresh(self.dir)
        data = page_data(self.dir)
        self.assertEqual(
            [(d["anchor"]["path"], d["anchor"]["start"], d["anchor"]["end"]) for d in data["discussions"]],
            [("b.py", 12, 12)],
        )

    def test_message_of_deleted_file_keeps_path_without_lines(self):
        self.write("a.py", self.lines("line1 FIX"))
        self.message(self.prepare()["head"], "a.py", 2, 2)
        os.remove(os.path.join(self.repo, "a.py"))
        live.refresh(self.dir)
        data = page_data(self.dir)
        self.assertEqual(
            [(d["anchor"]["path"], d["anchor"]["start"], d["anchor"]["end"]) for d in data["discussions"]],
            [("a.py", None, None)],
        )
        # Карточка удалённого файла остаётся со своим тредом, а не отдаёт его в «Вне диффа»
        self.assertFalse(data["discussions"][0]["anchor"]["lost"])
        self.assertTrue(data["discussions"][0]["anchor"]["outdated"])

    def test_message_of_missing_snapshot_stays_in_place(self):
        self.write("a.py", self.lines("line1 FIX line3"))
        self.prepare()
        self.message("0" * 40, "a.py", 3, 3)
        self.write("a.py", self.lines("NEW line1 FIX line3"))
        live.refresh(self.dir)
        data = page_data(self.dir)
        self.assertEqual(
            [(d["anchor"]["path"], d["anchor"]["start"], d["anchor"]["end"]) for d in data["discussions"]],
            [("a.py", 3, 3)],
        )

    def test_comment_and_group_follow_renamed_new_file(self):
        body = "".join(f"new{n}\n" for n in range(1, 11))
        self.write("a.py", self.lines("line1 FIX"))
        self.write("n.py", body)
        self.prepare()
        self.annotate([{"path": "n.py", "side": "new", "line": 4, "text": "о новом файле"}], files=("a.py", "n.py"))
        os.remove(os.path.join(self.repo, "n.py"))
        self.write("m.py", "TOP\n" + body)
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        m = [f["new"] for f in data["files"]].index("m.py")
        self.assertEqual(
            [(d["anchor"]["path"], d["anchor"]["start"]) for d in data["discussions"]],
            [("m.py", 5)],
        )
        self.assertEqual([g["title"] for g in data["ann"]["groups"]], ["g"])
        self.assertIn(m, [x["file"] for x in data["ann"]["groups"][0]["files"]])

    def test_discussion_anchors_follow_edit_and_keep_ids(self):
        self.write("a.py", self.lines("line1 FIX line3 FIX2"))
        self.message(self.prepare()["head"], "a.py", 3, 3)
        self.annotate(
            [
                {"path": "a.py", "side": "new", "line": 2, "text": "о FIX"},
                {"path": "a.py", "side": "new", "line": 4, "text": "о FIX2"},
            ]
        )
        before = [d["id"] for d in page_data(self.dir)["discussions"]]
        # Строку FIX2 удалили, а выше вставили строку: FIX и сообщение едут вниз, у FIX2 строки больше нет
        self.write("a.py", self.lines("NEW line1 FIX line3"))
        self.assertTrue(live.refresh(self.dir))
        found = page_data(self.dir)["discussions"]
        self.assertEqual([d["id"] for d in found], before)
        self.assertEqual(
            [(d["anchor"]["start"], d["anchor"]["lost"], d["anchor"]["outdated"]) for d in found],
            [(3, False, False), (4, False, True), (4, False, False)],
        )

    def test_comment_of_file_deleted_after_review_stays_on_file_card(self):
        self.write("a.py", self.lines("line1 FIX"))
        self.prepare()
        self.annotate([{"path": "a.py", "side": "new", "line": 2, "text": "о FIX"}])
        os.remove(os.path.join(self.repo, "a.py"))
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        self.assertEqual([(f["old"], f["new"]) for f in data["files"]], [("a.py", None)])
        self.assertEqual(
            [
                (d["anchor"]["path"], d["anchor"]["start"], d["anchor"]["lost"], d["anchor"]["outdated"])
                for d in data["discussions"]
            ],
            [("a.py", None, False, True)],
        )
        self.assertEqual([x["file"] for x in data["ann"]["groups"][0]["files"]], [0])

    def test_waiting_page_gets_edit_after_review(self):
        self.write("a.py", self.lines("line1 FIX"))
        analyzed = self.prepare()["head"]
        server = subprocess.Popen(
            [sys.executable, "-B", SERVER, self.dir, "--no-open"],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            url = json.loads(server.stdout.readline())["url"]
            data = page_data(self.dir)
            self.write("a.py", self.lines("line1 FIX2"))
            req = urllib.request.Request(
                url + "events",
                json.dumps({"version": data["version"], "keys": [f["key"] for f in data["files"]]}).encode(),
                {"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=EVENTS_WAIT + 5) as r:
                ev = json.load(r)
        finally:
            stopped = subprocess.run(
                [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "stop", self.dir],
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

    def run_prepare(self, *args, out_dir=None):
        """Запускает --prepare с заданными аргументами и возвращает ответ команды."""
        return json.loads(
            sh(
                sys.executable,
                "-B",
                os.path.join(SCRIPTS, "agent-diff"),
                "prepare",
                *args,
                "--dir",
                out_dir or self.dir,
                cwd=self.repo,
            )
        )

    def test_target_away_from_head_stays_snapshot(self):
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
                self.assertIsNone(catalog.read_analysis(out_dir)["live"])
                self.write("a.py", self.lines(f"line1 FIX{i}"))
                self.assertFalse(live.refresh(out_dir))

    def test_targets_on_head_are_live(self):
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
                self.assertEqual(catalog.read_analysis(out_dir)["live"]["target"], target)
                self.write(
                    "a.py", self.lines("line1 FIX line3 line4 line5 line6 line7 line8 line9 line10") + f"EXTRA{i}\n"
                )
                self.assertTrue(live.refresh(out_dir))
                data = page_data(out_dir)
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
        sh("git", "commit", "-qam", "next", cwd=self.repo)
        self.assertFalse(live.refresh(self.dir))

    def test_branch_and_pr_of_current_branch_stay_live(self):
        sh("git", "checkout", "-q", "-b", "feature", cwd=self.repo)
        self.write("a.py", self.lines("line1 FIX"))
        sh("git", "commit", "-qam", "fix", cwd=self.repo)
        out = self.run_prepare("feature")
        self.assertEqual(out["mode"], "live")
        self.assertIsNotNone(catalog.read_analysis(self.dir)["live"])
        self.write("a.py", self.lines("line1 FIX2"))
        self.assertTrue(live.refresh(self.dir))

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
        self.write("a.py", self.lines("line1 FIX"))
        self.prepare()
        self.write("a.py", self.lines("line1 FIX2"))
        with mock.patch.object(os, "chdir", side_effect=AssertionError("chdir")):
            self.assertTrue(live.refresh(self.dir))

    def test_file_keys_change_only_with_file(self):
        self.write("a.py", self.lines("line1 FIX"))
        self.write("b.py", self.lines("b1"))
        self.prepare()
        before = {f["new"]: f["key"] for f in page_data(self.dir)["files"]}
        self.write("b.py", self.lines("b2"))
        live.refresh(self.dir)
        after = {f["new"]: f["key"] for f in page_data(self.dir)["files"]}
        self.assertEqual(before["a.py"], after["a.py"])
        self.assertNotEqual(before["b.py"], after["b.py"])


class LiveStableThreadsTest(unittest.TestCase):
    """Стабильное положение тредов, бейдж «устарело» и контекст в Живом разборе."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-live-stable-")
        self.env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
                "XDG_CONFIG_HOME": os.path.join(self.tmp, "config"),
            },
        )
        self.env.start()
        self.repo = os.path.join(self.tmp, "repo")
        sh("git", "init", "-q", "-b", "main", self.repo)
        self.write("a.py", "".join(f"line{n}\n" for n in range(1, 31)))
        self.write("doc.md", "# Заголовок\n\nстрока 3\nстрока 4\nстрока 5\n")
        sh("git", "add", "a.py", "doc.md", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "base", cwd=self.repo)
        self.dir = os.path.join(self.tmp, "review")

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp)

    def write(self, name, text):
        full = os.path.join(self.repo, name)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w") as f:
            f.write(text)

    def prepare(self, *args):
        sh(
            sys.executable,
            "-B",
            os.path.join(SCRIPTS, "agent-diff"),
            "prepare",
            *args,
            "--dir",
            self.dir,
            cwd=self.repo,
        )
        return catalog.read_analysis(self.dir)

    def _file(self, data, path):
        return next((f for f in data["files"] if f.get("new") == path or f.get("old") == path), None)

    def _discussions(self, data, path=None):
        items = [
            d for d in data["discussions"] if d.get("origin") in ("annotation", "agent_question", "human_question")
        ]
        if path is not None:
            items = [d for d in items if (d.get("anchor") or {}).get("path") == path]
        return items

    def _assert_only_current_snapshot_lines(self, data, path, current_lines):
        """Таблица диффа содержит только фактические строки текущего Снимка (без «призрачных» удалённых)."""
        f = self._file(data, path)
        self.assertIsNotNone(f, f"файл {path} отсутствует на странице")
        patch_text = f.get("patch") or ""
        new_lines = [
            line[1:] for line in patch_text.splitlines() if line.startswith((" ", "+")) and not line.startswith("+++")
        ]
        for line in new_lines:
            self.assertIn(line, current_lines, f"в патче {path} обнаружена строка вне текущего Снимка: {line!r}")

    def _assert_no_out_or_lost_threads(self, data):
        """Ни один Тред Живого разбора не помечен lost и не вынесен в «Вне диффа»."""
        file_paths = {p for f in data["files"] for p in (f.get("new"), f.get("old")) if p}
        for d in self._discussions(data):
            anchor = d.get("anchor") or {}
            self.assertFalse(anchor.get("lost"), f"тред #{d.get('id')} помечен lost=True")
            self.assertIn(anchor.get("path"), file_paths, f"тред #{d.get('id')} ушёл в «Вне диффа»")

    def test_changed_lines_keep_all_thread_types_actual(self):
        """Тред человека, Аннотации и вопрос агента на переписанной строке переезжают без outdated."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[4] = "edited5\n"
        lines[5] = "edited6\n"
        lines[6] = "edited7\n"
        self.write("a.py", "".join(lines))
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        apply_annotate(
            j,
            [
                {"op": "groups", "groups": [{"title": "g", "files": [{"path": "a.py", "role": "read"}]}]},
                {"op": "comment", "path": "a.py", "side": "new", "line": 5, "text": "аннотация"},
            ],
            m["files"],
            m["head"],
        )
        place = annotate.ask_anchor(m["files"], m["head"], "a.py", "new", 6)
        j.add_question("вопрос агента", place)
        j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 7,
                "end": 7,
                "code": "edited7",
                "text": "вопрос человека",
                "snapshot": m["head"],
            }
        )

        # Правка привязанных строк без reply агента
        lines[4] = "rewritten5\n"
        lines[5] = "rewritten6\n"
        lines[6] = "rewritten7\n"
        self.write("a.py", "".join(lines))
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        threads = {d["origin"]: d for d in self._discussions(data, "a.py")}

        for origin, expected_code in (
            ("annotation", "edited5"),
            ("agent_question", "edited6"),
            ("human_question", "edited7"),
        ):
            t = threads[origin]
            self.assertFalse(t["anchor"].get("outdated"), f"{origin} не должен быть outdated при правке на месте")
            self.assertIsNotNone(t["anchor"].get("start"), f"{origin} должен остаться на строке")
            self.assertIn(expected_code, t.get("code") or "", f"{origin} должен сохранить исходный код")

    def test_doc_mode_changed_line_keeps_thread_actual(self):
        """Тред на изменённой строке в Вычитке переезжает на новую строку без outdated."""
        m = self.prepare("--doc", "doc.md")
        j = catalog.load_journal(self.dir)
        apply_annotate(
            j,
            [{"op": "comment", "path": "doc.md", "side": "new", "line": 3, "text": "замечание"}],
            m["files"],
            m["head"],
        )
        self.write("doc.md", "# Заголовок\n\nпереписанная строка 3\nстрока 4\nстрока 5\n")
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        t = self._discussions(data, "doc.md")[0]
        self.assertFalse(t["anchor"].get("outdated"))
        self.assertEqual(t["anchor"].get("start"), 3)
        self.assertIn("строка 3", t.get("code") or "")

    def test_deleted_lines_keep_thread_inline_outdated_with_quote(self):
        """Тред на удалённых строках диффа остаётся на границе удаления с outdated и цитатой."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[4] = "added_a\n"
        lines[5] = "added_b\n"
        lines[6] = "kept_edit\n"
        self.write("a.py", "".join(lines))
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 5,
                "end": 6,
                "code": "added_a\nadded_b",
                "text": "удали",
                "snapshot": m["head"],
            }
        )

        # Удаляем строки 5-6, но строка рядом (kept_edit) оставляет участок в диффе
        new_lines = lines[:4] + lines[6:]
        self.write("a.py", "".join(new_lines))
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        self._assert_only_current_snapshot_lines(data, "a.py", [s.rstrip("\n") for s in new_lines])
        self._assert_no_out_or_lost_threads(data)

        t = self._discussions(data, "a.py")[0]
        self.assertTrue(t["anchor"].get("outdated"))
        self.assertIsNotNone(t["anchor"].get("start"))
        self.assertIn("added_a", t.get("code") or "")

    def test_doc_mode_deleted_lines_keep_thread_inline_outdated(self):
        """Тред на удалённой строке в Вычитке остаётся на границе удаления с outdated и цитатой."""
        m = self.prepare("--doc", "doc.md")
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "doc.md",
                "side": "new",
                "start": 4,
                "end": 4,
                "code": "строка 4",
                "text": "удали",
                "snapshot": m["head"],
            }
        )
        self.write("doc.md", "# Заголовок\n\nстрока 3\nстрока 5\n")
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        self._assert_no_out_or_lost_threads(data)
        t = self._discussions(data, "doc.md")[0]
        self.assertTrue(t["anchor"].get("outdated"))
        self.assertIsNotNone(t["anchor"].get("start"))

    def test_reverted_hunk_reveals_context_and_keeps_thread_inline(self):
        """При откате участка диффа раскрывается контекст вокруг прежнего положения Треда."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[1] = "top_edit\n"
        lines[24] = "reverted_edit\n"
        self.write("a.py", "".join(lines))
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 25,
                "end": 25,
                "code": "reverted_edit",
                "text": "откати",
                "snapshot": m["head"],
            }
        )

        # Откатываем только второй участок (строка 25), первый (строка 2) остаётся в диффе
        lines[24] = "line25\n"
        self.write("a.py", "".join(lines))
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        self._assert_only_current_snapshot_lines(data, "a.py", [s.rstrip("\n") for s in lines])
        self._assert_no_out_or_lost_threads(data)

        f = self._file(data, "a.py")
        self.assertIn(" line25", f["patch"])
        t = self._discussions(data, "a.py")[0]
        self.assertEqual(t["anchor"].get("start"), 25)
        self.assertFalse(t["anchor"].get("outdated"))

    def test_reverted_file_stays_on_page_with_context_for_threads(self):
        """Откаченный целиком файл с Тредами остаётся карточкой на странице без строк правок."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[9] = "temp_change\n"
        self.write("a.py", "".join(lines))
        self.write("other.py", "keep\n")
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 10,
                "end": 10,
                "code": "temp_change",
                "text": "не надо",
                "snapshot": m["head"],
            }
        )

        # Полный откат файла к base
        lines[9] = "line10\n"
        self.write("a.py", "".join(lines))
        live.refresh(self.dir)
        data = page_data(self.dir)
        self._assert_only_current_snapshot_lines(data, "a.py", [s.rstrip("\n") for s in lines])
        self._assert_no_out_or_lost_threads(data)

        f = self._file(data, "a.py")
        self.assertIsNotNone(f)
        self.assertEqual(f.get("add", 0), 0)
        self.assertEqual(f.get("del", 0), 0)
        self.assertIn(" line10", f["patch"])
        t = self._discussions(data, "a.py")[0]
        self.assertFalse(t["anchor"].get("outdated"))

    def test_deleted_file_with_threads_stays_on_page(self):
        """Удалённый с диска файл с Тредами остаётся карточкой на странице со своими Тредами."""
        self.write("temp.py", "alpha\nbeta\n")
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "temp.py",
                "side": "new",
                "start": 1,
                "end": 1,
                "code": "alpha",
                "text": "удали файл",
                "snapshot": m["head"],
            }
        )

        os.remove(os.path.join(self.repo, "temp.py"))
        live.refresh(self.dir)
        data = page_data(self.dir)
        self._assert_no_out_or_lost_threads(data)

        f = self._file(data, "temp.py")
        self.assertIsNotNone(f)
        t = self._discussions(data, "temp.py")[0]
        self.assertTrue(t["anchor"].get("outdated"))
        self.assertIn("alpha", t.get("code") or "")

    def test_resolved_thread_keeps_revealed_context(self):
        """Отметка Треда решённым в раскрытом контексте сохраняет контекст на странице."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[1] = "top_edit\n"
        lines[24] = "reverted_edit\n"
        self.write("a.py", "".join(lines))
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        msg = j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 25,
                "end": 25,
                "code": "reverted_edit",
                "text": "откати",
                "snapshot": m["head"],
            }
        )

        lines[24] = "line25\n"
        self.write("a.py", "".join(lines))
        self.assertTrue(live.refresh(self.dir))
        catalog.set_status(self.dir, msg["id"], "resolved")
        data = page_data(self.dir)

        f = self._file(data, "a.py")
        self.assertIn(" line25", f["patch"])
        t = self._discussions(data, "a.py")[0]
        self.assertEqual(t["status"], "resolved")

    def test_resolved_thread_keeps_reverted_file_card(self):
        """Отметка единственного Треда решённым в файле без правок оставляет карточку файла."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[9] = "temp_change\n"
        self.write("a.py", "".join(lines))
        self.write("other.py", "keep\n")
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        msg = j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 10,
                "end": 10,
                "code": "temp_change",
                "text": "не надо",
                "snapshot": m["head"],
            }
        )

        lines[9] = "line10\n"
        self.write("a.py", "".join(lines))
        live.refresh(self.dir)
        catalog.set_status(self.dir, msg["id"], "resolved")
        data = page_data(self.dir)

        f = self._file(data, "a.py")
        self.assertIsNotNone(f)
        t = self._discussions(data, "a.py")[0]
        self.assertEqual(t["status"], "resolved")

    # Старая сторона, длинный диапазон и порядок карточек

    def test_old_side_thread_stays_on_reverted_file(self):
        """Тред старой стороны откаченного файла остаётся на неизменённой строке карточки."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[9] = "temp_change\n"
        self.write("a.py", "".join(lines))
        self.write("other.py", "keep\n")
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "a.py",
                "side": "old",
                "start": 10,
                "end": 10,
                "code": "line10",
                "text": "убрали",
                "snapshot": m["head"],
            }
        )

        lines[9] = "line10\n"
        self.write("a.py", "".join(lines))
        live.refresh(self.dir)
        data = page_data(self.dir)
        self._assert_no_out_or_lost_threads(data)

        f = self._file(data, "a.py")
        self.assertIn(" line10", f["patch"])
        t = self._discussions(data, "a.py")[0]
        self.assertEqual((t["anchor"]["side"], t["anchor"]["start"]), ("old", 10))
        self.assertFalse(t["anchor"]["outdated"])

    def test_old_side_thread_line_is_revealed_by_its_new_position(self):
        """Строка старой стороны раскрывается по новому номеру, когда выше добавили строки."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[4] = "edited5\n"
        lines[24] = "temp25\n"
        self.write("a.py", "".join(lines))
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "a.py",
                "side": "old",
                "start": 25,
                "end": 25,
                "code": "line25",
                "text": "убрали",
                "snapshot": m["head"],
            }
        )

        # Правку 25 откатили, а сверху вставили две строки: старая строка 25 стала новой 27
        new_lines = ["top1\n", "top2\n"] + lines
        new_lines[26] = "line25\n"
        self.write("a.py", "".join(new_lines))
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        f = self._file(data, "a.py")
        self.assertIn(" line25", f["patch"])
        t = self._discussions(data, "a.py")[0]
        self.assertEqual((t["anchor"]["side"], t["anchor"]["start"]), ("old", 25))
        self.assertFalse(t["anchor"]["outdated"])

    def test_long_thread_reveals_its_last_line(self):
        """Многстрочный Тред стоит после последней строки диапазона: она тоже попадает в контекст."""
        lines = [f"line{n}\n" for n in range(1, 41)]
        lines[4] = "edited5\n"
        lines[24] = "edited25\n"
        self.write("a.py", "".join(lines))
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 5,
                "end": 25,
                "code": "edited5\n…\nedited25",
                "text": "длинное",
                "snapshot": m["head"],
            }
        )

        lines[24] = "line25\n"
        self.write("a.py", "".join(lines))
        self.assertTrue(live.refresh(self.dir))
        f = self._file(page_data(self.dir), "a.py")
        self.assertIn(" line25", f["patch"])

    def test_reverted_file_keeps_context_line_thread_actual(self):
        """Откат всего файла не помечает удалённым Тред на неизменённой строке вокруг правки."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[9] = "temp_change\n"
        self.write("a.py", "".join(lines))
        self.write("other.py", "keep\n")
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 11,
                "end": 11,
                "code": "line11",
                "text": "рядом",
                "snapshot": m["head"],
            }
        )

        lines[9] = "line10\n"
        self.write("a.py", "".join(lines))
        live.refresh(self.dir)
        data = page_data(self.dir)
        f = self._file(data, "a.py")
        self.assertIn(" line11", f["patch"])
        t = self._discussions(data, "a.py")[0]
        self.assertFalse(t["anchor"]["outdated"])

    def test_reverted_hunk_keeps_context_line_thread_actual(self):
        """Исчезнувший участок диффа не помечает удалённым Тред на неизменённой строке рядом."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[1] = "top_edit\n"
        lines[24] = "reverted_edit\n"
        self.write("a.py", "".join(lines))
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 24,
                "end": 24,
                "code": "line24",
                "text": "рядом",
                "snapshot": m["head"],
            }
        )

        lines[24] = "line25\n"
        self.write("a.py", "".join(lines))
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        f = self._file(data, "a.py")
        self.assertIn(" line24", f["patch"])
        t = self._discussions(data, "a.py")[0]
        self.assertFalse(t["anchor"]["outdated"])

    def test_restoring_deleted_line_clears_outdated(self):
        """Возврат удалённой строки снимает признак outdated."""
        m = self.prepare("--doc", "doc.md")
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "doc.md",
                "side": "new",
                "start": 4,
                "end": 4,
                "code": "строка 4",
                "text": "удали",
                "snapshot": m["head"],
            }
        )
        self.write("doc.md", "# Заголовок\n\nстрока 3\nстрока 5\n")
        self.assertTrue(live.refresh(self.dir))
        t = self._discussions(page_data(self.dir), "doc.md")[0]
        self.assertTrue(t["anchor"]["outdated"])

        # Возвращаем строку 4 обратно
        self.write("doc.md", "# Заголовок\n\nстрока 3\nстрока 4\nстрока 5\n")
        self.assertTrue(live.refresh(self.dir))
        t = self._discussions(page_data(self.dir), "doc.md")[0]
        self.assertFalse(t["anchor"]["outdated"])
        self.assertEqual(t["anchor"]["start"], 4)

    def test_partially_deleted_range_stays_actual(self):
        """Частичное удаление диапазона сужает якорь без outdated; полное удаление ставит outdated."""
        m = self.prepare("--doc", "doc.md")
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "doc.md",
                "side": "new",
                "start": 3,
                "end": 4,
                "code": "строка 3\nстрока 4",
                "text": "проверь",
                "snapshot": m["head"],
            }
        )
        # Удалили только строку 4 — строка 3 осталась
        self.write("doc.md", "# Заголовок\n\nстрока 3\nстрока 5\n")
        self.assertTrue(live.refresh(self.dir))
        t = self._discussions(page_data(self.dir), "doc.md")[0]
        self.assertFalse(t["anchor"]["outdated"])
        self.assertEqual((t["anchor"]["start"], t["anchor"]["end"]), (3, 3))

        # Удалили и строку 3 — весь диапазон пропал
        self.write("doc.md", "# Заголовок\n\nстрока 5\n")
        self.assertTrue(live.refresh(self.dir))
        t = self._discussions(page_data(self.dir), "doc.md")[0]
        self.assertTrue(t["anchor"]["outdated"])

    def test_reverted_file_card_keeps_its_place(self):
        """Карточка откаченного файла встаёт на место файла в порядке разбора, а не в конец страницы."""
        lines = [f"line{n}\n" for n in range(1, 31)]
        lines[9] = "temp_change\n"
        self.write("a.py", "".join(lines))
        self.write("b.py", "".join(f"old{n}\n" for n in range(1, 11)))
        self.prepare()
        j = catalog.load_journal(self.dir)
        j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 10,
                "end": 10,
                "code": "temp_change",
                "text": "не надо",
                "snapshot": catalog.read_analysis(self.dir)["head"],
            }
        )

        lines[9] = "line10\n"
        self.write("a.py", "".join(lines))
        self.write("b.py", "changed\n" + "".join(f"old{n}\n" for n in range(1, 11)))
        live.refresh(self.dir)
        data = page_data(self.dir)
        self.assertEqual([f.get("new") or f.get("old") for f in data["files"]], ["a.py", "b.py"])

    def _assert_no_empty_groups(self, groups):
        self.assertFalse(
            any(len(g.get("files") or []) == 0 for g in groups),
            "опустевшая группа с 0 файлов не должна отображаться",
        )

    def _assert_system_group_invariant(self, groups):
        forbidden = {"Читать", "Без разбора", "Без группы"}
        placeholders = [g for g in groups if g.get("placeholder")]
        self.assertLessEqual(len(placeholders), 1, "системная группа может быть не более одной")
        for g in groups:
            self.assertNotIn(g.get("title"), forbidden, "прежние системные заголовки запрещены")
        for g in placeholders:
            self.assertEqual(g.get("description", ""), "", "у системной группы нет описания")

    def _assert_reanalyzing_invariant(self, journal, expected):
        self.assertEqual(journal.is_reanalyzing(), expected, "неверный признак повторного разбора")
        reloaded = catalog.Journal(self.dir)
        self.assertEqual(reloaded.is_reanalyzing(), expected, "признак после перезагрузки журнала не совпал")

    def test_rename_during_reanalyze_carries_group_and_keeps_waiting(self):
        """Переименование Файла разбора в новом Снимке переносит сохранённую Группу чтения и не завершает ожидание."""
        body = "".join(f"line{n}\n" for n in range(1, 15))
        self.write("a.py", body + "FIX\n")
        self.write("b.py", body + "COPY\n")
        m = self.prepare()
        j = catalog.Journal(self.dir)
        apply_annotate(
            j,
            [
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "Ядро",
                            "theme": "Логика",
                            "description": "старое описание",
                            "files": [
                                {"path": "a.py", "role": "read"},
                                {"path": "b.py", "role": "same", "note": "повторяет a.py"},
                            ],
                        }
                    ],
                }
            ],
            m["files"],
            m["head"],
        )
        session = ReviewSession(self.dir, journal=j, timings=Timings())
        session.message({"kind": "reanalyze", "snapshot": m["head"]})

        os.remove(os.path.join(self.repo, "a.py"))
        self.write("a_renamed.py", body + "FIX\nMORE\n")
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir, journal=j)

        self._assert_no_empty_groups(data["ann"]["groups"])
        self._assert_system_group_invariant(data["ann"]["groups"])
        self._assert_reanalyzing_invariant(j, True)
        self.assertTrue(data.get("reanalyzing"))
        self.assertEqual([g["title"] for g in data["ann"]["groups"]], ["Ядро"])
        grp = data["ann"]["groups"][0]
        self.assertEqual(grp["theme"], "Логика")
        self.assertEqual(grp["description"], "")
        mapped = [(data["files"][x["file"]]["new"], x["role"], x["note"]) for x in grp["files"]]
        self.assertEqual(mapped, [("a_renamed.py", "read", ""), ("b.py", "same", "повторяет a.py")])

    def test_prepare_after_reanalyze_preserves_groups_delta_and_waiting(self):
        """Промежуточное обновление данных Разбора без новых Групп чтения сохраняет Группы чтения и ожидание."""
        body = "".join(f"line{n}\n" for n in range(1, 15))
        self.write("a.py", body + "FIX\n")
        self.write("b.py", body + "COPY\n")
        m1 = self.prepare()
        j = catalog.Journal(self.dir)
        apply_annotate(
            j,
            [
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "Ядро",
                            "files": [
                                {"path": "a.py", "role": "read"},
                                {"path": "b.py", "role": "differs", "note": "проверка"},
                            ],
                        }
                    ],
                }
            ],
            m1["files"],
            m1["head"],
        )
        session = ReviewSession(self.dir, journal=j, timings=Timings())
        session.message({"kind": "reanalyze", "snapshot": m1["head"]})

        os.remove(os.path.join(self.repo, "a.py"))
        self.write("a_renamed.py", body + "FIX\nAFTER_PREPARE\n")
        m2 = self.prepare()
        self.assertNotEqual(m2["head"], m1["head"])

        data = page_data(self.dir, journal=j)
        self._assert_no_empty_groups(data["ann"]["groups"])
        self._assert_system_group_invariant(data["ann"]["groups"])
        self._assert_reanalyzing_invariant(j, True)
        self.assertTrue(data.get("reanalyzing"))
        self.assertEqual([g["title"] for g in data["ann"]["groups"]], ["Ядро"])
        mapped = [(data["files"][x["file"]]["new"], x["role"], x["note"]) for x in data["ann"]["groups"][0]["files"]]
        self.assertEqual(mapped, [("a_renamed.py", "read", ""), ("b.py", "differs", "проверка")])

        # annotate без groups (только summary) тоже не завершает ожидание и сохраняет группы
        session.annotate({"ops": [{"op": "summary", "text": "промежуточное summary"}]})
        data2 = page_data(self.dir, journal=j)
        self._assert_reanalyzing_invariant(j, True)
        self.assertTrue(data2.get("reanalyzing"))
        self.assertEqual([g["title"] for g in data2["ann"]["groups"]], ["Ядро"])

    def test_reverted_file_card_does_not_shift_group_file_indices(self):
        """Карточка откаченного файла с Тредом не сдвигает индексы файлов в сохранённых Группах чтения."""
        self.write("b.py", "".join(f"old{n}\n" for n in range(1, 11)))
        sh("git", "add", "b.py", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "b", cwd=self.repo)
        base_a = "".join(f"line{n}\n" for n in range(1, 31))
        lines = base_a.splitlines(keepends=True)
        lines[9] = "temp_change\n"
        self.write("a.py", "".join(lines))
        self.write("b.py", "changed\n" + "".join(f"old{n}\n" for n in range(1, 11)))
        m = self.prepare()
        j = catalog.load_journal(self.dir)
        apply_annotate(
            j,
            [
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "G",
                            "files": [
                                {"path": "a.py", "role": "read"},
                                {"path": "b.py", "role": "read"},
                            ],
                        }
                    ],
                },
                {"op": "comment", "path": "a.py", "side": "new", "line": 10, "text": "верни строку"},
            ],
            m["files"],
            m["head"],
        )

        self.write("a.py", base_a)
        self.assertTrue(live.refresh(self.dir))
        data = page_data(self.dir)
        self.assertEqual([f.get("new") or f.get("old") for f in data["files"]], ["a.py", "b.py"])
        self.assertEqual([g["title"] for g in data["ann"]["groups"]], ["G"])
        mapped = [
            (data["files"][x["file"]]["new"] or data["files"][x["file"]]["old"], x["role"])
            for x in data["ann"]["groups"][0]["files"]
        ]
        self.assertEqual(mapped, [("a.py", "read"), ("b.py", "read")])

    def test_doc_reanalyze_refreshes_immediately_clears_threads_and_keeps_groups(self):
        """Нажатие «Заново» в Вычитке снимает свежий Снимок, очищает Треды и сохраняет Группы чтения."""
        self.write("docs/one.md", "# Первый\n\nстрока 1\n")
        self.write("docs/two.md", "# Второй\n\nстрока 2\n")
        m = self.prepare("--doc", "docs/one.md", "docs/two.md")
        j = catalog.Journal(self.dir)
        apply_annotate(
            j,
            [
                {"op": "summary", "text": "старое summary"},
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "Документация",
                            "description": "старое описание",
                            "files": [
                                {"path": "docs/one.md", "role": "read"},
                                {"path": "docs/two.md", "role": "same", "note": "аналогично"},
                            ],
                        }
                    ],
                },
                {"op": "comment", "path": "docs/one.md", "side": "new", "line": 3, "text": "старое замечание"},
            ],
            m["files"],
            m["head"],
        )
        now = [1000.0]
        session = ReviewSession(
            self.dir,
            journal=j,
            timings=Timings(refresh_every=60.0, refresh_max=60.0, refresh_scale=1.0, deliver_wait=0.0),
            clock=lambda: now[0],
        )
        # Имитируем недавний фоновый refresh — 60-секундный интервал не истёк
        session.refresh(force=True)
        self.write("docs/one.md", "# Первый\n\nстрока 1\nСвежая правка документа\n")
        # Обычный refresh интервал не обходит и свежий снимок не снимает
        session.refresh()
        self.assertIsNone(catalog.read_live(self.dir))

        session.message({"kind": "reanalyze", "snapshot": m["head"]})
        self.assertIsNotNone(catalog.read_live(self.dir))
        data = page_data(self.dir, journal=j)

        self._assert_no_empty_groups(data["ann"]["groups"])
        self._assert_system_group_invariant(data["ann"]["groups"])
        self._assert_reanalyzing_invariant(j, True)
        self.assertTrue(data.get("reanalyzing"))
        self.assertEqual(data["ann"]["summary"], "")
        self.assertEqual(data["discussions"], [])
        one = self._file(data, "docs/one.md")
        self.assertIsNotNone(one)
        self.assertIn("Свежая правка документа", "\n".join(one.get("lines") or []))
        self.assertEqual([g["title"] for g in data["ann"]["groups"]], ["Документация"])
        self.assertEqual(data["ann"]["groups"][0]["description"], "")
        mapped = [(data["files"][x["file"]]["new"], x["role"], x["note"]) for x in data["ann"]["groups"][0]["files"]]
        self.assertEqual(mapped, [("docs/one.md", "read", ""), ("docs/two.md", "same", "аналогично")])

        # Приход новых групп снимает ожидание повторного разбора и переживает перечитывание журнала
        apply_annotate(
            j,
            [
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "Новое",
                            "files": [
                                {"path": "docs/one.md", "role": "read"},
                                {"path": "docs/two.md", "role": "read"},
                            ],
                        }
                    ],
                }
            ],
            m["files"],
            m["head"],
        )
        self._assert_reanalyzing_invariant(j, False)
        data2 = page_data(self.dir, journal=catalog.Journal(self.dir))
        self.assertFalse(data2.get("reanalyzing"))
        self.assertEqual([g["title"] for g in data2["ann"]["groups"]], ["Новое"])


if __name__ == "__main__":
    unittest.main()
