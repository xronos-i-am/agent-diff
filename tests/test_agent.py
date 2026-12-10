"""Текстовый протокол агента целиком в процессе: блоки ◆ agent-diff #N, ответы, вопросы,
повторный анализ и публикация — через InProcessClient поверх ReviewSession, без подпроцессов."""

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
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
# Паузы опроса сервера — ожидание без проверки: в тестах их нет
os.environ.setdefault("AGENT_DIFF_POLL_SCALE", "0")
import agent as agent_module
import catalog
from agent import (
    ask_question,
    next_messages,
    send_reply,
    serve_page,
    unanswered,
)
from client import InProcessClient
from session import ReviewSession, Timings

TOOL = os.path.abspath(os.path.join(SCRIPTS, "agent-diff"))
PATCH = "@@ -1,3 +1,3 @@\n line1\n-old2\n+new2\n line3\n"
# 1×1 PNG: сигнатура и структура настоящие, ядро их проверяет
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGP4DwQACfsD/fteaysAAAAASUVORK5CYII=")
IMAGE = {"url": f"data:image/png;base64,{base64.b64encode(PNG).decode()}", "mime": "image/png", "name": "shot.png"}
MESSAGE = {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "x = 1", "text": "зачем?"}


class AgentTest(unittest.TestCase):
    """Сценарии --next и --reply на InProcessClient: сервер, сокет и процессы не нужны."""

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
        self.timings = Timings(deliver_wait=0, listen_poll=0, events_wait=1, events_poll=0.01)
        self.session = ReviewSession(self.dir, timings=self.timings)
        self.client = InProcessClient(self.session)

    def queue(self, *messages):
        return [self.client.post(self.dir, "message", m)["id"] for m in messages]

    def next_(self, wait=0.05):
        return next_messages(self.dir, wait, client=self.client, timings=self.timings)

    def test_output_contract(self):
        self.queue(MESSAGE)
        payload = next_messages(self.dir, None, client=self.client, timings=self.timings)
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
                    "reply_cmd": f"{TOOL} reply {self.dir} 1",
                }
            ],
        )
        self.assertEqual(payload["state"], "messages")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir}")
        self.assertEqual(self.client.post(self.dir, "alive", {"tab": "t1"}), {"listening": True, "delivered": 1})

    def test_file_level_message_names_whole_file_without_side_or_lines(self):
        self.queue({"path": "a.py", "side": "new", "start": None, "end": None, "text": "удали файл целиком"})
        payload = self.next_()
        self.assertEqual(
            payload["display"].split("\n")[:2],
            ["◆ agent-diff #1 · a.py · файл целиком", "  комментарий: удали файл целиком"],
        )
        message = payload["messages"][0]
        self.assertEqual((message["path"], message["start"], message["end"]), ("a.py", None, None))

    def test_whole_file_question_reply_keeps_whole_file_anchor(self):
        qid = self.client.post(self.dir, "ask", {"text": "убрать файл?", "path": "a.py", "side": "new"})["id"]
        self.queue({"path": "a.py", "side": "new", "text": "да", "thread": qid})
        payload = self.next_()
        self.assertEqual(
            payload["display"].split("\n")[0],
            f"◆ agent-diff #2 · ответ на вопрос #{qid} · a.py · файл целиком",
        )
        message = payload["messages"][0]
        self.assertEqual((message["path"], message["start"], message["end"]), ("a.py", None, None))

    def test_reads_threads_file_once_per_batch_and_shows_external_threads(self):
        catalog.write_threads(
            self.dir,
            [
                {
                    "external_id": "gh:1",
                    "source": "github",
                    "url": "https://gh/t1",
                    "messages": [{"author": "dev", "body": "зачем?"}],
                },
                {
                    "external_id": "gl:2",
                    "source": "gitlab",
                    "url": "https://gl/t2",
                    "messages": [{"author": "rev", "body": "почему?"}],
                },
            ],
        )
        self.queue({"text": "раз", "external_id": "gh:1"}, {"text": "два", "external_id": "gl:2"})
        with mock.patch.object(catalog, "read_threads", wraps=catalog.read_threads) as read:
            payload = self.next_()
        self.assertEqual(read.call_count, 1)
        lines = payload["display"].split("\n")
        self.assertIn("  внешний тред GitHub: https://gh/t1", lines)
        self.assertIn("  внешний тред GitLab: https://gl/t2", lines)
        self.assertEqual([m.get("source") for m in payload["messages"]], ["github", "gitlab"])

    def test_fragment_replaces_code_in_block_and_comes_in_json(self):
        self.queue({**MESSAGE, "start_col": 5, "end_col": 9, "fragment": "= 1"})
        payload = self.next_()
        self.assertEqual(
            payload["display"].split("\n")[:3],
            ["◆ agent-diff #1 · a.py new:3", "  │ = 1", "  комментарий: зачем?"],
        )
        self.assertEqual(
            {k: payload["messages"][0][k] for k in ("start_col", "end_col", "fragment", "code")},
            {"start_col": 5, "end_col": 9, "fragment": "= 1", "code": "x = 1"},
        )

    def test_image_message_saves_file_and_next_reports_absolute_path(self):
        self.queue({**MESSAGE, "images": [IMAGE]})
        payload = self.next_()
        image_path = os.path.join(self.dir, "images")
        names = os.listdir(image_path)
        self.assertEqual(len(names), 1)
        self.assertRegex(names[0], r"^[0-9a-f]{16}\.png$")
        self.assertIn(f"  изображения:\n  {os.path.join(image_path, names[0])}\n", payload["display"])
        self.assertEqual(payload["messages"][0]["images"], [os.path.join(image_path, names[0])])
        with open(os.path.join(image_path, names[0]), "rb") as f:
            self.assertEqual(f.read(), PNG)

    def test_image_only_message_waits_for_reply_and_edit_keeps_images(self):
        self.queue({"path": "a.py", "side": "new", "images": [IMAGE]})
        # Правка текста не трогает вложения и разрешает оставить текст пустым
        self.assertEqual(self.client.post(self.dir, "edit", {"id": 1, "text": ""}), {})
        payload = self.next_()
        self.assertNotIn("комментарий:", payload["display"])
        self.assertIn("  изображения:\n", payload["display"])
        self.assertEqual(payload["messages"][0]["comment"], "")
        self.assertIn("reply_cmd", payload["messages"][0])
        self.assertEqual(unanswered(self.dir), [1])

        self.assertEqual(self.client.post(self.dir, "deliver", {"id": 1}), {"delivered": 1})
        self.assertEqual(next_messages(self.dir, 0.05, client=self.client, timings=self.timings)["state"], "empty")

    def test_feedback_images_reach_agent_and_get_absolute_paths(self):
        self.queue({"kind": "feedback", "text": "", "images": [IMAGE]})
        self.queue({"thread": 1, "text": "ещё вот тут", "images": [IMAGE]})
        out = self.next_()
        self.assertIn("◆ agent-diff #1 · фидбек\n", out["display"])
        self.assertIn("изображения:", out["display"])
        self.assertEqual(len(out["messages"][0]["images"]), 1)
        self.assertIn("◆ agent-diff #2 · фидбек · ответ в треде #1\n", out["display"])
        self.assertEqual(len(out["messages"][1]["images"]), 1)

    def test_queued_messages_come_in_one_batch(self):
        self.queue(MESSAGE, {**MESSAGE, "start": 7, "end": 9, "text": "а тут?"})
        payload = self.next_()
        self.assertEqual([f["id"] for f in payload["messages"]], [1, 2])
        self.assertIn("◆ agent-diff #1 · a.py new:3\n", payload["display"])
        self.assertIn("◆ agent-diff #2 · a.py new:7–9\n", payload["display"])
        self.assertEqual(self.client.post(self.dir, "alive", {"tab": "t1"})["delivered"], 2)

    def test_next_without_messages_times_out(self):
        payload = next_messages(self.dir, 0.05, client=self.client, timings=self.timings)
        self.assertEqual(
            payload,
            {
                "state": "empty",
                "messages": [],
                "display": f"сообщений нет — ждать дальше: {TOOL} next {self.dir} --wait 0.05",
                "next_cmd": f"{TOOL} next {self.dir} --wait 0.05",
            },
        )

    def test_wait_carries_into_printed_commands(self):
        self.queue(MESSAGE)
        payload = next_messages(self.dir, 540, client=self.client, timings=self.timings)
        self.assertIn(f"  ответ — текст в stdin: {TOOL} reply {self.dir} 1 --wait 540\n", payload["display"])
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir} --wait 540")
        self.assertEqual(payload["messages"][0]["reply_cmd"], f"{TOOL} reply {self.dir} 1 --wait 540")

    def test_new_next_takes_over_waiting(self):
        first, second = {}, {}

        def wait_first():
            first["payload"] = next_messages(self.dir, 5, client=self.client, timings=self.timings)

        def wait_second():
            second["payload"] = next_messages(self.dir, 5, client=self.client, timings=self.timings)

        first_thread = threading.Thread(target=wait_first)
        first_thread.start()
        time.sleep(0.05)
        second_thread = threading.Thread(target=wait_second)
        second_thread.start()
        time.sleep(0.05)
        self.queue(MESSAGE)
        first_thread.join(5)
        second_thread.join(5)
        self.assertEqual(first["payload"]["state"], "superseded")
        self.assertIsNone(first["payload"]["next_cmd"])
        self.assertTrue(second["payload"]["display"].startswith("◆ agent-diff #1 · a.py new:3\n"), second["payload"])

    def test_reply_closes_only_specific_target_in_unanswered_and_waits_after_last(self):
        self.queue(MESSAGE, {**MESSAGE, "text": "а тут?"})
        self.next_()

        # Отвечаем сначала на #2: #1 остаётся в unanswered!
        second = send_reply(self.dir, 2, "ответ на второе", client=self.client, timings=self.timings)
        self.assertEqual((second["id"], second["replied"], second["state"]), (3, 2, "waiting"))
        self.assertIn("ответ #3 на #2 на странице\nждут ответа: #1", second["display"])
        self.assertEqual(unanswered(self.dir), [1])

        result = {}

        def replier():
            result["payload"] = send_reply(
                self.dir, 1, "ответ на первое", wait=5, client=self.client, timings=self.timings
            )

        first = threading.Thread(target=replier)
        first.start()
        deadline = time.time() + 5
        while time.time() < deadline and not catalog.load_journal(self.dir).message(4):
            time.sleep(0.01)
        [third_id] = self.queue({**MESSAGE, "text": "третье?"})
        first.join(5)
        payload = result["payload"]
        self.assertEqual(third_id, 5)
        self.assertEqual((payload["id"], payload["replied"], payload["state"]), (4, 1, "messages"))
        self.assertTrue(
            payload["display"].startswith("ответ #4 на #1 на странице\n◆ agent-diff #5"), payload["display"]
        )

    def test_reply_to_agent_comment_question_summary_and_group_description_in_next(self):
        self.client.post(
            self.dir,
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
        self.client.post(self.dir, "ask", {"text": "так задумано?"})
        # #1=summary, #2=group desc, #3=comment, #4=question
        self.queue(
            {"text": "уточни summary", "thread": 1},
            {"text": "почему группа?", "thread": 2},
            {"path": "a.py", "side": "new", "start": 2, "end": 2, "text": "а клиенты?", "thread": 3},
            {"text": "намеренно", "thread": 4},
        )
        out = self.next_()["display"]
        self.assertIn("◆ agent-diff #5 · ответ на summary #1\n  твоё summary:\n  🤖 суть MR\n  🤖 вторая строка", out)
        self.assertIn("◆ agent-diff #6 · ответ на описание группы #2\n  твоё описание группы:\n  🤖 новый флаг", out)
        self.assertIn(
            "◆ agent-diff #7 · ответ на комментарий #3 · a.py new:2\n  твой комментарий:\n  🤖 порт сменился", out
        )
        self.assertIn("◆ agent-diff #8 · ответ на вопрос #4\n  твой вопрос:\n  🤖 так задумано?", out)

    def test_thread_reply_shows_last_agent_answer_instead_of_code(self):
        self.queue(MESSAGE)
        self.client.post(self.dir, "reply", {"id": 1, "text": "старый ответ"})
        self.client.post(self.dir, "reply", {"id": 1, "text": "чтобы `x` был задан"})
        self.queue({**MESSAGE, "text": "а если нет?", "thread": 1})

        out = self.next_()["display"]
        thread_block = out.split("◆ agent-diff #4")[1]
        self.assertTrue(thread_block.startswith(" · ответ в треде #1 · a.py new:3"), thread_block)
        self.assertIn("  🤖 чтобы `x` был задан", thread_block)
        self.assertNotIn("старый ответ", thread_block)
        self.assertNotIn("x = 1", thread_block)
        self.assertIn("комментарий: а если нет?", thread_block)

    def test_feedback_thread_and_length_check(self):
        self.queue({"kind": "feedback", "text": "не работает кнопка"})
        with self.assertRaises(ValueError) as e:
            send_reply(self.dir, 1, "я" * 700, wait=0.05, client=self.client, timings=self.timings)
        self.assertIn("4 096 байт", str(e.exception))

        payload = send_reply(
            self.dir, 1, "### Что получилось\nничего", wait=0.05, client=self.client, timings=self.timings
        )
        self.assertEqual((payload["id"], payload["replied"]), (2, 1))

        self.queue({"text": "и ещё вот это", "thread": 1})
        out = self.next_()["display"]
        self.assertIn("◆ agent-diff #3 · фидбек · ответ в треде #1\n", out)
        self.assertIn("  твой последний ответ в треде:\n  🤖 ### Что получилось", out)

    def test_create_issue_feedback_goes_straight_to_issue(self):
        self.queue({"kind": "feedback", "text": "не работает кнопка", "action": "create_issue"})
        payload = self.next_()
        self.assertIn("◆ agent-diff #1 · фидбек · сразу в issue\n", payload["display"])
        self.assertEqual(payload["messages"][0]["action"], "create_issue")
        self.assertEqual(payload["messages"][0]["kind"], "feedback")

    def test_publish_and_thread_issue_actions_reach_agent(self):
        # Публикация итога — ответ в треде комментария: действие приходит полем, заголовок остаётся обычным
        self.queue(MESSAGE)
        self.next_()
        self.client.post(self.dir, "reply", {"id": 1, "text": "чтобы `x` был задан"})
        self.queue({**MESSAGE, "text": "опубликуй", "thread": 1, "action": "publish"})
        publish = self.next_()
        self.assertIn("◆ agent-diff #3 · ответ в треде #1 · a.py new:3\n", publish["display"])
        self.assertEqual(publish["messages"][0]["action"], "publish")

        # «Создать issue» в треде фидбека: своего kind у ответа нет, но агент видит и вид треда, и действие
        self.queue({"kind": "feedback", "text": "не работает кнопка"})
        self.queue({"thread": 4, "text": "создай issue", "action": "create_issue"})
        payload = self.next_()
        self.assertIn("◆ agent-diff #5 · фидбек · ответ в треде #4\n", payload["display"])
        issue = payload["messages"][1]
        self.assertEqual((issue["kind"], issue["action"]), ("feedback", "create_issue"))

        # Обычный фидбек просит черновик на просмотр
        self.queue({"kind": "feedback", "text": "ещё одно", "action": "write_draft"})
        self.assertEqual(self.next_()["messages"][0]["action"], "write_draft")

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
        out = self.next_()["display"]
        self.assertIn(f"  разобрать заново: cd '{root}' && {TOOL} prepare --dir {self.dir}", out)

    def test_reanalyze_hides_old_undelivered_messages_from_next(self):
        self.queue({**MESSAGE, "text": "старое сообщение"})
        self.queue({"kind": "reanalyze"})

        payload = self.next_()
        self.assertEqual([m["id"] for m in payload["messages"]], [2])
        self.assertEqual(payload["messages"][0]["kind"], "reanalyze")
        self.assertIn("повторный анализ", payload["display"])
        self.assertNotIn("старое сообщение", payload["display"])
        self.assertEqual(unanswered(self.dir), [])

    def test_reply_to_unknown_or_hidden_message_fails(self):
        self.client.post(self.dir, "ask", {"text": "вопрос?"})
        # Повторный анализ скрывает прежний вопрос насовсем: отвечать в него уже нельзя
        self.client.post(self.dir, "message", {"kind": "reanalyze"})
        for num in (7, 1):
            with self.assertRaisesRegex(ValueError, f"нет сообщения #{num} или оно удалено"):
                send_reply(self.dir, num, "ответ", client=self.client, timings=self.timings)

    def test_next_brings_answer_from_soft_deleted_thread_and_delete_keeps_it(self):
        self.client.post(self.dir, "ask", {"text": "вопрос?"})
        deleted = agent_module.delete_message(self.dir, 1, client=self.client)
        self.assertEqual(deleted["deleted"], 1)
        self.assertIn("помечено удалённым", deleted["display"])
        self.client.post(self.dir, "message", {"thread": 1, "text": "ответ в удалённом треде"})

        payload = self.next_()
        self.assertEqual([m["id"] for m in payload["messages"]], [2])
        self.assertIn("ответ в удалённом треде", payload["display"])
        self.assertEqual(unanswered(self.dir), [2])

    def test_next_after_page_closed_delivers_messages_without_reply_cmd(self):
        self.queue(MESSAGE)
        catalog.mark_page_closed(self.dir)

        payload = self.next_(wait=1)
        self.assertEqual(payload["state"], "messages")
        self.assertTrue(payload["page_closed"])
        self.assertTrue(payload["messages"][0]["page_closed"])
        self.assertNotIn("reply_cmd", payload["messages"][0])
        self.assertIn("страница закрыта: ответьте в чате", payload["display"])
        self.assertIsNone(payload["next_cmd"])
        self.assertEqual(unanswered(self.dir), [1])

    def test_next_after_page_closed_without_messages_is_done(self):
        catalog.mark_page_closed(self.dir)

        payload = self.next_(wait=0.05)
        self.assertEqual(payload["state"], "done")
        self.assertEqual(payload["display"], "разбор окончен: страница закрыта")
        self.assertIsNone(payload["next_cmd"])

    def test_next_waits_through_reload_grace(self):
        catalog.mark_page_closed(self.dir)
        timings = Timings(deliver_wait=0, listen_poll=0.01, page_close_wait=0.8)
        result = {}
        waiter = threading.Thread(
            target=lambda: result.setdefault(
                "payload", next_messages(self.dir, 0.3, client=self.client, timings=timings)
            )
        )
        waiter.start()
        time.sleep(0.1)
        # Перезагрузка страницы: маркер снят до конца паузы, и ожидание продолжается
        catalog.clear_page_closed(self.dir)
        waiter.join(3)
        self.assertEqual(result["payload"]["state"], "empty")

    def test_ask_and_reply_do_not_touch_closed_page(self):
        catalog.mark_page_closed(self.dir)

        asked = ask_question(self.dir, "намеренно?", client=self.client)
        self.assertTrue(asked["page_closed"])
        self.assertIn("задайте его в чате", asked["display"])

        replied = send_reply(self.dir, 1, "ответ", client=self.client, timings=self.timings)
        self.assertEqual(replied["state"], "done")
        self.assertTrue(replied["page_closed"])
        self.assertIn("ответьте в чате", replied["display"])
        self.assertEqual(self.session.journal.active_messages(), [])

    def test_annotate_stops_reanalysis_when_page_closed(self):
        catalog.mark_page_closed(self.dir)

        payload = agent_module.annotate(self.dir, [{"op": "summary", "text": "суть"}], client=self.client)
        self.assertTrue(payload["page_closed"])
        self.assertEqual(payload["display"], "повторный анализ прекращён: страница закрыта")
        self.assertIsNone(self.session.journal.active_summary())


class ServePageTest(unittest.TestCase):
    """In-process RED-тесты связки serve_page (открытие Страницы + ожидание сообщений)."""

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
        self.timings = Timings(deliver_wait=0, listen_poll=0.01, events_wait=1, events_poll=0.01, page_close_wait=0.02)
        self.session = ReviewSession(self.dir, timings=self.timings)
        self.client = InProcessClient(self.session)
        self.open_calls = []

    def tearDown(self):
        # [INV-1] В момент открытия Страницы через serve Слушатель агента уже в состоянии слушает
        for call in self.open_calls:
            self.assertIsNotNone(call["alive"], "[INV-1] agent.alive должен быть выставлен до открытия вкладки")

    def make_open_fn(self, payload=None, *, on_open=None):
        def _open(path, *, auto=True):
            self.open_calls.append({"path": path, "auto": auto, "alive": catalog.alive_at(path)})
            if on_open is not None:
                on_open()
            return 0, payload if payload is not None else {"url": "http://127.0.0.1:1/tok/"}

        return _open

    def queue(self, *messages):
        return [self.client.post(self.dir, "message", m)["id"] for m in messages]

    def test_rule_4_1_first_serve_touches_alive_before_open_and_delivers(self):
        """[RULE-4.1] Первый показ Страницы включает Слушатель до открытия вкладки и доставляет Сообщение."""
        # Given
        self.queue(MESSAGE)
        open_fn = self.make_open_fn()
        # When
        payload = serve_page(self.dir, wait=60, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertIsInstance(payload, dict)
        self.assertEqual(len(self.open_calls), 1)
        self.assertTrue(self.open_calls[0]["auto"])
        self.assertIsNotNone(self.open_calls[0]["alive"])
        self.assertEqual(payload["state"], "messages")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir} --wait 60")
        self.assertEqual(payload["messages"][0]["reply_cmd"], f"{TOOL} reply {self.dir} 1 --wait 60")

    def test_rule_4_2_repeat_serve_reuses_open_page(self):
        """[RULE-4.2] Повторный serve при уже открытой Странице переиспользует сервер без второй вкладки."""
        # Given
        self.queue(MESSAGE)
        open_fn = self.make_open_fn({"url": "http://127.0.0.1:1/tok/", "already": True})
        # When
        payload = serve_page(self.dir, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertIsInstance(payload, dict)
        self.assertEqual(len(self.open_calls), 1)
        self.assertTrue(self.open_calls[0]["auto"])
        self.assertEqual(payload["state"], "messages")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir}")

    def test_rule_4_3_page_closed_during_wait_returns_done(self):
        """[RULE-4.3] Закрытие Страницы во время ожидания serve завершает его со state done."""

        # Given
        def close_later():
            t = threading.Timer(0.03, catalog.mark_page_closed, args=(self.dir,))
            t.start()
            self.addCleanup(t.join, 2)
            self.addCleanup(t.cancel)

        open_fn = self.make_open_fn(on_open=close_later)
        # When
        payload = serve_page(self.dir, wait=1, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["state"], "done")
        self.assertIsNone(payload["next_cmd"])

    def test_rule_4_4_superseded_by_next_returns_superseded(self):
        """[RULE-4.4] Перехват ожидания serve новым вызовом next завершает serve со state superseded."""

        # Given
        def hijack():
            t = threading.Timer(
                0.03,
                next_messages,
                args=(self.dir, 0.02),
                kwargs={"client": self.client, "timings": self.timings},
            )
            t.start()
            self.addCleanup(t.join, 2)
            self.addCleanup(t.cancel)

        open_fn = self.make_open_fn(on_open=hijack)
        # When
        payload = serve_page(self.dir, wait=1, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["state"], "superseded")
        self.assertIsNone(payload["next_cmd"])

    def test_edge_4_1_wait_expires_returns_empty(self):
        """[EDGE-4.1] Истечение срока --wait без Сообщений завершает serve со state empty."""
        # Given
        open_fn = self.make_open_fn()
        # When
        payload = serve_page(self.dir, wait=0.05, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["state"], "empty")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir} --wait 0.05")

    def test_rule_5_1_closed_page_without_reopen_returns_done(self):
        """[RULE-5.1] Отказ повторного открытия при закрытой Странице без --reopen."""
        # Given
        catalog.mark_page_closed(self.dir)
        open_fn = self.make_open_fn()
        # When
        payload = serve_page(self.dir, reopen=False, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertIsInstance(payload, dict)
        self.assertEqual(self.open_calls, [])
        self.assertIsNone(catalog.alive_at(self.dir))
        self.assertEqual(payload["state"], "done")
        self.assertTrue(payload.get("page_closed"))
        self.assertIsNone(payload["next_cmd"])

    def test_rule_6_1_reopen_closed_page_delivers_message(self):
        """[RULE-6.1] Повторное открытие закрытой Страницы с флагом --reopen."""
        # Given
        catalog.mark_page_closed(self.dir)
        self.queue(MESSAGE)
        open_fn = self.make_open_fn(on_open=lambda: catalog.clear_page_closed(self.dir))
        # When
        payload = serve_page(self.dir, reopen=True, wait=60, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertIsInstance(payload, dict)
        self.assertEqual(len(self.open_calls), 1)
        self.assertFalse(self.open_calls[0]["auto"])
        self.assertIsNotNone(self.open_calls[0]["alive"])
        self.assertEqual(payload["state"], "messages")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir} --wait 60")

    def test_rule_6_3_reopen_page_closed_during_wait_returns_done(self):
        """[RULE-6.3] Закрытие Страницы во время ожидания serve --reopen завершает его со state done."""
        # Given
        catalog.mark_page_closed(self.dir)

        def reopen_then_close():
            catalog.clear_page_closed(self.dir)
            t = threading.Timer(0.03, catalog.mark_page_closed, args=(self.dir,))
            t.start()
            self.addCleanup(t.join, 2)
            self.addCleanup(t.cancel)

        open_fn = self.make_open_fn(on_open=reopen_then_close)
        # When
        payload = serve_page(self.dir, reopen=True, wait=1, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["state"], "done")
        self.assertIsNone(payload["next_cmd"])

    def test_rule_6_4_reopen_superseded_returns_superseded(self):
        """[RULE-6.4] Перехват ожидания serve --reopen новым вызовом next завершает его со state superseded."""
        # Given
        catalog.mark_page_closed(self.dir)

        def reopen_then_hijack():
            catalog.clear_page_closed(self.dir)
            t = threading.Timer(
                0.03,
                next_messages,
                args=(self.dir, 0.02),
                kwargs={"client": self.client, "timings": self.timings},
            )
            t.start()
            self.addCleanup(t.join, 2)
            self.addCleanup(t.cancel)

        open_fn = self.make_open_fn(on_open=reopen_then_hijack)
        # When
        payload = serve_page(self.dir, reopen=True, wait=1, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["state"], "superseded")
        self.assertIsNone(payload["next_cmd"])

    def test_edge_6_1_reopen_wait_expires_returns_empty(self):
        """[EDGE-6.1] Истечение срока --wait без Сообщений завершает serve --reopen со state empty."""
        # Given
        catalog.mark_page_closed(self.dir)
        open_fn = self.make_open_fn(on_open=lambda: catalog.clear_page_closed(self.dir))
        # When
        payload = serve_page(
            self.dir, reopen=True, wait=0.05, open_fn=open_fn, client=self.client, timings=self.timings
        )
        # Then
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload["state"], "empty")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir} --wait 0.05")

    def test_inv_3_serve_independent_of_harness_env(self):
        """[INV-3] Поведение serve одинаково в любом окружении и не зависит от переменных харнесса."""
        # Given
        open_fn = self.make_open_fn()
        # When
        with mock.patch.dict(os.environ, {"CLAUDECODE": "1", "CODEX_SANDBOX": "1"}, clear=False):
            with_env = serve_page(self.dir, wait=0.05, open_fn=open_fn, client=self.client, timings=self.timings)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CLAUDECODE", None)
            os.environ.pop("CODEX_SANDBOX", None)
            without_env = serve_page(self.dir, wait=0.05, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertIsInstance(with_env, dict)
        self.assertEqual(with_env, without_env)

    def test_mut_when_4_1_without_serve_listener_stays_inactive(self):
        """[MUT-WHEN-4.1] Без вызова serve Слушатель агента остаётся неактивным, а вкладка не открывается."""
        # Given
        self.make_open_fn()
        # When — serve_page не вызывается
        # Then
        self.assertEqual(self.open_calls, [])
        self.assertIsNone(catalog.alive_at(self.dir))

    def test_mut_given_4_2_closed_page_without_reopen_does_not_open(self):
        """[MUT-GIVEN-4.2] При закрытой Странице serve без --reopen не открывает вкладку и не включает Слушатель."""
        # Given
        catalog.mark_page_closed(self.dir)
        open_fn = self.make_open_fn()
        # When
        serve_page(self.dir, reopen=False, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertEqual(self.open_calls, [])
        self.assertIsNone(catalog.alive_at(self.dir))
        self.assertTrue(catalog.page_closed(self.dir))

    def test_mut_given_6_1_without_reopen_closed_page_stays_closed(self):
        """[MUT-GIVEN-6.1] Без флага --reopen закрытая Страница остаётся в состоянии закрыта."""
        # Given
        catalog.mark_page_closed(self.dir)
        open_fn = self.make_open_fn()
        # When
        serve_page(self.dir, reopen=False, open_fn=open_fn, client=self.client, timings=self.timings)
        # Then
        self.assertTrue(catalog.page_closed(self.dir))
        self.assertEqual(self.open_calls, [])


class WaitWithoutTimeoutTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        with open(os.path.join(self.dir, "map.json"), "w") as f:
            json.dump({"title": "t", "head": "h", "files": []}, f)
        self.timings = Timings(listen_poll=0.01, page_close_wait=0.01)
        self.session = ReviewSession(self.dir, timings=self.timings)
        self.client = InProcessClient(self.session)

    def tearDown(self):
        shutil.rmtree(self.dir)

    def test_wait_none_does_not_timeout_and_returns_messages(self):
        """Ожидание без ограничения времени не прерывается по сроку и возвращает next_cmd без --wait."""
        now = [1000.0]
        calls = [0]

        def fake_time():
            calls[0] += 1
            if calls[0] == 2:
                now[0] += 300.0
            if calls[0] == 4:
                self.session.journal.add_human_message(MESSAGE)
            return now[0]

        with mock.patch("agent.time.time", side_effect=fake_time):
            payload = next_messages(self.dir, None, client=self.client, timings=self.timings)

        self.assertEqual(payload["state"], "messages")
        self.assertEqual(payload["next_cmd"], f"{TOOL} next {self.dir}")
        self.assertNotIn("--wait", payload["messages"][0]["reply_cmd"])

    def test_wait_none_exits_done_on_page_closed_after_long_pause(self):
        """Ожидание без ограничения времени завершается итогом done при закрытии страницы после долгой паузы."""
        now = [1000.0]
        calls = [0]

        def fake_time():
            calls[0] += 1
            if calls[0] == 2:
                now[0] += 300.0
            if calls[0] == 4:
                catalog.mark_page_closed(self.dir)
            return now[0]

        with mock.patch("agent.time.time", side_effect=fake_time):
            payload = next_messages(self.dir, None, client=self.client, timings=self.timings)

        self.assertEqual(payload["state"], "done")
        self.assertTrue(payload.get("page_closed"))

    def test_wait_none_exits_superseded_after_long_pause(self):
        """Ожидание без ограничения времени завершается superseded при перехвате новым ожиданием."""
        now = [1000.0]
        calls = [0]

        def fake_time():
            calls[0] += 1
            if calls[0] == 2:
                now[0] += 300.0
            if calls[0] == 4:
                catalog.take_wait(self.dir)
            return now[0]

        with mock.patch("agent.time.time", side_effect=fake_time):
            payload = next_messages(self.dir, None, client=self.client, timings=self.timings)

        self.assertEqual(payload["state"], "superseded")
        self.assertIsNone(payload["next_cmd"])

    def test_wait_none_detects_crashed_server_via_is_gone(self):
        """Ожидание без ограничения времени обнаруживает падение сервера через is_gone и возвращает done."""
        gone = [False]

        class CrashingClient(InProcessClient):
            def has_server(self, path):
                return True

            def is_gone(self, path):
                return gone[0]

        client = CrashingClient(self.session)
        result = {}

        def runner():
            result["payload"] = next_messages(self.dir, None, client=client, timings=self.timings)

        thread = threading.Thread(target=runner)
        thread.start()
        time.sleep(0.05)
        gone[0] = True
        thread.join(0.5)
        alive = thread.is_alive()
        if alive:
            catalog.mark_page_closed(self.dir)
            thread.join(1.0)
        self.assertFalse(alive, "next_messages не обнаружил падение сервера через is_gone")
        self.assertEqual(result["payload"]["state"], "done")


if __name__ == "__main__":
    unittest.main()
