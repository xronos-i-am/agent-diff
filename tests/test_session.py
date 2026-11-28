"""Ядро операций разбора: когда агент слушает, когда сервер гаснет, что нового у страницы,
и все действия страницы и CLI в том же процессе — без HTTP, подпроцессов и патчей глобальных таймингов."""

import base64
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
# Паузы опроса сервера — ожидание без проверки: в тестах их нет, и подпроцессы наследуют переменную
os.environ.setdefault("AGENT_DIFF_POLL_SCALE", "0")
import catalog
import client as client_mod
from session import (
    ReviewSession,
    Timings,
    listening,
    pending_events,
    refresh_external_threads,
    should_stop,
)

NOW = 1_000_000.0
PATCH = "@@ -1,3 +1,3 @@\n line1\n-old2\n+new2\n line3\n"
# 1×1 PNG: сигнатура и структура настоящие, ядро их проверяет
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGP4DwQACfsD/fteaysAAAAASUVORK5CYII=")
IMAGE = {"url": f"data:image/png;base64,{base64.b64encode(PNG).decode()}", "mime": "image/png", "name": "shot.png"}
MESSAGE = {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "x = 1", "text": "зачем?"}


class ListeningTest(unittest.TestCase):
    def setUp(self):
        self.timings = Timings()

    def test_fresh_agent_alive(self):
        self.assertTrue(listening(NOW, NOW - 1, self.timings))

    def test_no_agent_alive(self):
        self.assertFalse(listening(NOW, None, self.timings))

    def test_agent_answering_within_ttl_still_listens(self):
        self.assertTrue(listening(NOW, NOW - self.timings.listen_ttl + 1, self.timings))

    def test_stale_agent_alive(self):
        self.assertFalse(listening(NOW, NOW - self.timings.listen_ttl - 1, self.timings))


class ShouldStopTest(unittest.TestCase):
    IDLE = 30 * 60

    def setUp(self):
        self.timings = Timings()

    def should_stop(self, now, started, tabs, bye_at, agent, idle_limit, window_closed=False):
        return should_stop(now, started, tabs, bye_at, agent, idle_limit, self.timings, window_closed)

    def test_open_tab_keeps_server(self):
        self.assertFalse(self.should_stop(NOW, NOW - 10 * self.IDLE, {"a": NOW - 60}, 0, True, self.IDLE))

    def test_silent_tab_counts_as_closed_after_ttl(self):
        started = NOW - 10 * self.IDLE
        ttl = self.timings.tab_ttl
        self.assertFalse(self.should_stop(NOW, started, {"a": NOW - ttl - self.IDLE + 1}, 0, True, self.IDLE))
        self.assertTrue(self.should_stop(NOW, started, {"a": NOW - ttl - self.IDLE - 1}, 0, True, self.IDLE))

    def test_bye_starts_idle_count(self):
        started = NOW - 10 * self.IDLE
        self.assertFalse(self.should_stop(NOW, started, {}, NOW - self.IDLE + 1, True, self.IDLE))
        self.assertTrue(self.should_stop(NOW, started, {}, NOW - self.IDLE - 1, True, self.IDLE))

    def test_never_opened_waits_from_start(self):
        self.assertFalse(self.should_stop(NOW, NOW - self.IDLE + 1, {}, 0, True, self.IDLE))
        self.assertTrue(self.should_stop(NOW, NOW - self.IDLE - 1, {}, 0, True, self.IDLE))

    def test_without_agent_stops_sooner(self):
        self.assertTrue(self.should_stop(NOW, NOW - self.timings.no_agent_idle - 1, {}, 0, False, self.IDLE))
        self.assertFalse(self.should_stop(NOW, NOW - self.timings.no_agent_idle - 1, {}, 0, True, self.IDLE))

    def test_open_tab_keeps_server_without_agent(self):
        self.assertFalse(self.should_stop(NOW, NOW - 10 * self.IDLE, {"a": NOW - 60}, 0, False, self.IDLE))

    def test_closed_window_stops_after_window_idle(self):
        started = NOW - 10 * self.IDLE
        idle = self.timings.window_idle
        self.assertFalse(self.should_stop(NOW, started, {}, NOW - idle + 1, True, self.IDLE, True))
        self.assertTrue(self.should_stop(NOW, started, {}, NOW - idle - 1, True, self.IDLE, True))

    def test_closed_window_with_open_tab_keeps_server(self):
        self.assertFalse(self.should_stop(NOW, NOW - 10 * self.IDLE, {"a": NOW - 60}, 0, True, self.IDLE, True))


class PendingEventsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump({"title": "t", "head": "h", "files": []}, f)
        self.j = catalog.Journal(self.dir)
        self.j.add_human_message({"text": "зачем?"})

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_nothing_new(self):
        self.assertEqual(pending_events(self.dir, catalog.data_version(self.dir)), {})

    def test_new_annotation_changes_version_and_delivers_data(self):
        old = catalog.data_version(self.dir)
        self.j.apply_annotate([{"op": "summary", "text": "суть"}], [], "h")
        ev = pending_events(self.dir, old)
        self.assertEqual(ev["data"]["ann"]["summary"], "суть")
        self.assertEqual(ev["data"]["version"], catalog.data_version(self.dir))
        self.assertEqual(pending_events(self.dir, ev["data"]["version"]), {})

    def test_known_files_come_as_keys(self):
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump(
                {
                    "title": "t",
                    "head": "h",
                    "files": [
                        {"status": "M", "old": n, "new": n, "category": "read", "patch": "", "key": n}
                        for n in ("a", "b")
                    ],
                },
                f,
            )
        first = pending_events(self.dir, "0")["data"]["files"]
        self.assertEqual([f["new"] for f in first], ["a", "b"])
        again = pending_events(self.dir, "0", [first[0]["key"]])["data"]["files"]
        self.assertEqual(again, [{"key": first[0]["key"]}, first[1]])


class RefreshThreadsTest(unittest.TestCase):
    """Импорт внешних тредов сервером: слияние, пометка «решён в PR/MR» и деградация без CLI."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        catalog.write_analysis(
            self.dir,
            {
                "title": "t",
                "head": "h",
                "root": ".",
                "files": [{"old": "a.py", "new": "a.py", "category": "read", "patch": PATCH, "key": "k"}],
                "review": {"kind": "pr", "number": 1, "host": "github.com", "repo": "o/r"},
            },
            "",
            "",
        )

    def test_merge_marks_missing_external_thread_resolved(self):
        catalog.write_threads(self.dir, [{"external_id": "gh:2", "resolved_externally": False}])
        fresh = [{"external_id": "gh:1", "resolved_externally": False, "messages": []}]
        with mock.patch("external.fetch_threads", return_value=(fresh, None)):
            res = refresh_external_threads(self.dir)
        self.assertEqual((res["added"], res["updated"], res["resolved"], res["total"]), (1, 0, 1, 2))
        threads = catalog.read_threads(self.dir)
        self.assertEqual([t["external_id"] for t in threads], ["gh:1", "gh:2"])
        self.assertTrue(threads[1]["resolved_externally"])

    def test_warning_keeps_previous_threads(self):
        catalog.write_threads(self.dir, [{"external_id": "gh:1"}])
        with mock.patch("external.fetch_threads", return_value=(None, "нет gh")):
            res = refresh_external_threads(self.dir)
        self.assertEqual(res["warning"], "нет gh")
        self.assertEqual(catalog.read_threads(self.dir), [{"external_id": "gh:1"}])

    def test_without_review_refused(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        with self.assertRaises(ValueError):
            refresh_external_threads(self.dir)


class SessionTest(unittest.TestCase):
    """Все действия разбора в том же процессе: тайминги — параметр, а не патч server.DELIVER_WAIT."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump(
                {
                    "title": "t",
                    "head": "h",
                    "files": [
                        {"status": "M", "old": "a.py", "new": "a.py", "category": "read", "patch": PATCH, "key": "k"}
                    ],
                },
                f,
            )
        self.timings = Timings(deliver_wait=0, events_wait=1, events_poll=0.01, listen_poll=0)
        self.session = self.make_session()

    def make_session(self, **kwargs):
        kwargs.setdefault("timings", self.timings)
        return ReviewSession(self.dir, **kwargs)

    def test_message_is_queued_without_waiting_when_no_agent_listens(self):
        started = time.time()
        self.assertEqual(self.session.message({"text": "зачем?"}), {"id": 1, "delivered": False})
        self.assertLess(time.time() - started, 0.2)

    def test_deliver_wakes_message_waiting_for_agent(self):
        timings = Timings(deliver_wait=5, listen_poll=0)
        session = self.make_session(timings=timings)
        result = {}
        waiter = threading.Thread(target=lambda: result.setdefault("res", session.message({"text": "зачем?"})))
        waiter.start()
        deadline = time.time() + 5
        while session.journal.next_id < 2 and time.time() < deadline:
            time.sleep(0.01)
        session.deliver({"id": 1})
        waiter.join(5)
        self.assertEqual(result["res"], {"id": 1, "delivered": True})

    def test_events_returns_new_page_data_and_wakes_on_notify(self):
        version = catalog.data_version(self.dir)
        result = {}
        waiter = threading.Thread(target=lambda: result.setdefault("ev", self.session.events({"version": version})))
        waiter.start()
        time.sleep(0.05)
        self.session.annotate({"ops": [{"op": "summary", "text": "суть"}]})
        waiter.join(5)
        self.assertEqual(result["ev"]["data"]["ann"]["summary"], "суть")
        self.assertEqual(self.session.events({"version": version})["data"]["ann"]["summary"], "суть")

    def test_edit_and_cancel_allowed_only_before_delivery(self):
        self.session.message(MESSAGE)
        self.session.message({**MESSAGE, "text": "а тут?"})
        self.assertEqual(self.session.edit({"id": 1, "text": "зачем так?"}), {})
        self.assertEqual(self.session.cancel({"id": 2}), {})
        self.assertEqual(self.session.cancel({"id": 2}), {})  # Повторная отмена идемпотентна
        self.assertEqual([m["text"] for m in self.session.journal.active_messages()], ["зачем так?"])

        self.session.deliver({"id": 1})
        for action, body in (("edit", {"id": 1, "text": "ещё"}), ("cancel", {"id": 1})):
            with self.assertRaisesRegex(ValueError, "агент уже получил"):
                self.session.dispatch(action, body)

    def test_resolve_accepts_int_and_external_id_and_refuses_bad(self):
        self.assertEqual(self.session.resolve({"id": 1, "status": "resolved"}), {})
        self.assertEqual(catalog.read_resolved(self.dir), {1: "resolved"})
        catalog.write_threads(self.dir, [{"external_id": "gh:1", "messages": []}])
        self.session.resolve({"id": "gh:1", "status": "resolved"})
        self.assertEqual(catalog.read_resolved(self.dir), {1: "resolved", "gh:1": "resolved"})
        self.session.resolve({"id": "gh:1", "status": "open"})
        self.assertEqual(catalog.read_resolved(self.dir), {1: "resolved", "gh:1": "open"})

        for body in ({"id": 1, "status": "done"}, {"id": 0, "status": "open"}, {"id": "x", "status": "open"}):
            with self.assertRaises(ValueError):
                self.session.resolve(body)

    def test_annotate_returns_ids_and_refuses_bad_pack(self):
        res = self.session.annotate(
            {
                "ops": [
                    {"op": "summary", "text": "суть"},
                    {"op": "comment", "path": "a.py", "side": "new", "line": 2, "text": "порт"},
                ]
            }
        )
        self.assertEqual(res["ids"], [1, 2])
        with self.assertRaises(catalog.AnnotateError) as e:
            self.session.annotate({"ops": [{"op": "comment", "path": "нет.py", "side": "new", "line": 1, "text": "x"}]})
        self.assertTrue(e.exception.violations)

    def test_ask_withdraw_and_delete(self):
        asked = self.session.ask({"text": "так задумано?"})
        self.assertEqual((asked["id"], asked["text"]), (1, "так задумано?"))
        self.assertEqual(self.session.withdraw({"id": 1}), {"question": 1})
        asked = self.session.ask({"text": "и ещё?"})
        self.assertEqual(self.session.delete({"id": asked["id"]}), {"deleted": 2})
        self.assertEqual(self.session.journal.human_messages(), [])

    def test_reply_checks_feedback_and_closes_only_target(self):
        self.session.message(MESSAGE)
        self.session.message({**MESSAGE, "text": "а тут?"})
        self.session.deliver({"id": 2})
        replied = self.session.reply({"id": 2, "text": "ответ"})
        self.assertEqual((replied["id"], replied["replied"]), (3, 2))

        feedback_msg = self.session.message({"kind": "feedback", "text": "не работает кнопка"})
        self.session.deliver({"id": feedback_msg["id"]})
        with self.assertRaisesRegex(ValueError, "4 096 байт"):
            self.session.reply({"id": feedback_msg["id"], "text": "я" * 700})

    def test_reply_to_unknown_or_deleted_message_fails(self):
        self.session.ask({"text": "вопрос?"})
        self.session.delete({"id": 1})
        for num in (7, 1):
            with self.assertRaisesRegex(ValueError, f"нет сообщения #{num} или оно удалено"):
                self.session.reply({"id": num, "text": "ответ"})

    def test_reanalyze_clears_page_and_keeps_numbering(self):
        ann = self.session.annotate(
            {
                "ops": [
                    {"op": "summary", "text": "старое summary"},
                    {"op": "groups", "groups": [{"title": "G", "description": "старое", "files": [{"path": "a.py"}]}]},
                ]
            }
        )
        self.assertEqual(ann["ids"], [1, 2])
        self.session.message(MESSAGE)
        self.session.deliver({"id": 3})
        version = catalog.data_version(self.dir)

        request = self.session.message({"kind": "reanalyze", "snapshot": "h"})
        self.assertEqual(request, {"id": 4, "delivered": False})
        ev = self.session.events({"version": version})
        self.assertEqual(ev["data"]["ann"]["summary"], "")
        self.assertEqual(ev["data"]["discussions"], [])

        fresh = self.session.annotate({"ops": [{"op": "summary", "text": "новое summary"}]})
        self.assertEqual(fresh["ids"], [5])

    def test_previous_agent_alive_does_not_count_and_fresh_does(self):
        alive = os.path.join(self.dir, "agent.alive")
        with open(alive, "a"):
            os.utime(alive, (time.time() - 60, time.time() - 60))
        session = self.make_session()
        self.assertFalse(session.alive({"tab": "t1"})["listening"])
        catalog.touch_alive(self.dir)
        self.assertTrue(session.alive({"tab": "t1"})["listening"])

    def test_stop_marks_session_and_calls_on_stop(self):
        calls = []
        session = self.make_session(on_stop=lambda: calls.append(True))
        self.assertEqual(session.dispatch("stop", {}), {})
        self.assertTrue(session.stopped)
        self.assertEqual(calls, [])
        session.shutdown()
        self.assertEqual(calls, [True])

    def test_open_reports_browser_absence_and_failure(self):
        session = self.make_session()
        self.assertEqual(session.open({}), {"opened": False})

        session.open_window_fn = lambda url: (True, None)
        self.assertEqual(session.open({}), {"opened": True})

        session.open_window_fn = lambda url: (False, None)
        self.assertEqual(session.open({}), {"opened": False})

        session.open_window_fn = lambda url: (False, "не удалось открыть окно")
        self.assertEqual(
            session.open({}),
            {"opened": False, "error": "не удалось открыть окно", "log": catalog.log_file(self.dir)},
        )

    def test_dispatch_refuses_unknown_action(self):
        with self.assertRaises(ValueError):
            self.session.dispatch("nope", {})

    def test_force_refresh_notifies_page(self):
        calls = []
        session = self.make_session(refresh_fn=lambda: calls.append(True))
        session.refresh(force=True)
        self.assertEqual(calls, [True])

    def test_bye_forgets_tab_and_records_time(self):
        self.session.alive({"tab": "t1"})
        self.session.bye({"tab": "t1"})
        self.assertEqual(self.session.tabs, {})
        self.assertGreater(self.session.bye_at, 0)

    def test_refresh_threads_dispatches_and_wakes_page(self):
        with mock.patch(
            "session.refresh_external_threads", return_value={"threads": [{"id": "gh:1"}], "warning": None}
        ):
            res = self.session.dispatch("refresh-threads", {})
        self.assertEqual(res, {"threads": [{"id": "gh:1"}], "warning": None})

    def test_in_process_client_respects_stopped_and_stop_uses_client(self):
        client = client_mod.InProcessClient(self.session)
        self.assertEqual(
            client_mod.stop(self.dir, client=client, timings=self.timings), {"display": "сервер остановлен"}
        )
        self.assertTrue(self.session.stopped)
        with self.assertRaises(FileNotFoundError):
            client.post(self.dir, "alive", {"tab": "t1"}, wake=False)
        with self.assertRaises(ValueError):
            client_mod.stop(self.dir, client=client, timings=self.timings)


if __name__ == "__main__":
    unittest.main()
