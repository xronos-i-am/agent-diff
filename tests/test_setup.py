"""agent-diff-setup: копирует образцы правил и не заменяет существующую копию без согласия."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
SETUP = os.path.join(ROOT, ".apm", "skills", "agent-diff-setup", "scripts", "agent-diff-setup")
SAMPLE = os.path.join(ROOT, ".apm", "skills", "agent-diff", "assets", "rules.md")
READ_SAMPLE = os.path.join(ROOT, ".apm", "skills", "agent-diff-read", "assets", "rules.md")
REVIEW_SAMPLE = os.path.join(ROOT, ".apm", "skills", "agent-diff-review", "assets", "rules.md")


class Setup(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-setup-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.repo = os.path.join(self.tmp, "repo")
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.env = dict(os.environ, XDG_CONFIG_HOME=os.path.join(self.tmp, "config"))

    def run_setup(self, *args):
        return subprocess.run(
            [sys.executable, "-B", SETUP, *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )

    def read(self, path):
        with open(path, encoding="utf-8") as f:
            return f.read()

    def test_project_copy_of_each_sample(self):
        for skill, sample, dest in (
            ("agent-diff", SAMPLE, "docs/agents/agent-diff-rules.md"),
            ("agent-diff-read", READ_SAMPLE, "docs/agents/agent-diff-read-rules.md"),
            ("agent-diff-review", REVIEW_SAMPLE, "docs/agents/agent-diff-review-rules.md"),
        ):
            out = self.run_setup("copy-rules", "--from", skill, "--to", "project")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(self.read(os.path.join(self.repo, dest)), self.read(sample))

    def test_personal_copy(self):
        for skill, sample, dest in (
            ("agent-diff", SAMPLE, "agent-diff/rules.md"),
            ("agent-diff-read", READ_SAMPLE, "agent-diff-read/rules.md"),
            ("agent-diff-review", REVIEW_SAMPLE, "agent-diff-review/rules.md"),
        ):
            out = self.run_setup("copy-rules", f"--from={skill}", "--to=personal")
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(self.read(os.path.join(self.tmp, "config", dest)), self.read(sample))

    def test_existing_copy_is_not_overwritten_without_replace(self):
        dest = os.path.join(self.repo, "docs", "agents", "agent-diff-rules.md")
        os.makedirs(os.path.dirname(dest))
        with open(dest, "w", encoding="utf-8") as f:
            f.write("- моё правило\n")
        out = self.run_setup("copy-rules", "--from", "agent-diff", "--to", "project")
        self.assertEqual(out.returncode, 2)
        self.assertIn("-- моё правило", out.stdout)
        self.assertNotIn("--replace", out.stdout)
        self.assertEqual(self.read(dest), "- моё правило\n")
        out = self.run_setup("copy-rules", "--from", "agent-diff", "--to", "project", "--replace")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(self.read(dest), self.read(SAMPLE))

    def test_identical_copy_is_left_alone(self):
        self.run_setup("copy-rules", "--from", "agent-diff", "--to", "project")
        out = self.run_setup("copy-rules", "--from", "agent-diff", "--to", "project")
        self.assertEqual(out.returncode, 0)
        self.assertIn("уже совпадает", out.stdout)

    def test_tools_names_each_optional_tool_and_what_it_gives(self):
        out = self.run_setup("tools")
        self.assertEqual(out.returncode, 0, out.stderr)
        for name in ("difft", "gh", "glab"):
            self.assertRegex(out.stdout, rf"(есть|нет ) {name} — ")
        self.assertIn("не будут отображаться измененными", out.stdout)

    def test_copy_needs_source_and_target(self):
        for args in (
            ("copy-rules",),
            ("copy-rules", "--from", "agent-diff"),
            ("copy-rules", "--to", "project"),
            ("copy-read-rules", "--to", "project"),
            ("copy-review-rules", "--to", "project"),
        ):
            self.assertEqual(self.run_setup(*args).returncode, 2, args)


if __name__ == "__main__":
    unittest.main()
