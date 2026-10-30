"""Сервер страницы и watch: когда агент слушает, когда сервер гаснет, что нового у страницы,
и живой обмен фрагментом и ответом."""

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
import urllib.request

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
from page import data_version  # noqa: E402
from server import (DELIVER_WAIT, EVENTS_WAIT, NO_AGENT_IDLE, TAB_TTL, WATCH_TTL, WINDOW_IDLE, listening,  # noqa: E402
                    pending_events, should_stop, wait_watch, write_reply)

NOW = 1_000_000.0


class ListeningTest(unittest.TestCase):
    def test_fresh_watch_alive(self):
        self.assertTrue(listening(NOW, NOW - 1, 0, {}))

    def test_no_watch_alive(self):
        self.assertFalse(listening(NOW, None, 0, {}))

    def test_stale_watch_alive(self):
        self.assertFalse(listening(NOW, NOW - WATCH_TTL - 1, 0, {}))

    def test_fragment_waits_longer_than_deliver_wait(self):
        # watch.alive ещё свежий, но фрагмент не напечатан: агент уже не слушает
        self.assertFalse(listening(NOW, NOW - 1, 1, {2: NOW - DELIVER_WAIT - 1}))

    def test_fragment_still_within_deliver_wait(self):
        self.assertTrue(listening(NOW, NOW - 1, 1, {2: NOW - 1}))

    def test_delivered_fragment_does_not_count(self):
        self.assertTrue(listening(NOW, NOW - 1, 2, {2: NOW - DELIVER_WAIT - 1}))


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


class WaitWatchTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.alive = os.path.join(self.dir, "watch.alive")

    def tearDown(self):
        shutil.rmtree(self.dir)

    def touch(self, mtime=None):
        with open(self.alive, "a"):
            os.utime(self.alive, None if mtime is None else (mtime, mtime))

    def test_watch_appears(self):
        threading.Timer(0.2, self.touch).start()
        started = time.time()
        self.assertTrue(wait_watch(self.alive, started - 1, 5))
        self.assertLess(time.time() - started, 2)

    def test_old_watch_alive_does_not_count(self):
        self.touch(time.time() - 60)
        self.assertFalse(wait_watch(self.alive, time.time() - 1, 0.5))

    def test_no_watch_times_out(self):
        self.assertFalse(wait_watch(self.alive, time.time(), 0.5))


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
        self.assertEqual(pending_events(self.dir, 0, data_version(self.dir)), {})

    def test_replies_after_cursor(self):
        write_reply(self.dir, 1, "первый")
        write_reply(self.dir, 1, "второй")
        ev = pending_events(self.dir, 1, data_version(self.dir))
        self.assertEqual(ev, {"replies": [{"id": 1, "text": "второй"}], "cursor": 2})

    def test_unfinished_reply_line_waits(self):
        with open(os.path.join(self.dir, "replies.jsonl"), "w") as f:
            f.write('{"id": 1, "te')
        self.assertEqual(pending_events(self.dir, 0, data_version(self.dir)), {})

    def test_reply_to_unknown_fragment(self):
        with self.assertRaises(ValueError):
            write_reply(self.dir, 2, "ответ")

    def test_new_annotation(self):
        old = data_version(self.dir)
        self.write_ann('{"summary": "суть", "groups": []}')
        ev = pending_events(self.dir, 0, old)
        self.assertEqual(ev["data"]["ann"]["summary"], "суть")
        self.assertEqual(ev["data"]["version"], data_version(self.dir))
        self.assertEqual(pending_events(self.dir, 0, ev["data"]["version"]), {})

    def test_known_files_come_as_keys(self):
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump({"title": "t", "head": "h", "files": [
                {"status": "M", "old": n, "new": n, "category": "read", "patch": ""} for n in ("a", "b")]}, f)
        first = pending_events(self.dir, 0, "0")["data"]["files"]
        self.assertEqual([f["new"] for f in first], ["a", "b"])
        again = pending_events(self.dir, 0, "0", [first[0]["key"]])["data"]["files"]
        self.assertEqual(again, [{"key": first[0]["key"]}, first[1]])

    def test_annotation_being_written_waits(self):
        self.write_ann('{"summary": ')
        self.assertEqual(pending_events(self.dir, 0, "0"), {})


class ExchangeTest(unittest.TestCase):
    """Настоящие --serve и --watch: фрагмент доходит, а watch выходит вслед за остановленным сервером."""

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
        tool = os.path.join(SCRIPTS, "agent-diff")
        self.server = subprocess.Popen([sys.executable, "-B", tool, "--serve", self.dir, "--foreground", "--no-open"],
                                       stdout=subprocess.PIPE, text=True, env=env)
        line = self.server.stdout.readline()
        self.assertTrue(line.startswith("страница: "), line)
        self.url = line.split(" ", 1)[1].strip()
        self.watch = subprocess.Popen([sys.executable, "-B", tool, "--watch", self.dir],
                                      stdout=subprocess.PIPE, text=True)

    def tearDown(self):
        for p in (self.watch, self.server):
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stdout.close()
        shutil.rmtree(self.dir)
        shutil.rmtree(self.bin)

    def post(self, action, body):
        req = urllib.request.Request(self.url + action, json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=max(DELIVER_WAIT, EVENTS_WAIT) + 5) as r:
            return json.load(r)

    def test_reply_reaches_waiting_page_and_survives_reload(self):
        note = {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "x = 1", "text": "зачем?"}
        self.assertEqual(self.post("note", note)["id"], 1)
        tool = os.path.join(SCRIPTS, "agent-diff")
        replier = subprocess.Popen([sys.executable, "-B", tool, "--reply", self.dir, "1"],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        # Страница уже ждёт событий, когда агент отвечает
        threading.Timer(0.5, replier.communicate, ["чтобы `x` был задан"]).start()
        started = time.time()
        ev = self.post("events", {"cursor": 0, "version": data_version(self.dir)})
        self.assertLess(time.time() - started, EVENTS_WAIT)
        self.assertEqual(ev, {"replies": [{"id": 1, "text": "чтобы `x` был задан"}], "cursor": 1})
        replier.wait(timeout=5)
        self.assertEqual(replier.returncode, 0)
        with urllib.request.urlopen(self.url, timeout=5) as r:
            page = r.read().decode()
        self.assertIn('"replies": [{"id": 1, "text": "чтобы `x` был задан"}]', page)
        self.assertIn('"text": "зачем?"', page)

    def test_thread_reply_shows_last_agent_answer_instead_of_code(self):
        note = {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "x = 1", "text": "зачем?"}
        self.assertEqual(self.post("note", note)["id"], 1)
        write_reply(self.dir, 1, "старый ответ")
        write_reply(self.dir, 1, "чтобы `x` был задан")
        self.assertEqual(self.post("note", {**note, "text": "а если нет?", "thread": 1}),
                         {"id": 2, "delivered": True})

        self.server.send_signal(signal.SIGTERM)
        self.server.wait(timeout=5)
        out, _ = self.watch.communicate(timeout=5)
        thread_block = out.split("◆ agent-diff #2")[1]
        self.assertTrue(thread_block.startswith(" · ответ в ветке #1 · a.py new:3"), thread_block)
        self.assertIn("  🤖 чтобы `x` был задан", thread_block)
        self.assertNotIn("старый ответ", thread_block)
        self.assertNotIn("x = 1", thread_block)
        self.assertIn("комментарий: а если нет?", thread_block)

    def test_reanalysis_and_snapshot_reach_agent(self):
        note = {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "x = 1", "text": "зачем?",
                "snapshot": "0123456789abcdef"}
        self.assertEqual(self.post("note", note)["id"], 1)
        self.assertEqual(self.post("note", {"kind": "reanalyze"}), {"id": 2, "delivered": True})

        self.server.send_signal(signal.SIGTERM)
        self.server.wait(timeout=5)
        out, _ = self.watch.communicate(timeout=5)
        self.assertIn("◆ agent-diff #1 · a.py new:3 · снимок 0123456789\n", out)
        self.assertIn("◆ agent-diff #2 · повторный анализ\n", out)

    def test_reply_to_unknown_fragment_fails(self):
        tool = os.path.join(SCRIPTS, "agent-diff")
        r = subprocess.run([sys.executable, "-B", tool, "--reply", self.dir, "7"], input="ответ",
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.strip(), "agent-diff: нет фрагмента #7")

    def test_fragment_delivered_and_watch_exits_after_server(self):
        note = {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "x = 1", "text": "зачем?"}
        self.assertEqual(self.post("note", note), {"id": 1, "delivered": True})
        self.assertEqual(self.post("alive", {"tab": "t1"}), {"listening": True, "delivered": 1})

        self.server.send_signal(signal.SIGTERM)
        self.assertEqual(self.server.wait(timeout=5), 0)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "server.url")))
        out, _ = self.watch.communicate(timeout=5)
        self.assertEqual(self.watch.returncode, 0)
        self.assertIn("◆ agent-diff #1 · a.py new:3", out)
        self.assertIn("комментарий: зачем?", out)
        self.assertIn(f"ответ — текст в stdin: {os.path.abspath(os.path.join(SCRIPTS, 'agent-diff'))} --reply {self.dir} 1", out)
        self.assertTrue(out.rstrip().endswith("разбор окончен: страница закрыта"), out)

    def test_open_asks_server_for_window(self):
        tool = os.path.join(SCRIPTS, "agent-diff")
        r = subprocess.run([sys.executable, "-B", tool, "--open", self.dir], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), f"страница: {self.url}")
        deadline = time.time() + 5
        while not os.path.exists(self.chrome_args) and time.time() < deadline:
            time.sleep(0.1)
        with open(self.chrome_args) as f:
            self.assertIn(f"--app={self.url}", f.read().split("\n"))

    def test_open_after_server_stopped_restarts_it(self):
        self.server.send_signal(signal.SIGTERM)
        self.server.wait(timeout=5)
        tool = os.path.join(SCRIPTS, "agent-diff")
        r = subprocess.run([sys.executable, "-B", tool, "--open", self.dir], capture_output=True, text=True,
                           env=self.env, timeout=30)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("страница: http://127.0.0.1:", r.stdout)
        self.assertIn("сервер страницы погас и запущен заново", r.stdout)
        r = subprocess.run([sys.executable, "-B", tool, "--stop", self.dir], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_post_without_token_is_rejected(self):
        base = self.url.rsplit("/", 2)[0] + "/"
        req = urllib.request.Request(base + "alive", b"{}", {"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 404)
        e.exception.close()


class StartTest(unittest.TestCase):
    """Фоновый --serve: выходит, когда сервер слушает порт, или с кодом 1, когда сервер упал; --stop его гасит."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.tool = os.path.join(SCRIPTS, "agent-diff")

    def tearDown(self):
        subprocess.run([sys.executable, "-B", self.tool, "--stop", self.dir], capture_output=True)
        shutil.rmtree(self.dir)

    def run_tool(self, *args):
        return subprocess.run([sys.executable, "-B", self.tool, *args], capture_output=True, text=True, timeout=30)

    def test_serve_returns_when_listening_and_stop_shuts_it(self):
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump({"title": "t", "files": []}, f)
        r = self.run_tool("--serve", self.dir, "--no-open")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        url = r.stdout.strip().split("\n")[-1].removeprefix("страница: ")
        with urllib.request.urlopen(url, timeout=5) as page:
            self.assertEqual(page.status, 200)
        r = self.run_tool("--stop", self.dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "server.url")))

    def test_serve_fails_when_server_crashes(self):
        r = self.run_tool("--serve", self.dir, "--no-open")
        self.assertEqual(r.returncode, 1)
        self.assertIn("map.json", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.dir, "server.url")))

    def test_stop_clears_url_of_killed_server(self):
        with open(os.path.join(self.dir, "server.url"), "w") as f:
            f.write("http://127.0.0.1:9/token/\n")
        r = self.run_tool("--stop", self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.strip(), "agent-diff: сервер страницы уже погас — server.url от него убран")
        self.assertFalse(os.path.exists(os.path.join(self.dir, "server.url")))

    def test_stop_without_server_fails(self):
        r = self.run_tool("--stop", self.dir)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr.strip(), "agent-diff: сервер страницы уже погас")


if __name__ == "__main__":
    unittest.main()
