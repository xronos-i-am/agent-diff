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

FAKE_CLI = """#!/bin/sh
echo "$(basename "$0") $*" >> "$FAKE_LOG"
pwd -P > "$FAKE_LOG.cwd"
cat "$FAKE_DIR/$(basename "$0").json" 2>/dev/null || exit 1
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
    """Хостинг corp/app: main, release, PR #6 и MR !7 из feature в main, PR #8 в release.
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
        sh("git", "checkout", "-q", "main", cwd=src)

        cls.hub = os.path.join(cls.tmp, "hub.git")
        sh("git", "clone", "-q", "--bare", src, cls.hub)
        sh("git", "-C", cls.hub, "branch", "-D", "feature", "to-release")
        for ref, sha in (
            ("refs/pull/6/head", cls.feature),
            ("refs/merge-requests/7/head", cls.feature),
            ("refs/pull/8/head", cls.pr8),
        ):
            sh("git", "-C", cls.hub, "update-ref", ref, sha)
        cls.fork = os.path.join(cls.tmp, "fork.git")
        sh("git", "clone", "-q", "--bare", src, cls.fork)
        sh("git", "-C", cls.fork, "branch", "-D", "feature", "to-release")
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

    def cli_answers(self, name, data):
        with open(os.path.join(os.environ["FAKE_DIR"], f"{name}.json"), "w") as f:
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
        self.assertEqual(resolve.short_target("origin/feature"), "origin/feature")
        self.assertEqual(resolve.short_target(None), "worktree")


class PullRequest(Base):
    def test_link_picks_remote_of_repository_not_origin(self):
        self.cli_answers("gh", {"baseRefName": "main"})
        old, head, title = resolve.resolve(self.work, "https://github.com/corp/app/pull/6/files", None, None)
        self.assertEqual((old, head), (self.main, self.feature))
        self.assertEqual(title, "PR #6 corp/app: upstream/main...refs/pr/6")
        self.assertEqual(self.cli_calls(), ["gh pr view 6 -R github.com/corp/app --json baseRefName"])

    def test_path_case_does_not_matter(self):
        _old, head, *_ = resolve.resolve(self.work, "https://github.com/Corp/App/pull/6", None, None)
        self.assertEqual(head, self.feature)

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

    def test_number_asks_for_link(self):
        msg = self.fails("6", "upstream", None)
        self.assertEqual(msg, "номер 6 не называет репозиторий; дайте ссылку на MR или PR")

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

    def test_branch_asks_for_link_or_range(self):
        msg = self.fails("origin/release", None, None)
        self.assertEqual(
            msg,
            "origin/release — не ссылка и не диапазон; дайте ссылку на MR, PR или коммит, "
            "диапазон A...B или запустите без цели",
        )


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


if __name__ == "__main__":
    unittest.main()
