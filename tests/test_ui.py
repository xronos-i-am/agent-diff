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

    @classmethod
    def tearDownClass(cls):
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
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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
            self.assertIn("live", page.locator('[data-mode="live"]').text_content())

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
            # Счётчики тредов и непрочитанных живут в одном join-блоке, поэтому читаются одним контролом
            self.assertTrue(
                page.eval_on_selector(
                    "#count-btn",
                    "el => el.parentElement.classList.contains('join') && el.classList.contains('join-item')"
                    " && el.nextElementSibling?.classList.contains('join-item')",
                )
            )
            page.click("#count-btn")
            page.wait_for_selector("#panel:not([hidden])")
            self.assertGreater(page.locator("#panel [data-panel-item]").count(), 0)
            self.assertEqual(page.get_attribute('#panel [data-tab="talk"]', "title"), "Треды")
            # Номер треда в панели: id треда агента виден в его строке
            nums = page.locator("#panel [data-thread-num]").all_text_contents()
            self.assertIn("a:summary", nums)
            self.assertIn("g:main", nums)
            self.assertIn("a:c1", nums)
            # Номер строк выделения в панели лишний: у треда остаются иконка автора, текст и номер треда
            comment_item = page.locator("#panel [data-panel-item][data-key]", has_text="Комментарий агента")
            self.assertEqual(comment_item.count(), 1)
            self.assertEqual(comment_item.text_content(), "🤖Комментарий агентаa:c1")
            self.assertEqual(page.locator('#panel h4:has-text("Группы")').count(), 1)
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
            self.assertEqual(page.locator(f"{app_sel} > [data-file-summary] .badge").count(), 0)
            self.assertEqual(page.locator(f"{extra_sel} > [data-file-summary] .badge").text_content(), "то же самое")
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
            # Кнопка отправки читается кнопкой — у неё есть рамка, а «Отмена» не призрачная
            for sel_btn in ('#ask [data-a="send"]', '#ask [data-a="cancel"]'):
                self.assertNotEqual(page.eval_on_selector(sel_btn, "el => getComputedStyle(el).borderTopWidth"), "0px")
            # Подсказка хоткея отправки — плашкой внутри кнопки, как у GitHub, а не текстом рядом
            self.assertEqual(page.locator('#ask [data-a="send"] [data-ask-keys]').inner_text().strip(), "^ ⏎")
            self.assertEqual(
                page.get_attribute('#ask [data-a="send"]', "aria-keyshortcuts"), "Control+Enter Meta+Enter"
            )
            self.assertEqual(page.locator("#ask").get_by_text("Ctrl+Enter").count(), 0)
            self.assertIn("Esc — отмена", page.locator("#ask").inner_text())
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
            self.assertIn("снимок", page.locator('[data-mode="snapshot"]').text_content())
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

            view_page = self._browser.new_page()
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
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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
            self.assertEqual(page.get_attribute("#ask [data-ask-input]", "placeholder"), "Опишите, что случилось")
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
            self.assertIn("bg-[var(--sent)]", current.get_attribute("class"))
            # У треда человека номер — номер его корневого сообщения, как в блоках ◆ agent-diff #N
            self.assertEqual(current.locator("[data-thread-num]").text_content(), "#1")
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

            view_page = self._browser.new_page()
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

    def test_feedback_late_shows_link_to_form(self):
        with self.serve() as url:
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": false, "delivered": 0}'
                ),
            )
            page.route(
                "**/message",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"id": 1, "delivered": false}'
                ),
            )
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")

            page.click('#barhost [data-a="feedback"]')
            page.wait_for_selector("#ask", state="visible")
            page.fill("#ask [data-ask-input]", "не доходит до агента")
            page.click('#ask [data-a="send"]')

            toast = page.locator("#toast")
            toast.wait_for()
            self.assertIn("Агент не слушает —", toast.text_content())
            self.assertIn("issues/new?template=feedback.md", toast.text_content())
            # Тред всё равно в «Общих»: ссылка на форму и ожидание доставки видны человеку, а панель не открывается
            self.assertTrue(page.locator("#panel").is_hidden())
            item = page.locator('#general [data-sent-file]:has-text("не доходит до агента")')
            self.assertIn("⏳", item.text_content())
            page.close()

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
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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

    def test_repeated_reply_keeps_draft_and_switches_empty_form(self):
        # Два комментария агента — два треда с кнопкой «ответить» в разных местах диффа
        with open(os.path.join(self.review, "annotations.json")) as f:
            ann = json.load(f)
        ann["comments"].append(
            {"id": "c2", "path": "src/app.py", "side": "new", "line": 1, "text": "Второй комментарий"}
        )
        with open(os.path.join(self.review, "annotations.json"), "w") as f:
            json.dump(ann, f, ensure_ascii=False)
        posted = []
        with self.serve() as url:
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 0}'
                ),
            )

            def answer(route):
                posted.append(route.request.post_data_json)
                route.fulfill(status=200, content_type="application/json", body='{"id": 1, "delivered": true}')

            page.route("**/message", answer)
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            sel = '[data-file-card][data-path="src/app.py"]'
            first = page.locator(f'{sel} [data-cmt-row]:not([data-ghost]):has-text("Комментарий агента")')
            second = page.locator(f'{sel} [data-cmt-row]:not([data-ghost]):has-text("Второй комментарий")')
            # Пустая форма фидбека уступает место форме ответа у выбранного треда, а не остаётся фидбеком
            page.click('#barhost [data-a="feedback"]')
            page.wait_for_selector("#ask", state="visible")
            self.assertEqual(page.get_attribute("#ask [data-ask-input]", "placeholder"), "Опишите, что случилось")
            first.locator('[data-a="reply"]').click()
            self.assertEqual(page.get_attribute("#ask [data-ask-input]", "placeholder"), "Текст сообщения")
            self.assertIn("Отправить агенту", page.locator('#ask [data-a="send"]').inner_text())
            page.fill("#ask [data-ask-input]", "черновик")
            # Непустую форму повторный «ответить» не теряет: возвращает её в кадр, текст на месте
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            second.locator('[data-a="reply"]').click()
            self.assertEqual(page.input_value("#ask [data-ask-input]"), "черновик")
            box = page.locator("#ask").bounding_box()
            self.assertGreaterEqual(box["y"], 0)
            self.assertLess(box["y"] + box["height"], 800)
            # Пустая форма уступает место новой у того треда, где нажали «ответить»
            page.fill("#ask [data-ask-input]", "")
            second.locator('[data-a="reply"]').click()
            page.fill("#ask [data-ask-input]", "ответ второму")
            page.click('#ask [data-a="send"]')
            page.wait_for_selector(f'{sel} [data-cmt-row][data-cmt-kind="sent"]:has-text("ответ второму")')
            self.assertEqual(posted[-1]["thread"], "a:c2")
            page.close()

    def test_panel_links_lead_to_messages(self):
        # Четыре сообщения одного треда: корень виден в самой ссылке на тред, под ней — две последние ссылки,
        # а раннее сообщение скрыто многоточием, чтобы длинный тред не растягивал панель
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
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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
            page.click("#count-btn")
            page.wait_for_selector("#panel:not([hidden])")

            row = page.locator("#panel [data-panel-item]", has_text="первый вопрос")
            self.assertEqual(row.count(), 1)
            self.assertEqual(row.locator("[data-thread-num]").text_content(), "#1")
            links = row.locator("xpath=..").locator("[data-message-link]")
            self.assertEqual(links.count(), 2)
            self.assertEqual([re.match(r"#(\d+)", t).group(1) for t in links.all_text_contents()], ["3", "4"])
            self.assertEqual(row.locator("xpath=..").get_by_text("…", exact=True).count(), 1)

            # Ссылка на сообщение ставит его начало в кадр и подсвечивает: ответ агента под ним остаётся виден
            # Страница в тесте короткая, поэтому удлиняем её: иначе прокрутить сообщение к верху некуда
            page.evaluate(
                "() => { const pad = document.createElement('div'); pad.style.height = '2000px'; document.body.append(pad); }"
            )
            links.first.click()
            target = page.locator('[data-message-index="2"]').first
            target.wait_for()
            page.wait_for_function(
                "(el) => el.hasAttribute('data-jump') && el.getBoundingClientRect().top < 120",
                arg=target.element_handle(),
            )
            # Панель не закрывается на широком экране, а тред отмечен текущим
            self.assertFalse(page.locator("#panel").is_hidden())
            page.close()
            self.assertEqual(errors, [])

    def test_thinking_toolbar_numbers_lead_to_messages(self):
        # Сообщения дошли до агента, ответа ещё нет: тулбар называет их номерами, и каждый номер — ссылка
        with open(os.path.join(self.review, "feedback.jsonl"), "w") as f:
            f.writelines(
                json.dumps(message, ensure_ascii=False) + "\n"
                for message in (
                    {"id": 1, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "первый вопрос"},
                    {"id": 5, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "второй", "thread": 1},
                )
            )
        with self.serve() as url:
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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

            thinking = page.locator("#thinking")
            thinking.wait_for()
            self.assertIn("думает над", thinking.text_content())
            links = thinking.locator("[data-thinking-id]")
            self.assertEqual([text.strip() for text in links.all_text_contents()], ["#1", "#5"])

            # Ссылка ведёт к месту сообщения в треде, а не к номеру: у #5 место 2 (sent, wait, sent)
            # Страница в тесте короткая, поэтому удлиняем её: иначе прокрутить сообщение к верху некуда
            page.evaluate(
                "() => { const pad = document.createElement('div'); pad.style.height = '2000px'; document.body.append(pad); }"
            )
            links.nth(1).click()
            target = page.locator('[data-message-index="2"]').first
            target.wait_for()
            page.wait_for_function(
                "(el) => el.hasAttribute('data-jump') && el.getBoundingClientRect().top < 120",
                arg=target.element_handle(),
            )
            page.close()
            self.assertEqual(errors, [])

    def test_thinking_toolbar_link_reopens_resolved_thread(self):
        # Тред решён, а ответа агента на сообщение ещё нет: сообщения в нём свёрнуты, и ссылка сначала раскрывает тред
        with open(os.path.join(self.review, "feedback.jsonl"), "w") as f:
            f.writelines(
                json.dumps(message, ensure_ascii=False) + "\n"
                for message in (
                    {"id": 1, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "первый вопрос"},
                    {"id": 5, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "второй", "thread": 1},
                )
            )
        with open(os.path.join(self.review, "resolved.json"), "w") as f:
            json.dump({"h:1": "resolved"}, f)
        with self.serve() as url:
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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

            thinking = page.locator("#thinking")
            thinking.wait_for()
            thread = page.locator("[data-sent-file]").filter(has_text="✓ решено")
            self.assertGreaterEqual(thread.count(), 1)
            page.evaluate(
                "() => { const pad = document.createElement('div'); pad.style.height = '2000px'; document.body.append(pad); }"
            )
            thinking.locator("[data-thinking-id]", has_text="#5").click()
            target = page.locator('[data-message-index="2"]').first
            target.wait_for()
            page.wait_for_function(
                "(el) => el.hasAttribute('data-jump') && el.getBoundingClientRect().top < 120",
                arg=target.element_handle(),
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
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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
            self.assertEqual(row.locator("[data-unread]").text_content().strip(), "✉ 1")

            # Клик по тосту ведёт к ответу агента: он попадает в кадр и становится прочитанным
            toast.click()
            page.wait_for_function("() => document.querySelector('[data-a=\"unread\"]').dataset.unread === '0'")
            self.assertEqual(page.locator("#toast [data-toast-unread]").count(), 0)
            page.close()
            self.assertEqual(errors, [])

    def test_unread_reply_in_frame_is_read_without_toast(self):
        # Вопрос уже в кадре: ответ агента на него тоже попадает в кадр, и тост про него не появляется
        with open(os.path.join(self.review, "feedback.jsonl"), "w") as f:
            f.write(
                json.dumps(
                    {"id": 1, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "вопрос в кадре"},
                    ensure_ascii=False,
                )
                + "\n"
            )
        with self.serve() as url:
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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
            page.evaluate(
                "() => { const row = document.querySelector('#root [data-cmt-row]:not([data-ghost])');"
                " row.scrollIntoView({block: 'start'}); }"
            )
            with open(os.path.join(self.review, "replies.jsonl"), "w") as f:
                f.write(json.dumps({"id": 1, "text": "ответ рядом"}, ensure_ascii=False) + "\n")

            page.wait_for_function(
                "() => [...document.querySelectorAll('[data-msg-slot]')]"
                ".some(el => el.textContent.includes('ответ рядом'))"
            )
            # Даём эффектам страницы обработать кадр, затем проверяем след
            page.wait_for_timeout(500)
            self.assertEqual(page.locator('[data-a="unread"]').get_attribute("data-unread"), "0")
            self.assertEqual(page.locator("#toast [data-toast-unread]").count(), 0)
            page.close()
            self.assertEqual(errors, [])

    def test_unread_read_when_scrolled_back_to_message(self):
        # Ответ пришёл выше кадра: к нему возвращаются прокруткой, и он прочитывается без клика по тосту
        with open(os.path.join(self.review, "feedback.jsonl"), "w") as f:
            f.write(
                json.dumps(
                    {"id": 1, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "выше кадра"},
                    ensure_ascii=False,
                )
                + "\n"
            )
        with self.serve() as url:
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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
            page.evaluate(
                "() => { const pad = document.createElement('div'); pad.style.height = '2000px'; document.body.append(pad); }"
            )
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            with open(os.path.join(self.review, "replies.jsonl"), "w") as f:
                f.write(json.dumps({"id": 1, "text": "ответ выше"}, ensure_ascii=False) + "\n")

            page.wait_for_function("() => document.querySelector('[data-a=\"unread\"]').dataset.unread === '1'")
            # Встаём так, что начало ответа чуть выше кадра, а сам он виден: пересечение уже случилось,
            # и наблюдатель о моменте, когда начало войдёт в кадр, не сообщит — прочитать должна прокрутка
            top = page.evaluate(
                "() => [...document.querySelectorAll('[data-msg-slot]')]"
                ".find(el => el.textContent.includes('ответ выше')).getBoundingClientRect().top + window.scrollY"
            )
            page.evaluate("(top) => window.scrollTo(0, top + 10)", top)
            page.wait_for_timeout(300)
            self.assertEqual(page.locator('[data-a="unread"]').get_attribute("data-unread"), "1")
            page.evaluate("(top) => window.scrollTo(0, Math.floor(top))", top)
            page.wait_for_function("() => document.querySelector('[data-a=\"unread\"]').dataset.unread === '0'")
            page.close()
            self.assertEqual(errors, [])

    def test_unread_toast_waits_for_hidden_tab(self):
        # Пришло при неактивной вкладке: след виден сразу, а тост показывается при возврате
        with open(os.path.join(self.review, "feedback.jsonl"), "w") as f:
            f.write(
                json.dumps(
                    {"id": 1, "path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "вопрос"},
                    ensure_ascii=False,
                )
                + "\n"
            )
        with self.serve() as url:
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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
            page.evaluate(
                "() => { const pad = document.createElement('div'); pad.style.height = '2000px'; document.body.append(pad); }"
            )
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            page.evaluate(
                "() => { Object.defineProperty(document, 'visibilityState', {configurable: true,"
                " get: () => 'hidden'}); document.dispatchEvent(new Event('visibilitychange')); }"
            )
            with open(os.path.join(self.review, "replies.jsonl"), "w") as f:
                f.write(json.dumps({"id": 1, "text": "ответ в скрытую вкладку"}, ensure_ascii=False) + "\n")

            page.wait_for_function("() => document.querySelector('[data-a=\"unread\"]').dataset.unread === '1'")
            self.assertEqual(page.locator("#toast [data-toast-unread]").count(), 0)
            page.evaluate(
                "() => { Object.defineProperty(document, 'visibilityState', {configurable: true,"
                " get: () => 'visible'}); document.dispatchEvent(new Event('visibilitychange')); }"
            )
            toast = page.locator("#toast [data-toast-unread]")
            toast.wait_for()
            self.assertIn("ответ в скрытую вкладку", toast.text_content())
            page.close()
            self.assertEqual(errors, [])

    def test_unread_counter_leads_to_first_then_next(self):
        # Два непрочитанных в разных концах страницы: клик по счётчику ведёт к первому, повторный — к следующему
        with open(os.path.join(self.review, "feedback.jsonl"), "w") as f:
            f.writelines(
                json.dumps(message, ensure_ascii=False) + "\n"
                for message in (
                    {"id": 1, "path": None, "text": "общий вопрос"},
                    {"id": 2, "path": "src/extra.py", "side": "new", "start": 2, "end": 2, "text": "вопрос к файлу"},
                )
            )
        with self.serve() as url:
            page = self._browser.new_page(viewport={"width": 1280, "height": 800})
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 2}'
                ),
            )
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            # Разносим общий тред и файл по высоте и встаём между ними: оба вопроса вне кадра
            page.evaluate(
                "() => { const pad = document.createElement('div'); pad.style.height = '1200px';"
                " document.getElementById('general').insertAdjacentElement('afterend', pad); }"
            )
            page.evaluate("() => window.scrollTo(0, 600)")
            with open(os.path.join(self.review, "replies.jsonl"), "w") as f:
                f.writelines(
                    json.dumps({"id": 1, "text": "первый ответ"}, ensure_ascii=False)
                    + "\n"
                    + json.dumps({"id": 2, "text": "второй ответ"}, ensure_ascii=False)
                    + "\n"
                )

            counter = page.locator('[data-a="unread"]')
            page.wait_for_function("() => document.querySelector('[data-a=\"unread\"]').dataset.unread === '2'")
            counter.click()
            page.wait_for_function("() => document.querySelector('[data-a=\"unread\"]').dataset.unread === '1'")
            counter.click()
            page.wait_for_function("() => document.querySelector('[data-a=\"unread\"]').dataset.unread === '0'")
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
        }
        html = re.sub(r"__([A-Z_]+?)__", lambda m: parts.get(m.group(1), m.group(0)), tmpl)
        html_path = os.path.join(self.tmp, "doc.html")
        with open(html_path, "w") as f:
            f.write(html)

        page = self._browser.new_page(viewport={"width": 1280, "height": 800})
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
            return {
                oldNum: oldNum.display,
                newNum: newNum.display,
                insBg: ins.backgroundColor,
                insBorder: ins.borderColor,
                prefix: prefix.display,
                hunk: hunk ? getComputedStyle(hunk).display : 'absent',
            };
        }""",
            doc_sel,
        )
        self.assertEqual(styles["oldNum"], "none")
        self.assertNotEqual(styles["newNum"], "none")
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
