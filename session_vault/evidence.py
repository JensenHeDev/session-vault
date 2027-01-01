"""Extract a small, inert subset of tool evidence. Never evaluate logged code."""
import json
import re

from .search import clean

ASK = {"request_user_input", "request_user_input_async", "askuserquestion",
       "exitplanmode", "request_approval", "ask_user", "ask_user_question"}
EDIT = {"edit", "write", "multiedit", "notebookedit", "edit_file", "write_to_file",
        "multi_replace_file_content", "replace_file_content", "apply_patch", "apply_edits"}
PATCH = re.compile(r"(?m)^\*\*\* (?:Add|Update|Delete) File: (.+?)\s*$|^\*\*\* Move to: (.+?)\s*$")
# Codex's exec wrapper may embed a JS string literal. Only read literal characters.
LITERAL = re.compile(r"""(?:\b(cmd|command|path)["']?\s*:\s*|(?:apply_patch|applyPatch)\(\s*(?:String\.raw)?)(["'\x60])((?:\\.|(?!\2)[^\\]){1,32000})\2""")
EXIT = re.compile(r'(?im)(?:^Process exited with code |^Exit code:\s*|"exit_code"\s*:\s*)(-?\d{1,8})\b')


def as_dict(raw):
    if isinstance(raw, str) and len(raw) <= 512000:
        try:
            raw = json.loads(raw)
        except (ValueError, RecursionError):
            return {}
    return raw if isinstance(raw, dict) else {}


def describe(name, raw):
    name = clean(name).lower().split(".")[-1][:80]
    args = as_dict(raw)
    command = args.get("cmd") or args.get("command") or args.get("CommandLine")
    if isinstance(command, list):
        command = " ".join(str(x) for x in command if isinstance(x, str))
    commands, paths = [], []
    if name in ("bash", "exec_command", "shell", "shell_command", "local_shell_call", "run_command"):
        commands.append(command)
    if name in EDIT:
        paths.append(args.get("file_path") or args.get("path") or args.get("TargetFile") or args.get("Path"))
        edits = args.get("edits")
        if isinstance(edits, list):
            paths.extend(e.get("path") for e in edits[:60] if isinstance(e, dict))
        if name == "apply_patch":
            patch = args.get("patch", raw)
            if isinstance(patch, str):
                paths.extend(a or b for a, b in PATCH.findall(patch))
    if name == "exec" and isinstance(raw, str):
        for match in LITERAL.finditer(raw[:64000]):
            key, quote, content = match.groups()
            if quote == '"':
                try:
                    content = json.loads(quote + content + quote)
                except ValueError:
                    pass
            if key in ("cmd", "command"):
                commands.append(content)
            elif key == "path" and "apply_edits" in raw:
                paths.append(content)
            elif not key:
                paths.extend(a or b for a, b in PATCH.findall(content.replace("\\n", "\n")))
    return (name or "工具", [value for x in commands[:12] if (value := clean(x))],
            [value[:500] for x in paths[:60] if (value := clean(x))])


class Tools:
    def __init__(self, session):
        self.s = session
        self.active = {}
        self.questions = set()
        self.async_questions = set()
        self.waiting = False

    def files(self, at, paths):
        for path in paths:
            path = clean(path)[:500]
            if not path or path in self.s.files and abs(self.s.files[path] - at) <= 2:
                continue
            if len(self.s.files) >= 100 and path not in self.s.files:
                self.s.clipped = True
                continue
            self.s.files[path] = at
            self.s.note(at, "file", path)

    def call(self, at, cid, name, raw):
        name, commands, paths = describe(name, raw)
        self.s.event(at, "call")
        self.s.note(at, "tool", name)
        for cmd in commands:
            self.s.note(at, "command", cmd)
        if isinstance(cid, str) and cid:
            self.active[cid] = paths
        else:
            self.s.partial = True
        if name in ASK:
            self.waiting = True
            if isinstance(cid, str) and cid:
                (self.async_questions if name.endswith("_async") else self.questions).add(cid)
            self.s.event(at, "waiting")
            questions = as_dict(raw).get("questions")
            if isinstance(questions, list):
                for q in questions[:5]:
                    if isinstance(q, dict):
                        self.s.note(at, "question", clean(q.get("question") or q.get("title")))

    def answered(self):
        if self.s.state == "waiting":
            self.s.state = "running"
        self.waiting = False
        for cid in self.questions:
            self.active.pop(cid, None)
        self.questions.clear()
        self.async_questions.clear()

    def result(self, at, cid, output, failed=False, *, cancelled=False):
        if not isinstance(cid, str) or not cid:
            self.s.partial = True
            cid = None
        paths = self.active.pop(cid, [])
        if cid in self.questions:
            self.questions.discard(cid)
            self.waiting = bool(self.questions or self.async_questions)
        if isinstance(output, dict):
            code = output.get("exit_code", output.get("exitCode"))
            cancelled = cancelled or output.get("status") in ("cancelled", "canceled", "declined", "rejected")
            failed = (failed or (type(code) is int and code != 0) or output.get("is_error") is True
                      or output.get("status") in ("failed", "error"))
            output = output.get("stderr") or output.get("error") or output.get("output")
        if isinstance(output, list):
            output = "\n".join(p["text"] for p in output if isinstance(p, dict)
                               and isinstance(p.get("text"), str))
        text = output if isinstance(output, str) else ""
        exit_status = EXIT.search(text[:4096])
        failed = (failed or bool(exit_status and int(exit_status[1])) or
                  text.startswith(("Failed to apply patch", "apply_patch verification failed", "Error:")))
        if (failed or cancelled) and cid in self.async_questions:
            self.async_questions.remove(cid)
            self.waiting = bool(self.questions or self.async_questions)
        if cancelled or (failed and re.search(
                r"(?i)interrupted by user|user (?:cancelled|canceled|denied|rejected)|用户(?:取消|拒绝|中止)", text[:350])):
            self.s.event(at, "aborted")
            return
        self.s.event(at, "failed" if failed else "result")
        if failed:
            self.s.note(at, "failed", clean(text) or "工具执行失败，未提供错误详情")
        else:
            if exit_status:
                self.s.note(at, "outcome", "退出码 0")
            self.files(at, paths)

    def finish(self):
        self.s.pending = len(self.active)
        s = self.s
        if self.waiting and s.state not in ("aborted", "error", "done"):
            s.state = "waiting"
        elif s.state in ("running", "done") and s.trail and s.trail[-1][1] == "reply":
            # Require explicit blocking language. A question mark alone is not evidence.
            if re.search(r"(?i)(?:请(?:先)?(?:你)?(?:确认|回复|选择|批准).{0,60}(?:我再|后[，, ]*再|才[能会])"
                         r"|等(?:待)?你(?:的)?(?:确认|回复|授权|选择)(?:后|。|$)|"
                         r"waiting for (?:your|user) (?:confirmation|approval|response))", s.answer[-220:]):
                s.state = "waiting"


def problem(s, at, value):
    if isinstance(value, dict):
        value = value.get("message") or value.get("detail")
    text = clean(value)
    if re.search(r"(?i)^(?:(?:request|operation|turn|task) )?(?:aborted|cancelled|canceled|interrupted) by (?:the )?user|用户(?:主动)?(?:取消|中止|中断)", text):
        s.event(at, "aborted")
    else:
        s.event(at, "error")
        s.note(at, "error", text or "客户端记录异常，未提供错误详情")
