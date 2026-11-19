"""Интеграционные тесты UI страницы в реальном Chromium через Playwright."""

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
os.environ.setdefault("AGENT_DIFF_POLL_SCALE", "0")
import page as page_mod


def launch_browser(pw, pw_error):
    try:
        return pw.chromium.launch()
    except pw_error:
        try:
            return pw.chromium.launch(channel="chrome")
        except pw_error:
            return None


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class PageUiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import Error as PlaywrightError
            from playwright.sync_api import sync_playwright
        except ImportError as e:
            raise unittest.SkipTest("playwright не установлен") from e
        cls._pw_cm = sync_playwright()
        cls._pw = cls._pw_cm.__enter__()
        cls._browser = launch_browser(cls._pw, PlaywrightError)
        if cls._browser is None:
            cls._pw_cm.__exit__(None, None, None)
            raise unittest.SkipTest("браузер Chromium/Chrome не установлен")
        # Один контекст на класс: страница тянет библиотеки с CDN, и кэш браузера делит их между тестами.
        # Приложение не пользуется localStorage/cookie, поэтому состояния тестов не пересекаются.
        cls._context = cls._browser.new_context(viewport={"width": 1280, "height": 800})

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "_context", None):
            cls._context.close()
        if getattr(cls, "_browser", None):
            cls._browser.close()
        if getattr(cls, "_pw_cm", None):
            cls._pw_cm.__exit__(None, None, None)

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-ui-")
        self.env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
                "XDG_CONFIG_HOME": os.path.join(self.tmp, "config"),
            },
        )
        self.env.start()
        self.repo = os.path.join(self.tmp, "repo")
        sh("git", "init", "-q", "-b", "main", self.repo)
        self.write("src/app.py", "def f():\n    return 1\n")
        self.write("docs/guide.md", "# Заголовок\n\n```python\nx = 1\n```\n")
        sh("git", "add", ".", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "init", cwd=self.repo)
        self.write("src/app.py", "def f():\n    return 200\n")
        self.write("src/extra.py", "a = 1\nb = 2\n")
        self.write("docs/guide.md", "# Заголовок\n\nНовый абзац.\n\n```python\nx = 2\n```\n")
        self.review = os.path.join(self.tmp, "review")
        sh(sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "--prepare", self.review, cwd=self.repo)
        with open(os.path.join(self.review, "annotations.json"), "w") as f:
            json.dump(
                {
                    "summary": "Общее резюме\n\n```python\nok = True\n```",
                    "groups": [
                        {
                            "id": "main",
                            "title": "Основное",
                            "description": "Группа с `markdown`\n\n```python\nflag = True\n```",
                            "files": [
                                {"path": "src/app.py", "role": "read", "note": "проверь `f()`"},
                                {"path": "docs/guide.md", "role": "read"},
                                {"path": "src/extra.py", "role": "same"},
                            ],
                        }
                    ],
                    "comments": [
                        {"id": "c1", "path": "src/app.py", "side": "new", "line": 2, "text": "Комментарий агента"},
                    ],
                },
                f,
            )

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    @contextlib.contextmanager
    def serve(self):
        proc = subprocess.Popen(
            [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "--serve", self.review, "--no-open"],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            url = json.loads(proc.stdout.readline())["url"]
            yield url
        finally:
            subprocess.run(
                [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "--stop", self.review],
                capture_output=True,
                check=False,
            )
            proc.wait()
            proc.stdout.close()

    def test_preact_ui_interactions_floating_and_export(self):
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 0}'
                ),
            )
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")

            # Контракты window.D и window.rebuild + подсветка режима в шапке (live vs снимок)
            has_contract = page.evaluate("() => Boolean(window.D && typeof window.rebuild === 'function')")
            self.assertTrue(has_contract)
            self.assertEqual(page.locator('[data-mode="live"]').count(), 1)

            # Подсветка markdown через MutationObserver
            page.wait_for_selector("#general [data-md] [data-md-code][data-highlighted]")

            # Описание группы — такой же отвечаемый тред, как общий summary: кнопки ответа и «решено»
            group_box = page.locator("#g0 [data-sent-file]")
            self.assertEqual(group_box.count(), 1)
            self.assertEqual(group_box.locator('[data-a="reply"]').count(), 1)
            self.assertEqual(group_box.locator('[data-a="resolve"]').count(), 1)
            page.wait_for_selector("#g0 [data-md] [data-md-code][data-highlighted]")
            group_box.locator('[data-a="resolve"]').click()
            page.locator("#g0 [data-sent-file]").get_by_text("✓ решено").wait_for()
            # Решённый тред свёрнут до первого сообщения: клик раскрывает его обратно
            page.locator('#g0 [data-sent-file] [role="button"]').first.click()
            page.wait_for_function("() => !document.querySelector('#g0 [data-sent-file] [role=\"button\"]')")

            # Боковая панель: 3 вкладки и сворачивание каталога в дереве
            page.click("#count-btn")
            page.wait_for_selector("#panel:not([hidden])")
            self.assertGreater(page.locator("#panel [data-panel-item]").count(), 0)
            page.click('#panel [data-tab="order"]')
            self.assertGreater(page.locator("#panel [data-target]").count(), 0)
            page.click('#panel [data-tab="tree"]')
            self.assertGreater(page.locator("#panel [data-dir]").count(), 0)
            first_dir = page.locator("#panel [data-dir]").first
            first_dir.click()
            self.assertEqual(first_dir.get_attribute("aria-expanded"), "false")
            page.click('#panel [data-a="close-panel"]')

            # Вкладка сворачивания/разворачивания и чекбокс "просмотрен"
            app_sel = '[data-file-card][data-path="src/app.py"]'
            extra_sel = '[data-file-card][data-path="src/extra.py"]'
            self.assertTrue(page.eval_on_selector(app_sel, "el => el.hasAttribute('data-open')"))
            self.assertFalse(page.eval_on_selector(extra_sel, "el => el.hasAttribute('data-open')"))
            page.click(f"{app_sel} [data-viewed-toggle]")
            self.assertFalse(page.eval_on_selector(app_sel, "el => el.hasAttribute('data-open')"))
            page.click('#barhost [data-a="open"]')
            self.assertTrue(page.eval_on_selector(app_sel, "el => el.hasAttribute('data-open')"))

            # Выделение строки и позиционирование #ask-btn и #ask через @floating-ui/dom внутри окна
            page.evaluate(
                """(sel) => {
                const tr = document.querySelectorAll(sel + ' [data-diff-pane]')[1].querySelectorAll('[data-diff-row]')[1];
                const ctn = tr.querySelector('.d2h-code-line-ctn');
                const range = document.createRange();
                range.selectNodeContents(ctn);
                const s = window.getSelection();
                s.removeAllRanges();
                s.addRange(range);
                tr.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
            }""",
                app_sel,
            )
            page.wait_for_selector("#ask-btn", state="visible")
            btn_box = page.locator("#ask-btn").bounding_box()
            self.assertIsNotNone(btn_box)
            self.assertGreaterEqual(btn_box["x"], 0)
            self.assertGreaterEqual(btn_box["y"], 0)
            self.assertLessEqual(btn_box["x"] + btn_box["width"], 1280)
            self.assertLessEqual(btn_box["y"] + btn_box["height"], 800)

            page.click("#ask-btn")
            page.wait_for_selector("#ask", state="visible")
            ask_box = page.locator("#ask").bounding_box()
            self.assertIsNotNone(ask_box)
            self.assertGreaterEqual(ask_box["x"], 0)
            self.assertGreaterEqual(ask_box["y"], 0)
            self.assertLessEqual(ask_box["x"] + ask_box["width"], 1280)
            self.assertLessEqual(ask_box["y"] + ask_box["height"], 800)

            page.fill("#ask [data-ask-input]", "Вопрос по строке")
            page.click('#ask [data-a="send"]')
            page.wait_for_selector(f'{app_sel} [data-cmt-row][data-cmt-kind="sent"]:has-text("Вопрос по строке")')
            # Отправка комментария панель не открывает: человек остаётся на странице
            self.assertTrue(page.locator("#panel").is_hidden())

            # Ответ на комментарий агента: пока агент не ответил, тред ждёт, и «решено» не показывается — иначе
            # ответ агента пришёл бы в свёрнутый тред, а «изменить/отменить» из очереди пропали бы
            page.locator(f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-a="reply"]').first.click()
            page.wait_for_selector("#ask", state="visible")
            page.fill("#ask [data-ask-input]", "Уточнение")
            page.click('#ask [data-a="send"]')
            replied = page.locator(
                f'{app_sel} [data-cmt-row]:not([data-ghost])[data-cmt-kind="sent"]:has-text("Уточнение")'
            )
            replied.wait_for()
            replied.locator('[data-a="edit-message"]').wait_for()
            self.assertEqual(replied.locator('[data-a="resolve"]').count(), 0)
            self.assertEqual(replied.locator('[data-a="edit-message"]').count(), 1)

            # Кнопка "Свернуть всё" и rebuild с сохранением data-drawn
            page.click('#barhost [data-a="close"]')
            page.wait_for_function("(sel) => !document.querySelector(sel).hasAttribute('data-open')", arg=extra_sel)
            page.evaluate("() => window.rebuild(JSON.parse(JSON.stringify(window.D)))")
            self.assertTrue(page.eval_on_selector(app_sel, "el => el.dataset.drawn === '1'"))
            # При отсутствии live в данных шапка показывает фиксированный снимок, а затем можно вернуть live
            page.evaluate("() => { const d = JSON.parse(JSON.stringify(window.D)); d.live = null; window.rebuild(d); }")
            self.assertEqual(page.locator('[data-mode="snapshot"]').count(), 1)
            page.evaluate(
                "() => { const d = JSON.parse(JSON.stringify(window.D)); d.live = {root: '.'}; window.rebuild(d); }"
            )
            self.assertEqual(page.locator('[data-mode="live"]').count(), 1)

            # Проверка живого экспорта HTML: #root в клоне пуст, в #data exported:true, и копия открывается в VIEW
            with page.expect_download() as dl_info:
                page.evaluate("() => { delete window.showSaveFilePicker; }")
                page.click('#barhost [data-a="save-html"]')
            download = dl_info.value
            exported_path = os.path.join(self.tmp, "exported.html")
            download.save_as(exported_path)
            with open(exported_path) as f:
                exported_html = f.read()
            self.assertIn('<div id="root"></div>', exported_html)
            self.assertIn('"exported":true', exported_html)

            view_page = self._context.new_page()
            view_page.on("pageerror", lambda e: errors.append(str(e)))
            view_page.goto(f"file://{exported_path}", wait_until="load")
            view_page.wait_for_selector("#root [data-file-card]")
            self.assertEqual(view_page.locator('#barhost [data-a="save-html"]').count(), 0)
            self.assertFalse(view_page.eval_on_selector(app_sel, "el => el.hasAttribute('data-open')"))
            view_page.click(f"{app_sel} > [data-file-summary]")
            view_page.wait_for_selector(f'{app_sel}[data-open][data-drawn="1"]')
            self.assertEqual(
                view_page.locator(f'{app_sel} [data-cmt-row]:not([data-ghost])[data-cmt-kind="sent"]').count(), 2
            )
            view_page.close()
            page.close()
            self.assertEqual(errors, [])

    def test_feedback_button_drafts_issue_and_export_links_to_form(self):
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 0}'
                ),
            )
            # Агент не слушает: сообщение всё равно записывается, а его номер возвращается странице
            page.route(
                "**/message",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"id": 1, "delivered": true}'
                ),
            )
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            # Страница прокручена донизу: фидбек не должен вернуть её к «Общим»
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            self.assertGreater(page.evaluate("() => window.scrollY"), 0)
            before = page.evaluate("() => window.scrollY")

            button = page.locator('#barhost [data-a="feedback"]')
            self.assertEqual(button.count(), 1)
            self.assertEqual(button.evaluate("el => el.tagName"), "BUTTON")
            button.click()
            page.wait_for_selector("#ask", state="visible")
            page.fill("#ask [data-ask-input]", "кнопка не работает")
            page.click('#ask [data-a="send"]')

            branch = page.locator('#general [data-sent-file]:has-text("кнопка не работает")')
            branch.wait_for()
            # Отправка не открывает панель: человек остаётся там, где читал, а тред виден в «Общих»
            self.assertTrue(page.locator("#panel").is_hidden())
            # Фидбек не уводит страницу к «Общим»: человек остаётся там, где читал
            page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
            self.assertEqual(page.evaluate("() => window.scrollY"), before)
            # Панель по клику на счётчик открывается на этом треде: он подсвечен, у него свой номер
            page.click("#count-btn")
            page.wait_for_selector("#panel:not([hidden])")
            current = page.locator("#panel [data-panel-item]", has_text="кнопка не работает")
            self.assertEqual(current.count(), 1)
            # «Создать issue» — только у ответа агента: до черновика публиковать нечего
            self.assertEqual(
                page.locator('#general [data-sent-file] [data-a="to-issue"]').count(),
                0,
            )

            with page.expect_download() as dl_info:
                page.evaluate("() => { delete window.showSaveFilePicker; }")
                page.click('#barhost [data-a="save-html"]')
            exported_path = os.path.join(self.tmp, "feedback.html")
            dl_info.value.save_as(exported_path)

            view_page = self._context.new_page()
            view_page.on("pageerror", lambda e: errors.append(str(e)))
            view_page.goto(f"file://{exported_path}", wait_until="load")
            view_page.wait_for_selector("#root [data-file-card]")
            link = view_page.locator('#barhost [data-a="feedback"]')
            self.assertEqual(link.evaluate("el => el.tagName"), "A")
            self.assertIn("issues/new?template=feedback.md", link.get_attribute("href"))
            self.assertEqual(link.get_attribute("target"), "_blank")
            self.assertEqual(view_page.locator("#ask").count(), 0)
            view_page.close()
            page.close()
            self.assertEqual(errors, [])

    def test_edit_and_cancel_stuck_message(self):
        # Два сообщения одного треда, отправленные до появления агента: оба в очереди с ⏳, и человек может исправить
        # или отменить каждое, пока --next его не напечатал, а не только последнюю
        with open(os.path.join(self.review, "feedback.jsonl"), "w") as f:
            f.writelines(
                json.dumps(message, ensure_ascii=False) + "\n"
                for message in (
                    {"id": 1, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "первый вопрос"},
                    {
                        "id": 2,
                        "path": "src/app.py",
                        "side": "new",
                        "start": 2,
                        "end": 2,
                        "text": "второй вопрос",
                        "thread": 1,
                    },
                )
            )
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": false, "delivered": 0}'
                ),
            )
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")

            rows = page.locator("[data-cmt-row]:not([data-ghost])")
            first = rows.filter(has_text="первый вопрос")
            second = rows.filter(has_text="второй вопрос")
            first.wait_for()
            second.wait_for()
            self.assertEqual(first.locator('[data-a="edit-message"]').count(), 1)
            self.assertEqual(second.locator('[data-a="edit-message"]').count(), 1)
            self.assertEqual(second.locator('[data-a="cancel-message"]').count(), 1)

            first.locator('[data-a="edit-message"]').click()
            self.assertEqual(page.input_value("#ask [data-ask-input]"), "первый вопрос")
            page.fill("#ask [data-ask-input]", "исправленный вопрос")
            page.click('#ask [data-a="send"]')
            rows.filter(has_text="исправленный вопрос").wait_for()
            with open(os.path.join(self.review, "feedback.jsonl")) as f:
                record = json.loads(f.readline())
            self.assertEqual([record["id"], record["text"]], [1, "исправленный вопрос"])

            # Отмена второго сообщения оставляет тред с первой: у него по-прежнему есть кнопки
            second.locator('[data-a="cancel-message"]').click()
            page.wait_for_function(
                "() => ![...document.querySelectorAll('[data-cmt-row]:not([data-ghost])')]"
                ".some(el => el.textContent.includes('второй вопрос'))"
            )
            rows.filter(has_text="исправленный вопрос").locator('[data-a="cancel-message"]').click()
            page.wait_for_function(
                "() => ![...document.querySelectorAll('[data-cmt-row]:not([data-ghost])')]"
                ".some(el => el.textContent.includes('исправленный вопрос'))"
            )
            with open(os.path.join(self.review, "feedback.jsonl")) as f:
                records = [json.loads(line) for line in f]
            self.assertEqual([r.get("canceled") for r in records], [True, True])
            page.close()

    def test_links_lead_to_messages(self):
        # Четыре сообщения одного треда: в панели под ссылкой на тред видно две последние ссылки и «…»,
        # а тулбар «думает над» даёт ссылки на сообщения. Обе ссылки должны доводить до места в треде.
        with open(os.path.join(self.review, "feedback.jsonl"), "w") as f:
            f.writelines(
                json.dumps(message, ensure_ascii=False) + "\n"
                for message in (
                    {"id": 1, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "первый вопрос"},
                    {"id": 2, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "второе", "thread": 1},
                    {"id": 3, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "третье", "thread": 1},
                    {
                        "id": 4,
                        "path": "src/app.py",
                        "side": "new",
                        "start": 2,
                        "end": 2,
                        "text": "четвёртое",
                        "thread": 1,
                    },
                )
            )
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 5}'
                ),
            )
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            # Страница в тесте короткая, поэтому удлиняем её: иначе прокрутить сообщение к верху некуда
            page.evaluate(
                "() => { const pad = document.createElement('div'); pad.style.height = '2000px'; document.body.append(pad); }"
            )

            page.click("#count-btn")
            page.wait_for_selector("#panel:not([hidden])")
            row = page.locator("#panel [data-panel-item]", has_text="первый вопрос")
            self.assertEqual(row.count(), 1)
            links = row.locator("xpath=..").locator("[data-message-link]")
            self.assertEqual(links.count(), 2)
            self.assertEqual(row.locator("xpath=..").get_by_text("…", exact=True).count(), 1)
            links.first.click()
            page.wait_for_function(
                "() => [...document.querySelectorAll('[data-message-index]')]"
                ".some(el => el.hasAttribute('data-jump') && el.getBoundingClientRect().top < 120)"
            )
            # Панель не закрывается на широком экране
            self.assertFalse(page.locator("#panel").is_hidden())

            thinking = page.locator("#thinking")
            thinking.wait_for()
            toolbar_links = thinking.locator("[data-thinking-id]")
            self.assertGreater(toolbar_links.count(), 0)
            toolbar_links.last.click()
            page.wait_for_function(
                "() => [...document.querySelectorAll('[data-message-index]')]"
                ".some(el => el.hasAttribute('data-jump') && el.getBoundingClientRect().top < 120)"
            )
            page.close()
            self.assertEqual(errors, [])

    def test_unread_agent_reply_toast_counter_and_panel(self):
        # Вопрос человека уже на странице; ответ агента приходит при открытой странице, когда тред вне кадра
        with open(os.path.join(self.review, "feedback.jsonl"), "w") as f:
            f.write(
                json.dumps(
                    {"id": 1, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "первый вопрос"},
                    ensure_ascii=False,
                )
                + "\n"
            )
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 1}'
                ),
            )
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            self.assertEqual(page.locator('[data-a="unread"]').get_attribute("data-unread"), "0")
            # Панель открыта заранее: клик по её кнопке после ответа прокрутил бы страницу к кнопке
            page.click("#count-btn")
            page.wait_for_selector("#panel:not([hidden])")

            # Уводим тред из кадра: ответ должен прийти вне видимой части страницы
            page.evaluate(
                "() => { const pad = document.createElement('div'); pad.style.height = '2000px'; document.body.append(pad); }"
            )
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            with open(os.path.join(self.review, "replies.jsonl"), "w") as f:
                f.write(json.dumps({"id": 1, "text": "ответ агента"}, ensure_ascii=False) + "\n")

            toast = page.locator("#toast [data-toast-unread]")
            toast.wait_for()
            self.assertIn("ответ агента", toast.text_content())
            self.assertEqual(page.locator('[data-a="unread"]').get_attribute("data-unread"), "1")

            # Панель тредов: подсветка строки и число непрочитанных рядом с номером треда
            row = page.locator("#panel [data-panel-item][data-key]", has_text="первый вопрос")
            self.assertEqual(row.count(), 1)
            self.assertEqual(row.locator("[data-unread]").count(), 1)

            # Клик по тосту ведёт к ответу агента: он попадает в кадр и становится прочитанным
            toast.click()
            page.wait_for_function("() => document.querySelector('[data-a=\"unread\"]').dataset.unread === '0'")
            self.assertEqual(page.locator("#toast [data-toast-unread]").count(), 0)
            page.close()
            self.assertEqual(errors, [])

    def test_find_copy_beforematch_and_doc_selection(self):
        # В этом тесте live.doc должен быть включён — проверим через build_page с готовым map.json
        data, _ = page_mod.page_data(self.review)
        data["live"] = {"doc": True}
        data["files"][2]["open"] = False
        html = page_mod.PAGE
        with open(page_mod.PAGE) as f:
            tmpl = f.read()
        with open(page_mod.EMBEDDED["PAGE_JS"]) as f:
            js = f.read()
        with open(page_mod.EMBEDDED["PAGE_CSS"]) as f:
            css = f.read()
        parts = {
            "TITLE": "test",
            "PAGE_CSS": css,
            "PAGE_JS": js,
            "DATA": json.dumps(data).replace("</", "<\\/"),
            **page_mod.cdn_parts(),
        }
        html = re.sub(r"__([A-Z_]+?)__", lambda m: parts.get(m.group(1), m.group(0)), tmpl)
        html_path = os.path.join(self.tmp, "doc.html")
        with open(html_path, "w") as f:
            f.write(html)

        page = self._context.new_page()
        page.add_init_script(
            'const _f = window.fetch; window.fetch = (u, o) => String(u).endsWith("alive") '
            '? Promise.resolve(new Response(\'{"listening":true,"delivered":0}\', {status: 200})) : _f(u, o);'
        )
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(f"file://{html_path}", wait_until="load")
        page.wait_for_selector("#f0[data-drawn]")
        # Ждём idle-создания [data-find-copy] у свёрнутого файла #f2
        page.wait_for_selector("#f2 [data-find-copy] [data-line]", state="attached")
        # Событие beforematch раскрывает #f2 и рисует дифф
        page.evaluate(
            """() => {
            const row = document.querySelector('#f2 [data-find-copy] [data-line]');
            row.dispatchEvent(new Event('beforematch', {bubbles: true}));
        }"""
        )
        page.wait_for_selector('#f2[data-open][data-drawn="1"]')
        self.assertEqual(page.locator("#f2 [data-find-copy]").count(), 0)

        # Вычитка markdown на docs/guide.md: слева [data-doc-row], выделение слева маппится на new: строки
        doc_sel = '[data-file-card][data-path="docs/guide.md"]'
        page.wait_for_selector(f"{doc_sel} [data-doc-row] [data-doc-cell]")
        # Вид «вычитка» помечен на контейнере страницы, и украшения диффа в нём сняты: нет зелёного фона
        # и границ добавленных строк, знака «+», старых номеров и заголовков ханков
        self.assertEqual(page.locator("#layout[data-doc-view]").count(), 1)
        styles = page.evaluate(
            """(sel) => {
            const card = document.querySelector(sel);
            const oldPane = card.querySelector('[data-diff-pane="old"]');
            const newPane = card.querySelector('[data-diff-pane="new"]');
            const oldNum = getComputedStyle(oldPane.querySelector('.d2h-code-side-linenumber'));
            const ins = getComputedStyle(newPane.querySelector('td.d2h-ins'));
            const prefix = getComputedStyle(newPane.querySelector('.d2h-code-line-prefix'));
            const hunk = newPane.querySelector('tbody tr:has(> td.d2h-info)');
            const newNum = getComputedStyle(newPane.querySelector('.d2h-code-side-linenumber'));
            const docCell = card.querySelector('[data-doc-cell]');
            return {
                oldNum: oldNum.display,
                oldNumWidth: oldNum.width,
                newNum: newNum.display,
                insBg: ins.backgroundColor,
                insBorder: ins.borderColor,
                prefix: prefix.display,
                hunk: hunk ? getComputedStyle(hunk).display : 'absent',
                cellWidth: docCell.getBoundingClientRect().width,
                paneWidth: oldPane.getBoundingClientRect().width,
            };
        }""",
            doc_sel,
        )
        # Номера старой стороны скрыты нулевой шириной, а не display: none: при table-layout: fixed столбец
        # с display: none остаётся в сетке и забирает половину панели, а markdown ютится в её второй половине
        self.assertEqual(styles["oldNum"], "table-cell")
        self.assertLess(float(styles["oldNumWidth"].removesuffix("px")), 1)
        self.assertNotEqual(styles["newNum"], "none")
        self.assertGreater(styles["cellWidth"], styles["paneWidth"] * 0.9)
        self.assertEqual(styles["insBg"], "rgba(0, 0, 0, 0)")
        self.assertEqual(styles["insBorder"], "rgba(0, 0, 0, 0)")
        self.assertEqual(styles["prefix"], "none")
        self.assertEqual(styles["hunk"], "none")
        # Ни шапка файла, ни итог страницы не показывают статистику правок и метку «новый»:
        # в вычитке сравнивать не с чем у любого файла, не только markdown
        self.assertEqual(page.locator(f"{doc_sel} summary [data-stat]").count(), 0)
        self.assertEqual(page.locator('[data-file-card][data-path="src/extra.py"] summary [data-stat]').count(), 0)
        self.assertNotRegex(page.locator("#app > h1 + div").text_content(), r"\+\d+ −\d+")

        # Слева документ для чтения: текст и заголовки крупнее правой колонки исходника
        def font_px(el):
            return float(page.eval_on_selector(el, "el => getComputedStyle(el).fontSize").removesuffix("px"))

        text_px = font_px(f"{doc_sel} [data-doc-cell] .__ad-md p")
        h1_px = font_px(f"{doc_sel} [data-doc-cell] .__ad-md h1")
        code_px = font_px(f"{doc_sel} [data-diff-pane='new'] .d2h-code-line-ctn")
        self.assertGreaterEqual(text_px, 16)
        self.assertGreater(h1_px, text_px)
        self.assertGreater(text_px, code_px)
        page.evaluate(
            """(sel) => {
            const cell = document.querySelector(sel + ' [data-doc-row] [data-doc-cell]');
            const range = document.createRange();
            range.selectNodeContents(cell);
            const selObj = window.getSelection();
            selObj.removeAllRanges();
            selObj.addRange(range);
            cell.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
        }""",
            doc_sel,
        )
        page.wait_for_selector("#ask-btn", state="visible")
        page.click("#ask-btn")
        page.wait_for_selector("#ask", state="visible")
        self.assertIn("docs/guide.md new:", page.locator("#ask [data-ask-where]").text_content())
        page.close()
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
