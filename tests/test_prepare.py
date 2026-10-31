"""Дифф файла для страницы и агента: смена одного отступа — контекст, кроме файлов, где отступ — синтаксис;
и правила аннотации проекта, которые находит --prepare."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
import mechanics  # noqa: E402
import prepare  # noqa: E402

BEFORE = ["def run", "  if ready", "    first_step", "    second_step", "  end", "end"]
AFTER = ["def run", "  first_step", "  second_step_changed", "end"]


def sh(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True).stdout.strip()


class PatchFor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        cls.env = mock.patch.dict(os.environ, {
            "GIT_CONFIG_GLOBAL": os.path.join(cls.tmp, "gitconfig"), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
        })
        cls.env.start()
        cls.cwd = os.getcwd()
        sh("git", "init", "-q", "-b", "main", cls.tmp + "/repo")
        os.chdir(cls.tmp + "/repo")
        for rows, msg in ((BEFORE, "base"), (AFTER, "head")):
            for name in ("run.rb", "run.py"):
                with open(name, "w") as f:
                    f.write("\n".join(rows) + "\n")
            sh("git", "add", "-A")
            sh("git", "commit", "-q", "-m", msg)
        cls.items = {e.path: e for e in mechanics.entries("HEAD~", "HEAD", 30)}

    @classmethod
    def tearDownClass(cls):
        os.chdir(cls.cwd)
        cls.env.stop()
        shutil.rmtree(cls.tmp)

    def changed(self, path):
        patch = prepare.patch_for(self.items[path], "HEAD~", "HEAD", 30)
        return [line for line in patch.split("\n")[4:] if line.startswith(("+", "-"))]

    def test_reindented_lines_are_context(self):
        self.assertEqual(self.changed("run.rb"),
                         ["-  if ready", "-    second_step", "-  end", "+  second_step_changed"])

    def test_indent_is_change_where_it_is_syntax(self):
        self.assertIn("+  first_step", self.changed("run.py"))


class ProjectRules(unittest.TestCase):
    """Строка «правила проекта:» вывода --prepare: по ней агент читает файл правил перед аннотацией."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = dict(os.environ, GIT_CONFIG_GLOBAL=os.path.join(self.tmp, "gitconfig"), GIT_CONFIG_NOSYSTEM="1",
                        GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t", GIT_COMMITTER_EMAIL="t@t")
        self.repo = os.path.join(self.tmp, "repo")
        self.run_git("init", "-q", "-b", "main", self.repo)
        self.write("a.txt", "один\n")
        self.run_git("-C", self.repo, "add", "-A")
        self.run_git("-C", self.repo, "commit", "-qm", "a")
        self.write("a.txt", "два\n")

    def run_git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True, env=self.env)

    def write(self, name, text):
        os.makedirs(os.path.dirname(os.path.join(self.repo, name)), exist_ok=True)
        with open(os.path.join(self.repo, name), "w") as f:
            f.write(text)

    def prepare(self):
        """Вывод --prepare и map.json разбора; запуск из подкаталога — правила ищутся от корня репозитория."""
        sub = os.path.join(self.repo, "docs")
        os.makedirs(sub, exist_ok=True)
        out = subprocess.run([sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "--prepare", os.path.join(self.tmp, "out")], cwd=sub,
                             check=True, capture_output=True, text=True, env=self.env).stdout
        with open(os.path.join(self.tmp, "out", "map.json")) as f:
            return out, json.load(f)

    def test_rules_file_is_named(self):
        self.write(prepare.RULES, "- Комментарии к строкам пиши по-английски.\n")
        out, data = self.prepare()
        rules = os.path.join(os.path.realpath(self.repo), prepare.RULES)
        self.assertIn(f"\nправила проекта: {rules}\n", out)
        self.assertEqual(data["rules"], prepare.RULES)

    def test_no_rules_line_without_file(self):
        out, data = self.prepare()
        self.assertNotIn("правила проекта:", out)
        self.assertIsNone(data["rules"])


if __name__ == "__main__":
    unittest.main()
