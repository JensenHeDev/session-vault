"""Read a bounded snapshot of a JSONL stream. Never execute tool content."""
import json

from .model import Session, number, stamp
from .snapshot import checked_reader


def parts(content):
    if isinstance(content, list):
        return [x for x in content if isinstance(x, dict)]
    return [{"type": "text", "text": content}] if isinstance(content, str) else []


def text_parts(content):
    for part in parts(content):
        if part.get("type") in ("text", "input_text", "output_text"):
            yield part.get("text")


def obj(x):
    return x if isinstance(x, dict) else {}


class Codex:
    def __init__(self, s):
        self.s = s
        self.open = set()
        self.started = 0
        # Multiple log formats can describe one turn. Count each lane independently
        # and stream its text immediately instead of retaining all messages twice.
        self.requests = [0, 0, 0]
        self.recent = {}
        self.user_events = False
        self.last_user_at = 0

    def text(self, value, user):
        if isinstance(value, str) and value.strip():
            digest = hash(value)
            if self.recent.get(user) != digest:
                self.s.add_text(value, user)
                self.recent[user] = digest

    def request(self, at, texts, lane):
        valid = [t for t in texts if isinstance(t, str) and t.strip() and not t.lstrip().startswith(
            ("# AGENTS.md", "<environment_context>", "<turn_aborted>", "<permissions ",
             "<user_instructions>", "<skill>", "<system-reminder>"))]
        if valid:
            self.requests[lane] += 1
            self.last_user_at = at
            self.text("\n".join(valid), True)
        return bool(valid)

    def read(self, row, at):
        s = self.s
        p = obj(row.get("payload"))
        typ, k = row.get("type"), p.get("type")
        if typ == "event_msg":
            if k == "task_started":
                self.started += 1
                s.event(at, "start")
                s.limit = number(p.get("model_context_window")) or s.limit
            elif k == "user_message":
                if self.request(at, [p.get("message")], 0) and not self.started:
                    s.event(at, "user")
                    self.user_events = True
            elif k == "agent_message":
                self.text(p.get("message"), False)
            elif k == "item_completed":
                item = obj(p.get("item"))
                if item.get("type") in ("UserMessage", "userMessage", "user_message"):
                    self.request(at, text_parts(item.get("content")), 1)
                if number(item.get("exit_code")) or item.get("status") in ("failed", "Failed"):
                    s.event(at, "failed")
            elif k in ("task_complete", "turn_complete"):
                s.event(at, "done")
            elif k in ("turn_aborted", "task_aborted"):
                s.event(at, "aborted")
            elif k in ("error", "stream_error"):
                s.event(at, "error")
            elif k == "context_compacted":
                s.event(at, "compact")
                s.used = 0
            elif k == "token_count":
                info = obj(p.get("info"))
                usage = obj(info.get("last_token_usage"))
                s.used = number(usage.get("total_tokens")) or number(usage.get("input_tokens")) or s.used
                s.limit = number(info.get("model_context_window")) or s.limit
        elif typ == "response_item":
            cid = p.get("call_id")
            if k in ("function_call", "custom_tool_call", "local_shell_call"):
                s.event(at, "call")
                if isinstance(cid, str):
                    self.open.add(cid)
            elif k in ("function_call_output", "custom_tool_call_output"):
                s.event(at, "result")
                if isinstance(cid, str):
                    self.open.discard(cid)
            elif k == "message":
                texts = list(text_parts(p.get("content")))
                if p.get("role") == "user":
                    self.request(at, texts, 2)
                elif p.get("role") == "assistant":
                    for text in texts:
                        self.text(text, False)
                    s.event(at, "reply")
                    if p.get("phase") == "final_answer":
                        s.event(at, "done")

    def finish(self):
        s = self.s
        requests = max(self.requests)
        s.turns = max(s.turns, self.started, requests)
        s.pending = len(self.open)
        if not self.started and not self.user_events and requests:
            if not s.events or self.last_user_at > s.events[-1][0]:
                s.event(self.last_user_at or s.last, "start")


class Claude:
    def __init__(self, s):
        self.s = s
        self.open = set()
        self.seen = set()

    def read(self, row, at):
        s = self.s
        typ, msg = row.get("type"), obj(row.get("message"))
        content = msg.get("content")
        if typ == "user":
            user = False
            for part in parts(content):
                if part.get("type") == "tool_result":
                    self.open.discard(part.get("tool_use_id"))
                    s.event(at, "failed" if part.get("is_error") else "result")
                elif part.get("type") == "text" and not row.get("isMeta"):
                    text = part.get("text")
                    if isinstance(text, str) and text.startswith("[Request interrupted"):
                        s.event(at, "aborted")
                    elif isinstance(text, str) and text.strip():
                        s.add_text(text, True)
                        user = True
            if user:
                s.event(at, "user")
        elif typ == "assistant":
            usage = obj(msg.get("usage"))
            s.used = sum(number(usage.get(k)) for k in (
                "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")) or s.used
            for part in parts(content):
                if part.get("type") == "tool_use":
                    cid = part.get("id")
                    if cid and cid in self.seen:
                        continue
                    if cid:
                        self.seen.add(cid)
                        self.open.add(cid)
                    s.event(at, "call")
                elif part.get("type") == "text":
                    s.add_text(part.get("text"))
                    s.event(at, "reply")
            if row.get("isApiErrorMessage"):
                s.event(at, "error")
            elif msg.get("stop_reason") in ("end_turn", "stop_sequence"):
                s.event(at, "done")
            elif msg.get("stop_reason") == "max_tokens":
                s.event(at, "aborted")
        elif typ == "system":
            if row.get("subtype") == "compact_boundary":
                s.event(at, "compact")
                s.used = 0
            elif row.get("subtype") == "turn_duration":
                s.event(at, "done")
            elif row.get("level") == "error" or row.get("subtype") == "api_error":
                s.event(at, "error")

    def finish(self):
        self.s.pending = len(self.open)


def read_jsonl(client, path, size, fallback):
    s = Session.create(client, client + "/" + path.name)
    parser = Codex(s) if client == "codex" else Claude(s)
    line_limit = 8 * 1024 * 1024
    with checked_reader(path) as stream:
        remaining = size
        while remaining > 0:
            line = stream.readline(min(remaining, line_limit))
            if not line:
                s.partial = True
                break
            remaining -= len(line)
            if not line.endswith(b"\n") and remaining:
                s.partial = True
                while remaining and line and not line.endswith(b"\n"):
                    line = stream.readline(min(remaining, line_limit))
                    remaining -= len(line)
                continue
            if not line.strip():
                continue
            try:
                row = json.loads(line)
                if not isinstance(row, dict):
                    raise ValueError()
                at = stamp(row.get("timestamp"))
                s.observe(at)
                parser.read(row, at)
            except (ValueError, TypeError, OverflowError, RecursionError):
                s.partial = True
    parser.finish()
    return s.finish(fallback)
