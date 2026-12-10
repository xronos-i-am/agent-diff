"""Треды: комментарии агента, описания групп, summary, вопросы и сообщения человека со сквозной нумерацией."""

import base64
import os
import shutil
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts"))
import annotate
import catalog
import discussions
from page import page_data


def apply_annotate(journal, ops, files, head):
    return journal.transact(lambda current: annotate.plan(current, ops, files, head))


PATCH = "@@ -1,2 +1,3 @@\n a\n-b\n+B\n+C\n"
# 1×1 PNG: сигнатура и структура настоящие, проверка вложений идёт по ним
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGP4DwQACfsD/fteaysAAAAASUVORK5CYII=")
IMAGE = {"url": f"data:image/png;base64,{base64.b64encode(PNG).decode()}", "mime": "image/png", "name": "shot.png"}


class Discussions(unittest.TestCase):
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
        self.j = catalog.Journal(self.dir)

    def discussions(self):
        return page_data(self.dir)["discussions"]

    def test_agent_comment_and_human_thread_share_one_shape_with_numeric_ids(self):
        apply_annotate(
            self.j,
            [
                {
                    "op": "groups",
                    "groups": [{"title": "g", "files": [{"path": "a.py"}, {"path": "gone.py"}]}],
                },
                {"op": "comment", "path": "a.py", "side": "new", "line": 2, "text": "сменилось значение"},
            ],
            self.files,
            "h",
        )
        self.j.add_human_message(
            {"path": "a.py", "side": "new", "start": 2, "end": 3, "code": "B\nC", "text": "зачем?"}
        )
        self.j.add_reply(2, "по задаче")
        self.j.add_human_message({"path": "a.py", "side": "new", "start": 2, "end": 3, "text": "а тесты?", "thread": 2})
        self.j.add_reply(4, "есть")

        found = self.discussions()
        self.assertEqual(
            found,
            [
                {
                    "id": 1,
                    "author": "agent",
                    "origin": "annotation",
                    "anchor": {"path": "a.py", "side": "new", "start": 2, "end": 2, "lost": False, "outdated": False},
                    "text": "сменилось значение",
                    "replies": [],
                    "status": "open",
                },
                {
                    "id": 2,
                    "author": "human",
                    "origin": "human_question",
                    "anchor": {"path": "a.py", "side": "new", "start": 2, "end": 3, "lost": False, "outdated": False},
                    "text": "зачем?",
                    "code": "B\nC",
                    "replies": [
                        {"id": 3, "author": "agent", "text": "по задаче", "reply_to": 2},
                        {"id": 4, "author": "human", "text": "а тесты?"},
                        {"id": 5, "author": "agent", "text": "есть", "reply_to": 4},
                    ],
                    "status": "open",
                },
            ],
        )

    def test_human_fragment_keeps_char_range_and_text(self):
        self.j.add_human_message(
            {
                "path": "a.py",
                "side": "new",
                "start": 2,
                "end": 2,
                "start_col": 2,
                "end_col": 3,
                "code": "B",
                "fragment": "B",
                "text": "почему?",
            }
        )
        found = self.discussions()
        self.assertEqual([found[0]["start_col"], found[0]["end_col"], found[0]["fragment"]], [2, 3, "B"])

    def test_reply_has_no_fragment_of_its_own(self):
        fragment = {"path": "a.py", "side": "new", "start": 2, "end": 2, "start_col": 2, "end_col": 3, "fragment": "B"}
        self.j.add_human_message({**fragment, "text": "почему?"})
        self.j.add_human_message({**fragment, "text": "а тесты?", "thread": 1})
        reply = catalog.load_journal(self.dir).message(2)
        self.assertNotIn("fragment", reply)
        self.assertNotIn("start_col", reply)
        self.assertNotIn("end_col", reply)

    def test_status_comes_from_resolved_json_by_numeric_id(self):
        apply_annotate(
            self.j, [{"op": "comment", "path": "a.py", "side": "new", "line": 2, "text": "о B"}], self.files, "h"
        )
        self.j.add_human_message({"path": "a.py", "side": "new", "start": 2, "end": 2, "text": "q"})
        catalog.set_status(self.dir, 1, "resolved")
        self.assertEqual([(d["id"], d["status"]) for d in self.discussions()], [(1, "resolved"), (2, "open")])
        catalog.set_status(self.dir, 2, "resolved")
        self.assertEqual([d["status"] for d in self.discussions()], ["resolved", "resolved"])

    def test_file_level_comment_and_deleted_file_old_side(self):
        apply_annotate(
            self.j,
            [
                {"op": "comment", "path": "a.py", "side": "new", "line": None, "text": "о файле"},
                {"op": "comment", "path": "gone.py", "side": "old", "line": 1, "text": "удалён"},
            ],
            self.files,
            "h",
        )
        found = self.discussions()
        self.assertEqual(
            found[0]["anchor"],
            {"path": "a.py", "side": "new", "start": None, "end": None, "lost": False, "outdated": False},
        )
        self.assertEqual(
            found[1]["anchor"],
            {"path": "gone.py", "side": "old", "start": 1, "end": 1, "lost": False, "outdated": False},
        )

    def test_reanalyze_is_not_a_discussion_and_feedback_keeps_kind(self):
        self.j.add_human_message({"kind": "reanalyze"})
        self.j.add_human_message({"kind": "feedback", "text": "кнопка не работает"})
        self.j.add_human_message({"text": "подробности", "thread": 2})
        (d,) = self.discussions()
        self.assertEqual((d["id"], d["kind"], d["text"]), (2, "feedback", "кнопка не работает"))
        self.assertEqual(d["replies"], [{"id": 3, "author": "human", "text": "подробности"}])

    def test_summary_and_group_description_threads_and_replacement(self):
        apply_annotate(
            self.j,
            [
                {"op": "summary", "text": "суть разбора"},
                {
                    "op": "groups",
                    "groups": [
                        {"title": "CLI", "description": "Новый флаг.", "files": [{"path": "a.py"}]},
                        {"title": "Документы", "files": [{"path": "gone.py"}]},
                    ],
                },
            ],
            self.files,
            "h",
        )
        found = self.discussions()
        self.assertEqual([(d["id"], d["origin"]) for d in found], [(1, "annotation_summary"), (2, "annotation_group")])
        self.assertEqual(found[1]["group"], 0)

        # Ответ человека на summary #1; затем замена summary создаёт #4, а #1 остаётся серым следом с ответом
        self.j.add_human_message({"text": "поясни", "thread": 1})
        apply_annotate(self.j, [{"op": "summary", "text": "новое summary"}], self.files, "h")
        found = self.discussions()
        self.assertEqual(
            [(d["id"], d["origin"], d["text"], d.get("deleted", False)) for d in found],
            [
                (1, "annotation_summary", "суть разбора", True),
                (2, "annotation_group", "Новый флаг.", False),
                (4, "annotation_summary", "новое summary", False),
            ],
        )
        self.assertEqual(found[0]["replies"], [{"id": 3, "author": "human", "text": "поясни"}])
        self.assertEqual(found[2]["replies"], [])

    def test_images_are_thread_urls_and_survive_in_replies(self):
        root = self.j.add_human_message({"path": "a.py", "side": "new", "start": 2, "end": 2, "images": [IMAGE]})
        self.j.add_human_message({"thread": root["id"], "images": [{**IMAGE, "name": "второй.png"}]})
        (thread,) = self.discussions()
        stored = thread["images"][0]
        self.assertEqual(set(stored), {"url", "mime", "name"})
        self.assertRegex(stored["url"], r"^images/[0-9a-f]{16}\.png$")
        self.assertEqual(stored["name"], "shot.png")
        self.assertEqual(thread["replies"][0]["images"][0]["name"], "второй.png")
        # Адрес — относительный: страница отдаёт файл сама, байтов в данных нет
        self.assertNotIn("base64", str(thread))

    def test_agent_can_reply_to_own_comment_and_delete_keeps_thread(self):
        apply_annotate(
            self.j, [{"op": "comment", "path": "a.py", "side": "new", "line": 2, "text": "первый"}], self.files, "h"
        )
        self.j.add_reply(1, "добавление агента")
        self.j.add_human_message({"text": "вопрос", "thread": 1})
        (d,) = self.discussions()
        self.assertEqual(
            d["replies"],
            [
                {"id": 2, "author": "agent", "text": "добавление агента", "reply_to": 1},
                {"id": 3, "author": "human", "text": "вопрос"},
            ],
        )
        self.j.delete_message(1)
        (d,) = self.discussions()
        self.assertEqual((d["id"], d["deleted"], d["text"]), (1, True, "первый"))
        self.assertEqual(
            d["replies"],
            [
                {"id": 2, "author": "agent", "text": "добавление агента", "reply_to": 1},
                {"id": 3, "author": "human", "text": "вопрос"},
            ],
        )

    def test_external_thread_has_pr_branch_and_local_discussion_with_independent_status(self):
        thread = {
            "external_id": "gh:PRRT_1",
            "source": "github",
            "url": "https://github.com/o/r/pull/1#c1",
            "path": "a.py",
            "side": "new",
            "line": 2,
            "outdated": False,
            "resolved_externally": True,
            "messages": [
                {
                    "id": "c1",
                    "author": "dev",
                    "body": "так и надо?",
                    "created_at": "2026-01-02T03:04:05Z",
                    "url": "u",
                }
            ],
        }
        catalog.write_threads(self.dir, [thread])
        root = self.j.add_human_message({"text": "обсудим", "external_id": "gh:PRRT_1"})
        self.assertEqual(root["external_id"], "gh:PRRT_1")
        self.j.add_reply(root["id"], "обсудили")
        catalog.set_status(self.dir, "gh:PRRT_1", "resolved")

        (found,) = self.discussions()
        self.assertEqual(found["id"], "gh:PRRT_1")
        self.assertEqual(found["origin"], "external")
        self.assertEqual(found["status"], "resolved")
        self.assertEqual(found["local_id"], root["id"])
        self.assertEqual(found["text"], "обсудим")
        self.assertEqual([r["text"] for r in found["replies"]], ["обсудили"])
        self.assertEqual(
            found["anchor"], {"path": "a.py", "side": "new", "start": 2, "end": 2, "lost": False, "outdated": False}
        )
        self.assertEqual(found["external"]["messages"][0]["body"], "так и надо?")
        self.assertTrue(found["external"]["resolved_externally"])
        # Внешний корень не превращается во второй локальный тред «Общих»
        self.assertEqual(len(self.discussions()), 1)


class ThreadKeys(unittest.TestCase):
    """Единая проверка внешнего id треда: её зовут каталог, сессия и обсуждения PR/MR."""

    def test_external_id_needs_gh_or_gl_prefix_with_payload(self):
        self.assertTrue(discussions.is_external_id("gh:PRRT_1"))
        self.assertTrue(discussions.is_external_id("gl:disc1"))
        for bad in ("gh:", "gl:", "gh", "x:1", 1, None, ""):
            self.assertFalse(discussions.is_external_id(bad), bad)

    def test_parse_thread_key_accepts_integer_and_external_id_only(self):
        self.assertEqual(discussions.parse_thread_key(3), 3)
        self.assertEqual(discussions.parse_thread_key("gh:1"), "gh:1")
        for bad in (0, -1, True, "gh:", "просто строка", None):
            with self.assertRaises(ValueError):
                discussions.parse_thread_key(bad)


if __name__ == "__main__":
    unittest.main()
