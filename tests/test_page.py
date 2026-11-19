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
SKILL = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff")
sys.path.insert(0, os.path.join(SKILL, "scripts"))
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
        return page.build_page(tmp)[0]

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
        data, _ = page.page_data(d)
        self.assertEqual(sorted(data["titles"]), ["general", "group", "out"])
        self.assertTrue(all(data["titles"].values()))

    def test_page_data_points_feedback_button_at_issue_form(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        catalog.write_analysis(d, {"title": "t", "files": []}, "", "")
        data, _ = page.page_data(d)
        self.assertEqual(
            data["feedback"],
            "https://github.com/xronos-i-am/agent-diff/issues/new?template=feedback.md&labels=feedback",
        )


class AnnotationsShape(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        self.ann_file = catalog.annotations_file(self.dir)
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")

    def check_fails(self, raw, *parts):
        with open(self.ann_file, "w") as f:
            f.write(raw if isinstance(raw, str) else json.dumps(raw))
        with self.assertRaises(ValueError) as e:
            page.load_annotations(self.dir, [])
        msg = str(e.exception)
        self.assertIn(self.ann_file, msg)
        self.assertIn("; ", msg)
        for p in parts:
            self.assertIn(p, msg)

    def test_broken_json_names_file_and_line(self):
        self.check_fails('{"summary":\n', "строка 2")

    def test_invalid_shapes_raise_value_error_with_path_and_record_index(self):
        self.check_fails([], "корень: ожидался object")
        self.check_fails({"summary": "", "groups": [], "comments": "x"}, "comments: ожидался array")
        self.check_fails({"summary": "", "groups": [], "comments": [{"path": "a"}, 1]}, "comments[1]")
        self.check_fails({"summary": "", "groups": [1]}, "groups[0]")
        self.check_fails({"summary": "", "groups": [{"title": "", "files": [1]}]}, "groups[0].files[0]")

    def test_file_in_two_groups_is_a_violation(self):
        raw = {
            "summary": "",
            "groups": [
                {"title": "a", "files": [{"path": "x.py"}]},
                {"title": "b", "files": [{"path": "x.py"}]},
            ],
        }
        with open(self.ann_file, "w") as f:
            json.dump(raw, f)
        with self.assertRaises(page.FormError) as e:
            page.load_annotations(self.dir, [])
        self.assertEqual(len(e.exception.lines), 1)
        self.assertIn("groups[1].files[0]", e.exception.lines[0])
        self.assertIn("уже в группе groups[0]", e.exception.lines[0])

    def test_all_violations_are_listed_with_place(self):
        bad = {"summary": 1, "groups": [{"title": "g", "files": [{"path": "a", "role": "x"}]}]}
        with open(self.ann_file, "w") as f:
            json.dump(bad, f)
        with self.assertRaises(page.FormError) as e:
            page.load_annotations(self.dir, [])
        self.assertEqual(len(e.exception.lines), 2)
        self.assertTrue(e.exception.lines[0].startswith("summary: "))
        self.assertTrue(e.exception.lines[1].startswith("groups[0].files[0].role: "))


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
    """Необязательное поле theme у группы: старая аннотация без него проходит, а разорванная тема — предупреждение."""

    def groups(self, *themes):
        return [{"title": f"g{i}", "theme": t, "files": []} for i, t in enumerate(themes)]

    def test_adjacent_groups_of_one_theme_are_fine(self):
        self.assertEqual(page.scattered_themes(self.groups("a", "a", "b", "", "")), [])

    def test_themeless_groups_are_never_scattered(self):
        self.assertEqual(page.scattered_themes(self.groups("", "a", "", "")), [])

    def test_scattered_theme_is_named(self):
        (w,) = page.scattered_themes(self.groups("a", "b", "a"))
        self.assertIn("«a»", w)

    def test_annotation_without_theme_renders_without_warnings(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        files = [{"status": "M", "old": "a", "new": "a", "category": "read", "patch": "", "key": "k", "lines": []}]
        with open(os.path.join(tmp, "map.json"), "w") as f:
            json.dump({"title": "t", "files": files, "head": "h"}, f)
        with open(os.path.join(tmp, "annotations.json"), "w") as f:
            json.dump({"summary": "s", "groups": [{"title": "g", "files": [{"path": "a"}]}]}, f)
        with mock.patch.object(catalog, "annotations_stale", return_value=False):
            ann, warnings = page.load_annotations(tmp, files)
        self.assertEqual(warnings, [])
        self.assertEqual(ann["groups"][0]["theme"], "")

    def test_theme_must_be_a_string(self):
        with self.assertRaises(ValueError):
            page.check_annotations("x", {"summary": "", "groups": [{"title": "", "files": [], "theme": 5}]})


class ReservedCommentId(unittest.TestCase):
    def test_comment_id_summary_is_reported_in_violations(self):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        catalog.write_analysis(
            tmp,
            {
                "title": "t",
                "head": "h",
                "files": [{"status": "M", "old": "a.py", "new": "a.py", "category": "read", "patch": "", "key": "k"}],
            },
            "",
            "",
        )
        with open(catalog.annotations_file(tmp), "w") as f:
            json.dump(
                {
                    "summary": "",
                    "groups": [{"title": "g", "files": [{"path": "a.py"}]}],
                    "comments": [{"id": "summary", "path": "a.py", "line": None, "text": "x"}],
                },
                f,
            )
        self.assertEqual(
            page.violations(tmp),
            ["comments[0].id: id summary зарезервирован для summary аннотации — дай комментарию другой id"],
        )


if __name__ == "__main__":
    unittest.main()
