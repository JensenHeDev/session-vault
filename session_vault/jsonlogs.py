"""Read a bounded snapshot of a JSONL stream. Never execute tool content."""
import json

from .model import Session, number, stamp
from .search import clean
from .evidence import Tools, problem, describe
from .snapshot import checked_reader


def parts(content):
    if isinstance(content, list):
        return [x for x in content if isinstance(x, dict)]
    return [{"type": "text", "text": content}] if isinstance(content, str) else []


def text_parts(content):
    for part in parts(content):
        if part.get("type") in ("text", "input_text", "output_text"):
            if isinstance(part.get("text"), str):
                yield part["text"]


def obj(x):
    return x if isinstance(x, dict) else {}


def workspace_path(value):
    # Never open a different directory created by removing part of a logged path.
    if not isinstance(value, str) or any(c in value for c in ("\n", "\r", "\x00")):
        return ""
    return value if value == clean(value) else ""


class Codex:
    def __init__(self, s):
        self.s = s
        self.tools = Tools(s)
        self.started = 0
        # Several lanes can describe the same turn. Deduplicate within that turn only.
        self.lanes = set()
        self.requests = 0
        self.awaiting_request = False
        self.recent = {}
        self.compact_source = ""

    def text(self, value, user, at):
        if isinstance(value, str) and value.strip():
            digest = hash(value)
            if self.recent.get(user) != digest:
                self.s.add_text(value, user, at)
                self.recent[user] = digest

    def request(self, at, texts, lane):
        valid = [t for t in texts if isinstance(t, str) and t.strip() and not t.lstrip().startswith(
            ("# AGENTS.md", "<environment_context>", "<turn_aborted>", "<permissions ",
             "<user_instructions>", "<skill>", "<system-reminder>"))]
        if valid:
            value = "\n".join(valid)
            if (not self.lanes or lane in self.lanes
                    or self.recent.get(True) != hash(value)):
                self.requests += 1
                self.lanes.clear()
                self.recent.clear()
                self.tools.answered()
                if not self.awaiting_request or self.s.state in ("done", "aborted", "error"):
                    self.s.event(at, "user")
                self.awaiting_request = False
            self.lanes.add(lane)
            self.text(value, True, at)

    def read(self, row, at):
        s = self.s
        p = obj(row.get("payload"))
        typ, k = row.get("type"), p.get("type")
        if typ == "session_meta":
            s.cwd = workspace_path(p.get("cwd"))
            s.origin = clean(p.get("id") or p.get("session_id"))
            s.title = clean(p.get("title") or p.get("thread_name"))[:200]
            s.relay = clean(p.get("relay_id") or p.get("chain_id"))
            s.parent = clean(p.get("previous_thread_id") or p.get("parent_session_id"))
            s.limit = number(p.get("context_window")) or s.limit
        elif typ == "turn_context" and not s.cwd:
            s.cwd = workspace_path(p.get("cwd"))
        elif typ == "compacted":
            self.compact(at, typ)
        elif typ == "event_msg":
            if k in ("task_started", "turn_started"):
                self.tools.answered()
                self.started += 1
                self.awaiting_request = True
                self.lanes.clear()
                self.recent.clear()
                s.event(at, "start")
                s.limit = number(p.get("model_context_window")) or s.limit
            elif k == "user_message":
                self.request(at, [p.get("message")], 0)
            elif k == "agent_message":
                self.text(p.get("message"), False, at)
                if p.get("phase") == "final_answer":
                    s.event(at, "done")
            elif k in ("request_user_input", "approval_request", "exec_approval_request",
                       "apply_patch_approval_request", "elicitation_request"):
                self.tools.waiting = True
                s.event(at, "waiting")
                s.note(at, "question", clean(p.get("question") or p.get("reason")))
            elif k in ("user_input_response", "approval_response", "exec_approval_response",
                       "apply_patch_approval_response", "elicitation_response"):
                self.tools.answered()
                s.event(at, "aborted" if p.get("decision") in ("abort", "cancel", "cancelled") else "result")
            elif k == "thread_name_updated":
                s.title = clean(p.get("thread_name"))[:200] or s.title
            elif k == "item_completed":
                item = obj(p.get("item"))
                if item.get("type") in ("UserMessage", "userMessage", "user_message"):
                    self.request(at, text_parts(item.get("content")), 1)
                self.completed(at, item)
            elif k in ("task_complete", "turn_complete"):
                self.text(p.get("last_agent_message"), False, at)
                if s.state not in ("error", "aborted") or (s.state == "error" and p.get("last_agent_message")):
                    s.event(at, "done")
            elif k in ("turn_aborted", "task_aborted"):
                if p.get("reason") in ("error", "failed", "crash", "internal_error"):
                    problem(s, at, p.get("message") or p.get("error"))
                else:
                    s.event(at, "aborted")
            elif k in ("error", "stream_error"):
                problem(s, at, p.get("message") or p.get("error"))
            elif k == "context_compacted":
                self.compact(at, k)
            elif k == "token_count":
                info = obj(p.get("info"))
                usage = obj(info.get("last_token_usage"))
                s.used = number(usage.get("total_tokens")) or number(usage.get("input_tokens")) or s.used
                s.limit = number(info.get("model_context_window")) or s.limit
        elif typ == "response_item":
            cid = p.get("call_id")
            if k in ("function_call", "custom_tool_call", "local_shell_call"):
                self.tools.call(at, cid, p.get("name") or k,
                                p.get("arguments") or p.get("input") or p.get("action"))
            elif k in ("function_call_output", "custom_tool_call_output"):
                status = p.get("status")
                self.tools.result(at, cid, p.get("output"), status in ("failed", "error"),
                                  cancelled=status in ("cancelled", "canceled", "declined", "rejected"))
            elif k == "message":
                texts = list(text_parts(p.get("content")))
                if p.get("role") == "user":
                    self.request(at, texts, 2)
                elif p.get("role") == "assistant":
                    value = "\n".join(texts)
                    duplicate = self.recent.get(False) == hash(value)
                    self.text(value, False, at)
                    if not duplicate or s.state != "done":
                        s.event(at, "reply")
                    if p.get("phase") == "final_answer":
                        s.event(at, "done")

    def compact(self, at, source):
        s = self.s
        if (self.compact_source and self.compact_source != source and s.events
                and s.events[-1][1] == "compact" and abs(at - s.events[-1][0]) <= 5):
            self.compact_source = ""
            return
        self.compact_source = source
        s.event(at, "compact")

    def completed(self, at, item):
        """Prefer explicit completion metadata over the wrapper's guessed paths."""
        kind, status = item.get("type"), item.get("status")
        s = self.s
        if kind in ("AgentMessage", "agentMessage", "agent_message"):
            self.text("\n".join(text_parts(item.get("content") or item.get("text"))), False, at)
            if item.get("phase") == "final_answer":
                s.event(at, "done")
        if kind in ("CommandExecution", "commandExecution", "command_execution"):
            command = item.get("command")
            if isinstance(command, list) and len(command) > 2 and command[-2] in ("-Command", "-c", "/c", "-lc"):
                command = command[-1]
            _, commands, _ = describe("exec_command", {"command": command})
            for cmd in commands:
                if not any(k == "command" and text == cmd for _, k, text in list(s.trail)[-8:]):
                    s.note(at, "command", cmd)
        code = item.get("exit_code", item.get("exitCode"))
        if status in ("cancelled", "canceled", "declined", "rejected"):
            s.event(at, "aborted")
        elif (type(code) is int and code != 0) or status in ("failed", "Failed"):
            s.event(at, "failed")
            message = item.get("error") or item.get("stderr") or item.get("aggregated_output")
            s.note(at, "failed", clean(message) or ("执行失败，退出码 " + str(code) if code else "执行失败"))
        elif kind in ("FileChange", "fileChange", "file_change") and status in ("completed", "Completed", "success"):
            changes = item.get("changes")
            if isinstance(changes, dict):
                self.tools.files(at, changes)
            elif isinstance(changes, list):
                self.tools.files(at, [obj(c).get("path") for c in changes])

    def finish(self):
        s = self.s
        s.turns = max(s.turns, self.started, self.requests)
        self.tools.finish()


class Claude:
    def __init__(self, s):
        self.s = s
        self.tools = Tools(s)
        self.seen = set()

    def read(self, row, at):
        s = self.s
        typ, msg = row.get("type"), obj(row.get("message"))
        content = msg.get("content")
        s.cwd = s.cwd or workspace_path(row.get("cwd"))
        s.origin = s.origin or clean(row.get("sessionId"))
        s.parent = s.parent or clean(row.get("previousSessionId"))
        s.relay = s.relay or clean(row.get("relayId"))
        if typ in ("custom-title", "ai-title", "summary"):
            s.title = clean(row.get("customTitle") or row.get("aiTitle") or row.get("summary"))[:200] or s.title
        if typ == "user":
            for part in parts(content):
                if part.get("type") == "tool_result":
                    self.tools.result(at, part.get("tool_use_id"), part.get("content"), part.get("is_error"))
            text = "" if row.get("isMeta") else "\n".join(text_parts(content))
            if text.lstrip().startswith("[Request interrupted"):
                s.event(at, "aborted")
            elif text.strip():
                self.tools.answered()
                s.add_text(text, True, at)
                s.event(at, "user")
        elif typ == "assistant":
            usage = obj(msg.get("usage"))
            s.used = sum(number(usage.get(k)) for k in (
                "input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")) or s.used
            text = "\n".join(text_parts(content))
            if text.strip():
                s.add_text(text, at=at)
                s.event(at, "reply")
            for part in parts(content):
                if part.get("type") == "tool_use":
                    cid = part.get("id")
                    if not isinstance(cid, str):
                        cid = None
                    if cid and cid in self.seen:
                        continue
                    if cid:
                        self.seen.add(cid)
                    self.tools.call(at, cid, part.get("name"), part.get("input"))
            if row.get("isApiErrorMessage"):
                problem(s, at, text)
            elif msg.get("stop_reason") in ("end_turn", "stop_sequence"):
                s.event(at, "done")
            elif msg.get("stop_reason") == "max_tokens":
                problem(s, at, "回复达到输出上限")
        elif typ == "system":
            if row.get("subtype") == "compact_boundary":
                s.event(at, "compact")
            elif row.get("subtype") == "turn_duration" and s.state == "running" and not self.tools.waiting:
                s.event(at, "done")
            elif row.get("level") == "error" or row.get("subtype") == "api_error":
                problem(s, at, row.get("error") or row.get("content"))

    def finish(self):
        self.tools.finish()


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
