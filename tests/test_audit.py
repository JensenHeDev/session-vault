"""Synthetic end-to-end boundary cases. Never use the machine's client or state directories."""
import json
import os
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import time
import unittest
from unittest.mock import patch

from session_vault.desktop import private_profile
from session_vault.local import LocalState
from session_vault.model import Session
from session_vault.projects import organize
from session_vault.snapshot import checked_reader
from session_vault.vault import Source, Vault
from tests.test_logs import event, message, response
from tests.test_db import blob, integer, snapshot

AT = int(time.time()) - 3600


class Audit(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.home = self.root / "app"
        self.client = self.root / "fixture"
        self.src = self.client / "sessions"
        self.src.mkdir(parents=True)
        self.roots = [Source("codex", self.src, 3)]
        self.v = Vault(self.roots, state_home=self.home)

    def write(self, *rows, path=None):
        path = path or self.src / "main.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"".join(json.dumps({"timestamp": AT, **r}).encode() + b"\n" for r in rows))
        return path

    def row(self, *rows):
        if rows:
            self.write(*rows)
        self.v.scan()
        return self.v.query(local=True)["rows"][0]

    def test_same_filename_separate_projects(self):
        self.roots[:] = [Source("claude", self.src, 1)]
        for name in ("north", "south"):
            self.write(dict(message("user", name), cwd="/sample/" + name),
                       path=self.src / name / "same.jsonl")
        self.v.scan()
        self.assertEqual(len(self.v.records), 2)
        for name, other in [("north", "south"), ("south", "north")]:
            row, = self.v.query(name, local=True)["rows"]
            self.assertNotIn(other, self.v.detail(row["id"], local=True)["markdown"])

    def test_archive_copy_prefers_readable_and_distinct_origins_survive(self):
        archive = self.client / "archived_sessions"
        self.roots.append(Source("codex", archive, 0))
        def meta(key):
            return dict(type="session_meta", payload=dict(id=key, cwd="/sample"))
        src = self.write(meta("x"), event("user_message", message="old"))
        self.write(meta("x"), event("user_message", message="copy"), path=archive / src.name)
        self.row()
        self.assertEqual(len(self.v.records), 1)
        from session_vault.snapshot import version
        def changed(path):
            if path == src:
                raise PermissionError()
            return version(path)
        with patch("session_vault.vault.version", side_effect=changed):
            self.assertNotIn("stale", self.row()["flags"])
            self.assertTrue(self.v.query("copy")["rows"])
        self.row(meta("y"), event("user_message", message="other"))
        self.assertEqual(len(self.v.records), 2)

    def test_same_second_follow_up_reopens_terminal(self):
        for follow in [event("user_message", message="next"),
                       response("message", role="user", content="next")]:
            row = self.row(event("task_started"), event("user_message", message="one"),
                           event("task_complete"), follow)
            self.assertEqual((row["turns"], row["state"]), (2, "stalled"))

    def test_late_results_do_not_reopen_terminal_or_lose_error(self):
        for terminal, state in [("task_complete", "done"), ("turn_aborted", "aborted"), ("error", "error")]:
            row = self.row(event("task_started"), response("function_call", call_id="a"),
                           event(terminal), response("function_call_output", call_id="a", output="ok"))
            self.assertEqual((row["pending"], row["state"]), (0, state))

    def test_repeated_request_is_kept_in_a_new_turn(self):
        row = self.row(*([event("task_started"), event("user_message", message="repeat"),
                          response("message", role="user", content="repeat"),
                          event("task_complete", last_agent_message="reply")] * 2))
        trail = self.v.detail(row["id"], local=True)["timeline"]
        self.assertEqual([k for _, k, _ in trail], ["user", "reply"] * 2)

    def test_split_text_parts_private_block_and_header(self):
        hidden = "synthetic-hidden"
        texts = ["public", "-----BEGIN " + "PRIVATE KEY-----", hidden,
                 "-----END " + "PRIVATE KEY-----", "pass" + "word:", hidden, "tail"]
        parts = [dict(type="text", text=t) for t in texts]
        for client, row in [("codex", response("message", role="assistant", content=parts)),
                            ("claude", message("assistant", parts, stop_reason="end_turn"))]:
            self.roots[:] = [Source(client, self.src, 0)]
            key = self.row(row)["id"]
            self.assertFalse(self.v.query(hidden)["rows"])
            self.assertTrue(self.v.query("public tail")["rows"])
            for local in (True, False):
                self.assertFalse(hidden in json.dumps(self.v.detail(key, local=local)))

    def test_same_second_incident_changes(self):
        r = self.row(event("error", message="one"))
        self.assertTrue(self.v.review(r["id"], r["incident"], True))
        other = Vault(self.roots, state_home=self.home)
        other.scan()
        self.assertTrue(other.query(local=True)["rows"][0]["ignored"])
        r2 = self.row(event("error", message="different"))
        self.assertTrue(r2["attention"])
        self.assertNotEqual(r["incident"], r2["incident"])

    def test_reject_non_markers_and_foreign_files(self):
        r = self.row(event("error"))
        folder = self.home / "reviewed"
        folder.mkdir(parents=True)
        foreign = folder / (r["incident"] + ".ack")
        foreign.write_bytes(b"other")
        v = Vault(self.roots, state_home=self.home)
        v.scan()
        self.assertTrue(v.query(local=True)["rows"][0]["attention"])
        with self.assertRaises((ValueError, OSError)):
            v.state.review(r["incident"], False)
        self.assertTrue(foreign.exists())
        with self.assertRaises(ValueError):
            v.state.review("../outside", True)

    def test_block_root_alias_before_creating_anything(self):
        alias = self.root / "unused" / ".." / "fixture" / "sessions"
        state = LocalState([Source("codex", alias, 3)], self.src / "unsafe")
        with self.assertRaises(ValueError):
            state.save("synthetic", True)
        self.assertFalse(any(self.src.iterdir()))

    def test_profile_cannot_use_a_client_temp_directory(self):
        with patch.dict(os.environ, TEMP=str(self.src)):
            with self.assertRaises(ValueError):
                with private_profile(self.v.state):
                    self.fail("profile created")
        self.assertFalse(any(self.src.iterdir()))

    def test_unsafe_marker_link_and_hardlinked_source(self):
        source = self.write(event("error"))
        twin = self.root / "copy"
        try:
            os.link(source, twin)
        except OSError:
            self.skipTest("hard links unavailable")
        with self.assertRaises(OSError):
            with checked_reader(source):
                self.fail("hard link opened")
        self.v.scan()
        self.assertFalse(self.v.records)
        self.assertEqual(self.v.report["codex"]["skipped"], 1)
        token = "0" * 20
        marker = self.v.state.folder("reviewed") / (token + ".ack")
        empty = self.root / "empty"
        empty.touch()
        os.link(empty, marker)
        with self.assertRaises(ValueError):
            self.v.state.review(token, False)
        self.assertTrue(marker.exists() and empty.exists())

    def test_scan_reloads_only_valid_changes_across_windows(self):
        r = self.row(event("error"))
        other = Vault(self.roots, state_home=self.home)
        self.assertTrue(self.v.review(r["id"], r["incident"], True))
        other.scan()
        self.assertTrue(other.review(r["id"], r["incident"], False))
        self.assertTrue(self.row()["attention"])
        self.assertFalse(self.row()["ignored"])

    def test_failed_export_leaves_no_partial_file(self):
        with self.assertRaises(UnicodeEncodeError):
            self.v.state.save("sample" + chr(0xd800), False)
        self.assertFalse(any((self.home / "exports").iterdir()))

    def test_unknown_and_conflicting_relay_references(self):
        def pair(first, second, cwd="C:/Synthetic", state="done"):
            a = Session.create("codex", "a")
            b = Session.create("codex", "b")
            a.started, a.last, b.started, b.last = 10, 20, 25, 40
            a.state, a.answer, b.first = state, first, second
            a.cwd = b.cwd = cwd
            a.origin = "aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa"
            info, _ = organize({a.key: a, b.key: b}, {})
            return info[b.key]["basis"]
        other = "bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb"
        ref = "AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA"
        guard = "【Codex Relay Guard 启动标记｜" + other + "】"
        self.assertFalse(pair("done", guard + "请检查自动接力逻辑"))
        self.assertFalse(pair("HANDOFF.md", "继续读取 HANDOFF.md " + other))
        self.assertFalse(pair("HANDOFF.md", "继续读取 HANDOFF.md " + other + " " + ref))
        self.assertFalse(pair("HANDOFF.md", "先读 HANDOFF.md", cwd="relative"))
        self.assertFalse(pair("HANDOFF.md", "先读 HANDOFF.md", state="running"))
        self.assertEqual(pair("", guard + "接续 HANDOFF.md 上一窗" + ref), "交接引用")
        self.assertEqual(pair("已写 HANDOFF.md", guard + "先读 HANDOFF.md"), "交接提示推断")

    def test_missing_directory_or_invalid_path_does_not_link_or_open(self):
        row = self.row(dict(type="session_meta", payload={"cwd": "/sample\npass" + "word: hidden"}),
                       event("task_complete"))
        self.assertFalse(row["folder"])
        self.assertEqual(row["project"], "未识别项目")

    def test_ag_non_text_steps_and_terminal_failure(self):
        self.roots[:] = [Source("ag", self.src, 0)]
        conn = sqlite3.connect(self.src / "test.db")
        try:
            conn.execute("""CREATE TABLE steps (idx INTEGER, step_type INTEGER, status INTEGER,
                         error_details BLOB, metadata BLOB, step_payload BLOB)""")
            meta = blob(1, integer(8) + integer(AT))
            conn.execute("INSERT INTO steps VALUES(1,15,3,NULL,?,?)",
                         (meta, blob(20, blob(3, b"never-project"))))
            conn.execute("INSERT INTO steps VALUES(2,132,7,NULL,?,NULL)", (meta,))
            conn.commit()
        finally:
            conn.close()
        before = snapshot(self.src)
        row = self.row()
        self.assertEqual((row["state"], row["errors"], row["pending"]), ("error", 1, 0))
        self.assertNotIn("partial", row["flags"])
        self.assertFalse(self.v.query("never-project")["rows"])
        self.assertEqual(before, snapshot(self.src))

    def test_codex_alternate_terminal_and_milliseconds(self):
        row = self.row(dict(event("turn_started"), timestamp=AT * 1000),
                       event("item_completed", item={"type":"commandExecution", "exitCode":2}),
                       event("item_completed", item={"type":"agentMessage", "text":"final",
                                                    "phase":"final_answer"}))
        self.assertEqual((row["turns"], row["start"], row["state"], row["errors"]), (1, AT, "done", 1))
        self.assertTrue(self.v.query("final")["rows"])

    def test_source_title_index_is_not_shared_between_profiles(self):
        other = self.root / "other" / "sessions"
        self.roots.append(Source("codex", other, 0))
        for folder, name in [(self.src, "alpha"), (other, "beta")]:
            self.write(dict(type="session_meta", payload={"id":"match", "cwd":"/demo", "relay_id":"one"}),
                       path=folder / "same.jsonl")
            self.write(dict(id="match", thread_name=name), path=folder.parent / "session_index.jsonl")
        self.v.scan()
        rows = self.v.query(local=True)["rows"]
        self.assertCountEqual([r["title"] for r in rows], ["alpha", "beta"])
        self.assertTrue(all(r["chainSize"] == 1 for r in rows))

    def test_filter_non_public_topics_from_both_projections(self):
        s = Session.create("codex", "sample")
        s.topics = ["private-label", "环境配置"]
        v = Vault([], demo=[s], state_home=self.home)
        self.assertFalse("private-label" in json.dumps([v.query(), v.detail(s.key)]))

    def test_one_inaccessible_subdirectory_does_not_hide_sibling(self):
        missing = self.src / "denied"
        self.write(event("user_message", message="one"), path=missing / "a.jsonl")
        self.write(event("user_message", message="two"), path=self.src / "ok" / "b.JSONL")
        self.v.scan()
        scan = os.scandir
        def denied(path):
            if path == missing:
                raise PermissionError()
            return scan(path)
        with patch("session_vault.vault.os.scandir", side_effect=denied):
            self.v.scan()
        self.assertEqual(self.v.report["codex"]["skipped"], 1)
        self.assertFalse(self.v.query("one")["rows"])
        self.assertTrue(self.v.query("two")["rows"])
        self.assertEqual(sum(s.stale for s in self.v.records.values()), 1)
        self.v.scan()
        self.assertTrue(self.v.query("one")["rows"])

    def test_rejected_or_failed_edits_are_not_reported_as_written(self):
        call = response("function_call", name="write", call_id="edit", arguments={"path":"unwritten.py"})
        for status, output, state in [("rejected", "", "aborted"), ("completed", {"exit_code":1}, "stalled")]:
            row = self.row(call, response("function_call_output", call_id="edit", status=status, output=output))
            detail = self.v.detail(row["id"], local=True)
            self.assertEqual((row["state"], row["pending"], detail["files"]), (state, 0, []))
        row = self.row(response("function_call", name="request_user_input_async", call_id="ask"),
                       response("function_call_output", call_id="ask", status="failed"))
        self.assertEqual((row["state"], row["errors"]), ("stalled", 1))

    def test_invalid_result_id_does_not_drop_following_user_text(self):
        self.roots[:] = [Source("claude", self.src, 1)]
        row = self.row(message("user", [dict(type="tool_result", tool_use_id=[]),
                                        dict(type="text", text="followup")]))
        self.assertIn("partial", row["flags"])
        self.assertTrue(self.v.query("followup")["rows"])

    def test_optional_ag_schema_change_preserves_steps(self):
        self.roots[:] = [Source("ag", self.src, 0)]
        db = sqlite3.connect(self.src / "variant.DB")
        try:
            db.execute("CREATE TABLE trajectory_metadata_blob (unknown BLOB)")
            db.execute("CREATE TABLE steps (idx,step_type,status,error_details,metadata,step_payload)")
            db.execute("INSERT INTO steps VALUES(1,14,3,NULL,?,?)",
                       (blob(1, integer(8) + integer(AT)), blob(19, blob(2, b"survives"))))
            db.commit()
        finally:
            db.close()
        row = self.row()
        self.assertIn("partial", row["flags"])
        self.assertFalse(row["folder"])
        self.assertTrue(self.v.query("survives")["rows"])
