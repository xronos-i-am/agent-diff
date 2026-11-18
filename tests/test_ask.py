"""Вопросы агента человеку: --ask, --withdraw, тред q:<n> и его ответы."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
import catalog
from ask import ask, withdraw
from page import page_data

PATCH = "@@ -1,2 +1,3 @@\n a\n-b\n+B\n+C\n"
TOOL = os.path.join(SCRIPTS, "agent-diff")


class AskCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        catalog.write_analysis(
            self.dir,
            {
                "title": "t",
                "head": "h",
                "files": [
                    {"status": "M", "old": "a.py", "new": "a.py", "category": "read", "patch": PATCH, "key": "k"},
                    {
                        "status": "D",
                        "old": "gone.py",
                        "new": None,
                        "category": "read",
                        "patch": "@@ -1 +0,0 @@\n-x\n",
                        "key": "g",
                    },
                ],
            },
            "",
            "",
        )

    def discussions(self):
        data, _ = page_data(self.dir)
        return data["discussions"]

    def tool(self, *args, stdin=""):
        return subprocess.run(
            [sys.executable, "-B", TOOL, *args], input=stdin, capture_output=True, text=True, check=False
        )


class Ask(AskCase):
    def test_general_question_is_agent_discussion_without_anchor(self):
        self.assertEqual(ask(self.dir, "это намеренно?"), "q:1")
        (d,) = self.discussions()
        self.assertEqual(
            d,
            {
                "id": "q:1",
                "author": "agent",
                "origin": "agent_question",
                "anchor": {"path": None, "side": None, "start": None, "end": None, "lost": False},
                "text": "это намеренно?",
                "replies": [],
                "status": "open",
            },
        )

    def test_question_to_file_and_to_line(self):
        ask(self.dir, "файл?", "a.py")
        ask(self.dir, "строка?", "a.py", None, 3)
        ask(self.dir, "старая?", "a.py", "old", 2)
        anchors = [d["anchor"] for d in self.discussions()]
        self.assertEqual(
            anchors,
            [
                {"path": "a.py", "side": "new", "start": None, "end": None, "lost": False},
                {"path": "a.py", "side": "new", "start": 3, "end": 3, "lost": False},
                {"path": "a.py", "side": "old", "start": 2, "end": 2, "lost": False},
            ],
        )

    def test_deleted_file_defaults_to_old_side(self):
        ask(self.dir, "зачем удалён?", "gone.py", None, 1)
        (d,) = self.discussions()
        self.assertEqual((d["anchor"]["path"], d["anchor"]["side"], d["anchor"]["start"]), ("gone.py", "old", 1))

    def test_line_or_file_outside_diff_writes_nothing(self):
        for args in (("nope.py", None, 1), ("a.py", None, 99), ("a.py", "old", 3)):
            with self.assertRaises(ValueError) as e:
                ask(self.dir, "?", *args)
            self.assertIn("диффе показанного снимка", str(e.exception))
        self.assertEqual(catalog.read_questions(self.dir), [])

    def test_numbers_are_not_reused_and_answer_stays_in_thread(self):
        ask(self.dir, "раз?")
        ask(self.dir, "два?")
        catalog.add_message(self.dir, {"text": "ответ на второй", "thread": "q:2"})
        catalog.add_reply(self.dir, 1, "понял")
        first, second = self.discussions()
        self.assertEqual(first["replies"], [])
        self.assertEqual(
            second["replies"],
            [{"author": "human", "text": "ответ на второй", "message": 1}, {"author": "agent", "text": "понял"}],
        )

    def test_human_reply_is_not_a_discussion_of_its_own(self):
        ask(self.dir, "раз?")
        catalog.add_message(self.dir, {"text": "да", "thread": "q:1"})
        self.assertEqual([d["id"] for d in self.discussions()], ["q:1"])

    def test_question_without_analysis_is_refused(self):
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty)
        with self.assertRaises(ValueError):
            ask(empty, "?")
        self.assertFalse(os.path.exists(catalog.questions_file(empty)))

    def test_question_written_without_server_is_on_page_and_changes_version(self):
        before = catalog.data_version(self.dir)
        ask(self.dir, "раз?")
        self.assertNotEqual(catalog.data_version(self.dir), before)


class Withdraw(AskCase):
    def test_withdraw_resolves_question_and_reply_reopens_it(self):
        ask(self.dir, "раз?")
        withdraw(self.dir, "q:1")
        self.assertEqual(catalog.read_resolved(self.dir), {"q:1": "resolved"})
        self.assertEqual(self.discussions()[0]["status"], "resolved")
        catalog.add_message(self.dir, {"text": "всё-таки отвечу", "thread": "q:1"})
        self.assertEqual(self.discussions()[0]["status"], "open")

    def test_unknown_question_is_refused(self):
        ask(self.dir, "раз?")
        with self.assertRaises(ValueError) as e:
            withdraw(self.dir, "q:5")
        self.assertIn("есть: q:1", str(e.exception))
        self.assertEqual(catalog.read_resolved(self.dir), {})


class Command(AskCase):
    def test_ask_prints_json_with_display(self):
        out = self.tool("--ask", self.dir, "это", "намеренно?")
        self.assertEqual(out.returncode, 0, out.stderr)
        payload = json.loads(out.stdout)
        self.assertEqual(payload["id"], "q:1")
        self.assertEqual(payload["text"], "это намеренно?")
        self.assertIn("вопрос q:1 записан", payload["display"])

    def test_text_from_argument_and_stdin(self):
        out = self.tool("--ask", self.dir, "это", "намеренно?")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertIn("вопрос q:1 записан", out.stdout)
        self.assertEqual(self.tool("--ask", self.dir, stdin="из stdin\n").returncode, 0)
        self.assertEqual([q["text"] for q in catalog.read_questions(self.dir)], ["это намеренно?", "из stdin"])

    def test_line_outside_diff_exits_with_diagnostic_and_writes_nothing(self):
        out = self.tool("--ask", self.dir, "?", "--path", "a.py", "--line", "99")
        self.assertEqual(out.returncode, 4)
        self.assertTrue(out.stderr.startswith("agent-diff: a.py:99 (new) нет в диффе"), out.stderr)
        self.assertEqual(catalog.read_questions(self.dir), [])

    def test_empty_text_and_stray_anchor_options_are_usage_errors(self):
        self.assertEqual(self.tool("--ask", self.dir, stdin="").returncode, 2)
        self.assertEqual(self.tool("--ask", self.dir, "?", "--line", "3").returncode, 2)
        self.assertEqual(self.tool("--path", "a.py").returncode, 2)

    def test_withdraw_command(self):
        self.tool("--ask", self.dir, "?")
        out = self.tool("--withdraw", self.dir, "q:1")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), {"question": "q:1", "display": "вопрос q:1 снят"})
        self.assertEqual(self.tool("--withdraw", self.dir, "q:2").returncode, 4)
        self.assertEqual(catalog.read_resolved(self.dir), {"q:1": "resolved"})


if __name__ == "__main__":
    unittest.main()


class Lost(AskCase):
    def test_question_whose_line_vanished_after_live_edit_is_lost(self):
        from unittest import mock

        import live

        ask(self.dir, "строка?", "a.py", None, 3)
        catalog.write_analysis(
            self.dir,
            {
                "title": "t",
                "head": "h",
                "live": {"root": ".", "renames": 30},
                "files": catalog.read_analysis(self.dir)["files"],
            },
            "",
            "",
        )
        # Дельта: путь тот же, строки 3 в новом снимке нет
        gone = mock.Mock(path=lambda p: p, line=lambda p, n: None)
        questions = [{**q, "snapshot": "s"} for q in catalog.read_questions(self.dir)]
        with mock.patch.object(live, "delta", return_value=gone):
            (q,) = live.carry_messages(questions, catalog.read_analysis(self.dir), None)
        self.assertEqual((q["start"], q["lost"]), (None, True))
