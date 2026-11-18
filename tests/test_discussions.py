"""Треды: комментарии агента и сообщения человека в одной структуре данных страницы."""

import json
import os
import shutil
import sys
import tempfile
import unittest

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts"))
import catalog
from page import page_data

PATCH = "@@ -1,2 +1,3 @@\n a\n-b\n+B\n+C\n"


class Discussions(unittest.TestCase):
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

    def annotate(self, comments, summary=""):
        with open(catalog.annotations_file(self.dir), "w") as f:
            json.dump(
                {
                    "summary": summary,
                    "groups": [
                        {"title": "g", "files": [{"path": "a.py", "role": "read"}, {"path": "gone.py", "role": "read"}]}
                    ],
                    "comments": comments,
                },
                f,
            )

    def annotate_groups(self, groups, comments=(), summary=""):
        with open(catalog.annotations_file(self.dir), "w") as f:
            json.dump({"summary": summary, "groups": groups, "comments": list(comments)}, f)

    def write_jsonl(self, name, records):
        with open(os.path.join(self.dir, name), "w") as f:
            f.writelines(json.dumps(r) + "\n" for r in records)

    def discussions(self):
        data, warnings = page_data(self.dir)
        return data["discussions"], warnings

    def test_agent_comment_and_human_thread_share_one_shape(self):
        self.annotate([{"id": "default", "path": "a.py", "side": "new", "line": 2, "text": "сменилось значение"}])
        self.write_jsonl(
            "feedback.jsonl",
            [
                {"id": 1, "path": "a.py", "side": "new", "start": 2, "end": 3, "code": "B\nC", "text": "зачем?"},
                {"id": 2, "path": "a.py", "side": "new", "start": 2, "end": 3, "text": "а тесты?", "thread": 1},
            ],
        )
        self.write_jsonl("replies.jsonl", [{"id": 1, "text": "по задаче"}, {"id": 2, "text": "есть"}])
        found, warnings = self.discussions()
        self.assertEqual(warnings, [])
        self.assertEqual(
            found,
            [
                {
                    "id": "a:default",
                    "author": "agent",
                    "origin": "annotation",
                    "anchor": {"path": "a.py", "side": "new", "start": 2, "end": 2, "lost": False},
                    "text": "сменилось значение",
                    "replies": [],
                    "status": "open",
                },
                {
                    "id": "h:1",
                    "author": "human",
                    "origin": "human_question",
                    "anchor": {"path": "a.py", "side": "new", "start": 2, "end": 3, "lost": False},
                    "text": "зачем?",
                    "code": "B\nC",
                    "replies": [
                        {"author": "agent", "text": "по задаче"},
                        {"author": "human", "text": "а тесты?", "message": 2},
                        {"author": "agent", "text": "есть"},
                    ],
                    "status": "open",
                },
            ],
        )

    def test_status_comes_from_resolved_json_by_id(self):
        self.annotate([{"id": "x", "path": "a.py", "side": "new", "line": 2, "text": "о B"}])
        self.write_jsonl(
            "feedback.jsonl", [{"id": 1, "path": "a.py", "side": "new", "start": 2, "end": 2, "text": "q"}]
        )
        catalog.set_status(self.dir, "a:x", "resolved")
        self.assertEqual(
            [(d["id"], d["status"]) for d in self.discussions()[0]], [("a:x", "resolved"), ("h:1", "open")]
        )
        catalog.set_status(self.dir, "h:1", "resolved")
        self.assertEqual([d["status"] for d in self.discussions()[0]], ["resolved", "resolved"])

    def test_status_follows_id_through_new_line_lost_line_and_gone_comment(self):
        catalog.set_status(self.dir, "a:x", "resolved")
        self.annotate([{"id": "x", "path": "a.py", "side": "new", "line": 3, "text": "раз"}])
        self.assertEqual(self.discussions()[0][0]["status"], "resolved")
        self.annotate([{"id": "x", "path": "a.py", "side": "new", "line": 99, "text": "раз"}])
        (lost,), _ = self.discussions()
        self.assertEqual((lost["anchor"]["lost"], lost["status"]), (True, "resolved"))
        # Комментарий пропал из аннотации и вернулся с тем же id: он снова решён
        self.annotate([])
        self.assertEqual(self.discussions()[0], [])
        self.annotate([{"id": "x", "path": "a.py", "side": "new", "line": 2, "text": "раз"}])
        self.assertEqual(self.discussions()[0][0]["status"], "resolved")

    def test_comment_without_id_gets_key_from_its_record_without_warnings(self):
        old = {"path": "a.py", "side": "new", "line": 2, "text": "сменилось значение"}
        self.annotate([old])
        (first,), warnings = self.discussions()
        self.assertEqual(warnings, [])
        self.assertRegex(first["id"], r"^a:~[0-9a-f]{12}$")
        self.assertEqual(self.discussions()[0][0]["id"], first["id"])
        self.annotate([{**old, "text": "другой текст"}])
        self.assertNotEqual(self.discussions()[0][0]["id"], first["id"])

    def test_explicit_id_survives_new_text_and_line(self):
        self.annotate([{"id": "x", "path": "a.py", "side": "new", "line": 2, "text": "раз"}])
        self.annotate([{"id": "x", "path": "a.py", "side": "new", "line": 3, "text": "два"}])
        (d,), _ = self.discussions()
        self.assertEqual((d["id"], d["anchor"]["start"], d["text"]), ("a:x", 3, "два"))

    def test_comment_whose_line_left_diff_anchors_to_file_and_is_lost(self):
        self.annotate([{"id": "x", "path": "a.py", "side": "new", "line": 9, "text": "?"}])
        (d,), warnings = self.discussions()
        self.assertEqual(len(warnings), 1)
        self.assertEqual(d["anchor"], {"path": "a.py", "side": "new", "start": None, "end": None, "lost": True})

    def test_file_level_comment_is_not_lost(self):
        self.annotate([{"id": "x", "path": "a.py", "side": "new", "line": None, "text": "о файле"}])
        (d,), _ = self.discussions()
        self.assertEqual(d["anchor"], {"path": "a.py", "side": "new", "start": None, "end": None, "lost": False})

    def test_deleted_file_is_anchored_by_old_path_on_old_side(self):
        self.annotate([{"id": "x", "path": "gone.py", "side": "old", "line": 1, "text": "удалён"}])
        self.write_jsonl(
            "feedback.jsonl", [{"id": 1, "path": "gone.py", "side": "old", "start": 1, "end": 1, "text": "куда делся?"}]
        )
        found, _ = self.discussions()
        self.assertEqual(
            [d["anchor"] for d in found], [{"path": "gone.py", "side": "old", "start": 1, "end": 1, "lost": False}] * 2
        )

    def test_question_without_file_and_reanalysis_request(self):
        self.write_jsonl("feedback.jsonl", [{"id": 1, "kind": "reanalyze"}, {"id": 2, "text": "почему без миграции?"}])
        (d,), _ = self.discussions()
        self.assertEqual(
            (d["id"], d["anchor"]), ("h:2", {"path": None, "side": None, "start": None, "end": None, "lost": False})
        )

    def test_feedback_without_file_becomes_general_discussion_with_kind(self):
        self.write_jsonl(
            "feedback.jsonl",
            [
                {"id": 1, "kind": "feedback", "text": "кнопка не работает"},
                {"id": 2, "text": "вот подробности", "thread": 1},
            ],
        )
        (d,), warnings = self.discussions()
        self.assertEqual(warnings, [])
        self.assertEqual(
            (d["id"], d["kind"], d["origin"], d["anchor"], d["text"]),
            (
                "h:1",
                "feedback",
                "human_question",
                {"path": None, "side": None, "start": None, "end": None, "lost": False},
                "кнопка не работает",
            ),
        )
        self.assertEqual(d["replies"], [{"author": "human", "text": "вот подробности", "message": 2}])

    def test_human_reply_to_agent_comment_joins_its_discussion(self):
        self.annotate([{"id": "x", "path": "a.py", "side": "new", "line": 2, "text": "о B"}])
        self.write_jsonl("feedback.jsonl", [{"id": 1, "text": "почему?", "thread": "a:x"}])
        self.write_jsonl("replies.jsonl", [{"id": 1, "text": "по задаче"}])
        (d,), _ = self.discussions()
        self.assertEqual(
            d["replies"],
            [{"author": "human", "text": "почему?", "message": 1}, {"author": "agent", "text": "по задаче"}],
        )

    def test_identical_old_comments_get_distinct_ids_without_warnings(self):
        same = {"path": "a.py", "side": "new", "line": 2, "text": "то же"}
        self.annotate([same, same])
        found, warnings = self.discussions()
        self.assertEqual(warnings, [])
        self.assertEqual(found[1]["id"], found[0]["id"] + "-2")

    def test_duplicate_or_non_string_id_is_reported(self):
        self.annotate(
            [
                {"id": "x", "path": "a.py", "side": "new", "line": 2, "text": "1"},
                {"id": "x", "path": "a.py", "side": "new", "line": 3, "text": "2"},
            ]
        )
        self.assertIn("два комментария с id x", " ".join(self.discussions()[1]))
        for bad in (5, "", "~abc"):
            self.annotate([{"id": bad, "path": "a.py", "side": "new", "line": 2, "text": "1"}])
            with self.assertRaises(ValueError):
                page_data(self.dir)

    def test_nonempty_summary_becomes_first_discussion_and_empty_does_not(self):
        self.annotate(
            [{"id": "x", "path": "a.py", "side": "new", "line": 2, "text": "комментарий"}],
            summary="суть разбора",
        )
        self.write_jsonl("feedback.jsonl", [{"id": 1, "text": "вопрос"}])
        found, warnings = self.discussions()
        self.assertEqual(warnings, [])
        self.assertEqual([d["id"] for d in found], ["a:summary", "a:x", "h:1"])
        self.assertEqual(
            found[0],
            {
                "id": "a:summary",
                "author": "agent",
                "origin": "annotation",
                "anchor": {"path": None, "side": None, "start": None, "end": None, "lost": False},
                "text": "суть разбора",
                "replies": [],
                "status": "open",
            },
        )
        self.annotate([{"id": "x", "path": "a.py", "side": "new", "line": 2, "text": "комментарий"}], summary="")
        found, _ = self.discussions()
        self.assertEqual([d["id"] for d in found], ["a:x", "h:1"])

    def test_group_description_is_discussion_of_its_group(self):
        self.annotate_groups(
            [
                {"id": "cli", "title": "CLI", "description": "Новый флаг.", "files": [{"path": "a.py"}]},
                {"id": "docs", "title": "Документы", "files": [{"path": "gone.py"}]},
            ]
        )
        found, warnings = self.discussions()
        self.assertEqual(warnings, [])
        self.assertEqual(
            found,
            [
                {
                    "id": "g:cli",
                    "author": "agent",
                    "origin": "annotation_group",
                    "group": 0,
                    "anchor": {"path": None, "side": None, "start": None, "end": None, "lost": False},
                    "text": "Новый флаг.",
                    "replies": [],
                    "status": "open",
                }
            ],
        )

    def test_group_without_id_holds_discussion_by_title_hash_and_without_description_has_none(self):
        self.annotate_groups([{"title": "CLI", "description": "раз", "files": []}])
        (first,), _ = self.discussions()
        self.assertRegex(first["id"], r"^g:~[0-9a-f]{12}$")
        self.annotate_groups([{"title": "CLI", "description": "два", "files": []}])
        self.assertEqual(self.discussions()[0][0]["id"], first["id"])
        self.annotate_groups([{"title": "Другая", "description": "два", "files": []}])
        self.assertNotEqual(self.discussions()[0][0]["id"], first["id"])

        self.annotate_groups([{"id": "cli", "title": "CLI", "files": []}])
        self.assertEqual(self.discussions()[0], [])

    def test_group_status_and_replies_hold_by_group_id(self):
        self.annotate_groups([{"id": "cli", "title": "CLI", "description": "флаг", "files": []}])
        self.write_jsonl("feedback.jsonl", [{"id": 1, "text": "почему?", "thread": "g:cli"}])
        self.write_jsonl("replies.jsonl", [{"id": 1, "text": "так надо"}])
        catalog.set_status(self.dir, "g:cli", "resolved")
        (d,), _ = self.discussions()
        self.assertEqual(d["status"], "resolved")
        self.assertEqual(
            d["replies"],
            [{"author": "human", "text": "почему?", "message": 1}, {"author": "agent", "text": "так надо"}],
        )

    def test_synthetic_group_is_not_a_discussion(self):
        # gone.py не попал в группу: страница добавит синтетическую «Без группы» с описанием, но треда у неё нет
        self.annotate_groups([{"id": "cli", "title": "CLI", "description": "флаг", "files": [{"path": "a.py"}]}])
        self.assertEqual([d["id"] for d in self.discussions()[0]], ["g:cli"])

    def test_summary_keeps_thread_and_status_when_text_changes(self):
        self.annotate([], summary="первый вариант")
        self.write_jsonl("feedback.jsonl", [{"id": 1, "text": "поясни", "thread": "a:summary"}])
        self.write_jsonl("replies.jsonl", [{"id": 1, "text": "вот так"}])
        catalog.set_status(self.dir, "a:summary", "resolved")
        self.annotate([], summary="обновлённый вариант")
        (d,), warnings = self.discussions()
        self.assertEqual(warnings, [])
        self.assertEqual(d["id"], "a:summary")
        self.assertEqual(d["text"], "обновлённый вариант")
        self.assertEqual(d["status"], "resolved")
        self.assertEqual(
            d["replies"],
            [{"author": "human", "text": "поясни", "message": 1}, {"author": "agent", "text": "вот так"}],
        )


if __name__ == "__main__":
    unittest.main()
