import hashlib
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest

from session_vault.antigravity import fields
from session_vault.snapshot import readonly_db, version
from session_vault.vault import Source, Vault


def integer(n):
    return bytes([(n & 127) | 128]) + integer(n >> 7) if n > 127 else bytes([n])


def blob(tag, data):
    return integer(tag * 8 + 2) + integer(len(data)) + data


def snapshot(root, *, active_writer=False):
    def fingerprint(path):
        # Windows locks byte ranges in shared memory during BEGIN IMMEDIATE.
        # Do not touch those ranges. Compare SHM metadata and hash both data files.
        if active_writer and path.name.endswith("-shm"):
            return path.stat().st_size
        return hashlib.sha256(path.read_bytes()).digest()

    return {f.name: (fingerprint(f), f.stat().st_mtime_ns) for f in root.iterdir()}


class Antigravity(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.path = self.root / "example.db"
        self.v = Vault([Source("ag", self.root, 0)], state_home=self.root / "app")
        self.meta = blob(1, integer(8) + integer(int(time.time())-45))

    def create(self, wal=False):
        c = sqlite3.connect(self.path)
        if wal:
            c.execute("PRAGMA journal_mode=WAL")
            c.execute("PRAGMA wal_autocheckpoint=0")
        c.execute("""CREATE TABLE steps (idx INTEGER PRIMARY KEY, step_type INTEGER,
                   status INTEGER, error_details BLOB, metadata BLOB, step_payload BLOB)""")
        c.execute("INSERT INTO steps VALUES (1,14,3,NULL,?,?)",
                  (self.meta, blob(19, blob(2, b"synthetic-query"))))
        c.execute("INSERT INTO steps VALUES (2,132,3,NULL,?,NULL)", (self.meta,))
        c.commit()
        return c

    def test_immutable_and_live_uncheckpointed_wal(self):
        for wal in (False, True):
            with self.subTest(wal=wal):
                conn = self.create(wal)
                try:
                    conn.execute("INSERT INTO steps VALUES (3,15,3,NULL,?,?)",
                        (self.meta, blob(20, blob(1,b"synthetic-answer") + blob(3,b"excluded"))))
                    conn.commit()
                    if not wal:
                        conn.close()
                    else:
                        self.assertGreater(version(self.path)[1][0], 32)
                    before = snapshot(self.root)
                    self.v.scan()
                    after = snapshot(self.root)
                    self.assertTrue(before == after, "source files or sidecars changed")
                    rows = self.v.query("synthetic-query synthetic-answer")["rows"]
                    self.assertEqual(len(rows), 1)
                    r = rows[0]
                    self.assertEqual((r["turns"],r["calls"],r["state"]), (1,1,"idle"))
                    self.assertFalse(self.v.query("excluded")["rows"])
                    self.assertNotIn("synthetic", self.v.detail(r["id"])["markdown"])
                    with readonly_db(self.path, version(self.path)) as db:
                        self.assertEqual(db.execute("PRAGMA query_only").fetchone(),(1,))
                finally:
                    conn.close()
                    self.path.unlink()

    def test_parallel_startup_with_live_wal_and_invalid_sibling(self):
        from unittest.mock import patch

        writer = self.create(wal=True)
        try:
            (self.root / "invalid.db").write_bytes(b"invalid")
            before = snapshot(self.root)
            vault = Vault(self.v.roots, state_home=self.root / "app", workers=2)
            with patch("session_vault.parallel.MIN_FILES", 2):
                vault.scan()
            self.assertEqual(snapshot(self.root), before)
            self.assertEqual(vault.report["ag"], {"folders": 1, "skipped": 1})
            row, = vault.query("synthetic-query", local=True)["rows"]
            self.assertEqual(row["turns"], 1)
            self.assertNotIn("synthetic-query", vault.detail(row["id"])["markdown"])
            self.assertTrue(vault.synced)
            self.assertIsNone(vault.progress)
        finally:
            writer.close()

    def test_error_and_unrecognized_database(self):
        conn = self.create()
        conn.execute("INSERT INTO steps VALUES (3,132,7,?, ?,NULL)", (b"hidden",self.meta))
        conn.commit()
        conn.close()
        (self.root / "broken.db").write_bytes(b"invalid")
        before = snapshot(self.root)
        self.v.scan()
        self.assertTrue(before == snapshot(self.root))
        self.assertEqual(self.v.report["ag"]["skipped"], 1)
        self.assertEqual(self.v.query()["rows"][0]["flags"], ["error"])

    def test_busy_and_recovery(self):
        self.create().close()
        self.v.scan()
        journal = self.root / "example.db-journal"
        journal.write_bytes(b"synthetic")
        self.v.scan()
        self.assertIn("stale",self.v.query()["rows"][0]["flags"])
        journal.unlink()
        self.v.scan()
        self.assertFalse(self.v.query()["rows"][0]["flags"])

    def test_torn_wal_refused_without_touching_source(self):
        conn = self.create(wal=True)
        try:
            # Mutate a disposable copy, never the live writer's WAL.
            copy = self.root / "copy.db"
            copy.write_bytes(self.path.read_bytes())
            wal = copy.with_name("copy.db-wal")
            original = (self.root / "example.db-wal").read_bytes()
            for broken in [original[:10], original[:-1],
                           original[:-1] + bytes([original[-1] ^ 1])]:
                wal.write_bytes(broken)
                before = snapshot(self.root)
                with self.assertRaises(ValueError):
                    with readonly_db(copy,version(copy)):
                        self.fail("torn WAL accepted")
                self.assertTrue(before == snapshot(self.root))
        finally:
            conn.close()

    def test_live_writer_snapshot_does_not_expose_uncommitted_changes(self):
        conn = self.create(wal=True)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO steps VALUES (3,132,3,NULL,?,NULL)", (self.meta,))
            before = snapshot(self.root, active_writer=True)
            self.v.scan()
            self.assertEqual(self.v.query()["rows"][0]["calls"],1)
            self.assertTrue(before == snapshot(self.root, active_writer=True))
            conn.commit()
            self.v.scan()
            self.assertEqual(self.v.query()["rows"][0]["calls"],2)
        finally:
            conn.close()

    def test_invalid_fields(self):
        for raw in [b"\0", b"\x0a\xff", b"\x0a\x1fshort", b"\xff"*20]:
            with self.assertRaises(ValueError):
                list(fields(raw))
