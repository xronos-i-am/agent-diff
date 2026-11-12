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
        patch = "".join(
            f"+{p}\n" for p in ("__HUNKS__", "__TALK__", "__PAGE_JS__", "__PAGE_CSS__", "__TITLE__", "__DATA__")
        )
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


class Categories(unittest.TestCase):
    def test_page_titles_every_category(self):
        table = re.search(r"const CATEGORY = \{(.*?)\};", asset("page.js"), re.DOTALL).group(1)
        self.assertEqual(sorted(re.findall(r"(\w+): '", table)), sorted(mechanics.CATEGORIES))

    def test_classify_refuses_unknown_category(self):
        """Ключ мимо CATEGORIES падает на разборе: сверка выше не отстаёт от classify."""
        e = mechanics.Entry("A", None, "a", None)
        e.binary = True
        with mock.patch.object(mechanics, "CATEGORIES", ("read",)), self.assertRaises(KeyError):
            mechanics.classify("", [e], mechanics.Moved([], []), "", "", False)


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
        self.check_fails([], "не объект")
        self.check_fails({"comments": "x"}, "comments")
        self.check_fails({"comments": [{"path": "a"}, 1]}, "comments[1]")
        self.check_fails({"groups": [1]}, "groups[0]")
        self.check_fails({"groups": [{"files": [1]}]}, "groups[0].files[0]")


if __name__ == "__main__":
    unittest.main()
