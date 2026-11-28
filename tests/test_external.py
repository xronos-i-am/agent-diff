"""Обсуждения PR/MR: разбор ответов GitHub и GitLab, фильтрация ботов, якоря, слияние и публикация."""

import os
import sys
import unittest
from unittest import mock

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".apm", "skills", "agent-diff", "scripts"))
import external

PATCH = "@@ -1,2 +1,3 @@\n a\n-b\n+B\n+C\n"
FILES = [{"old": "a.py", "new": "a.py", "patch": PATCH}]
GITHUB = {"kind": "pr", "number": 3, "host": "github.com", "repo": "o/r"}
GITLAB = {"kind": "mr", "number": 4, "host": "gitlab.example.com", "repo": "g/r"}


def github_node(identifier, *, resolved=False, bot=False, line=3, outdated=False):
    return {
        "id": identifier,
        "isResolved": resolved,
        "isOutdated": outdated,
        "path": "a.py",
        "line": line,
        "originalLine": 2,
        "diffSide": "RIGHT",
        "subjectType": "LINE",
        "comments": {
            "nodes": [
                {
                    "id": f"{identifier}-c",
                    "databaseId": 11,
                    "author": {"login": "bot" if bot else "dev", "__typename": "Bot" if bot else "User"},
                    "body": "почему?",
                    "createdAt": "2026-01-02T03:04:05Z",
                    "url": "https://github.com/o/r/pull/3#c11",
                }
            ]
        },
    }


def github_page(nodes, next_page=False):
    return {
        "data": {
            "repository": {
                "pullRequest": {
                    "reviewThreads": {
                        "pageInfo": {"hasNextPage": next_page, "endCursor": "c1" if next_page else None},
                        "nodes": nodes,
                    }
                }
            }
        }
    }


class GithubThreads(unittest.TestCase):
    def test_open_inline_thread_is_normalized(self):
        threads, info = external.github_threads(github_page([github_node("PRRT_1")]), GITHUB)
        self.assertFalse(info["hasNextPage"])
        self.assertEqual(
            threads,
            [
                {
                    "external_id": "gh:PRRT_1",
                    "source": "github",
                    "url": "https://github.com/o/r/pull/3#c11",
                    "path": "a.py",
                    "old_path": None,
                    "side": "new",
                    "line": 3,
                    "outdated": False,
                    "resolved_externally": False,
                    "lost": False,
                    "reply_target": "PRRT_1",
                    "messages": [
                        {
                            "id": "11",
                            "author": "dev",
                            "body": "почему?",
                            "created_at": "2026-01-02T03:04:05Z",
                            "url": "https://github.com/o/r/pull/3#c11",
                        }
                    ],
                }
            ],
        )

    def test_resolved_bot_and_file_threads_are_skipped(self):
        nodes = [
            github_node("a", resolved=True),
            github_node("b", bot=True),
            github_node("c", line=None, outdated=True),
        ]
        threads, _ = external.github_threads(github_page(nodes), GITHUB)
        self.assertEqual([t["external_id"] for t in threads], ["gh:c"])
        self.assertTrue(threads[0]["outdated"])

    def test_left_side_takes_actual_line(self):
        node = github_node("a", line=5)
        node["diffSide"] = "LEFT"
        threads, _ = external.github_threads(github_page([node]), GITHUB)
        self.assertEqual((threads[0]["side"], threads[0]["line"]), ("old", 5))

    def test_left_side_falls_back_to_original_line(self):
        node = github_node("a", line=None)
        node["diffSide"] = "LEFT"
        threads, _ = external.github_threads(github_page([node]), GITHUB)
        self.assertEqual((threads[0]["side"], threads[0]["line"]), ("old", 2))


class GitlabThreads(unittest.TestCase):
    def discussion(self, *, resolved=False, bot=False, system=False, position=True):
        return {
            "id": "disc1",
            "notes": [
                {
                    "id": 7,
                    "body": "зачем?",
                    "author": {"username": "bot" if bot else "dev", "bot": bot},
                    "system": system,
                    "resolved": resolved,
                    "created_at": "2026-01-02T03:04:05Z",
                    "position": (
                        {"position_type": "text", "new_path": "a.py", "old_path": "a.py", "new_line": 3}
                        if position
                        else None
                    ),
                }
            ],
        }

    def test_inline_open_discussion(self):
        threads = external.gitlab_threads([self.discussion()], GITLAB)
        self.assertEqual(len(threads), 1)
        thread = threads[0]
        self.assertEqual((thread["external_id"], thread["line"], thread["side"]), ("gl:disc1", 3, "new"))
        self.assertEqual(thread["messages"][0]["author"], "dev")
        self.assertEqual(thread["url"], "https://gitlab.example.com/g/r/-/merge_requests/4#note_7")

    def test_resolved_bot_system_and_general_are_skipped(self):
        data = [
            self.discussion(resolved=True),
            self.discussion(bot=True),
            self.discussion(system=True),
            self.discussion(position=False),
        ]
        self.assertEqual(external.gitlab_threads(data, GITLAB), [])

    def test_deleted_file_anchor_is_old_side(self):
        discussion = self.discussion()
        discussion["notes"][0]["position"] = {
            "position_type": "text",
            "old_path": "a.py",
            "old_line": 2,
            "deleted_file": True,
        }
        [thread] = external.gitlab_threads([discussion], GITLAB)
        self.assertEqual((thread["side"], thread["line"]), ("old", 2))


class Anchors(unittest.TestCase):
    def test_line_in_patch_stays_inline(self):
        [thread] = external.anchor_threads(
            FILES, [{"path": "a.py", "side": "new", "line": 3, "outdated": False, "lost": False}]
        )
        self.assertEqual((thread["line"], thread["outdated"], thread["lost"]), (3, False, False))

    def test_missing_line_goes_to_file_header(self):
        [thread] = external.anchor_threads(
            FILES, [{"path": "a.py", "side": "new", "line": 99, "outdated": False, "lost": False}]
        )
        self.assertEqual((thread["line"], thread["outdated"]), (None, True))

    def test_renamed_file_is_found_by_pair_of_paths(self):
        files = [{"old": "old.py", "new": "new.py", "patch": PATCH}]
        [thread] = external.anchor_threads(
            files, [{"path": "new.py", "old_path": "old.py", "side": "new", "line": 3, "outdated": False}]
        )
        self.assertEqual((thread["path"], thread["lost"]), ("new.py", False))

    def test_missing_file_is_orphaned(self):
        [thread] = external.anchor_threads(FILES, [{"path": "gone.py", "side": "new", "line": 3, "outdated": False}])
        self.assertTrue(thread["lost"])
        self.assertIsNone(thread["line"])


class Merge(unittest.TestCase):
    def test_fresh_copy_wins_and_missing_gets_resolved_mark(self):
        old = [
            {"external_id": "gh:1", "messages": ["old"]},
            {"external_id": "gh:2", "messages": ["kept"], "resolved_externally": False},
        ]
        fresh = [{"external_id": "gh:1", "messages": ["new"]}]
        merged = external.merge_threads(old, fresh)
        self.assertEqual([t["external_id"] for t in merged], ["gh:1", "gh:2"])
        self.assertEqual(merged[0]["messages"], ["new"])
        self.assertTrue(merged[1]["resolved_externally"])

    def test_returning_thread_loses_resolved_mark(self):
        old = [{"external_id": "gh:1", "resolved_externally": True}]
        merged = external.merge_threads(old, [{"external_id": "gh:1", "resolved_externally": False}])
        self.assertFalse(merged[0]["resolved_externally"])


class Fetch(unittest.TestCase):
    def test_without_cli_import_is_skipped_with_warning(self):
        with mock.patch("shutil.which", return_value=None):
            threads, warning = external.fetch_threads(".", GITHUB, FILES)
        self.assertIsNone(threads)
        self.assertIn("нет gh", warning)

    def test_github_pages_are_combined(self):
        pages = [github_page([github_node("a")], next_page=True), github_page([github_node("b")])]
        with mock.patch.object(external, "_run", side_effect=[(p, None) for p in pages]) as run:
            threads, warning = external.fetch_threads(".", GITHUB, FILES)
        self.assertIsNone(warning)
        self.assertEqual([t["external_id"] for t in threads], ["gh:a", "gh:b"])
        self.assertEqual(run.call_count, 2)


class Publish(unittest.TestCase):
    def test_github_reply_goes_to_review_thread(self):
        answer = {"data": {"addPullRequestReviewThreadReply": {"comment": {"url": "https://gh/c"}}}}
        with mock.patch.object(external, "_run", return_value=(answer, None)) as run:
            res, warning = external.publish_comment(".", GITHUB, "ответ", external_id="gh:PRRT_1")
        self.assertIsNone(warning)
        self.assertEqual(res["url"], "https://gh/c")
        cmd = run.call_args.args[1]
        self.assertIn("addPullRequestReviewThreadReply", " ".join(cmd))
        self.assertIn("id=PRRT_1", cmd)

    def test_github_new_comment_carries_line_side_and_commit(self):
        with mock.patch.object(external, "_run", return_value=({"html_url": "https://gh/n"}, None)) as run:
            res, _ = external.publish_comment(".", GITHUB, "новое", path="a.py", side="new", line=3, head="abc")
        self.assertEqual(res["url"], "https://gh/n")
        cmd = run.call_args.args[1]
        self.assertIn("repos/o/r/pulls/3/comments", cmd)
        self.assertIn("side=RIGHT", cmd)
        self.assertIn("commit_id=abc", cmd)

    def test_gitlab_reply_goes_to_discussion(self):
        with mock.patch.object(external, "_run", return_value=({"id": 9}, None)) as run:
            res, _ = external.publish_comment(".", GITLAB, "ответ", external_id="gl:disc1")
        self.assertTrue(res["url"].endswith("#note_9"))
        self.assertIn("discussions/disc1/notes", " ".join(run.call_args.args[1]))

    def test_gitlab_new_comment_takes_diff_refs(self):
        refs = {"base_sha": "b", "head_sha": "h", "start_sha": "s"}
        with mock.patch.object(external, "_run", side_effect=[(refs, None), ({"notes": [{"id": 5}]}, None)]) as run:
            external.publish_comment(".", GITLAB, "новое", path="a.py", side="old", line=2)
        cmd = " ".join(run.call_args.args[1])
        self.assertIn("position[base_sha]=b", cmd)
        self.assertIn("position[old_line]=2", cmd)

    def test_empty_text_is_rejected(self):
        res, warning = external.publish_comment(".", GITHUB, "   ")
        self.assertIsNone(res)
        self.assertIn("пустой", warning)


class Summary(unittest.TestCase):
    def test_summary_is_compact_open_and_keeps_id(self):
        thread = {
            "external_id": "gh:1",
            "source": "github",
            "path": "a.py",
            "side": "new",
            "line": 3,
            "outdated": False,
            "resolved_externally": False,
            "url": "u",
            "messages": [{"author": "dev", "body": "x" * 600}],
        }
        resolved = {**thread, "external_id": "gh:2", "resolved_externally": True}
        [item] = external.compact_threads([thread, resolved])
        self.assertEqual(item["external_id"], "gh:1")
        self.assertEqual(len(item["text"]), 500)


if __name__ == "__main__":
    unittest.main()
