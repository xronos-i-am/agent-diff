"""Каталог разметки на временном каталоге, без сервера: что лежит на диске — договор с агентом,
поэтому имена файлов здесь стоят литералами."""

import json
import os
import shutil
import sys
import tempfile
import threading
import unittest

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts"))
import catalog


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


class Messages(CatalogCase):
    def test_message_gets_next_id_and_only_known_fields(self):
        first = catalog.add_message(
            self.dir, {"path": "a.py", "text": "почему?", "client_id": "c1", "start": None, "tab": "t1"}
        )
        second = catalog.add_message(self.dir, {"text": "и тут"})
        self.assertEqual(first, {"id": 1, "path": "a.py", "text": "почему?", "client_id": "c1"})
        self.assertEqual(second["id"], 2)
        self.assertEqual(catalog.read_messages(self.dir), [first, second])
        self.assertEqual(json.loads(self.read("feedback.jsonl").splitlines()[0])["text"], "почему?")

    def test_concurrent_messages_get_distinct_ids(self):
        threads = [threading.Thread(target=catalog.add_message, args=(self.dir, {"text": "x"})) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([n["id"] for n in catalog.read_messages(self.dir)], list(range(1, 21)))

    def test_unfinished_last_line_is_not_a_record(self):
        self.write("feedback.jsonl", '{"id": 1}\n{"id": 2')
        self.assertEqual(catalog.read_messages(self.dir), [{"id": 1}])

    def test_no_files_no_records(self):
        self.assertEqual(catalog.read_messages(self.dir), [])
        self.assertEqual(catalog.read_replies(self.dir), [])


class PendingMessages(CatalogCase):
    """Сообщение, которого агент ещё не получил: человек может исправить его или отменить."""

    def test_edit_keeps_id_and_number_of_next(self):
        first = catalog.add_message(self.dir, {"text": "вопос", "path": "a.py"})
        catalog.edit_message(self.dir, first["id"], "вопрос")
        second = catalog.add_message(self.dir, {"text": "и тут"})
        self.assertEqual(catalog.read_messages(self.dir), [{"id": 1, "text": "вопрос", "path": "a.py"}, second])
        self.assertEqual(second["id"], 2)

    def test_canceled_message_is_not_read_but_keeps_its_number(self):
        catalog.add_message(self.dir, {"text": "первый"})
        catalog.cancel_message(self.dir, 1)
        second = catalog.add_message(self.dir, {"text": "второй"})
        self.assertEqual(catalog.read_messages(self.dir), [second])
        self.assertEqual(second["id"], 2)
        self.assertEqual(
            json.loads(self.read("feedback.jsonl").splitlines()[0]), {"id": 1, "text": "первый", "canceled": True}
        )

    def test_delivered_message_cannot_be_changed(self):
        catalog.add_message(self.dir, {"text": "вопрос"})
        catalog.mark_delivered(self.dir, 1)
        with self.assertRaisesRegex(ValueError, "агент уже получил"):
            catalog.edit_message(self.dir, 1, "другой")
        with self.assertRaisesRegex(ValueError, "агент уже получил"):
            catalog.cancel_message(self.dir, 1)
        self.assertEqual(catalog.read_messages(self.dir)[0]["text"], "вопрос")

    def test_missing_message_and_empty_text_are_refused(self):
        with self.assertRaisesRegex(ValueError, "нет сообщения #7"):
            catalog.cancel_message(self.dir, 7)
        catalog.add_message(self.dir, {"text": "вопрос"})
        with self.assertRaisesRegex(ValueError, "пустой текст"):
            catalog.edit_message(self.dir, 1, "  ")
        self.assertEqual(catalog.read_messages(self.dir)[0]["text"], "вопрос")

    def test_canceled_message_cannot_be_changed_but_canceling_again_is_fine(self):
        catalog.add_message(self.dir, {"text": "вопрос"})
        catalog.cancel_message(self.dir, 1)
        # Повторная отмена цели уже достигла: она не ошибка, а правка отменённого — ошибка
        catalog.cancel_message(self.dir, 1)
        with self.assertRaisesRegex(ValueError, "уже отменён"):
            catalog.edit_message(self.dir, 1, "ещё")
        self.assertEqual(catalog.read_messages(self.dir), [])


class Replies(CatalogCase):
    def test_reply_goes_after_its_message(self):
        catalog.add_message(self.dir, {"text": "вопрос"})
        catalog.add_reply(self.dir, 1, "ответ")
        self.assertEqual(catalog.read_replies(self.dir), [{"id": 1, "text": "ответ"}])

    def test_reply_to_missing_message_is_refused(self):
        with self.assertRaises(ValueError):
            catalog.add_reply(self.dir, 7, "ответ")
        self.assertFalse(os.path.exists(self.file("replies.jsonl")))


class Delivered(CatalogCase):
    def test_counter(self):
        self.assertEqual(catalog.read_delivered(self.dir), 0)
        catalog.mark_delivered(self.dir, 3)
        self.assertEqual(catalog.read_delivered(self.dir), 3)

    def test_unreadable_counter_is_zero(self):
        self.write("delivered", "не число")
        self.assertEqual(catalog.read_delivered(self.dir), 0)


class Analysis(CatalogCase):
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

    def test_creates_missing_directory(self):
        path = os.path.join(self.dir, "a", "b")
        catalog.write_analysis(path, {}, "", "")
        self.assertEqual(catalog.read_analysis(path), {})

    def test_missing_analysis_asks_for_prepare(self):
        with self.assertRaises(ValueError) as e:
            catalog.read_analysis(self.dir)
        self.assertEqual(str(e.exception), f"нет {self.file('map.json')}; запустите --prepare {self.dir}")


class Live(CatalogCase):
    def test_round_trip_leaves_no_temporary_file(self):
        catalog.write_live(self.dir, {"head": "abc"})
        self.assertEqual(catalog.read_live(self.dir), {"head": "abc"})
        self.assertEqual(os.listdir(self.dir), ["live.json"])

    def test_missing_or_broken_is_none(self):
        self.assertIsNone(catalog.read_live(self.dir))
        self.write("live.json", '{"head":')
        self.assertIsNone(catalog.read_live(self.dir))

    def test_remove_is_idempotent(self):
        catalog.write_live(self.dir, {})
        catalog.remove_live(self.dir)
        catalog.remove_live(self.dir)
        self.assertIsNone(catalog.read_live(self.dir))

    def test_remove_failure_is_not_hidden(self):
        os.mkdir(self.file("live.json"))
        with self.assertRaises(OSError):
            catalog.remove_live(self.dir)


class Annotations(CatalogCase):
    def stamp(self, name, mtime):
        os.utime(self.file(name), (mtime, mtime))

    def test_absent(self):
        self.write("map.json", "{}")
        self.assertFalse(catalog.has_annotations(self.dir))
        self.assertFalse(catalog.annotations_stale(self.dir))
        self.assertIsNone(catalog.read_annotations(self.dir))

    def test_present(self):
        self.write("map.json", "{}")
        self.write("annotations.json", '{"summary": "суть"}')
        self.stamp("map.json", 100)
        self.stamp("annotations.json", 100)
        self.assertTrue(catalog.has_annotations(self.dir))
        self.assertFalse(catalog.annotations_stale(self.dir))
        self.assertEqual(catalog.read_annotations(self.dir), {"summary": "суть"})

    def test_older_than_analysis_is_stale(self):
        self.write("map.json", "{}")
        self.write("annotations.json", "{}")
        self.stamp("annotations.json", 100)
        self.stamp("map.json", 200)
        self.assertTrue(catalog.annotations_stale(self.dir))

    def test_unfinished_is_value_error(self):
        self.write("annotations.json", '{"summary":')
        with self.assertRaises(ValueError):
            catalog.read_annotations(self.dir)


class Statuses(CatalogCase):
    def test_no_file_means_everything_open(self):
        self.assertEqual(catalog.read_resolved(self.dir), {})

    def test_status_is_kept_by_discussion_id_and_never_dropped(self):
        catalog.set_status(self.dir, "a:x", "resolved")
        catalog.set_status(self.dir, "h:1", "resolved")
        catalog.set_status(self.dir, "h:1", "open")
        self.assertEqual(catalog.read_resolved(self.dir), {"a:x": "resolved", "h:1": "open"})

    def test_unknown_status_and_empty_id_are_refused(self):
        with self.assertRaises(ValueError):
            catalog.set_status(self.dir, "a:x", "done")
        with self.assertRaises(ValueError):
            catalog.set_status(self.dir, "", "resolved")
        self.assertEqual(catalog.read_resolved(self.dir), {})

    def test_broken_file_reads_as_open(self):
        self.write("resolved.json", "{")
        self.assertEqual(catalog.read_resolved(self.dir), {})
        self.write("resolved.json", "[1]")
        self.assertEqual(catalog.read_resolved(self.dir), {})

    def test_human_reply_reopens_thread_of_human_and_comment_of_agent(self):
        catalog.set_status(self.dir, "a:x", "resolved")
        catalog.set_status(self.dir, "h:1", "resolved")
        catalog.add_message(self.dir, {"text": "вопрос"})
        catalog.add_message(self.dir, {"text": "ответ в треде", "thread": 1})
        self.assertEqual(catalog.read_resolved(self.dir), {"a:x": "resolved", "h:1": "open"})
        catalog.add_message(self.dir, {"text": "ответ агенту", "thread": "a:x"})
        self.assertEqual(catalog.read_resolved(self.dir), {"a:x": "open", "h:1": "open"})

    def test_new_root_question_and_reanalysis_request_touch_no_status(self):
        catalog.set_status(self.dir, "h:1", "resolved")
        catalog.add_message(self.dir, {"text": "ещё вопрос"})
        catalog.add_message(self.dir, {"kind": "reanalyze"})
        self.assertEqual(catalog.read_resolved(self.dir), {"h:1": "resolved"})

    def test_agent_reply_reopens_discussion_of_the_message(self):
        catalog.add_message(self.dir, {"text": "вопрос"})
        catalog.add_message(self.dir, {"text": "ещё", "thread": 1})
        catalog.set_status(self.dir, "h:1", "resolved")
        catalog.add_reply(self.dir, 2, "вот")
        self.assertEqual(catalog.read_resolved(self.dir), {"h:1": "open"})

    def test_agent_reply_to_reanalysis_request_touches_no_status(self):
        catalog.add_message(self.dir, {"kind": "reanalyze"})
        catalog.add_reply(self.dir, 1, "готово")
        self.assertEqual(catalog.read_resolved(self.dir), {})

    def test_agent_reply_to_feedback_reopens_its_branch(self):
        catalog.add_message(self.dir, {"kind": "feedback", "text": "не работает кнопка"})
        catalog.set_status(self.dir, "h:1", "resolved")
        catalog.add_reply(self.dir, 1, "черновик")
        self.assertEqual(catalog.read_resolved(self.dir), {"h:1": "open"})


class DataVersion(CatalogCase):
    def test_empty_directory(self):
        self.assertEqual(catalog.data_version(self.dir), "0:0:0:0:0")

    def test_follows_analysis_live_data_annotations_and_statuses(self):
        for mtime, name in (
            (1, "map.json"),
            (2, "live.json"),
            (3, "annotations.json"),
            (4, "resolved.json"),
            (5, "questions.jsonl"),
        ):
            self.write(name, "{}")
            os.utime(self.file(name), (mtime, mtime))
        self.assertEqual(catalog.data_version(self.dir), "1000000000:2000000000:3000000000:4000000000:5000000000")

    def test_status_change_changes_version(self):
        before = catalog.data_version(self.dir)
        catalog.set_status(self.dir, "a:x", "resolved")
        self.assertNotEqual(catalog.data_version(self.dir), before)

    def test_question_changes_version(self):
        before = catalog.data_version(self.dir)
        catalog.add_question(self.dir, "так задумано?")
        self.assertNotEqual(catalog.data_version(self.dir), before)

    def test_ignores_correspondence(self):
        before = catalog.data_version(self.dir)
        catalog.add_message(self.dir, {"text": "вопрос"})
        self.assertEqual(catalog.data_version(self.dir), before)


class WaitOwner(CatalogCase):
    def test_last_waiter_owns_the_wait(self):
        first = catalog.take_wait(self.dir)
        self.assertTrue(catalog.owns_wait(self.dir, first))
        second = catalog.take_wait(self.dir)
        self.assertFalse(catalog.owns_wait(self.dir, first))
        self.assertTrue(catalog.owns_wait(self.dir, second))


class Alive(CatalogCase):
    def test_touch_shows_up_as_time(self):
        self.assertIsNone(catalog.alive_at(self.dir))
        catalog.touch_alive(self.dir)
        self.assertEqual(catalog.alive_at(self.dir), os.path.getmtime(self.file("agent.alive")))


class ServerUrl(CatalogCase):
    def test_round_trip(self):
        self.assertFalse(catalog.has_url(self.dir))
        catalog.write_url(self.dir, "http://127.0.0.1:9/t/")
        self.assertTrue(catalog.has_url(self.dir))
        self.assertEqual(catalog.read_url(self.dir), "http://127.0.0.1:9/t/")

    def test_missing_is_file_not_found(self):
        with self.assertRaises(FileNotFoundError):
            catalog.read_url(self.dir)

    def test_remove_is_idempotent(self):
        catalog.write_url(self.dir, "u")
        catalog.remove_url(self.dir)
        catalog.remove_url(self.dir)
        self.assertFalse(catalog.has_url(self.dir))


class Log(CatalogCase):
    def test_open_and_read_log(self):
        self.assertEqual(catalog.read_log(self.dir), "")
        with catalog.open_log(self.dir) as f:
            f.write("строка лога\n")
        self.assertEqual(catalog.read_log(self.dir), "строка лога\n")
        self.assertEqual(catalog.log_file(self.dir), self.file("server.log"))


if __name__ == "__main__":
    unittest.main()
