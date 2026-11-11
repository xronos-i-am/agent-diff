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
import catalog  # noqa: E402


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


class Notes(CatalogCase):
    def test_note_gets_next_id_and_only_known_fields(self):
        first = catalog.add_note(self.dir, {"path": "a.py", "text": "почему?", "start": None, "tab": "t1"})
        second = catalog.add_note(self.dir, {"text": "и тут"})
        self.assertEqual(first, {"id": 1, "path": "a.py", "text": "почему?"})
        self.assertEqual(second["id"], 2)
        self.assertEqual(catalog.read_notes(self.dir), [first, second])
        self.assertEqual(json.loads(self.read("feedback.jsonl").splitlines()[0])["text"], "почему?")

    def test_concurrent_notes_get_distinct_ids(self):
        threads = [threading.Thread(target=catalog.add_note, args=(self.dir, {"text": "x"})) for _ in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual([n["id"] for n in catalog.read_notes(self.dir)], list(range(1, 21)))

    def test_unfinished_last_line_is_not_a_record(self):
        self.write("feedback.jsonl", '{"id": 1}\n{"id": 2')
        self.assertEqual(catalog.read_notes(self.dir), [{"id": 1}])

    def test_no_files_no_records(self):
        self.assertEqual(catalog.read_notes(self.dir), [])
        self.assertEqual(catalog.read_replies(self.dir), [])


class Replies(CatalogCase):
    def test_reply_goes_after_its_note(self):
        catalog.add_note(self.dir, {"text": "вопрос"})
        catalog.add_reply(self.dir, 1, "ответ")
        self.assertEqual(catalog.read_replies(self.dir), [{"id": 1, "text": "ответ"}])

    def test_reply_to_missing_note_is_refused(self):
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


class ClearFeedback(CatalogCase):
    def test_removes_correspondence(self):
        catalog.add_note(self.dir, {"text": "вопрос"})
        catalog.add_reply(self.dir, 1, "ответ")
        catalog.mark_delivered(self.dir, 1)
        catalog.clear_feedback(self.dir)
        for name in ("feedback.jsonl", "replies.jsonl", "delivered"):
            self.assertFalse(os.path.exists(self.file(name)))

    def test_idempotent_when_files_missing(self):
        catalog.clear_feedback(self.dir)

    def test_waits_for_next_lock(self):
        catalog.add_note(self.dir, {"text": "вопрос"})
        clearing = threading.Thread(target=catalog.clear_feedback, args=(self.dir,))
        with catalog.next_lock(self.dir):
            clearing.start()
            clearing.join(0.2)
            self.assertTrue(clearing.is_alive())
            self.assertEqual(len(catalog.read_notes(self.dir)), 1)
        clearing.join(5)
        self.assertEqual(catalog.read_notes(self.dir), [])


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


class DataVersion(CatalogCase):
    def test_empty_directory(self):
        self.assertEqual(catalog.data_version(self.dir), "0:0:0")

    def test_follows_analysis_live_data_and_annotations(self):
        for mtime, name in ((1, "map.json"), (2, "live.json"), (3, "annotations.json")):
            self.write(name, "{}")
            os.utime(self.file(name), (mtime, mtime))
        self.assertEqual(catalog.data_version(self.dir), "1000000000:2000000000:3000000000")

    def test_ignores_correspondence(self):
        before = catalog.data_version(self.dir)
        catalog.add_note(self.dir, {"text": "вопрос"})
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


class Page(CatalogCase):
    def test_returns_path_of_written_page(self):
        page = catalog.write_page(self.dir, "<html>")
        self.assertEqual(page, self.file("index.html"))
        self.assertEqual(self.read("index.html"), "<html>")


class Log(CatalogCase):
    def test_open_and_read_log(self):
        self.assertEqual(catalog.read_log(self.dir), "")
        with catalog.open_log(self.dir) as f:
            f.write("строка лога\n")
        self.assertEqual(catalog.read_log(self.dir), "строка лога\n")
        self.assertEqual(catalog.log_file(self.dir), self.file("server.log"))


if __name__ == "__main__":
    unittest.main()
