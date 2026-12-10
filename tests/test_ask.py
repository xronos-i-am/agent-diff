"""Вопросы агента человеку: --ask, --withdraw, --delete, сквозной номер #N и авто-подъём сервера."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
import annotate
import catalog
import live
from page import page_data

PATCH = "@@ -1,2 +1,3 @@\n a\n-b\n+B\n+C\n"
TOOL = os.path.join(SCRIPTS, "agent-diff")


class AskCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.files = [
            {"status": "M", "old": "a.py", "new": "a.py", "category": "read", "patch": PATCH, "key": "k"},
            {
                "status": "D",
                "old": "gone.py",
                "new": None,
                "category": "read",
                "patch": "@@ -1 +0,0 @@\n-x\n",
                "key": "g",
            },
        ]
        catalog.write_analysis(self.dir, {"title": "t", "head": "h", "files": self.files}, "", "")

    def discussions(self):
        return page_data(self.dir)["discussions"]

    def anchor(self, m, *args):
        shown = live.load(self.dir, m.get("head")) or m
        return annotate.ask_anchor(shown["files"], shown["head"], *args)

    def tool(self, *args, stdin=""):
        env = {**os.environ, "AGENT_DIFF_POLL_SCALE": "0"}
        return subprocess.run(
            [sys.executable, "-B", TOOL, *args], input=stdin, capture_output=True, text=True, check=False, env=env
        )


class AskJournal(AskCase):
    def test_general_question_and_anchors(self):
        m = catalog.read_analysis(self.dir)
        j = catalog.Journal(self.dir)
        q1 = j.add_question("это намеренно?")
        self.assertEqual(q1["id"], 1)
        j.add_question("файл?", self.anchor(m, "a.py", None, None))
        j.add_question("строка?", self.anchor(m, "a.py", None, 3))
        j.add_question("старая?", self.anchor(m, "a.py", "old", 2))
        j.add_question("удалён?", self.anchor(m, "gone.py", None, 1))
        found = self.discussions()
        self.assertEqual([d["id"] for d in found], [1, 2, 3, 4, 5])
        self.assertEqual(
            [d["anchor"] for d in found],
            [
                {"path": None, "side": None, "start": None, "end": None, "lost": False, "outdated": False},
                {"path": "a.py", "side": "new", "start": None, "end": None, "lost": False, "outdated": False},
                {"path": "a.py", "side": "new", "start": 3, "end": 3, "lost": False, "outdated": False},
                {"path": "a.py", "side": "old", "start": 2, "end": 2, "lost": False, "outdated": False},
                {"path": "gone.py", "side": "old", "start": 1, "end": 1, "lost": False, "outdated": False},
            ],
        )

    def test_line_or_file_outside_diff_refused(self):
        m = catalog.read_analysis(self.dir)
        for args in (("nope.py", None, 1), ("a.py", None, 99), ("a.py", "old", 3)):
            with self.assertRaises(ValueError) as e:
                self.anchor(m, *args)
            self.assertIn("диффе показанного снимка", str(e.exception))

    def test_withdraw_resolves_and_reply_reopens(self):
        j = catalog.Journal(self.dir)
        j.add_question("раз?")
        j.withdraw_question(1)
        self.assertEqual(catalog.read_resolved(self.dir), {1: "resolved"})
        self.assertEqual(self.discussions()[0]["status"], "resolved")
        j.add_human_message({"text": "отвечу", "thread": 1})
        self.assertEqual(self.discussions()[0]["status"], "open")

    def test_unknown_question_is_refused(self):
        j = catalog.Journal(self.dir)
        j.add_question("раз?")
        with self.assertRaises(ValueError) as e:
            j.withdraw_question(5)
        self.assertIn("есть: #1", str(e.exception))
        self.assertEqual(catalog.read_resolved(self.dir), {})


class Command(AskCase):
    def setUp(self):
        super().setUp()
        self.addCleanup(lambda: self.tool("stop", self.dir))

    def test_ask_withdraw_and_delete_wake_server_and_use_numeric_ids(self):
        out = self.tool("ask", self.dir, "это", "намеренно?")
        self.assertEqual(out.returncode, 0, out.stderr)
        payload = json.loads(out.stdout)
        self.assertEqual(payload["id"], 1)
        self.assertEqual(payload["text"], "это намеренно?")
        self.assertIn("вопрос #1 записан", payload["display"])
        self.assertTrue(catalog.has_url(self.dir))

        out2 = self.tool("ask", self.dir, stdin="из stdin\n")
        self.assertEqual(out2.returncode, 0, out2.stderr)
        self.assertEqual(json.loads(out2.stdout)["id"], 2)

        w = self.tool("withdraw", self.dir, "1")
        self.assertEqual(w.returncode, 0, w.stderr)
        self.assertEqual(json.loads(w.stdout), {"question": 1, "display": "вопрос #1 снят"})
        self.assertEqual(catalog.read_resolved(self.dir), {1: "resolved"})

        d = self.tool("delete", self.dir, "2")
        self.assertEqual(d.returncode, 0, d.stderr)
        self.assertEqual(
            json.loads(d.stdout),
            {"deleted": 2, "display": "сообщение #2 помечено удалённым — тред и ответы остались на странице"},
        )
        self.assertEqual([(x["id"], x.get("deleted", False)) for x in self.discussions()], [(1, False), (2, True)])

    def test_line_outside_diff_and_bad_args(self):
        out = self.tool("ask", self.dir, "?", "--path", "a.py", "--line", "99")
        self.assertEqual(out.returncode, 4)
        self.assertIn("a.py:99 (new) нет в диффе", out.stderr)
        self.assertEqual(self.tool("ask", self.dir, stdin="").returncode, 2)
        self.assertEqual(self.tool("ask", self.dir, "?", "--line", "3").returncode, 2)
        self.assertEqual(self.tool("ask", "--path", "a.py").returncode, 2)
        self.assertEqual(self.tool("withdraw", self.dir, "q:1").returncode, 2)


class Vanished(AskCase):
    def test_question_whose_line_vanished_stays_on_file_with_outdated(self):
        m = catalog.read_analysis(self.dir)
        j = catalog.Journal(self.dir)
        j.add_question("строка?", self.anchor(m, "a.py", None, 3))
        catalog.write_analysis(
            self.dir,
            {"title": "t", "head": "h2", "live": {"root": ".", "renames": 30}, "files": self.files},
            "",
            "",
        )
        gone = mock.Mock(path=lambda p: p, locate=lambda p, n: (None, True))
        questions = [msg for msg in j.active_messages() if msg.get("origin") == "agent_question"]
        with mock.patch.object(live, "delta", return_value=gone):
            (q,) = live.carry_messages(questions, catalog.read_analysis(self.dir), None)
        self.assertEqual((q["start"], q["lost"], q["outdated"]), (None, False, True))


if __name__ == "__main__":
    unittest.main()
