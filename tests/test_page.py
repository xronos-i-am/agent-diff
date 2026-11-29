"""Сборка страницы: логика ханков встроена в шаблон, а данные разбора замены не задевают.
Контракт с механикой: страница знает каждую категорию, которую выдаёт разбор."""

import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SKILL = os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff")
sys.path.insert(0, os.path.join(SKILL, "scripts"))
import annotate
import catalog
import mechanics
import page


def asset(name):
    with open(os.path.join(SKILL, "assets", name)) as f:
        return f.read()


# Код страницы лежит отдельными файлами, чтобы его видели линтеры, а build_page встраивает их в шаблон
ASSETS = [os.path.basename(f) for f in page.EMBEDDED.values()]


class BuildPage(unittest.TestCase):
    def build(self, patch, title="t"):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        with open(os.path.join(tmp, "map.json"), "w") as f:
            json.dump(
                {
                    "title": title,
                    "files": [{"status": "M", "old": "a", "new": "a", "category": "read", "patch": patch, "key": "k"}],
                },
                f,
            )
        return page.build_page(tmp)

    def test_external_threads_reach_static_page(self):
        """Импортированный тред PR/MR попадает в данные и в статический HTML, а не только на живой странице."""
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        files = [
            {"status": "M", "old": "a", "new": "a", "category": "read", "patch": "@@ -1 +1 @@\n-a\n+b\n", "key": "k"}
        ]
        catalog.write_analysis(
            tmp, {"title": "t", "root": "/secret/repo", "files": files, "review": {"kind": "pr", "number": 1}}, "", ""
        )
        catalog.write_threads(
            tmp,
            [
                {
                    "external_id": "gh:PRRT_1",
                    "source": "github",
                    "url": "https://github.com/o/r/pull/1#c1",
                    "path": "a",
                    "side": "new",
                    "line": 1,
                    "outdated": False,
                    "resolved_externally": False,
                    "messages": [{"id": "1", "author": "rev", "body": "почему?", "created_at": "", "url": ""}],
                }
            ],
        )
        data = page.page_data(tmp)
        [thread] = data["discussions"]
        self.assertEqual(thread["id"], "gh:PRRT_1")
        self.assertEqual(thread["external"]["messages"][0]["body"], "почему?")
        self.assertNotIn("root", data)
        html = page.build_page(tmp)
        self.assertIn("gh:PRRT_1", html)
        self.assertIn("почему?", html)
        # Локальный путь репозитория остаётся в map.json, но не уезжает ни на страницу, ни в сохранённую копию
        self.assertNotIn("/secret/repo", html)

    def test_page_code_is_embedded_once(self):
        html = self.build("")
        for name in ASSETS:
            self.assertEqual(html.count(asset(name)), 1, name)
            self.assertNotIn(f'src="{name}', html)
            self.assertNotIn(f'href="{name}', html)

    def test_data_keeps_placeholder_text(self):
        """Дифф самой страницы несёт заглушки в данных: замена их не трогает."""
        patch = "".join(f"+{p}\n" for p in ("__PAGE_JS__", "__PAGE_CSS__", "__TITLE__", "__DATA__"))
        html = self.build(patch)
        data = json.loads(
            re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.DOTALL).group(1)
        )
        self.assertEqual(data["files"][0]["patch"], patch)
        for name in ASSETS:
            self.assertEqual(html.count(asset(name)), 1, name)

    def test_title_keeps_placeholder_text(self):
        """Заглушка в заголовке MR остаётся текстом: вставленный заголовок повторно не разбирается."""
        html = self.build("", title="__DATA__ и __PAGE_JS__")
        self.assertIn("<title>__DATA__ и __PAGE_JS__</title>", html)
        self.assertEqual(html.count(asset("page.js")), 1)

    def test_import_map_covers_page_imports(self):
        """Карта CDN покрывает каждый внешний импорт страницы: новая библиотека без записи падает здесь."""
        with open(os.path.join(SKILL, "assets", "page.js")) as f:
            js = f.read()
        with open(os.path.join(SKILL, "assets", "importmap.json")) as f:
            imports = json.load(f)["imports"]
        specifiers = set(re.findall(r'from"([^"]+)"', js))
        self.assertTrue(specifiers)
        self.assertEqual(specifiers - set(imports), set())

    def test_page_embeds_cdn_map_and_styles(self):
        """Внешние импорты страницы идут через карту CDN, а стили — отдельными <link> с no-referrer."""
        html = self.build("")
        self.assertIn('<meta name="referrer" content="no-referrer">', html)
        self.assertIn('<script type="importmap">', html)
        self.assertIn('rel="stylesheet" href="https://cdn.jsdelivr.net/', html)


class Categories(unittest.TestCase):
    def test_page_titles_every_category(self):
        with open(os.path.join(os.path.dirname(__file__), "..", "frontend", "src", "page.ts")) as f:
            table = re.search(r"const CATEGORY\b[^=]*=\s*\{(.*?)\};", f.read(), re.DOTALL).group(1)
        self.assertEqual(sorted(re.findall(r"(\w+): '", table)), sorted(mechanics.CATEGORIES))

    def test_classify_refuses_unknown_category(self):
        """Ключ мимо CATEGORIES падает на разборе: сверка выше не отстаёт от classify."""
        e = mechanics.Entry("A", None, "a", None)
        e.binary = True
        with mock.patch.object(mechanics, "CATEGORIES", ("read",)), self.assertRaises(KeyError):
            mechanics.classify("", [e], "", "", False)


class SectionTitles(unittest.TestCase):
    """Названия разделов тредов отдаёт сервер: страница их в коде не держит."""

    def test_page_data_names_every_section(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        catalog.write_analysis(d, {"title": "t", "files": []}, "", "")
        data = page.page_data(d)
        self.assertEqual(sorted(data["titles"]), ["general", "group", "out"])
        self.assertTrue(all(data["titles"].values()))

    def test_page_data_points_feedback_button_at_issue_form(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        catalog.write_analysis(d, {"title": "t", "files": []}, "", "")
        data = page.page_data(d)
        self.assertEqual(
            data["feedback"],
            "https://github.com/xronos-i-am/agent-diff/issues/new?template=feedback.md&labels=feedback",
        )

    def test_page_data_points_repo_button_at_repository(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        catalog.write_analysis(d, {"title": "t", "files": []}, "", "")
        data = page.page_data(d)
        self.assertEqual(data["feedback_repo"], "https://github.com/xronos-i-am/agent-diff")


class WindowCmd(unittest.TestCase):
    """Окно страницы на каждой платформе: sys.platform и shutil.which подменены, и тест идёт на любой машине."""

    CHROME_APP = page.MAC_CHROMES[0]

    def cmd(self, platform, found):
        with (
            mock.patch.object(sys, "platform", platform),
            mock.patch.object(shutil, "which", lambda name: name if name in found else None),
        ):
            return page.window_cmd("http://x/")

    def test_linux_prefers_chrome_from_path(self):
        cmd = self.cmd("linux", {"chromium", "xdg-open"})
        self.assertEqual(cmd[0], "chromium")
        self.assertEqual(cmd[-1], "--app=http://x/")

    def test_linux_without_chrome_uses_xdg_open(self):
        self.assertEqual(self.cmd("linux", {"xdg-open"}), ["xdg-open", "http://x/"])

    def test_linux_never_uses_open(self):
        with mock.patch("builtins.print"):
            self.assertIsNone(self.cmd("linux", {"open", self.CHROME_APP}))

    def test_macos_finds_chrome_app(self):
        cmd = self.cmd("darwin", {self.CHROME_APP, "open"})
        self.assertEqual(cmd[0], self.CHROME_APP)
        self.assertEqual(cmd[-1], "--app=http://x/")

    def test_macos_finds_chromium_app(self):
        self.assertEqual(self.cmd("darwin", {page.MAC_CHROMES[1], "open"})[0], page.MAC_CHROMES[1])

    def test_macos_without_chrome_uses_open(self):
        self.assertEqual(self.cmd("darwin", {"open"}), ["open", "http://x/"])

    def test_macos_ignores_xdg_open(self):
        with mock.patch("builtins.print") as out:
            self.assertIsNone(self.cmd("darwin", {"xdg-open"}))
        self.assertIn("open", out.call_args.args[0])


class LimitGenerated(unittest.TestCase):
    def data(self, anchor):
        out = ["diff --git a/x.lock b/x.lock", "--- a/x.lock", "+++ b/x.lock"]
        for k in range(10):
            n = 100 * k + 1
            out += [f"@@ -{n},0 +{n},5 @@", *(f"+l{n + i}" for i in range(5))]
        generated = {"category": "generated", "old": "x.lock", "new": "x.lock", "patch": "\n".join(out), "lines": ["a"]}
        read = {"category": "read", "old": "a.py", "new": "a.py", "patch": "\n".join(out), "lines": ["a"]}
        return {"files": [generated, read], "discussions": [{"anchor": anchor}]}

    def test_trims_only_generated_and_keeps_anchored_hunk(self):
        with mock.patch.object(page, "GENERATED_PATCH_LINES", 15):
            data = self.data({"path": "x.lock", "side": "new", "start": 902, "end": 902})
            page.limit_generated(data)
        gen, read = data["files"]
        self.assertIn("+l902", gen["patch"])
        self.assertEqual(gen["patch"].count("\n@@ "), 3)
        self.assertEqual(gen["truncated"]["hunks"], 7)
        self.assertEqual(gen["lines"], [])
        self.assertNotIn("truncated", read)
        self.assertNotIn("key", read)
        self.assertEqual(read["lines"], ["a"])

    def test_key_follows_anchors(self):
        keys = []
        for anchor in (
            {"path": "x.lock", "side": "new", "start": 2, "end": 2},
            {"path": "x.lock", "side": "new", "start": 902, "end": 902},
        ):
            with mock.patch.object(page, "GENERATED_PATCH_LINES", 15):
                data = self.data(anchor)
                page.limit_generated(data)
            keys.append(data["files"][0]["key"])
        self.assertNotEqual(keys[0], keys[1])


class Themes(unittest.TestCase):
    def groups(self, *themes):
        return [{"title": f"g{i}", "theme": t, "files": []} for i, t in enumerate(themes)]

    def test_adjacent_groups_of_one_theme_are_fine(self):
        self.assertEqual(annotate._scattered_themes(self.groups("a", "a", "b", "", "")), [])

    def test_themeless_groups_are_never_scattered(self):
        self.assertEqual(annotate._scattered_themes(self.groups("", "a", "", "")), [])

    def test_scattered_theme_is_named(self):
        (w,) = annotate._scattered_themes(self.groups("a", "b", "a"))
        self.assertIn("«a»", w)


if __name__ == "__main__":
    unittest.main()
