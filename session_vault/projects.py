"""Group by full workspace, then link windows only with evidence of a handoff."""
from collections import defaultdict
from hashlib import blake2s
import json
import ntpath
import re

from .search import clean
from .snapshot import checked_reader, file_info

INCOMING = re.compile(
    r"(?i)自动接力|接力(?:窗口|任务|续接)|第\s*\d+\s*棒|"
    r"(?:先读|请读|先看|接续|续接|继续|读取|接手|交接|上一窗|read|resume).{0,60}handoff\.md|"
    r"handoff\.md.{0,60}(?:继续|接力|接手|续接|resume)", re.S)
UUID = re.compile(r"(?i)(?<![0-9a-f])[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}(?![0-9a-f])")
LAUNCH = re.compile(r"(?i)【codex[ -]relay[ -]guard\s*启动标记[｜|][^】\n]*】")
AUTO = re.compile(r"^(?:请)?(?:自动接力|接力窗口)[，,：:\s].{0,60}handoff\.md", re.I)


def reference(value):
    return value.lower() if UUID.fullmatch(value) else value


def digest(value):
    return blake2s(value.encode(), digest_size=10).hexdigest()


def title_index(path):
    """Optional Codex name index. Do not open an adjacent client's database."""
    names = {}
    try:
        if file_info(path)[0] > 16 * 1024**2:
            return {}
        with checked_reader(path) as stream:
            for line in stream:
                if len(line) > 65536:
                    continue
                try:
                    row = json.loads(line)
                    if isinstance(row, dict) and isinstance(row.get("id"), str):
                        title = clean(row.get("thread_name") or row.get("title"))
                        if title:
                            names[row["id"]] = title[:200]
                except (ValueError, RecursionError):
                    continue
    except OSError:
        return {}
    return names


def identity(cwd):
    if not cwd or any(c in cwd for c in ("\x00", "\n", "\r")):
        return "", "未识别项目"
    if cwd.startswith("/") and not cwd.startswith("//"):
        if ".." in cwd.split("/"):
            return "", "未识别项目"
        key = cwd.rstrip("/") or "/"
        return key, key.rsplit("/", 1)[-1] or key
    raw = cwd.removeprefix("\\\\?\\").replace("/", "\\")
    if not re.match(r"^[a-zA-Z]:\\", raw) or ".." in raw.split("\\") or ":" in raw[2:]:
        return "", "未识别项目"
    path = ntpath.normpath(raw)
    return ntpath.normcase(path), ntpath.basename(path) or path


def brief(value, length=110):
    line = " ".join(value.split())
    return line[:length] + ("…" if len(line) > length else "")


def organize(records, names):
    info, chains = {}, defaultdict(list)
    previous, by_origin, explicit = {}, {}, {}
    for s in sorted(records.values(), key=lambda item: (item.started, item.last, item.key)):
        path, project = identity(s.cwd)
        scope = (path, s.client, s.source_id)
        # A launch marker identifies the window. It is not a parent reference.
        hint = LAUNCH.sub("", s.first[:900]).strip()
        relay = INCOMING.search(hint)
        ancestor = None
        basis = ""
        if path and not s.stale:
            if s.relay:
                ancestor = explicit.get((scope, s.relay))
                explicit[scope, s.relay] = s
                basis = "接力标识"
            if not ancestor and s.parent:
                ancestor = by_origin.get((scope, reference(s.parent)))
                basis = "上游会话"
            if relay and not ancestor and not s.relay and not s.parent:
                refs = set(UUID.findall(hint.lower()))
                if len(refs) == 1:
                    ancestor = by_origin.get((scope, next(iter(refs))))
                    if ancestor:
                        basis = "交接引用"
                last = previous.get(scope)
                # Never turn a missing explicit reference into a guess about a neighbour.
                if (not refs and last and 0 < last.started < s.started
                        and last.state not in ("running", "waiting", "error")
                        and -30 <= s.started - last.last <= 48 * 3600):
                    if ("handoff.md" in last.answer.lower()
                            or any(ntpath.basename(f).lower() == "handoff.md" for f in last.files)
                            or AUTO.search(hint)):
                        ancestor, basis = last, "交接提示推断"
            previous[scope] = s
            if s.origin:
                key = scope, reference(s.origin)
                by_origin[key] = s if key not in by_origin else None
        chain = info[ancestor.key]["chain"] if ancestor else s.key
        chains[chain].append(s.key)
        title = (names.get(s.key, "") if s.client == "codex" else "") or s.title
        info[s.key] = dict(project=project, projectId=digest(path), chain=chain,
                           position=len(chains[chain]), basis=basis if ancestor else "",
                           title=brief(title or s.first, 150) or " · ".join(s.topics) or "未命名会话",
                           named=bool(title), excerpt=brief(s.answer or s.latest))
    for chain, keys in chains.items():
        revision = digest(repr([(k, records[k].revision, records[k].stale, info[k]["title"]) for k in keys]))
        for key in keys:
            info[key].update(chainSize=len(keys), mainTitle=info[chain]["title"], revision=revision)
    return info, dict(chains)
