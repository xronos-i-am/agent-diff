"""Разбор цели agent-diff на настоящем git: хостинг — bare-репозиторий, к которому адреса GitHub и
GitLab ведут через insteadOf, а gh и glab — подставные скрипты, которые пишут свои аргументы в журнал."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

# __pycache__ рядом с resolve.py попал бы в установленный скилл
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts"))
import gitcmd
import resolve

# Ответ — файл <имя>.json: объект отдаётся на любой вызов, а список пар [подстрока, ответ] — на первый вызов,
# в аргументах которого есть подстрока; без ответа CLI падает, как без доступа
FAKE_CLI = """#!/usr/bin/env python3
import json, os, sys
name = os.path.basename(sys.argv[0])
args = " ".join(sys.argv[1:])
with open(os.environ["FAKE_LOG"], "a") as f:
    f.write(f"{name} {args}\\n")
with open(os.environ["FAKE_LOG"] + ".cwd", "w") as f:
    f.write(os.getcwd())
try:
    with open(os.path.join(os.environ["FAKE_DIR"], name + ".json")) as f:
        answers = json.load(f)
except OSError:
    sys.exit(1)
if isinstance(answers, list):
    answers = next((a for needle, a in answers if needle in args), None)
if answers is None:
    sys.exit(1)
print(json.dumps(answers))
"""


def sh(*args, cwd=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, name, text):
    with open(os.path.join(repo, name), "w") as f:
        f.write(text)
    sh("git", "add", name, cwd=repo)
    sh("git", "commit", "-q", "-m", f"{name}: {text}", "-m", f"тело {name}", cwd=repo)
    return sh("git", "rev-parse", "HEAD", cwd=repo)


class Base(unittest.TestCase):
    """Хостинг corp/app: main, release, PR #6 и MR !7 из feature в main, PR #8 в release, PR #9 влит
    merge-коммитом в trunk, PR #10 — squash-коммитом в trunk2.
    Клон work: origin — форк me/app без PR, upstream — corp/app на GitHub, gl — тот же
    репозиторий как grp/sub/app на GitLab."""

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
                "FAKE_DIR": os.path.join(cls.tmp, "fake"),
                "FAKE_LOG": os.path.join(cls.tmp, "fake.log"),
                "PATH": os.path.join(cls.tmp, "bin") + os.pathsep + os.environ["PATH"],
            },
        )
        cls.env.start()
        os.makedirs(os.path.join(cls.tmp, "bin"))
        for name in ("gh", "glab"):
            path = os.path.join(cls.tmp, "bin", name)
            with open(path, "w") as f:
                f.write(FAKE_CLI)
            os.chmod(path, 0o755)

        src = os.path.join(cls.tmp, "src")
        sh("git", "init", "-q", "-b", "main", src)
        cls.root = commit(src, "a.txt", "1")
        cls.main = commit(src, "a.txt", "2")
        sh("git", "checkout", "-q", "-b", "release", cls.root, cwd=src)
        cls.release = commit(src, "r.txt", "1")
        sh("git", "checkout", "-q", "-b", "to-release", cwd=src)
        cls.pr8 = commit(src, "r.txt", "2")
        sh("git", "checkout", "-q", "-b", "feature", cls.main, cwd=src)
        cls.feature1 = commit(src, "f.txt", "1")
        cls.feature = commit(src, "f.txt", "2")
        # PR #9 влит merge-коммитом в trunk, PR #10 — squash-коммитом в trunk2
        sh("git", "checkout", "-q", "-b", "merged", cls.main, cwd=src)
        cls.m1 = commit(src, "m.txt", "1")
        cls.m2 = commit(src, "m.txt", "2")
        sh("git", "checkout", "-q", "-b", "trunk", cls.main, cwd=src)
        # Основная ветка ушла вперёд, пока MR жил: её коммит не должен попасть в разбор влитого MR
        commit(src, "t.txt", "1")
        sh("git", "merge", "-q", "--no-ff", "-m", "Merge PR 9", "merged", cwd=src)
        cls.merge = sh("git", "rev-parse", "HEAD", cwd=src)
        sh("git", "checkout", "-q", "-b", "trunk2", cls.main, cwd=src)
        cls.squash = commit(src, "m.txt", "2")
        sh("git", "checkout", "-q", "main", cwd=src)

        cls.hub = os.path.join(cls.tmp, "hub.git")
        sh("git", "clone", "-q", "--bare", src, cls.hub)
        sh("git", "-C", cls.hub, "branch", "-D", "feature", "to-release", "merged")
        for ref, sha in (
            ("refs/pull/9/head", cls.m2),
            ("refs/merge-requests/9/head", cls.m2),
            ("refs/pull/10/head", cls.m2),
            ("refs/pull/6/head", cls.feature),
            ("refs/merge-requests/7/head", cls.feature),
            ("refs/pull/8/head", cls.pr8),
        ):
            sh("git", "-C", cls.hub, "update-ref", ref, sha)
        cls.fork = os.path.join(cls.tmp, "fork.git")
        sh("git", "clone", "-q", "--bare", src, cls.fork)
        sh("git", "-C", cls.fork, "branch", "-D", "feature", "to-release", "merged", "trunk", "trunk2")
        for url, to in (
            ("https://github.com/corp/app.git", cls.hub),
            ("git@gitlab.example.com:grp/sub/app.git", cls.hub),
            ("git@github.com:me/app.git", cls.fork),
        ):
            sh("git", "config", "--global", "--add", f"url.{to}.insteadOf", url)

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()
        sh("rm", "-rf", cls.tmp)

    def setUp(self):
        self.work = tempfile.mkdtemp(dir=self.tmp)
        # --no-local: локальный clone взял бы все объекты форка жёсткими ссылками, и коммиты PR
        # оказались бы в клоне без fetch
        sh("git", "clone", "-q", "--no-local", "git@github.com:me/app.git", self.work)
        sh("git", "remote", "add", "upstream", "https://github.com/corp/app.git", cwd=self.work)
        sh("git", "remote", "add", "gl", "git@gitlab.example.com:grp/sub/app.git", cwd=self.work)
        sh("git", "fetch", "-q", "--all", cwd=self.work)
        os.makedirs(os.environ["FAKE_DIR"], exist_ok=True)
        for name in os.listdir(os.environ["FAKE_DIR"]):
            os.remove(os.path.join(os.environ["FAKE_DIR"], name))
        open(os.environ["FAKE_LOG"], "w").close()

    def cli_answers(self, name, data, needle=None):
        """Ответ CLI на любой вызов, а с needle — на вызов с этой подстрокой в аргументах."""
        path = os.path.join(os.environ["FAKE_DIR"], f"{name}.json")
        if needle:
            answers = []
            if os.path.exists(path):
                with open(path) as f:
                    answers = json.load(f)
            data = [*answers, [needle, data]]
        with open(path, "w") as f:
            json.dump(data, f)

    def cli_calls(self):
        with open(os.environ["FAKE_LOG"]) as f:
            return f.read().splitlines()

    def fails(self, *args, root=None):
        with self.assertRaises(resolve.GitError) as e:
            resolve.resolve(root or self.work, *args)
        return str(e.exception)


class ParseLink(unittest.TestCase):
    def test_links(self):
        cases = {
            "https://github.com/corp/app/pull/6": ("pr", "github.com", "corp/app", "6"),
            "https://github.com/corp/app/pull/6/files#diff-1": ("pr", "github.com", "corp/app", "6"),
            "https://gitlab.example.com/grp/sub/app/-/merge_requests/7/diffs?view=parallel": (
                "mr",
                "gitlab.example.com",
                "grp/sub/app",
                "7",
            ),
            "https://github.com/corp/app/commit/abc1234": ("commit", "github.com", "corp/app", "abc1234"),
            "https://github.com/corp/app/pull/6/commits/abc1234def": ("commit", "github.com", "corp/app", "abc1234def"),
            "https://github.com/corp/app/issues/19": ("gh_issue", "github.com", "corp/app", "19"),
            "https://gitlab.example.com/grp/sub/app/-/issues/19#note_1": (
                "gl_issue",
                "gitlab.example.com",
                "grp/sub/app",
                "19",
            ),
            "https://gitlab.example.com/grp/sub/app/-/commit/abc1234?view=parallel": (
                "commit",
                "gitlab.example.com",
                "grp/sub/app",
                "abc1234",
            ),
        }
        for url, want in cases.items():
            with self.subTest(url=url):
                self.assertEqual(resolve.parse_link(url), want)

    def test_not_links(self):
        for target in (
            "https://github.com/corp/app/pull/6x",
            "https://github.com/corp/app/commit/xyz",
            "https://github.com/corp/app",
            "https://github.com/corp/app/issues/x",
            "123",
            "main...feature",
            "origin/feature",
        ):
            with self.subTest(target=target):
                self.assertIsNone(resolve.parse_link(target))

    def test_remote_url(self):
        cases = {
            "git@github.com:Corp/App.git": ("github.com", "Corp/App"),
            "ssh://git@gitlab.example.com:2222/grp/sub/app.git": ("gitlab.example.com", "grp/sub/app"),
            "https://user:token@GitHub.com/corp/app": ("GitHub.com", "corp/app"),
            "https://github.com/corp/app.git/": ("github.com", "corp/app"),
        }
        for url, want in cases.items():
            with self.subTest(url=url):
                m = resolve.REMOTE_URL.match(url)
                self.assertEqual((m["host"], m["path"]), want)
        self.assertIsNone(resolve.REMOTE_URL.match("/srv/git/app.git"))

    def test_short_target(self):
        self.assertEqual(resolve.short_target("https://github.com/corp/app/pull/6/files"), "pr-6")
        self.assertEqual(resolve.short_target("https://gitlab.example.com/g/app/-/merge_requests/7"), "mr-7")
        self.assertEqual(resolve.short_target("https://github.com/corp/app/commit/" + "a" * 40), "commit-" + "a" * 10)
        self.assertEqual(resolve.short_target("https://github.com/corp/app/issues/19"), "issue-19")
        self.assertEqual(resolve.short_target("https://gitlab.example.com/g/app/-/issues/19"), "issue-19")
        self.assertEqual(resolve.short_target("21"), "21")
        self.assertEqual(resolve.short_target("feature/login"), "feature/login")
        self.assertEqual(resolve.short_target("origin/feature"), "origin/feature")
        self.assertEqual(resolve.short_target(None), "worktree")


def s7(sha):
    return sha[:7]


def calls_to_cli(test):
    return test.cli_calls()


class PullRequest(Base):
    def set_head(self, remote, branch):
        sh("git", "remote", "set-head", remote, branch, cwd=self.work)

    def test_link_picks_remote_of_repository_not_origin(self):
        t = resolve.resolve(self.work, "https://github.com/corp/app/pull/6/files")
        self.assertEqual((t.old, t.head), (self.main, self.feature))
        self.assertEqual(t.title, "PR #6 corp/app")
        self.assertEqual(t.span, f"upstream/main...PR #6 ({s7(self.main)}..{s7(self.feature)})")
        self.assertEqual(t.review, {"kind": "pr", "number": 6, "host": "github.com", "repo": "corp/app"})

    def test_cli_is_never_called(self):
        resolve.resolve(self.work, "https://github.com/corp/app/pull/6")
        resolve.resolve(self.work, "6")
        self.assertEqual(self.cli_calls(), [])

    def test_head_is_named_by_remote_branch_at_same_commit(self):
        sh("git", "fetch", "-q", "upstream", f"+{self.feature}:refs/remotes/upstream/feature-2", cwd=self.work)
        t = resolve.resolve(self.work, "https://github.com/corp/app/pull/6")
        self.assertEqual(t.span, f"upstream/main...upstream/feature-2 ({s7(self.main)}..{s7(self.feature)})")

    def test_path_case_does_not_matter(self):
        self.assertEqual(resolve.resolve(self.work, "https://github.com/Corp/App/pull/6").head, self.feature)

    def test_merged_by_merge_commit_shows_its_commits(self):
        self.set_head("upstream", "trunk")
        t = resolve.resolve(self.work, "https://github.com/corp/app/pull/9")
        self.assertEqual((t.old, t.head), (self.main, self.m2))
        self.assertEqual(t.span, f"PR #9 влит в {s7(self.merge)}")
        self.assertEqual(t.review, {"kind": "pr", "number": 9, "host": "github.com", "repo": "corp/app"})

    def test_merged_by_squash_is_unchanged(self):
        self.set_head("upstream", "trunk2")
        t = resolve.resolve(self.work, "https://github.com/corp/app/pull/10")
        self.assertEqual((t.old, t.head), (self.main, self.m2))
        self.assertEqual(t.span, f"upstream/trunk2...PR #10 ({s7(self.main)}..{s7(self.m2)})")

    def test_fast_forward_has_no_changes(self):
        # Голова в основной ветке, merge-коммита нет
        sh("git", "update-ref", "refs/pull/11/head", self.main, cwd=self.hub)
        self.addCleanup(sh, "git", "update-ref", "-d", "refs/pull/11/head", cwd=self.hub)
        t = resolve.resolve(self.work, "https://github.com/corp/app/pull/11")
        self.assertEqual(t.old, t.head)

    def test_base_is_main_branch_of_remote_not_pr_target(self):
        self.set_head("upstream", "release")
        t = resolve.resolve(self.work, "https://github.com/corp/app/pull/8")
        self.assertEqual((t.old, t.head), (self.release, self.pr8))
        self.assertTrue(t.span.startswith("upstream/release...PR #8"))

    def test_stale_base_is_fetched(self):
        sh("git", "update-ref", "refs/remotes/upstream/main", self.root, cwd=self.work)
        old = resolve.resolve(self.work, "https://github.com/corp/app/pull/6").old
        self.assertEqual(old, self.main)
        self.assertEqual(sh("git", "rev-parse", "upstream/main", cwd=self.work), self.main)

    def test_link_to_other_repository_names_it(self):
        msg = self.fails("https://github.com/other/repo/pull/1")
        self.assertEqual(
            msg,
            "в репозитории нет remote для github.com/other/repo; запустите в клоне github.com/other/repo",
        )


class MergeRequest(Base):
    def test_link_with_nested_groups(self):
        t = resolve.resolve(self.work, "https://gitlab.example.com/grp/sub/app/-/merge_requests/7/diffs")
        self.assertEqual((t.old, t.head), (self.main, self.feature))
        self.assertEqual(t.title, "MR !7 grp/sub/app")
        self.assertEqual(t.span, f"gl/main...MR !7 ({s7(self.main)}..{s7(self.feature)})")
        self.assertEqual(t.review, {"kind": "mr", "number": 7, "host": "gitlab.example.com", "repo": "grp/sub/app"})
        self.assertEqual(self.cli_calls(), [])

    def test_merged_by_merge_commit_shows_its_commits(self):
        sh("git", "remote", "set-head", "gl", "trunk", cwd=self.work)
        t = resolve.resolve(self.work, "https://gitlab.example.com/grp/sub/app/-/merge_requests/9")
        self.assertEqual((t.old, t.head), (self.main, self.m2))
        self.assertEqual(t.span, f"MR !9 влит в {s7(self.merge)}")


class Commit(Base):
    def test_local_commit_against_parent(self):
        t = resolve.resolve(self.work, f"https://github.com/corp/app/commit/{self.main[:7]}")
        self.assertEqual((t.old, t.head), (self.root, self.main))
        self.assertEqual(t.title, f"Коммит {self.main[:10]} corp/app")
        self.assertEqual(t.span, f"коммит {s7(self.main)}")
        # У коммита нет PR/MR: кнопки «В PR/MR» на странице не будет
        self.assertIsNone(t.review)

    def test_missing_commit_is_fetched_from_remote_of_repository(self):
        # feature есть только в refs/pull/6/head хостинга: ни в ветках, ни в клоне его нет
        sh("git", "config", "uploadpack.allowAnySHA1InWant", "true", cwd=self.hub)
        t = resolve.resolve(self.work, f"https://github.com/corp/app/pull/6/commits/{self.feature}")
        self.assertEqual((t.old, t.head), (self.feature1, self.feature))

    def test_missing_short_hash_asks_for_full(self):
        msg = self.fails(f"https://github.com/corp/app/commit/{self.feature[:7]}")
        self.assertEqual(msg, f"нет коммита {self.feature[:7]} ни локально, ни в upstream; дайте полный хеш")

    def test_root_commit_is_against_empty_tree(self):
        t = resolve.resolve(self.work, f"https://github.com/corp/app/commit/{self.root}")
        self.assertEqual((t.old, t.head), (resolve.EMPTY_TREE, self.root))
        files = sh("git", "diff", "--name-only", t.old, t.head, cwd=self.work)
        self.assertEqual(files, "a.txt")

    def test_gitlab_commit(self):
        t = resolve.resolve(self.work, f"https://gitlab.example.com/grp/sub/app/-/commit/{self.main}")
        self.assertEqual((t.old, t.head), (self.root, self.main))
        self.assertIn(" grp/sub/app", t.title)


class Range(Base):
    def test_ranges(self):
        t = resolve.resolve(self.work, f"{self.release}...{self.main}")
        self.assertEqual((t.old, t.head), (self.root, self.main))
        self.assertEqual(t.span, f"{self.release}...{self.main} ({s7(self.root)}..{s7(self.main)})")
        t = resolve.resolve(self.work, f"{self.root}..{self.main}")
        self.assertEqual((t.old, t.head), (self.root, self.main))
        self.assertEqual(t.span, f"{self.root}..{self.main} ({s7(self.root)}..{s7(self.main)})")


class Issue(Base):
    GH = "https://github.com/corp/app/issues/19"
    GL = "https://gitlab.example.com/grp/sub/app/-/issues/19"

    def closed_by(self, *nodes):
        data = {"data": {"repository": {"issue": {"closedByPullRequestsReferences": {"nodes": list(nodes)}}}}}
        self.cli_answers("gh", data, "graphql")

    def pr(self, n, state):
        return {"url": f"https://github.com/corp/app/pull/{n}", "state": state}

    def test_github_single_pr_is_resolved_as_pr(self):
        self.closed_by(self.pr(6, "MERGED"))
        t = resolve.resolve(self.work, self.GH)
        self.assertEqual((t.old, t.head), (self.main, self.feature))
        self.assertEqual(t.title, "Issue #19 → PR #6 corp/app")
        self.assertTrue(t.span.startswith("upstream/main...PR #6"))
        self.assertIn("gh api graphql", self.cli_calls()[0])

    def test_github_pr_closed_without_merge_does_not_count(self):
        self.closed_by(self.pr(8, "CLOSED"), self.pr(6, "OPEN"))
        self.assertEqual(resolve.resolve(self.work, self.GH).head, self.feature)

    def test_github_several_prs_are_listed(self):
        self.closed_by(self.pr(6, "OPEN"), self.pr(8, "MERGED"))
        msg = self.fails(self.GH)
        self.assertIn("несколько PR или MR", msg)
        self.assertIn("  https://github.com/corp/app/pull/6 — открыт", msg)
        self.assertIn("  https://github.com/corp/app/pull/8 — влит", msg)

    def test_github_merged_pr_is_resolved_by_its_commits(self):
        self.closed_by({"url": "https://github.com/corp/app/pull/9", "state": "MERGED"})
        sh("git", "remote", "set-head", "upstream", "trunk", cwd=self.work)
        t = resolve.resolve(self.work, self.GH)
        self.assertEqual((t.old, t.head), (self.main, self.m2))
        self.assertTrue(t.title.startswith("Issue #19 → PR #9 corp/app"))

    def test_github_failing_timeline_is_error(self):
        self.closed_by()
        self.assertIn("не вернул ленту", self.fails(self.GH))

    def test_github_commits_from_timeline_when_no_prs(self):
        self.closed_by()
        events = [
            {"event": "labeled"},
            {"event": "referenced", "commit_id": self.feature1},
            {"event": "referenced", "commit_id": self.feature1},
            {"event": "referenced", "commit_id": self.feature},
        ]
        self.cli_answers("gh", events, "/timeline")
        t = resolve.resolve(self.work, self.GH)
        self.assertEqual((t.old, t.head), (self.main, self.feature))
        self.assertEqual(t.span, f"issue #19 ({s7(self.main)}..{s7(self.feature)})")

    def test_github_nothing_found_suggests_link(self):
        self.closed_by()
        self.cli_answers("gh", [], "/timeline")
        msg = self.fails(self.GH)
        self.assertIn("нет закрывающих PR или MR и упомянутых коммитов", msg)
        self.assertIn("дайте ссылку на PR, MR или коммит, диапазон A...B или запустите без цели", msg)

    def test_github_without_cli_is_error(self):
        with mock.patch.object(resolve.shutil, "which", return_value=None):
            msg = self.fails(self.GH)
        self.assertIn("без gh не разобрать", msg)

    def test_gitlab_single_mr_is_resolved_as_mr(self):
        self.cli_answers(
            "glab",
            [{"web_url": "https://gitlab.example.com/grp/sub/app/-/merge_requests/7", "state": "opened"}],
            "closed_by",
        )
        t = resolve.resolve(self.work, self.GL)
        self.assertEqual((t.old, t.head), (self.main, self.feature))
        self.assertEqual(t.title, "Issue #19 → MR !7 grp/sub/app")
        self.assertIn("projects/grp%2Fsub%2Fapp/issues/19/closed_by", self.cli_calls()[0])

    def test_gitlab_several_mrs_skip_closed_and_are_listed(self):
        mrs = [
            {"web_url": "https://gitlab.example.com/grp/sub/app/-/merge_requests/7", "state": "opened"},
            {"web_url": "https://gitlab.example.com/grp/sub/app/-/merge_requests/8", "state": "merged"},
            {"web_url": "https://gitlab.example.com/grp/sub/app/-/merge_requests/9", "state": "closed"},
        ]
        self.cli_answers("glab", mrs, "closed_by")
        msg = self.fails(self.GL)
        self.assertIn("merge_requests/7 — открыт", msg)
        self.assertIn("merge_requests/8 — влит", msg)
        self.assertNotIn("merge_requests/9", msg)

    def test_gitlab_commits_from_notes_when_no_mrs(self):
        self.cli_answers("glab", [], "closed_by")
        notes = [
            {"system": False, "body": f"mentioned in commit {self.root}"},
            {"system": True, "body": f"mentioned in commit {self.feature1}"},
            {"system": True, "body": "changed the description"},
            {"system": True, "body": f"mentioned in commit {self.feature}"},
        ]
        self.cli_answers("glab", notes, "/notes")
        t = resolve.resolve(self.work, self.GL)
        self.assertEqual((t.old, t.head), (self.main, self.feature))

    def test_gitlab_without_cli_is_error(self):
        with mock.patch.object(resolve.shutil, "which", return_value=None):
            msg = self.fails(self.GL)
        self.assertIn("без glab не разобрать", msg)


class Bare(Base):
    """Голый аргумент: сначала MR или PR по git ls-remote, потом ветка, тег и хеш; CLI не зовётся."""

    def test_number_finds_pr_of_upstream_in_fork_clone(self):
        t = resolve.resolve(self.work, "6")
        self.assertEqual((t.old, t.head), (self.main, self.feature))
        self.assertEqual(t.title, "PR #6 corp/app")
        self.assertEqual(t.review, {"kind": "pr", "number": 6, "host": "github.com", "repo": "corp/app"})
        self.assertEqual(self.cli_calls(), [])

    def test_number_kind_follows_found_ref(self):
        t = resolve.resolve(self.work, "7")
        self.assertEqual(t.title, "MR !7 corp/app")
        self.assertEqual(t.head, self.feature)

    def test_failing_ls_remote_is_error(self):
        sh("git", "remote", "set-url", "upstream", "/нет/такого/репозитория", cwd=self.work)
        self.assertIn("ls-remote upstream", self.fails("6"))

    def test_unknown_number_goes_on_as_branch_tag_hash(self):
        self.assertIn("не ссылка и не диапазон", self.fails("999"))

    def test_branch_without_pr_is_its_commits_from_main_branch(self):
        sh("git", "checkout", "-q", "-b", "feature/login", "origin/main", cwd=self.work)
        mine = commit(self.work, "f.txt", "1")
        sh("git", "checkout", "-q", "main", cwd=self.work)
        t = resolve.resolve(self.work, "feature/login")
        self.assertEqual((t.old, t.head), (self.main, mine))
        self.assertEqual(t.span, f"origin/main...feature/login ({s7(self.main)}..{s7(mine)})")
        self.assertEqual(self.cli_calls(), [])

    def test_remote_branch_is_from_main_branch_of_its_remote(self):
        t = resolve.resolve(self.work, "upstream/release")
        self.assertEqual((t.old, t.head), (self.root, self.release))
        self.assertTrue(t.span.startswith("upstream/main...upstream/release"))

    def test_remote_branch_by_short_name(self):
        self.assertEqual(resolve.resolve(self.work, "release").head, self.release)

    def test_hash_is_one_commit_against_first_parent(self):
        t = resolve.resolve(self.work, self.main[:8])
        self.assertEqual((t.old, t.head), (self.root, self.main))
        self.assertEqual(t.span, f"коммит {s7(self.main)}")
        self.assertEqual(self.cli_calls(), [])

    def test_tag_is_one_commit_against_first_parent(self):
        sh("git", "tag", "-a", "-m", "v1", "v1", self.main, cwd=self.work)
        t = resolve.resolve(self.work, "v1")
        self.assertEqual((t.old, t.head), (self.root, self.main))
        self.assertEqual(t.span, f"тег v1 ({s7(self.main)})")
        self.assertEqual(self.cli_calls(), [])

    def test_other_strings_are_not_links(self):
        msg = self.fails("нет-такого")
        self.assertIn("нет-такого — не ссылка и не диапазон", msg)
        self.assertIn("ветку, тег или хеш", msg)


def write(repo, name, text):
    with open(os.path.join(repo, name), "w") as f:
        f.write(text)


def tree(repo, rev):
    return sh("git", "ls-tree", "-r", "--name-only", rev, cwd=repo).split("\n")


class WorkTree(Base):
    """Без цели: в основном чекауте клона work — незакоммиченные правки или, без них, HEAD, а в worktree — ещё и его коммиты."""

    def test_clean_checkout_shows_head_commit(self):
        # Незакоммиченного нет — разбирается последний коммит HEAD, а не пустая страница
        t = resolve.resolve(self.work, None)
        self.assertEqual((t.old, t.head), (self.root, self.main))
        self.assertEqual(t.title, f"Коммит {self.main[:10]}")
        self.assertEqual(t.span, f"коммит {s7(self.main)}")

    def test_clean_detached_head_shows_head_commit(self):
        sh("git", "checkout", "-q", "--detach", self.main, cwd=self.work)
        t = resolve.resolve(self.work, None)
        self.assertEqual((t.old, t.head), (self.root, self.main))

    def test_clean_feature_branch_without_commits_has_no_changes(self):
        # Свежая ветка без своих коммитов: последний коммит основной ветки — не её изменения
        sh("git", "checkout", "-q", "-b", "fresh", "origin/main", cwd=self.work)
        t = resolve.resolve(self.work, None)
        self.assertEqual((t.old, t.head), (self.main, self.main))

    def test_snapshot_takes_index_unstaged_and_untracked_but_not_ignored(self):
        write(self.work, ".gitignore", "*.log\n")
        write(self.work, "staged.txt", "1")
        sh("git", "add", "staged.txt", cwd=self.work)
        write(self.work, "a.txt", "правка")
        write(self.work, "new.txt", "1")
        write(self.work, "debug.log", "1")
        status = sh("git", "status", "--porcelain", cwd=self.work)
        old, head, *_ = resolve.resolve(self.work, None)
        self.assertEqual(old, self.main)
        self.assertEqual(sh("git", "rev-parse", f"{head}^", cwd=self.work), self.main)
        self.assertEqual(sorted(tree(self.work, head)), [".gitignore", "a.txt", "new.txt", "staged.txt"])
        self.assertEqual(sh("git", "show", f"{head}:a.txt", cwd=self.work), "правка")
        # Настоящий индекс и рабочее дерево остались как были
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.work), status)

    def test_same_tree_gives_same_snapshot(self):
        # Сервер по хешу снимка узнаёт, что рабочее дерево изменилось: время снимка в хеш не входит
        write(self.work, "a.txt", "правка")
        _, first, *_ = resolve.resolve(self.work, None)
        # Второй снимок — будто позже: git берёт текущее время из этих переменных
        later = "@2000000000 +0000"
        with mock.patch.dict(os.environ, {"GIT_AUTHOR_DATE": later, "GIT_COMMITTER_DATE": later}):
            _, second, *_ = resolve.resolve(self.work, None)
        self.assertEqual(first, second)
        write(self.work, "a.txt", "ещё правка")
        _, third, *_ = resolve.resolve(self.work, None)
        self.assertNotEqual(first, third)

    def test_branch_of_main_checkout_shows_its_commits(self):
        # В основном чекауте на ветке feature — коммиты ветки от ветки по умолчанию и незакоммиченное
        sh("git", "checkout", "-q", "-b", "feature", "origin/main", cwd=self.work)
        mine = commit(self.work, "f.txt", "1")
        write(self.work, "f.txt", "2")
        t = resolve.resolve(self.work, None)
        self.assertEqual(t.old, self.main)
        self.assertEqual(sh("git", "rev-parse", f"{t.head}^", cwd=self.work), mine)
        self.assertEqual(t.span, "origin/main...feature + незакоммиченное")

    def test_main_checkout_on_default_branch_shows_only_uncommitted(self):
        # На ветке по умолчанию — только незакоммиченное поверх HEAD
        commit(self.work, "a.txt", "3")
        write(self.work, "a.txt", "правка")
        t = resolve.resolve(self.work, None)
        self.assertNotEqual(t.old, t.head)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=self.work), t.old)
        self.assertEqual(t.span, "main + незакоммиченное")

    def test_detached_head_shows_only_uncommitted(self):
        sh("git", "checkout", "-q", "--detach", self.main, cwd=self.work)
        write(self.work, "a.txt", "правка")
        t = resolve.resolve(self.work, None)
        self.assertEqual(t.old, self.main)
        self.assertEqual(t.span, "main + незакоммиченное")

    def add_worktree(self):
        worktree = self.work + "-wt"
        sh("git", "worktree", "add", "-q", "-b", "wt", worktree, cwd=self.work)
        return worktree

    def test_worktree_from_merge_base_with_branch_of_main_checkout(self):
        # Невыпушенный коммит main — база worktree, а не чужой коммит в его диффе
        local = commit(self.work, "a.txt", "локально")
        worktree = self.add_worktree()
        mine = commit(worktree, "w.txt", "1")
        commit(self.work, "a.txt", "после worktree")
        write(worktree, "w.txt", "2")
        t = resolve.resolve(worktree, None)
        self.assertEqual(t.old, local)
        self.assertEqual(sh("git", "rev-parse", f"{t.head}^", cwd=worktree), mine)
        self.assertEqual(t.span, "main...wt + незакоммиченное")

    def test_clean_worktree_shows_its_commits(self):
        worktree = self.add_worktree()
        mine = commit(worktree, "w.txt", "1")
        old, head, *_ = resolve.resolve(worktree, None)
        self.assertEqual((old, head), (self.main, mine))

    def test_detached_main_checkout_refuses(self):
        # Worktree вливается в ветку основного чекаута: основная ветка remote дала бы чужие коммиты
        worktree = self.add_worktree()
        sh("git", "checkout", "-q", "--detach", self.root, cwd=self.work)
        commit(worktree, "w.txt", "1")
        self.assertIn("не на ветке", self.fails(None, root=worktree))

    def test_at_head_for_targets_of_this_worktree(self):
        def on_head(arg):
            return resolve.at_head(self.work, resolve.resolve(self.work, arg), arg)

        # Пока мы на main, PR #6 не стоит на голове дерева
        self.assertFalse(on_head("6"))
        # Переключаемся на коммит PR #6 как на ветку feature
        sh("git", "fetch", "-q", "upstream", "refs/pull/6/head:feature", cwd=self.work)
        sh("git", "checkout", "-q", "feature", cwd=self.work)
        self.assertTrue(on_head("feature"))
        self.assertTrue(on_head("6"))
        self.assertTrue(on_head("origin/main...feature"))
        # Хеш HEAD и диапазон, кончающийся на HEAD, тоже живые
        self.assertTrue(on_head(self.feature))
        self.assertTrue(on_head(f"{self.feature1}..{self.feature}"))
        # Диапазон не до HEAD — снимок
        self.assertFalse(on_head(f"{self.feature}..{self.feature1}"))
        # Локальная ветка из другого чекаута на том же коммите — не живая
        sh("git", "branch", "side", cwd=self.work)
        self.assertFalse(on_head("side"))
        # После нового локального коммита PR #6 уже не совпадает с головой дерева
        commit(self.work, "f.txt", "3")
        self.assertFalse(on_head("6"))
        self.assertTrue(on_head("feature"))
        # Отсоединённый HEAD: локальная ветка на этом коммите — не из этого чекаута
        sh("git", "checkout", "-q", "--detach", "HEAD", cwd=self.work)
        self.assertFalse(on_head("feature"))


class Removed(Base):
    def test_base_and_remote_keys_are_gone(self):
        script = os.path.join(os.path.dirname(resolve.__file__), "agent-diff")
        text = sh(sys.executable, "-B", script, "--help")
        for word in ("--base", "--remote", "agent-diff.base"):
            self.assertNotIn(word, text)


class GitVersion(unittest.TestCase):
    def check(self, text):
        done = subprocess.CompletedProcess([], 0, stdout=text)
        with mock.patch.object(gitcmd.subprocess, "run", return_value=done):
            gitcmd.check_git()

    def test_old_git_fails_with_env_code(self):
        with self.assertRaises(gitcmd.GitError) as e:
            self.check("git version 2.30.2\n")
        self.assertEqual(str(e.exception), "нужен git ≥ 2.31, стоит 2.30")
        self.assertEqual(e.exception.code, gitcmd.ENV)

    def test_new_git_passes(self):
        self.check("git version 2.43.0\n")
        self.check("git version 2.31.0\n")


class Help(unittest.TestCase):
    def test_help_names_issue_branch_tag_and_hash(self):
        script = os.path.join(os.path.dirname(resolve.__file__), "agent-diff")
        text = sh(sys.executable, "-B", script, "--help")
        for word in ("issues/19", "ветка, тег или хеш"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
