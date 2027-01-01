"""Single-writer index. Publish complete generations, serve the previous one during scans."""
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import os
from pathlib import Path
import stat
from threading import Event, Lock
import time

from .antigravity import read_ag
from .jsonlogs import read_jsonl
from .model import CLIENTS, STATES, EVENTS, SIGNALS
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


def discover(root, suffix, depth):
    if linked(root.lstat()):
        raise OSError("link skipped")
    with os.scandir(root) as entries:
        for entry in entries:
            try:
                info = entry.stat(follow_symlinks=False)
            except FileNotFoundError:
                continue
            if linked(info):
                continue
            if stat.S_ISREG(info.st_mode) and entry.name.endswith(suffix):
                yield Path(entry.path)
            elif depth and stat.S_ISDIR(info.st_mode):
                yield from discover(Path(entry.path), suffix, depth - 1)


class Vault:
    def __init__(self, roots=None, demo=None):
        self.roots = sources() if roots is None else roots
        self.cache = {}
        self.records = {s.key: s for s in demo or []}
        self.demo = demo is not None
        self.synced = int(time.time()) if self.demo else 0
        self.report = {key: dict(folders=int(self.demo), skipped=0) for key in CLIENTS}
        self.lock = Lock()
        self.wake = Event()
        self.scanning = False
        self.failed = False

    def run(self):
        while True:
            self.wake.clear()
            try:
                self.scan()
            except Exception:
                # No exception text: errors can include absolute paths or record content.
                self.failed = True
            self.wake.wait(10)

    def scan(self):
        self.scanning = True
        try:
            if not self.demo:
                self._rebuild()
            self.synced = int(time.time())
            self.failed = False
        finally:
            self.scanning = False

    def _rebuild(self):
        cache = {}
        report = {key: dict(folders=0, skipped=0) for key in CLIENTS}
        for source in self.roots:
            client, root = source.client, source.root
            stats = report[client]
            try:
                check_parents(root)
                paths = list(discover(root, ".db" if client == "ag" else ".jsonl", source.depth))
                stats["folders"] += 1
            except FileNotFoundError:
                continue
            except OSError:
                stats["skipped"] += 1
                for key, (_, item) in self.cache.items():
                    if key[0] == source:
                        cache[key] = (None, replace(item, stale=True, index=b""))
                continue
            for path in paths:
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
                    cache[key] = (signature, item)
                except Exception:
                    stats["skipped"] += 1
                    if previous_item := self.cache.get(key):
                        cache[key] = (None, replace(previous_item[1], stale=True, index=b""))
        by_key = {}
        for _, item in cache.values():
            if item.key not in by_key or by_key[item.key].last < item.last:
                by_key[item.key] = item
        self.cache = cache
        with self.lock:
            self.records, self.report = by_key, report

    def query(self, q="", refresh=False):
        if refresh and not self.scanning:
            self.wake.set()
        now = int(time.time())
        with self.lock:
            records, report = self.records, self.report
        words = [x.encode("utf-8", "replace") for x in q.casefold().split()]
        rows = [s.summary(now) for s in records.values() if not words or s.matches(words)]
        rows.sort(key=lambda r: (-r["last"], r["id"]))
        counts = Counter(s.client for s in records.values())
        return dict(rows=rows, now=now, report=report, counts=counts, demo=self.demo,
                    synced=self.synced, scanning=self.scanning or self.wake.is_set(), failed=self.failed,
                    clients=CLIENTS, states=STATES, signals=SIGNALS, events=EVENTS)

    def detail(self, key):
        s = self.records.get(key)
        if s is None:
            return None
        row = s.summary(int(time.time()))
        return dict(row=row, events=list(s.events), markdown=export(row, s.events))


def export(row, events):
    def utc(at):
        return datetime.fromtimestamp(at, timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if at else "未知"

    client = row["client"]
    lines = ["# 会话事实摘录", "", f"- 客户端：{CLIENTS[client]}",
             "- 固定主题标签：" + "、".join(row["topics"] or ["未分类"]),
             f"- 记录范围（UTC）：{utc(row['start'])} 至 {utc(row['last'])}",
             f"- 末次状态（推断）：{STATES[row['state']]}",
             f"- 请求轮次：{row['turns']} · 工具调用：{row['calls']} · 错误记录：{row['errors']}"]
    if client == "ag":
        lines.append("- Antigravity 轮次、工具调用和状态均由步骤类型估算。")
    if row["used"]:
        lines.append(f"- 最近上下文用量（估算）：{row['used']} / {row['limit'] or '窗口未知'} tokens")
    lines.extend(["", "## 健康提示", ""])
    lines.extend(["- " + SIGNALS[k] for k in row["flags"]] or ["- 未触发已知规则"])
    # Count only turns whose start is still in the bounded event buffer.
    groups = []
    for at, kind in events:
        if kind in ("start", "user"):
            groups.append([at, Counter(), kind])
        if groups:
            groups[-1][1][kind] += 1
            groups[-1][2] = kind
    if groups:
        lines.extend(["", "## 最近轮次（UTC，最多 8 轮）", ""])
        for at, counts, last in groups[-8:]:
            errors = counts["error"] + counts["failed"]
            lines.append(f"- {utc(at)} · 调用 {counts['call']} 次 · 错误 {errors} 次 · 末次事件：{EVENTS[last]}")
    lines.extend(["", "## 最近事件（UTC，最多 30 条）", ""])
    lines.extend(f"- {utc(at)} · {EVENTS[kind]}" for at, kind in list(events)[-30:])
    lines.extend(["", "仅含结构化事实。未包含原文、工具参数、路径或会话标识。", ""])
    return "\n".join(lines)
