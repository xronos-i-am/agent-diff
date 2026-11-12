"""Команда agent-diff для терминала, поставленная из git так, как велит README: uv tool install
собирает колесо из коммита, а установленная команда строит страницу без исходников рядом."""

import os
import re
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")


def sh(*args, cwd=None, env=None):
    return subprocess.run(args, cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout


def commit_all(repo, message):
    sh("git", "add", "-A", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message, cwd=repo)


class InstalledCommand(unittest.TestCase):
    def setUp(self):
        # Пропуск без uv прятал бы непроверенный пакет за одной буквой s в выводе
        if not shutil.which("uv"):
            self.fail("нет uv — поставьте его: make setup")
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)

    def git_source(self):
        """Снимок рабочего дерева клона коммитом в отдельном репозитории: uv ставит из git только закоммиченное."""
        src = os.path.join(self.tmp, "src")
        files = sh("git", "ls-files", "-co", "--exclude-standard", cwd=ROOT).splitlines()
        for name in files:
            if os.path.isfile(os.path.join(ROOT, name)):
                os.makedirs(os.path.dirname(os.path.join(src, name)), exist_ok=True)
                shutil.copy2(os.path.join(ROOT, name), os.path.join(src, name))
        sh("git", "init", "-q", src)
        commit_all(src, "снимок")
        return src

    def test_installed_command_builds_page(self):
        env = dict(
            os.environ,
            UV_TOOL_DIR=os.path.join(self.tmp, "tools"),
            UV_TOOL_BIN_DIR=os.path.join(self.tmp, "bin"),
            TMPDIR=os.path.join(self.tmp, "t"),
        )
        os.makedirs(env["TMPDIR"])
        sh("uv", "tool", "install", "--quiet", f"git+file://{self.git_source()}", env=env)
        tool = os.path.join(env["UV_TOOL_BIN_DIR"], "agent-diff")

        repo = os.path.join(self.tmp, "repo")
        sh("git", "init", "-q", repo)
        with open(os.path.join(repo, "a.txt"), "w") as f:
            f.write("один\n")
        commit_all(repo, "a")
        with open(os.path.join(repo, "a.txt"), "w") as f:
            f.write("два\n")

        out = sh(tool, "--html", "--no-open", cwd=repo, env=env)
        page = os.path.join(re.search(r"^каталог: (.+)$", out, re.MULTILINE).group(1), "index.html")
        with open(page) as f:
            self.assertIn("два", f.read())


if __name__ == "__main__":
    unittest.main()
