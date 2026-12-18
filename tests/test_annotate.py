"""Аннотации и якоря без диска: разбор stdin, проверка пачки и привязка групп к файлам."""

import copy
import os
import sys
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts"))
import annotate
import delta
import onto

PATCH = "@@ -1,2 +1,3 @@\n a\n-b\n+B\n+C\n"
FILES = [
    {"status": "M", "old": "a.py", "new": "a.py", "category": "read", "patch": PATCH, "key": "k1"},
    {
        "status": "D",
        "old": "gone.py",
        "new": None,
        "category": "read",
        "patch": "@@ -1 +0,0 @@\n-x\n",
        "key": "k2",
    },
    {"status": "A", "old": None, "new": "new.py", "category": "same", "patch": "@@ -0,0 +1 @@\n+y\n", "key": "k3"},
]


class FakeJournal:
    """Журнал в памяти: только чтение состояния, как его видит plan. Запись — через transact."""

    def __init__(self, messages=None, groups=None):
        self._messages = {}
        for m in messages or []:
            self._messages[m["id"]] = {
                **m,
                "deleted": m.get("deleted", False),
                "hidden": m.get("hidden", False),
                "canceled": m.get("canceled", False),
            }
        self._groups = copy.deepcopy(groups)
        self.next_id = max(self._messages, default=0) + 1
        self.events = []

    def message(self, message_id):
        return self._messages.get(message_id)

    def is_deleted(self, message_id):
        msg = self._messages.get(message_id)
        if msg is None or msg.get("deleted") or msg.get("hidden") or msg.get("canceled"):
            return True
        thread = msg.get("thread")
        if thread is None:
            return False
        root = self._messages.get(thread)
        return root is None or root.get("hidden") or root.get("canceled")

    def snapshot_messages(self):
        return {mid: dict(msg) for mid, msg in self._messages.items()}

    def active_summary(self):
        found = [
            m
            for m in self._messages.values()
            if m.get("origin") == "annotation_summary" and not self.is_deleted(m["id"])
        ]
        return max(found, key=lambda m: m["id"], default=None)

    def active_group_desc_ids(self):
        if not self._groups:
            return set()
        return {
            g["description_id"]
            for g in self._groups
            if g.get("description_id") is not None and not self.is_deleted(g["description_id"])
        }

    def current_groups(self):
        return copy.deepcopy(self._groups)

    def transact(self, plan_fn):
        events, result = plan_fn(self)
        self.events.extend(events)
        for ev in events:
            if ev["type"] == "message":
                self._messages[ev["id"]] = {
                    **{k: v for k, v in ev.items() if k != "type"},
                    "deleted": False,
                    "hidden": False,
                    "canceled": False,
                }
            elif ev["type"] == "delete":
                self._messages[ev["id"]]["deleted"] = True
            elif ev["type"] == "groups":
                self._groups = copy.deepcopy(ev["groups"])
        return result


class ParseStdin(unittest.TestCase):
    def test_json_array_jsonl_and_single_object_are_accepted(self):
        self.assertEqual(
            annotate.parse_annotate_stdin('[{"op": "summary", "text": "t"}]'), [{"op": "summary", "text": "t"}]
        )
        self.assertEqual(
            annotate.parse_annotate_stdin('{"op": "summary", "text": "t"}\n\n{"op": "delete", "id": 1}'),
            [{"op": "summary", "text": "t"}, {"op": "delete", "id": 1}],
        )
        self.assertEqual(
            annotate.parse_annotate_stdin('{\n  "op": "summary",\n  "text": "t"\n}'),
            [{"op": "summary", "text": "t"}],
        )

    def test_empty_and_broken_stdin_are_annotate_errors(self):
        for raw, problem in (("", "нет операций"), ("[", "невалидный JSON"), ("not json", "невалидный JSON")):
            with self.subTest(raw=raw):
                with self.assertRaises(annotate.AnnotateError) as e:
                    annotate.parse_annotate_stdin(raw)
                self.assertIn(problem, str(e.exception))


class FileIndexCase(unittest.TestCase):
    def test_paths_sides_and_lines(self):
        index = annotate.FileIndex(FILES)
        self.assertEqual(index.index("a.py"), 0)
        self.assertEqual(index.index("gone.py"), 1)
        self.assertEqual(index.index("new.py"), 2)
        self.assertIsNone(index.index("nope.py"))
        self.assertEqual(index.new_index("new.py"), 2)
        self.assertEqual(index.old_index("gone.py"), 1)
        self.assertIsNone(index.old_index("new.py"))
        self.assertEqual(index.side_path(1, "old"), "gone.py")
        self.assertIsNone(index.side_path(1, "new"))
        self.assertEqual(index.for_paths(("old-name.py", "gone.py")), 1)
        self.assertEqual(index.name(1, "new"), "gone.py")
        self.assertTrue(index.has_line(0, "new", 2))
        self.assertFalse(index.has_line(0, "old", 3))
        self.assertEqual(index.reading(), [0, 1])

    def test_find_prefers_new_path_then_old(self):
        index = annotate.FileIndex(FILES)
        self.assertEqual(index.find("a.py"), ("new", 0))
        self.assertEqual(index.find("gone.py"), ("old", 1))
        self.assertEqual(index.find("gone.py", "new"), ("new", 1))
        self.assertEqual(index.find("nope.py"), ("new", None))
        with self.assertRaisesRegex(ValueError, "old или new"):
            index.find("a.py", "left")


class AskAnchor(unittest.TestCase):
    def test_anchor_uses_shown_snapshot_side_and_line(self):
        self.assertEqual(
            annotate.ask_anchor(FILES, "h", "a.py", None, 3),
            {"path": "a.py", "side": "new", "start": 3, "end": 3, "snapshot": "h"},
        )
        self.assertEqual(annotate.ask_anchor(FILES, "h", "gone.py", None, 1)["side"], "old")

    def test_file_side_and_line_are_validated(self):
        for args in (("nope.py", None, 1), ("a.py", None, 99), ("a.py", "old", 3)):
            with self.subTest(args=args), self.assertRaisesRegex(ValueError, "диффе показанного снимка"):
                annotate.ask_anchor(FILES, "h", *args)
        with self.assertRaisesRegex(ValueError, "old или new"):
            annotate.ask_anchor(FILES, "h", "a.py", "left", 3)
        with self.assertRaisesRegex(ValueError, "положительное"):
            annotate.ask_anchor(FILES, "h", "a.py", None, 0)


class Plan(unittest.TestCase):
    def test_summary_and_comment_build_events_without_journal_write(self):
        journal = FakeJournal()
        events, result = annotate.plan(
            journal,
            [{"op": "summary", "text": "суть"}, {"op": "comment", "path": "a.py", "line": 2, "text": "c"}],
            FILES,
            "head1",
        )
        self.assertEqual(journal.events, [])
        self.assertEqual(result["ids"], [1, 2])
        self.assertEqual([ev["type"] for ev in events], ["message", "message"])
        self.assertEqual((events[1]["path"], events[1]["side"], events[1]["start"]), ("a.py", "new", 2))
        self.assertEqual(events[1]["snapshot"], "head1")

    def test_groups_bind_files_and_descriptions(self):
        journal = FakeJournal()
        events, result = annotate.plan(
            journal,
            [
                {
                    "op": "groups",
                    "groups": [
                        {"title": "G", "description": "описание", "files": [{"path": "a.py"}, {"path": "gone.py"}]}
                    ],
                }
            ],
            FILES,
            "h",
        )
        self.assertEqual(result["ids"], [1])
        self.assertEqual(result["results"], [{"op": "groups", "description_ids": [1]}])
        self.assertEqual(
            events[-1],
            {
                "type": "groups",
                "groups": [
                    {
                        "title": "G",
                        "files": [
                            {"path": "a.py", "role": "read", "note": ""},
                            {"path": "gone.py", "role": "read", "note": ""},
                        ],
                        "description_id": 1,
                    }
                ],
                "head": "h",
            },
        )

    def test_broken_batch_raises_and_returns_nothing(self):
        journal = FakeJournal()
        with self.assertRaises(annotate.AnnotateError) as ctx:
            annotate.plan(
                journal,
                [
                    {"op": "summary", "text": "валидно"},
                    {"op": "comment", "path": "a.py", "side": "new", "line": 999, "text": "нет строки"},
                ],
                FILES,
                "h",
            )
        self.assertTrue(any("a.py:999" in v for v in ctx.exception.violations))
        self.assertEqual(journal.events, [])

    def test_transact_commits_events_to_journal(self):
        journal = FakeJournal()
        result = journal.transact(
            lambda current: annotate.plan(current, [{"op": "summary", "text": "суть"}], FILES, "h")
        )
        self.assertEqual(result["ids"], [1])
        self.assertEqual([ev["type"] for ev in journal.events], ["message"])
        self.assertEqual(journal.message(1)["text"], "суть")

    def test_summary_replacement_deletes_previous(self):
        journal = FakeJournal(messages=[{"id": 1, "author": "agent", "origin": "annotation_summary", "text": "старое"}])
        events, result = annotate.plan(journal, [{"op": "summary", "text": "новое"}], FILES, "h")
        self.assertEqual(result["ids"], [2])
        self.assertEqual(events[0], {"type": "delete", "id": 1})
        self.assertEqual(events[1]["id"], 2)
        self.assertEqual(events[1]["text"], "новое")

    def test_summary_replacement_with_replies_is_allowed(self):
        journal = FakeJournal(
            messages=[
                {"id": 1, "author": "agent", "origin": "annotation_summary", "text": "старое"},
                {"id": 2, "author": "human", "origin": "human_reply", "thread": 1, "text": "ответ"},
            ]
        )
        events, result = annotate.plan(journal, [{"op": "summary", "text": "новое"}], FILES, "h")
        self.assertEqual(result["ids"], [3])
        self.assertEqual(events[0], {"type": "delete", "id": 1})

    def test_groups_reuse_same_description_and_delete_replaced(self):
        journal = FakeJournal(
            messages=[
                {"id": 1, "author": "agent", "origin": "annotation_group", "text": "остаётся"},
                {"id": 2, "author": "agent", "origin": "annotation_group", "text": "устарело"},
            ],
            groups=[
                {"title": "G1", "files": [{"path": "a.py", "role": "read", "note": ""}], "description_id": 1},
                {"title": "G2", "files": [{"path": "gone.py", "role": "read", "note": ""}], "description_id": 2},
            ],
        )
        events, result = annotate.plan(
            journal,
            [
                {
                    "op": "groups",
                    "groups": [
                        {"title": "G1", "description_id": 1, "files": [{"path": "a.py"}]},
                        {"title": "G2", "description": "обновлено", "files": [{"path": "gone.py"}]},
                    ],
                }
            ],
            FILES,
            "h",
        )
        self.assertEqual(result["results"], [{"op": "groups", "description_ids": [1, 3]}])
        self.assertIn({"type": "delete", "id": 2, "group_title": "G2"}, events)
        self.assertNotIn({"type": "delete", "id": 1}, events)
        self.assertEqual(next(ev for ev in events if ev["type"] == "message")["id"], 3)

    def test_groups_reject_scattered_themes_extra_fields_and_missing_read_files(self):
        journal = FakeJournal()
        with self.assertRaises(annotate.AnnotateError) as ctx:
            annotate.plan(
                journal,
                [
                    {
                        "op": "groups",
                        "extra": 1,
                        "groups": [
                            {"title": "A", "theme": "T1", "files": [{"path": "a.py"}]},
                            {"title": "B", "theme": "T2", "files": [{"path": "new.py", "role": "same"}]},
                            {"title": "C", "theme": "T1", "files": []},
                        ],
                    }
                ],
                FILES,
                "h",
            )
        joined = "\n".join(ctx.exception.violations)
        self.assertIn("лишнее поле extra", joined)
        self.assertIn("T1", joined)
        self.assertIn("gone.py", joined)

    def test_delete_rejects_human_and_already_deleted_messages(self):
        journal = FakeJournal(
            messages=[
                {"id": 1, "author": "human", "text": "вопрос"},
                {"id": 2, "author": "agent", "origin": "annotation", "text": "удалён", "deleted": True},
                {"id": 3, "author": "agent", "origin": "annotation", "text": "скрыт", "hidden": True},
            ]
        )
        with self.assertRaises(annotate.AnnotateError) as ctx:
            annotate.plan(
                journal,
                [{"op": "delete", "id": 1}, {"op": "delete", "id": 2}, {"op": "delete", "id": 3}],
                FILES,
                "h",
            )
        self.assertEqual(len(ctx.exception.violations), 3)

    def test_delete_with_replies_is_allowed(self):
        journal = FakeJournal(
            messages=[
                {"id": 1, "author": "agent", "origin": "annotation", "text": "комментарий"},
                {"id": 2, "author": "human", "origin": "human_reply", "thread": 1, "text": "ответ"},
                {"id": 3, "author": "agent", "origin": "agent_reply", "thread": 1, "reply_to": 2, "text": "ещё"},
            ]
        )
        events, result = annotate.plan(journal, [{"op": "delete", "id": 1}], FILES, "h")
        self.assertEqual(events, [{"type": "delete", "id": 1}])
        self.assertEqual(result["results"], [{"op": "delete", "id": 1}])

    def test_replaced_group_description_keeps_its_group_title(self):
        journal = FakeJournal(
            messages=[{"id": 1, "author": "agent", "origin": "annotation_group", "text": "старое"}],
            groups=[
                {
                    "title": "G",
                    "files": [
                        {"path": "a.py", "role": "read", "note": ""},
                        {"path": "gone.py", "role": "read", "note": ""},
                    ],
                    "description_id": 1,
                }
            ],
        )
        events, _ = annotate.plan(
            journal,
            [
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "G",
                            "description": "новое",
                            "files": [{"path": "a.py"}, {"path": "gone.py"}],
                        }
                    ],
                }
            ],
            FILES,
            "h",
        )
        self.assertIn({"type": "delete", "id": 1, "group_title": "G"}, events)

    def test_same_without_note_is_rejected(self):
        """Файл разбора с ролью same без поля note отклоняется."""
        journal = FakeJournal()
        with self.assertRaises(annotate.AnnotateError) as ctx:
            annotate.plan(
                journal,
                [
                    {
                        "op": "groups",
                        "groups": [
                            {
                                "title": "G",
                                "files": [{"path": "a.py", "role": "read"}, {"path": "gone.py", "role": "same"}],
                            }
                        ],
                    }
                ],
                FILES,
                "h",
            )
        self.assertTrue(
            any(v.startswith("op[0].groups[0].files[1].note:") and "note" in v for v in ctx.exception.violations),
            ctx.exception.violations,
        )

    def test_differs_with_blank_note_is_rejected(self):
        """Файл разбора с ролью differs с пустым note из пробелов отклоняется."""
        journal = FakeJournal()
        with self.assertRaises(annotate.AnnotateError) as ctx:
            annotate.plan(
                journal,
                [
                    {
                        "op": "groups",
                        "groups": [
                            {
                                "title": "G",
                                "files": [
                                    {"path": "a.py", "role": "read"},
                                    {"path": "gone.py", "role": "differs", "note": "  \t\n "},
                                ],
                            }
                        ],
                    }
                ],
                FILES,
                "h",
            )
        self.assertTrue(
            any(v.startswith("op[0].groups[0].files[1].note:") and "note" in v for v in ctx.exception.violations),
            ctx.exception.violations,
        )

    def test_groups_reject_reserved_system_titles(self):
        for title in ("Читать", "Без разбора", "Без группы"):
            with self.subTest(title=title), self.assertRaises(annotate.AnnotateError) as ctx:
                annotate.plan(
                    FakeJournal(),
                    [
                        {
                            "op": "groups",
                            "groups": [
                                {
                                    "title": title,
                                    "description": "описание",
                                    "files": [{"path": "a.py"}, {"path": "gone.py"}],
                                }
                            ],
                        }
                    ],
                    FILES,
                    "h",
                )
            self.assertTrue(any("зарезервированный заголовок" in v for v in ctx.exception.violations))

    def test_same_group_without_read_reference_is_rejected(self):
        """Группа чтения с файлом роли same и без эталона read отклоняется."""
        journal = FakeJournal()
        with self.assertRaises(annotate.AnnotateError) as ctx:
            annotate.plan(
                journal,
                [
                    {
                        "op": "groups",
                        "groups": [
                            {
                                "title": "G",
                                "files": [
                                    {"path": "a.py", "role": "same", "note": "повторяет базу"},
                                    {"path": "gone.py", "role": "same", "note": "повторяет базу"},
                                ],
                            }
                        ],
                    }
                ],
                FILES,
                "h",
            )
        self.assertTrue(
            any(v.startswith("op[0].groups[0].files:") and "read" in v for v in ctx.exception.violations),
            ctx.exception.violations,
        )

    def test_differs_group_without_own_read_reference_is_rejected(self):
        """Группа чтения с файлом роли differs без своего эталона read отклоняется."""
        journal = FakeJournal()
        with self.assertRaises(annotate.AnnotateError) as ctx:
            annotate.plan(
                journal,
                [
                    {
                        "op": "groups",
                        "groups": [
                            {"title": "G1", "files": [{"path": "a.py", "role": "read"}]},
                            {
                                "title": "G2",
                                "files": [{"path": "gone.py", "role": "differs", "note": "другое условие"}],
                            },
                        ],
                    }
                ],
                FILES,
                "h",
            )
        self.assertTrue(
            any(v.startswith("op[0].groups[1].files:") and "read" in v for v in ctx.exception.violations),
            ctx.exception.violations,
        )

    def test_groups_accept_same_and_differs_with_note_and_read_reference(self):
        journal = FakeJournal()
        events, result = annotate.plan(
            journal,
            [
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "G",
                            "files": [
                                {"path": "a.py", "role": "read"},
                                {"path": "gone.py", "role": "same", "note": "повторяет a.py"},
                                {"path": "new.py", "role": "differs", "note": "отличается проверкой"},
                            ],
                        }
                    ],
                }
            ],
            FILES,
            "h",
        )
        self.assertEqual(result["results"], [{"op": "groups", "description_ids": [None]}])
        self.assertEqual(
            events[-1]["groups"][0]["files"],
            [
                {"path": "a.py", "role": "read", "note": ""},
                {"path": "gone.py", "role": "same", "note": "повторяет a.py"},
                {"path": "new.py", "role": "differs", "note": "отличается проверкой"},
            ],
        )


class LoadGroups(unittest.TestCase):
    def test_chain_renames_map_moved_paths_to_new_paths(self):
        journal = FakeJournal(
            groups=[
                {
                    "title": "G",
                    "files": [
                        {"path": "b.py", "role": "read"},
                        {"path": "c.py", "role": "same", "note": "повторяет b.py"},
                    ],
                }
            ]
        )
        files = [
            {"old": "b.py", "new": "a.py", "category": "read"},
            {"old": "c.py", "new": "b.py", "category": "read"},
        ]
        groups = annotate.load_groups(journal, files, d=delta.Delta(moved={"b.py": "a.py", "c.py": "b.py"}))
        self.assertEqual([g["title"] for g in groups], ["G"])
        self.assertEqual(
            [(x["file"], x["role"], x["note"]) for x in groups[0]["files"]],
            [(0, "read", ""), (1, "same", "повторяет b.py")],
        )

    def test_deleted_new_file_does_not_claim_renamed_old_path_card(self):
        journal = FakeJournal(groups=[{"title": "G", "files": [{"path": "a.py", "role": "read", "note": ""}]}])
        files = [{"old": "a.py", "new": "b.py", "category": "renamed"}]
        groups = annotate.load_groups(journal, files, d=delta.Delta(moved={"a.py": None}))
        self.assertEqual(groups, [])

    def test_no_groups_puts_reading_files_into_system_group(self):
        groups = annotate.load_groups(FakeJournal(), FILES)
        self.assertEqual([g["title"] for g in groups], ["Ещё не описаны агентом"])
        self.assertTrue(groups[0]["placeholder"])
        self.assertEqual(groups[0]["description"], "")
        self.assertEqual([f["file"] for f in groups[0]["files"]], [0, 1])

    def test_groups_bind_paths_and_description_and_add_missing(self):
        journal = FakeJournal(
            messages=[{"id": 5, "author": "agent", "origin": "annotation_group", "text": "описание"}],
            groups=[{"title": "G", "files": [{"path": "a.py", "role": "differs", "note": "n"}], "description_id": 5}],
        )
        groups = annotate.load_groups(journal, FILES)
        self.assertEqual(
            groups[0],
            {
                "title": "G",
                "description": "описание",
                "theme": "",
                "placeholder": False,
                "files": [{"file": 0, "role": "differs", "note": "n"}],
                "description_id": 5,
            },
        )
        self.assertEqual([g["title"] for g in groups], ["G", "Ещё не описаны агентом"])
        self.assertEqual(groups[1]["description"], "")
        self.assertEqual([f["file"] for f in groups[1]["files"]], [1])

    def assert_no_empty_groups(self, groups):
        self.assertFalse(
            any(len(g.get("files") or []) == 0 for g in groups),
            "опустевшая группа с 0 файлов не должна отображаться",
        )

    def assert_system_group_invariant(self, groups):
        forbidden = {"Читать", "Без разбора", "Без группы"}
        placeholders = [g for g in groups if g.get("placeholder")]
        self.assertLessEqual(len(placeholders), 1, "системная группа может быть не более одной")
        for g in groups:
            self.assertNotIn(g.get("title"), forbidden, "прежние системные заголовки запрещены")
        for g in placeholders:
            self.assertEqual(g.get("description", ""), "", "у системной группы нет описания")

    def test_empty_reading_group_is_hidden(self):
        """Опустевшая Группа чтения с 0 Файлов разбора скрывается."""
        journal = FakeJournal(
            groups=[
                {"title": "Живая", "files": [{"path": "a.py", "role": "read", "note": ""}]},
                {"title": "Исчезнувшая", "files": [{"path": "missing.py", "role": "read", "note": ""}]},
            ]
        )
        files = [FILES[0]]
        loaded = annotate.load_groups(journal, files)
        self.assert_no_empty_groups(loaded)
        self.assertEqual([g["title"] for g in loaded], ["Живая"])

        # onto.groups также скрывает опустевшие при переносе группы
        was = [
            {"old": "a.py", "new": "a.py", "category": "read"},
            {"old": "missing.py", "new": "missing.py", "category": "read"},
        ]
        ann_groups = [
            {"title": "Живая", "description": "", "theme": "", "placeholder": False, "files": [{"file": 0}]},
            {"title": "Исчезнувшая", "description": "", "theme": "", "placeholder": False, "files": [{"file": 1}]},
        ]
        moved = onto.groups(ann_groups, was, files, delta.Delta(moved={"missing.py": None}))
        self.assert_no_empty_groups(moved)
        self.assertEqual([g["title"] for g in moved], ["Живая"])

    def test_single_ungrouped_file_produces_unified_placeholder_group(self):
        """При ровно 1 Файле разбора вне Групп чтения Системная группа отображается."""
        # Первичный разбор без групп агента: 1 файл категории read и 1 файл механики
        files = [FILES[0], FILES[2]]
        initial = annotate.load_groups(FakeJournal(), files)
        self.assert_no_empty_groups(initial)
        self.assert_system_group_invariant(initial)
        self.assertEqual(len(initial), 1)
        self.assertTrue(initial[0]["placeholder"])
        self.assertEqual(initial[0]["title"], "Ещё не описаны агентом")
        self.assertEqual(initial[0]["description"], "")
        self.assertEqual([x["file"] for x in initial[0]["files"]], [0])


if __name__ == "__main__":
    unittest.main()
