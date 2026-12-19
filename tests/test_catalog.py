"""Каталог разметки на временном каталоге: единый append-only journal.jsonl, сквозная нумерация #N,
операции --annotate, статусы resolved.json по целому id и версия данных."""

import base64
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
import annotate
import catalog


def apply_annotate(journal, ops, files, head):
    return journal.transact(lambda current: annotate.plan(current, ops, files, head))


PATCH = "@@ -1,2 +1,3 @@\n a\n-b\n+B\n+C\n"
FILES = [
    {"status": "M", "old": "a.py", "new": "a.py", "category": "read", "patch": PATCH, "key": "k1"},
    {"status": "M", "old": "b.py", "new": "b.py", "category": "read", "patch": PATCH, "key": "k2"},
]

# 1×1 PNG: сигнатура и структура настоящие, сервер их проверяет
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGP4DwQACfsD/fteaysAAAAASUVORK5CYII=")


def image_item(data=PNG, mime="image/png", name="shot.png"):
    return {"url": f"data:{mime};base64,{base64.b64encode(data).decode()}", "mime": mime, "name": name}


class CatalogCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)

    def file(self, name):
        return os.path.join(self.dir, name)

    def write(self, name, text):
        with open(self.file(name), "w") as f:
            f.write(text)

    def read(self, name):
        with open(self.file(name)) as f:
            return f.read()

    def events(self):
        return [json.loads(line) for line in self.read("journal.jsonl").splitlines() if line.strip()]


class JournalMessages(CatalogCase):
    def test_unified_numbering_across_human_agent_and_annotation(self):
        j = catalog.Journal(self.dir)
        ann = apply_annotate(
            j,
            [
                {"op": "summary", "text": "суть MR"},
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "Основное",
                            "description": "Описание группы",
                            "files": [{"path": "a.py"}, {"path": "b.py"}],
                        }
                    ],
                },
                {"op": "comment", "path": "a.py", "side": "new", "line": 2, "text": "комментарий"},
            ],
            FILES,
            "head1",
        )
        self.assertEqual(ann["ids"], [1, 2, 3])
        q = j.add_question("так задумано?")
        self.assertEqual(q["id"], 4)
        h = j.add_human_message({"path": "a.py", "text": "почему?", "client_id": "c1", "start": None, "tab": "t1"})
        self.assertEqual(h["id"], 5)
        self.assertNotIn("tab", h)
        r = j.add_reply(5, "по задаче")
        self.assertEqual((r["id"], r["thread"], r["reply_to"]), (6, 5, 5))

        # Повторное чтение с диска восстанавливает то же состояние и next_id
        reloaded = catalog.load_journal(self.dir)
        self.assertEqual(reloaded.next_id, 7)
        self.assertEqual([m["id"] for m in reloaded.active_messages()], [1, 2, 3, 4, 5, 6])

    def test_concurrent_messages_get_distinct_ids(self):
        j = catalog.Journal(self.dir)
        threads = [threading.Thread(target=j.add_human_message, args=({"text": "x"},)) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([n["id"] for n in catalog.read_messages(self.dir)], list(range(1, 21)))

    def test_unfinished_last_line_is_not_a_record(self):
        self.write("journal.jsonl", '{"type": "message", "id": 1, "author": "human", "text": "a"}\n{"type": "message"')
        self.assertEqual([m["id"] for m in catalog.read_messages(self.dir)], [1])

    def test_no_file_means_empty_journal(self):
        self.assertEqual(catalog.read_messages(self.dir), [])
        self.assertEqual(catalog.read_delivered(self.dir), 0)


class MessageChecksBeforeSideEffects(CatalogCase):
    def test_invalid_message_does_not_reopen_resolved_thread(self):
        j = catalog.Journal(self.dir)
        j.add_question("раз?")
        j.withdraw_question(1)
        self.assertEqual(catalog.read_resolved(self.dir), {1: "resolved"})
        with self.assertRaisesRegex(ValueError, "пустое сообщение"):
            j.add_human_message({"thread": 1, "text": "   "})
        with self.assertRaisesRegex(ValueError, "не похожи"):
            j.add_human_message({"thread": 1, "text": "", "images": [image_item(mime="image/jpeg")]})
        self.assertEqual(catalog.read_resolved(self.dir), {1: "resolved"})
        self.assertFalse(os.path.exists(self.file("images")))
        self.assertEqual([m["id"] for m in j.active_messages()], [1])


class PendingMessages(CatalogCase):
    """Сообщение человека до доставки: правка и отмена дописываются событиями, файл не переписывается."""

    def test_edit_and_cancel_append_events_without_reusing_ids(self):
        j = catalog.Journal(self.dir)
        first = j.add_human_message({"text": "вопос", "path": "a.py"})
        j.edit_human_message(first["id"], "вопрос")
        second = j.add_human_message({"text": "второй"})
        j.cancel_human_message(second["id"])
        third = j.add_human_message({"text": "третий"})
        self.assertEqual(third["id"], 3)
        self.assertEqual(
            [(m["id"], m["text"]) for m in catalog.read_messages(self.dir)],
            [(1, "вопрос"), (3, "третий")],
        )
        # Журнал строго append-only: 5 событий (3 message + edit + cancel)
        self.assertEqual([e["type"] for e in self.events()], ["message", "edit", "message", "cancel", "message"])

    def test_delivered_message_cannot_be_changed(self):
        j = catalog.Journal(self.dir)
        j.add_human_message({"text": "вопрос"})
        j.mark_delivered(1)
        with self.assertRaisesRegex(ValueError, "агент уже получил"):
            j.edit_human_message(1, "другой")
        with self.assertRaisesRegex(ValueError, "агент уже получил"):
            j.cancel_human_message(1)
        self.assertEqual(catalog.read_delivered(self.dir), 1)
        self.assertEqual(catalog.read_messages(self.dir)[0]["text"], "вопрос")

    def test_missing_message_empty_text_and_repeat_cancel(self):
        j = catalog.Journal(self.dir)
        with self.assertRaisesRegex(ValueError, "нет сообщения #7"):
            j.cancel_human_message(7)
        j.add_human_message({"text": "вопрос"})
        with self.assertRaisesRegex(ValueError, "пустой текст"):
            j.edit_human_message(1, "  ")
        j.cancel_human_message(1)
        j.cancel_human_message(1)  # Повторная отмена — не ошибка
        with self.assertRaisesRegex(ValueError, "уже отменён"):
            j.edit_human_message(1, "ещё")
        self.assertEqual(catalog.read_messages(self.dir), [])


class AnnotateAndDelete(CatalogCase):
    def test_summary_replacement_marks_previous_deleted(self):
        j = catalog.Journal(self.dir)
        r1 = apply_annotate(j, [{"op": "summary", "text": "первое"}], FILES, "h")
        self.assertEqual(r1["ids"], [1])
        r2 = apply_annotate(j, [{"op": "summary", "text": "второе"}], FILES, "h")
        self.assertEqual(r2["ids"], [2])
        self.assertTrue(j.is_deleted(1))
        self.assertEqual(j.active_summary()["id"], 2)

    def test_groups_description_id_preserves_thread_and_drops_unused(self):
        j = catalog.Journal(self.dir)
        r1 = apply_annotate(
            j,
            [
                {
                    "op": "groups",
                    "groups": [
                        {"title": "G1", "description": "desc1", "files": [{"path": "a.py"}]},
                        {"title": "G2", "description": "desc2", "files": [{"path": "b.py"}]},
                    ],
                }
            ],
            FILES,
            "h",
        )
        self.assertEqual(r1["ids"], [1, 2])
        # Переименовываем G1 и сохраняем description_id=1, а G2 даём новое описание
        r2 = apply_annotate(
            j,
            [
                {
                    "op": "groups",
                    "groups": [
                        {"title": "G1 renamed", "description_id": 1, "files": [{"path": "a.py"}]},
                        {"title": "G2", "description": "desc2 new", "files": [{"path": "b.py"}]},
                    ],
                }
            ],
            FILES,
            "h",
        )
        self.assertEqual(r2["ids"], [3])
        self.assertFalse(j.is_deleted(1))
        self.assertTrue(j.is_deleted(2))
        self.assertFalse(j.is_deleted(3))

    def test_annotate_is_atomic_on_error(self):
        j = catalog.Journal(self.dir)
        with self.assertRaises(annotate.AnnotateError) as ctx:
            apply_annotate(
                j,
                [
                    {"op": "summary", "text": "валидно"},
                    {"op": "comment", "path": "a.py", "side": "new", "line": 999, "text": "нет строки"},
                ],
                FILES,
                "h",
            )
        self.assertTrue(any("a.py:999" in v for v in ctx.exception.violations))
        self.assertFalse(os.path.exists(self.file("journal.jsonl")))
        self.assertEqual(j.next_id, 1)

    def test_delete_marks_agent_message_and_keeps_thread_replies(self):
        j = catalog.Journal(self.dir)
        apply_annotate(j, [{"op": "comment", "path": "a.py", "side": "new", "line": 2, "text": "c"}], FILES, "h")
        j.add_human_message({"text": "ответ", "thread": 1})
        j.add_reply(2, "ответ агента")
        j.delete_message(1)
        self.assertTrue(j.is_deleted(1))
        self.assertTrue(j.message(1)["deleted"])
        # Мягко удалённый корень не прячет ответы: тред жив, и в него можно ответить снова
        self.assertFalse(j.is_deleted(2))
        self.assertFalse(j.is_deleted(3))
        self.assertEqual([m["id"] for m in j.active_messages()], [2, 3])
        self.assertEqual([m["id"] for m in j.visible_messages()], [1, 2, 3])
        catalog.set_status(self.dir, 1, "resolved")
        again = j.add_human_message({"text": "ещё", "thread": 1})
        self.assertEqual(again["id"], 4)
        self.assertEqual(catalog.read_resolved(self.dir)[1], "open")
        with self.assertRaisesRegex(ValueError, "не от агента"):
            j.delete_message(2)
        with self.assertRaisesRegex(ValueError, "уже удалено"):
            j.delete_message(1)

    def test_delete_group_description_keeps_its_group_title(self):
        j = catalog.Journal(self.dir)
        apply_annotate(
            j,
            [
                {
                    "op": "groups",
                    "groups": [
                        {"title": "G", "description": "описание", "files": [{"path": "a.py"}, {"path": "b.py"}]}
                    ],
                }
            ],
            FILES,
            "h",
        )
        j.delete_message(1)
        self.assertEqual(self.events()[-1], {"type": "delete", "id": 1, "group_title": "G"})

    def test_visible_messages_keep_soft_deleted_but_drop_hidden_and_canceled(self):
        j = catalog.Journal(self.dir)
        j.add_question("вопрос?")
        j.add_human_message({"text": "ответ", "thread": 1})
        j.add_human_message({"text": "отменённое"})
        j.cancel_human_message(3)
        j.delete_message(1)
        self.assertEqual([m["id"] for m in j.visible_messages()], [1, 2])
        j.add_human_message({"kind": "reanalyze"})
        self.assertEqual([m["id"] for m in j.visible_messages()], [4])
        self.assertTrue(j.message(2)["hidden"])
        self.assertFalse(j.message(2)["deleted"])

    def test_deleted_root_with_only_canceled_or_deleted_replies_is_hidden(self):
        """Удалённый корень треда агента без живых ответов скрывается."""
        j = catalog.Journal(self.dir)
        # Тред 1: единственный ответ человека отменён
        j.add_question("вопрос 1")
        j.add_human_message({"text": "ответ человека", "thread": 1})
        j.cancel_human_message(2)
        j.delete_message(1)
        # Тред 2: единственный ответ агента тоже удалён
        j.add_question("вопрос 2")
        j.add_reply(3, "ответ агента")
        j.delete_message(4)
        j.delete_message(3)

        self.assertEqual(j.visible_messages(), [])


class ClearOnReanalyze(CatalogCase):
    """Просьба о повторном анализе очищает страницу одной записью журнала, не трогая сквозную нумерацию."""

    def test_reanalyze_clears_messages_groups_and_resolved_but_keeps_numbering(self):
        j = catalog.Journal(self.dir)
        apply_annotate(
            j,
            [
                {"op": "summary", "text": "старое summary"},
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "G",
                            "description": "старое описание",
                            "files": [{"path": "a.py"}, {"path": "b.py"}],
                        }
                    ],
                },
                {"op": "comment", "path": "a.py", "side": "new", "line": 2, "text": "старый комментарий"},
            ],
            FILES,
            "h",
        )
        j.add_question("старый вопрос?")
        j.add_human_message({"text": "почему?"})
        j.add_reply(5, "потому")
        j.add_human_message({"kind": "feedback", "text": "фидбек"})
        j.add_human_message({"text": "ответ в фидбеке", "thread": 7})
        j.mark_delivered(8)
        catalog.set_status(self.dir, 1, "resolved")
        catalog.set_status(self.dir, 7, "resolved")
        self.assertIsNotNone(j.current_groups())

        request = j.add_human_message({"kind": "reanalyze", "snapshot": "head1"})
        self.assertEqual(request["id"], 9)
        self.assertEqual([m["id"] for m in j.active_messages()], [9])
        self.assertTrue(all(j.is_deleted(mid) for mid in range(1, 9)))
        self.assertTrue(all(j.message(mid)["hidden"] for mid in range(1, 9)))
        self.assertEqual([m["id"] for m in j.visible_messages()], [9])
        self.assertEqual(
            j.current_groups(),
            [
                {
                    "title": "G",
                    "files": [
                        {"path": "a.py", "role": "read", "note": ""},
                        {"path": "b.py", "role": "read", "note": ""},
                    ],
                }
            ],
        )
        self.assertEqual(j.next_id, 10)
        self.assertEqual(j.delivered, 8)
        self.assertEqual(catalog.read_resolved(self.dir), {})
        # Клиент разбора не является тредом: его не видно среди обсуждений
        self.assertEqual(j.message(9)["kind"], "reanalyze")
        # Очистка — append-only: в журнале пара clear + сама просьба
        self.assertEqual([e["type"] for e in self.events()][-2:], ["clear", "message"])
        self.assertEqual(self.events()[-1]["id"], 9)

        reloaded = catalog.load_journal(self.dir)
        self.assertEqual(reloaded.next_id, 10)
        self.assertEqual(reloaded.delivered, 8)
        self.assertEqual(reloaded.current_groups(), j.current_groups())
        self.assertEqual([m["id"] for m in reloaded.active_messages()], [9])

    def test_reanalyzing_and_groups_head_survive_reload_until_new_groups(self):
        j = catalog.Journal(self.dir)
        self.assertFalse(j.is_reanalyzing())
        self.assertIsNone(j.groups_head())
        groups_op = {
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
        }
        apply_annotate(j, [groups_op], FILES, "head1")
        self.assertEqual(j.groups_head(), "head1")
        self.assertEqual(j.groups_snapshot(), (j.current_groups(), "head1"))
        self.assertFalse(j.is_reanalyzing())

        j.add_human_message({"kind": "reanalyze", "snapshot": "head1"})
        self.assertTrue(j.is_reanalyzing())
        self.assertEqual(j.reanalyze_snapshot()[0], True)
        reloaded = catalog.Journal(self.dir)
        self.assertTrue(reloaded.is_reanalyzing())
        self.assertEqual(reloaded.groups_head(), "head1")

        apply_annotate(reloaded, [groups_op], FILES, "head2")
        self.assertFalse(reloaded.is_reanalyzing())
        self.assertEqual(reloaded.groups_head(), "head2")
        again = catalog.Journal(self.dir)
        self.assertFalse(again.is_reanalyzing())
        self.assertEqual(again.groups_head(), "head2")

    def test_reanalyze_is_pending_work_only_after_delivery_until_groups(self):
        """Доставленная просьба reanalyze числится незавершённой работой до события groups, а недоставленная — нет."""
        j = catalog.Journal(self.dir)
        request = j.add_human_message({"kind": "reanalyze", "snapshot": "head1"})
        self.assertFalse(j.has_pending_work())
        j.mark_delivered(request["id"])
        self.assertTrue(j.has_pending_work())
        self.assertTrue(catalog.Journal(self.dir).has_pending_work())

        groups_op = {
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
        }
        apply_annotate(j, [groups_op], FILES, "head2")
        self.assertFalse(j.has_pending_work())

    def test_clear_resolved_without_file_and_repeated(self):
        catalog.clear_resolved(self.dir)
        self.assertEqual(catalog.read_resolved(self.dir), {})
        catalog.set_status(self.dir, 3, "resolved")
        catalog.clear_resolved(self.dir)
        catalog.clear_resolved(self.dir)
        self.assertEqual(catalog.read_resolved(self.dir), {})


class AnalysisAndLive(CatalogCase):
    def test_new_analysis_replaces_files_and_drops_live_data(self):
        self.write("live.json", "{}")
        catalog.write_analysis(self.dir, {"head": "abc"}, "прочитать", "прочее")
        self.assertEqual(catalog.read_analysis(self.dir), {"head": "abc"})
        self.assertEqual(self.read("read.diff"), "прочитать")
        self.assertEqual(self.read("other.diff"), "прочее")
        self.assertFalse(os.path.exists(self.file("live.json")))

    def test_read_diff_lines_counts_only_line_feeds(self):
        catalog.write_analysis(self.dir, {}, "а\rб\nв\n", "")
        self.assertEqual(catalog.read_diff_lines(self.dir), 2)
        catalog.write_analysis(self.dir, {}, "а\rб\nв", "")
        self.assertEqual(catalog.read_diff_lines(self.dir), 2)

    def test_live_round_trip(self):
        catalog.write_live(self.dir, {"head": "abc"})
        self.assertEqual(catalog.read_live(self.dir), {"head": "abc"})
        self.assertEqual(os.listdir(self.dir), ["live.json"])
        catalog.remove_live(self.dir)
        self.assertIsNone(catalog.read_live(self.dir))


class Statuses(CatalogCase):
    def test_status_uses_integer_thread_ids(self):
        self.assertEqual(catalog.read_resolved(self.dir), {})
        catalog.set_status(self.dir, 1, "resolved")
        catalog.set_status(self.dir, 2, "resolved")
        catalog.set_status(self.dir, 2, "open")
        self.assertEqual(catalog.read_resolved(self.dir), {1: "resolved", 2: "open"})

    def test_non_int_or_invalid_status_refused(self):
        with self.assertRaises(ValueError):
            catalog.set_status(self.dir, 1, "done")
        with self.assertRaises(ValueError):
            catalog.set_status(self.dir, "a:x", "resolved")
        with self.assertRaises(ValueError):
            catalog.set_status(self.dir, 0, "resolved")
        self.assertEqual(catalog.read_resolved(self.dir), {})

    def test_external_thread_ids_are_string_keys(self):
        catalog.set_status(self.dir, "gh:PRRT_1", "resolved")
        catalog.set_status(self.dir, "gl:disc1", "resolved")
        catalog.set_status(self.dir, "gh:PRRT_1", "open")
        self.assertEqual(catalog.read_resolved(self.dir), {"gh:PRRT_1": "open", "gl:disc1": "resolved"})

    def test_human_and_agent_reply_reopen_resolved_thread(self):
        j = catalog.Journal(self.dir)
        j.add_human_message({"text": "вопрос"})
        catalog.set_status(self.dir, 1, "resolved")
        j.add_human_message({"text": "ещё", "thread": 1})
        self.assertEqual(catalog.read_resolved(self.dir), {1: "open"})
        catalog.set_status(self.dir, 1, "resolved")
        j.add_reply(2, "вот")
        self.assertEqual(catalog.read_resolved(self.dir), {1: "open"})


class DataVersion(CatalogCase):
    def test_journal_and_status_changes_bump_version(self):
        before = catalog.data_version(self.dir)
        j = catalog.Journal(self.dir)
        j.add_question("так задумано?")
        after_q = catalog.data_version(self.dir)
        self.assertNotEqual(after_q, before)
        catalog.set_status(self.dir, 1, "resolved")
        self.assertNotEqual(catalog.data_version(self.dir), after_q)


class ExternalThreads(CatalogCase):
    def test_threads_file_round_trip_and_version(self):
        self.assertEqual(catalog.read_threads(self.dir), [])
        before = catalog.data_version(self.dir)
        threads = [{"external_id": "gh:1", "path": "a.py", "messages": []}]
        catalog.write_threads(self.dir, threads)
        self.assertEqual(catalog.read_threads(self.dir), threads)
        self.assertNotEqual(catalog.data_version(self.dir), before)
        self.assertTrue(catalog.threads_file(self.dir).endswith("threads.json"))

    def test_broken_threads_file_reads_as_empty(self):
        with open(catalog.threads_file(self.dir), "w") as f:
            f.write("{")
        self.assertEqual(catalog.read_threads(self.dir), [])

    def test_update_threads_returns_old_and_merged_and_writes_atomically(self):
        catalog.write_threads(self.dir, [{"external_id": "gh:1"}])
        old, updated = catalog.update_threads(self.dir, lambda threads: threads + [{"external_id": "gh:2"}])
        self.assertEqual(old, [{"external_id": "gh:1"}])
        self.assertEqual([t["external_id"] for t in updated], ["gh:1", "gh:2"])
        self.assertEqual(catalog.read_threads(self.dir), updated)

    def test_update_threads_creates_missing_catalog_and_reads_no_file_as_empty(self):
        path = os.path.join(self.dir, "new")
        old, updated = catalog.update_threads(path, lambda threads: [{"external_id": "gh:1"}])
        self.assertEqual(old, [])
        self.assertEqual(catalog.read_threads(path), updated)

    def test_concurrent_update_threads_keeps_every_merge(self):
        def merge(identifier):
            return lambda threads: threads + [{"external_id": f"gh:{identifier}"}]

        workers = [threading.Thread(target=catalog.update_threads, args=(self.dir, merge(i))) for i in range(20)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()
        self.assertEqual(
            sorted(t["external_id"] for t in catalog.read_threads(self.dir)),
            sorted(f"gh:{i}" for i in range(20)),
        )

    def test_processes_share_threads_lock(self):
        # Замок между процессами: у каждого свой threading.Lock, и без flock последний merge стёр бы чужие
        script = (
            "import sys, time\n"
            f"sys.path.insert(0, {SCRIPTS!r})\n"
            "import catalog\n"
            "def merge(old):\n"
            "    time.sleep(0.05)\n"
            "    return old + [{'external_id': 'gh:' + sys.argv[2]}]\n"
            "catalog.update_threads(sys.argv[1], merge)\n"
        )
        procs = [subprocess.Popen([sys.executable, "-B", "-c", script, self.dir, str(i)]) for i in range(6)]
        for proc in procs:
            self.assertEqual(proc.wait(timeout=30), 0)
        self.assertEqual(
            sorted(t["external_id"] for t in catalog.read_threads(self.dir)),
            sorted(f"gh:{i}" for i in range(6)),
        )

    def test_first_local_message_attaches_external_id_and_replies_do_not_repeat_it(self):
        catalog.write_threads(self.dir, [{"external_id": "gh:PRRT_1"}])
        j = catalog.Journal(self.dir)
        catalog.set_status(self.dir, "gh:PRRT_1", "resolved")
        root = j.add_human_message({"text": "вопрос", "external_id": "gh:PRRT_1"})
        self.assertEqual(root["external_id"], "gh:PRRT_1")
        j.add_human_message({"text": "ещё", "thread": root["id"]})
        self.assertNotIn("external_id", j.message(2))
        self.assertEqual(catalog.read_resolved(self.dir), {"gh:PRRT_1": "open"})
        with self.assertRaises(ValueError):
            j.add_human_message({"text": "нет", "external_id": "просто строка"})
        with self.assertRaises(ValueError):
            j.add_human_message({"text": "нет", "external_id": "gh:nope"})


class WaitAndServerFiles(CatalogCase):
    def test_wait_owner_alive_url_and_log(self):
        first = catalog.take_wait(self.dir)
        self.assertTrue(catalog.owns_wait(self.dir, first))
        second = catalog.take_wait(self.dir)
        self.assertFalse(catalog.owns_wait(self.dir, first))
        self.assertTrue(catalog.owns_wait(self.dir, second))

        self.assertIsNone(catalog.alive_at(self.dir))
        catalog.touch_alive(self.dir)
        self.assertIsNotNone(catalog.alive_at(self.dir))

        catalog.write_url(self.dir, "http://127.0.0.1:9/t/")
        self.assertEqual(catalog.read_url(self.dir), "http://127.0.0.1:9/t/")
        catalog.remove_url(self.dir)
        self.assertFalse(catalog.has_url(self.dir))

        with catalog.open_log(self.dir) as f:
            f.write("лог\n")
        self.assertEqual(catalog.read_log(self.dir), "лог\n")


class MessageImages(CatalogCase):
    """Вложения сообщений: data-URI в запросе, отдельные файлы в images/ и ссылки в журнале."""

    def test_image_only_message_stores_file_and_journal_reference(self):
        j = catalog.Journal(self.dir)
        message = j.add_human_message(
            {"path": "a.py", "side": "new", "start": 1, "end": 1, "text": "", "images": [image_item()]}
        )
        self.assertEqual(message["text"], "")
        (ref,) = message["images"]
        self.assertRegex(ref["file"], r"^images/[0-9a-f]{16}\.png$")
        self.assertEqual((ref["mime"], ref["name"]), ("image/png", "shot.png"))
        with open(self.file(ref["file"]), "rb") as f:
            self.assertEqual(f.read(), PNG)
        # base64 остаётся в запросе, а не в каждой строке журнала
        self.assertNotIn("base64", self.read("journal.jsonl"))
        (stored,) = catalog.read_messages(self.dir)
        self.assertEqual(stored["images"], [ref])
        self.assertEqual(stored["text"], "")

    def test_empty_message_without_images_is_refused(self):
        j = catalog.Journal(self.dir)
        for message in ({"text": "   "}, {"text": ""}, {}):
            with self.assertRaisesRegex(ValueError, "нужен текст или изображение"):
                j.add_human_message(message)
        # Просьба о повторном анализе текста не несёт и остаётся допустимой
        self.assertEqual(j.add_human_message({"kind": "reanalyze"})["kind"], "reanalyze")

    def test_feedback_and_its_thread_accept_images(self):
        j = catalog.Journal(self.dir)
        feedback = j.add_human_message({"kind": "feedback", "text": "", "images": [image_item()]})
        self.assertTrue(feedback["images"])
        reply = j.add_human_message({"thread": feedback["id"], "text": "", "images": [image_item(name="ещё.png")]})
        self.assertEqual(reply["images"][0]["name"], "ещё.png")

    def test_edit_with_empty_text_keeps_images_and_plain_message_still_needs_text(self):
        j = catalog.Journal(self.dir)
        with_image = j.add_human_message({"text": "", "images": [image_item()]})
        j.edit_human_message(with_image["id"], "")
        self.assertEqual(catalog.read_messages(self.dir)[0]["images"], with_image["images"])
        plain = j.add_human_message({"text": "вопрос"})
        with self.assertRaisesRegex(ValueError, "пустой текст"):
            j.edit_human_message(plain["id"], "")

    def test_cancel_does_not_remove_saved_file(self):
        j = catalog.Journal(self.dir)
        message = j.add_human_message({"text": "", "images": [image_item()]})
        name = self.file(message["images"][0]["file"])
        j.cancel_human_message(message["id"])
        self.assertTrue(os.path.exists(name))
        self.assertEqual(catalog.read_messages(self.dir), [])

    def test_mime_signature_and_limits_are_checked(self):
        j = catalog.Journal(self.dir)
        cases = [
            (
                {"url": "data:image/svg+xml;base64,PHN2Zz4=", "mime": "image/svg+xml", "name": "a.svg"},
                "не поддерживается",
            ),
            (image_item(mime="image/jpeg"), "не похожи"),
            ({"url": "data:image/png;base64,???", "mime": "image/png", "name": "bad.png"}, "битые base64"),
        ]
        for item, problem in cases:
            with self.assertRaisesRegex(ValueError, problem):
                j.add_human_message({"text": "", "images": [item]})
        with self.assertRaisesRegex(ValueError, "не больше 10 файлов"):
            j.add_human_message({"text": "", "images": [image_item() for _ in range(11)]})
        with mock.patch.object(catalog, "MAX_IMAGE_BYTES", 10), self.assertRaisesRegex(ValueError, "больше"):
            j.add_human_message({"text": "", "images": [image_item()]})
        with mock.patch.object(catalog, "MAX_IMAGES_BYTES", 10), self.assertRaisesRegex(ValueError, "на сообщение"):
            j.add_human_message({"text": "", "images": [image_item()]})

    def test_image_paths_cannot_escape_images_dir(self):
        os.makedirs(self.file("images"))
        with open(self.file("images/shot.png"), "wb") as f:
            f.write(PNG)
        self.assertEqual(catalog.read_image(self.dir, "shot.png"), (PNG, "image/png"))
        with self.assertRaises(OSError):
            catalog.read_image(self.dir, "nope.png")
        name = catalog.image_file(self.dir, "shot.png")
        self.assertEqual(name, self.file("images/shot.png"))
        for bad in ("../journal.jsonl", "a/b.png", "..", "", "a\\b.png"):
            with self.assertRaisesRegex(ValueError, "недопустимое имя"):
                catalog.image_file(self.dir, bad)
        with self.assertRaisesRegex(ValueError, "недопустимая ссылка"):
            catalog.stored_image_file(self.dir, "journal.jsonl")
        self.assertEqual(catalog.image_mime("a.PNG"), "image/png")
        self.assertIsNone(catalog.image_mime("a.txt"))


if __name__ == "__main__":
    unittest.main()
