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
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts")
SERVER = os.path.join(SCRIPTS, "server.py")
sys.path.insert(0, SCRIPTS)
os.environ.setdefault("AGENT_DIFF_POLL_SCALE", "0")
import annotate
import catalog
import client as client_mod
import page as page_mod


def apply_annotate(journal, ops, files, head):
    return journal.transact(lambda current: annotate.plan(current, ops, files, head))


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


def splitter_box(page, card_sel):
    """Рамка разделителя колонок и рамка группы колонок файла."""
    box = page.locator(f"{card_sel} [data-diff-splitter]").bounding_box()
    group = page.eval_on_selector(
        f"{card_sel} .d2h-files-diff",
        "el => { const r = el.getBoundingClientRect(); return {x: r.x, width: r.width}; }",
    )
    return box, group


def wait_split(page, fraction):
    """Ждёт, пока пропорция колонок дойдёт до доли; за краем полосы она упирается в 15 или 85%."""
    want = min(85.0, max(15.0, fraction * 100))
    page.wait_for_function(
        "(want) => {"
        " const v = document.querySelector('#layout').style.getPropertyValue('--diff-split');"
        " return v !== '' && Math.abs(parseFloat(v) - want) < 0.2;"
        "}",
        arg=want,
    )


def drag_splitter(page, card_sel, fraction):
    """Тянет разделитель колонок файла до доли ширины группы и ждёт, пока пропорция уляжется."""
    splitter = page.locator(f"{card_sel} [data-diff-splitter]")
    splitter.scroll_into_view_if_needed()
    box, group = splitter_box(page, card_sel)
    y = box["y"] + min(box["height"] / 2, 40)
    page.mouse.move(box["x"] + box["width"] / 2, y)
    page.mouse.down()
    page.mouse.move(group["x"] + group["width"] * fraction, y, steps=5)
    page.mouse.up()
    wait_split(page, fraction)


def drag_splitter_visible(page, card_sel, fraction):
    """Тянет разделитель за видимую часть, не прокручивая страницу, и ждёт пропорцию.

    У длинного файла рамка разделителя выше кадра, и точка «top + 40» оказывается за экраном: события мыши
    туда не попадают. Берётся фиксированная видимая высота в пределах рамки группы.
    """
    box, group = splitter_box(page, card_sel)
    view_h = page.viewport_size["height"]
    y = min(max(400, box["y"] + 10), min(box["y"] + box["height"] - 10, view_h - 10))
    page.mouse.move(box["x"] + box["width"] / 2, y)
    page.mouse.down()
    page.mouse.move(group["x"] + group["width"] * fraction, y, steps=10)
    page.mouse.up()
    wait_split(page, fraction)


def split_ratio(page, card_sel):
    """Доля ширины группы, которую занимает левая колонка файла."""
    return page.eval_on_selector(
        card_sel,
        """el => {
        const group = el.querySelector('.d2h-files-diff').getBoundingClientRect();
        const old = el.querySelector('[data-diff-pane="old"]').getBoundingClientRect();
        return old.width / group.width;
    }""",
    )


# 1×1 PNG: настоящая сигнатура, её проверяет сервер
PNG_B64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVR4nGP4DwQACfsD/fteaysAAAAASUVORK5CYII="
# Свёрнутые решённые треды в строке диффа: сюда смотрят проверки компактной строки
RESOLVED_ROWS = '#app [data-cmt-row]:not([data-ghost])[data-resolved="1"]'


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
        sh(sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "prepare", "--dir", self.review, cwd=self.repo)
        m = catalog.read_analysis(self.review)
        self.journal = catalog.Journal(self.review)
        # #1 = summary, #2 = group description, #3 = comment on src/app.py:2
        apply_annotate(
            self.journal,
            [
                {"op": "summary", "text": "Общее резюме\n\n```python\nok = True\n```"},
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "Основное",
                            "description": "Группа с `markdown`\n\n```python\nflag = True\n```",
                            "files": [
                                {"path": "src/app.py", "role": "read", "note": "проверь `f()`"},
                                {"path": "docs/guide.md", "role": "read"},
                                {"path": "src/extra.py", "role": "same", "note": "повторяет src/app.py"},
                            ],
                        }
                    ],
                },
                {"op": "comment", "path": "src/app.py", "side": "new", "line": 2, "text": "Комментарий агента"},
            ],
            m["files"],
            m.get("head"),
        )

    def tearDown(self):
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)

    def paste_images(self, page, files, text=None):
        """Вставка файлов в #ask как из буфера обмена: ClipboardEvent с DataTransfer и необязательным текстом."""
        page.evaluate(
            """({files, text}) => {
            const dt = new DataTransfer();
            for (const spec of files) {
                const raw = atob(spec.b64);
                const bytes = Uint8Array.from(raw, c => c.charCodeAt(0));
                dt.items.add(new File([bytes], spec.name, {type: spec.type}));
            }
            if (text) dt.setData('text/plain', text);
            const ev = new ClipboardEvent('paste', {bubbles: true, cancelable: true});
            Object.defineProperty(ev, 'clipboardData', {value: dt});
            document.querySelector('#ask [data-ask-input]').dispatchEvent(ev);
        }""",
            {"files": files, "text": text},
        )

    def assert_feedback_buttons(self, page):
        """Новое issue и ссылка на репозиторий в стиле GitHub: подпись без значка, у ссылки — логотип и подпись."""
        button = page.locator('#barhost [data-a="feedback"]')
        self.assertEqual(button.text_content().strip(), "New issue")
        self.assertEqual(button.locator("svg").count(), 0)
        repo_link = page.locator('#barhost [data-a="repo"]')
        self.assertEqual(repo_link.evaluate("el => el.tagName"), "A")
        self.assertEqual(repo_link.get_attribute("href"), "https://github.com/xronos-i-am/agent-diff")
        self.assertEqual(repo_link.get_attribute("target"), "_blank")
        self.assertEqual(repo_link.get_attribute("aria-label"), "Репозиторий agent-diff на GitHub")
        self.assertEqual(repo_link.locator("svg").count(), 1)
        version = page.locator("#barhost [data-app-version]")
        self.assertEqual(version.evaluate("el => el.tagName"), "SPAN")
        self.assertEqual(version.text_content().strip(), f"v{page_mod.APP_VERSION}")
        return button

    @contextlib.contextmanager
    def serve(self):
        proc = subprocess.Popen(
            [sys.executable, "-B", SERVER, self.review, "--no-open"],
            stdout=subprocess.PIPE,
            text=True,
        )
        try:
            url = json.loads(proc.stdout.readline())["url"]
            yield url
        finally:
            subprocess.run(
                [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "stop", self.review],
                capture_output=True,
                check=False,
            )
            proc.wait()
            proc.stdout.close()

    def open_static_page(self, data, name="page.html"):
        """Собирает страницу из шаблона в файл и открывает её с заглушкой /alive; возвращает страницу и ошибки."""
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
        html_path = os.path.join(self.tmp, name)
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
        return page, errors

    def external_thread(self, **extra):
        thread = {
            "external_id": "gh:PRRT_1",
            "source": "github",
            "url": "https://github.com/o/r/pull/1#c1",
            "path": "src/app.py",
            "side": "new",
            "line": 2,
            "outdated": False,
            "resolved_externally": False,
            "messages": [
                {
                    "id": "11",
                    "author": "reviewer",
                    "body": "А почему не 100?",
                    "created_at": "2026-01-02T03:04:05Z",
                    "url": "u",
                }
            ],
        }
        thread.update(extra)
        return thread

    def test_external_thread_card_has_two_sections_and_refresh_button(self):
        m = catalog.read_analysis(self.review)
        m["review"] = {"kind": "pr", "number": 1, "host": "github.com", "repo": "o/r"}
        catalog.write_analysis(self.review, m, "", "")
        catalog.write_threads(
            self.review,
            [
                self.external_thread(),
                self.external_thread(
                    external_id="gh:PRRT_2",
                    line=None,
                    outdated=True,
                    resolved_externally=True,
                    messages=[{"id": "12", "author": "bot", "body": "старое замечание"}],
                ),
            ],
        )
        root = self.journal.add_human_message({"text": "обсудим локально", "external_id": "gh:PRRT_1"})
        self.journal.add_reply(root["id"], "обсудили")

        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 0}'
                ),
            )
            page.goto(url, wait_until="load")
            page.wait_for_selector("[data-external-card]")
            card = page.locator('[data-external-card][data-external-id="gh:PRRT_1"]').first
            self.assertEqual(card.locator("[data-external-source]").text_content(), "GitHub")
            self.assertIn("А почему не 100?", card.locator("[data-external-messages]").text_content())
            self.assertIn("Локальное обсуждение с агентом", card.text_content())
            self.assertIn("обсудим локально", card.text_content())
            self.assertTrue(card.locator('[data-a="to-review"]').count() > 0)
            # Устаревший и зарезолвленный в PR/MR тред — в шапке файла с обоими бейджами
            header = page.locator('[data-file-card][data-path="src/app.py"] .__ad-file-cmts')
            self.assertIn("устарело", header.text_content())
            self.assertIn("Решён в PR/MR", header.text_content())
            refresh = page.locator('[data-a="refresh-threads"]')
            self.assertTrue(refresh.is_visible())
            self.assertIn("Комменты", refresh.inner_text())
            self.assertEqual(refresh.get_attribute("title"), "Перечитать открытые обсуждения PR/MR без агента")
            self.assertEqual(refresh.locator("svg").get_attribute("viewBox"), "0 0 16 16")
            self.assertTrue(page.locator("[data-external-url]").first.get_attribute("href").startswith("https://"))

            # Локальное «решено» сворачивает карточку в строку, но не снимает бейджи источника и статуса PR/MR
            card.locator('[data-a="resolve"]').click()
            collapsed = page.locator('[data-external-id="gh:PRRT_1"] [data-external-collapsed]')
            collapsed.wait_for()
            text = collapsed.text_content()
            self.assertIn("✓ решено", text)
            self.assertIn("GitHub", text)
            self.assertIn("обсудим локально", text)
            self.assertEqual(collapsed.locator("[data-external-resolved]").count(), 0)

            # Логотип у «Комментов» — платформы разбора: у MR это GitLab
            m = catalog.read_analysis(self.review)
            m["review"] = {**m["review"], "kind": "mr"}
            catalog.write_analysis(self.review, m, "", "")
            page.reload(wait_until="load")
            mr_refresh = page.locator('[data-a="refresh-threads"]')
            mr_refresh.wait_for()
            self.assertIn("Комменты", mr_refresh.inner_text())
            self.assertEqual(mr_refresh.locator("svg").get_attribute("viewBox"), "0 0 24 24")
            page.close()

    def test_soft_deleted_comment_is_grey_with_replies_still_normal(self):
        self.journal.add_human_message({"thread": 3, "text": "ответ человека"})
        self.journal.add_reply(4, "ответ агента")
        self.journal.delete_message(3)

        with self.serve() as url:
            page = self._context.new_page()
            # Живой агент: без него страница не открывает форму ответа, а показывает, что сообщения не дойдут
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

            deleted = page.locator('[data-msg-id="3"] [data-deleted="1"]')
            deleted.wait_for()
            self.assertIn("удалено", deleted.inner_text())
            self.assertIn("Комментарий агента", deleted.inner_text())
            self.assertEqual(page.locator('[data-msg-id="4"] [data-deleted="1"]').count(), 0)
            self.assertEqual(page.locator('[data-msg-id="5"] [data-deleted="1"]').count(), 0)

            # В тред с серым корнем по-прежнему можно ответить со страницы
            page.locator('[data-cmt-row]:not([data-ghost]) [data-a="reply"]').first.click()
            page.wait_for_selector("#ask", state="visible")
            page.fill("#ask [data-ask-input]", "ответ в серый тред")
            page.click('#ask [data-a="send"]')
            page.locator('[data-cmt-row]:not([data-ghost]):has-text("ответ в серый тред")').wait_for()

            journal = catalog.Journal(self.review)
            self.assertEqual(journal.message(3)["deleted"], True)
            self.assertEqual(
                [m["text"] for m in journal.visible_messages()],
                [
                    "Общее резюме\n\n```python\nok = True\n```",
                    "Группа с `markdown`\n\n```python\nflag = True\n```",
                    "Комментарий агента",
                    "ответ человека",
                    "ответ агента",
                    "ответ в серый тред",
                ],
            )
            page.close()
            self.assertEqual(errors, [])

    def test_file_level_comment_from_header_opens_thread_under_header(self):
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

            app_sel = '[data-file-card][data-path="src/app.py"]'
            card = page.locator(app_sel)
            self.assertEqual(card.get_attribute("data-open"), "1")
            button = card.locator('[data-file-summary] [data-a="comment-file"]')
            self.assertEqual(button.text_content().strip(), "💬")
            self.assertEqual(button.get_attribute("title"), "комментировать файл")

            # Открывается обычная форма: в заголовке только путь, без кода, с заготовкой удаления файла целиком
            button.click()
            page.wait_for_selector("#ask", state="visible")
            self.assertEqual(page.locator("#ask [data-ask-where]").text_content().strip(), "src/app.py")
            self.assertEqual(page.locator("#ask pre").count(), 0)
            delete_chip = page.locator('#ask [data-a="delete-selection"]')
            self.assertEqual(delete_chip.inner_text(), "+ «Удали файл целиком»")
            delete_chip.click()
            self.assertEqual(page.input_value("#ask [data-ask-input]"), "Удали файл целиком")
            delete_chip.click()
            self.assertEqual(page.input_value("#ask [data-ask-input]"), "Удали файл целиком")
            page.fill("#ask [data-ask-input]", "Пояснение")
            delete_chip.click()
            self.assertEqual(page.input_value("#ask [data-ask-input]"), "Пояснение\nУдали файл целиком")
            # Клик по кнопке не свернул карточку
            self.assertEqual(card.get_attribute("data-open"), "1")

            page.fill("#ask [data-ask-input]", "убери функцию f целиком")
            page.click('#ask [data-a="send"]')
            page.wait_for_selector("#ask", state="hidden")

            # Тред встал в блок под шапкой, над диффом, и ушёл в журнал с путём без строк
            header = card.locator(".__ad-file-cmts")
            header.wait_for()
            self.assertIn("убери функцию f целиком", header.text_content())
            self.assertEqual(header.locator('[data-a="to-review"]').count(), 0)
            journal = catalog.Journal(self.review)
            message = next(m for m in journal.visible_messages() if m["text"] == "убери функцию f целиком")
            self.assertEqual(
                (message.get("path"), message.get("start"), message.get("end")), ("src/app.py", None, None)
            )
            page.close()
            self.assertEqual(errors, [])

    def test_file_level_reply_shows_delete_file_preset(self):
        message = self.journal.add_human_message(
            {"path": "src/app.py", "side": "new", "start": None, "end": None, "text": "убери файл"}
        )
        self.journal.add_reply(message["id"], "Уточнить?")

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

            card = page.locator('[data-file-card][data-path="src/app.py"]')
            card.locator('.__ad-file-cmts [data-a="reply"]').first.click()
            page.wait_for_selector("#ask", state="visible")
            self.assertEqual(page.locator('#ask [data-a="delete-selection"]').inner_text(), "+ «Удали файл целиком»")
            page.close()
            self.assertEqual(errors, [])

    def test_fragment_selection_across_lines(self):
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 0}'
                ),
            )
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            app_sel = '[data-file-card][data-path="src/app.py"]'
            page.evaluate(
                """(sel) => {
                const pane = document.querySelectorAll(sel + ' [data-diff-pane]')[1];
                const rows = [...pane.querySelectorAll('[data-diff-row]')];
                const row = (n) => rows.find((r) => (r.querySelector('.d2h-code-side-linenumber')?.textContent || '').trim() === n);
                const at = (root, index) => {
                    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
                    let n;
                    while ((n = w.nextNode())) {
                        if (index <= n.textContent.length) return [n, index];
                        index -= n.textContent.length;
                    }
                    return [root, root.childNodes.length];
                };
                const range = document.createRange();
                const [sn, so] = at(row('1').querySelector('.d2h-code-line-ctn'), 4);
                const [en, eo] = at(row('2').querySelector('.d2h-code-line-ctn'), 10);
                range.setStart(sn, so);
                range.setEnd(en, eo);
                const s = window.getSelection();
                s.removeAllRanges();
                s.addRange(range);
                row('2').dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
            }""",
                app_sel,
            )
            page.wait_for_selector("#ask-btn", state="visible")
            page.click("#ask-btn")
            page.wait_for_selector("#ask", state="visible")
            # Конец на второй строке: выделенный текст — хвост первой строки и начало второй
            self.assertEqual(page.locator("#ask pre").text_content(), "f():\n    return")
            page.fill("#ask [data-ask-input]", "Две строки")
            page.click('#ask [data-a="send"]')
            page.wait_for_selector(
                f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-cmt-kind="sent"]:has-text("Две строки")'
            )
            self.assertEqual(
                page.locator(f"{app_sel} [data-cmt-row]:not([data-ghost]) [data-fragment-quote]").first.text_content(),
                "f():\n    return",
            )
            msg = next(
                m for m in catalog.Journal(self.review).snapshot_messages().values() if m.get("text") == "Две строки"
            )
            self.assertEqual(
                (msg["start"], msg["end"], msg["start_col"], msg["end_col"], msg["fragment"]),
                (1, 2, 5, 10, "f():\n    return"),
            )
            # Номер сообщения в заголовке блока отделён от текста: иначе они читаются одним словом
            row = page.locator(f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-cmt-kind="sent"]').first
            row.locator("[data-msg-num]").wait_for()
            self.assertIn(f"#{msg['id']} · Две строки", row.text_content())
            page.close()

    def test_splitter_drag_resizes_columns_across_files_and_keeps_comments_aligned(self):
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
            app_sel = '[data-file-card][data-path="src/app.py"]'
            guide_sel = '[data-file-card][data-path="docs/guide.md"]'
            extra_sel = '[data-file-card][data-path="src/extra.py"]'
            page.locator(f"{app_sel} [data-diff-splitter]").wait_for()

            drag_splitter(page, app_sel, 0.25)
            self.assertAlmostEqual(split_ratio(page, app_sel), 0.25, delta=0.01)
            # Пропорция общая: другой уже открытый файл перестроился вместе с текущим
            self.assertAlmostEqual(split_ratio(page, guide_sel), 0.25, delta=0.01)
            # Файл, раскрытый позже, тоже встаёт в выбранную пропорцию
            page.click(f"{extra_sel} > [data-file-summary]")
            page.wait_for_selector(f'{extra_sel}[data-open][data-drawn="1"]')
            self.assertAlmostEqual(split_ratio(page, extra_sel), 0.25, delta=0.01)
            # Перетаскивание разделителя не открывает кнопку «агенту»
            self.assertTrue(page.locator("#ask-btn").is_hidden())

            # Пределы 15–85%: указатель за краем группы упирается в ближнюю границу
            drag_splitter(page, app_sel, 1.5)
            self.assertAlmostEqual(split_ratio(page, app_sel), 0.85, delta=0.01)
            drag_splitter(page, app_sel, -0.5)
            self.assertAlmostEqual(split_ratio(page, app_sel), 0.15, delta=0.01)

            # Узкая левая колонка: невидимая строка-копия пуста и берёт высоту видимой строки,
            # а не раздувает её своим переносом
            pairs = page.eval_on_selector(
                app_sel,
                """el => {
                const groups = new Map();
                for (const row of el.querySelectorAll('[data-cmt-row][data-sent]')) {
                    const k = row.dataset.sent;
                    if (!groups.has(k)) groups.set(k, []);
                    groups.get(k).push(row);
                }
                return [...groups.values()].map(rows => {
                    const real = rows.find(r => !r.hasAttribute('data-ghost'));
                    const ghosts = rows.filter(r => r.hasAttribute('data-ghost'));
                    return {
                        heights: rows.map(r => r.getBoundingClientRect().height),
                        realHeight: real.style.height,
                        ghosts: ghosts.length,
                        ghostText: ghosts.map(r => r.querySelector('[data-cmt-body]').textContent).join(''),
                    };
                });
            }""",
            )
            self.assertGreaterEqual(len(pairs), 1)
            for pair in pairs:
                self.assertEqual(len(pair["heights"]), 2)
                self.assertEqual(pair["ghosts"], 1)
                # Пустая копия: перенос её текста не участвует в высоте пары
                self.assertEqual(pair["ghostText"], "")
                # Видимой строке высоту не навязывают — она остаётся собственной
                self.assertEqual(pair["realHeight"], "")
                self.assertAlmostEqual(pair["heights"][0], pair["heights"][1], delta=1)

            page.close()
            self.assertEqual(errors, [])

    def test_splitter_drag_keeps_reading_anchor_in_frame(self):
        # Переливка колонок меняет высоту документа на тысячи пикселей: без возврата якоря строка чтения
        # уезжает из кадра (issue #124). Длинный дифф проверяет строку исходника, длинная вычитка — абзац
        repo = os.path.join(self.tmp, "anchor-repo")
        sh("git", "init", "-q", "-b", "main", repo)
        os.makedirs(os.path.join(repo, "src"))
        with open(os.path.join(repo, "src", "base.py"), "w") as f:
            f.write("a = 1\n")
        sh("git", "add", ".", cwd=repo)
        sh("git", "commit", "-q", "-m", "init", cwd=repo)
        long_line = "some_function(" + ", ".join(f"arg_{i}" for i in range(30)) + ")"
        with open(os.path.join(repo, "src", "long.py"), "w") as f:
            f.write("".join(f"line_{i} = {long_line}\n" for i in range(1, 151)))
        doc = []
        for i in range(1, 151):
            doc += [
                f"## Абзац номер {i}",
                "",
                f"Текст абзаца номер {i} с довольно длинным содержимым, которое переносится по ширине колонки.",
                "",
            ]
        doc += ["## Длинный список", ""]
        for i in range(1, 81):
            doc.append(
                f"- Пункт списка номер {i} с длинным описанием, которое переносится на несколько строк в узкой колонке."
            )
        doc.append("")
        with open(os.path.join(repo, "long.md"), "w") as f:
            f.write("\n".join(doc) + "\n")
        review = os.path.join(self.tmp, "review-anchor")
        sh(sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "prepare", "--dir", review, cwd=repo)

        data = page_mod.page_data(review)
        data["live"] = {"doc": True}

        def check(card_sel, probe_js, fractions):
            page, errors = self.open_static_page(data, "anchor.html")
            page.wait_for_selector(card_sel, timeout=60000)
            if not page.evaluate("(sel) => document.querySelector(sel).hasAttribute('data-open')", card_sel):
                page.click(f"{card_sel} > [data-file-summary]")
            page.wait_for_selector(f"{card_sel}[data-drawn]", state="attached")
            page.evaluate(probe_js, card_sel)
            page.wait_for_timeout(200)
            measure = (
                "(sel) => ({y: scrollY, top: document.querySelector(sel + ' #probe').getBoundingClientRect().top})"
            )
            self.assertGreater(page.evaluate(measure, card_sel)["y"], 0)
            # Обе стороны: узкая колонка удлиняет документ, широкая укорачивает, якорь должен удержаться в каждой
            for fraction in fractions:
                before = page.evaluate(measure, card_sel)
                drag_splitter_visible(page, card_sel, fraction)
                after = page.evaluate(measure, card_sel)
                # Якорь остаётся у той же границы кадра: допускается округление scrollBy до пикселя
                self.assertLessEqual(
                    abs(after["top"] - before["top"]), 2, f"{card_sel} {fraction}: {before} -> {after}"
                )
            page.close()
            self.assertEqual(errors, [])

        # Вычитка: абзац markdown в середине документа
        check(
            '[data-file-card][data-path="long.md"]',
            """(sel) => {
            const bar = document.getElementById('barhost').getBoundingClientRect().bottom;
            const ps = [...document.querySelectorAll(sel + ' [data-doc-cell] .__ad-md p')];
            const p = ps[Math.floor(ps.length / 2)];
            p.id = 'probe';
            // Абзац встаёт у верхней границы кадра — там его берёт якорь
            p.style.scrollMarginTop = bar - 1 + 'px';
            p.scrollIntoView({block: 'start'});
        }""",
            (0.3, 0.7),
        )
        # Вычитка: пункт в середине длинного списка ul удерживается, а не откатывается к началу списка
        check(
            '[data-file-card][data-path="long.md"]',
            """(sel) => {
            const bar = document.getElementById('barhost').getBoundingClientRect().bottom;
            const items = [...document.querySelectorAll(sel + ' [data-doc-cell] .__ad-md ul > li')];
            const li = items[Math.floor(items.length / 2)];
            li.id = 'probe';
            li.style.scrollMarginTop = bar - 1 + 'px';
            li.scrollIntoView({block: 'start'});
        }""",
            (0.3, 0.7),
        )
        # Обычный дифф: строка исходника с длинными строками
        check(
            '[data-file-card][data-path="src/long.py"]',
            """(sel) => {
            const bar = document.getElementById('barhost').getBoundingClientRect().bottom;
            const rows = [...document.querySelectorAll(sel + ' [data-diff-pane="new"] [data-diff-row]')];
            const row = rows[Math.floor(rows.length / 2)];
            row.id = 'probe';
            row.style.scrollMarginTop = bar - 1 + 'px';
            row.scrollIntoView({block: 'start'});
        }""",
            (0.3, 0.7),
        )

        # Упирание в дно прокрутки и обратное движение за один drag: остаток не копится и не даёт скачка
        card_sel = '[data-file-card][data-path="src/long.py"]'
        page, errors = self.open_static_page(data, "anchor-bottom.html")
        page.wait_for_selector(card_sel, timeout=60000)
        if not page.evaluate("(sel) => document.querySelector(sel).hasAttribute('data-open')", card_sel):
            page.click(f"{card_sel} > [data-file-summary]")
        page.wait_for_selector(f"{card_sel}[data-drawn]", state="attached")
        page.evaluate("() => window.scrollTo(0, document.documentElement.scrollHeight)")
        page.wait_for_timeout(100)
        box, group = splitter_box(page, card_sel)
        view_h = page.viewport_size["height"]
        y = min(max(400, box["y"] + 10), min(box["y"] + box["height"] - 10, view_h - 10))
        page.mouse.move(box["x"] + box["width"] / 2, y)
        page.mouse.down()
        # Расширяем правую колонку (документ укорачивается, скролл упирается в дно), затем сужаем обратно
        page.mouse.move(group["x"] + group["width"] * 0.25, y, steps=10)
        wait_split(page, 0.25)
        before_back = page.evaluate(
            """(sel) => {
            const bar = document.getElementById('barhost').getBoundingClientRect().bottom;
            const rows = [...document.querySelectorAll(sel + ' [data-diff-pane="new"] [data-diff-row]')];
            const row = rows.find(r => r.getBoundingClientRect().bottom > bar);
            row.id = 'probe-back';
            return row.getBoundingClientRect().top;
        }""",
            card_sel,
        )
        page.mouse.move(group["x"] + group["width"] * 0.7, y, steps=10)
        page.mouse.up()
        wait_split(page, 0.7)
        after_back = page.evaluate(
            "(sel) => document.querySelector(sel + ' #probe-back').getBoundingClientRect().top", card_sel
        )
        self.assertLessEqual(abs(after_back - before_back), 2, f"bottom bounce: {before_back} -> {after_back}")
        page.close()
        self.assertEqual(errors, [])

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

            has_contract = page.evaluate("() => Boolean(window.D && typeof window.rebuild === 'function')")
            self.assertTrue(has_contract)
            # Режим разбора живёт в тулбаре бейджем: local — рабочее дерево, зелёный — агент слушает
            page.wait_for_selector('#barhost [data-mode-indicator="local"]')
            indicator = page.locator('#barhost [data-mode-indicator="local"]')
            self.assertEqual(indicator.count(), 1)
            self.assertEqual(indicator.get_attribute("data-listening"), "1")
            self.assertIn("агент слушает", indicator.get_attribute("title"))
            self.assertEqual(indicator.inner_text().strip(), "local")
            self.assertIn("badge", indicator.get_attribute("class"))
            self.assertEqual(page.locator("[data-mode]").count(), 0)
            # Бейдж красится тем же зелёным GitHub, что и кнопка New issue, а не зелёным темы
            self.assertEqual(indicator.evaluate("el => getComputedStyle(el).backgroundColor"), "rgb(31, 136, 61)")
            self.assertEqual(
                indicator.evaluate("el => getComputedStyle(el).backgroundColor"),
                page.locator('#barhost [data-a="feedback"]').evaluate("el => getComputedStyle(el).backgroundColor"),
            )
            # В тёмной теме — свой GitHub-зелёный, и он тоже совпадает с фоном кнопки
            page.emulate_media(color_scheme="dark")
            self.assertEqual(indicator.evaluate("el => getComputedStyle(el).backgroundColor"), "rgb(35, 134, 54)")
            self.assertEqual(
                indicator.evaluate("el => getComputedStyle(el).backgroundColor"),
                page.locator('#barhost [data-a="feedback"]').evaluate("el => getComputedStyle(el).backgroundColor"),
            )
            page.emulate_media(color_scheme="light")

            # Подсветка markdown через MutationObserver и ссылки #N у сообщений агента в треде
            page.wait_for_selector("#general [data-md] [data-md-code][data-highlighted]")
            self.assertEqual(page.locator('[data-msg-num="1"]').text_content(), "#1")
            self.assertEqual(page.locator('[data-msg-num="1"]').get_attribute("href"), "#m1")
            self.assertEqual(page.locator('[data-msg-num="2"]').text_content(), "#2")
            self.assertEqual(
                page.locator('#root [data-cmt-row]:not([data-ghost]) [data-msg-num="3"]').text_content(), "#3"
            )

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

            # Боковая панель: корневой #N в главной строке треда НЕ показывается
            page.click("#count-btn")
            page.wait_for_selector("#panel:not([hidden])")
            self.assertGreater(page.locator("#panel [data-panel-item]").count(), 0)
            self.assertEqual(page.get_attribute('#panel [data-tab="talk"]', "title"), "Треды")
            comment_item = page.locator("#panel [data-panel-item][data-key]", has_text="Комментарий агента")
            self.assertEqual(comment_item.count(), 1)
            self.assertEqual(comment_item.text_content(), "🤖Комментарий агента")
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
            self.assertTrue(page.eval_on_selector(app_sel, "el => el.hasAttribute('data-open')"))
            self.assertFalse(page.eval_on_selector(extra_sel, "el => el.hasAttribute('data-open')"))
            page.click(f"{app_sel} [data-viewed-toggle]")
            self.assertFalse(page.eval_on_selector(app_sel, "el => el.hasAttribute('data-open')"))
            page.click('#barhost [data-a="open"]')
            self.assertTrue(page.eval_on_selector(app_sel, "el => el.hasAttribute('data-open')"))

            # Выделение части строки: «return» из «    return 200» — в форму и тред идёт только фрагмент
            page.evaluate(
                """(sel) => {
                const rows = [...document.querySelectorAll(sel + ' [data-diff-pane]')[1].querySelectorAll('[data-diff-row]')];
                const tr = rows.find((r) => (r.querySelector('.d2h-code-side-linenumber')?.textContent || '').trim() === '2');
                const ctn = tr.querySelector('.d2h-code-line-ctn');
                const at = (index) => {
                    const w = document.createTreeWalker(ctn, NodeFilter.SHOW_TEXT);
                    let n;
                    while ((n = w.nextNode())) {
                        if (index <= n.textContent.length) return [n, index];
                        index -= n.textContent.length;
                    }
                    return [ctn, ctn.childNodes.length];
                };
                const range = document.createRange();
                const [sn, so] = at(4), [en, eo] = at(10);
                range.setStart(sn, so);
                range.setEnd(en, eo);
                const s = window.getSelection();
                s.removeAllRanges();
                s.addRange(range);
                tr.dispatchEvent(new MouseEvent('mouseup', {bubbles: true}));
            }""",
                app_sel,
            )
            page.wait_for_selector("#ask-btn", state="visible")
            page.click("#ask-btn")
            page.wait_for_selector("#ask", state="visible")
            self.assertEqual(page.locator("#ask pre").inner_text(), "return")
            # Заготовка об удалении подставляет текст в поле, а не отправляет его: человек ещё правит
            delete_chip = page.locator('#ask [data-a="delete-selection"]')
            self.assertEqual(delete_chip.inner_text(), "+ «Удали выделенный фрагмент»")
            # Заготовка стоит под полем, а не над ним: читается как текст, который можно добавить
            chip_box = delete_chip.bounding_box()
            ta_box = page.locator("#ask [data-ask-input]").bounding_box()
            send_box = page.locator('#ask [data-a="send"]').bounding_box()
            self.assertIsNotNone(chip_box)
            self.assertGreaterEqual(chip_box["y"] + 0.5, ta_box["y"] + ta_box["height"])
            self.assertLessEqual(chip_box["y"] + chip_box["height"], send_box["y"] + 0.5)
            # Ряд кнопок отступает от левого края формы и от чипа над ним: целясь в чип, не попадёшь в «Отправить» (#115)
            self.assertGreaterEqual(send_box["x"] - ta_box["x"], 7.5)
            self.assertGreaterEqual(send_box["x"] - chip_box["x"], 7.5)
            delete_chip.click()
            self.assertEqual(page.input_value("#ask [data-ask-input]"), "Удали выделенный фрагмент")
            # Повторный клик ту же просьбу не дублирует; набранное остаётся, просьба встаёт новой строкой
            delete_chip.click()
            self.assertEqual(page.input_value("#ask [data-ask-input]"), "Удали выделенный фрагмент")
            page.fill("#ask [data-ask-input]", "Дополнение")
            delete_chip.click()
            self.assertEqual(page.input_value("#ask [data-ask-input]"), "Дополнение\nУдали выделенный фрагмент")
            self.assertEqual(
                page.locator(
                    f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-cmt-kind="sent"]:has-text("Удали выделенный фрагмент")'
                ).count(),
                0,
            )
            ask_box = page.locator("#ask").bounding_box()
            self.assertIsNotNone(ask_box)
            self.assertGreaterEqual(ask_box["x"], 0)
            self.assertGreaterEqual(ask_box["y"], 0)
            self.assertLessEqual(ask_box["x"] + ask_box["width"], 1280)
            self.assertLessEqual(ask_box["y"] + ask_box["height"], 800)
            keys = page.locator('#ask [data-a="send"] [data-ask-keys]')
            self.assertEqual(keys.inner_text().strip(), "^ ⏎")
            # Подсказка прозрачна: белая плашка выбивалась из мягкой заливки кнопки (#113)
            self.assertEqual(keys.evaluate("el => getComputedStyle(el).backgroundColor"), "rgba(0, 0, 0, 0)")
            # Хоткей отмены подписан на самой кнопке, а кнопка прижата к правому краю формы
            cancel = page.locator('#ask [data-a="cancel"]')
            self.assertEqual(cancel.locator("[data-ask-keys]").inner_text().strip(), "Esc")
            # Тонкая рамка отделяет подсказку от заливки кнопки, а приглушённый цвет текста не даёт
            # значку слиться с ней (#114); плашки отправки и отмены одного вида
            for hint in (keys, cancel.locator("[data-ask-keys]")):
                self.assertEqual(hint.evaluate("el => getComputedStyle(el).borderTopWidth"), "1px")
                border = hint.evaluate("el => getComputedStyle(el).borderTopColor")
                self.assertNotEqual(border, "rgba(0, 0, 0, 0)")
                self.assertNotEqual(border, hint.evaluate("el => getComputedStyle(el).color"))
            self.assertNotIn("Esc — отмена", page.locator("#ask").inner_text())
            cancel_box = cancel.bounding_box()
            self.assertIsNotNone(cancel_box)
            self.assertLessEqual(abs((cancel_box["x"] + cancel_box["width"]) - (ask_box["x"] + ask_box["width"])), 16)
            # На узком экране строка кнопок переносится, и «Отмена» остаётся внутри формы
            page.set_viewport_size({"width": 360, "height": 800})
            page.wait_for_function(
                "() => {"
                " const a = document.querySelector('#ask').getBoundingClientRect();"
                " const c = document.querySelector('#ask [data-a=cancel]').getBoundingClientRect();"
                " return a.width <= 328 && c.left >= a.left - 1 && c.right <= a.right + 1;"
                "}"
            )
            page.set_viewport_size({"width": 1280, "height": 800})

            page.fill("#ask [data-ask-input]", "Вопрос по строке")
            page.click('#ask [data-a="send"]')
            page.wait_for_selector(
                f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-cmt-kind="sent"]:has-text("Вопрос по строке")'
            )
            self.assertEqual(
                page.locator(f"{app_sel} [data-cmt-row]:not([data-ghost]) [data-fragment-quote]").first.inner_text(),
                "return",
            )
            msg = next(
                m
                for m in catalog.Journal(self.review).snapshot_messages().values()
                if m.get("text") == "Вопрос по строке"
            )
            self.assertEqual((msg["start_col"], msg["end_col"], msg["fragment"]), (5, 10, "return"))
            # Отправка комментария панель не открывает: человек остаётся на странице
            self.assertTrue(page.locator("#panel").is_hidden())
            # У сообщения человека #4 номер тоже показывается ссылкой
            self.assertEqual(
                page.locator(f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-msg-num="4"]').text_content(), "#4"
            )

            # Ответ на комментарий агента: пока агент не ответил, тред ждёт, и «решено» не показывается — иначе
            # ответ агента пришёл бы в свёрнутый тред, а «изменить/отменить» из очереди пропали бы
            page.locator(f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-a="reply"]').first.click()
            page.wait_for_selector("#ask", state="visible")
            self.assertEqual(page.locator('#ask [data-a="delete-selection"]').count(), 0)
            page.fill("#ask [data-ask-input]", "Уточнение")
            page.click('#ask [data-a="send"]')
            replied = page.locator(
                f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-cmt-kind="sent"]:has-text("Уточнение")'
            )
            replied.wait_for()
            replied.locator('[data-a="edit-message"]').wait_for()
            self.assertEqual(replied.locator('[data-a="resolve"]').count(), 0)
            self.assertEqual(replied.locator('[data-a="edit-message"]').count(), 1)

            # Кнопка "Свернуть всё" и rebuild
            page.click('#barhost [data-a="close"]')
            page.wait_for_function("(sel) => !document.querySelector(sel).hasAttribute('data-open')", arg=extra_sel)
            page.evaluate("() => window.rebuild(JSON.parse(JSON.stringify(window.D)))")
            self.assertTrue(page.eval_on_selector(app_sel, "el => el.dataset.drawn === '1'"))
            # При отсутствии live в данных тулбар показывает remote, а затем можно вернуть local
            page.evaluate("() => { const d = JSON.parse(JSON.stringify(window.D)); d.live = null; window.rebuild(d); }")
            self.assertEqual(page.locator('#barhost [data-mode-indicator="remote"]').count(), 1)
            # Фон бейджа тот же GitHub-зелёный: различает режимы слово, а не оттенок
            self.assertEqual(
                page.locator('#barhost [data-mode-indicator="remote"]').evaluate(
                    "el => getComputedStyle(el).backgroundColor"
                ),
                "rgb(31, 136, 61)",
            )
            page.evaluate(
                "() => { const d = JSON.parse(JSON.stringify(window.D)); d.live = {root: '.'}; window.rebuild(d); }"
            )
            self.assertEqual(page.locator('#barhost [data-mode-indicator="local"]').count(), 1)

            # Действия подписаны коротко, «Сохранить HTML» — только значок, легенды «изменено» нет
            self.assertEqual(page.locator('#barhost [data-a="open"]').text_content().strip(), "▾▾ Развернуть")
            self.assertEqual(page.locator('#barhost [data-a="close"]').text_content().strip(), "▴▴ Свернуть")
            self.assertEqual(page.locator('#barhost [data-a="reanalyze"]').text_content().strip(), "↻ Заново")
            save_html = page.locator('#barhost [data-a="save-html"]')
            self.assertEqual(save_html.text_content().strip(), "💾")
            self.assertEqual(save_html.get_attribute("aria-label"), "Сохранить страницу в HTML-файл")
            save_box = save_html.bounding_box()
            self.assertEqual((save_box["width"], save_box["height"]), (32, 32))
            self.assertNotIn("изменено", page.locator("#barhost").inner_text())

            # Проверка живого экспорта HTML
            page.evaluate("() => document.querySelector('#layout').style.setProperty('--diff-split', '70%')")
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
            # Сохранённая копия не даёт писать агенту: кнопки комментария к файлу у неё нет
            self.assertEqual(view_page.locator('[data-a="comment-file"]').count(), 0)
            # Сохранённая копия не показывает индикатор: канала у неё нет
            self.assertEqual(view_page.locator("[data-mode-indicator]").count(), 0)
            view_page.click(f"{app_sel} > [data-file-summary]")
            view_page.wait_for_selector(f'{app_sel}[data-open][data-drawn="1"]')
            # Сохранённая копия не наследует пропорцию: открывается с равными колонками
            self.assertEqual(
                view_page.eval_on_selector("#layout", "el => el.style.getPropertyValue('--diff-split')"), ""
            )
            self.assertAlmostEqual(split_ratio(view_page, app_sel), 0.5, delta=0.01)
            self.assertEqual(
                view_page.locator(f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-cmt-kind="sent"]').count(), 2
            )
            view_page.close()
            page.close()
            self.assertEqual(errors, [])

    def test_mode_indicator_red_when_agent_silent(self):
        with self.serve() as url:
            page = self._context.new_page()
            held = []
            page.route("**/alive", lambda route: held.append(route))
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")

            # До первого ответа alive состояние канала неизвестно: бейджа ещё нет
            self.assertEqual(page.locator("[data-mode-indicator]").count(), 0)
            self.assertGreaterEqual(len(held), 1)
            for route in held:
                route.fulfill(status=200, content_type="application/json", body='{"listening": false, "delivered": 0}')

            # Слово остаётся режимом, а «не ждёт» появляется в мягком предупреждающем бейдже
            page.wait_for_selector('#barhost [data-mode-indicator="local"][data-listening="0"]')
            indicator = page.locator('#barhost [data-mode-indicator="local"]')
            self.assertIn("badge-warning", indicator.get_attribute("class"))
            self.assertIn("не ждёт", indicator.get_attribute("title"))
            self.assertEqual(indicator.inner_text().strip(), "local · не ждёт")
            # Ввод не блокируется: кнопка комментария к файлу доступна, пока сервер разбора работает
            comment = page.locator('[data-a="comment-file"]').first
            self.assertFalse(comment.is_disabled())
            self.assertEqual(comment.get_attribute("title"), "комментировать файл")
            # Первая загрузка без слушателя — без тоста; длинной строки в тулбаре больше нет
            self.assertEqual(page.locator("#toast").inner_text().strip(), "")
            self.assertEqual(page.locator("#agent-state").count(), 0)
            self.assertNotIn("Агент не слушает", page.locator("#barhost").inner_text())
            page.close()
            self.assertEqual(errors, [])

    def test_feedback_button_drafts_issue_and_export_links_to_form(self):
        with self.serve() as url:
            page = self._context.new_page()
            posts = []

            def on_message(route):
                posts.append(json.loads(route.request.post_data))
                route.fulfill(status=200, content_type="application/json", body='{"id": 4, "delivered": true}')

            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 0}'
                ),
            )
            page.route("**/message", on_message)
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            before = page.evaluate("() => window.scrollY")

            button = self.assert_feedback_buttons(page)
            button.click()
            page.wait_for_selector("#ask", state="visible")
            self.assertEqual(page.locator('#ask [data-a="delete-selection"]').count(), 0)
            # В режиме фидбека две отправки: основная сразу создаёт issue, а «Показать черновик» присылает текст на просмотр
            send = page.locator('#ask [data-a="send"]')
            draft = page.locator('#ask [data-a="draft"]')
            self.assertIn("Создать issue", send.text_content())
            self.assertIn("^ ⏎", send.text_content())
            self.assertEqual(draft.text_content().strip(), "Показать черновик")
            page.fill("#ask [data-ask-input]", "кнопка не работает")
            page.click('#ask [data-a="send"]')
            self.assertEqual(posts[-1]["kind"], "feedback")
            self.assertEqual(posts[-1].get("action"), "create_issue")

            branch = page.locator('#general [data-sent-file]:has-text("кнопка не работает")')
            branch.wait_for()
            # Отправка не открывает панель: человек остаётся там, где читал, а тред виден в «Общих»
            self.assertTrue(page.locator("#panel").is_hidden())
            # Фидбек не уводит страницу к «Общим»: человек остаётся там, где читал
            page.evaluate("() => new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))")
            self.assertGreaterEqual(page.evaluate("() => window.scrollY"), before)
            # Панель по клику на счётчик открывается на этом треде: в самом треде есть #4, а в главной строке панели номера нет
            page.click("#count-btn")
            page.wait_for_selector("#panel:not([hidden])")
            current = page.locator("#panel [data-panel-item]", has_text="кнопка не работает")
            self.assertEqual(current.count(), 1)
            self.assertEqual(branch.locator('[data-msg-num="4"]').text_content(), "#4")
            self.assertNotIn("#4", current.text_content())
            # «Создать issue» — только у ответа агента: до черновика публиковать нечего
            self.assertEqual(
                page.locator('#general [data-sent-file] [data-a="to-issue"]').count(),
                0,
            )
            # «Показать черновик» просит черновик на просмотр, а не создаёт issue
            page.click('#barhost [data-a="feedback"]')
            page.wait_for_selector("#ask", state="visible")
            page.fill("#ask [data-ask-input]", "черновик на просмотр")
            with page.expect_response("**/message"):
                page.click('#ask [data-a="draft"]')
            self.assertEqual(posts[-1]["kind"], "feedback")
            self.assertEqual(posts[-1].get("action"), "write_draft")

            with page.expect_download() as dl_info:
                page.evaluate("() => { delete window.showSaveFilePicker; }")
                page.click('#barhost [data-a="save-html"]')
            exported_path = os.path.join(self.tmp, "feedback.html")
            dl_info.value.save_as(exported_path)

            view_page = self._context.new_page()
            view_page.on("pageerror", lambda e: errors.append(str(e)))
            view_page.goto(f"file://{exported_path}", wait_until="load")
            view_page.wait_for_selector("#root [data-file-card]")
            link = self.assert_feedback_buttons(view_page)
            self.assertEqual(link.evaluate("el => el.tagName"), "A")
            self.assertIn("issues/new?template=feedback.md", link.get_attribute("href"))
            self.assertEqual(view_page.locator("#ask").count(), 0)
            view_page.close()
            page.close()
            self.assertEqual(errors, [])

    def test_paste_screenshot_preview_lightbox_edit_export_and_feedback(self):
        # Решённый тред с картинкой в корне: в свёрнутом виде превью скрыто, а раскрытие проверяется в конце
        resolved = self.journal.add_human_message(
            {
                "path": "src/app.py",
                "side": "new",
                "start": 1,
                "end": 1,
                "images": [{"url": f"data:image/png;base64,{PNG_B64}", "mime": "image/png", "name": "resolved.png"}],
            }
        )
        catalog.set_status(self.review, resolved["id"], "resolved")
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
            app_sel = '[data-file-card][data-path="src/app.py"]'

            # В свёрнутом решённом треде нет ни цитаты фрагмента, ни миниатюр: карточка должна быть компактной
            collapsed = page.locator(RESOLVED_ROWS).first
            collapsed.wait_for()
            resolved_mark = f'{RESOLVED_ROWS}:has-text("✓ решено")'
            self.assertEqual(page.locator(resolved_mark).count(), 1)
            self.assertEqual(collapsed.locator("[data-thread-images]").count(), 0)
            self.assertEqual(collapsed.locator("[data-fragment-quote]").count(), 0)

            # Ответ в треде комментария агента: вставка двух картинок одной вставкой
            page.locator(f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-a="reply"]').first.click()
            page.wait_for_selector("#ask", state="visible")
            png = {"b64": PNG_B64, "type": "image/png"}

            # Shift+Insert — второй путь вставки: буфер читается явно, без события paste
            self._context.grant_permissions(["clipboard-read", "clipboard-write"], origin=url)
            page.evaluate(
                """async ({b64}) => {
                const bytes = Uint8Array.from(atob(b64), c => c.charCodeAt(0));
                await navigator.clipboard.write([
                    new ClipboardItem({'image/png': new Blob([bytes], {type: 'image/png'})}),
                ]);
            }""",
                {"b64": PNG_B64},
            )
            page.keyboard.press("Shift+Insert")
            page.wait_for_function("() => document.querySelectorAll('#ask [data-ask-image=\"pending\"]').length === 1")
            page.locator('#ask [data-a="remove-image"]').click()
            page.wait_for_function("() => document.querySelectorAll('#ask [data-ask-image=\"pending\"]').length === 0")

            # Смешанная вставка: текст не теряется, а файл без MIME узнаётся по расширению
            self.paste_images(page, [{**png, "type": "", "name": "mixed.png"}], text="подпись")
            page.wait_for_function("() => document.querySelectorAll('#ask [data-ask-image=\"pending\"]').length === 1")
            self.assertEqual(page.input_value("#ask [data-ask-input]"), "подпись")
            page.locator('#ask [data-a="remove-image"]').click()
            page.wait_for_function("() => document.querySelectorAll('#ask [data-ask-image=\"pending\"]').length === 0")
            page.fill("#ask [data-ask-input]", "")

            self.paste_images(page, [{**png, "name": "first.png"}, {**png, "name": "second.png"}])
            page.wait_for_function("() => document.querySelectorAll('#ask [data-ask-image=\"pending\"]').length === 2")
            self.assertTrue(
                page.locator('#ask [data-ask-image="pending"]').first.get_attribute("src").startswith("data:image/png")
            )

            # Смешанная вставка: картинка добавляется, о пропущенном файле говорит тост
            self.paste_images(
                page, [{**png, "name": "third.png"}, {"b64": "aGk=", "name": "note.txt", "type": "text/plain"}]
            )
            page.wait_for_selector("#toast", state="visible")
            self.assertIn("Вставлено не всё", page.locator("#toast").text_content())
            page.wait_for_function("() => document.querySelectorAll('#ask [data-ask-image=\"pending\"]').length === 3")

            # В форме клик по превью открывает тот же лайтбокс, что и в треде, Esc, фон и крестик его закрывают,
            # а форма со всеми вложениями остаётся открытой и черновик не теряется
            lightbox = page.locator("dialog[data-image-lightbox]")
            page.fill("#ask [data-ask-input]", "черновик")
            pending_img = page.locator('#ask [data-ask-image="pending"]').first
            pending_src = pending_img.get_attribute("src")
            pending_img.click()
            page.wait_for_function("() => document.querySelector('dialog[data-image-lightbox]').open")
            self.assertEqual(lightbox.locator("img").get_attribute("src"), pending_src)
            self.assertTrue(page.locator("#ask").is_visible())
            self.assertEqual(page.locator('#ask [data-ask-image="pending"]').count(), 3)
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.querySelector('dialog[data-image-lightbox]').open")
            self.assertTrue(page.locator("#ask").is_visible())
            self.assertEqual(page.input_value("#ask [data-ask-input]"), "черновик")

            pending_img.click()
            page.wait_for_function("() => document.querySelector('dialog[data-image-lightbox]').open")
            lightbox.click(position={"x": 5, "y": 5})
            page.wait_for_function("() => !document.querySelector('dialog[data-image-lightbox]').open")
            self.assertTrue(page.locator("#ask").is_visible())

            pending_img.click()
            page.wait_for_function("() => document.querySelector('dialog[data-image-lightbox]').open")
            page.click('dialog[data-image-lightbox] [data-a="close-image"]')
            page.wait_for_function("() => !document.querySelector('dialog[data-image-lightbox]').open")
            self.assertTrue(page.locator("#ask").is_visible())
            self.assertEqual(page.locator('#ask [data-ask-image="pending"]').count(), 3)
            page.fill("#ask [data-ask-input]", "")

            # Вложение снимается до отправки крестиком, а не кликом по картинке; сообщение из одних картинок уходит
            page.locator('#ask [data-a="remove-image"]').last.click()
            page.wait_for_function("() => document.querySelectorAll('#ask [data-ask-image=\"pending\"]').length === 2")
            self.assertFalse(lightbox.evaluate("d => d.open"))
            page.click('#ask [data-a="send"]')
            sent = page.locator(f'{app_sel} [data-cmt-row]:not([data-ghost]) [data-cmt-kind="sent"]').last
            sent.wait_for()
            sent.locator("[data-thread-images] img").first.wait_for()
            self.assertEqual(sent.locator("[data-thread-images] img").count(), 2)
            stored = next(
                m
                for m in catalog.Journal(self.review).snapshot_messages().values()
                if m.get("images") and m.get("thread") is not None
            )
            self.assertEqual((stored["text"], len(stored["images"])), ("", 2))
            self.assertEqual([i["name"] for i in stored["images"]], ["first.png", "second.png"])

            # Клик по превью открывает лайтбокс: Esc, фон и крестик закрывают его
            sent.locator("[data-thread-images] img").first.click()
            lightbox = page.locator("dialog[data-image-lightbox]")
            page.wait_for_function("() => document.querySelector('dialog[data-image-lightbox]').open")
            self.assertEqual(lightbox.locator("img").count(), 1)
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.querySelector('dialog[data-image-lightbox]').open")

            sent.locator("[data-thread-images] img").first.click()
            page.wait_for_function("() => document.querySelector('dialog[data-image-lightbox]').open")
            lightbox.click(position={"x": 5, "y": 5})
            page.wait_for_function("() => !document.querySelector('dialog[data-image-lightbox]').open")

            sent.locator("[data-thread-images] img").first.click()
            page.wait_for_function("() => document.querySelector('dialog[data-image-lightbox]').open")
            page.click('dialog[data-image-lightbox] [data-a="close-image"]')
            page.wait_for_function("() => !document.querySelector('dialog[data-image-lightbox]').open")

            # Правка: вложения открываются в лайтбоксе, но не добавляются и не удаляются, пустой текст сохраняется
            sent.locator('[data-a="edit-message"]').click()
            page.wait_for_selector("#ask", state="visible")
            self.assertEqual(page.locator('#ask [data-ask-image="edit"]').count(), 2)
            self.assertEqual(page.locator('#ask [data-ask-image="pending"]').count(), 0)
            edit_img = page.locator('#ask [data-ask-image="edit"]').first
            edit_src = edit_img.get_attribute("src")
            edit_img.click()
            page.wait_for_function("() => document.querySelector('dialog[data-image-lightbox]').open")
            self.assertEqual(lightbox.locator("img").get_attribute("src"), edit_src)
            self.assertTrue(page.locator("#ask").is_visible())
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.querySelector('dialog[data-image-lightbox]').open")
            self.assertTrue(page.locator("#ask").is_visible())
            self.paste_images(page, [{**png, "name": "ignored.png"}])
            self.assertEqual(page.locator('#ask [data-ask-image="pending"]').count(), 0)
            page.click('#ask [data-a="send"]')
            page.wait_for_selector("#ask", state="hidden")
            self.assertEqual(
                next(m for m in catalog.Journal(self.review).snapshot_messages().values() if m["id"] == stored["id"])[
                    "text"
                ],
                "",
            )

            # «Сохранить HTML» встраивает картинку data-URI: копия не зависит от сервера
            with page.expect_download() as dl_info:
                page.evaluate("() => { delete window.showSaveFilePicker; }")
                page.click('#barhost [data-a="save-html"]')
            exported_path = os.path.join(self.tmp, "images.html")
            dl_info.value.save_as(exported_path)
            with open(exported_path) as f:
                exported_html = f.read()
            self.assertIn("data:image/png;base64,", exported_html)
            self.assertNotIn('"url":"images/', exported_html)

            # Фидбек: картинка нужна агенту, чтобы увидеть проблему, и уходит вместе с обращением
            page.click('#barhost [data-a="feedback"]')
            page.wait_for_selector("#ask", state="visible")
            self.paste_images(page, [{**png, "name": "problem.png"}])
            page.wait_for_function("() => document.querySelectorAll('#ask [data-ask-image=\"pending\"]').length === 1")
            page.fill("#ask [data-ask-input]", "кнопка съехала")
            page.click('#ask [data-a="send"]')
            feedback = page.locator('#general [data-sent-file]:has-text("кнопка съехала")')
            feedback.wait_for()
            feedback.locator("[data-thread-images] img").wait_for()
            note = max(catalog.Journal(self.review).snapshot_messages().values(), key=lambda m: m["id"])
            self.assertEqual((note["kind"], len(note["images"])), ("feedback", 1))

            # Свёрнутый тред раскрывается кликом: картинка снова видна и открывается в лайтбоксе
            collapsed.click()
            page.wait_for_function(
                "() => document.querySelectorAll('#app [data-cmt-row]:not([data-ghost])[data-resolved=\"1\"]')"
                ".length === 0"
            )
            reopened = page.locator("#app [data-thread-card]").filter(has=page.locator('[data-msg-num="4"]'))
            reopened.locator("[data-thread-images] img").first.click()
            page.wait_for_function("() => document.querySelector('dialog[data-image-lightbox]').open")
            page.keyboard.press("Escape")
            page.wait_for_function("() => !document.querySelector('dialog[data-image-lightbox]').open")
            page.close()
            self.assertEqual(errors, [])

    def test_collapsed_resolved_thread_keeps_only_one_line(self):
        # Решённые треды с длинным текстом человека и с вопросом агента, который начинается с таблицы:
        # в свёрнутом виде оба занимают одну строку, полный текст — в подсказке, цитата ждёт раскрытия
        human_text = "Первая строка вопроса тянется очень долго и не помещается в одну строку целиком\n\nВторая строка"
        human = self.journal.add_human_message(
            {
                "path": "src/app.py",
                "side": "new",
                "start": 1,
                "end": 2,
                "fragment": "def f():\n    return 200",
                "text": human_text,
            }
        )
        catalog.set_status(self.review, human["id"], "resolved")
        table_text = "| Поле | Значение |\n| --- | --- |\n| a | b |\n| c | d |"
        question = self.journal.add_question(table_text, {"path": "src/app.py", "side": "new", "start": 2, "end": 2})
        catalog.set_status(self.review, question["id"], "resolved")
        with self.serve() as url:
            page = self._context.new_page()
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            human_row = page.locator(RESOLVED_ROWS).filter(has_text="Первая строка вопроса")
            question_row = page.locator(RESOLVED_ROWS).filter(has_text="Поле")
            human_row.wait_for()
            self.assertEqual(human_row.count(), 1)
            self.assertEqual(question_row.count(), 1)
            self.assertEqual(human_row.locator("[data-fragment-quote]").count(), 0)
            self.assertEqual(question_row.get_by_text("вопрос", exact=True).count(), 1)

            def line_metrics(row):
                return row.locator("[data-collapsed-line]").first.evaluate(
                    """el => {
                        const cs = getComputedStyle(el);
                        const lh = parseFloat(cs.lineHeight) || parseFloat(cs.fontSize) * 1.5;
                        return {
                            height: el.getBoundingClientRect().height,
                            lineHeight: lh,
                            clamp: cs.webkitLineClamp,
                            clipped: el.scrollHeight > el.clientHeight + 1,
                        };
                    }"""
                )

            # Оба сообщения — в одну строку, даже когда markdown начинается с таблицы, а остальное скрыто
            for row, text, label in ((human_row, human_text, "текст"), (question_row, table_text, "таблица")):
                self.assertEqual(row.locator("[data-collapsed-line]").first.get_attribute("title"), text)
                metrics = line_metrics(row)
                self.assertEqual(metrics["clamp"], "1")
                self.assertTrue(metrics["clipped"], f"{label} не обрезан")
                self.assertLessEqual(metrics["height"], metrics["lineHeight"] + 1.5)

            # Клик раскрывает тред: цитата фрагмента и вторая строка сообщения возвращаются
            human_row.click()
            page.wait_for_function(
                "() => document.querySelectorAll('#app [data-cmt-row]:not([data-ghost])[data-resolved=\"1\"]')"
                ".length === 1"
            )
            card = page.locator("#app [data-thread-card]").filter(has_text="Первая строка вопроса")
            card.locator("[data-fragment-quote]").wait_for()
            self.assertIn("Вторая строка", card.inner_text())
            page.close()
            self.assertEqual(errors, [])

    def test_panel_links_lead_to_messages_and_show_total_counter(self):
        # 5 сообщений в треде (#4 корень, #5 ответ агента, #6 человек, #7 агент, #8 человек ждёт ответа):
        # под тредом видны 2 последние реплики любого автора (🤖 #7, 👤 #8), в главной строке справа — серый ✉ 5,
        # а тулбар «думает над #8» ведёт к #8.
        self.journal.add_human_message(
            {"path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "первый вопрос"}
        )
        self.journal.add_reply(4, "первый ответ агента")
        self.journal.add_human_message(
            {"path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "уточнение", "thread": 4}
        )
        self.journal.add_reply(6, "второй ответ агента")
        self.journal.add_human_message(
            {"path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "ещё вопрос", "thread": 4}
        )
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 8}'
                ),
            )
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            page.evaluate(
                "() => { const pad = document.createElement('div'); pad.style.height = '2000px'; document.body.append(pad); }"
            )

            page.click("#count-btn")
            page.wait_for_selector("#panel:not([hidden])")
            row = page.locator("#panel [data-panel-item]", has_text="первый вопрос")
            self.assertEqual(row.count(), 1)
            self.assertEqual(row.locator("[data-thread-count]").text_content().strip(), "✉ 5")
            links = row.locator("xpath=..").locator("[data-message-link]")
            self.assertEqual(links.count(), 2)
            self.assertEqual(
                [re.search(r"(👤|🤖)#(\d+)", t).groups() for t in links.all_text_contents()],
                [("🤖", "7"), ("👤", "8")],
            )
            self.assertEqual(row.locator("xpath=..").get_by_text("…", exact=True).count(), 1)
            links.first.click()
            page.wait_for_function(
                "() => [...document.querySelectorAll('[data-message-index]')]"
                ".some(el => el.hasAttribute('data-flash') && el.getBoundingClientRect().top < 120)"
            )
            # Панель не закрывается на широком экране
            self.assertFalse(page.locator("#panel").is_hidden())

            thinking = page.locator("#thinking")
            thinking.wait_for()
            # Статус «Агент думает» стоит в шапке вплотную перед индикатором режима: сначала работа, потом канал
            self.assertEqual(
                thinking.locator("xpath=following-sibling::*[1]").get_attribute("data-mode-indicator"), "local"
            )
            toolbar_links = thinking.locator("[data-thinking-id]")
            self.assertGreater(toolbar_links.count(), 0)
            toolbar_links.last.click()
            page.wait_for_function(
                "() => [...document.querySelectorAll('[data-message-index]')]"
                ".some(el => el.hasAttribute('data-flash') && el.getBoundingClientRect().top < 120)"
            )
            page.close()
            self.assertEqual(errors, [])

    def test_unread_agent_reply_toast_counter_and_panel(self):
        # Вопрос человека #4 уже на странице; ответ агента #5 приходит через сервер, когда тред вне кадра
        self.journal.add_human_message(
            {"path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "первый вопрос"}
        )
        self.journal.mark_delivered(4)
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 4}'
                ),
            )
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            self.assertEqual(page.locator("#count-btn [data-unread]").get_attribute("data-unread"), "0")
            # Панель открыта заранее: клик по её кнопке после ответа прокрутил бы страницу к кнопке
            page.click("#count-btn")
            page.wait_for_selector("#panel:not([hidden])")

            page.evaluate(
                "() => { const pad = document.createElement('div'); pad.style.height = '2000px'; document.body.append(pad); }"
            )
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            client_mod.post_server(self.review, "reply", {"id": 4, "text": "ответ агента"})

            toast = page.locator("#toast [data-toast-unread]")
            toast.wait_for()
            self.assertIn("ответ агента", toast.text_content())
            self.assertEqual(page.locator("#count-btn [data-unread]").get_attribute("data-unread"), "1")

            # Панель тредов: синий счётчик ✉ 2/1 в главной строке и подсветка bg-primary/10 у непрочитанной реплики #5
            row = page.locator("#panel [data-panel-item][data-key]", has_text="первый вопрос")
            self.assertEqual(row.count(), 1)
            self.assertEqual(row.locator("[data-unread]").text_content().strip(), "✉ 2/1")
            reply_link = row.locator("xpath=..").locator('[data-message-link][data-unread-link="1"]')
            self.assertEqual(reply_link.count(), 1)
            self.assertIn("bg-primary/10", reply_link.get_attribute("class"))
            self.assertIn("🤖#5ответ агента", reply_link.text_content())

            toast.click()
            page.wait_for_function("() => document.querySelector('#count-btn [data-unread]').dataset.unread === '0'")
            self.assertEqual(page.locator("#toast [data-toast-unread]").count(), 0)
            page.close()
            self.assertEqual(errors, [])

    def test_unread_reply_in_frame_is_read_without_toast(self):
        self.journal.add_human_message(
            {"path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "вопрос в кадре"}
        )
        self.journal.mark_delivered(4)
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 4}'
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
            client_mod.post_server(self.review, "reply", {"id": 4, "text": "ответ рядом"})

            page.wait_for_function(
                "() => [...document.querySelectorAll('[data-msg-id]')]"
                ".some(el => el.textContent.includes('ответ рядом'))"
            )
            page.wait_for_timeout(500)
            self.assertEqual(page.locator("#count-btn [data-unread]").get_attribute("data-unread"), "0")
            self.assertEqual(page.locator("#toast [data-toast-unread]").count(), 0)
            page.close()
            self.assertEqual(errors, [])

    def test_unread_read_when_scrolled_back_to_message(self):
        self.journal.add_human_message(
            {"path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "выше кадра"}
        )
        self.journal.mark_delivered(4)
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 4}'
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
            client_mod.post_server(self.review, "reply", {"id": 4, "text": "ответ выше"})

            page.wait_for_function("() => document.querySelector('#count-btn [data-unread]').dataset.unread === '1'")
            top = page.evaluate(
                "() => [...document.querySelectorAll('[data-msg-id]')]"
                ".find(el => el.textContent.includes('ответ выше')).getBoundingClientRect().top + window.scrollY"
            )
            page.evaluate("(top) => window.scrollTo(0, top + 10)", top)
            page.wait_for_timeout(300)
            self.assertEqual(page.locator("#count-btn [data-unread]").get_attribute("data-unread"), "1")
            page.evaluate("(top) => window.scrollTo(0, Math.floor(top))", top)
            page.wait_for_function("() => document.querySelector('#count-btn [data-unread]').dataset.unread === '0'")
            page.close()
            self.assertEqual(errors, [])

    def test_unread_toast_waits_for_hidden_tab(self):
        self.journal.add_human_message({"path": "src/app.py", "side": "new", "start": 2, "end": 2, "text": "вопрос"})
        self.journal.mark_delivered(4)
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 4}'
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
            client_mod.post_server(self.review, "reply", {"id": 4, "text": "ответ в скрытую вкладку"})

            page.wait_for_function("() => document.querySelector('#count-btn [data-unread]').dataset.unread === '1'")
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

    @staticmethod
    def reanalysis_ops():
        """Аннотация, которую агент пишет с нуля после «Заново»."""
        return [
            {"op": "summary", "text": "Новое резюме\n\n```python\nok = True\n```"},
            {
                "op": "groups",
                "groups": [
                    {
                        "title": "Основное",
                        "description": "Новая группа с `markdown`",
                        "files": [
                            {"path": "src/app.py", "role": "read"},
                            {"path": "docs/guide.md", "role": "read"},
                            {"path": "src/extra.py", "role": "same", "note": "повторяет src/app.py"},
                        ],
                    }
                ],
            },
            {"op": "comment", "path": "src/app.py", "side": "new", "line": 2, "text": "Новый комментарий"},
        ]

    def test_reanalysis_batch_gives_no_unread_toasts(self):
        """[RULE-2.1] Первая пачка аннотации после «Заново» оставляет один тост о готовности и не даёт тостов о записях."""
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 4}'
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

            # Given: просьба о повторном разборе отправлена с этой страницы разбора и принята сервером
            with page.expect_response(
                lambda r: (
                    r.request.method == "POST"
                    and r.url.rstrip("/").endswith("/message")
                    and "reanalyze" in (r.request.post_data or "")
                )
            ) as accepted:
                page.click('#barhost [data-a="reanalyze"]')
                page.click('[data-a="reanalyze-confirm"] button.btn-error')
            self.assertIsInstance(accepted.value.json().get("id"), int)
            page.wait_for_selector("#thinking:not([hidden])")
            page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")

            # When: приходит первая пачка аннотации
            client_mod.post_server(self.review, "annotate", {"ops": self.reanalysis_ops()})

            # Then: человек видит один тост «Разбор обновлён» и не видит тостов о записях пачки
            page.wait_for_function("() => document.querySelector('#toast')?.textContent?.includes('Разбор обновлён')")
            page.wait_for_timeout(300)
            self.assertEqual(page.locator("#toast [data-toast-unread]").count(), 0)
            self.assertEqual(page.locator("#count-btn [data-unread]").get_attribute("data-unread"), "0")
            page.close()
            self.assertEqual(errors, [])

    def test_reanalysis_batch_toast_waits_for_hidden_tab(self):
        """[RULE-2.2] На скрытой вкладке тост ждёт возвращения, а записей пачки в тостах нет."""
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 4}'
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

            # Given: просьба принята сервером, вкладка страницы разбора скрыта
            with page.expect_response(
                lambda r: (
                    r.request.method == "POST"
                    and r.url.rstrip("/").endswith("/message")
                    and "reanalyze" in (r.request.post_data or "")
                )
            ) as accepted:
                page.click('#barhost [data-a="reanalyze"]')
                page.click('[data-a="reanalyze-confirm"] button.btn-error')
            self.assertIsInstance(accepted.value.json().get("id"), int)
            page.wait_for_selector("#thinking:not([hidden])")
            page.evaluate(
                "() => { Object.defineProperty(document, 'visibilityState', {configurable: true,"
                " get: () => 'hidden'}); document.dispatchEvent(new Event('visibilitychange')); }"
            )

            # When: приходит первая пачка аннотации
            client_mod.post_server(self.review, "annotate", {"ops": self.reanalysis_ops()})
            page.wait_for_function("() => document.querySelector('#root')?.textContent?.includes('Новое резюме')")
            self.assertEqual(page.locator("#toast [data-toast-unread]").count(), 0)

            # Then: при возвращении вкладки человек видит один тост «Разбор обновлён» и не видит тостов о записях
            page.evaluate(
                "() => { Object.defineProperty(document, 'visibilityState', {configurable: true,"
                " get: () => 'visible'}); document.dispatchEvent(new Event('visibilitychange')); }"
            )
            page.wait_for_function("() => document.querySelector('#toast')?.textContent?.includes('Разбор обновлён')")
            page.wait_for_timeout(300)
            self.assertEqual(page.locator("#toast [data-toast-unread]").count(), 0)
            self.assertEqual(page.locator("#count-btn [data-unread]").get_attribute("data-unread"), "0")
            page.close()
            self.assertEqual(errors, [])

    def test_reanalysis_without_batch_has_no_done_toast(self):
        """[MUT-WHEN-2.1] Без первой пачки аннотации тоста «Разбор обновлён» нет."""
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 4}'
                ),
            )
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")

            # Given: просьба о повторном разборе принята сервером, вкладка видна
            with page.expect_response(
                lambda r: (
                    r.request.method == "POST"
                    and r.url.rstrip("/").endswith("/message")
                    and "reanalyze" in (r.request.post_data or "")
                )
            ) as accepted:
                page.click('#barhost [data-a="reanalyze"]')
                page.click('[data-a="reanalyze-confirm"] button.btn-error')
            self.assertIsInstance(accepted.value.json().get("id"), int)
            page.wait_for_selector("#thinking:not([hidden])")

            # When: первая пачка аннотации не приходит
            page.wait_for_timeout(500)

            # Then: тоста «Разбор обновлён» нет
            toast = page.locator("#toast").text_content() or ""
            self.assertNotIn("Разбор обновлён", toast)
            self.assertEqual(page.locator("#toast [data-toast-unread]").count(), 0)
            page.close()
            self.assertEqual(errors, [])

    def test_doc_list_items_stand_opposite_their_source_lines(self):
        # Пункт списка — свой блок вычитки: каждый стоит напротив своей строки, а не напротив первого пункта (issue #127)
        doc = [
            "# Список",
            "",
            "Абзац перед списком.",
            "",
            "- Первый пункт с длинным описанием, которое переносится по ширине колонки.",
        ]
        for i in range(2, 11):
            doc.append(f"- Пункт номер {i} с длинным описанием, которое переносится по ширине колонки.")
        doc.append("")
        self.write("docs/list.md", "\n".join(doc))
        review = os.path.join(self.tmp, "review-list")
        sh(sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "prepare", "--dir", review, cwd=self.repo)

        data = page_mod.page_data(review)
        data["live"] = {"doc": True}
        card_sel = '[data-file-card][data-path="docs/list.md"]'
        page, errors = self.open_static_page(data, "list.html")
        page.wait_for_selector(card_sel, timeout=60000)
        if not page.evaluate("(sel) => document.querySelector(sel).hasAttribute('data-open')", card_sel):
            page.click(f"{card_sel} > [data-file-summary]")
        page.wait_for_selector(f"{card_sel}[data-drawn]", state="attached")
        page.wait_for_timeout(500)

        items = page.evaluate(
            """(sel) => {
            const card = document.querySelector(sel);
            const panes = card.querySelectorAll('[data-diff-pane]');
            const L = [...panes[0].querySelectorAll('[data-diff-row]')];
            const R = [...panes[1].querySelectorAll('[data-diff-row]')];
            return L.map((tr, k) => {
                const li = tr.querySelector('[data-doc-cell] .__ad-md > ul > li');
                if (!li) return null;
                return {
                    delta: li.getBoundingClientRect().top - R[k].getBoundingClientRect().top,
                    text: li.textContent.slice(0, 20),
                };
            }).filter(Boolean);
        }""",
            card_sel,
        )
        # Все пункты стали блоками, и каждый стоит напротив своей строки исходника
        self.assertEqual(len(items), 10)
        self.assertTrue(items[0]["text"].startswith("Первый пункт"))
        self.assertTrue(items[1]["text"].startswith("Пункт номер 2"))
        for item in items:
            self.assertLessEqual(abs(item["delta"]), 1.5, item)
        page.close()
        self.assertEqual(errors, [])

    def test_doc_blocks_occupy_their_whole_source_range(self):
        # Блок вычитки тянется через все строки своего диапазона, а не растягивает только первую: иначе
        # остальные строки диапазона остаются пустыми и блок уезжает от своего исходника (issue #129)
        doc = ["# Словарь", ""]
        for i in range(1, 13):
            doc += [
                f"**Термин {i}** (term):",
                (
                    f"Определение термина {i} с длинным описанием, которое переносится по ширине колонки и занимает "
                    "несколько строк исходника."
                ),
                f"_Avoid_: синоним {i}, второй вариант",
                "",
            ]
        self.write("docs/terms.md", "\n".join(doc))
        review = os.path.join(self.tmp, "review-terms")
        sh(sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "prepare", "--dir", review, cwd=self.repo)

        data = page_mod.page_data(review)
        data["live"] = {"doc": True}
        card_sel = '[data-file-card][data-path="docs/terms.md"]'
        page, errors = self.open_static_page(data, "terms.html")
        page.wait_for_selector(card_sel, timeout=60000)
        if not page.evaluate("(sel) => document.querySelector(sel).hasAttribute('data-open')", card_sel):
            page.click(f"{card_sel} > [data-file-summary]")
        page.wait_for_selector(f"{card_sel}[data-drawn]", state="attached")
        page.wait_for_timeout(500)

        blocks = page.evaluate(
            """(sel) => {
            const card = document.querySelector(sel);
            const panes = card.querySelectorAll('[data-diff-pane]');
            const L = [...panes[0].querySelectorAll('tbody > tr')];
            const R = [...panes[1].querySelectorAll('tbody > tr')];
            return L.flatMap((tr, k) => {
                if (!tr.hasAttribute('data-doc-row')) return [];
                const cell = tr.lastElementChild;
                const content = cell.querySelector('[data-doc-cell]');
                const span = cell.rowSpan;
                const first = tr.getBoundingClientRect();
                const last = L[k + span - 1].getBoundingClientRect();
                const box = content.getBoundingClientRect();
                return [{
                    from: Number(tr.dataset.from),
                    to: Number(tr.dataset.to),
                    span,
                    top: box.top - R[k].getBoundingClientRect().top,
                    // Блок рендерится выше одной строки: его текст обязан выйти за низ первой строки
                    pastFirst: box.bottom - first.bottom,
                    // И не выйти за последнюю строку своего диапазона
                    overflow: box.bottom - last.bottom,
                    text: content.textContent.slice(0, 16),
                }];
            });
        }""",
            card_sel,
        )
        # У каждого термина диапазон в три строки, и каждая строка занята блоком
        self.assertGreaterEqual(len(blocks), 12)
        for block in blocks:
            self.assertEqual(block["span"], block["to"] - block["from"] + 1, block)
            self.assertLessEqual(abs(block["top"]), 1.5, block)
            self.assertLessEqual(block["overflow"], 2, block)
            if block["span"] > 1:
                self.assertGreater(block["pastFirst"], 5, block)
        page.close()
        self.assertEqual(errors, [])

    def test_doc_comment_inside_block_range_keeps_the_span(self):
        # Тред внутри диапазона блока не сужает rowspan: пустая копия треда в левой колонке уступает ячейке блока,
        # а его настоящая строка справа остаётся внутри диапазона. Блок по-прежнему напротив своей первой строки
        doc = [
            "# Словарь",
            "",
            "**Термин**:",
            (
                "Определение термина с длинным описанием, которое переносится по ширине колонки и занимает несколько "
                "строк исходника."
            ),
            "_Avoid_: синоним, второй вариант",
            "",
        ]
        self.write("docs/term.md", "\n".join(doc))
        review = os.path.join(self.tmp, "review-term")
        sh(sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "prepare", "--dir", review, cwd=self.repo)
        m = catalog.read_analysis(review)
        apply_annotate(
            catalog.Journal(review),
            [
                {"op": "comment", "path": "docs/term.md", "side": "new", "line": 3, "text": "Тред на первой строке"},
                {"op": "comment", "path": "docs/term.md", "side": "new", "line": 4, "text": "Тред в середине"},
            ],
            m["files"],
            m.get("head"),
        )

        data = page_mod.page_data(review)
        data["live"] = {"doc": True}
        card_sel = '[data-file-card][data-path="docs/term.md"]'
        page, errors = self.open_static_page(data, "term.html")
        page.wait_for_selector(card_sel, timeout=60000)
        if not page.evaluate("(sel) => document.querySelector(sel).hasAttribute('data-open')", card_sel):
            page.click(f"{card_sel} > [data-file-summary]")
        page.wait_for_selector(f"{card_sel}[data-drawn]", state="attached")
        page.wait_for_timeout(500)

        state = page.evaluate(
            """(sel) => {
            const card = document.querySelector(sel);
            const panes = card.querySelectorAll('[data-diff-pane]');
            const L = [...panes[0].querySelectorAll('tbody > tr')];
            const R = [...panes[1].querySelectorAll('tbody > tr')];
            const k = L.findIndex(tr => tr.dataset.from === '3');
            const cell = L[k].lastElementChild;
            const content = cell.querySelector('[data-doc-cell]');
            const span = cell.rowSpan;
            const covered = L.slice(k, k + span);
            const ghosts = covered.filter(tr => tr.hasAttribute('data-cmt-row') && tr.hasAttribute('data-ghost'));
            return {
                span,
                top: content.getBoundingClientRect().top - R[k].getBoundingClientRect().top,
                overflow: content.getBoundingClientRect().bottom - covered[span - 1].getBoundingClientRect().bottom,
                ghosts: ghosts.length,
                // Пустая копия треда не держит ячейку: rowspan проходит сквозь неё
                ghostCells: ghosts.map(tr => tr.children.length),
                tailCells: covered.filter(tr => tr.hasAttribute('data-doc-tail')).map(tr => tr.children.length),
            };
        }""",
            card_sel,
        )
        # Диапазон блока — строки 3–5, плюс две строки тредов (3 и 4): блок тянется через все пять
        self.assertEqual(state["span"], 5, state)
        self.assertEqual(state["ghosts"], 2, state)
        self.assertEqual(state["ghostCells"], [0, 0], state)
        self.assertEqual(state["tailCells"], [1, 1], state)
        self.assertLessEqual(abs(state["top"]), 1.5, state)
        self.assertLessEqual(state["overflow"], 2, state)
        page.close()
        self.assertEqual(errors, [])

    def test_find_copy_beforematch_and_doc_selection(self):
        data = page_mod.page_data(self.review)
        data["live"] = {"doc": True}
        data["files"][2]["open"] = False
        page, errors = self.open_static_page(data, "doc.html")
        page.wait_for_selector("#f0[data-drawn]")
        page.wait_for_selector("#f2 [data-find-copy] [data-line]", state="attached")
        page.evaluate(
            """() => {
            const row = document.querySelector('#f2 [data-find-copy] [data-line]');
            row.dispatchEvent(new Event('beforematch', {bubbles: true}));
        }"""
        )
        page.wait_for_selector('#f2[data-open][data-drawn="1"]')
        self.assertEqual(page.locator("#f2 [data-find-copy]").count(), 0)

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
                oldNumVisibility: oldNum.visibility,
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
        # Номера старой стороны не видны и не читаются скринридером, но и половину панели не забирают:
        # при table-layout: fixed display: none оставляет столбец в сетке
        self.assertEqual(styles["oldNumVisibility"], "hidden")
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

        # Разделитель колонок работает и в вычитке: markdown слева, исходник справа
        self.assertEqual(page.locator(f"{doc_sel} [data-diff-splitter]").count(), 1)
        drag_splitter(page, doc_sel, 0.7)
        self.assertAlmostEqual(split_ratio(page, doc_sel), 0.7, delta=0.01)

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

    def test_live_rebuild_keeps_scroll_card_collapse_threads_and_toolbar_height(self):
        # Длинные файлы, чтобы страница прокручивалась и можно было проверять удержание позиции чтения
        self.write("src/top.py", "".join(f"top_{i} = {i}\n" for i in range(1, 50)))
        self.write("src/bottom.py", "".join(f"bot_{i} = {i}\n" for i in range(1, 50)))
        review = os.path.join(self.tmp, "review-live")
        sh(sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "prepare", "--dir", review, cwd=self.repo)
        m = catalog.read_analysis(review)
        journal = catalog.Journal(review)
        apply_annotate(
            journal,
            [
                {"op": "summary", "text": "Резюме"},
                {
                    "op": "groups",
                    "groups": [
                        {
                            "title": "Файлы",
                            "files": [
                                {"path": "src/top.py", "role": "read"},
                                {"path": "src/bottom.py", "role": "read"},
                                {"path": "src/app.py", "role": "same", "note": "повторяет src/top.py"},
                                {"path": "docs/guide.md", "role": "same", "note": "повторяет src/top.py"},
                                {"path": "src/extra.py", "role": "same", "note": "повторяет src/bottom.py"},
                            ],
                        }
                    ],
                },
                {"op": "comment", "path": "src/bottom.py", "side": "new", "line": 10, "text": "Тред 1"},
                {"op": "comment", "path": "src/bottom.py", "side": "new", "line": 35, "text": "Тред 2"},
            ],
            m["files"],
            m.get("head"),
        )
        self.review = review

        with self.serve() as url:
            page = self._context.new_page()
            errors = []
            page.on("pageerror", lambda err: errors.append(str(err)))
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 999}'
                ),
            )
            page.goto(url, wait_until="load")
            page.wait_for_selector('[data-file-card][data-path="src/top.py"][data-drawn]')
            # Прокручиваем к src/bottom.py, чтобы он тоже отрисовался
            page.locator('[data-file-card][data-path="src/bottom.py"]').scroll_into_view_if_needed()
            page.wait_for_selector('[data-file-card][data-path="src/bottom.py"][data-drawn]')

            # 1. При scrollY > 0 ответ агента выше экрана (в #general и в верхнем треде) не сдвигает читаемую строку
            #    и не пересоздаёт DOM нетронутого треда в том же файле
            anchor_before = page.evaluate(
                """() => {
                const card = document.querySelector('[data-file-card][data-path="src/bottom.py"]');
                const rows = [...card.querySelectorAll('[data-diff-pane="new"] [data-diff-row]')];
                const target = rows.find(r => (r.querySelector('.d2h-code-side-linenumber')?.textContent || '').trim() === '25');
                target.scrollIntoView({block: 'center'});
                window.__t1 = card.querySelector('[data-cmt-row][data-sent]:not([data-ghost])');
                window.__topCard = document.querySelector('[data-file-card][data-path="src/top.py"]');
                window.__botCard = card;
                window.__botRow25 = target;
                return {top: target.getBoundingClientRect().top, scrollY: window.scrollY};
            }"""
            )
            self.assertGreater(anchor_before["scrollY"], 0)

            page.evaluate(
                """() => {
                const next = structuredClone(window.D);
                next.version = String(Number(next.version || 0) + 1);
                next.discussions = next.discussions || [];
                next.discussions.push({
                    id: 100,
                    author: 'agent',
                    origin: 'human',
                    anchor: {path: null, side: null, start: null, end: null},
                    text: 'Длинный ответ в общих\\n\\nСтрока 1\\n\\nСтрока 2\\n\\nСтрока 3\\n\\nСтрока 4',
                    status: 'open',
                    replies: [],
                });
                const t2 = next.discussions.find(d => d.anchor?.end === 35);
                t2.replies = [...(t2.replies || []), {id: 101, author: 'agent', text: 'Ответ во втором треде'}];
                window.rebuild(next);
            }"""
            )
            after_reply = page.evaluate(
                """() => {
                const card = document.querySelector('[data-file-card][data-path="src/bottom.py"]');
                const curT1 = card.querySelector('[data-cmt-row][data-sent]:not([data-ghost])');
                return {
                    top: window.__botRow25.getBoundingClientRect().top,
                    t1Same: curT1 === window.__t1,
                    rowSame: window.__botRow25.isConnected,
                    hasReply: (card.textContent || '').includes('Ответ во втором треде'),
                };
            }"""
            )
            self.assertTrue(after_reply["rowSame"])
            self.assertTrue(after_reply["t1Same"])
            self.assertTrue(after_reply["hasReply"])
            self.assertLess(abs(after_reply["top"] - anchor_before["top"]), 2.0)

            # 1b. Ответ агента строго ниже видимой области не сдвигает экран (читаем верхний файл, ответ в нижнем)
            below_before = page.evaluate(
                """() => {
                const topCard = document.querySelector('[data-file-card][data-path="src/top.py"]');
                const rows = [...topCard.querySelectorAll('[data-diff-pane="new"] [data-diff-row]')];
                const row15 = rows.find(r => (r.querySelector('.d2h-code-side-linenumber')?.textContent || '').trim() === '15');
                row15.scrollIntoView({block: 'center'});
                window.__topRow15 = row15;
                return {top: row15.getBoundingClientRect().top, scrollY: window.scrollY};
            }"""
            )
            page.evaluate(
                """() => {
                const next = structuredClone(window.D);
                next.version = String(Number(next.version || 0) + 1);
                const t2 = next.discussions.find(d => d.anchor?.end === 35);
                t2.replies = [...(t2.replies || []), {id: 104, author: 'agent', text: 'Ответ ниже экрана'}];
                window.rebuild(next);
            }"""
            )
            below_after = page.evaluate("() => ({top: window.__topRow15.getBoundingClientRect().top})")
            self.assertLess(abs(below_after["top"] - below_before["top"]), 2.0)

            # 2. В самом низу страницы обновление треда не обрезает scrollY вверх и держит верх видимой области на месте
            bottom_before = page.evaluate(
                """() => {
                window.scrollTo(0, document.documentElement.scrollHeight);
                const card = document.querySelector('[data-file-card][data-path="src/bottom.py"]');
                const rows = [...card.querySelectorAll('[data-diff-pane="new"] [data-diff-row]')];
                const topVisible = rows.find(r => r.getBoundingClientRect().top > 60);
                window.__topVisibleBottom = topVisible;
                return {top: topVisible.getBoundingClientRect().top, scrollY: window.scrollY};
            }"""
            )
            page.evaluate(
                """() => {
                const next = structuredClone(window.D);
                next.version = String(Number(next.version || 0) + 1);
                const t2 = next.discussions.find(d => d.anchor?.end === 35);
                t2.replies = [...(t2.replies || []), {id: 102, author: 'agent', text: 'Ещё ответ\\n\\nАбзац'}];
                window.rebuild(next);
            }"""
            )
            bottom_after = page.evaluate(
                "() => ({top: window.__topVisibleBottom.getBoundingClientRect().top, scrollY: window.scrollY})"
            )
            self.assertGreaterEqual(bottom_after["scrollY"], bottom_before["scrollY"])
            self.assertLess(abs(bottom_after["top"] - bottom_before["top"]), 2.0)

            # 3. При scrollY === 0 страница остаётся в самом верху
            page.evaluate("() => window.scrollTo(0, 0)")
            page.evaluate(
                """() => {
                const next = structuredClone(window.D);
                next.version = String(Number(next.version || 0) + 1);
                next.discussions.push({
                    id: 103,
                    author: 'agent',
                    origin: 'human',
                    anchor: {path: null, side: null, start: null, end: null},
                    text: 'Ещё общий ответ',
                    status: 'open',
                    replies: [],
                });
                window.rebuild(next);
            }"""
            )
            self.assertEqual(page.evaluate("() => window.scrollY"), 0)

            # 4. Вручную свёрнутый файл не раскрывается при смене patch; открытый обновляется без размонтирования карточки
            page.locator('[data-file-card][data-path="src/top.py"] summary').click()
            self.assertEqual(page.locator('[data-file-card][data-path="src/top.py"][open]').count(), 0)
            page.evaluate(
                """() => {
                const next = structuredClone(window.D);
                next.version = String(Number(next.version || 0) + 1);
                const topF = next.files.find(f => f.new === 'src/top.py');
                topF.key = 'top-v2';
                topF.patch = topF.patch + '+top_extra = 999\\n';
                window.rebuild(next);
            }"""
            )
            card_check = page.evaluate(
                """() => {
                const topCard = document.querySelector('[data-file-card][data-path="src/top.py"]');
                const botCard = document.querySelector('[data-file-card][data-path="src/bottom.py"]');
                return {
                    topSame: topCard === window.__topCard,
                    topOpen: topCard.open,
                    botSame: botCard === window.__botCard,
                    botRowSame: window.__botRow25.isConnected,
                };
            }"""
            )
            self.assertTrue(card_check["topSame"])
            self.assertFalse(card_check["topOpen"])
            self.assertTrue(card_check["botSame"])
            self.assertTrue(card_check["botRowSame"])

            # 4b. Смена patch у открытого уже отрисованного файла при scrollY > 0 обновляет diff атомарно
            #     без размонтирования карточки и удерживает саму карточку на месте (fallbackEl)
            card_top_before = page.evaluate(
                """() => {
                window.__botRow25.scrollIntoView({block: 'center'});
                return window.__botCard.getBoundingClientRect().top;
            }"""
            )
            page.evaluate(
                """() => {
                const next = structuredClone(window.D);
                next.version = String(Number(next.version || 0) + 1);
                next.discussions.push({
                    id: 105,
                    author: 'agent',
                    origin: 'human',
                    anchor: {path: null, side: null, start: null, end: null},
                    text: 'Сдвиг выше экрана одновременно с правкой patch\\n\\nСтрока A\\n\\nСтрока B',
                    status: 'open',
                    replies: [],
                });
                const botF = next.files.find(f => f.new === 'src/bottom.py');
                botF.key = 'bot-v2';
                botF.patch = botF.patch.replace('@@ -0,0 +1,49 @@', '@@ -0,0 +1,50 @@') + '+bot_live_added = 500\\n';
                window.rebuild(next);
            }"""
            )
            open_patch_check = page.evaluate(
                """() => {
                const botCard = document.querySelector('[data-file-card][data-path="src/bottom.py"]');
                const diffView = botCard.querySelector('[data-diff-view]');
                return {
                    botSame: botCard === window.__botCard,
                    minHeight: diffView.style.minHeight,
                    hasNewLine: (diffView.textContent || '').includes('bot_live_added = 500'),
                    cardTop: botCard.getBoundingClientRect().top,
                };
            }"""
            )
            self.assertTrue(open_patch_check["botSame"])
            self.assertEqual(open_patch_check["minHeight"], "")
            self.assertTrue(open_patch_check["hasNewLine"])
            self.assertLess(abs(open_patch_check["cardTop"] - card_top_before), 2.0)

            # 5. На узком/среднем окне появление и исчезновение #thinking не меняет высоту #barhost
            page.set_viewport_size({"width": 1150, "height": 800})
            bar_without = page.evaluate("() => document.getElementById('barhost').offsetHeight")
            page.evaluate(
                """() => {
                const next = structuredClone(window.D);
                next.version = String(Number(next.version || 0) + 1);
                next.delivered = 999;
                for (const id of [201, 202, 203, 204, 205]) {
                    next.discussions.push({
                        id,
                        author: 'human',
                        origin: 'human',
                        anchor: {path: null, side: null, start: null, end: null},
                        text: 'Вопрос ' + id,
                        state: 'ok',
                        status: 'open',
                        replies: [],
                    });
                }
                window.rebuild(next);
            }"""
            )
            page.wait_for_selector("#thinking", state="visible")
            bar_with = page.evaluate("() => document.getElementById('barhost').offsetHeight")
            self.assertEqual(bar_with, bar_without)
            page.evaluate(
                """() => {
                const next = structuredClone(window.D);
                next.version = String(Number(next.version || 0) + 1);
                for (const id of [201, 202, 203, 204, 205]) {
                    const disc = next.discussions.find(d => d.id === id);
                    disc.replies = [{id: id + 100, author: 'agent', text: 'Ответ', reply_to: id}];
                }
                window.rebuild(next);
            }"""
            )
            page.wait_for_selector("#thinking", state="hidden")
            bar_after = page.evaluate("() => document.getElementById('barhost').offsetHeight")
            self.assertEqual(bar_after, bar_without)

            page.close()
            self.assertEqual(errors, [])

    def test_thread_cards_grouping_and_live_sync_order(self):
        with self.serve() as url:
            page = self._context.new_page()
            page.route(
                "**/alive",
                lambda route: route.fulfill(
                    status=200, content_type="application/json", body='{"listening": true, "delivered": 100}'
                ),
            )
            errors = []
            page.on("pageerror", lambda e: errors.append(str(e)))
            page.goto(url, wait_until="load")
            page.wait_for_selector("#root [data-file-card][data-drawn]")
            app_sel = '[data-file-card][data-path="src/app.py"]'

            # 1. Сначала под строкой 2 стоит только аннотация #68; затем приходит тред #67 с ответом #69
            #    и в «Общих» добавляется обновлённое summary #70 поверх более раннего вопроса #65
            page.evaluate(
                """() => {
                const next = structuredClone(window.D);
                next.version = '10';
                next.delivered = 100;
                next.discussions = [
                    {
                        id: 68,
                        author: 'agent',
                        origin: 'annotation',
                        anchor: {path: 'src/app.py', side: 'new', start: 2, end: 2},
                        text: 'Аннотация 68',
                        status: 'open',
                        replies: [],
                    },
                ];
                window.rebuild(next);
            }"""
            )
            page.wait_for_selector(f'{app_sel} [data-thread-card]:has-text("Аннотация 68")')
            page.evaluate(
                """() => {
                window.__row68 = document.querySelector('[data-file-card][data-path="src/app.py"] [data-cmt-row][data-sent]:not([data-ghost])');
            }"""
            )

            page.evaluate(
                """() => {
                const next = structuredClone(window.D);
                next.version = '11';
                next.delivered = 100;
                next.discussions = [
                    {
                        id: 70,
                        author: 'agent',
                        origin: 'annotation_summary',
                        anchor: {path: null, side: null, start: null, end: null},
                        text: 'Обновлённое summary',
                        status: 'open',
                        replies: [],
                    },
                    {
                        id: 65,
                        author: 'human',
                        origin: 'human_question',
                        anchor: {path: null, side: null, start: null, end: null},
                        text: 'Ранний общий вопрос',
                        state: 'ok',
                        status: 'open',
                        replies: [],
                    },
                    {
                        id: 68,
                        author: 'agent',
                        origin: 'annotation',
                        anchor: {path: 'src/app.py', side: 'new', start: 2, end: 2},
                        text: 'Аннотация 68',
                        status: 'open',
                        replies: [],
                    },
                    {
                        id: 67,
                        author: 'human',
                        origin: 'human_question',
                        anchor: {path: 'src/app.py', side: 'new', start: 2, end: 2},
                        text: 'Замечание 67',
                        state: 'ok',
                        status: 'open',
                        replies: [{id: 69, author: 'agent', text: 'Ответ 69', reply_to: 67}],
                    },
                ];
                window.rebuild(next);
            }"""
            )
            page.wait_for_selector(f'{app_sel} [data-thread-card]:has-text("Ответ 69")')

            state = page.evaluate(
                """() => {
                const app = document.querySelector('[data-file-card][data-path="src/app.py"]');
                const rows = [...app.querySelectorAll('[data-cmt-row][data-sent]:not([data-ghost])')];
                const cards = rows.map(r => ({
                    sameAs68: r === window.__row68,
                    hasCard: !!r.querySelector('[data-thread-card]'),
                    nums: [...r.querySelectorAll('[data-msg-num]')].map(n => n.textContent),
                }));
                const generalCards = [...document.querySelectorAll('#general [data-thread-card]')].map(c =>
                    [...c.querySelectorAll('[data-msg-num]')].map(n => n.textContent)
                );
                return {cards, generalCards};
            }"""
            )
            # Под строкой две отдельные карточки в порядке корней [#67, #68]; внутри #67 лежат #67 и #69,
            # а DOM-строка нетронутого треда #68 не пересоздалась
            self.assertEqual(
                state["cards"],
                [
                    {"sameAs68": False, "hasCard": True, "nums": ["#67", "#69"]},
                    {"sameAs68": True, "hasCard": True, "nums": ["#68"]},
                ],
            )
            # В «Общих» карточки тоже идут по #N корня: #65 выше обновлённого summary #70
            self.assertEqual(state["generalCards"], [["#65"], ["#70"]])

            page.close()
            self.assertEqual(errors, [])

    def test_line_comment_button(self):
        """Кнопка 💬 у номера строки открывает форму к строке целиком в разборе и вычитке, но не в экспорте."""

        def row_of(p, card, side, n):
            return p.locator(
                f"{card} [data-diff-pane='{side}'] tr[data-diff-row]:has(> td.d2h-code-side-linenumber:text-is('{n}'))"
            )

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
            app_sel = '[data-file-card][data-path="src/app.py"]'
            page.wait_for_selector(f"{app_sel} [data-diff-pane='new'] [data-diff-row]")

            # На строке заголовка ханка кнопки нет, а текст ячейки номера на строке кода остаётся чистым числом
            info_btns = page.locator(f"{app_sel} tr:has(> td.d2h-info) [data-line-ask]").count()
            self.assertEqual(info_btns, 0)

            new_row2 = row_of(page, app_sel, "new", 2)
            num_cell = new_row2.locator("td.d2h-code-side-linenumber")
            self.assertEqual((num_cell.text_content() or "").strip(), "2")

            width_before = num_cell.bounding_box()["width"]
            btn = new_row2.locator("[data-line-ask]")
            self.assertEqual(btn.count(), 1)
            # До наведения кнопка скрыта и не перехватывает клики
            before_style = btn.evaluate(
                "el => ({op: getComputedStyle(el).opacity, pe: getComputedStyle(el).pointerEvents})"
            )
            self.assertEqual(before_style["op"], "0")
            self.assertEqual(before_style["pe"], "none")

            # При наведении на строку кнопка появляется, ширина колонки номера не меняется
            new_row2.hover()
            after_style = btn.evaluate(
                "el => ({op: getComputedStyle(el).opacity, pe: getComputedStyle(el).pointerEvents})"
            )
            self.assertGreater(float(after_style["op"]), 0.5)
            self.assertEqual(after_style["pe"], "auto")
            self.assertAlmostEqual(num_cell.bounding_box()["width"], width_before, delta=0.5)

            # Клик по цифре номера (правый край ячейки, мимо кнопки) не открывает форму
            box = num_cell.bounding_box()
            page.mouse.click(box["x"] + box["width"] - 4, box["y"] + box["height"] / 2)
            self.assertFalse(page.locator("#ask").is_visible())

            # Клик по самой кнопке сразу открывает форму без промежуточной кнопки #ask-btn и подсвечивает строку
            new_row2.hover()
            btn.click()
            self.assertTrue(page.locator("#ask").is_visible())
            self.assertFalse(page.locator("#ask-btn").is_visible())
            self.assertEqual(new_row2.get_attribute("data-picked"), "1")
            self.assertEqual(page.locator("#ask [data-ask-where]").text_content(), "src/app.py new:2")
            self.assertIn("return 200", page.locator("#ask pre").text_content() or "")
            self.assertTrue(page.locator('#ask [data-a="delete-selection"]').is_visible())

            # Пустая форма переключается по клику на другую строку (левая сторона old:1)
            old_row1 = row_of(page, app_sel, "old", 1)
            old_row1.hover()
            old_row1.locator("[data-line-ask]").click()
            self.assertEqual(page.locator("#ask [data-ask-where]").text_content(), "src/app.py old:1")
            self.assertIsNone(new_row2.get_attribute("data-picked"))
            self.assertEqual(old_row1.get_attribute("data-picked"), "1")

            # С набранным черновиком клик по другой строке не теряет текст и не переключает якорь
            page.locator("#ask [data-ask-input]").fill("Черновик к old:1")
            new_row2.hover()
            btn.click()
            self.assertEqual(page.locator("#ask [data-ask-where]").text_content(), "src/app.py old:1")
            self.assertEqual(page.locator("#ask [data-ask-input]").input_value(), "Черновик к old:1")

            # Отправка сообщения создаёт тред на всю строку без start_col/end_col
            page.locator("#ask [data-a='send']").click()
            page.wait_for_selector(f'{app_sel} [data-thread-card]:has-text("Черновик к old:1")')
            items = catalog.Journal(self.review).human_messages()
            sent = [d for d in items if d.get("text") == "Черновик к old:1"]
            self.assertEqual(len(sent), 1)
            self.assertEqual(sent[0]["side"], "old")
            self.assertEqual(sent[0]["start"], 1)
            self.assertEqual(sent[0]["end"], 1)
            self.assertNotIn("start_col", sent[0])
            self.assertNotIn("end_col", sent[0])

            # На строке-заполнителе без номера (в docs/guide.md слева) кнопок нет
            doc_sel = '[data-file-card][data-path="docs/guide.md"]'
            empty_btns = page.locator(f"{doc_sel} td.d2h-code-side-emptyplaceholder [data-line-ask]").count()
            self.assertEqual(empty_btns, 0)

            page.close()
            self.assertEqual(errors, [])

        # В вычитке: справа (исходник) кнопка работает, слева (рендер) кнопок нет
        doc_data = page_mod.page_data(self.review)
        doc_data["live"] = {"doc": True}
        page, errors = self.open_static_page(doc_data, "doc_line_ask.html")
        doc_sel = '[data-file-card][data-path="docs/guide.md"]'
        page.wait_for_selector(f"{doc_sel} [data-doc-row] [data-doc-cell]")
        self.assertEqual(page.locator(f"{doc_sel} [data-diff-pane='old'] [data-line-ask]").count(), 0)
        doc_row1 = row_of(page, doc_sel, "new", 1)
        doc_row1.hover()
        doc_row1.locator("[data-line-ask]").click()
        self.assertTrue(page.locator("#ask").is_visible())
        self.assertEqual(page.locator("#ask [data-ask-where]").text_content(), "docs/guide.md new:1")
        page.close()
        self.assertEqual(errors, [])

        # В экспортированной странице кнопок нет
        exp_data = page_mod.page_data(self.review)
        exp_data["exported"] = True
        page, errors = self.open_static_page(exp_data, "exp_line_ask.html")
        page.wait_for_selector(f"{app_sel} [data-diff-pane='new'] [data-diff-row]")
        self.assertEqual(page.locator("[data-line-ask]").count(), 0)
        page.close()
        self.assertEqual(errors, [])

    def test_reanalyze_refreshes_clears_threads_keeps_groups_scroll_and_viewed(self):
        """Нажатие «Заново» снимает свежий Снимок, очищает Треды и сохраняет Группы чтения."""
        # Добавляем вопрос агента, ответ человека и статус «решено» поверх базовой аннотации
        q = self.journal.add_question("Вопрос агента?")
        self.journal.add_human_message({"thread": q["id"], "text": "Ответ человека"})
        catalog.set_status(self.review, 3, "resolved")

        with self.serve() as url:
            page = self._context.new_page()
            try:
                page.route(
                    "**/alive",
                    lambda route: route.fulfill(
                        status=200, content_type="application/json", body='{"listening": true, "delivered": 10}'
                    ),
                )
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(url, wait_until="load")
                page.wait_for_selector("#root [data-file-card][data-drawn]")

                # Отмечаем docs/guide.md как «просмотрен» и прокручиваем страницу вниз
                guide_sel = '[data-file-card][data-path="docs/guide.md"]'
                page.click(f"{guide_sel} [data-viewed-toggle]")
                page.wait_for_function("(sel) => !document.querySelector(sel).hasAttribute('data-open')", arg=guide_sel)
                page.evaluate(
                    "() => { const pad = document.createElement('div'); pad.style.height = '2000px'; document.body.append(pad); }"
                )
                page.evaluate("() => window.scrollTo(0, 450)")
                before_scroll = page.evaluate("() => window.scrollY")
                self.assertGreater(before_scroll, 0)

                # Свежая правка в рабочем дереве до нажатия «Заново»
                self.write("src/app.py", "def f():\n    return 999\n")

                with page.expect_response(
                    lambda r: (
                        r.request.method == "POST"
                        and r.url.rstrip("/").endswith("/message")
                        and "reanalyze" in (r.request.post_data or "")
                    )
                ) as accepted:
                    page.click('#barhost [data-a="reanalyze"]')
                    page.click('[data-a="reanalyze-confirm"] button.btn-error')
                self.assertIsInstance(accepted.value.json().get("id"), int)
                # Ждём применения обновлённых данных страницы (очистка summary и тредов происходит сразу)
                page.wait_for_function("() => (window.D?.discussions || []).length === 0")

                # Свежий снимок рабочего дерева попал на страницу
                app_patch = page.evaluate("() => (window.D.files.find(f => f.new === 'src/app.py') || {}).patch || ''")
                self.assertIn("999", app_patch)

                # Все прежние треды, summary, описания групп и статусы «решено» очищены
                self.assertEqual(page.evaluate("() => window.D.ann.summary"), "")
                self.assertEqual(page.evaluate("() => window.D.discussions"), [])
                self.assertEqual(catalog.read_resolved(self.review), {})

                # Прежние группы чтения сохранены с ролями и заметками, описание очищено
                groups = page.evaluate("() => window.D.ann.groups")
                self.assertEqual([g["title"] for g in groups], ["Основное"])
                self.assertEqual(groups[0].get("description", ""), "")
                files_info = page.evaluate(
                    "() => window.D.ann.groups[0].files.map(x => [window.D.files[x.file].new, x.role, x.note])"
                )
                self.assertEqual(
                    files_info,
                    [
                        ["src/app.py", "read", "проверь `f()`"],
                        ["docs/guide.md", "read", ""],
                        ["src/extra.py", "same", "повторяет src/app.py"],
                    ],
                )

                # Прокрутка осталась на месте, а «просмотрен» перенёсся по пути файла
                self.assertGreater(page.evaluate("() => window.scrollY"), 0)
                self.assertFalse(
                    page.evaluate("(sel) => document.querySelector(sel).hasAttribute('data-open')", guide_sel)
                )

                # Индикатор «Агент разбирает заново» виден, а кнопка «Заново» заблокирована
                self.assertTrue(page.evaluate("() => Boolean(window.D.reanalyzing)"))
                self.assertFalse(page.locator("#thinking").is_hidden())
                self.assertIn("разбирает заново", page.locator("#thinking").text_content() or "")
                self.assertTrue(page.locator('#barhost [data-a="reanalyze"]').is_disabled())
                self.assertEqual(errors, [])
            finally:
                page.close()

    def test_reanalyze_indicator_and_button_lock_survive_reload(self):
        """Перезагрузка страницы при активном повторном разборе сохраняет индикатор и блокировку Кнопки «Заново»."""
        with self.serve() as url:
            page = self._context.new_page()
            try:
                page.route(
                    "**/alive",
                    lambda route: route.fulfill(
                        status=200, content_type="application/json", body='{"listening": true, "delivered": 10}'
                    ),
                )
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(url, wait_until="load")
                page.wait_for_selector("#root [data-file-card][data-drawn]")

                with page.expect_response(
                    lambda r: (
                        r.request.method == "POST"
                        and r.url.rstrip("/").endswith("/message")
                        and "reanalyze" in (r.request.post_data or "")
                    )
                ) as accepted:
                    page.click('#barhost [data-a="reanalyze"]')
                    page.click('[data-a="reanalyze-confirm"] button.btn-error')
                self.assertIsInstance(accepted.value.json().get("id"), int)

                # Перезагрузка страницы (F5)
                page.reload(wait_until="load")
                page.wait_for_selector("#root [data-file-card][data-drawn]")

                self.assertTrue(page.evaluate("() => Boolean(window.D.reanalyzing)"))
                self.assertFalse(page.locator("#thinking").is_hidden())
                self.assertIn("разбирает заново", page.locator("#thinking").text_content() or "")
                self.assertTrue(page.locator('#barhost [data-a="reanalyze"]').is_disabled())
                self.assertEqual(errors, [])
            finally:
                page.close()

    def test_new_groups_replace_previous_and_finish_reanalyze_waiting(self):
        """Новые Группы чтения в Аннотации заменяют прежние и завершают ожидание повторного разбора."""
        with self.serve() as url:
            page = self._context.new_page()
            try:
                page.route(
                    "**/alive",
                    lambda route: route.fulfill(
                        status=200, content_type="application/json", body='{"listening": true, "delivered": 10}'
                    ),
                )
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(url, wait_until="load")
                page.wait_for_selector("#root [data-file-card][data-drawn]")

                with page.expect_response(
                    lambda r: (
                        r.request.method == "POST"
                        and r.url.rstrip("/").endswith("/message")
                        and "reanalyze" in (r.request.post_data or "")
                    )
                ) as accepted:
                    page.click('#barhost [data-a="reanalyze"]')
                    page.click('[data-a="reanalyze-confirm"] button.btn-error')
                self.assertIsInstance(accepted.value.json().get("id"), int)
                page.wait_for_selector("#thinking:not([hidden])")

                # Промежуточный annotate без groups (только summary) не завершает ожидание и не даёт тост
                client_mod.post_server(
                    self.review, "annotate", {"ops": [{"op": "summary", "text": "Промежуточное резюме"}]}
                )
                page.wait_for_function("() => window.D?.ann?.summary === 'Промежуточное резюме'")
                self.assertFalse(page.locator("#thinking").is_hidden())
                self.assertTrue(page.locator('#barhost [data-a="reanalyze"]').is_disabled())
                self.assertNotIn("Разбор обновлён", page.locator("#toast").text_content() or "")

                # Новые groups завершают повторный разбор и заменяют прежние
                new_ops = [
                    {
                        "op": "groups",
                        "groups": [
                            {
                                "title": "Обновлённое",
                                "description": "Новое описание",
                                "files": [
                                    {"path": "src/app.py", "role": "read"},
                                    {"path": "docs/guide.md", "role": "read"},
                                    {"path": "src/extra.py", "role": "same", "note": "повторяет src/app.py"},
                                ],
                            }
                        ],
                    }
                ]
                client_mod.post_server(self.review, "annotate", {"ops": new_ops})
                page.wait_for_function("() => (window.D?.ann?.groups || []).some(g => g.title === 'Обновлённое')")
                self.assertEqual([g["title"] for g in page.evaluate("() => window.D.ann.groups")], ["Обновлённое"])
                self.assertFalse(page.evaluate("() => Boolean(window.D.reanalyzing)"))
                self.assertTrue(page.locator("#thinking").is_hidden())
                self.assertFalse(page.locator('#barhost [data-a="reanalyze"]').is_disabled())
                self.assertIn("Разбор обновлён", page.locator("#toast").text_content() or "")
                self.assertEqual(errors, [])
            finally:
                page.close()

    def test_reanalyze_unlocks_button_and_hides_thinking_when_agent_stops_listening(self):
        """Переход Агента в состояние «не ждёт» разблокирует Кнопку «Заново» и скрывает индикатор разбора."""
        listening = True

        with self.serve() as url:
            page = self._context.new_page()
            try:
                page.route(
                    "**/alive",
                    lambda route: route.fulfill(
                        status=200,
                        content_type="application/json",
                        body=json.dumps({"listening": listening, "delivered": 10}),
                    ),
                )
                errors = []
                page.on("pageerror", lambda e: errors.append(str(e)))
                page.goto(url, wait_until="load")
                page.wait_for_selector("#root [data-file-card][data-drawn]")

                with page.expect_response(
                    lambda r: (
                        r.request.method == "POST"
                        and r.url.rstrip("/").endswith("/message")
                        and "reanalyze" in (r.request.post_data or "")
                    )
                ) as accepted:
                    page.click('#barhost [data-a="reanalyze"]')
                    page.click('[data-a="reanalyze-confirm"] button.btn-error')
                self.assertIsInstance(accepted.value.json().get("id"), int)
                page.wait_for_selector("#thinking:not([hidden])")
                self.assertTrue(page.locator('#barhost [data-a="reanalyze"]').is_disabled())

                # Агент перестал слушать: следующий heartbeat снимает блокировку и индикатор
                listening = False
                page.wait_for_function(
                    "() => !document.querySelector('#barhost [data-a=\"reanalyze\"]').disabled"
                    " && document.querySelector('#thinking').hidden",
                    timeout=12000,
                )
                self.assertNotIn("Разбор обновлён", page.locator("#toast").text_content() or "")
                self.assertEqual(errors, [])
            finally:
                page.close()


if __name__ == "__main__":
    unittest.main()
