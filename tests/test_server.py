"""Сервер страницы и watch: когда агент слушает, когда сервер гаснет, и живой обмен фрагментом."""

import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
from server import DELIVER_WAIT, NO_AGENT_IDLE, TAB_TTL, WATCH_TTL, listening, should_stop  # noqa: E402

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


class ExchangeTest(unittest.TestCase):
    """Настоящие --serve и --watch: фрагмент доходит, а watch выходит вслед за остановленным сервером."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump({"title": "t", "files": []}, f)
        tool = os.path.join(SCRIPTS, "agent-diff")
        self.server = subprocess.Popen([sys.executable, "-B", tool, "--serve", self.dir, "--no-open"],
                                       stdout=subprocess.PIPE, text=True)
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

    def post(self, action, body):
        req = urllib.request.Request(self.url + action, json.dumps(body).encode(),
                                     {"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=DELIVER_WAIT + 5) as r:
            return json.load(r)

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
        self.assertTrue(out.rstrip().endswith("разбор окончен: страница закрыта"), out)

    def test_post_without_token_is_rejected(self):
        base = self.url.rsplit("/", 2)[0] + "/"
        req = urllib.request.Request(base + "alive", b"{}", {"Content-Type": "application/json"})
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        self.assertEqual(e.exception.code, 404)
        e.exception.close()


if __name__ == "__main__":
    unittest.main()
