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
import mechanics  # noqa: E402
import page  # noqa: E402


def asset(name):
    with open(os.path.join(SKILL, "assets", name)) as f:
        return f.read()


class BuildPage(unittest.TestCase):
    def build(self, patch):
        tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, tmp)
        with open(os.path.join(tmp, "map.json"), "w") as f:
            json.dump({"title": "t", "files": [{"status": "M", "old": "a", "new": "a", "category": "read",
                                                "patch": patch, "key": "k"}]}, f)
        return page.build_page(tmp)[0]

    def test_hunks_logic_is_embedded_once(self):
        html = self.build("")
        self.assertEqual(html.count(asset("hunks.js")), 1)
        self.assertNotIn("<script src=\"hunks", html)

    def test_data_keeps_placeholder_text(self):
        """Дифф самой страницы несёт заглушку в данных: замена её не трогает."""
        html = self.build("+__HUNKS__\n")
        data = json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>', html, re.S).group(1))
        self.assertEqual(data["files"][0]["patch"], "+__HUNKS__\n")
        self.assertEqual(html.count(asset("hunks.js")), 1)


class Categories(unittest.TestCase):
    def test_page_titles_every_category(self):
        table = re.search(r"const CATEGORY = \{(.*?)\};", asset("page.html"), re.S).group(1)
        self.assertEqual(sorted(re.findall(r"(\w+): '", table)), sorted(mechanics.CATEGORIES))

    def test_classify_refuses_unknown_category(self):
        """Ключ мимо CATEGORIES падает на разборе: сверка выше не отстаёт от classify."""
        e = mechanics.Entry("A", None, "a", None)
        e.binary = True
        with mock.patch.object(mechanics, "CATEGORIES", ("read",)), self.assertRaises(KeyError):
            mechanics.classify("", [e], mechanics.Moved([], []), "", "", False)


if __name__ == "__main__":
    unittest.main()
