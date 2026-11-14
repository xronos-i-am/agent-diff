"""Маркетплейс Claude Code в этом репозитории отдаёт скилл из единственного источника — .apm/skills/agent-diff/."""

import json
import os
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SOURCE = ".apm/skills/agent-diff"
READ_SOURCE = ".apm/skills/agent-diff-read"
REVIEW_SOURCE = ".apm/skills/agent-diff-review"
SETUP_SOURCE = ".apm/skills/agent-diff-setup"


class Marketplace(unittest.TestCase):
    def setUp(self):
        with open(os.path.join(ROOT, ".claude-plugin", "marketplace.json"), encoding="utf-8") as f:
            self.plugins = json.load(f)["plugins"]

    def test_plugin_serves_the_apm_source(self):
        (plugin,) = self.plugins
        self.assertEqual(plugin["source"], "./")
        self.assertEqual(
            plugin["skills"], ["./" + SOURCE, "./" + READ_SOURCE, "./" + REVIEW_SOURCE, "./" + SETUP_SOURCE]
        )
        for source in (SOURCE, READ_SOURCE, REVIEW_SOURCE, SETUP_SOURCE):
            self.assertTrue(os.path.isfile(os.path.join(ROOT, source, "SKILL.md")))

    def test_read_and_review_skills_have_only_skill_file_and_sample(self):
        # Скрипты, сервер и страница общие с agent-diff: свои у вычитки и ревью разошлись бы с ними
        for source in (READ_SOURCE, REVIEW_SOURCE):
            self.assertEqual(sorted(os.listdir(os.path.join(ROOT, source))), ["SKILL.md", "assets"])
            self.assertEqual(os.listdir(os.path.join(ROOT, source, "assets")), ["rules.md"])

    def test_marketplace_declares_no_version_of_its_own(self):
        # Второй номер версии в маркетплейсе разошёлся бы с apm.yml, который поднимает make release;
        # без него Claude Code берёт версией плагина коммит
        for plugin in self.plugins:
            self.assertNotIn("version", plugin)

    def test_no_copy_of_the_skill_is_published(self):
        self.assertFalse(os.path.exists(os.path.join(ROOT, "skills")))


if __name__ == "__main__":
    unittest.main()
