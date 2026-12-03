"""Дифф файла для страницы и агента: смена одного отступа — контекст в любом файле;
и правила проекта, которые находит --prepare."""

import contextlib
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import ClassVar
from unittest import mock

# __pycache__ рядом с модулями попал бы в установленный скилл
sys.dont_write_bytecode = True
SCRIPTS = os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts")
sys.path.insert(0, SCRIPTS)
import analysis
import catalog
import external
import gitcmd
import live
import mechanics
import page
import prepare
import rules
from agent import prepare_cmd
from patch import numbered, side_lines
from resolve import resolve

BEFORE = ["def run", "  if ready", "    first_step", "    second_step", "  end", "end"]
AFTER = ["def run", "  first_step", "  second_step_changed", "end"]


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


class PatchFor(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        cls.env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.path.join(cls.tmp, "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
        )
        cls.env.start()
        cls.repo = cls.tmp + "/repo"
        sh("git", "init", "-q", "-b", "main", cls.repo)
        for rows, msg in ((BEFORE, "base"), (AFTER, "head")):
            for name in ("run.rb", "run.py"):
                with open(os.path.join(cls.repo, name), "w") as f:
                    f.write("\n".join(rows) + "\n")
            sh("git", "add", "-A", cwd=cls.repo)
            sh("git", "commit", "-q", "-m", msg, cwd=cls.repo)
        cls.items = {e.path: e for e in mechanics.entries(cls.repo, "HEAD~", "HEAD", 30)}

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        shutil.rmtree(cls.tmp)

    def changed(self, path):
        patch = analysis.patch_for(self.repo, self.items[path], "HEAD~", "HEAD", 30)
        return [line for line in patch.split("\n")[4:] if line.startswith(("+", "-"))]

    def test_reindented_lines_are_context(self):
        self.assertEqual(
            self.changed("run.rb"), ["-  if ready", "-    second_step", "-  end", "+  second_step_changed"]
        )

    def test_reindent_is_context_in_indent_syntax_too(self):
        self.assertEqual(self.changed("run.py"), self.changed("run.rb"))


class MovedMarks(unittest.TestCase):
    """Пометки переноса в read.diff и other.diff: нумерация строк и патч страницы остаются прежними."""

    BLOCK = tuple(f"shared_boilerplate_line_{i} = {i}" for i in range(4))

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.repo = os.path.realpath(os.path.join(self.tmp, "repo"))
        sh("git", "init", "-q", "-b", "main", self.repo)
        self.commit(
            {
                "a.py": ["a_start = 1", *self.BLOCK, "a_end = 1"],
                "b.py": ["b_start = 1", *self.BLOCK, "b_end = 1"],
                "c.py": ["c_only = 1"],
            }
        )
        self.commit(
            {
                "a.py": ["a_start = 1", "a_end = 1"],
                "b.py": ["b_start = 1", "b_end = 1"],
                "c.py": ["c_only = 1", *self.BLOCK],
            }
        )
        data = analysis.Analysis(self.repo, resolve(self.repo, "HEAD~..HEAD"), 30, 3).data()
        out = os.path.join(self.tmp, "out")
        prepare.prepare(self.repo, out, data)
        self.data = data
        with open(os.path.join(out, "read.diff")) as f:
            self.read = f.read()

    def commit(self, files):
        for name, rows in files.items():
            with open(os.path.join(self.repo, name), "w") as f:
                f.write("\n".join(rows) + "\n")
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "c", cwd=self.repo)

    def test_added_block_names_every_equal_source(self):
        self.assertIn("# ↰ перенесено из a.py:2–5\n", self.read)
        self.assertIn("# ↰ перенесено из b.py:2–5\n", self.read)
        self.assertEqual(self.read.count("# ↰ перенесено из"), 2)

    def test_removed_block_names_destination(self):
        self.assertEqual(self.read.count("# ↳ перенесено в c.py:2–5"), 2)

    def test_mark_stands_above_first_moved_line_and_does_not_shift_numbers(self):
        rows = self.read.split("\n")
        first = rows.index(f"    2       {self.BLOCK[0].join(['-', ''])}")
        self.assertTrue(rows[first - 1].startswith("# ↳ перенесено в c.py:2–5"), rows[first - 1])
        # Без пометок read.diff — те же строки с теми же номерами, что у патчей файлов
        body = self.read.removeprefix(prepare.NUMBERED_HEADER)
        plain = "\n".join(numbered(f["patch"]) for f in self.data["files"])
        self.assertEqual("\n".join(r for r in body.split("\n") if not r.startswith("# ")), plain)

    def test_page_patch_has_no_marks(self):
        for f in self.data["files"]:
            self.assertNotIn("перенесено из", f["patch"])
            self.assertNotIn("перенесено в", f["patch"])

    def test_header_describes_marks(self):
        self.assertIn("↰", prepare.NUMBERED_HEADER)
        self.assertIn("↳", prepare.NUMBERED_HEADER)

    def test_map_card_has_no_moved_blocks_section(self):
        self.assertNotIn("ПЕРЕНЕСЁННЫЕ БЛОКИ", self.data["card"])
        self.assertIn("из них перенесено +4 −8", self.data["card"])


class RepoCase(unittest.TestCase):
    """Репозиторий с одним коммитом и правкой a.txt в рабочем дереве, где запускается скрипт."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = dict(
            os.environ,
            GIT_CONFIG_GLOBAL=os.path.join(self.tmp, "gitconfig"),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@t",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@t",
            # Личные правила разработчика не должны попасть в тест
            XDG_CONFIG_HOME=os.path.join(self.tmp, "config"),
        )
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


class ProjectRules(RepoCase):
    """Строка «правила:» вывода prepare: по ней агент читает файл правил перед разбором."""

    def setUp(self):
        super().setUp()
        # Образец правил лежит в этом репозитории: HOME у его корня делает проверку «~» независимой от места чекаута
        home = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(SCRIPTS))))
        patcher = mock.patch.dict(os.environ, {"HOME": home})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.env["HOME"] = home

    def prepare(self):
        """Вывод --prepare и map.json разбора; запуск из подкаталога — правила ищутся от корня репозитория."""
        sub = os.path.join(self.repo, "docs")
        os.makedirs(sub, exist_ok=True)
        out = subprocess.run(
            [
                sys.executable,
                "-B",
                os.path.join(SCRIPTS, "agent-diff"),
                "prepare",
                "--dir",
                os.path.join(self.tmp, "out"),
            ],
            cwd=sub,
            check=True,
            capture_output=True,
            text=True,
            env=self.env,
        ).stdout
        with open(os.path.join(self.tmp, "out", "map.json")) as f:
            return out, json.load(f)

    def named(self, out):
        """Путь правил в ответе --prepare: человеку — с `~`, агенту — абсолютный."""
        return json.loads(out)["rules"]["display"]

    def test_sample_is_named_without_copies(self):
        out, data = self.prepare()
        self.assertEqual(self.named(out), rules.display(os.path.realpath(rules.CHANGES.sample)))
        self.assertEqual(data["rules"]["path"], os.path.realpath(rules.CHANGES.sample))
        self.assertEqual(data["rules"]["mode"], "changes")
        self.assertEqual(json.loads(out)["rules"]["path"], os.path.realpath(rules.CHANGES.sample))

    def test_personal_file_overrides_sample_and_project_overrides_personal(self):
        # Старые пути *-annotations.md больше не читаются
        self.write("docs/agents/agent-diff-annotations.md", "- старый путь\n")
        out, _ = self.prepare()
        self.assertEqual(self.named(out), rules.display(os.path.realpath(rules.CHANGES.sample)))

        personal = os.path.join(self.tmp, "config", "agent-diff", "agent-diff-rules.md")
        os.makedirs(os.path.dirname(personal))
        with open(personal, "w") as f:
            f.write("- личное\n")
        out, _ = self.prepare()
        self.assertEqual(self.named(out), rules.display(os.path.realpath(personal)))
        self.write("docs/agents/agent-diff-rules.md", "- Комментарии к строкам пиши по-английски.\n")
        out, data = self.prepare()
        project = os.path.join(os.path.realpath(self.repo), "docs/agents/agent-diff-rules.md")
        self.assertEqual(self.named(out), rules.display(project))
        self.assertEqual(data["rules"]["path"], project)

    def test_prepare_json_names_every_field(self):
        out, _ = self.prepare()
        payload = json.loads(out)
        self.assertEqual(payload["dir"], os.path.join(self.tmp, "out"))
        self.assertEqual(payload["data"], os.path.join(payload["dir"], "map.json"))
        self.assertEqual(payload["read"]["path"], os.path.join(payload["dir"], "read.diff"))
        self.assertEqual(payload["read"]["lines"], catalog.read_diff_lines(payload["dir"]))
        self.assertEqual(payload["other"], os.path.join(payload["dir"], "other.diff"))
        self.assertEqual(payload["mode"], "live")
        self.assertEqual(payload["mode_display"], "local (следит за правками рабочего дерева)")
        self.assertEqual(payload["revision"], catalog.read_analysis(payload["dir"])["head"])
        self.assertEqual(payload["rules"]["mode"], "changes")
        self.assertTrue(payload["rules"]["display"].startswith("~/"))
        self.assertEqual(payload["env"], [])
        self.assertIn("диапазон:", payload["card"])
        self.assertEqual(payload["display"], payload["card"])
        self.assertIsInstance(payload["span"], str)
        self.assertTrue(payload["span"])

    def test_display_replaces_home_only_at_its_start(self):
        home = os.path.expanduser("~")
        self.assertEqual(rules.display(os.path.join(home, "rules.md")), "~/rules.md")
        self.assertEqual(rules.display("/etc/agent-diff/rules.md"), "/etc/agent-diff/rules.md")

    def test_no_sample_is_an_error_with_what_to_install(self):
        absent = rules.CHANGES._replace(sample=os.path.join(self.tmp, "нет", "rules.md"))
        with (
            mock.patch.object(rules, "CHANGES", absent),
            mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": os.path.join(self.tmp, "config")}),
            self.assertRaises(SystemExit) as e,
        ):
            rules.find(self.repo)
        self.assertIn("поставьте скилл agent-diff", str(e.exception))


class DocReading(RepoCase):
    """Вычитка: --doc берёт файлы целиком из рабочего дерева, а правила проекта — свои."""

    def setUp(self):
        super().setUp()
        self.write("README.md", "# Один\n\nтекст\n")
        self.write("docs/a.md", "# А\n")
        self.write("docs/sub/b.md", "# Б\n")
        self.write("notes.txt", "не документ\n")
        self.write("ignored/x.md", "# игнор\n")
        self.write(".gitignore", "ignored/\n")

    def read(self, *args, cwd=None):
        out = subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "prepare", "--doc", *args, "--dir", self.out()],
            cwd=cwd or self.repo,
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
        )
        data = None
        if out.returncode == 0:
            with open(os.path.join(self.out(), "map.json")) as f:
                data = json.load(f)
        return out, data

    def out(self):
        return os.path.join(self.tmp, "out")

    def test_file_is_read_whole_with_uncommitted_changes(self):
        out, data = self.read("a.txt", "README.md")
        self.assertEqual(out.returncode, 0, out.stderr)
        files = {f["new"]: f for f in data["files"]}
        # a.txt закоммичен со значением «один», а в дереве — «два»: берётся дерево, и все строки добавлены
        self.assertEqual(files["a.txt"]["add"], 1)
        self.assertEqual(files["a.txt"]["lines"], ["два"])
        self.assertEqual((files["README.md"]["status"], files["README.md"]["del"]), ("A", 0))
        self.assertEqual(files["README.md"]["lines"], ["# Один", "", "текст"])
        self.assertEqual(data["live"]["doc"], ["a.txt", "README.md"])

    def test_no_arguments_take_markdown_from_root_docs_and_apm_except_ignored(self):
        out, data = self.read()
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(sorted(f["new"] for f in data["files"]), ["README.md", "docs/a.md", "docs/sub/b.md"])
        self.assertEqual(data["live"]["doc"], [])

    def test_directory_is_recursive_and_mask_is_matched(self):
        _, data = self.read("docs")
        self.assertEqual(sorted(f["new"] for f in data["files"]), ["docs/a.md", "docs/sub/b.md"])
        _, data = self.read("docs/*.md")
        self.assertEqual([f["new"] for f in data["files"]], ["docs/a.md"])
        _, data = self.read("**/b.md")
        self.assertEqual([f["new"] for f in data["files"]], ["docs/sub/b.md"])

    def test_paths_are_from_current_directory(self):
        out, data = self.read("a.md", cwd=os.path.join(self.repo, "docs"))
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual([f["new"] for f in data["files"]], ["docs/a.md"])

    def test_missing_path_is_an_error(self):
        out, _ = self.read("нет-такого.md")
        self.assertEqual(out.returncode, gitcmd.USAGE)
        self.assertIn("нет файлов", out.stderr)

    def test_path_outside_repository_is_an_error(self):
        out, _ = self.read("../чужой.md")
        self.assertEqual(out.returncode, gitcmd.USAGE)

    def test_snapshot_is_stable_and_follows_edits(self):
        _, first = self.read("README.md")
        _, same = self.read("README.md")
        self.assertEqual(first["head"], same["head"])
        self.write("README.md", "# Другой\n")
        _, changed = self.read("README.md")
        self.assertNotEqual(first["head"], changed["head"])

    def test_rules_are_the_reading_ones(self):
        self.write("docs/agents/agent-diff-rules.md", "- правила разбора правок\n")
        out, data = self.read("README.md")
        self.assertEqual(data["rules"]["path"], os.path.realpath(rules.READING.sample))
        self.assertEqual(data["rules"]["mode"], "reading")
        self.write("docs/agents/agent-read-doc-rules.md", "- правила вычитки\n")
        out, data = self.read("README.md")
        project = os.path.join(os.path.realpath(self.repo), "docs/agents/agent-read-doc-rules.md")
        self.assertEqual(data["rules"]["path"], project)
        self.assertEqual(json.loads(out.stdout)["rules"]["path"], project)

    def test_several_paths_are_only_for_doc(self):
        out = subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "prepare", "a", "b"],
            cwd=self.repo,
            check=False,
            capture_output=True,
            text=True,
            env=self.env,
        )
        self.assertEqual(out.returncode, gitcmd.USAGE)

    def test_paths_are_stored_from_the_root_for_the_server(self):
        _, data = self.read("a.md", cwd=os.path.join(self.repo, "docs"))
        self.assertEqual(data["live"]["doc"], ["docs/a.md"])

    def test_server_refresh_picks_up_edits(self):
        _, data = self.read("README.md")
        self.write("README.md", "# Один\n\nправка\n")
        live.refresh(self.out())
        cur = live.load(self.out(), data["head"])
        self.assertEqual(cur["files"][0]["lines"], ["# Один", "", "правка"])


class ReviewMode(RepoCase):
    """Ревью: --review даёт свой каталог, свои правила подачи и запрещает цель и --doc."""

    def tool(self, *args, tmpdir=None):
        env = dict(self.env, TMPDIR=tmpdir) if tmpdir else self.env
        return subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )

    def test_review_uses_its_own_rules_hierarchy(self):
        self.write("docs/agents/agent-diff-rules.md", "- правила разбора правок\n")
        self.write("docs/agents/agent-read-doc-rules.md", "- правила вычитки\n")
        out_dir = os.path.join(self.tmp, "out")
        r = self.tool("prepare", "--review", "--dir", out_dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = catalog.read_analysis(out_dir)
        self.assertEqual(data["rules"]["path"], os.path.realpath(rules.REVIEW.sample))
        self.assertEqual(data["rules"]["mode"], "review")
        self.assertEqual(json.loads(r.stdout)["rules"]["display"], rules.display(os.path.realpath(rules.REVIEW.sample)))

        personal = os.path.join(self.tmp, "config", "agent-diff", "agent-review-diff-rules.md")
        os.makedirs(os.path.dirname(personal), exist_ok=True)
        with open(personal, "w") as f:
            f.write("- личные правила ревью\n")
        r = self.tool("prepare", "--review", "--dir", out_dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["rules"]["display"], rules.display(os.path.realpath(personal)))

        self.write("docs/agents/agent-review-diff-rules.md", "- проектные правила ревью\n")
        r = self.tool("prepare", "--review", "--dir", out_dir)
        self.assertEqual(r.returncode, 0, r.stderr)
        project = os.path.join(os.path.realpath(self.repo), "docs/agents/agent-review-diff-rules.md")
        self.assertEqual(json.loads(r.stdout)["rules"]["display"], rules.display(project))

    def test_review_prepare_uses_isolated_default_dir_and_sets_live_flag(self):
        tmpdir = os.path.join(self.tmp, "t")
        os.makedirs(tmpdir)
        plain = self.tool("prepare", tmpdir=tmpdir)
        review = self.tool("prepare", "--review", tmpdir=tmpdir)
        self.assertEqual(plain.returncode, 0, plain.stderr)
        self.assertEqual(review.returncode, 0, review.stderr)
        plain_dir = json.loads(plain.stdout)["dir"]
        review_dir = json.loads(review.stdout)["dir"]
        self.assertNotEqual(plain_dir, review_dir)
        self.assertIn("-review-", os.path.basename(review_dir))
        data = catalog.read_analysis(review_dir)
        self.assertTrue(data["live"]["review"])

    def test_review_rejects_target_and_doc(self):
        self.assertEqual(self.tool("prepare", "--review", "HEAD").returncode, gitcmd.USAGE)
        self.assertEqual(self.tool("prepare", "--review", "--doc").returncode, gitcmd.USAGE)

    def test_review_on_default_branch_explains_why_empty(self):
        self.run_git("-C", self.repo, "commit", "-qam", "clean")
        r = self.tool("prepare", "--review")
        self.assertEqual(r.returncode, gitcmd.NOTHING)
        self.assertIn("основной ветке", json.loads(r.stdout)["display"])


class DefaultPrepareDir(RepoCase):
    """Каталог --prepare без DIR: каждый новый разбор изолируется, а переданный DIR переиспользуется."""

    STATE_FILES = ("journal.jsonl", "resolved.json")

    def setUp(self):
        super().setUp()
        self.tmpdir = os.path.join(self.tmp, "t")
        os.makedirs(self.tmpdir)

    def catalog_dir(self, completed):
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)["dir"]

    def prepare(self, *args):
        env = dict(self.env, TMPDIR=self.tmpdir)
        r = subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "prepare", *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        return self.catalog_dir(r)

    def test_worktree_prepare_without_dir_isolates_each_analysis(self):
        first = self.prepare()
        for name in self.STATE_FILES:
            with open(os.path.join(first, name), "w") as f:
                f.write("{}\n")

        second = self.prepare()
        self.assertNotEqual(first, second)
        for name in self.STATE_FILES:
            self.assertFalse(os.path.exists(os.path.join(second, name)))

        self.run_git("-C", self.repo, "checkout", "-q", "-b", "feature/login")
        third = self.prepare()
        self.assertNotIn(third, (first, second))
        self.assertIn("feature_login", os.path.basename(third))

    def test_explicit_dir_is_reused_for_reanalysis(self):
        first = self.prepare()
        for name in self.STATE_FILES:
            with open(os.path.join(first, name), "w") as f:
                f.write('{"keep": true}\n')
        before_head = catalog.read_analysis(first)["head"]

        self.write("a.txt", "три\n")
        cmd = prepare_cmd(first)
        self.assertIsNotNone(cmd)
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, env=self.env, check=False)
        self.assertEqual(self.catalog_dir(r), first)
        self.assertNotEqual(catalog.read_analysis(first)["head"], before_head)
        for name in self.STATE_FILES:
            with open(os.path.join(first, name)) as f:
                self.assertEqual(f.read(), '{"keep": true}\n')

    def test_closed_page_stops_prepare_and_annotate_for_reanalysis(self):
        first = self.prepare()
        before_head = catalog.read_analysis(first)["head"]
        self.write("a.txt", "три\n")
        catalog.mark_page_closed(first)

        prepared = subprocess.run(
            prepare_cmd(first),
            shell=True,
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )
        self.assertEqual(prepared.returncode, 1)
        self.assertEqual(json.loads(prepared.stdout)["display"], "повторный анализ прекращён: страница закрыта")
        self.assertEqual(catalog.read_analysis(first)["head"], before_head)

        annotated = subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), "annotate", first],
            input=json.dumps([{"op": "summary", "text": "новая суть"}]),
            cwd=self.repo,
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )
        self.assertEqual(annotated.returncode, 1)
        self.assertEqual(json.loads(annotated.stdout)["display"], "повторный анализ прекращён: страница закрыта")
        self.assertFalse(os.path.exists(os.path.join(first, "journal.jsonl")))

    def test_target_and_doc_prepare_without_dir_isolate_each_analysis(self):
        self.run_git("-C", self.repo, "commit", "-qam", "two")
        t1 = self.prepare("HEAD~..HEAD")
        t2 = self.prepare("HEAD~..HEAD")
        self.assertNotEqual(t1, t2)

        d1 = self.prepare("--doc", "a.txt")
        d2 = self.prepare("--doc", "a.txt")
        self.assertNotEqual(d1, d2)

    def test_detached_head_and_long_branch_without_dir(self):
        self.run_git("-C", self.repo, "checkout", "-q", "--detach")
        detached = self.prepare()
        self.assertIn("-worktree-", os.path.basename(detached))

        self.run_git("-C", self.repo, "checkout", "-q", "-b", "ветка-" + "я" * 100)
        long_branch = self.prepare()
        self.assertLessEqual(len(os.path.basename(long_branch).encode("utf-8")), 130)
        self.assertNotEqual(detached, long_branch)


class Platform(unittest.TestCase):
    """Windows не поддерживается: сообщение при запуске, а не traceback на import fcntl."""

    def test_windows_is_refused_before_fcntl_import(self):
        tool = os.path.join(SCRIPTS, "agent-diff")
        err = io.StringIO()
        with (
            mock.patch.object(sys, "platform", "win32"),
            mock.patch.dict(sys.modules, {"fcntl": None, "catalog": None}),
            contextlib.redirect_stderr(err),
            self.assertRaises(SystemExit) as raised,
        ):
            runpy.run_path(tool, run_name="agent_diff_on_windows")
        self.assertEqual(raised.exception.code, 3)
        self.assertIn("Linux и macOS", err.getvalue())


class AwkwardNames(unittest.TestCase):
    """Пробелы и кавычки в именах файлов, в том числе у переименованных и перенесённых: разбор, map.json и страница."""

    NAMES = ("с пробелом.txt", '"кавычки".txt', "и 'одинарные'.txt")
    BODY = "".join(f"строка {i}\n" for i in range(12))

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = dict(
            os.environ,
            GIT_CONFIG_GLOBAL=os.path.join(self.tmp, "gitconfig"),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@t",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@t",
        )
        self.repo = os.path.join(self.tmp, "repo")
        self.git("init", "-q", "-b", "main", self.repo)
        for name in self.NAMES:
            self.write(name, self.BODY)
        self.write("с пробелом.txt", self.BODY + "хвост\n")
        self.git("-C", self.repo, "add", "-A")
        self.git("-C", self.repo, "commit", "-qm", "base")
        # Переименование с правкой содержимого, перенос в каталог с пробелом, правка на месте и новый файл
        self.git("-C", self.repo, "mv", self.NAMES[1], 'новое "имя".txt')
        self.write('новое "имя".txt', self.BODY + "правка\n")
        os.makedirs(os.path.join(self.repo, "каталог с пробелом"))
        self.git("-C", self.repo, "mv", self.NAMES[2], "каталог с пробелом/и 'одинарные'.txt")
        self.write("с пробелом.txt", self.BODY + "хвост изменён\n")
        self.write("новый файл.txt", "новый\n")
        self.git("-C", self.repo, "add", "-A")
        self.git("-C", self.repo, "commit", "-qm", "head")

    def git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True, env=self.env)

    def write(self, name, text):
        with open(os.path.join(self.repo, name), "w") as f:
            f.write(text)

    def tool(self, *args):
        return subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), *args],
            cwd=self.repo,
            capture_output=True,
            text=True,
            env=self.env,
            check=False,
        )

    def test_map_json_and_page_carry_every_name(self):
        out = os.path.join(self.tmp, "out")
        r = self.tool("prepare", "HEAD~..HEAD", "--dir", out)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(out, "map.json")) as f:
            files = {(e["status"][0], e["old"], e["new"]) for e in json.load(f)["files"]}
        self.assertEqual(
            files,
            {
                ("M", "с пробелом.txt", "с пробелом.txt"),
                ("R", self.NAMES[1], 'новое "имя".txt'),
                ("R", self.NAMES[2], "каталог с пробелом/и 'одинарные'.txt"),
                ("A", None, "новый файл.txt"),
            },
        )
        page_html = page.build_page(out)
        for name in ("с пробелом.txt", "новый файл.txt", "каталог с пробелом"):
            self.assertIn(name, page_html)
        # Кавычки в данных страницы экранированы: JSON не рвётся
        self.assertIn('новое \\"имя\\".txt', page_html)


class GeneratedFiles(unittest.TestCase):
    """Lock-файлы и минифицированные артефакты не попадают в дифф для агента: они в other.diff,
    а в карте — только числом строк."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        env = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
        )
        env.start()
        self.addCleanup(env.stop)
        self.repo = os.path.realpath(os.path.join(self.tmp, "repo"))
        sh("git", "init", "-q", "-b", "main", self.repo)
        self.commit(b"one\n", b"v1\n")
        self.commit(b"two\n", b"v2\nhash\n")

    def commit(self, code, lock):
        for name, content in (("a.txt", code), ("uv.lock", lock)):
            with open(os.path.join(self.repo, name), "wb") as f:
                f.write(content)
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "c", cwd=self.repo)

    def test_minified_file_is_generated_with_note(self):
        """Минифицированный артефакт отличается от lock-файла только пометкой в карте."""
        with open(os.path.join(self.repo, "page.css"), "w") as f:
            f.write("".join("body{margin:0}" + "x" * 400 + "\n" for _ in range(20)))
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "c", cwd=self.repo)
        data = analysis.Analysis(self.repo, resolve(self.repo, "HEAD~..HEAD"), 30, 3).data()
        self.assertEqual({f["new"]: f["category"] for f in data["files"]}["page.css"], "generated")
        self.assertIn("СГЕНЕРИРОВАННЫЕ — смотреть не нужно", data["card"])
        self.assertIn("page.css  +20 −0  [минифицирован]\n", data["card"])

    def test_lock_file_goes_to_other_diff_and_card_shows_counts(self):
        target = analysis.Analysis(self.repo, resolve(self.repo, "HEAD~..HEAD"), 30, 3)
        data = target.data()
        self.assertEqual({f["new"]: f["category"] for f in data["files"]}, {"a.txt": "read", "uv.lock": "generated"})
        self.assertIn("СГЕНЕРИРОВАННЫЕ — смотреть не нужно", data["card"])
        self.assertIn("uv.lock  +2 −1\n", data["card"])
        out = os.path.join(self.tmp, "out")
        prepare.prepare(self.repo, out, data)
        with open(os.path.join(out, "read.diff")) as f:
            read = f.read()
        with open(os.path.join(out, "other.diff")) as f:
            other = f.read()
        self.assertIn("a.txt", read)
        self.assertNotIn("uv.lock", read)
        self.assertIn("uv.lock", other)


class RepoCase(unittest.TestCase):
    """Настоящий git во временном репозитории; текущий каталог теста — чужой для него."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-test-")
        self.addCleanup(shutil.rmtree, self.tmp)
        patcher = mock.patch.dict(
            os.environ,
            {
                "GIT_CONFIG_GLOBAL": os.path.join(self.tmp, "gitconfig"),
                "GIT_CONFIG_NOSYSTEM": "1",
                "GIT_AUTHOR_NAME": "t",
                "GIT_AUTHOR_EMAIL": "t@t",
                "GIT_COMMITTER_NAME": "t",
                "GIT_COMMITTER_EMAIL": "t@t",
            },
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        self.repo = os.path.realpath(os.path.join(self.tmp, "repo"))
        sh("git", "init", "-q", "-b", "main", self.repo)

    def commit(self, name, content):
        with open(os.path.join(self.repo, name), "wb") as f:
            f.write(content)
        sh("git", "add", "-A", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "c", cwd=self.repo)

    def change(self, before=b"one\n", after=b"two\n"):
        """Файл a.txt двумя коммитами: разбирается диапазоном HEAD~..HEAD."""
        self.commit("a.txt", before)
        self.commit("a.txt", after)

    def file_of(self, before, after):
        """Файл разбора из данных страницы: коммит before → after."""
        self.change(before, after)
        return self.analysis("HEAD~..HEAD")["files"][0]

    def analysis(self, target):
        return self.mechanics(target).data()

    def mechanics(self, target):
        return analysis.Analysis(self.repo, resolve(self.repo, target), 30, 3)


class Decoding(RepoCase):
    """Файлы не в UTF-8 и не со строками Unix: разбор не падает, а номера строк остаются на месте."""

    def test_latin1_file(self):
        f = self.file_of("café\n".encode("latin-1"), "cafés\n".encode("latin-1"))
        self.assertEqual(f["lines"], ["caf\ufffds"])
        self.assertIn("-caf\ufffd\n", f["patch"])

    def test_lone_cr_stays_inside_line(self):
        row = "X\r  a\r- b\r+ c\r  d"
        f = self.file_of(b"one\ntwo\nthree\n", f"one\n{row}\nTWO\nthree\n".encode())
        self.assertEqual(f["lines"], ["one", row, "TWO", "three"])
        self.assertIn(f"+{row}\n", f["patch"])
        self.assertEqual(side_lines(f["patch"]), {"old": {1, 2, 3}, "new": {1, 2, 3, 4}})

    def test_crlf_is_unix_line_end(self):
        f = self.file_of(b"one\r\ntwo\r\n", b"one\r\nTWO\r\n")
        self.assertEqual(f["lines"], ["one", "TWO"])
        self.assertNotIn("\r", f["patch"])
        self.assertEqual(side_lines(f["patch"]), {"old": {1, 2}, "new": {1, 2}})


class Analysis(RepoCase):
    def test_card_is_returned_not_printed(self):
        self.change()
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            data = self.analysis("HEAD~..HEAD")
        self.assertEqual(buf.getvalue(), "")
        self.assertTrue(data["card"].startswith("HEAD~..HEAD\n"))
        self.assertIn("ОСТАЛЬНОЕ — читать (1)\n  a.txt  +1 −1\n", data["card"])

    def test_range_line_is_in_card_and_data(self):
        self.change()
        data = self.analysis("HEAD~..HEAD")
        self.assertIn("диапазон: HEAD~..HEAD (", data["card"])
        self.assertTrue(data["range"].startswith("HEAD~..HEAD ("))

    def test_env_lists_only_problems(self):
        self.change()
        with mock.patch.object(analysis.shutil, "which", return_value=None):
            result = self.mechanics("HEAD~..HEAD")
        self.assertEqual([e["code"] for e in result.data()["env"]], ["no-difft"])
        self.assertEqual(
            result.env_text,
            "\nокружение:\n  difft не найден — файлы с одним форматированием остались в «читать»\n",
        )
        self.assertNotIn("difft", result.card)
        with mock.patch.object(analysis.shutil, "which", return_value="/usr/bin/difft"):
            result = self.mechanics("HEAD~..HEAD")
        self.assertEqual((result.data()["env"], result.env_text), ([], ""))

    def test_repo_name_is_of_root_not_of_current_directory(self):
        self.change()
        self.assertEqual(self.analysis("HEAD~..HEAD")["repo"], "repo")

    def test_target_without_changes_has_no_files(self):
        self.change()
        self.assertEqual(self.analysis("HEAD..HEAD")["files"], [])

    def test_key_follows_file(self):
        """По ключу страница перерисовывает только изменившиеся файлы."""
        self.change()
        target = self.mechanics("HEAD~..HEAD")
        key = target.data()["files"][0]["key"]
        self.assertRegex(key, "^[0-9a-f]{16}$")
        self.assertEqual(key, target.data()["files"][0]["key"])


class Command(RepoCase):
    """Запуск команды: где разрешается каталог разметки и как выглядит отказ."""

    def tool(self, *args, cwd, stdin=None):
        return subprocess.run(
            [sys.executable, "-B", os.path.join(SCRIPTS, "agent-diff"), *args],
            cwd=cwd,
            input=stdin,
            capture_output=True,
            text=True,
            check=False,
        )

    def test_clean_checkout_without_target_prepares_head_commit(self):
        # Основной чекаут без незакоммиченного: разбирается последний коммит, а не «изменений нет»
        self.change()
        out = os.path.join(self.tmp, "out")
        r = self.tool("prepare", "--dir", out, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["span"], f"коммит {sh('git', 'rev-parse', '--short=7', 'HEAD', cwd=self.repo)}")
        self.assertEqual(payload["mode"], "live")

    def test_relative_prepare_dir_is_from_current_directory(self):
        self.change()
        sub = os.path.join(self.repo, "sub")
        os.makedirs(sub)
        r = self.tool("prepare", "HEAD~..HEAD", "--dir", "out", cwd=sub)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(sub, "out", "map.json")))

    def test_prepare_writes_no_mr_md_and_does_not_name_it(self):
        self.change()
        out = os.path.join(self.tmp, "out")
        r = self.tool("prepare", "HEAD~..HEAD", "--dir", out, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(out, "mr.md")))
        self.assertNotIn("mr.md", r.stdout)

    def test_read_diff_lines_are_counted_by_lf_only(self):
        self.change(after=b"one\rtwo\rthree\n")
        r = self.tool("prepare", "HEAD~..HEAD", "--dir", os.path.join(self.tmp, "out"), cwd=self.repo)
        with open(os.path.join(self.tmp, "out", "read.diff"), newline="\n") as f:
            self.assertEqual(len(f.readlines()), 13)
        self.assertEqual(json.loads(r.stdout)["read"]["lines"], 13)

    def test_diffs_are_split_by_category(self):
        self.commit("kept.txt", b"".join(b"line %d\n" % n for n in range(9)))
        self.change()
        sh("git", "mv", "kept.txt", "renamed.txt", cwd=self.repo)
        self.commit("a.txt", b"three\n")
        out = os.path.join(self.tmp, "out")
        r = self.tool("prepare", "HEAD~..HEAD", "--dir", out, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(out, "read.diff")) as f:
            reading = f.read()
        with open(os.path.join(out, "other.diff")) as f:
            other = f.read()
        self.assertIn("+three", reading)
        self.assertNotIn("renamed.txt", reading)
        self.assertIn("rename to renamed.txt", other)
        self.assertNotIn("+three", other)

    def test_map_carries_key_without_fresh_lines(self):
        self.change()
        out = os.path.join(self.tmp, "out")
        self.tool("prepare", "HEAD~..HEAD", "--dir", out, cwd=self.repo)
        with open(os.path.join(out, "map.json")) as f:
            (file,) = json.load(f)["files"]
        self.assertNotIn("fresh", file)
        self.assertRegex(file["key"], "^[0-9a-f]{16}$")

    def add_submodule(self):
        """Коммит с новым субмодулем: его коммита нет в репозитории, и git show по нему падает."""
        self.commit("a.txt", b"one\n")
        sh("git", "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},sub", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "sub", cwd=self.repo)

    def shift_submodule(self):
        """Коммит со сдвигом сабмодуля на другой коммит, которого тоже нет в репозитории."""
        self.add_submodule()
        sh("git", "update-index", "--add", "--cacheinfo", f"160000,{'2' * 40},sub", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "shift", cwd=self.repo)

    def prepared(self):
        """--prepare диапазона HEAD~..HEAD: данные страницы и дифф файлов «читать»."""
        out = os.path.join(self.tmp, "out")
        r = self.tool("prepare", "HEAD~..HEAD", "--dir", out, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(out, "map.json")) as f:
            data = json.load(f)
        with open(os.path.join(out, "read.diff")) as f:
            return data, f.read()

    def submodule_file(self, data):
        (f,) = [f for f in data["files"] if f["new"] == "sub"]
        return f

    def test_prepare_with_added_submodule(self):
        self.add_submodule()
        data, reading = self.prepared()
        f = self.submodule_file(data)
        self.assertEqual(f["lines"], [])
        self.assertEqual(f["category"], "read")
        self.assertIn(f"+Subproject commit {'1' * 40}", f["patch"])
        self.assertIn(f"+Subproject commit {'1' * 40}", reading)

    def test_prepare_with_shifted_submodule(self):
        self.shift_submodule()
        data, reading = self.prepared()
        f = self.submodule_file(data)
        self.assertEqual(f["lines"], [])
        self.assertEqual((f["category"], f["detail"]), ("nocontent", f"сабмодуль {'1' * 7} → {'2' * 7}"))
        self.assertIn(f"-Subproject commit {'1' * 40}\n+Subproject commit {'2' * 40}", f["patch"])
        self.assertNotIn("Subproject commit", reading)

    def test_user_diff_submodule_keeps_submodule_patch(self):
        sh("git", "config", "diff.submodule", "log", cwd=self.repo)
        self.shift_submodule()
        data, reading = self.prepared()
        f = self.submodule_file(data)
        self.assertIn("diff --git a/sub b/sub", f["patch"])
        self.assertIn(f"-Subproject commit {'1' * 40}\n+Subproject commit {'2' * 40}", f["patch"])
        self.assertEqual(f["category"], "nocontent")
        self.assertNotIn("Subproject commit", reading)

    def test_shifted_submodule_leaves_other_files_alone(self):
        """Обычный файл в том же MR разбирается как раньше: строки и патч на месте."""
        self.add_submodule()
        with open(os.path.join(self.repo, "a.txt"), "wb") as f:
            f.write(b"two\n")
        sh("git", "update-index", "--add", "--cacheinfo", f"160000,{'2' * 40},sub", cwd=self.repo)
        sh("git", "add", "a.txt", cwd=self.repo)
        sh("git", "commit", "-q", "-m", "shift", cwd=self.repo)
        data, _ = self.prepared()
        (a,) = [f for f in data["files"] if f["new"] == "a.txt"]
        self.assertEqual(a["lines"], ["two"])
        self.assertEqual(a["category"], "read")
        self.assertIn("-one\n+two", a["patch"])
        self.assertEqual(self.submodule_file(data)["lines"], [])

    def test_prepare_with_submodule_in_worktree(self):
        """Живой разбор рабочего дерева читает файлы тем же кодом, что и разбор диапазона."""
        self.commit("a.txt", b"one\n")
        sh("git", "update-index", "--add", "--cacheinfo", f"160000,{'1' * 40},sub", cwd=self.repo)
        # Каталог на месте гитлинка: без него git add -A снимка посчитал бы сабмодуль удалённым
        os.mkdir(os.path.join(self.repo, "sub"))
        out = os.path.join(self.tmp, "out")
        r = self.tool("prepare", "--dir", out, cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(out, "map.json")) as f:
            data = json.load(f)
        sub = self.submodule_file(data)
        self.assertEqual(sub["lines"], [])
        self.assertIn(f"+Subproject commit {'1' * 40}", sub["patch"])

    def test_card_does_not_read_files(self):
        self.add_submodule()
        r = self.tool("prepare", "HEAD~..HEAD", cwd=self.repo)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ОСТАЛЬНОЕ — читать (1)\n  sub", json.loads(r.stdout)["card"])

    def test_card_is_printed_before_files_are_read(self):
        self.add_submodule()
        r = self.tool("prepare", "HEAD~..HEAD", "--dir", os.path.join(self.tmp, "out"), cwd=self.repo)
        self.assertIn("ОСТАЛЬНОЕ — читать (1)\n  sub", json.loads(r.stdout)["card"])

    def test_no_changes_is_message_and_exit_1(self):
        self.change()
        r = self.tool("prepare", "HEAD..HEAD", cwd=self.repo)
        self.assertEqual(
            (r.returncode, json.loads(r.stdout)["display"], r.stderr), (1, "HEAD..HEAD: изменений нет", "")
        )

    def test_git_failure_is_message_without_traceback(self):
        self.commit("a.txt", b"one\n")
        r = self.tool("prepare", "нет-такой..HEAD", cwd=self.repo)
        self.assertEqual(r.returncode, 4)
        self.assertTrue(r.stderr.startswith("agent-diff: git rev-parse нет-такой\n"), r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_outside_repository(self):
        r = self.tool("prepare", cwd=self.tmp)
        self.assertEqual(r.returncode, 4)
        self.assertEqual(r.stderr.strip(), "agent-diff: не git-репозиторий; запустите внутри репозитория")

    def test_missing_remote(self):
        self.commit("a.txt", b"one\n")
        r = self.tool("prepare", "https://github.com/other/repo/pull/1", cwd=self.repo)
        self.assertEqual(r.returncode, 4)
        self.assertEqual(
            r.stderr.strip(),
            "agent-diff: в репозитории нет remote для github.com/other/repo; запустите в клоне github.com/other/repo",
        )

    def test_permission_denied(self):
        self.change()
        locked = os.path.join(self.tmp, "locked")
        os.makedirs(locked, mode=0o500)
        self.addCleanup(os.chmod, locked, 0o700)
        r = self.tool("prepare", "HEAD~..HEAD", "--dir", os.path.join(locked, "out"), cwd=self.repo)
        self.assertEqual(r.returncode, 3)
        self.assertTrue(r.stderr.startswith("agent-diff: нет прав на "), r.stderr)
        self.assertIn("; проверьте права или укажите другой каталог", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_annotate_corrupt_json_exits_1_and_writes_nothing(self):
        self.change()
        out = os.path.join(self.tmp, "out")
        self.tool("prepare", "HEAD~..HEAD", "--dir", out, cwd=self.repo)
        r = self.tool("annotate", out, cwd=self.repo, stdin='{"op": "summary"')
        self.assertEqual(r.returncode, 1)
        self.assertIn("невалидный JSON", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertFalse(os.path.exists(catalog.journal_file(out)))

    def test_annotate_lists_every_violation_in_stderr_with_exit_1_and_stops_server(self):
        self.change()
        out = os.path.join(self.tmp, "out")
        self.tool("prepare", "HEAD~..HEAD", "--dir", out, cwd=self.repo)
        self.addCleanup(lambda: self.tool("stop", out, cwd=self.repo))
        ops = json.dumps(
            [
                {"op": "summary", "text": 1},
                {"op": "groups", "groups": [{"title": "g", "files": [{"path": "a.txt", "role": "x"}]}]},
            ]
        )
        r = self.tool("annotate", out, cwd=self.repo, stdin=ops)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, "")
        self.assertIn("op[0].text:", r.stderr)
        self.assertIn("op[1].groups[0].files[0].role:", r.stderr)
        self.assertFalse(os.path.exists(catalog.journal_file(out)))

    def test_annotate_names_file_in_two_groups(self):
        self.change()
        out = os.path.join(self.tmp, "out")
        self.tool("prepare", "HEAD~..HEAD", "--dir", out, cwd=self.repo)
        self.addCleanup(lambda: self.tool("stop", out, cwd=self.repo))
        ops = json.dumps(
            [
                {
                    "op": "groups",
                    "groups": [
                        {"title": "a", "files": [{"path": "a.txt"}]},
                        {"title": "b", "files": [{"path": "a.txt"}]},
                    ],
                }
            ]
        )
        r = self.tool("annotate", out, cwd=self.repo, stdin=ops)
        self.assertEqual(r.returncode, 1)
        self.assertIn("groups[1].files[0]: файл a.txt уже в группе groups[0]", r.stderr)

    def test_annotate_jsonl_prints_issued_ids_and_wakes_server(self):
        self.change()
        out = os.path.join(self.tmp, "out")
        self.tool("prepare", "HEAD~..HEAD", "--dir", out, cwd=self.repo)
        self.addCleanup(lambda: self.tool("stop", out, cwd=self.repo))
        jsonl = "\n".join(
            [
                json.dumps({"op": "summary", "text": "суть"}),
                json.dumps(
                    {"op": "groups", "groups": [{"title": "G", "description": "desc", "files": [{"path": "a.txt"}]}]}
                ),
                json.dumps({"op": "comment", "path": "a.txt", "side": "new", "line": 1, "text": "комментарий"}),
            ]
        )
        r = self.tool("annotate", out, cwd=self.repo, stdin=jsonl)
        self.assertEqual(r.returncode, 0, r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["ids"], [1, 2, 3])
        self.assertIn("#1", payload["display"])
        self.assertTrue(catalog.has_url(out))

    def test_target_error_is_message(self):
        self.commit("a.txt", b"one\n")
        r = self.tool("prepare", "6", cwd=self.repo)
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith("agent-diff: 6 — не ссылка и не диапазон; дайте ссылку"), r.stderr)


class PrepareThreads(unittest.TestCase):
    """--prepare по PR: сводка обсуждений, threads.json и деградация без gh."""

    GITHUB: ClassVar[dict] = {
        "data": {
            "repository": {
                "pullRequest": {
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": False, "endCursor": None},
                        "nodes": [
                            {
                                "id": "PRRT_1",
                                "isResolved": False,
                                "isOutdated": False,
                                "path": "a.py",
                                "line": 2,
                                "originalLine": 2,
                                "diffSide": "RIGHT",
                                "subjectType": "LINE",
                                "comments": {
                                    "nodes": [
                                        {
                                            "id": "c1",
                                            "databaseId": 11,
                                            "author": {"login": "rev", "__typename": "User"},
                                            "body": "а почему 200?",
                                            "createdAt": "2026-01-01T00:00:00Z",
                                            "url": "https://github.com/corp/app/pull/1#c11",
                                        }
                                    ]
                                },
                            }
                        ],
                    }
                }
            }
        }
    }

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="agent-diff-threads-")
        self.addCleanup(shutil.rmtree, self.tmp)
        self.env = dict(
            os.environ,
            GIT_CONFIG_GLOBAL=os.path.join(self.tmp, "gitconfig"),
            GIT_CONFIG_NOSYSTEM="1",
            GIT_AUTHOR_NAME="t",
            GIT_AUTHOR_EMAIL="t@t",
            GIT_COMMITTER_NAME="t",
            GIT_COMMITTER_EMAIL="t@t",
            XDG_CONFIG_HOME=os.path.join(self.tmp, "config"),
        )
        hub = os.path.join(self.tmp, "hub")
        self.git("init", "-q", "-b", "main", hub)
        self.write(hub, "a.py", "def f():\n    return 1\n")
        self.git("-C", hub, "add", "-A")
        self.git("-C", hub, "commit", "-qm", "init")
        self.git("-C", hub, "checkout", "-qb", "feature")
        self.write(hub, "a.py", "def f():\n    return 200\n")
        self.git("-C", hub, "commit", "-qam", "feat")
        self.git("-C", hub, "update-ref", "refs/pull/1/head", "HEAD")
        self.git("-C", hub, "checkout", "-q", "main")
        self.work = os.path.join(self.tmp, "work")
        self.git("clone", "-q", hub, self.work)
        self.git("-C", self.work, "config", f"url.{hub}.insteadOf", "https://github.com/corp/app")
        self.git("-C", self.work, "remote", "set-url", "origin", "https://github.com/corp/app")
        # Путь без gh: из нужных prepare инструментов оставляем git, difftastic не обязателен
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        for tool in ("git", "difft"):
            found = shutil.which(tool)
            if found:
                os.symlink(found, os.path.join(self.bin, tool))

    def git(self, *args):
        subprocess.run(["git", *args], check=True, capture_output=True, env=self.env)

    def write(self, root, name, text):
        with open(os.path.join(root, name), "w") as f:
            f.write(text)

    def prepare(self):
        env = dict(self.env, PATH=self.bin)
        out = os.path.join(self.tmp, "out")
        r = subprocess.run(
            [
                sys.executable,
                "-B",
                os.path.join(SCRIPTS, "agent-diff"),
                "prepare",
                "https://github.com/corp/app/pull/1",
                "--dir",
                out,
            ],
            cwd=self.work,
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        return r, out

    def test_import_threads_writes_threads_file_and_compact_summary(self):
        # --prepare без gh даёт карту; импорт идёт через модуль с подменным адаптером CLI
        r, out = self.prepare()
        self.assertEqual(r.returncode, 0, r.stderr)
        data = catalog.read_analysis(out)
        self.assertEqual(data["review"], {"kind": "pr", "number": 1, "host": "github.com", "repo": "corp/app"})
        threads, warning = external.import_threads(
            out, data["root"], data["review"], data["files"], runner=lambda root, cmd: (self.GITHUB, None)
        )
        self.assertIsNone(warning)
        with open(os.path.join(out, "threads.json")) as f:
            [thread] = json.load(f)
        self.assertEqual((thread["external_id"], thread["line"]), ("gh:PRRT_1", 2))
        self.assertEqual(
            external.compact_threads(threads),
            [
                {
                    "external_id": "gh:PRRT_1",
                    "source": "github",
                    "path": "a.py",
                    "side": "new",
                    "line": 2,
                    "outdated": False,
                    "author": "rev",
                    "text": "а почему 200?",
                    "url": "https://github.com/corp/app/pull/1#c11",
                }
            ],
        )

    def test_without_gh_import_is_skipped_with_warning(self):
        r, out = self.prepare()
        self.assertEqual(r.returncode, 0, r.stderr)
        payload = json.loads(r.stdout)
        self.assertEqual(payload["threads"], [])
        self.assertIn("нет gh", payload["threads_warning"])
        self.assertTrue(any("нет gh" in e["problem"] for e in payload["env"]))
        self.assertFalse(os.path.exists(os.path.join(out, "threads.json")))


if __name__ == "__main__":
    unittest.main()
