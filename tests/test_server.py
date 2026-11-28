"""Сервер страницы и --next: когда агент слушает, когда сервер гаснет, что нового у страницы,
и живой обмен сообщениями, ответами и аннотацией через единый HTTP-сервер."""

import base64
import contextlib
import http.client
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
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
    MAX_MESSAGE_BODY,
    NO_AGENT_IDLE,
    TAB_TTL,
    WINDOW_IDLE,
    listening,
    next_messages,
    open_page,
    pending_events,
    publish,
    refresh_external_threads,
    send_reply,
    should_stop,
    stop,
    unanswered,
    wait_agent,
)

NOW = 1_000_000.0
TOOL = os.path.abspath(os.path.join(SCRIPTS, "agent-diff"))
PATCH = "@@ -1,3 +1,3 @@\n line1\n-old2\n+new2\n line3\n"
# 1×1 PNG: сигнатура и структура настоящие, сервер их проверяет
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGP4DwQACfsD/fteaysAAAAASUVORK5CYII=")
IMAGE = {"url": f"data:image/png;base64,{base64.b64encode(PNG).decode()}", "mime": "image/png", "name": "shot.png"}


class ListeningTest(unittest.TestCase):
    def test_fresh_agent_alive(self):
        self.assertTrue(listening(NOW, NOW - 1))

    def test_no_agent_alive(self):
        self.assertFalse(listening(NOW, None))

    def test_agent_answering_within_ttl_still_listens(self):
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


class ExchangeTest(unittest.TestCase):
    """Настоящие --serve, --next, --reply, --annotate, --delete, --ask и --withdraw."""

    MESSAGE: ClassVar[dict] = {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "x = 1", "text": "зачем?"}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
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
        started = time.time()
        p = self.tool("--next", self.dir)
        self.assertTrue(wait_agent(self.dir, started, 10))
        return p

    def post(self, action, body):
        req = urllib.request.Request(self.url + action, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=max(DELIVER_WAIT, EVENTS_WAIT) + 5) as r:
            return json.load(r)

    def queue(self, *messages):
        """Отправляет сообщения через HTTP-сервер, пока агент не слушает."""
        with mock.patch("server.DELIVER_WAIT", 0.01):
            for m in messages:
                payload = {k: v for k, v in m.items() if k != "id"}
                self.post("message", payload)

    def test_refresh_threads_endpoint_imports_open_threads(self):
        m = catalog.read_analysis(self.dir)
        m["root"] = self.dir
        m["review"] = {"kind": "pr", "number": 1, "host": "github.com", "repo": "o/r"}
        catalog.write_analysis(self.dir, m, "", "")
        thread = {
            "data": {
                "repository": {
                    "pullRequest": {
                        "reviewThreads": {
                            "pageInfo": {"hasNextPage": False, "endCursor": None},
                            "nodes": [
                                {
                                    "id": "PRRT_1",
                                    "isResolved": False,
                                    "isOutdated": False,
                                    "path": "a.py",
                                    "line": 2,
                                    "originalLine": 2,
                                    "diffSide": "RIGHT",
                                    "subjectType": "LINE",
                                    "comments": {
                                        "nodes": [
                                            {
                                                "id": "c1",
                                                "databaseId": 11,
                                                "author": {"login": "rev", "__typename": "User"},
                                                "body": "почему?",
                                                "createdAt": "2026-01-01T00:00:00Z",
                                                "url": "u",
                                            }
                                        ]
                                    },
                                }
                            ],
                        }
                    }
                }
            }
        }
        gh = os.path.join(self.bin, "gh")
        with open(gh, "w") as f:
            f.write(f"#!/bin/sh\ncat <<'JSON'\n{json.dumps(thread)}\nJSON\n")
        os.chmod(gh, 0o755)

        self.assertEqual(
            self.post("refresh-threads", {}),
            {"added": 1, "updated": 0, "resolved": 0, "total": 1, "warning": None},
        )
        [stored] = catalog.read_threads(self.dir)
        self.assertEqual((stored["external_id"], stored["line"]), ("gh:PRRT_1", 2))

    def test_external_thread_resolve_and_next_context(self):
        m = catalog.read_analysis(self.dir)
        m["root"] = self.dir
        m["review"] = {"kind": "pr", "number": 1, "host": "github.com", "repo": "o/r"}
        catalog.write_analysis(self.dir, m, "", "")
        catalog.write_threads(
            self.dir,
            [
                {
                    "external_id": "gh:1",
                    "source": "github",
                    "url": "https://github.com/o/r/pull/1#c1",
                    "path": "a.py",
                    "side": "new",
                    "line": 2,
                    "outdated": False,
                    "resolved_externally": False,
                    "messages": [{"id": "1", "author": "rev", "body": "почему?", "created_at": "", "url": ""}],
                }
            ],
        )
        self.assertEqual(self.post("resolve", {"id": "gh:1", "status": "resolved"}), {})
        self.assertEqual(catalog.read_resolved(self.dir), {"gh:1": "resolved"})
        self.post("resolve", {"id": "gh:1", "status": "open"})

        nxt = self.next_()
        self.assertEqual(
            self.post("message", {"text": "что тут?", "external_id": "gh:1"}), {"id": 1, "delivered": True}
        )
        out, _ = nxt.communicate(timeout=5)
        payload = json.loads(out)
        self.assertEqual(payload["messages"][0]["external_id"], "gh:1")
        self.assertEqual(payload["messages"][0]["source"], "github")
        self.assertIn("внешний тред GitHub", payload["display"])
        self.assertIn("--publish", payload["display"])

    def test_output_contract(self):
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

    def test_fragment_replaces_code_in_block_and_comes_in_json(self):
        nxt = self.next_()
        self.post("message", {**self.MESSAGE, "start_col": 5, "end_col": 9, "fragment": "= 1"})
        out, _ = nxt.communicate(timeout=5)
        self.assertEqual(nxt.returncode, 0)
        payload = json.loads(out)
        self.assertEqual(
            payload["display"].split("\n")[:3],
            ["◆ agent-diff #1 · a.py new:3", "  │ = 1", "  комментарий: зачем?"],
        )
        self.assertEqual(
            {k: payload["messages"][0][k] for k in ("start_col", "end_col", "fragment", "code")},
            {"start_col": 5, "end_col": 9, "fragment": "= 1", "code": "x = 1"},
        )

    def test_image_message_saves_file_serves_it_and_next_reports_absolute_path(self):
        nxt = self.next_()
        payload = self.post("message", {**self.MESSAGE, "images": [IMAGE]})
        self.assertEqual(payload, {"id": 1, "delivered": True})
        out = json.loads(nxt.communicate(timeout=5)[0])
        image_path = os.path.join(self.dir, "images")
        names = os.listdir(image_path)
        self.assertEqual(len(names), 1)
        self.assertRegex(names[0], r"^[0-9a-f]{16}\.png$")
        self.assertIn(f"  изображения:\n  {os.path.join(image_path, names[0])}\n", out["display"])
        self.assertEqual(out["messages"][0]["images"], [os.path.join(image_path, names[0])])
        with open(os.path.join(image_path, names[0]), "rb") as f:
            self.assertEqual(f.read(), PNG)
        # Файл отдаёт сам сервер: тип по расширению, без угадывания браузером и с вечным кешем
        with urllib.request.urlopen(self.url + f"images/{names[0]}", timeout=5) as r:
            self.assertEqual(r.status, 200)
            self.assertEqual(r.headers["Content-Type"], "image/png")
            self.assertEqual(r.headers["X-Content-Type-Options"], "nosniff")
            self.assertIn("immutable", r.headers["Cache-Control"])
            self.assertEqual(r.read(), PNG)

    def test_image_only_message_waits_for_reply_and_edit_keeps_images(self):
        self.queue({"path": "a.py", "side": "new", "images": [IMAGE]})
        # Правка текста не трогает вложения и разрешает оставить текст пустым
        self.assertEqual(self.post("edit", {"id": 1, "text": ""}), {})
        payload = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])
        self.assertNotIn("комментарий:", payload["display"])
        self.assertIn("  изображения:\n", payload["display"])
        self.assertEqual(payload["messages"][0]["comment"], "")
        self.assertIn("reply_cmd", payload["messages"][0])
        self.assertEqual(unanswered(self.dir), [1])

        self.assertEqual(self.post("deliver", {"id": 1}), {"delivered": 1})
        self.assertEqual(next_messages(self.dir, wait=0.05)["state"], "empty")

    def test_feedback_images_reach_agent_and_get_absolute_paths(self):
        self.queue({"kind": "feedback", "text": "", "images": [IMAGE]})
        self.queue({"thread": 1, "text": "ещё вот тут", "images": [IMAGE]})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])
        self.assertIn("◆ agent-diff #1 · фидбек\n", out["display"])
        self.assertIn("изображения:", out["display"])
        self.assertEqual(len(out["messages"][0]["images"]), 1)
        self.assertIn("◆ agent-diff #2 · фидбек · ответ в треде #1\n", out["display"])
        self.assertEqual(len(out["messages"][1]["images"]), 1)

    def test_image_route_refuses_traversal_and_unknown_names(self):
        for path in ("images/../journal.jsonl", "images/%2e%2e%2fjournal.jsonl", "images/nope.png"):
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(self.url + path, timeout=5)
            with e.exception:
                self.assertEqual(e.exception.code, 404)
                e.exception.read()

    def test_message_over_body_limit_is_refused_before_reading(self):
        url = urllib.parse.urlparse(self.url)
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=5)
        try:
            conn.putrequest("POST", f"{url.path}message")
            conn.putheader("Content-Type", "application/json")
            conn.putheader("Content-Length", str(MAX_MESSAGE_BODY + 1))
            conn.endheaders()
            response = conn.getresponse()
            self.assertEqual(response.status, 413)
            body = json.loads(response.read())
            self.assertIn("слишком большое сообщение", body["error"])
        finally:
            conn.close()

    def test_queued_messages_come_in_one_batch(self):
        self.queue(self.MESSAGE, {**self.MESSAGE, "start": 7, "end": 9, "text": "а тут?"})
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
        url_file = os.path.join(self.dir, "server.url")
        self.assertTrue(os.path.exists(url_file))
        with mock.patch.object(urllib.request, "urlopen", side_effect=ConnectionRefusedError):
            payload = next_messages(self.dir, wait=0.05)
        self.assertEqual(payload["state"], "empty")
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

    def test_reply_closes_only_specific_target_in_unanswered_and_waits_after_last(self):
        self.queue(self.MESSAGE, {**self.MESSAGE, "text": "а тут?"})
        self.tool("--next", self.dir).communicate(timeout=5)

        # Отвечаем сначала на #2: #1 остаётся в unanswered!
        second = self.tool("--reply", self.dir, "2")
        payload = json.loads(second.communicate("ответ на второе", timeout=5)[0])
        self.assertEqual((payload["id"], payload["replied"], payload["state"]), (3, 2, "waiting"))
        self.assertIn("ответ #3 на #2 на странице\nждут ответа: #1", payload["display"])
        self.assertEqual(unanswered(self.dir), [1])

        started = time.time()
        first = self.tool("--reply", self.dir, "1")
        first.stdin.write("ответ на первое")
        first.stdin.close()
        self.assertTrue(wait_agent(self.dir, started, 10))
        self.assertEqual(self.post("message", {**self.MESSAGE, "text": "третье?"}), {"id": 5, "delivered": True})
        payload = json.loads(first.stdout.read())
        self.assertEqual(first.wait(timeout=5), 0)
        self.assertEqual((payload["id"], payload["replied"], payload["state"]), (4, 1, "messages"))
        self.assertTrue(
            payload["display"].startswith("ответ #4 на #1 на странице\n◆ agent-diff #5"), payload["display"]
        )

    def test_reply_reaches_waiting_page_via_events_and_survives_reload(self):
        nxt = self.next_()
        self.assertEqual(self.post("message", self.MESSAGE)["id"], 1)
        nxt.communicate(timeout=5)
        version = catalog.data_version(self.dir)
        replier = self.tool("--reply", self.dir, "1")
        replier.stdin.write("чтобы `x` был задан")
        threading.Timer(0.2, replier.stdin.close).start()
        started = time.time()
        ev = self.post("events", {"version": version})
        self.assertLess(time.time() - started, EVENTS_WAIT)
        self.assertEqual(
            ev["data"]["discussions"][0]["replies"],
            [{"id": 2, "author": "agent", "text": "чтобы `x` был задан", "reply_to": 1}],
        )
        with urllib.request.urlopen(self.url, timeout=5) as r:
            page_html = r.read().decode()
        self.assertIn("чтобы `x` был задан", page_html)
        self.assertIn('"text": "зачем?"', page_html)

    def test_resolve_endpoint_saves_status_by_int_id_and_refuses_bad(self):
        version = catalog.data_version(self.dir)
        self.assertEqual(self.post("resolve", {"id": 1, "status": "resolved"}), {})
        self.assertEqual(catalog.read_resolved(self.dir), {1: "resolved"})
        ev = self.post("events", {"version": version})
        self.assertEqual(ev["data"]["version"], catalog.data_version(self.dir))

        req = urllib.request.Request(
            self.url + "resolve",
            json.dumps({"id": 1, "status": "done"}).encode(),
            {"Content-Type": "application/json"},
        )
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 400)
        e.exception.close()

    def test_edit_and_cancel_reach_agent_only_before_delivery(self):
        self.queue(self.MESSAGE, {**self.MESSAGE, "text": "а тут?"})
        self.assertEqual(self.post("edit", {"id": 1, "text": "зачем так?"}), {})
        self.assertEqual(self.post("cancel", {"id": 2}), {})
        self.assertEqual(self.post("cancel", {"id": 2}), {})  # Повторная отмена идемпотентна
        payload = json.loads(self.next_().communicate(timeout=5)[0])
        self.assertEqual([f["id"] for f in payload["messages"]], [1])
        self.assertIn("комментарий: зачем так?", payload["display"])
        self.assertEqual(unanswered(self.dir), [1])

        # После доставки правка и отмена отклоняются
        for action, body in (("edit", {"id": 1, "text": "ещё"}), ("cancel", {"id": 1})):
            req = urllib.request.Request(
                self.url + action, json.dumps(body).encode(), {"Content-Type": "application/json"}
            )
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req, timeout=5)
            with e.exception:
                self.assertEqual(e.exception.code, 400)
                self.assertIn("агент уже получил", json.loads(e.exception.read().decode())["error"])

    def test_reply_to_agent_comment_question_summary_and_group_description_in_next(self):
        self.post(
            "annotate",
            {
                "ops": [
                    {"op": "summary", "text": "суть MR\nвторая строка"},
                    {
                        "op": "groups",
                        "groups": [{"title": "CLI", "description": "новый флаг", "files": [{"path": "a.py"}]}],
                    },
                    {"op": "comment", "path": "a.py", "side": "new", "line": 2, "text": "порт сменился"},
                ]
            },
        )
        self.post("ask", {"text": "так задумано?"})
        # #1=summary, #2=group desc, #3=comment, #4=question
        self.queue(
            {"text": "уточни summary", "thread": 1},
            {"text": "почему группа?", "thread": 2},
            {"path": "a.py", "side": "new", "start": 2, "end": 2, "text": "а клиенты?", "thread": 3},
            {"text": "намеренно", "thread": 4},
        )
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn("◆ agent-diff #5 · ответ на summary #1\n  твоё summary:\n  🤖 суть MR\n  🤖 вторая строка", out)
        self.assertIn("◆ agent-diff #6 · ответ на описание группы #2\n  твоё описание группы:\n  🤖 новый флаг", out)
        self.assertIn(
            "◆ agent-diff #7 · ответ на комментарий #3 · a.py new:2\n  твой комментарий:\n  🤖 порт сменился", out
        )
        self.assertIn("◆ agent-diff #8 · ответ на вопрос #4\n  твой вопрос:\n  🤖 так задумано?", out)

    def test_thread_reply_shows_last_agent_answer_instead_of_code(self):
        self.queue(self.MESSAGE)
        self.post("reply", {"id": 1, "text": "старый ответ"})
        self.post("reply", {"id": 1, "text": "чтобы `x` был задан"})
        self.queue({**self.MESSAGE, "text": "а если нет?", "thread": 1})

        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        thread_block = out.split("◆ agent-diff #4")[1]
        self.assertTrue(thread_block.startswith(" · ответ в треде #1 · a.py new:3"), thread_block)
        self.assertIn("  🤖 чтобы `x` был задан", thread_block)
        self.assertNotIn("старый ответ", thread_block)
        self.assertNotIn("x = 1", thread_block)
        self.assertIn("комментарий: а если нет?", thread_block)

    def test_feedback_thread_and_length_check(self):
        self.queue({"kind": "feedback", "text": "не работает кнопка"})
        with self.assertRaises(ValueError) as e:
            send_reply(self.dir, 1, "я" * 700, wait=0.05)
        self.assertIn("4 096 байт", str(e.exception))

        payload = send_reply(self.dir, 1, "### Что получилось\nничего", wait=0.05)
        self.assertEqual((payload["id"], payload["replied"]), (2, 1))

        self.queue({"text": "и ещё вот это", "thread": 1})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn("◆ agent-diff #3 · фидбек · ответ в треде #1\n", out)
        self.assertIn("  твой последний ответ в треде:\n  🤖 ### Что получилось", out)

    def test_direct_feedback_goes_straight_to_issue(self):
        self.queue({"kind": "feedback", "text": "не работает кнопка", "direct": True})
        payload = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])
        self.assertIn("◆ agent-diff #1 · фидбек · сразу в issue\n", payload["display"])
        self.assertEqual(payload["messages"][0]["direct"], True)
        self.assertEqual(payload["messages"][0]["kind"], "feedback")

    def test_reanalysis_command_in_next(self):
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
        self.queue({"kind": "reanalyze"})
        out = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])["display"]
        self.assertIn(f"  разобрать заново: cd '{root}' && {TOOL} -M 50 --min-lines 5 --prepare {self.dir}", out)

    def test_reanalyze_clears_page_and_next_annotation_starts_from_scratch(self):
        ann = self.post(
            "annotate",
            {
                "ops": [
                    {"op": "summary", "text": "старое summary"},
                    {
                        "op": "groups",
                        "groups": [{"title": "G", "description": "старое описание", "files": [{"path": "a.py"}]}],
                    },
                    {"op": "comment", "path": "a.py", "side": "new", "line": 2, "text": "старый комментарий"},
                ]
            },
        )
        self.assertEqual(ann["ids"], [1, 2, 3])
        self.assertEqual(self.post("ask", {"text": "старый вопрос?"})["id"], 4)
        self.post("resolve", {"id": 3, "status": "resolved"})
        self.queue({**self.MESSAGE, "text": "старое сообщение"})
        self.assertEqual(self.post("deliver", {"id": 5}), {"delivered": 5})
        self.assertEqual(unanswered(self.dir), [5])
        version = catalog.data_version(self.dir)

        request = self.post("message", {"kind": "reanalyze", "snapshot": "h"})
        self.assertEqual(request, {"id": 6, "delivered": False})

        # Страница сразу получает очищенные данные: ни аннотации, ни тредов, ни статусов
        ev = self.post("events", {"version": version})
        self.assertEqual(ev["data"]["ann"]["summary"], "")
        self.assertEqual(
            ev["data"]["ann"]["groups"],
            [
                {
                    "title": "Читать",
                    "description": "",
                    "theme": "",
                    "placeholder": False,
                    "files": [{"file": 0, "role": "read", "note": ""}],
                }
            ],
        )
        self.assertEqual(ev["data"]["discussions"], [])
        self.assertEqual(catalog.read_resolved(self.dir), {})
        self.assertEqual(unanswered(self.dir), [])

        # Новая аннотация продолжает сквозную нумерацию и пишется на чистую страницу
        fresh = self.post("annotate", {"ops": [{"op": "summary", "text": "новое summary"}]})
        self.assertEqual(fresh["ids"], [7])
        ev = self.post("events", {"version": ev["data"]["version"]})
        self.assertEqual(ev["data"]["ann"]["summary"], "новое summary")
        self.assertEqual([d["id"] for d in ev["data"]["discussions"]], [7])

    def test_reanalyze_hides_old_undelivered_messages_from_next(self):
        self.queue({**self.MESSAGE, "text": "старое сообщение"})
        self.queue({"kind": "reanalyze"})

        payload = json.loads(self.tool("--next", self.dir).communicate(timeout=5)[0])
        self.assertEqual([m["id"] for m in payload["messages"]], [2])
        self.assertEqual(payload["messages"][0]["kind"], "reanalyze")
        self.assertIn("повторный анализ", payload["display"])
        self.assertNotIn("старое сообщение", payload["display"])
        self.assertEqual(unanswered(self.dir), [])

    def test_reply_to_unknown_or_deleted_message_fails(self):
        self.post("ask", {"text": "вопрос?"})
        self.post("delete", {"id": 1})
        for num in ("7", "1"):
            r = subprocess.run(
                [sys.executable, "-B", TOOL, "--reply", self.dir, num],
                input="ответ",
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(r.returncode, 4)
            self.assertIn(f"нет сообщения #{num} или оно удалено", r.stderr)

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

    def test_next_exits_after_server_and_open_restarts_it(self):
        nxt = self.next_()
        self.server.send_signal(signal.SIGTERM)
        self.assertEqual(self.server.wait(timeout=5), 0)
        payload = json.loads(nxt.communicate(timeout=5)[0])
        self.assertEqual((payload["state"], payload["display"]), ("done", "разбор окончен: страница закрыта"))

        r = subprocess.run(
            [sys.executable, "-B", TOOL, "--open", self.dir],
            capture_output=True,
            text=True,
            env=self.env,
            timeout=30,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(json.loads(r.stdout)["restarted"])
        subprocess.run([sys.executable, "-B", TOOL, "--stop", self.dir], capture_output=True, check=False)

    def test_open_does_not_restart_live_server_when_loopback_fails(self):
        err = io.StringIO()
        with (
            mock.patch.object(urllib.request, "urlopen", side_effect=ConnectionRefusedError),
            contextlib.redirect_stderr(err),
        ):
            code, payload = open_page(self.dir)
        self.assertEqual((code, payload), (ENV, None))
        self.assertEqual(catalog.read_url(self.dir), self.url)


class StartTest(unittest.TestCase):
    """Фоновый --serve: выходит, когда сервер слушает порт, или переиспользует уже разбуженный сервер."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.tool = os.path.join(SCRIPTS, "agent-diff")

    def tearDown(self):
        subprocess.run([sys.executable, "-B", self.tool, "--stop", self.dir], capture_output=True, check=False)
        shutil.rmtree(self.dir)

    def run_tool(self, *args, env=None, stdin=None):
        return subprocess.run(
            [sys.executable, "-B", self.tool, *args],
            input=stdin,
            capture_output=True,
            text=True,
            env=env,
            timeout=30,
            check=False,
        )

    def make_chrome(self, body):
        bin_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bin_dir)
        chrome = os.path.join(bin_dir, "google-chrome")
        with open(chrome, "w") as f:
            f.write(f"#!/bin/sh\n{body}\n")
        os.chmod(chrome, 0o755)
        return {**os.environ, "PATH": bin_dir + os.pathsep + os.environ["PATH"]}

    def test_annotate_wakes_server_and_serve_reuses_it(self):
        catalog.write_analysis(self.dir, {"title": "t", "head": "h", "files": []}, "", "")
        ann = self.run_tool("--annotate", self.dir, stdin=json.dumps([{"op": "summary", "text": "суть"}]))
        self.assertEqual(ann.returncode, 0, ann.stderr)
        self.assertEqual(json.loads(ann.stdout)["ids"], [1])
        self.assertTrue(catalog.has_url(self.dir))
        first_url = catalog.read_url(self.dir)

        s = self.run_tool("--serve", self.dir, "--no-open")
        self.assertEqual(s.returncode, 0, s.stderr)
        self.assertEqual(json.loads(s.stdout)["url"], first_url)

    def test_serve_fails_when_server_crashes_or_old_catalog(self):
        r = self.run_tool("--serve", self.dir, "--no-open")
        self.assertEqual(r.returncode, 4)
        self.assertIn("map.json", r.stderr)

        catalog.write_analysis(
            self.dir,
            {"title": "t", "head": "h", "files": [{"status": "M", "old": "a", "new": "a", "category": "read"}]},
            "",
            "",
        )
        r2 = self.run_tool("--serve", self.dir, "--no-open")
        self.assertEqual(r2.returncode, 4)
        self.assertIn("каталог разметки старой версии", r2.stderr)

    def test_stop_clears_url_of_killed_server_and_fails_without_server(self):
        with open(os.path.join(self.dir, "server.url"), "w") as f:
            f.write("http://127.0.0.1:9/token/\n")
        r = self.run_tool("--stop", self.dir)
        self.assertEqual(r.returncode, 3)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "server.url")))

        r2 = self.run_tool("--stop", self.dir)
        self.assertEqual(r2.returncode, 3)

    def test_serve_fails_when_browser_crashes_on_start(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        env = self.make_chrome('echo "chrome: no access to cache" >&2\nexit 1')
        r = self.run_tool("--serve", self.dir, env=env)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("не удалось открыть окно браузера", r.stderr)
        self.assertFalse(catalog.has_url(self.dir))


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


class PublishTest(unittest.TestCase):
    """Публикация в PR/MR: ответ в импортированный тред и новый inline-комментарий к локальному."""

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
        catalog.write_threads(self.dir, [{"external_id": "gh:PRRT_1"}])
        self.journal = catalog.Journal(self.dir)

    def publish(self, thread):
        answer = ({"url": "https://gh/c", "display": "опубликовано"}, None)
        with (
            mock.patch("external.publish_comment", return_value=answer) as call,
            mock.patch("server.post_server", side_effect=FileNotFoundError),
            mock.patch("server.refresh_external_threads", return_value={}),
        ):
            res = publish(self.dir, "текст", thread=thread)
        return res, call

    def test_reply_goes_to_external_thread_of_local_root(self):
        root = self.journal.add_human_message({"text": "вопрос", "external_id": "gh:PRRT_1"})
        res, call = self.publish(root["id"])
        self.assertEqual(res["display"], "опубликовано")
        self.assertEqual(call.call_args.kwargs["external_id"], "gh:PRRT_1")

    def test_local_thread_without_external_id_becomes_new_comment(self):
        root = self.journal.add_human_message(
            {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "new2", "text": "замечание"}
        )
        _, call = self.publish(root["id"])
        self.assertIsNone(call.call_args.kwargs["external_id"])
        self.assertEqual(
            (call.call_args.kwargs["path"], call.call_args.kwargs["side"], call.call_args.kwargs["line"]),
            ("a.py", "new", 3),
        )

    def test_open_server_refreshes_threads_after_publish(self):
        root = self.journal.add_human_message({"text": "вопрос", "external_id": "gh:PRRT_1"})
        with (
            mock.patch("external.publish_comment", return_value=({"url": "u", "display": "d"}, None)),
            mock.patch("server.post_server", return_value={}) as post,
            mock.patch("server.refresh_external_threads") as direct,
        ):
            publish(self.dir, "текст", thread=root["id"])
        post.assert_called_once_with(self.dir, "refresh-threads", {}, wake=False)
        direct.assert_not_called()

    def test_without_review_refused(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        with self.assertRaises(ValueError):
            publish(self.dir, "текст", external_id="gh:1")


if __name__ == "__main__":
    unittest.main()
