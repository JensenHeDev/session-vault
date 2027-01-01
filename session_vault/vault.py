"""Single-writer index. Preview verified sessions at startup, then swap whole generations."""
from collections import Counter
from dataclasses import dataclass, replace
import json
import os
from pathlib import Path
import stat
from threading import Event, Lock
import time

from .antigravity import read_ag
from .jsonlogs import read_jsonl
from .model import CLIENTS, STATES, EVENTS, SIGNALS
from .local import LocalState, incident, local_path, reveal
from .parallel import parse_jobs
from .projects import digest, identity, organize, title_index
from .report import local_report, share_report
from .snapshot import check_parents, linked, version


PREVIEW_ROWS = 8
PREVIEW_INTERVAL = .4


@dataclass(frozen=True)
class Source:
    client: str
    root: Path
    depth: int


def sources():
    home = Path.home()
    codex = Path(os.environ.get("CODEX_HOME") or home / ".codex")
    claude = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
    ag = Path(os.environ.get("SESSION_VAULT_AG_HOME") or home / ".gemini/antigravity")
    return (Source("codex", codex / "sessions", 3),
            Source("codex", codex / "archived_sessions", 0),
            Source("claude", claude / "projects", 1),
            Source("ag", ag / "conversations", 0))


def discover(root, suffix, depth, failures=None):
    if linked(root.lstat()):
        raise OSError("link skipped")
    with os.scandir(root) as entries:
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
                if linked(info):
                    continue
                if stat.S_ISREG(info.st_mode) and entry.name.lower().endswith(suffix):
                    yield Path(entry.path)
                elif depth and stat.S_ISDIR(info.st_mode):
                    yield from discover(Path(entry.path), suffix, depth - 1, failures)
            except FileNotFoundError:
                continue  # A rotated subdirectory must not discard its siblings.
            except OSError:
                if failures is None:
                    raise
                failures.add(Path(entry.path))


def identify(source, path, item, signature):
    # Only Codex active/archive copies have interchangeable parent directories.
    if source.client == "codex":
        scope = (source.root.parent, path.name, (item.origin, identity(item.cwd)[0]))
    else:
        scope = (path.parent, path.name, item.origin)
    parent, name, origin = scope
    item.source_id = digest(json.dumps(os.path.normcase(os.path.abspath(source.root.parent))))
    item.key = digest(json.dumps([source.client, os.path.normcase(os.path.abspath(parent)), name, origin]))
    item.revision = digest(repr(signature))


def parse_session(job):
    (source, path), signature = job
    try:
        size, ns, _ = signature[0]
        if source.client == "ag":
            item = read_ag(path, signature)
        else:
            item = read_jsonl(source.client, path, size, ns // 10**9)
            if version(path) != signature:
                raise OSError("snapshot changed")
        identify(source, path, item, signature)
        return item
    except Exception:
        # Do not pass exceptions containing private paths or content over IPC.
        return None


class Vault:
    def __init__(self, roots=None, demo=None, state_home=None, *, workers=1):
        self.workers = workers
        self.progress = None
        self.roots = sources() if roots is None else roots
        self.cache = {}
        self.records = {s.key: s for s in demo or []}
        self.demo = demo is not None
        self.state = LocalState(self.roots, state_home, self.demo)
        self.info, self.chains = organize(self.records, {})
        self.synced = int(time.time()) if self.demo else 0
        self.report = {key: dict(folders=int(self.demo), skipped=0) for key in CLIENTS}
        self.lock = Lock()
        self.scan_lock = Lock()
        self.stopped = Event()
        self.wake = Event()
        self.scanning = False
        self.failed = False

    def run(self):
        while not self.stopped.is_set():
            self.wake.clear()
            if self.stopped.is_set():
                break
            try:
                self.scan()
            except Exception:
                # No exception text: errors can include absolute paths or record content.
                pass
            self.wake.wait(10)

    def stop(self):
        self.stopped.set()
        self.wake.set()

    def scan(self):
        with self.scan_lock:
            if self.stopped.is_set():
                return
            with self.lock:
                self.scanning = True
            try:
                if self.demo:
                    with self.lock:
                        self.synced = int(time.time())
                else:
                    self.state.reload()
                    self._rebuild()
            except Exception:
                with self.lock:
                    self.failed = True
                raise
            finally:
                with self.lock:
                    self.scanning = False
                    if not self.synced and self.progress:
                        # A cancelled or failed startup never commits a preview.
                        self.records, self.info, self.chains = {}, {}, {}
                        self.progress = None
                        self.report = {key: dict(folders=0, skipped=0) for key in CLIENTS}

    def _rebuild(self):
        cold = not self.synced
        cache = {}
        jobs = []
        indexes = {}
        report = {key: dict(folders=0, skipped=0) for key in CLIENTS}

        def skip(key):
            report[key[0].client]["skipped"] += 1
            if previous := self.cache.get(key):
                cache[key] = (None, stale(previous[1]))
            else:
                cache.pop(key, None)

        for source in self.roots:
            if self.stopped.is_set():
                return
            client, root = source.client, source.root
            stats = report[client]
            failures = set()
            try:
                local_path(root.absolute())
                check_parents(root)
                if client == "codex" and root.name == "sessions":
                    indexes[root.parent] = title_index(root.parent / "session_index.jsonl")
                paths = list(discover(root, ".db" if client == "ag" else ".jsonl", source.depth, failures))
                stats["folders"] += 1
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                paths = []
                failures = {root}
            if failures:
                stats["skipped"] += len(failures)
                for key, (_, item) in self.cache.items():
                    if key[0] == source and any(key[1].is_relative_to(f) for f in failures):
                        cache[key] = (None, stale(item))
            for path in paths:
                if self.stopped.is_set():
                    return
                key = (source, path)
                try:
                    signature = version(path)
                except (OSError, ValueError):
                    skip(key)
                    continue
                previous = self.cache.get(key)
                if previous and signature == previous[0]:
                    cache[key] = previous
                else:
                    # Reserve discovery order so equal-ranked archive copies
                    # never depend on which worker happens to finish first.
                    cache[key] = None
                    jobs.append((key, signature))

        if cold:
            # Include activity recorded only in a SQLite WAL.
            jobs.sort(key=lambda job: max(part[1] for part in job[1]), reverse=True)
        workers = self.workers if cold else 1
        # Send the first verified result and then a screenful promptly.
        # Throttle subsequent regrouping and never publish a partial refresh.
        next_preview = 0
        for done, ((key, signature), item) in enumerate(
                parse_jobs(jobs, parse_session, workers, self.stopped), 1):
            if self.stopped.is_set():
                return
            if item is None:
                skip(key)
            else:
                cache[key] = (signature, item)
            if cold and done < len(jobs) and item is not None:
                if done == PREVIEW_ROWS or time.monotonic() >= next_preview:
                    self._publish(cache, indexes, report, dict(done=done, total=len(jobs)))
                    next_preview = time.monotonic() + PREVIEW_INTERVAL
        if not self.stopped.is_set():
            self._publish(cache, indexes, report)

    def _publish(self, cache, indexes, report, progress=None):
        by_key, names, ranks = {}, {}, {}
        for (source, _), entry in cache.items():
            if entry is None:
                continue
            signature, item = entry
            rank = (not item.stale, item.last, not item.partial, signature[0][1] if signature else 0)
            if item.key not in ranks or ranks[item.key] < rank:
                ranks[item.key] = rank
                by_key[item.key] = item
                if item.origin:
                    names[item.key] = indexes.get(source.root.parent, {}).get(item.origin, "")
        info, chains = organize(by_key, names)
        with self.lock:
            if self.stopped.is_set():
                return
            self.records = by_key
            self.report = {client: stats.copy() for client, stats in report.items()}
            self.info, self.chains = info, chains
            self.progress = progress
            self.failed = False
            if progress is None:
                self.cache = cache
                self.synced = int(time.time())

    def _row(self, s, now, info):
        row = s.summary(now)
        row.update(info[s.key])
        row["folder"] = bool(s.cwd) and not self.demo
        row["incident"] = incident(row, s.revision) if row["attention"] else ""
        row["ignored"] = row["incident"] in self.state.ignored
        row["attention"] &= not row["ignored"]
        return row

    def query(self, q="", refresh=False, *, local=False):
        if refresh and not self.scanning and not self.demo:
            self.wake.set()
        now = int(time.time())
        with self.lock:
            records, report, info = self.records, self.report, self.info
            synced, progress, failed = self.synced, self.progress, self.failed
            scanning = (self.scanning or self.wake.is_set()) and not self.stopped.is_set()
        words = [x.encode("utf-8", "replace") for x in q.casefold().split()]
        rows = [self._row(s, now, info) if local else s.summary(now) for s in records.values()
                if not words or s.matches(words, info[s.key]["title"])]
        rows.sort(key=lambda r: (-r["last"], r["id"]))
        counts = Counter(s.client for s in records.values())
        return dict(rows=rows, now=now, report=report, counts=counts, demo=self.demo,
                    synced=synced, scanning=scanning, failed=failed, progress=progress,
                    clients=CLIENTS, states=STATES, signals=SIGNALS, events=EVENTS,
                    stateUnavailable=self.state.unavailable)

    def detail(self, key, *, local=False):
        with self.lock:
            records, info, chains = self.records, self.info, self.chains
        s = records.get(key)
        if s is None:
            return None
        now = int(time.time())
        if not local:
            row = s.summary(now)
            row.pop("id")
            return dict(row=row, **share_report(row, s.events))
        row = self._row(s, now, info)
        chain = [self._row(records[k], now, info) for k in chains[row["chain"]]]
        return dict(row=row, **local_report(s, row, chain))

    def review(self, key, token, ignore):
        with self.lock:
            s = self.records.get(key)
            if not s:
                return False
            row = self._row(s, int(time.time()), self.info)
            if not token or token != row["incident"] or row["state"] not in ("error", "stalled"):
                return False
            self.state.review(token, ignore)
            return True

    def open_project(self, key):
        s = self.records.get(key)
        if self.demo or not s or s.stale:
            raise ValueError("no project")
        reveal(s.cwd)


def stale(item):
    # Drop every private field if the corresponding snapshot can no longer be verified.
    return replace(item, stale=True, index=b"", title="", cwd="", origin="", relay="", parent="",
                   first="", latest="", answer="", files={}, trail=type(item.trail)())
