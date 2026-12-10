"""Сквозные проверки HTTP-сервера страницы и процессов CLI: живой --serve, long-poll событий,
вложения, лимит тела, остановка и перезапуск. Сценарии протокола живут в test_agent.py и test_session.py."""

import base64
import contextlib
import http.client
import http.server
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
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts")
SERVER = os.path.join(SCRIPTS, "server.py")
sys.path.insert(0, SCRIPTS)
# Паузы опроса сервера — ожидание без проверки: в тестах их нет, и подпроцессы наследуют переменную
os.environ.setdefault("AGENT_DIFF_POLL_SCALE", "0")
import catalog
from agent import next_messages
from client import open_page, start, stop, wait_agent
from gitcmd import ENV
from server import MAX_MESSAGE_BODY
from session import Timings

EVENTS_WAIT = Timings().events_wait
DELIVER_WAIT = Timings().deliver_wait
TOOL = os.path.abspath(os.path.join(SCRIPTS, "agent-diff"))
PATCH = "@@ -1,3 +1,3 @@\n line1\n-old2\n+new2\n line3\n"
# 1×1 PNG: сигнатура и структура настоящие, сервер их проверяет
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGP4DwQACfsD/fteaysAAAAASUVORK5CYII=")
IMAGE = {"url": f"data:image/png;base64,{base64.b64encode(PNG).decode()}", "mime": "image/png", "name": "shot.png"}


class WaitAgentTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.alive = catalog.alive_file(self.dir)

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


class ExchangeTest(unittest.TestCase):
    """Настоящие --serve, --next, --reply и HTTP-маршруты: сквозной смоук на реальный сокет и процессы."""

    MESSAGE: ClassVar[dict] = {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "x = 1", "text": "зачем?"}

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        catalog.write_analysis(
            self.dir,
            {
                "title": "t",
                "head": "h",
                "files": [
                    {"status": "M", "old": "a.py", "new": "a.py", "category": "read", "patch": PATCH, "key": "k"}
                ],
            },
            "",
            "",
        )
        self.bin = tempfile.mkdtemp()
        self.chrome_args = os.path.join(self.bin, "args")
        chrome = os.path.join(self.bin, "google-chrome")
        with open(chrome, "w") as f:
            f.write(f'#!/bin/sh\nprintf "%s\\n" "$@" > {self.chrome_args}\n')
        os.chmod(chrome, 0o755)
        env = self.env = {**os.environ, "PATH": self.bin + os.pathsep + os.environ["PATH"]}
        self.server = subprocess.Popen(
            [sys.executable, "-B", SERVER, self.dir, "--no-open"],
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
        p = self.tool("next", self.dir)
        self.assertTrue(wait_agent(self.dir, started, 10))
        return p

    def post(self, action, body):
        req = urllib.request.Request(self.url + action, json.dumps(body).encode(), {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=max(DELIVER_WAIT, EVENTS_WAIT) + 5) as r:
            return json.load(r)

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
                    f"  ответ — текст в stdin: {TOOL} reply {self.dir} 1",
                    (
                        "ждать следующих: ответ на последнее сообщение ждёт сам, а без строки «ответ — текст в stdin» — "
                        f"{TOOL} next {self.dir}"
                    ),
                ]
            ),
        )
        self.assertEqual(payload["state"], "messages")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir}")
        self.assertEqual(self.post("alive", {"tab": "t1"}), {"listening": True, "delivered": 1})

    def test_image_message_saves_file_serves_it_and_next_reports_absolute_path(self):
        nxt = self.next_()
        payload = self.post("message", {**self.MESSAGE, "images": [IMAGE]})
        self.assertEqual(payload, {"id": 1, "delivered": True})
        out = json.loads(nxt.communicate(timeout=5)[0])
        image_path = catalog.images_dir(self.dir)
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
        # Обход каталога и неизвестное имя — 404, а не файл из каталога разметки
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

    def test_reply_reaches_waiting_page_via_events_and_survives_reload(self):
        nxt = self.next_()
        self.assertEqual(self.post("message", self.MESSAGE)["id"], 1)
        nxt.communicate(timeout=5)
        version = catalog.data_version(self.dir)
        replier = self.tool("reply", self.dir, "1")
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

    def test_human_replies_in_soft_deleted_thread_and_agent_reply_passes(self):
        question = self.post("ask", {"text": "вопрос?"})
        self.assertEqual(question["id"], 1)
        self.post("delete", {"id": 1})
        self.assertEqual(self.post("message", {"thread": 1, "text": "ответ человеку"})["id"], 2)

        replier = self.tool("reply", self.dir, "2")
        replier.stdin.write("ответ агента")
        threading.Timer(0.2, replier.stdin.close).start()
        out, _ = replier.communicate(timeout=5)
        self.assertEqual(replier.returncode, 0, out)
        journal = catalog.Journal(self.dir)
        self.assertTrue(journal.message(1)["deleted"])
        self.assertEqual([r["text"] for r in journal.visible_messages()], ["вопрос?", "ответ человеку", "ответ агента"])
        self.assertEqual(journal.message(3)["reply_to"], 2)

    def test_bye_marks_page_closed_and_alive_clears_it(self):
        self.post("alive", {"tab": "t1"})
        self.assertFalse(catalog.page_closed(self.dir))

        self.assertEqual(self.post("bye", {"tab": "t1"}), {})
        self.assertTrue(catalog.page_closed(self.dir))

        # Перезагрузка страницы — не закрытие: её alive снимает маркер
        self.post("alive", {"tab": "t2"})
        self.assertFalse(catalog.page_closed(self.dir))

    def test_next_notices_killed_server(self):
        self.server.kill()
        self.server.wait(timeout=5)
        self.assertTrue(catalog.has_url(self.dir))
        payload = next_messages(self.dir, wait=0.05)
        self.assertEqual(payload["state"], "done")
        self.assertEqual(payload["display"], "разбор окончен: сервер страницы погас")
        self.assertFalse(catalog.has_url(self.dir))

    def test_loopback_failure_keeps_live_server_and_falls_back_to_catalog(self):
        with (
            mock.patch.object(urllib.request, "urlopen", side_effect=ConnectionRefusedError),
            contextlib.redirect_stderr(io.StringIO()),
        ):
            # --next видит живой замок и оставляет server.url, а не ждёт погасший сервер
            self.assertEqual(next_messages(self.dir, wait=0.05)["state"], "empty")
            self.assertTrue(catalog.has_url(self.dir))
            # --open живого сервера не перезапускает и не зовёт start
            self.assertEqual(open_page(self.dir), (ENV, None))
            self.assertEqual(catalog.read_url(self.dir), self.url)
            # --stop просит погаснуть через каталог: loopback недоступен
            self.assertEqual(stop(self.dir), {"display": "сервер остановлен"})
        self.assertEqual(self.server.wait(timeout=5), 0)
        self.assertFalse(catalog.has_url(self.dir))

    def test_next_exits_after_server_and_open_restarts_it(self):
        nxt = self.next_()
        self.server.send_signal(signal.SIGTERM)
        self.assertEqual(self.server.wait(timeout=5), 0)
        payload = json.loads(nxt.communicate(timeout=5)[0])
        self.assertEqual((payload["state"], payload["display"]), ("done", "разбор окончен: страница закрыта"))

        r = subprocess.run(
            [sys.executable, "-B", TOOL, "serve", self.dir, "--reopen", "--wait", "0.05"],
            capture_output=True,
            text=True,
            env=self.env,
            timeout=30,
            check=False,
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(json.loads(r.stdout)["restarted"])
        stopped = subprocess.run(
            [sys.executable, "-B", TOOL, "stop", self.dir], capture_output=True, text=True, check=False
        )
        self.assertEqual(stopped.returncode, 0, stopped.stdout + stopped.stderr)


class StartTest(unittest.TestCase):
    """Фоновый запуск сервера через client.start: выходит, когда сервер слушает порт, или переиспользует живой."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.tool = os.path.join(SCRIPTS, "agent-diff")

    def tearDown(self):
        subprocess.run([sys.executable, "-B", self.tool, "stop", self.dir], capture_output=True, check=False)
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
        ann = self.run_tool("annotate", self.dir, stdin=json.dumps([{"op": "summary", "text": "суть"}]))
        self.assertEqual(ann.returncode, 0, ann.stderr)
        self.assertEqual(json.loads(ann.stdout)["ids"], [1])
        self.assertTrue(catalog.has_url(self.dir))
        first_url = catalog.read_url(self.dir)

        code, payload = start(self.dir, False)
        self.assertEqual(code, 0)
        self.assertEqual(payload["url"], first_url)

    def test_serve_fails_when_server_crashes_or_old_catalog(self):
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, payload = start(self.dir, False)
        self.assertEqual((code, payload), (4, None))
        self.assertIn("map.json", err.getvalue())

        catalog.write_analysis(
            self.dir,
            {"title": "t", "head": "h", "files": [{"status": "M", "old": "a", "new": "a", "category": "read"}]},
            "",
            "",
        )
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code, payload = start(self.dir, False)
        self.assertEqual((code, payload), (4, None))
        self.assertIn("каталог разметки старой версии", err.getvalue())

    def test_serve_twice_opens_browser_once(self):
        catalog.write_analysis(self.dir, {"title": "t", "head": "h", "files": []}, "", "")
        calls = os.path.join(self.dir, "chrome-calls")
        env = self.make_chrome(f'echo call >> "{calls}"\nexit 0')

        first = self.run_tool("serve", self.dir, "--wait", "0.05", env=env)
        self.assertEqual(first.returncode, 0, first.stderr)
        url = json.loads(first.stdout)["url"]

        # Повторный анализ приходит со страницы: сервер живёт дальше, страница подтянет новый разбор сама
        req = urllib.request.Request(
            url + "message",
            json.dumps({"kind": "reanalyze", "snapshot": "h"}).encode(),
            {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            self.assertTrue(json.load(r)["id"])

        second = self.run_tool("serve", self.dir, "--wait", "0.05", env=env)
        self.assertEqual(second.returncode, 0, second.stderr)
        payload = json.loads(second.stdout)
        self.assertEqual(payload["url"], url)
        self.assertTrue(payload["already"])

        # Второй запрос на открытие при подключённой странице окно не запускает
        opened = self.run_tool("serve", self.dir, "--reopen", "--wait", "0.05", env=env)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        self.assertTrue(json.loads(opened.stdout)["already"])

        with open(calls) as f:
            self.assertEqual(len(f.read().splitlines()), 1)

    def test_server_stops_after_page_closed(self):
        catalog.write_analysis(self.dir, {"title": "t", "head": "h", "files": []}, "", "")
        env = {"AGENT_DIFF_POLL_SCALE": "0", "AGENT_DIFF_WINDOW_IDLE": "0.5"}
        with mock.patch.dict(os.environ, env):
            code, payload = start(self.dir, False)
        self.assertEqual(code, 0)
        url = payload["url"]

        def post(action, body):
            req = urllib.request.Request(url + action, json.dumps(body).encode(), {"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=5) as r:
                return json.load(r)

        post("alive", {"tab": "t1"})
        post("bye", {"tab": "t1"})

        deadline = time.time() + 10
        while catalog.has_url(self.dir) and time.time() < deadline:
            time.sleep(0.05)
        self.assertFalse(catalog.has_url(self.dir))
        self.assertTrue(catalog.page_closed(self.dir))

        # Новый запуск сервера без браузера снимает старый маркер закрытия
        with mock.patch.dict(os.environ, env):
            code, _ = start(self.dir, False)
        self.assertEqual(code, 0)
        self.assertFalse(catalog.page_closed(self.dir))

    def test_stop_clears_url_of_killed_server_and_fails_without_server(self):
        catalog.write_url(self.dir, "http://127.0.0.1:9/token/")
        r = self.run_tool("stop", self.dir)
        self.assertEqual(r.returncode, 4)
        self.assertFalse(catalog.has_url(self.dir))

        r2 = self.run_tool("stop", self.dir)
        self.assertEqual(r2.returncode, 4)

    def test_serve_fails_when_browser_crashes_on_start(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        env = self.make_chrome('echo "chrome: no access to cache" >&2\nexit 1')
        r = self.run_tool("serve", self.dir, env=env)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("не удалось открыть окно браузера", r.stderr)
        self.assertFalse(catalog.has_url(self.dir))

    def test_stale_token_404_clears_url_on_stop_and_restarts_on_open(self):
        class ForeignHandler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                self.send_response(404)
                self.end_headers()

        srv = http.server.HTTPServer(("127.0.0.1", 0), ForeignHandler)
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        stale_url = f"http://127.0.0.1:{srv.server_port}/stale/"

        catalog.write_analysis(self.dir, {"title": "t", "head": "h", "files": []}, "", "")
        catalog.write_url(self.dir, stale_url)
        with self.assertRaises(ValueError) as e:
            stop(self.dir)
        self.assertIn("сервер страницы погас", str(e.exception))
        self.assertFalse(catalog.has_url(self.dir))

        catalog.write_url(self.dir, stale_url)
        env = self.make_chrome("exit 0")
        r = self.run_tool("serve", self.dir, "--reopen", "--wait", "0.05", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        payload = json.loads(r.stdout)
        self.assertTrue(payload["restarted"])
        self.assertNotEqual(payload["url"], stale_url)


class SubcommandCliTest(unittest.TestCase):
    """RED-тесты контракта подкомандного CLI agent-diff и сквозного serve (дельта #136)."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.alive_log = os.path.join(self.dir, "alive-on-open.log")

    def tearDown(self):
        if catalog.has_url(self.dir):
            with contextlib.suppress(Exception):
                stop(self.dir)
        # [INV-1] При открытии Страницы через serve файл agent.alive уже существует
        if os.path.exists(self.alive_log):
            with open(self.alive_log) as f:
                lines = f.read().splitlines()
            for line in lines:
                self.assertEqual(line, "yes", "[INV-1] agent.alive должен существовать до запуска браузера")

    def run_tool(self, *args, env=None, stdin=""):
        return subprocess.run(
            [sys.executable, "-B", TOOL, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
            env=env,
            input=stdin,
        )

    def make_chrome(self):
        bin_dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, bin_dir)
        alive = catalog.alive_file(self.dir)
        chrome = os.path.join(bin_dir, "google-chrome")
        with open(chrome, "w") as f:
            f.write(
                f'#!/bin/sh\nif [ -f "{alive}" ]; then echo yes >> "{self.alive_log}"; '
                f'else echo no >> "{self.alive_log}"; fi\nexit 0\n'
            )
        os.chmod(chrome, 0o755)
        return {**os.environ, "PATH": bin_dir + os.pathsep + os.environ["PATH"]}

    def test_rule_2_3_prepare_extra_args_exit_2(self):
        """[RULE-2.3] Отказ prepare при лишних аргументах с кодом 2."""
        r = self.run_tool("prepare", "a.py", "b.py")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("usage: agent-diff prepare", r.stderr)

    def test_rule_4_1_cli_serve_starts_server_touches_alive_and_waits(self):
        """[RULE-4.1] Сквозной serve DIR --wait поднимает сервер, ставит agent.alive до окна и ждёт."""
        # Given
        catalog.write_analysis(self.dir, {"title": "t", "head": "h", "files": []}, "", "")
        env = self.make_chrome()
        # When
        r = self.run_tool("serve", self.dir, "--wait", "1", env=env)
        # Then
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["state"], "empty")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir} --wait 1")
        self.assertTrue(catalog.has_url(self.dir))
        self.assertTrue(os.path.exists(self.alive_log))

    def test_rule_4_1_cli_serve_delivers_message(self):
        """[RULE-4.1] Сквозной serve: начатое им ожидание возвращает пришедшее сообщение."""
        # Given
        catalog.write_analysis(self.dir, {"title": "t", "head": "h", "files": []}, "", "")
        env = self.make_chrome()
        proc = subprocess.Popen(
            [sys.executable, "-B", TOOL, "serve", self.dir, "--wait", "5"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            env=env,
        )
        self.addCleanup(proc.kill)
        deadline = time.time() + 10
        while not catalog.has_url(self.dir) and time.time() < deadline:
            time.sleep(0.02)
        # When
        self.assertTrue(catalog.has_url(self.dir))
        req = urllib.request.Request(
            catalog.read_url(self.dir) + "message",
            json.dumps({"text": "вопрос"}).encode(),
            {"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual(json.load(r)["id"], 1)
        out, err = proc.communicate(timeout=15)
        # Then
        self.assertEqual(proc.returncode, 0, out + err)
        payload = json.loads(out)
        self.assertEqual(payload["state"], "messages")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir} --wait 5")
        self.assertEqual(payload["messages"][0]["comment"], "вопрос")
        self.assertTrue(os.path.exists(self.alive_log))

    def test_rule_6_2_cli_serve_reopen_restarts_stopped_server(self):
        """[RULE-6.2] Сквозной serve DIR --reopen перезапускает остановленный сервер и снимает page.closed."""
        # Given
        catalog.write_analysis(self.dir, {"title": "t", "head": "h", "files": []}, "", "")
        catalog.mark_page_closed(self.dir)
        env = self.make_chrome()
        # When
        r = self.run_tool("serve", self.dir, "--reopen", "--wait", "1", env=env)
        # Then
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["state"], "empty")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir} --wait 1")
        self.assertTrue(catalog.has_url(self.dir))
        self.assertFalse(catalog.page_closed(self.dir))

    def test_rule_9_1_invalid_wait_exit_2(self):
        """[RULE-9.1] [EDGE-9.1] Отказ при отрицательном, бесконечном или нечисловом --wait с кодом 2."""
        # Given / When / Then
        cases = [
            (["serve", self.dir, "--wait", "-5"], "RULE-9.1-serve"),
            (["serve", self.dir, "--wait", "nan"], "EDGE-9.1-serve-nan"),
            (["serve", self.dir, "--wait", "inf"], "EDGE-9.1-serve-inf"),
            (["next", self.dir, "--wait", "-1"], "EDGE-9.1-next"),
            (["next", self.dir, "--wait", "abc"], "EDGE-9.1-next-abc"),
            (["reply", self.dir, "1", "--wait", "-1"], "RULE-9.1-reply"),
        ]
        for args, tag in cases:
            with self.subTest(tag=tag, args=args):
                r = self.run_tool(*args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(f"usage: agent-diff {args[0]}", r.stderr)
                self.assertIn("--wait", r.stderr)

    def test_rule_15_2_stop_stopped_server_exit_4(self):
        """[RULE-15.2] Остановка уже остановленного сервера командой stop завершается с кодом 4."""
        # Given — сервер не запущен (server.url отсутствует)
        # When
        r = self.run_tool("stop", self.dir)
        # Then
        self.assertEqual(r.returncode, 4, r.stdout + r.stderr)

    def test_rule_17_1_legacy_action_flags_exit_2(self):
        """[RULE-17.1] Прежние флаги-действия отклоняются с кодом 2."""
        # Given / When / Then
        legacy = [
            ["--prepare"],
            ["--annotate", self.dir],
            ["--serve", self.dir],
            ["--open", self.dir],
            ["--next", self.dir],
            ["--reply", self.dir, "1"],
            ["--ask", self.dir, "вопрос"],
            ["--withdraw", self.dir, "1"],
            ["--delete", self.dir, "1"],
            ["--publish", self.dir],
            ["--stop", self.dir],
        ]
        for args in legacy:
            with self.subTest(args=args):
                r = self.run_tool(*args)
                self.assertEqual(r.returncode, 2, f"ожидался код 2 для {args}, получено {r.returncode}: {r.stderr}")

    def test_rule_17_2_removed_flags_exit_2(self):
        """[RULE-17.2] Удалённые флаги отклоняются с кодом 2."""
        # Given / When / Then
        removed = [
            (["serve", self.dir, "--port", "8080"], "--port"),
            (["serve", self.dir, "--idle-minutes", "10"], "--idle-minutes"),
            (["serve", self.dir, "--foreground"], "--foreground"),
            (["serve", self.dir, "--ready-fd", "3"], "--ready-fd"),
            (["serve", self.dir, "--no-open"], "--no-open"),
            (["prepare", "-M", "30"], "-M"),
            (["prepare", "--renames", "30"], "--renames"),
            (["prepare", "--min-lines", "3"], "--min-lines"),
        ]
        for args, flag in removed:
            with self.subTest(args=args):
                r = self.run_tool(*args)
                self.assertEqual(r.returncode, 2, f"ожидался код 2 для {args}, получено {r.returncode}: {r.stderr}")
                self.assertIn("unrecognized arguments", r.stderr)
                self.assertIn(flag, r.stderr)

    def test_rule_17_3_target_without_subcommand_exit_2(self):
        """[RULE-17.3] Передача цели без подкоманды отклоняется с кодом 2."""
        # Given / When
        r = self.run_tool("HEAD")
        # Then
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)

    def test_wait_zero_waits_for_message_without_timeout(self):
        """--wait 0 в CLI ждёт без таймаута и возвращает next_cmd без --wait."""
        catalog.write_analysis(self.dir, {"title": "t", "head": "h", "files": []}, "", "")
        env = self.make_chrome()
        r_serve = self.run_tool("serve", self.dir, "--wait", "0.05", env=env)
        self.assertEqual(r_serve.returncode, 0, r_serve.stdout + r_serve.stderr)

        def send_later():
            time.sleep(0.1)
            catalog.Journal(self.dir).add_human_message({"text": "привет"})

        sender = threading.Thread(target=send_later)
        sender.start()
        try:
            r = self.run_tool("next", self.dir, "--wait", "0", env=env)
        finally:
            sender.join(5)
            self.run_tool("stop", self.dir, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["state"], "messages")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir}")


if __name__ == "__main__":
    unittest.main()
