"""Conservative projection of recognized Antigravity steps, not a general protobuf reader."""
from .model import Session, stamp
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
    if isinstance(value, bytes):
        return value.decode("utf-8")
    return None


def read_ag(path, signature):
    s = Session.create("ag", "ag/" + path.name)
    with readonly_db(path, signature) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='steps' AND type='table'").fetchone():
            raise ValueError("unrecognized database")
        rows = conn.execute("""
            SELECT step_type, status, length(error_details) > 0, metadata,
                   CASE WHEN step_type IN (14, 15) THEN step_payload END
            FROM steps ORDER BY idx
        """)
        for kind, status, error, meta, payload in rows:
            try:
                at = stamp(field(field(meta, 1), 1))
            except ValueError:
                at = 0
            if not at:
                s.partial = True
            if kind in (14, 15):
                try:
                    s.add_text(extract_text(kind, payload), kind == 14)
                except ValueError:
                    s.partial = True
            s.event(at, {14: "user", 15: "reply", 132: "call"}.get(kind, "step"))
            if error:
                s.event(at, "error")
            elif status == 6:
                s.event(at, "aborted")
            elif status == 3:
                s.state = "idle" if kind == 15 else "running"
            elif status in (1, 2):
                s.state = "running"
            else:
                s.state = "unknown"
    return s.finish(signature[0][1] // 10**9)
