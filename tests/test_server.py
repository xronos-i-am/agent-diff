"""Сервер страницы и --next: когда агент слушает, когда сервер гаснет, что нового у страницы,
и живой обмен сообщением и ответом."""

import contextlib
import io
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from typing import ClassVar
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
# Паузы опроса сервера — ожидание без проверки: в тестах их нет, и подпроцессы наследуют переменную
os.environ.setdefault("AGENT_DIFF_POLL_SCALE", "0")
import catalog
from server import (
    DELIVER_WAIT,
    ENV,
    EVENTS_WAIT,
    LISTEN_TTL,
    NO_AGENT_IDLE,
    TAB_TTL,
    WINDOW_IDLE,
    listening,
    next_messages,
    open_page,
    pending_events,
    send_reply,
    should_stop,
    stop,
    unanswered,
    wait_agent,
)

NOW = 1_000_000.0
TOOL = os.path.abspath(os.path.join(SCRIPTS, "agent-diff"))


class ListeningTest(unittest.TestCase):
    def test_fresh_agent_alive(self):
        self.assertTrue(listening(NOW, NOW - 1))

    def test_no_agent_alive(self):
        self.assertFalse(listening(NOW, None))

    def test_agent_answering_within_ttl_still_listens(self):
        # Между вызовами --next агент отвечает на прошлую пачку: сообщения ждут его в очереди
        self.assertTrue(listening(NOW, NOW - LISTEN_TTL + 1))

    def test_stale_agent_alive(self):
        self.assertFalse(listening(NOW, NOW - LISTEN_TTL - 1))


class ShouldStopTest(unittest.TestCase):
    IDLE = 30 * 60

    def test_open_tab_keeps_server(self):
        self.assertFalse(should_stop(NOW, NOW - 10 * self.IDLE, {"a": NOW - 60}, 0, True, self.IDLE))

    def test_silent_tab_counts_as_closed_after_ttl(self):
        started = NOW - 10 * self.IDLE
        self.assertFalse(should_stop(NOW, started, {"a": NOW - TAB_TTL - self.IDLE + 1}, 0, True, self.IDLE))
        self.assertTrue(should_stop(NOW, started, {"a": NOW - TAB_TTL - self.IDLE - 1}, 0, True, self.IDLE))

    def test_bye_starts_idle_count(self):
        started = NOW - 10 * self.IDLE
        self.assertFalse(should_stop(NOW, started, {}, NOW - self.IDLE + 1, True, self.IDLE))
        self.assertTrue(should_stop(NOW, started, {}, NOW - self.IDLE - 1, True, self.IDLE))

    def test_never_opened_waits_from_start(self):
        self.assertFalse(should_stop(NOW, NOW - self.IDLE + 1, {}, 0, True, self.IDLE))
        self.assertTrue(should_stop(NOW, NOW - self.IDLE - 1, {}, 0, True, self.IDLE))

    def test_without_agent_stops_sooner(self):
        self.assertTrue(should_stop(NOW, NOW - NO_AGENT_IDLE - 1, {}, 0, False, self.IDLE))
        self.assertFalse(should_stop(NOW, NOW - NO_AGENT_IDLE - 1, {}, 0, True, self.IDLE))

    def test_open_tab_keeps_server_without_agent(self):
        self.assertFalse(should_stop(NOW, NOW - 10 * self.IDLE, {"a": NOW - 60}, 0, False, self.IDLE))

    def test_closed_window_stops_after_window_idle(self):
        started = NOW - 10 * self.IDLE
        self.assertFalse(should_stop(NOW, started, {}, NOW - WINDOW_IDLE + 1, True, self.IDLE, True))
        self.assertTrue(should_stop(NOW, started, {}, NOW - WINDOW_IDLE - 1, True, self.IDLE, True))

    def test_closed_window_with_open_tab_keeps_server(self):
        # Окно ушло в уже запущенный Chrome того же профиля, и его процесс вышел сразу, а вкладка жива
        self.assertFalse(should_stop(NOW, NOW - 10 * self.IDLE, {"a": NOW - 60}, 0, True, self.IDLE, True))


class WaitAgentTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.alive = os.path.join(self.dir, "agent.alive")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def touch(self, mtime=None):
        with open(self.alive, "a"):
            os.utime(self.alive, None if mtime is None else (mtime, mtime))

    def test_agent_appears(self):
        threading.Timer(0.2, self.touch).start()
        started = time.time()
        self.assertTrue(wait_agent(self.dir, started - 1, 5))
        self.assertLess(time.time() - started, 2)

    def test_old_agent_alive_does_not_count(self):
        self.touch(time.time() - 60)
        self.assertFalse(wait_agent(self.dir, time.time() - 1, 0.05))

    def test_no_agent_times_out(self):
        self.assertFalse(wait_agent(self.dir, time.time(), 0.05))


class PendingEventsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump({"title": "t", "files": []}, f)
        with open(os.path.join(self.dir, "feedback.jsonl"), "w") as f:
            f.write(json.dumps({"id": 1, "text": "зачем?"}) + "\n")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def write_ann(self, text):
        with open(os.path.join(self.dir, "annotations.json"), "w") as f:
            f.write(text)

    def test_nothing_new(self):
        self.assertEqual(pending_events(self.dir, 0, catalog.data_version(self.dir)), {})

    def test_replies_after_cursor(self):
        catalog.add_reply(self.dir, 1, "первый")
        catalog.add_reply(self.dir, 1, "второй")
        ev = pending_events(self.dir, 1, catalog.data_version(self.dir))
        self.assertEqual(ev, {"replies": [{"id": 1, "text": "второй"}], "cursor": 2})

    def test_unfinished_reply_line_waits(self):
        with open(os.path.join(self.dir, "replies.jsonl"), "w") as f:
            f.write('{"id": 1, "te')
        self.assertEqual(pending_events(self.dir, 0, catalog.data_version(self.dir)), {})

    def test_reply_to_unknown_message(self):
        with self.assertRaises(ValueError):
            catalog.add_reply(self.dir, 2, "ответ")

    def test_new_annotation(self):
        old = catalog.data_version(self.dir)
        self.write_ann('{"summary": "суть", "groups": []}')
        ev = pending_events(self.dir, 0, old)
        self.assertEqual(ev["data"]["ann"]["summary"], "суть")
        self.assertEqual(ev["data"]["version"], catalog.data_version(self.dir))
        self.assertEqual(pending_events(self.dir, 0, ev["data"]["version"]), {})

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
        first = pending_events(self.dir, 0, "0")["data"]["files"]
        self.assertEqual([f["new"] for f in first], ["a", "b"])
        again = pending_events(self.dir, 0, "0", [first[0]["key"]])["data"]["files"]
        self.assertEqual(again, [{"key": first[0]["key"]}, first[1]])

    def test_annotation_being_written_waits(self):
        self.write_ann('{"summary": ')
        self.assertEqual(pending_events(self.dir, 0, "0"), {})


class ExchangeTest(unittest.TestCase):
    """Настоящие --serve, --next и --reply: сообщение доходит, ответ ждёт следующих, --next выходит вслед за сервером."""

    MESSAGE: ClassVar[dict] = {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "x = 1", "text": "зачем?"}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump({"title": "t", "files": []}, f)
        # Поддельный Chrome записывает свои аргументы вместо окна
        self.bin = tempfile.mkdtemp()
        self.chrome_args = os.path.join(self.bin, "args")
        chrome = os.path.join(self.bin, "google-chrome")
        with open(chrome, "w") as f:
            f.write(f'#!/bin/sh\nprintf "%s\\n" "$@" > {self.chrome_args}\n')
        os.chmod(chrome, 0o755)
        env = self.env = {**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"]}
        self.server = subprocess.Popen(
            [sys.executable, "-B", TOOL, "--serve", self.dir, "--foreground", "--no-open"],
            stdout=subprocess.PIPE,
            text=True,
            env=env,
        )
        payload = json.loads(self.server.stdout.readline())
        self.assertIn("страница: ", payload["display"])
        self.assertIn(payload["url"], payload["display"])
        self.url = payload["url"]
        self.procs = [self.server]

    def tearDown(self):
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()
            for f in (p.stdin, p.stdout):
                if f:
                    f.close()
        shutil.rmtree(self.dir)
        shutil.rmtree(self.bin)

    def tool(self, *args):
        p = subprocess.Popen(
            [sys.executable, "-B", TOOL, *args],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        self.procs.append(p)
        return p

    def next_(self):
        """Запускает --next и ждёт, пока он начнёт слушать: сообщение, пришедший раньше, он получил бы и так."""
        started = time.time()
        p = self.tool("--next", self.dir)
        self.assertTrue(wait_agent(self.dir, started, 10))
        return p

    def post(self, action, body):
        req = urllib.request.Request(self.url + action, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=max(DELIVER_WAIT, EVENTS_WAIT) + 5) as r:
            return json.load(r)

    def queue(self, *messages):
        """Сообщения, пришедшие, пока агент не ждал: сервер дописал их в feedback.jsonl."""
        with open(os.path.join(self.dir, "feedback.jsonl"), "a") as f:
            f.writelines(json.dumps(n, ensure_ascii=False) + "\n" for n in messages)

    def test_output_contract(self):
        # Вывод --next читает агент: смена формата блока ломает разбор молча
        nxt = self.next_()
        self.assertEqual(self.post("message", self.MESSAGE), {"id": 1, "delivered": True})
        out, _ = nxt.communicate(timeout=5)
        self.assertEqual(nxt.returncode, 0)
        payload = json.loads(out)
        self.assertEqual(
            payload["display"],
            "\n".join(
                [
                    "◆ agent-diff #1 · a.py new:3",
                    "  │ x = 1",
                    "  комментарий: зачем?",
                    f"  ответ — текст в stdin: {TOOL} --reply {self.dir} 1",
                    (
                        f"ждать следующих: ответ на последнее сообщение ждёт сам, а без строки «ответ — текст в stdin» — "
                        f"{TOOL} --next {self.dir}"
                    ),
                ]
            ),
        )
        self.assertEqual(
            payload["messages"],
            [
                {
                    "id": 1,
                    "path": "a.py",
                    "side": "new",
                    "start": 3,
                    "end": 3,
                    "code": "x = 1",
                    "comment": "зачем?",
                    "reply_cmd": f"{TOOL} --reply {self.dir} 1",
                }
            ],
        )
        self.assertEqual(payload["state"], "messages")
        self.assertEqual(payload["next_cmd"], f"{TOOL} --next {self.dir}")
        self.assertEqual(self.post("alive", {"tab": "t1"}), {"listening": True, "delivered": 1})

    def test_queued_messages_come_in_one_batch(self):
        self.queue({"id": 1, **self.MESSAGE}, {"id": 2, **self.MESSAGE, "start": 7, "end": 9, "text": "а тут?"})
        payload = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])
        self.assertEqual([f["id"] for f in payload["messages"]], [1, 2])
        self.assertIn("◆ agent-diff #1 · a.py new:3\n", payload["display"])
        self.assertIn("◆ agent-diff #2 · a.py new:7–9\n", payload["display"])
        self.assertEqual(self.post("alive", {"tab": "t1"})["delivered"], 2)

    def test_next_without_messages_times_out(self):
        payload = next_messages(self.dir, wait=0.05)
        self.assertEqual(
            payload,
            {
                "state": "empty",
                "messages": [],
                "display": f"сообщений нет — ждать дальше: {TOOL} --next {self.dir} --wait 0.05",
                "next_cmd": f"{TOOL} --next {self.dir} --wait 0.05",
            },
        )

    def test_wait_carries_into_printed_commands(self):
        # Фоновый --next с длинным ожиданием не скатывается к короткому через команды из своего вывода
        started = time.time()
        nxt = self.tool("--next", self.dir, "--wait", "540")
        self.assertTrue(wait_agent(self.dir, started, 10))
        self.assertEqual(self.post("message", self.MESSAGE)["id"], 1)
        payload = json.loads(nxt.communicate(timeout=5)[0])
        self.assertIn(f"  ответ — текст в stdin: {TOOL} --reply {self.dir} 1 --wait 540\n", payload["display"])
        self.assertEqual(payload["next_cmd"], f"{TOOL} --next {self.dir} --wait 540")
        self.assertEqual(payload["messages"][0]["reply_cmd"], f"{TOOL} --reply {self.dir} 1 --wait 540")

    def test_wait_needs_next_or_reply_and_positive_seconds(self):
        for args in (("--wait", "60"), ("--next", self.dir, "--wait", "0")):
            p = self.tool(*args)
            p.communicate(timeout=5)
            self.assertEqual(p.returncode, 2, args)

    def test_new_next_takes_over_waiting(self):
        first = self.next_()
        second = self.next_()
        payload = json.loads(first.communicate(timeout=5)[0])
        self.assertEqual(payload["state"], "superseded")
        self.assertEqual(
            payload["display"], "ожидание перешло к новому вызову --next или --reply: этот вышел, звать заново не нужно"
        )
        self.assertIsNone(payload["next_cmd"])
        self.assertEqual(self.post("message", self.MESSAGE), {"id": 1, "delivered": True})
        payload = json.loads(second.communicate(timeout=5)[0])
        self.assertTrue(payload["display"].startswith("◆ agent-diff #1 · a.py new:3\n"), payload["display"])

    def test_next_notices_killed_server(self):
        self.server.kill()
        self.server.wait(timeout=5)
        url_file = os.path.join(self.dir, "server.url")
        self.assertTrue(os.path.exists(url_file))
        payload = next_messages(self.dir, wait=0.05)
        self.assertEqual(payload["state"], "done")
        self.assertEqual(payload["display"], "разбор окончен: сервер страницы погас")
        self.assertFalse(os.path.exists(url_file))

    def test_next_keeps_url_when_loopback_fails_while_server_is_alive(self):
        # Изолированный loopback в песочнице: HTTP на 127.0.0.1 отказывает, но живой сервер держит замок в каталоге
        url_file = os.path.join(self.dir, "server.url")
        self.assertTrue(os.path.exists(url_file))
        with mock.patch.object(urllib.request, "urlopen", side_effect=ConnectionRefusedError):
            payload = next_messages(self.dir, wait=0.05)
        self.assertEqual(payload["state"], "empty")
        self.assertEqual(payload["display"], f"сообщений нет — ждать дальше: {TOOL} --next {self.dir} --wait 0.05")
        self.assertTrue(os.path.exists(url_file))

    def test_stop_stops_server_via_catalog_when_loopback_fails(self):
        with mock.patch.object(urllib.request, "urlopen", side_effect=ConnectionRefusedError):
            payload = stop(self.dir)
        self.assertEqual(payload, {"display": "сервер остановлен"})
        self.assertEqual(self.server.wait(timeout=5), 0)
        self.assertFalse(catalog.has_url(self.dir))

    def test_agent_alive_from_previous_server_does_not_count(self):
        alive = os.path.join(self.dir, "agent.alive")
        with open(alive, "a"):
            os.utime(alive, (time.time() - 60, time.time() - 60))
        self.assertFalse(self.post("alive", {"tab": "t1"})["listening"])

    def test_reply_to_last_message_waits_for_next(self):
        self.queue({"id": 1, **self.MESSAGE}, {"id": 2, **self.MESSAGE, "text": "а тут?"})
        self.tool("--next", self.dir).communicate(timeout=5)

        first = self.tool("--reply", self.dir, "1")
        payload = json.loads(first.communicate("потому что", timeout=5)[0])
        self.assertEqual(payload["replied"], 1)
        self.assertEqual(payload["state"], "waiting")
        self.assertEqual(
            payload["display"],
            "ответ на #1 на странице\nждут ответа: #2 — ответ на последнее ждёт следующих сообщений",
        )

        started = time.time()
        last = self.tool("--reply", self.dir, "2")
        last.stdin.write("и тут так же")
        last.stdin.close()
        self.assertTrue(wait_agent(self.dir, started, 10))
        self.assertEqual(self.post("message", {**self.MESSAGE, "text": "а здесь?"}), {"id": 3, "delivered": True})
        payload = json.loads(last.stdout.read())
        self.assertEqual(last.wait(timeout=5), 0)
        self.assertEqual(payload["replied"], 2)
        self.assertEqual(payload["state"], "messages")
        self.assertTrue(
            payload["display"].startswith("ответ на #2 на странице\n◆ agent-diff #3 · a.py new:3\n"), payload["display"]
        )

    def test_reply_reaches_waiting_page_and_survives_reload(self):
        nxt = self.next_()
        self.assertEqual(self.post("message", self.MESSAGE)["id"], 1)
        nxt.communicate(timeout=5)
        replier = self.tool("--reply", self.dir, "1")
        replier.stdin.write("чтобы `x` был задан")
        # Страница уже ждёт событий, когда агент отвечает
        threading.Timer(0.5, replier.stdin.close).start()
        started = time.time()
        ev = self.post("events", {"cursor": 0, "version": catalog.data_version(self.dir)})
        self.assertLess(time.time() - started, EVENTS_WAIT)
        self.assertEqual(ev, {"replies": [{"id": 1, "text": "чтобы `x` был задан"}], "cursor": 1})
        with urllib.request.urlopen(self.url, timeout=5) as r:
            page = r.read().decode()
        self.assertIn('"replies": [{"id": 1, "text": "чтобы `x` был задан"}]', page)
        self.assertIn('"text": "зачем?"', page)

    def test_resolve_endpoint_saves_status_and_page_sees_new_version(self):
        version = catalog.data_version(self.dir)
        self.assertEqual(self.post("resolve", {"id": "h:1", "status": "resolved"}), {})
        self.assertEqual(catalog.read_resolved(self.dir), {"h:1": "resolved"})
        ev = self.post("events", {"cursor": 0, "version": version})
        self.assertEqual(ev["data"]["version"], catalog.data_version(self.dir))

    def test_resolve_endpoint_refuses_bad_status(self):
        req = urllib.request.Request(
            self.url + "resolve",
            json.dumps({"id": "h:1", "status": "done"}).encode(),
            {"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 400)
        e.exception.close()
        self.assertEqual(catalog.read_resolved(self.dir), {})

    def test_status_does_not_reach_agent(self):
        self.queue({"id": 1, **self.MESSAGE})
        self.post("resolve", {"id": "h:1", "status": "resolved"})
        out = json.loads(self.next_().communicate(timeout=5)[0])["display"]
        self.assertIn("◆ agent-diff #1", out)
        self.assertNotIn("status", out)
        self.assertNotIn("решено", out)
        self.assertEqual(unanswered(self.dir), [1])

    def test_edit_and_cancel_reach_agent_only_before_delivery(self):
        self.queue({"id": 1, **self.MESSAGE}, {"id": 2, **self.MESSAGE, "text": "а тут?"})
        self.assertEqual(self.post("edit", {"id": 1, "text": "зачем так?"}), {})
        self.assertEqual(self.post("cancel", {"id": 2}), {})
        payload = json.loads(self.next_().communicate(timeout=5)[0])
        self.assertEqual([f["id"] for f in payload["messages"]], [1])
        self.assertIn("комментарий: зачем так?", payload["display"])
        self.assertEqual(unanswered(self.dir), [1])

    def test_canceled_message_is_skipped_and_does_not_wait_for_answer(self):
        self.queue({"id": 1, **self.MESSAGE}, {"id": 2, **self.MESSAGE, "text": "а тут?"})
        self.assertEqual(self.post("cancel", {"id": 1}), {})
        # Повторная отмена того же сообщения — не ошибка: двойной клик не даёт красного тоста
        self.assertEqual(self.post("cancel", {"id": 1}), {})
        payload = json.loads(self.next_().communicate(timeout=5)[0])
        self.assertEqual([f["id"] for f in payload["messages"]], [2])
        self.assertEqual(self.post("alive", {"tab": "t1"})["delivered"], 2)
        self.assertEqual(unanswered(self.dir), [2])

    def test_cancel_and_edit_need_positive_message_number(self):
        for body in ({"id": 0}, {"id": "1"}, {"id": True}, {}):
            req = urllib.request.Request(
                self.url + "cancel", json.dumps(body).encode(), {"Content-Type": "application/json"}
            )
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=5)
            with e.exception:
                self.assertEqual(e.exception.code, 400)
                self.assertEqual(json.loads(e.exception.read().decode())["error"], "нет номера сообщения")

    def test_edit_and_cancel_are_refused_after_delivery(self):
        self.queue({"id": 1, **self.MESSAGE})
        self.next_().communicate(timeout=5)
        for action, body in (("edit", {"id": 1, "text": "ещё"}), ("cancel", {"id": 1})):
            req = urllib.request.Request(
                self.url + action, json.dumps(body).encode(), {"Content-Type": "application/json"}
            )
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=5)
            with e.exception:
                self.assertEqual(e.exception.code, 400)
                self.assertIn("агент уже получил", json.loads(e.exception.read().decode())["error"])
        self.assertEqual(catalog.read_messages(self.dir)[0]["text"], "зачем?")

    def test_cancel_of_unknown_message_is_refused(self):
        req = urllib.request.Request(
            self.url + "cancel", json.dumps({"id": 7}).encode(), {"Content-Type": "application/json"}
        )
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        with e.exception:
            self.assertEqual(e.exception.code, 400)
            self.assertIn("нет сообщения #7", json.loads(e.exception.read().decode())["error"])

    def annotate(self, *comments, summary="s"):
        with open(catalog.annotations_file(self.dir), "w") as f:
            json.dump({"summary": summary, "comments": list(comments)}, f)

    def test_reply_to_agent_comment_names_comment_by_id(self):
        self.annotate({"id": "port", "file": 0, "side": "new", "line": 3, "text": "порт сменился\nс 8080 на 8000"})
        self.queue(
            {"id": 1, "path": "a.py", "side": "new", "start": 3, "end": 3, "text": "а клиенты?", "thread": "a:port"}
        )
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        block = out.split("◆ agent-diff #1")[1]
        self.assertTrue(block.startswith(" · ответ на комментарий a:port · a.py new:3\n"), block)
        self.assertIn("  твой комментарий:\n  🤖 порт сменился\n  🤖 с 8080 на 8000\n", block)
        self.assertIn("комментарий: а клиенты?", block)
        self.assertNotIn("твой последний ответ", block)

    def test_reply_to_agent_comment_shows_last_answer_and_no_none(self):
        self.annotate({"id": "port", "file": 0, "side": "new", "line": 3, "text": "порт"})
        self.queue({"id": 1, "text": "а клиенты?", "thread": "a:port"})
        catalog.add_reply(self.dir, 1, "из окружения")
        self.queue({"id": 2, "text": "точно?", "thread": "a:port"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        block = out.split("◆ agent-diff #2")[1]
        self.assertTrue(block.startswith(" · ответ на комментарий a:port\n"), block)
        self.assertIn("  твой последний ответ в треде:\n  🤖 из окружения", block)
        self.assertNotIn("None", out)

    def test_reply_to_agent_comment_old_side_and_long_text(self):
        self.annotate({"id": "gone", "file": 0, "side": "old", "line": 2, "text": "\n".join(f"s{i}" for i in range(8))})
        self.queue({"id": 1, "path": "a.py", "side": "old", "start": 2, "end": 2, "text": "?", "thread": "a:gone"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn("ответ на комментарий a:gone · a.py old:2\n", out)
        self.assertIn("  🤖 s4\n  🤖 … ещё 3 строк — ", out)

    def test_reply_to_agent_question_names_question_by_id(self):
        catalog.add_question(self.dir, "так задумано?\nили случайно?")
        self.queue({"id": 1, "text": "намеренно", "thread": "q:1"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        block = out.split("◆ agent-diff #1")[1]
        self.assertTrue(block.startswith(" · ответ на вопрос q:1\n"), block)
        self.assertIn("  твой вопрос:\n  🤖 так задумано?\n  🤖 или случайно?\n", block)
        self.assertIn("комментарий: намеренно", block)
        self.assertIn("--reply", block)
        self.assertNotIn("None", out)

    def test_reply_to_agent_question_names_anchor_and_last_answer(self):
        catalog.add_question(self.dir, "проверка удалена случайно?")
        self.queue({"id": 1, "path": "a.py", "side": "old", "start": 2, "end": 2, "text": "нет", "thread": "q:1"})
        catalog.add_reply(self.dir, 1, "тогда верну")
        self.queue({"id": 2, "path": "a.py", "side": "old", "start": 2, "end": 2, "text": "верни", "thread": "q:1"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn("◆ agent-diff #1 · ответ на вопрос q:1 · a.py old:2\n", out)
        block = out.split("◆ agent-diff #2")[1]
        self.assertIn("  твой последний ответ в треде:\n  🤖 тогда верну", block)

    def test_reply_to_missing_agent_question_says_so(self):
        self.queue({"id": 1, "text": "?", "thread": "q:7"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn("тред q:7 не найден в", out)
        self.assertIn("комментарий: ?", out)

    def test_answers_to_two_questions_arrive_separately_once(self):
        catalog.add_question(self.dir, "первый?")
        catalog.add_question(self.dir, "второй?")
        self.queue({"id": 1, "text": "да", "thread": "q:2"}, {"id": 2, "text": "нет", "thread": "q:1"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn("#1 · ответ на вопрос q:2\n  твой вопрос:\n  🤖 второй?", out)
        self.assertIn("#2 · ответ на вопрос q:1\n  твой вопрос:\n  🤖 первый?", out)
        self.assertEqual(catalog.read_delivered(self.dir), 2)
        again = next_messages(self.dir, wait=0.05)
        self.assertEqual(again["state"], "empty")
        self.assertNotIn("◆ agent-diff", again["display"])

    def test_reply_to_missing_agent_comment_says_so(self):
        self.annotate({"id": "other", "file": 0, "side": "new", "line": 1, "text": "чужой"})
        self.queue(
            {"id": 1, "path": "a.py", "side": "new", "start": 3, "end": 3, "text": "а клиенты?", "thread": "a:port"}
        )
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn("тред a:port не найден в", out)
        self.assertNotIn("чужой", out)
        self.assertIn("комментарий: а клиенты?", out)

    def test_reply_to_summary_prints_summary_text_and_empty_summary_says_missing(self):
        self.annotate(summary="суть MR\nвторая строка")
        self.queue({"id": 1, "text": "уточни", "thread": "a:summary"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        block = out.split("◆ agent-diff #1")[1]
        self.assertTrue(block.startswith(" · ответ на комментарий a:summary\n"), block)
        self.assertIn("  твой комментарий:\n  🤖 суть MR\n  🤖 вторая строка\n", block)
        self.assertIn("комментарий: уточни", block)
        self.assertNotIn("None", out)

        self.annotate(summary="")
        self.queue({"id": 2, "text": "ещё", "thread": "a:summary"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn("тред a:summary не найден в", out)
        self.assertIn("комментарий: ещё", out)

    def test_reply_to_group_description_names_group_and_its_text(self):
        with open(catalog.annotations_file(self.dir), "w") as f:
            json.dump(
                {
                    "summary": "",
                    "groups": [{"id": "cli", "title": "CLI", "description": "новый флаг\nвторая строка", "files": []}],
                },
                f,
            )
        self.queue({"id": 1, "text": "почему?", "thread": "g:cli"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        block = out.split("◆ agent-diff #1")[1]
        self.assertTrue(block.startswith(" · ответ на описание группы g:cli\n"), block)
        self.assertIn("  твоё описание группы:\n  🤖 новый флаг\n  🤖 вторая строка\n", block)
        self.assertIn("комментарий: почему?", block)

    def test_thread_reply_shows_last_agent_answer_instead_of_code(self):
        self.queue({"id": 1, **self.MESSAGE})
        catalog.add_reply(self.dir, 1, "старый ответ")
        catalog.add_reply(self.dir, 1, "чтобы `x` был задан")
        self.queue({"id": 2, **self.MESSAGE, "text": "а если нет?", "thread": 1})

        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        thread_block = out.split("◆ agent-diff #2")[1]
        self.assertTrue(thread_block.startswith(" · ответ в треде #1 · a.py new:3"), thread_block)
        self.assertIn("  🤖 чтобы `x` был задан", thread_block)
        self.assertNotIn("старый ответ", thread_block)
        self.assertNotIn("x = 1", thread_block)
        self.assertIn("комментарий: а если нет?", thread_block)

    def test_thread_reply_without_lines_has_no_line_number(self):
        # Файл сообщения удалён между снимками: onto.message обнулил строки, а ответ в его треде пришёл с start: null
        self.queue({"id": 1, **self.MESSAGE})
        catalog.add_reply(self.dir, 1, "ответ")
        self.queue(
            {
                "id": 2,
                **self.MESSAGE,
                "start": None,
                "end": None,
                "text": "а теперь?",
                "thread": 1,
                "snapshot": "0123456789abcdef",
            }
        )

        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        thread_block = out.split("◆ agent-diff #2")[1]
        self.assertTrue(thread_block.startswith(" · ответ в треде #1 · a.py new · снимок 0123456789\n"), thread_block)
        self.assertNotIn("None", out)

    def test_feedback_block_names_kind_and_text(self):
        self.queue({"id": 1, "kind": "feedback", "text": "не работает кнопка «Фидбек»"})
        payload = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])
        self.assertEqual(
            payload["display"].split("\nждать")[0],
            "\n".join(
                [
                    "◆ agent-diff #1 · фидбек",
                    "  комментарий: не работает кнопка «Фидбек»",
                    f"  ответ — текст в stdin: {TOOL} --reply {self.dir} 1",
                ]
            ),
        )
        self.assertEqual(payload["messages"][0]["kind"], "feedback")
        self.assertIsNone(payload["messages"][0]["path"])

    def test_feedback_thread_names_kind_without_path_or_none(self):
        self.queue({"id": 1, "kind": "feedback", "text": "не работает кнопка"})
        catalog.add_reply(self.dir, 1, "### Что делали\nнажал кнопку")
        self.queue({"id": 2, "text": "и ещё вот это", "thread": 1})
        payload = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])
        out = payload["display"]
        block = out.split("◆ agent-diff #2")[1]
        self.assertTrue(block.startswith(" · фидбек · ответ в треде #1\n"), block)
        self.assertIn("  твой последний ответ в треде:\n  🤖 ### Что делали", block)
        self.assertNotIn("None", out)
        self.assertEqual([f.get("kind") for f in payload["messages"]], ["feedback", "feedback"])

    def test_feedback_draft_too_long_for_issue_url_is_refused_before_writing(self):
        self.queue({"id": 1, "kind": "feedback", "text": "не работает кнопка"})
        body = "я" * 700
        with self.assertRaises(ValueError) as e:
            send_reply(self.dir, 1, body, wait=0.05)
        m = re.fullmatch(r"ссылка ([\d ]+) из 4 096 байт — сократи на ([\d ]+)", str(e.exception))
        self.assertIsNotNone(m, str(e.exception))
        size, shrink = (int(part.replace(" ", "")) for part in m.groups())
        self.assertGreater(size, 4096)
        self.assertEqual(size - shrink, 4096)
        self.assertEqual(catalog.read_replies(self.dir), [])

    def test_feedback_draft_that_fits_is_written(self):
        self.queue({"id": 1, "kind": "feedback", "text": "не работает кнопка"})
        payload = send_reply(self.dir, 1, "### Что получилось\nничего", wait=0.05)
        self.assertEqual(payload["replied"], 1)
        self.assertEqual(catalog.read_replies(self.dir), [{"id": 1, "text": "### Что получилось\nничего"}])

    def test_reanalysis_and_snapshot_reach_agent(self):
        self.queue({"id": 1, **self.MESSAGE, "snapshot": "0123456789abcdef"}, {"id": 2, "kind": "reanalyze"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn("◆ agent-diff #1 · a.py new:3 · снимок 0123456789\n", out)
        # Просьба без комментария: строки ответа у неё нет, следом идёт строка ожидания
        self.assertIn(
            "◆ agent-diff #2 · повторный анализ\n  человек просит разобрать рабочее дерево заново\nждать", out
        )

    def test_reanalysis_prints_prepare_command(self):
        # Аргументы первого --prepare агент восстанавливал бы по памяти: блок называет команду сам,
        # из параметров, которыми сервер снимает рабочее дерево
        root = os.path.join(self.dir, "мой репо")
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump(
                {
                    "title": "t",
                    "files": [],
                    "live": {"root": root, "base": "dev", "renames": 50, "min_lines": 5},
                },
                f,
            )
        self.queue({"id": 1, "kind": "reanalyze"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertEqual(
            out.split("\nждать")[0],
            "\n".join(
                [
                    "◆ agent-diff #1 · повторный анализ",
                    "  человек просит разобрать рабочее дерево заново",
                    f"  разобрать заново: cd '{root}' && {TOOL} -M 50 --min-lines 5 --prepare {self.dir}",
                ]
            ),
        )

    def test_reanalysis_command_skips_default_base(self):
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump(
                {
                    "title": "t",
                    "files": [],
                    "live": {"root": "/r", "base": None, "renames": 30, "min_lines": 3},
                },
                f,
            )
        self.queue({"id": 1, "kind": "reanalyze"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn(f"  разобрать заново: cd /r && {TOOL} -M 30 --min-lines 3 --prepare {self.dir}\n", out)

    def test_reanalysis_command_keeps_review_flag(self):
        with open(catalog.analysis_file(self.dir), "w") as f:
            json.dump(
                {
                    "title": "t",
                    "files": [],
                    "live": {"root": "/r", "renames": 30, "min_lines": 3, "review": True},
                },
                f,
            )
        self.queue({"id": 1, "kind": "reanalyze"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn(f"  разобрать заново: cd /r && {TOOL} -M 30 --min-lines 3 --prepare {self.dir} --review\n", out)

    def test_reanalysis_command_keeps_target(self):
        with open(catalog.analysis_file(self.dir), "w") as f:
            json.dump(
                {
                    "title": "t",
                    "files": [],
                    "live": {"root": "/r", "renames": 30, "min_lines": 3, "target": "HEAD~3..HEAD"},
                },
                f,
            )
        self.queue({"id": 1, "kind": "reanalyze"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn(
            f"  разобрать заново: cd /r && {TOOL} -M 30 --min-lines 3 --prepare {self.dir} 'HEAD~3..HEAD'\n", out
        )

    def test_reply_to_unknown_message_fails(self):
        r = subprocess.run(
            [sys.executable, "-B", TOOL, "--reply", self.dir, "7"],
            input="ответ",
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(r.returncode, 4)
        self.assertEqual(r.stderr.strip(), "agent-diff: нет сообщения #7; проверьте номер в выводе --next")

    def test_reply_without_number_or_text_fails_with_usage_code(self):
        for num, body in (("abc", "ответ"), ("1", "   ")):
            r = subprocess.run(
                [sys.executable, "-B", TOOL, "--reply", self.dir, num],
                input=body,
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r.returncode, 2)
            self.assertTrue(r.stderr.startswith("agent-diff: нужны номер сообщения и текст ответа в stdin"), r.stderr)

    def test_next_exits_after_server(self):
        nxt = self.next_()
        self.server.send_signal(signal.SIGTERM)
        self.assertEqual(self.server.wait(timeout=5), 0)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "server.url")))
        payload = json.loads(nxt.communicate(timeout=5)[0])
        self.assertEqual(nxt.returncode, 0)
        self.assertEqual((payload["state"], payload["display"]), ("done", "разбор окончен: страница закрыта"))

    def test_open_asks_server_for_window(self):
        r = subprocess.run(
            [sys.executable, "-B", TOOL, "--open", self.dir], capture_output=True, text=True, check=False
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["display"], f"страница: {self.url}")
        self.assertEqual(payload["url"], self.url)
        deadline = time.time() + 5
        while not os.path.exists(self.chrome_args) and time.time() < deadline:
            time.sleep(0.1)
        with open(self.chrome_args) as f:
            self.assertIn(f"--app={self.url}", f.read().split("\n"))

    def test_open_does_not_restart_live_server_when_loopback_fails(self):
        err = io.StringIO()
        with (
            mock.patch.object(urllib.request, "urlopen", side_effect=ConnectionRefusedError),
            contextlib.redirect_stderr(err),
        ):
            code, payload = open_page(self.dir)
        self.assertEqual((code, payload), (ENV, None))
        self.assertEqual(catalog.read_url(self.dir), self.url)
        self.assertIn(self.url, err.getvalue())
        self.assertIn("песочниц", err.getvalue())

    def test_open_after_server_stopped_restarts_it(self):
        self.server.send_signal(signal.SIGTERM)
        self.server.wait(timeout=5)
        r = subprocess.run(
            [sys.executable, "-B", TOOL, "--open", self.dir],
            capture_output=True,
            text=True,
            env=self.env,
            timeout=30,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        payload = json.loads(r.stdout)
        self.assertTrue(payload["restarted"])
        self.assertIn("страница: http://127.0.0.1:", payload["display"])
        self.assertIn(
            f"сервер страницы погас и запущен заново: --next вышел вместе с ним — ждать сообщений: "
            f"{TOOL} --next {self.dir}",
            payload["display"],
        )
        r = subprocess.run(
            [sys.executable, "-B", TOOL, "--stop", self.dir], capture_output=True, text=True, check=False
        )
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_post_without_token_is_rejected(self):
        base = self.url.rsplit("/", 2)[0] + "/"
        req = urllib.request.Request(base + "alive", b"{}", {"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        with e.exception:
            self.assertEqual(e.exception.code, 404)
            payload = json.loads(e.exception.read().decode())
            self.assertEqual(payload["error"], "нет такого адреса")
            self.assertTrue(payload["hint"])

    def test_post_invalid_json_returns_400_json(self):
        req = urllib.request.Request(self.url + "alive", b"{bad", {"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        with e.exception:
            self.assertEqual(e.exception.code, 400)
            payload = json.loads(e.exception.read().decode())
            self.assertIn("битый JSON запроса", payload["error"])
            self.assertTrue(payload["hint"])

    def test_get_with_invalid_annotations_shape_returns_503_json(self):
        with open(catalog.annotations_file(self.dir), "w") as f:
            json.dump({"groups": [{"files": [1]}]}, f)
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(self.url, timeout=10)
        with e.exception:
            self.assertEqual(e.exception.code, 503)
            payload = json.loads(e.exception.read().decode())
            self.assertIn("annotations.json", payload["error"])
            self.assertTrue(payload["hint"])


class StartTest(unittest.TestCase):
    """Фоновый --serve: выходит, когда сервер слушает порт, или с кодом ошибки и путём к логу; --stop его гасит."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.tool = os.path.join(SCRIPTS, "agent-diff")

    def tearDown(self):
        subprocess.run([sys.executable, "-B", self.tool, "--stop", self.dir], capture_output=True, check=False)
        shutil.rmtree(self.dir)

    def run_tool(self, *args, env=None):
        return subprocess.run(
            [sys.executable, "-B", self.tool, *args], capture_output=True, text=True, env=env, timeout=30, check=False
        )

    def make_chrome(self, body):
        """Фейковый google-chrome в PATH: его окружение — единственное, что нужно вызывающим."""
        bin_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bin_dir)
        chrome = os.path.join(bin_dir, "google-chrome")
        with open(chrome, "w") as f:
            f.write(f"#!/bin/sh\n{body}\n")
        os.chmod(chrome, 0o755)
        return {**os.environ, "PATH": bin_dir + os.pathsep + os.environ["PATH"]}

    def test_serve_returns_when_listening_and_stop_shuts_it(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        r = self.run_tool("--serve", self.dir, "--no-open")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        url = json.loads(r.stdout)["url"]
        with urllib.request.urlopen(url, timeout=5) as page:
            self.assertEqual(page.status, 200)
        r = self.run_tool("--stop", self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(catalog.has_url(self.dir))

    def test_serve_fails_when_server_crashes(self):
        r = self.run_tool("--serve", self.dir, "--no-open")
        self.assertEqual(r.returncode, 4)
        self.assertIn("map.json", r.stderr)
        self.assertIn(f"лог: {catalog.log_file(self.dir)}", r.stderr)
        self.assertFalse(catalog.has_url(self.dir))

    def test_serve_fails_on_busy_port(self):
        import socket

        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            s.listen(1)
            port = s.getsockname()[1]
            r = self.run_tool("--serve", self.dir, "--port", str(port), "--no-open")
        self.assertEqual(r.returncode, 3)
        self.assertIn(f"agent-diff: порт {port} занят; укажите другой --port или запустите без него", r.stderr)
        self.assertIn(f"лог: {catalog.log_file(self.dir)}", r.stderr)

    def old_catalog(self):
        """Каталог разметки версии, которая ещё не писала key и fresh в файлы разбора."""
        catalog.write_analysis(
            self.dir,
            {
                "title": "t",
                "head": "h",
                "files": [{"status": "M", "old": "a", "new": "a", "category": "read", "patch": ""}],
            },
            "",
            "",
        )

    def test_render_refuses_old_catalog(self):
        self.old_catalog()
        r = self.run_tool("--render", self.dir)
        self.assertEqual(r.returncode, 4)
        self.assertEqual(r.stderr.strip(), "agent-diff: каталог разметки старой версии — запустите --prepare заново")

    def test_serve_refuses_old_catalog(self):
        self.old_catalog()
        r = self.run_tool("--serve", self.dir, "--no-open")
        self.assertEqual(r.returncode, 4)
        self.assertEqual(
            r.stderr.strip(),
            "agent-diff: каталог разметки старой версии — запустите --prepare заново\n"
            f"лог: {catalog.log_file(self.dir)}",
        )
        self.assertFalse(catalog.has_url(self.dir))

    def test_stop_clears_url_of_killed_server(self):
        with open(os.path.join(self.dir, "server.url"), "w") as f:
            f.write("http://127.0.0.1:9/token/\n")
        r = self.run_tool("--stop", self.dir)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(r.stderr.strip(), "agent-diff: сервер страницы погас — server.url от него убран")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "server.url")))

    def test_stop_without_server_fails(self):
        r = self.run_tool("--stop", self.dir)
        self.assertEqual(r.returncode, 3)
        self.assertEqual(r.stderr.strip(), "agent-diff: сервер страницы погас")

    def test_serve_fails_when_browser_crashes_on_start(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        env = self.make_chrome('echo "chrome: no access to cache" >&2\nexit 1')
        r = self.run_tool("--serve", self.dir, env=env)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertNotIn("страница:", r.stdout)
        self.assertIn("chrome: no access to cache", r.stderr)
        self.assertIn("не удалось открыть окно браузера", r.stderr)
        self.assertIn(f"лог: {catalog.log_file(self.dir)}", r.stderr)
        self.assertFalse(catalog.has_url(self.dir))

    def test_serve_succeeds_when_browser_stays_open(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        pid_file = os.path.join(self.dir, "chrome.pid")
        env = self.make_chrome(f'echo $$ > {pid_file}\ntrap "exit 0" TERM\nwhile :; do sleep 1; done')
        r = self.run_tool("--serve", self.dir, env=env)
        try:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("страница: http://127.0.0.1:", json.loads(r.stdout)["display"])
            self.assertTrue(os.path.exists(pid_file))
        finally:
            if os.path.exists(pid_file):
                with open(pid_file) as f, contextlib.suppress(OSError):
                    os.kill(int(f.read().strip()), signal.SIGTERM)

    def test_serve_succeeds_without_browsers_in_path(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        empty = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, empty)
        os.symlink(shutil.which("git"), os.path.join(empty, "git"))
        env = {**os.environ, "PATH": empty}
        r = self.run_tool("--serve", self.dir, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        display = json.loads(r.stdout)["display"]
        self.assertIn("откройте адрес вручную", display)
        self.assertIn("страница: http://127.0.0.1:", display)

    def test_open_fails_when_browser_crashes(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        env = self.make_chrome('echo "chrome: display missing" >&2\nexit 1')
        s = self.run_tool("--serve", self.dir, "--no-open", env=env)
        self.assertEqual(s.returncode, 0, s.stdout + s.stderr)
        r = self.run_tool("--open", self.dir, env=env)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertNotIn("страница:", r.stdout)
        self.assertIn("chrome: display missing", r.stderr)
        self.assertIn(f"лог: {catalog.log_file(self.dir)}", r.stderr)
        self.assertTrue(catalog.has_url(self.dir))


if __name__ == "__main__":
    unittest.main()
