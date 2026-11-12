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


class PullRequest(Base):
    def test_link_picks_remote_of_repository_not_origin(self):
        self.cli_answers("gh", {"baseRefName": "main"})
        old, head, title = resolve.resolve(self.work, "https://github.com/corp/app/pull/6/files", None, None)
        self.assertEqual((old, head), (self.main, self.feature))
        self.assertEqual(title, "PR #6 corp/app: upstream/main...refs/pr/6")
        self.assertEqual(self.cli_calls(), ["gh pr view 6 -R github.com/corp/app --json baseRefName,state,mergeCommit"])

    def test_path_case_does_not_matter(self):
        _old, head, *_ = resolve.resolve(self.work, "https://github.com/Corp/App/pull/6", None, None)
        self.assertEqual(head, self.feature)

    def test_merged_by_merge_commit_shows_its_commits(self):
        answer = {"baseRefName": "trunk", "state": "MERGED", "mergeCommit": {"oid": self.merge}}
        self.cli_answers("gh", answer)
        old, head, title = resolve.resolve(self.work, "https://github.com/corp/app/pull/9", None, None)
        self.assertEqual((old, head), (self.main, self.m2))
        self.assertEqual(title, f"PR #9 corp/app: {self.merge[:10]}^1...{self.merge[:10]}^2")

    def test_merged_by_squash_is_unchanged(self):
        answer = {"baseRefName": "trunk2", "state": "MERGED", "mergeCommit": {"oid": self.squash}}
        self.cli_answers("gh", answer)
        old, head, title = resolve.resolve(self.work, "https://github.com/corp/app/pull/10", None, None)
        self.assertEqual((old, head), (self.main, self.m2))
        self.assertEqual(title, "PR #10 corp/app: upstream/trunk2...refs/pr/10")

    def test_base_comes_from_pr_target_branch(self):
        self.cli_answers("gh", {"baseRefName": "release"})
        old, head, title = resolve.resolve(self.work, "https://github.com/corp/app/pull/8", None, None)
        self.assertEqual((old, head), (self.release, self.pr8))
        self.assertEqual(title, "PR #8 corp/app: upstream/release...refs/pr/8")

    def test_without_cli_base_is_default_branch(self):
        with mock.patch.object(resolve.shutil, "which", return_value=None):
            old, head, _ = resolve.resolve(self.work, "https://github.com/corp/app/pull/6", None, None)
        self.assertEqual((old, head), (self.main, self.feature))
        self.assertEqual(self.cli_calls(), [])

    def test_failing_cli_is_like_no_cli(self):
        old, head, _ = resolve.resolve(self.work, "https://github.com/corp/app/pull/6", None, None)
        self.assertEqual((old, head), (self.main, self.feature))

    def test_explicit_base_wins(self):
        self.cli_answers("gh", {"baseRefName": "release"})
        old, *_ = resolve.resolve(self.work, "https://github.com/corp/app/pull/6", None, self.root)
        self.assertEqual(old, self.root)
        self.assertEqual(self.cli_calls(), [])

    def test_explicit_remote_wins(self):
        _, head, title = resolve.resolve(self.work, "https://github.com/other/app/pull/6", "upstream", None)
        self.assertEqual(head, self.feature)
        self.assertTrue(title.startswith("PR #6 other/app: upstream/"))

    def test_stale_base_is_fetched(self):
        sh("git", "update-ref", "refs/remotes/upstream/main", self.root, cwd=self.work)
        old, *_ = resolve.resolve(self.work, "https://github.com/corp/app/pull/6", None, None)
        self.assertEqual(old, self.main)
        self.assertEqual(sh("git", "rev-parse", "upstream/main", cwd=self.work), self.main)

    def test_link_to_other_repository_names_it(self):
        msg = self.fails("https://github.com/other/repo/pull/1", None, None)
        self.assertEqual(
            msg,
            "в репозитории нет remote для github.com/other/repo; "
            "запустите в клоне github.com/other/repo или укажите --remote",
        )

    def test_cli_runs_in_repository_not_in_current_directory(self):
        self.cli_answers("gh", {"baseRefName": "main"})
        resolve.resolve(self.work, "https://github.com/corp/app/pull/6", None, None)
        with open(os.environ["FAKE_LOG"] + ".cwd") as f:
            self.assertEqual(f.read().strip(), os.path.realpath(self.work))


class MergeRequest(Base):
    def test_link_with_nested_groups(self):
        self.cli_answers("glab", {"target_branch": "main"})
        old, head, title = resolve.resolve(
            self.work, "https://gitlab.example.com/grp/sub/app/-/merge_requests/7/diffs", None, None
        )
        self.assertEqual((old, head), (self.main, self.feature))
        self.assertEqual(title, "MR !7 grp/sub/app: gl/main...refs/mr/7")
        self.assertEqual(self.cli_calls(), ["glab mr view 7 -R https://gitlab.example.com/grp/sub/app -F json"])

    def test_merged_by_merge_commit_shows_its_commits(self):
        self.cli_answers("glab", {"target_branch": "trunk", "state": "merged", "merge_commit_sha": self.merge})
        old, head, title = resolve.resolve(
            self.work, "https://gitlab.example.com/grp/sub/app/-/merge_requests/9", None, None
        )
        self.assertEqual((old, head), (self.main, self.m2))
        self.assertEqual(title, f"MR !9 grp/sub/app: {self.merge[:10]}^1...{self.merge[:10]}^2")

    def test_explicit_base_does_not_call_cli(self):
        self.cli_answers("glab", {"target_branch": "release"})
        old, *_ = resolve.resolve(
            self.work, "https://gitlab.example.com/grp/sub/app/-/merge_requests/7", None, self.root
        )
        self.assertEqual(old, self.root)
        self.assertEqual(self.cli_calls(), [])


class Commit(Base):
    def test_local_commit_against_parent(self):
        old, head, title = resolve.resolve(self.work, f"https://github.com/corp/app/commit/{self.main[:7]}", None, None)
        self.assertEqual((old, head), (self.root, self.main))
        self.assertEqual(title, f"Коммит {self.main[:10]} corp/app: {self.main[:10]}^..{self.main[:10]}")

    def test_missing_commit_is_fetched_from_remote_of_repository(self):
        # feature есть только в refs/pull/6/head хостинга: ни в ветках, ни в клоне его нет
        sh("git", "config", "uploadpack.allowAnySHA1InWant", "true", cwd=self.hub)
        old, head, *_ = resolve.resolve(
            self.work, f"https://github.com/corp/app/pull/6/commits/{self.feature}", None, None
        )
        self.assertEqual((old, head), (self.feature1, self.feature))

    def test_missing_short_hash_asks_for_full(self):
        msg = self.fails(f"https://github.com/corp/app/commit/{self.feature[:7]}", None, None)
        self.assertEqual(msg, f"нет коммита {self.feature[:7]} ни локально, ни в upstream; дайте полный хеш")

    def test_explicit_base(self):
        old, head, _title = resolve.resolve(
            self.work, f"https://github.com/corp/app/commit/{self.main}", None, self.root
        )
        self.assertEqual((old, head), (self.root, self.main))

    def test_root_commit_needs_base(self):
        msg = self.fails(f"https://github.com/corp/app/commit/{self.root}", None, None)
        self.assertIn("нет родителя; укажите --base", msg)

    def test_gitlab_commit(self):
        old, head, title = resolve.resolve(
            self.work, f"https://gitlab.example.com/grp/sub/app/-/commit/{self.main}", None, None
        )
        self.assertEqual((old, head), (self.root, self.main))
        self.assertIn(" grp/sub/app: ", title)


class Range(Base):
    def test_ranges(self):
        self.assertEqual(
            resolve.resolve(self.work, f"{self.release}...{self.main}", None, None),
            (self.root, self.main, f"{self.release}...{self.main}"),
        )
        self.assertEqual(
            resolve.resolve(self.work, f"{self.root}..{self.main}", None, None),
            (self.root, self.main, f"{self.root}..{self.main}"),
        )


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
        self.cli_answers("gh", {"baseRefName": "main"}, "pr view")
        old, head, title = resolve.resolve(self.work, self.GH, None, None)
        self.assertEqual((old, head), (self.main, self.feature))
        self.assertEqual(title, "Issue #19 → PR #6 corp/app: upstream/main...refs/pr/6")
        self.assertIn("gh api graphql", self.cli_calls()[0])

    def test_github_pr_closed_without_merge_does_not_count(self):
        self.closed_by(self.pr(8, "CLOSED"), self.pr(6, "OPEN"))
        _, head, _ = resolve.resolve(self.work, self.GH, None, None)
        self.assertEqual(head, self.feature)

    def test_github_several_prs_are_listed(self):
        self.closed_by(self.pr(6, "OPEN"), self.pr(8, "MERGED"))
        msg = self.fails(self.GH, None, None)
        self.assertIn("несколько PR или MR", msg)
        self.assertIn("  https://github.com/corp/app/pull/6 — открыт", msg)
        self.assertIn("  https://github.com/corp/app/pull/8 — влит", msg)

    def test_github_merged_pr_is_resolved_by_its_commits(self):
        self.closed_by({"url": "https://github.com/corp/app/pull/9", "state": "MERGED"})
        answer = {"baseRefName": "trunk", "state": "MERGED", "mergeCommit": {"oid": self.merge}}
        self.cli_answers("gh", answer, "pr view")
        old, head, title = resolve.resolve(self.work, self.GH, None, None)
        self.assertEqual((old, head), (self.main, self.m2))
        self.assertTrue(title.startswith("Issue #19 → PR #9 corp/app: "))

    def test_github_failing_timeline_is_error(self):
        self.closed_by()
        self.assertIn("не вернул ленту", self.fails(self.GH, None, None))

    def test_github_commits_from_timeline_when_no_prs(self):
        self.closed_by()
        events = [
            {"event": "labeled"},
            {"event": "referenced", "commit_id": self.feature1},
            {"event": "referenced", "commit_id": self.feature1},
            {"event": "referenced", "commit_id": self.feature},
        ]
        self.cli_answers("gh", events, "/timeline")
        old, head, title = resolve.resolve(self.work, self.GH, None, None)
        self.assertEqual((old, head), (self.main, self.feature))
        self.assertEqual(title, f"Issue #19 corp/app: {self.feature1[:10]}^..{self.feature[:10]}")

    def test_github_nothing_found_suggests_link(self):
        self.closed_by()
        self.cli_answers("gh", [], "/timeline")
        msg = self.fails(self.GH, None, None)
        self.assertIn("нет закрывающих PR или MR и упомянутых коммитов", msg)
        self.assertIn("дайте ссылку на PR, MR или коммит, диапазон A...B или запустите без цели", msg)

    def test_github_without_cli_is_error(self):
        with mock.patch.object(resolve.shutil, "which", return_value=None):
            msg = self.fails(self.GH, None, None)
        self.assertIn("без gh не разобрать", msg)

    def test_gitlab_single_mr_is_resolved_as_mr(self):
        self.cli_answers(
            "glab",
            [{"web_url": "https://gitlab.example.com/grp/sub/app/-/merge_requests/7", "state": "opened"}],
            "closed_by",
        )
        self.cli_answers("glab", {"target_branch": "main"}, "mr view")
        old, head, title = resolve.resolve(self.work, self.GL, None, None)
        self.assertEqual((old, head), (self.main, self.feature))
        self.assertEqual(title, "Issue #19 → MR !7 grp/sub/app: gl/main...refs/mr/7")
        self.assertIn("projects/grp%2Fsub%2Fapp/issues/19/closed_by", self.cli_calls()[0])

    def test_gitlab_several_mrs_skip_closed_and_are_listed(self):
        mrs = [
            {"web_url": "https://gitlab.example.com/grp/sub/app/-/merge_requests/7", "state": "opened"},
            {"web_url": "https://gitlab.example.com/grp/sub/app/-/merge_requests/8", "state": "merged"},
            {"web_url": "https://gitlab.example.com/grp/sub/app/-/merge_requests/9", "state": "closed"},
        ]
        self.cli_answers("glab", mrs, "closed_by")
        msg = self.fails(self.GL, None, None)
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
        old, head, _ = resolve.resolve(self.work, self.GL, None, None)
        self.assertEqual((old, head), (self.main, self.feature))

    def test_gitlab_without_cli_is_error(self):
        with mock.patch.object(resolve.shutil, "which", return_value=None):
            msg = self.fails(self.GL, None, None)
        self.assertIn("без glab не разобрать", msg)


class Bare(Base):
    """Голый аргумент: сначала PR или MR из CLI, потом ветка, тег и хеш."""

    def test_number_goes_to_pr_of_remote(self):
        self.cli_answers("gh", {"url": "https://github.com/corp/app/pull/6", "baseRefName": "main"})
        old, head, title = resolve.resolve(self.work, "6", "upstream", None)
        self.assertEqual((old, head), (self.main, self.feature))
        self.assertEqual(title, "PR #6 corp/app: upstream/main...refs/pr/6")
        self.assertEqual(self.cli_calls()[0], "gh pr view 6 -R github.com/corp/app --json url")

    def test_gitlab_remote_asks_glab(self):
        self.cli_answers("glab", {"web_url": "https://gitlab.example.com/grp/sub/app/-/merge_requests/7"})
        old, head, _ = resolve.resolve(self.work, "7", "gl", None)
        self.assertEqual((old, head), (self.main, self.feature))
        self.assertEqual(self.cli_calls()[0], "glab mr view 7 -R https://gitlab.example.com/grp/sub/app -F json")

    def test_default_remote_is_origin(self):
        self.fails("6", None, None)
        self.assertEqual(self.cli_calls(), ["gh pr view 6 -R github.com/me/app --json url"])

    def test_branch_without_pr_is_its_commits_from_default_branch(self):
        sh("git", "checkout", "-q", "-b", "feature/login", "origin/main", cwd=self.work)
        mine = commit(self.work, "f.txt", "1")
        sh("git", "checkout", "-q", "main", cwd=self.work)
        old, head, title = resolve.resolve(self.work, "feature/login", None, None)
        self.assertEqual((old, head), (self.main, mine))
        self.assertEqual(title, "ветка feature/login: origin/main...feature/login")

    def test_remote_branch_without_pr(self):
        old, head, title = resolve.resolve(self.work, "upstream/release", None, None)
        self.assertEqual((old, head), (self.root, self.release))
        self.assertEqual(title, "ветка upstream/release: origin/main...upstream/release")

    def test_remote_branch_by_short_name(self):
        _, head, _ = resolve.resolve(self.work, "release", None, None)
        self.assertEqual(head, self.release)

    def test_branch_with_pr_is_resolved_as_pr(self):
        self.cli_answers("gh", {"url": "https://github.com/corp/app/pull/8", "baseRefName": "release"})
        old, head, _ = resolve.resolve(self.work, "release", "upstream", None)
        self.assertEqual((old, head), (self.release, self.pr8))

    def test_hash_is_one_commit_against_first_parent(self):
        old, head, title = resolve.resolve(self.work, self.main[:8], None, None)
        self.assertEqual((old, head), (self.root, self.main))
        self.assertEqual(title, f"Коммит {self.main[:10]}: {self.main[:10]}^..{self.main[:10]}")

    def test_tag_is_one_commit_against_first_parent(self):
        sh("git", "tag", "-a", "-m", "v1", "v1", self.main, cwd=self.work)
        old, head, title = resolve.resolve(self.work, "v1", None, None)
        self.assertEqual((old, head), (self.root, self.main))
        self.assertEqual(title, f"тег v1: {self.main[:10]}^..{self.main[:10]}")

    def test_without_cli_argument_goes_on_as_branch(self):
        with mock.patch.object(resolve.shutil, "which", return_value=None):
            _, head, _ = resolve.resolve(self.work, "release", None, None)
        self.assertEqual(head, self.release)
        self.assertEqual(self.cli_calls(), [])

    def test_gitlab_without_cli_argument_goes_on_as_branch(self):
        with mock.patch.object(resolve.shutil, "which", return_value=None):
            _, head, _ = resolve.resolve(self.work, "release", "gl", None)
        self.assertEqual(head, self.release)
        self.assertEqual(self.cli_calls(), [])

    def test_other_strings_are_not_links(self):
        msg = self.fails("нет-такого", None, None)
        self.assertIn("нет-такого — не ссылка и не диапазон", msg)
        self.assertIn("ветку, тег или хеш", msg)


def write(repo, name, text):
    with open(os.path.join(repo, name), "w") as f:
        f.write(text)


def tree(repo, rev):
    return sh("git", "ls-tree", "-r", "--name-only", rev, cwd=repo).split("\n")


class WorkTree(Base):
    """Без цели: в основном чекауте клона work — незакоммиченные правки, в worktree — ещё и его коммиты."""

    def test_clean_checkout_has_no_changes(self):
        old, head, _title = resolve.resolve(self.work, None, None, None)
        self.assertEqual((old, head), (self.main, self.main))

    def test_snapshot_takes_index_unstaged_and_untracked_but_not_ignored(self):
        write(self.work, ".gitignore", "*.log\n")
        write(self.work, "staged.txt", "1")
        sh("git", "add", "staged.txt", cwd=self.work)
        write(self.work, "a.txt", "правка")
        write(self.work, "new.txt", "1")
        write(self.work, "debug.log", "1")
        status = sh("git", "status", "--porcelain", cwd=self.work)
        old, head, title = resolve.resolve(self.work, None, None, None)
        self.assertEqual(old, self.main)
        self.assertEqual(sh("git", "rev-parse", f"{head}^", cwd=self.work), self.main)
        self.assertEqual(sorted(tree(self.work, head)), [".gitignore", "a.txt", "new.txt", "staged.txt"])
        self.assertEqual(sh("git", "show", f"{head}:a.txt", cwd=self.work), "правка")
        self.assertEqual(title, f"рабочее дерево: HEAD..{head[:10]}")
        # Настоящий индекс и рабочее дерево остались как были
        self.assertEqual(sh("git", "status", "--porcelain", cwd=self.work), status)

    def test_same_tree_gives_same_snapshot(self):
        # Сервер по хешу снимка узнаёт, что рабочее дерево изменилось: время снимка в хеш не входит
        write(self.work, "a.txt", "правка")
        _, first, *_ = resolve.resolve(self.work, None, None, None)
        # Второй снимок — будто позже: git берёт текущее время из этих переменных
        later = "@2000000000 +0000"
        with mock.patch.dict(os.environ, {"GIT_AUTHOR_DATE": later, "GIT_COMMITTER_DATE": later}):
            _, second, *_ = resolve.resolve(self.work, None, None, None)
        self.assertEqual(first, second)
        write(self.work, "a.txt", "ещё правка")
        _, third, *_ = resolve.resolve(self.work, None, None, None)
        self.assertNotEqual(first, third)

    def test_branch_of_main_checkout_shows_its_commits(self):
        # В основном чекауте на ветке feature — коммиты ветки от ветки по умолчанию и незакоммиченное
        sh("git", "checkout", "-q", "-b", "feature", "origin/main", cwd=self.work)
        mine = commit(self.work, "f.txt", "1")
        write(self.work, "f.txt", "2")
        old, head, title = resolve.resolve(self.work, None, None, None)
        self.assertEqual(old, self.main)
        self.assertEqual(sh("git", "rev-parse", f"{head}^", cwd=self.work), mine)
        self.assertEqual(title, f"ветка feature: origin/main...{head[:10]}")

    def test_main_checkout_on_default_branch_shows_only_uncommitted(self):
        # На ветке по умолчанию — только незакоммиченное поверх HEAD
        commit(self.work, "a.txt", "3")
        write(self.work, "a.txt", "правка")
        old, head, title = resolve.resolve(self.work, None, None, None)
        self.assertNotEqual(old, head)
        self.assertEqual(sh("git", "rev-parse", "HEAD", cwd=self.work), old)
        self.assertEqual(title, f"рабочее дерево: HEAD..{head[:10]}")

    def test_detached_head_shows_only_uncommitted(self):
        sh("git", "checkout", "-q", "--detach", self.main, cwd=self.work)
        write(self.work, "a.txt", "правка")
        old, head, title = resolve.resolve(self.work, None, None, None)
        self.assertEqual(old, self.main)
        self.assertEqual(title, f"рабочее дерево: HEAD..{head[:10]}")

    def test_config_base(self):
        sh("git", "config", "agent-diff.base", self.root, cwd=self.work)
        commit(self.work, "a.txt", "3")
        old, *_ = resolve.resolve(self.work, None, None, None)
        self.assertEqual(old, self.root)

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
        old, head, title = resolve.resolve(worktree, None, None, None)
        self.assertEqual(old, local)
        self.assertEqual(sh("git", "rev-parse", f"{head}^", cwd=worktree), mine)
        self.assertEqual(title, f"worktree wt: main...{head[:10]}")

    def test_clean_worktree_shows_its_commits(self):
        worktree = self.add_worktree()
        mine = commit(worktree, "w.txt", "1")
        old, head, *_ = resolve.resolve(worktree, None, None, None)
        self.assertEqual((old, head), (self.main, mine))

    def test_detached_main_checkout_refuses_and_asks_for_base(self):
        # Worktree вливается в ветку основного чекаута: ветка по умолчанию remote дала бы чужие коммиты
        worktree = self.add_worktree()
        sh("git", "checkout", "-q", "--detach", self.root, cwd=self.work)
        mine = commit(worktree, "w.txt", "1")
        msg = self.fails(None, None, None, root=worktree)
        self.assertIn("не на ветке", msg)
        self.assertIn("--base", msg)
        old, head, title = resolve.resolve(worktree, None, None, self.root)
        self.assertEqual((old, head), (self.root, mine))
        self.assertEqual(title, f"worktree wt: {self.root}...{mine[:10]}")

    def test_explicit_base_wins(self):
        commit(self.work, "a.txt", "3")
        old, *_ = resolve.resolve(self.work, None, None, self.root)
        self.assertEqual(old, self.root)


class Help(unittest.TestCase):
    def test_help_names_issue_branch_tag_and_hash(self):
        script = os.path.join(os.path.dirname(resolve.__file__), "agent-diff")
        text = sh(sys.executable, "-B", script, "--help")
        for word in ("issues/19", "ветка, тег или хеш"):
            self.assertIn(word, text)


if __name__ == "__main__":
    unittest.main()
