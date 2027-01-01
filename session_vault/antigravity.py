"""Conservative projection of recognized Antigravity steps, not a general protobuf reader."""
from urllib.parse import unquote, urlsplit
import os
import sqlite3

from .evidence import Tools, problem
from .model import Session, stamp
from .search import clean
from .snapshot import readonly_db


def fields(data):
    pos = 0

    def varint():
        nonlocal pos
        value = 0
        for shift in range(0, 70, 7):
            if pos >= len(data):
                break
            byte = data[pos]
            pos += 1
            value |= (byte & 127) << shift
            if byte < 128:
                return value
        raise ValueError("invalid varint")

    if not isinstance(data, bytes):
        raise ValueError("expected blob")
    while pos < len(data):
        key = varint()
        wire = key & 7
        if key < 8 or wire not in (0, 1, 2, 5):
            raise ValueError("unexpected field")
        if wire == 0:
            yield key >> 3, varint()
        else:
            size = varint() if wire == 2 else (8 if wire == 1 else 4)
            if size > len(data) - pos:
                raise ValueError("truncated field")
            yield key >> 3, data[pos:pos + size]
            pos += size


def field(blob, tag):
    return next((v for k, v in fields(blob) if k == tag), None)


def extract_text(kind, payload):
    if kind == 15:
        # Exclude reasoning, arguments and tool responses.
        value = field(field(payload, 20), 1)
    else:
        request = field(payload, 19)
        value = field(request, 2)
        if not value:
            nested = field(request, 3)
            value = field(nested, 1) if nested else None
    # Well-formed steps may carry only a tool, attachment or non-public metadata.
    # Never fall back to some other byte field for display text.
    if value is None:
        return None
    if not isinstance(value, bytes):
        raise ValueError("invalid text field")
    return value.decode("utf-8")


def workspace(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='trajectory_metadata_blob' AND type='table'").fetchone():
        return ""
    row = conn.execute("SELECT data FROM trajectory_metadata_blob LIMIT 1").fetchone()
    if row:
        try:
            uri = field(row[0], 7) or field(field(row[0], 1), 1)
            if isinstance(uri, bytes) and uri.startswith(b"file:///"):
                path = unquote(urlsplit(uri.decode()).path, errors="strict")
                if (path.startswith("//") or any(c in path for c in ("\n", "\r", "\x00"))
                        or path != clean(path) or ".." in path.replace("\\", "/").split("/")):
                    return ""
                if os.name == "nt" and len(path) > 2 and path[2] == ":":
                    path = path[1:]
                return os.path.normpath(path)
        except ValueError:
            pass
    return ""


def read_ag(path, signature):
    s = Session.create("ag", "ag/" + path.name)
    with readonly_db(path, signature) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='steps' AND type='table'").fetchone():
            raise ValueError("unrecognized database")
        try:
            s.cwd = workspace(conn)
        except sqlite3.DatabaseError:
            # Optional workspace metadata can change schema independently of steps.
            s.partial = True
        tools = Tools(s)
        rows = conn.execute("""
            SELECT step_type, status, substr(error_details,1,8192), metadata,
                   CASE WHEN step_type IN (14, 15) THEN step_payload END
            FROM steps ORDER BY idx
        """)
        for index, (kind, status, error, meta, payload) in enumerate(rows):
            try:
                at = stamp(field(field(meta, 1), 1))
            except ValueError:
                at = 0
            if not at:
                s.partial = True
            if kind in (14, 15):
                try:
                    s.add_text(extract_text(kind, payload), kind == 14, at)
                except ValueError:
                    s.partial = True
            if kind == 132:
                name, params = "", None
                try:
                    desc = field(meta, 4)
                    if desc:
                        name, params = field(desc, 2), field(desc, 3)
                except ValueError:
                    s.partial = True
                cid = str(index)
                tools.call(at, cid, name.decode(errors="replace") if isinstance(name, bytes) else "",
                           params.decode(errors="replace") if isinstance(params, bytes) else "")
                if status == 3 and not error:
                    tools.result(at, cid, "")
                elif status in (6, 7) or error:
                    tools.active.pop(cid, None)
            else:
                s.event(at, {14: "user", 15: "reply"}.get(kind, "step"))
            if status == 6:
                s.event(at, "aborted")
            elif error or status == 7:
                if isinstance(error, bytes):
                    error = error.decode(errors="replace")
                    if any(not c.isprintable() and not c.isspace() for c in error):
                        error = ""
                problem(s, at, error)
            elif status == 3:
                s.state = "idle" if kind == 15 else "running"
            elif status in (1, 2):
                s.state = "running"
            else:
                s.state = "unknown"
        tools.finish()
    return s.finish(signature[0][1] // 10**9)
