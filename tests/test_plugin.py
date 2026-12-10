"""Манифесты прямой поставки: Claude Code, Gemini CLI и Codex отдают одни и те же исходники
из корневого skills/, а версии их манифестов совпадают с apm.yml, которую поднимает make release."""

import json
import os
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SKILLS = ("agent-diff", "agent-read-doc", "setup-agent-diff")
LEGACY_SKILL_NAMES = ("agent-diff-read", "agent-diff-review", "agent-diff-setup")


def load(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return json.load(f)


def apm_version():
    with open(os.path.join(ROOT, "apm.yml"), encoding="utf-8") as f:
        for line in f:
            if line.startswith("version:"):
                return line.split(":", 1)[1].strip()
    raise AssertionError("в apm.yml нет version")


class ClaudeMarketplace(unittest.TestCase):
    def setUp(self):
        self.plugins = load(".claude-plugin", "marketplace.json")["plugins"]

    def test_plugin_serves_the_skill_sources(self):
        (plugin,) = self.plugins
        self.assertEqual(plugin["source"], "./")
        self.assertEqual(plugin["skills"], ["./skills/" + source for source in SKILLS])
        for source in SKILLS:
            self.assertTrue(os.path.isfile(os.path.join(ROOT, "skills", source, "SKILL.md")))

    def test_read_skill_has_only_skill_file_sample_and_sidecar(self):
        # Скрипты, сервер и страница общие с agent-diff: свои у вычитки разошлись бы с ними
        source = os.path.join(ROOT, "skills", "agent-read-doc")
        self.assertEqual(sorted(os.listdir(source)), ["SKILL.md", "agents", "assets"])
        self.assertEqual(os.listdir(os.path.join(source, "assets")), ["rules.md"])

    def test_marketplace_declares_no_version_of_its_own(self):
        # Второй номер версии в маркетплейсе разошёлся бы с apm.yml, который поднимает make release;
        # без него Claude Code берёт версией плагина коммит
        for plugin in self.plugins:
            self.assertNotIn("version", plugin)


class GeminiExtension(unittest.TestCase):
    def setUp(self):
        self.manifest = load("gemini-extension.json")

    def test_manifest_names_the_package(self):
        self.assertEqual(self.manifest["name"], "agent-diff")
        self.assertTrue(self.manifest["description"])

    def test_each_skill_lives_under_root_skills(self):
        # Gemini CLI сам находит skills/*/SKILL.md у корня расширения, без списка в манифесте
        for source in SKILLS:
            self.assertTrue(os.path.isfile(os.path.join(ROOT, "skills", source, "SKILL.md")))


class CodexPlugin(unittest.TestCase):
    def setUp(self):
        self.manifest = load(".codex-plugin", "plugin.json")

    def test_manifest_points_at_root_skills(self):
        self.assertEqual(self.manifest["name"], "agent-diff")
        self.assertEqual(self.manifest["skills"], "./skills/")
        self.assertTrue(self.manifest["description"])
        self.assertTrue(self.manifest["author"]["name"])

    def test_marketplace_exposes_the_repository_as_plugin_source(self):
        marketplace = load(".agents", "plugins", "marketplace.json")
        self.assertEqual(marketplace["name"], "agent-diff")
        (plugin,) = marketplace["plugins"]
        self.assertEqual(plugin["name"], "agent-diff")
        self.assertEqual(plugin["source"], {"source": "local", "path": "./"})
        self.assertEqual(plugin["policy"], {"installation": "AVAILABLE", "authentication": "ON_INSTALL"})
        self.assertTrue(plugin["category"])

    def test_each_skill_has_openai_sidecar(self):
        # agents/openai.yaml даёт скиллу имя и описание в UI Codex
        for source in SKILLS:
            with open(os.path.join(ROOT, "skills", source, "agents", "openai.yaml"), encoding="utf-8") as f:
                text = f.read()
            self.assertIn("interface:", text)
            self.assertIn("display_name:", text)
            self.assertIn("short_description:", text)


class Sources(unittest.TestCase):
    def test_skills_live_under_root_skills(self):
        for source in SKILLS:
            self.assertTrue(os.path.isfile(os.path.join(ROOT, "skills", source, "SKILL.md")))

    def test_old_skill_names_are_gone(self):
        for source in LEGACY_SKILL_NAMES:
            self.assertFalse(os.path.exists(os.path.join(ROOT, "skills", source)))

    def test_manifest_versions_match_apm(self):
        # release.sh из skill-kit поднимает version в apm.yml и в манифестах прямой поставки;
        # здесь проверяется, что манифесты и файл версии скилла не разъехались до релиза
        version = apm_version()
        self.assertEqual(load("gemini-extension.json")["version"], version)
        self.assertEqual(load(".codex-plugin", "plugin.json")["version"], version)
        with open(os.path.join(ROOT, "skills", "agent-diff", "VERSION"), encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), version)


if __name__ == "__main__":
    unittest.main()
