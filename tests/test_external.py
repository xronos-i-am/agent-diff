"""Обсуждения PR/MR: разбор ответов GitHub и GitLab, фильтрация ботов, якоря, слияние, импорт, обновление
и публикация через инжектируемый адаптер CLI."""

import fcntl
import os
import shutil
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "skills", "agent-diff", "scripts"))
import catalog
import external
from client import InProcessClient
from session import ReviewSession, Timings

PATCH = "@@ -1,2 +1,3 @@\n a\n-b\n+B\n+C\n"
FILES = [{"old": "a.py", "new": "a.py", "patch": PATCH}]
GITHUB = {"kind": "pr", "number": 3, "host": "github.com", "repo": "o/r"}
GITLAB = {"kind": "mr", "number": 4, "host": "gitlab.example.com", "repo": "g/r"}


class ScriptedCli:
    """Подменный gh/glab: отдаёт ответы по очереди и запоминает команды."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.cmds = []

    def __call__(self, root, cmd):
        self.cmds.append(cmd)
        return self.answers.pop(0)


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


class Keys(unittest.TestCase):
    def test_source_and_label_come_from_external_id(self):
        self.assertEqual(external.source_of("gh:PRRT_1"), "github")
        self.assertEqual(external.source_of("gl:disc1"), "gitlab")
        self.assertEqual(external.label_of("gh:PRRT_1"), "GitHub")
        self.assertEqual(external.label_of("gl:disc1"), "GitLab")

    def test_index_threads_maps_external_id_to_thread(self):
        threads = [{"external_id": "gh:1", "url": "u1"}, {"external_id": "gl:2", "url": "u2"}]
        self.assertEqual(external.index_threads(threads), {"gh:1": threads[0], "gl:2": threads[1]})
        self.assertEqual(external.index_threads(None), {})


class RunCli(unittest.TestCase):
    """Адаптер gh/glab: отсутствие CLI и не-JSON — предупреждение, а не исключение."""

    def test_missing_cli_is_a_warning(self):
        data, warning = external.run_cli(".", ["definitely-no-such-cli-agent-diff"])
        self.assertIsNone(data)
        self.assertIn("нет definitely-no-such-cli-agent-diff", warning)

    def test_json_output_is_parsed(self):
        data, warning = external.run_cli(".", [sys.executable, "-c", "print('{\"a\": 1}')"])
        self.assertIsNone(warning)
        self.assertEqual(data, {"a": 1})

    def test_failure_and_non_json_are_warnings(self):
        code = "import sys; print('boom', file=sys.stderr); sys.exit(2)"
        data, warning = external.run_cli(".", [sys.executable, "-c", code])
        self.assertIsNone(data)
        self.assertIn("не вернул обсуждения: boom", warning)

        data, warning = external.run_cli(".", [sys.executable, "-c", "print('не json')"])
        self.assertIsNone(data)
        self.assertIn("ответил не JSON", warning)


class Fetch(unittest.TestCase):
    def test_github_pages_are_combined(self):
        cli = ScriptedCli(
            (github_page([github_node("a")], next_page=True), None),
            (github_page([github_node("b")]), None),
        )
        threads, warning = external.fetch_threads(".", GITHUB, FILES, runner=cli)
        self.assertIsNone(warning)
        self.assertEqual([t["external_id"] for t in threads], ["gh:a", "gh:b"])
        self.assertEqual(len(cli.cmds), 2)

    def test_without_cli_import_is_skipped_with_warning(self):
        cli = ScriptedCli((None, "нет gh — обсуждения PR/MR не импортированы"))
        threads, warning = external.fetch_threads(".", GITHUB, FILES, runner=cli)
        self.assertIsNone(threads)
        self.assertIn("нет gh", warning)


class ImportThreads(unittest.TestCase):
    """Импорт --prepare: свежие треды сливаются с threads.json, а сбой файл не трогает."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        catalog.write_threads(self.dir, [{"external_id": "gh:old", "resolved_externally": False}])

    def test_fetched_threads_are_merged_into_threads_file(self):
        cli = ScriptedCli((github_page([github_node("new")]), None))
        threads, warning = external.import_threads(self.dir, ".", GITHUB, FILES, runner=cli)
        self.assertIsNone(warning)
        self.assertEqual([t["external_id"] for t in threads], ["gh:new", "gh:old"])
        self.assertTrue(threads[1]["resolved_externally"])
        self.assertEqual(catalog.read_threads(self.dir), threads)

    def test_failure_keeps_previous_threads(self):
        cli = ScriptedCli((None, "нет gh — обсуждения PR/MR не импортированы"))
        threads, warning = external.import_threads(self.dir, ".", GITHUB, FILES, runner=cli)
        self.assertIsNone(threads)
        self.assertIn("нет gh", warning)
        self.assertEqual(catalog.read_threads(self.dir), [{"external_id": "gh:old", "resolved_externally": False}])


class RefreshThreads(unittest.TestCase):
    """Обновление открытых тредов по карте: сливает по external_id и не держит замок на время CLI."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        catalog.write_analysis(
            self.dir,
            {"title": "t", "head": "h", "root": ".", "files": FILES, "review": GITHUB},
            "",
            "",
        )

    def pretend_fetch(self, fetched, warning):
        cli = ScriptedCli((fetched, warning))
        return lambda: external.refresh_threads(self.dir, runner=cli)

    def test_merge_marks_missing_external_thread_resolved(self):
        catalog.write_threads(self.dir, [{"external_id": "gh:2", "resolved_externally": False}])
        res = self.pretend_fetch(github_page([github_node("1")]), None)()
        self.assertEqual((res["added"], res["updated"], res["resolved"], res["total"]), (1, 0, 1, 2))
        threads = catalog.read_threads(self.dir)
        self.assertEqual([t["external_id"] for t in threads], ["gh:1", "gh:2"])
        self.assertTrue(threads[1]["resolved_externally"])

    def test_warning_keeps_previous_threads_and_zero_counters(self):
        catalog.write_threads(self.dir, [{"external_id": "gh:1"}])
        res = self.pretend_fetch(None, "нет gh")()
        self.assertEqual(res, {"added": 0, "updated": 0, "resolved": 0, "total": 0, "warning": "нет gh"})
        self.assertEqual(catalog.read_threads(self.dir), [{"external_id": "gh:1"}])

    def test_without_review_refused(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        with self.assertRaises(ValueError):
            external.refresh_threads(self.dir)

    def test_cli_runs_without_holding_threads_lock(self):
        # Сеть не должна держать threads.lock: иначе следующая запись ждёт ответа gh
        held = []

        def runner(root, cmd):
            with open(os.path.join(self.dir, "threads.lock"), "a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    held.append(cmd)
            return [], None

        external.refresh_threads(self.dir, runner=runner)
        self.assertEqual(held, [])


class Publish(unittest.TestCase):
    """Публикация через адаптер CLI: ответ в импортированный тред и новый inline-комментарий локального."""

    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.dir)
        catalog.write_analysis(
            self.dir,
            {"title": "t", "head": "h", "root": ".", "files": FILES, "review": GITHUB},
            "",
            "",
        )
        self.journal = catalog.Journal(self.dir)
        catalog.write_threads(self.dir, [{"external_id": "gh:PRRT_1", "messages": []}])

    def test_github_reply_goes_to_review_thread(self):
        answer = {"data": {"addPullRequestReviewThreadReply": {"comment": {"url": "https://gh/c"}}}}
        cli = ScriptedCli((answer, None), ([], None))
        res = external.publish(self.dir, "ответ", external_id="gh:PRRT_1", runner=cli)
        self.assertEqual(res["url"], "https://gh/c")
        cmd = cli.cmds[0]
        self.assertIn("addPullRequestReviewThreadReply", " ".join(cmd))
        self.assertIn("id=PRRT_1", cmd)

    def test_github_new_comment_carries_line_side_and_commit(self):
        cli = ScriptedCli(({"html_url": "https://gh/n"}, None), ([], None))
        res = external.publish(self.dir, "новое", file="a.py", side="new", line=3, runner=cli)
        self.assertEqual(res["url"], "https://gh/n")
        cmd = cli.cmds[0]
        self.assertIn("repos/o/r/pulls/3/comments", cmd)
        self.assertIn("side=RIGHT", cmd)
        self.assertIn("commit_id=h", cmd)

    def test_local_root_without_external_id_becomes_new_comment(self):
        root = self.journal.add_human_message(
            {"path": "a.py", "side": "new", "start": 3, "end": 3, "code": "x", "text": "замечание"}
        )
        cli = ScriptedCli(({"html_url": "https://gh/n"}, None), ([], None))
        external.publish(self.dir, "итог", thread=root["id"], runner=cli)
        cmd = " ".join(cli.cmds[0])
        self.assertIn("path=a.py", cmd)
        self.assertIn("side=RIGHT", cmd)
        self.assertIn("line=3", cmd)

    def test_reply_in_local_thread_takes_root_anchor(self):
        # У ответа в локальном треде своего якоря нет: публикуется к строке корня
        root = self.journal.add_human_message(
            {"path": "a.py", "side": "old", "start": 2, "end": 2, "code": "y", "text": "замечание"}
        )
        reply = self.journal.add_human_message({"text": "ещё", "thread": root["id"]})
        cli = ScriptedCli(({"html_url": "https://gh/n"}, None), ([], None))
        external.publish(self.dir, "итог", thread=reply["id"], runner=cli)
        cmd = " ".join(cli.cmds[0])
        self.assertIn("path=a.py", cmd)
        self.assertIn("side=LEFT", cmd)
        self.assertIn("line=2", cmd)

    def test_soft_deleted_root_keeps_its_anchor_for_publish(self):
        root = self.journal.add_question("где?", {"path": "a.py", "side": "new", "start": 3})
        self.journal.delete_message(root["id"])
        cli = ScriptedCli(({"html_url": "https://gh/n"}, None), ([], None))
        external.publish(self.dir, "итог", thread=root["id"], runner=cli)
        cmd = " ".join(cli.cmds[0])
        self.assertIn("path=a.py", cmd)
        self.assertIn("line=3", cmd)

    def test_gitlab_reply_goes_to_discussion(self):
        catalog.write_analysis(
            self.dir,
            {"title": "t", "head": "h", "root": ".", "files": FILES, "review": GITLAB},
            "",
            "",
        )
        cli = ScriptedCli(({"id": 9}, None), ([], None))
        res = external.publish(self.dir, "ответ", external_id="gl:disc1", runner=cli)
        self.assertTrue(res["url"].endswith("#note_9"))
        self.assertIn("discussions/disc1/notes", " ".join(cli.cmds[0]))

    def test_gitlab_new_comment_takes_diff_refs(self):
        catalog.write_analysis(
            self.dir,
            {"title": "t", "head": "h", "root": ".", "files": FILES, "review": GITLAB},
            "",
            "",
        )
        refs = {"base_sha": "b", "head_sha": "h", "start_sha": "s"}
        cli = ScriptedCli((refs, None), ({"notes": [{"id": 5}]}, None), ([], None))
        external.publish(self.dir, "новое", file="a.py", side="old", line=2, runner=cli)
        cmd = " ".join(cli.cmds[1])
        self.assertIn("position[base_sha]=b", cmd)
        self.assertIn("position[old_line]=2", cmd)

    def test_empty_text_is_rejected(self):
        res, warning = external.publish_comment(".", GITHUB, "   ")
        self.assertIsNone(res)
        self.assertIn("пустой", warning)

    def test_invalid_external_id_is_rejected(self):
        res, warning = external.publish_comment(".", GITHUB, "текст", external_id="PRRT_1")
        self.assertIsNone(res)
        self.assertIn("некорректный внешний id", warning)

    def test_refresh_failure_does_not_undo_published_comment(self):
        # Комментарий уже в PR/MR: сбой обновления threads.json не должен превращать успех в ошибку
        def runner(root, cmd):
            if cmd[0] == "gh" and "comments" in " ".join(cmd):
                return {"html_url": "https://gh/n"}, None
            raise OSError("сеть отвалилась")

        res = external.publish(self.dir, "новое", file="a.py", side="new", line=3, runner=runner)
        self.assertEqual(res["url"], "https://gh/n")

    def test_open_server_refreshes_threads_after_publish(self):
        root = self.journal.add_human_message({"text": "вопрос", "external_id": "gh:PRRT_1"})
        cli = ScriptedCli(
            ({"html_url": "https://gh/n"}, None),
            (github_page([github_node("fresh")]), None),
        )
        session = ReviewSession(
            self.dir,
            journal=catalog.Journal(self.dir),
            timings=Timings(listen_poll=0),
            external_runner=cli,
        )
        external.publish(self.dir, "итог", thread=root["id"], client=InProcessClient(session), runner=cli)
        threads = {t["external_id"]: t for t in catalog.read_threads(self.dir)}
        self.assertIn("gh:fresh", threads)
        self.assertTrue(threads["gh:PRRT_1"]["resolved_externally"])

    def test_without_server_refreshes_threads_locally(self):
        root = self.journal.add_human_message({"text": "вопрос", "external_id": "gh:PRRT_1"})
        cli = ScriptedCli(
            ({"html_url": "https://gh/n"}, None),
            (github_page([github_node("fresh")]), None),
        )
        external.publish(self.dir, "итог", thread=root["id"], runner=cli)
        threads = {t["external_id"]: t for t in catalog.read_threads(self.dir)}
        self.assertIn("gh:fresh", threads)
        self.assertTrue(threads["gh:PRRT_1"]["resolved_externally"])

    def test_without_review_refused(self):
        catalog.write_analysis(self.dir, {"title": "t", "files": []}, "", "")
        with self.assertRaises(ValueError):
            external.publish(self.dir, "текст", external_id="gh:1")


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
