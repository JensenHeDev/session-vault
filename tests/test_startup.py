"""Synthetic startup, isolation and worker lifecycle regressions."""
from concurrent.futures import Future
from concurrent.futures.process import BrokenProcessPool
import json
import multiprocessing
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch

from session_vault.jsonlogs import read_jsonl
from session_vault.parallel import parse_jobs
from session_vault.projects import organize
from session_vault.vault import Source, Vault
from tests.test_logs import event


def worker_pid(job):
    return os.getpid()


class Startup(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.src = self.root / "client" / "sessions"
        self.src.mkdir(parents=True)
        self.other = self.root / "other" / "projects"
        self.other.mkdir(parents=True)
        self.roots = [Source("codex", self.src, 3), Source("claude", self.other, 1)]
        self.home = self.root / "state"
        self.v = Vault(self.roots, state_home=self.home)

    def write(self, name, text, at=1000, directory=None):
        path = (directory or self.src) / (name + ".jsonl")
        row = (event("user_message", message=text) if directory != self.other else
               dict(type="user", message=dict(content=text)))
        path.write_text(json.dumps(dict(timestamp=at, **row)) + "\n", encoding="utf-8")
        os.utime(path, (at, at))
        return path

    def while_reading(self, path, check):
        entered, resume = Event(), Event()

        def gated(client, file, size, fallback):
            if path == file:
                entered.set()
                if not resume.wait(10):
                    raise TimeoutError()
            return read_jsonl(client, file, size, fallback)

        with patch("session_vault.vault.read_jsonl", gated):
            worker = Thread(target=self.v.scan)
            worker.start()
            try:
                self.assertTrue(entered.wait(5))
                check()
            finally:
                resume.set()
                worker.join(5)
            self.assertFalse(worker.is_alive())
            self.assertFalse(self.v.failed)

    def test_first_verified_snapshot_is_searchable_across_clients_before_completion(self):
        slow = self.write("old", "earlier")
        self.write("new", "recent-private-text", 2000, self.other)
        snapshots = []

        def check():
            page = self.v.query("recent-private-text", local=True)
            snapshots.append(page)
            self.assertTrue(page["scanning"])
            self.assertEqual(page["synced"], 0)
            self.assertEqual(page["progress"], {"done": 1, "total": 2})
            row, = page["rows"]
            self.assertEqual(row["client"], "claude")
            self.assertIn("recent-private-text", self.v.detail(row["id"], local=True)["markdown"])
            self.assertNotIn("recent-private-text", json.dumps(self.v.detail(row["id"])))
            self.assertNotIn("recent-private-text", json.dumps(self.v.query()))
            self.assertEqual(self.v.cache, {})
            slow.write_text("{}\n", encoding="utf-8")  # rotate while the reader is blocked

        self.while_reading(slow, check)
        final = self.v.query()
        self.assertGreater(final["synced"], 0)
        self.assertIsNone(final["progress"])
        self.assertFalse(final["scanning"])
        self.assertEqual(final["report"]["codex"]["skipped"], 1)
        self.assertEqual(snapshots[0]["report"]["codex"]["skipped"], 0)
        self.assertEqual(len(final["rows"]), 1)
        self.assertFalse(self.home.exists())

    def test_refresh_keeps_complete_previous_generation(self):
        self.write("old", "original")
        self.write("remove", "removed")
        self.v.scan()
        old = self.v.query(local=True)
        (self.src / "remove.jsonl").unlink()
        self.write("old", "updated", 2000)
        slow = self.write("second", "late", 3000, self.other)

        def check():
            page = self.v.query(local=True)
            self.assertTrue(page["scanning"])
            self.assertIsNone(page["progress"])
            self.assertEqual(page["rows"], old["rows"])
            self.assertEqual(page["synced"], old["synced"])

        self.while_reading(slow, check)
        self.assertFalse(self.v.query("original")["rows"] or self.v.query("removed")["rows"])
        self.assertEqual(len(self.v.query("updated")["rows"]), 1)
        self.assertEqual(len(self.v.query("late")["rows"]), 1)
        with patch("session_vault.vault.parse_session") as parse:
            self.v.scan()
            parse.assert_not_called()

    def test_cancel_during_preview_never_commits(self):
        self.write("new", "first", 2000)
        slow = self.write("old", "second")
        self.while_reading(slow, self.v.stop)
        self.assertEqual(self.v.synced, 0)
        self.assertEqual(self.v.cache, {})
        self.assertFalse(self.v.scanning)
        self.assertFalse(self.v.records or self.v.progress or self.v.query()["scanning"])

    def test_failed_startup_drops_preview_and_recovers(self):
        self.write("a", "private-preview")
        self.write("b", "next")

        def fail_final(records, names):
            if len(records) > 1:
                raise RuntimeError("synthetic failure")
            return organize(records, names)

        with patch("session_vault.vault.organize", fail_final), self.assertRaises(RuntimeError):
            self.v.scan()
        self.assertTrue(self.v.query()["failed"])
        self.assertFalse(self.v.records or self.v.cache or self.v.progress or self.v.synced)
        self.v.scan()
        self.assertFalse(self.v.failed)
        self.assertEqual(len(self.v.records), 2)

    def test_spawn_and_serial_projections_agree_without_source_writes(self):
        for i in range(50):
            self.write(str(i), f"synthetic-{i}", at=1000+i)
        self.write("second", "other client", 2000, self.other)
        archive = self.src.parent / "archived_sessions"
        archive.mkdir()
        self.write("0", "equal-ranked duplicate", directory=archive)
        self.roots.append(Source("codex", archive, 0))

        def image():
            return {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in self.root.rglob("*") if p.is_file()}

        before = image()
        self.v.scan()
        parallel = Vault(self.roots, state_home=self.home, workers=2)
        parallel.scan()
        self.assertEqual(before, image())
        self.assertEqual(len(parallel.records), 51)
        self.assertEqual(parallel.query(local=True)["rows"], self.v.query(local=True)["rows"])
        self.assertFalse(parallel.query("duplicate")["rows"])
        for key in self.v.records:
            self.assertEqual(parallel.detail(key, local=True), self.v.detail(key, local=True))
            self.assertEqual(parallel.detail(key), self.v.detail(key))


class Workers(unittest.TestCase):
    def setUp(self):
        self.jobs = [(i, ((1, 0, i),)) for i in range(50)]
        self.stop = Event()

    def test_real_workers_close_on_early_stop(self):
        original = set(multiprocessing.active_children())
        results = parse_jobs(self.jobs, worker_pid, 2, self.stop)
        _, pid = next(results)
        self.stop.set()
        self.assertEqual(list(results), [])
        self.assertNotEqual(pid, os.getpid())
        self.assertFalse(set(multiprocessing.active_children()) - original)

    def test_pool_unavailable_or_broken_retries_unpublished_jobs(self):
        with patch("session_vault.parallel.ProcessPoolExecutor", side_effect=PermissionError()):
            results = list(parse_jobs(self.jobs, str, 2, self.stop))
            self.assertEqual(results, [(job, str(job)) for job in self.jobs])

        def submit(fn, job):
            future = Future()
            if not job[0]:
                future.set_result(fn(job))
            elif job[0] == 4:
                future.set_exception(BrokenProcessPool())
            return future

        with patch("session_vault.parallel.ProcessPoolExecutor") as executor:
            executor.return_value.submit.side_effect = submit
            results = list(parse_jobs(self.jobs, str, 2, self.stop))
            self.assertEqual(results, [(job, str(job)) for job in self.jobs])

    def test_inflight_budget_includes_sidecars(self):
        jobs = [(i, ((1, 0, 0), (9, 0, 0))) for i in range(50)]
        with patch("session_vault.parallel.IN_FLIGHT_BYTES", 8), \
                patch("session_vault.parallel.ProcessPoolExecutor") as executor:
            submit = executor.return_value.submit
            submit.return_value = Future()
            submit.return_value.set_result("ok")
            results = parse_jobs(jobs, str, 2, self.stop)
            self.assertEqual(next(results), (jobs[0], "ok"))
            self.assertEqual(submit.call_count, 1)
            self.stop.set()
            self.assertFalse(list(results))
