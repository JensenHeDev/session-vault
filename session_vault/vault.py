"""Single-writer index. Publish complete generations, serve the previous one during scans."""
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
from .projects import digest, identity, organize, title_index
from .report import local_report, share_report
from .snapshot import check_parents, linked, version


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


class Vault:
    def __init__(self, roots=None, demo=None, state_home=None):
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
                self.failed = True
            self.wake.wait(10)

    def stop(self):
        self.stopped.set()
        self.wake.set()

    def scan(self):
        with self.scan_lock:
            self.scanning = True
            try:
                if not self.demo:
                    self.state.reload()
                    self._rebuild()
                self.synced = int(time.time())
                self.failed = False
            finally:
                self.scanning = False

    def _rebuild(self):
        cache = {}
        indexes = {}
        report = {key: dict(folders=0, skipped=0) for key in CLIENTS}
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
                previous, item = self.cache.get(key, (None, None))
                try:
                    signature = version(path)
                    if signature != previous:
                        size, ns, _ = signature[0]
                        if client == "ag":
                            item = read_ag(path, signature)
                        else:
                            item = read_jsonl(client, path, size, ns // 10**9)
                            if version(path) != signature:
                                raise OSError("snapshot changed")
                        identify(source, path, item, signature)
                    cache[key] = (signature, item)
                except Exception:
                    stats["skipped"] += 1
                    if previous_item := self.cache.get(key):
                        cache[key] = (None, stale(previous_item[1]))
        by_key, names, ranks = {}, {}, {}
        for (source, _), (signature, item) in cache.items():
            rank = (not item.stale, item.last, not item.partial, signature[0][1] if signature else 0)
            if item.key not in ranks or ranks[item.key] < rank:
                ranks[item.key] = rank
                by_key[item.key] = item
                if item.origin:
                    names[item.key] = indexes.get(source.root.parent, {}).get(item.origin, "")
        if self.stopped.is_set():
            return
        info, chains = organize(by_key, names)
        self.cache = cache
        with self.lock:
            self.records, self.report = by_key, report
            self.info, self.chains = info, chains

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
        words = [x.encode("utf-8", "replace") for x in q.casefold().split()]
        rows = [self._row(s, now, info) if local else s.summary(now) for s in records.values()
                if not words or s.matches(words, info[s.key]["title"])]
        rows.sort(key=lambda r: (-r["last"], r["id"]))
        counts = Counter(s.client for s in records.values())
        return dict(rows=rows, now=now, report=report, counts=counts, demo=self.demo,
                    synced=self.synced, scanning=self.scanning or self.wake.is_set(), failed=self.failed,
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
