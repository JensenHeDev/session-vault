"""Regressions for scoped reads, privacy projections and long-running logs."""
from pathlib import Path
import json
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from session_vault.model import Session
from session_vault.snapshot import readonly_db, version
from session_vault.vault import Source, Vault

AT = int(time.time()) - 60


class Review(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.log = self.root / "sample.jsonl"
        self.v = Vault([Source("codex", self.root, 0)], state_home=self.root / "app")

    def write(self, *payloads):
        with self.log.open("w", encoding="utf-8") as f:
            for i, p in enumerate(payloads):
                source = "response_item" if p["type"] == "message" else "event_msg"
                f.write(json.dumps(dict(timestamp=AT+i, type=source, payload=p)) + "\n")
        self.v.scan()
        return self.v.query()["rows"][0]

    def test_search_drops_sensitive_lines_and_pem_body(self):
        synthetic = "\n".join([
            "safe-first",
            "Authori" + "zation: Bea" + "rer example-probe-one",
            "api_" + "key=example-probe-two",
            "pass" + "word: example-probe-three",
            "-----BEGIN " + "PRIVATE KEY-----",
            "example-probe-four",
            "-----END " + "PRIVATE KEY-----",
            "safe-last",
        ])
        r = self.write({"type":"user_message","message":synthetic},
                       {"type":"message","role":"assistant","content":"tok" + "en=example-probe-five"})
        self.assertTrue(self.v.query("safe-first safe-last")["rows"])
        self.assertFalse(self.v.query("example-probe")["rows"])
        self.assertNotIn("example-probe", json.dumps(self.v.detail(r["id"])))

    def test_byte_budget_keeps_head_and_tail(self):
        s = Session.create("codex","synthetic")
        s.add_text("initial marker", True)
        for _ in range(800):
            s.add_text("many ordinary words " * 350)
        s.add_text("recent marker")
        s.finish(AT)
        self.assertLessEqual(len(s.index), 2 * 1024**2)
        self.assertTrue(s.matches([b"initial", b"recent"]))
        self.assertIn("limited",s.summary(AT)["flags"])

    def test_duplicate_representations_and_unrecognized_user_format(self):
        row = self.write({"type":"task_started"},
                         {"type":"item_completed","item":{"type":"UserMessage","content":[{"kind":"new"}]}},
                         {"type":"message","role":"user","content":"known-query"},
                         {"type":"task_complete"})
        self.assertEqual(row["turns"],1)
        self.assertTrue(self.v.query("known-query")["rows"])

    def test_bad_tail_does_not_hide_previous_complete_events(self):
        self.write({"type":"task_started"},{"type":"task_complete"})
        with self.log.open("ab") as f:
            f.write(b"!" * (8 * 1024**2 + 37) + b"\n")
            f.write(b'{"type":"event_msg","payload":{"type":"turn_aborted"}}\n')
            f.write(b'{"type":"event_msg"')
        self.v.scan()
        r = self.v.query()["rows"][0]
        self.assertEqual(r["state"], "aborted")
        self.assertIn("partial", r["flags"])

    def test_long_event_window(self):
        s = Session.create("claude", "synthetic")
        for i in range(1500):
            s.event(AT,"user")
            s.event(AT,"call")
        self.assertEqual((len(s.events),s.calls,s.turns),(500,1500,1500))

    def test_unreadable_file_only_retains_stale_metadata(self):
        r = self.write({"type":"user_message","message":"old-private-marker"})
        with patch("session_vault.vault.version",side_effect=PermissionError()):
            self.v.scan()
            self.assertIn("stale",self.v.detail(r["id"])["row"]["flags"])
            self.assertFalse(self.v.query("old-private-marker")["rows"])
        self.v.scan()
        self.assertTrue(self.v.query("old-private-marker")["rows"])

    def test_empty_folders(self):
        self.v.scan()
        self.assertEqual(self.v.query()["rows"], [])
        self.assertEqual(self.v.report["codex"], {"folders":1, "skipped":0})

    def test_replacement_during_parse(self):
        from session_vault.jsonlogs import read_jsonl
        def replaced(*args):
            s = read_jsonl(*args)
            self.log.write_bytes(b"{}\n")
            return s
        self.write({"type":"task_started"})
        with patch("session_vault.vault.read_jsonl",side_effect=replaced):
            r = self.write({"type":"user_message","message":"in-flight"}, {"type":"task_complete"})
        self.assertIn("stale",r["flags"])
        self.assertFalse(self.v.query("in-flight")["rows"])

    def test_database_connection_never_receives_external_path(self):
        path = self.root / "sample.db"
        c = sqlite3.connect(path)
        c.execute("CREATE TABLE steps (idx INTEGER)")
        c.close()
        with patch("session_vault.snapshot.sqlite3.connect", wraps=sqlite3.connect) as db:
            with readonly_db(path,version(path)) as con:
                self.assertEqual(con.execute("SELECT count(*) FROM steps").fetchone(),(0,))
            self.assertTrue(all(call.args[0] == ":memory:" for call in db.call_args_list))

    def test_file_version_refuses_directories(self):
        with self.assertRaises(OSError):
            version(self.root)

    def test_open_flags_and_link_guard(self):
        import os
        from session_vault.snapshot import checked_reader
        self.log.write_bytes(b"synthetic")
        with patch("session_vault.snapshot.os.open",wraps=os.open) as op:
            with checked_reader(self.log) as stream:
                self.assertFalse(stream.writable())
            flags = op.call_args.args[1]
            self.assertFalse(flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND))
        with patch("session_vault.snapshot.linked",return_value=True):
            with self.assertRaises(OSError):
                with checked_reader(self.log):
                    self.fail("link followed")

    def test_no_generation_swap_on_file_failure(self):
        first = self.write({"type":"user_message","message":"hello"})
        with patch("session_vault.vault.read_jsonl",side_effect=PermissionError()):
            r = self.write({"type":"task_started"}, {"type":"task_complete"})
        self.assertEqual(first["id"],r["id"])
        self.assertEqual(r["state"],"unknown")
