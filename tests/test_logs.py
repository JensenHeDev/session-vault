"""Synthetic sources only. Files live in per-test temporary directories."""
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

from session_vault.model import Session, SIGNALS
from session_vault.vault import Source, Vault

NOW = int(time.time()) - 40
MARK = "synthetic-needle-007"


def event(typ, **fields):
    return {"type": "event_msg", "payload": {"type": typ, **fields}}


def response(typ, **fields):
    return {"type": "response_item", "payload": {"type": typ, **fields}}


def message(typ, content, **fields):
    return {"type": typ, "message": {"content": content, **fields}}


class Logs(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.a = self.root / "sessions"
        self.b = self.root / "projects"
        self.a.mkdir()
        self.b.mkdir()
        self.v = Vault([Source("codex", self.a, 3), Source("claude", self.b, 1)],
                       state_home=self.root / "app")

    def write(self, root, *entries, name="example"):
        path = root / (name + ".jsonl")
        with path.open("w", encoding="utf-8") as handle:
            for i, row in enumerate(entries):
                handle.write(json.dumps({"timestamp": NOW + i, **row}) + "\n")
        return path

    def row(self):
        self.v.scan()
        return self.v.query()["rows"][0]

    def test_codex_deduplicates_and_never_projects_text(self):
        text = MARK + " 数据库索引"
        self.write(self.a, event("task_started"), event("user_message", message=text),
                   event("item_completed", item={"type": "UserMessage", "content": text}),
                   response("message", role="user", content=text),
                   response("function_call", call_id="c", arguments="do-not-index"),
                   response("function_call_output", call_id="c", output="tool-only"),
                   event("token_count", info={"last_token_usage": {"total_tokens": 8400},
                                              "model_context_window": 10000}),
                   response("message", role="assistant", content="answer-example"),
                   event("task_complete"))
        row = self.row()
        self.assertEqual((row["turns"], row["calls"], row["pending"]), (1, 1, 0))
        self.assertEqual(row["flags"], ["context"])
        self.assertEqual(row["state"], "done")
        self.assertIn("数据存储", row["topics"])
        self.assertEqual(len(self.v.query("NEEDLE 索引 ANSWER")["rows"]), 1)
        self.assertFalse(self.v.query("tool-only")["rows"])
        self.assertFalse(self.v.query("do-not-index")["rows"])
        detail = self.v.detail(row["id"])
        for value in [MARK, "answer-example", str(self.root), "example.jsonl", "tool-only"]:
            self.assertNotIn(value, json.dumps([self.v.query(), detail]))
        self.assertNotIn(row["id"], detail["markdown"])
        self.assertIn(SIGNALS["context"], detail["markdown"])

    def test_codex_alternate_events(self):
        self.write(self.a, response("message", role="user", content="# AGENTS.md synthetic"),
                   event("task_started"), event("item_completed", item={
                       "type":"UserMessage", "content":[{"type":"text", "text":MARK}]}),
                   response("custom_tool_call", call_id="x"), event("turn_aborted"))
        row = self.row()
        self.assertEqual((row["turns"], row["calls"], row["pending"]), (1,1,1))
        self.assertEqual(row["flags"], ["aborted", "pending"])
        self.assertEqual(len(self.v.query(MARK)["rows"]), 1)

    def test_claude_tool_results_and_cache(self):
        tool = {"type":"tool_use", "id":"sample"}
        self.write(self.b, message("user", MARK), message("assistant", [tool]),
                   message("assistant", [tool]), message("user", [
                       {"type":"tool_result", "tool_use_id":"sample", "is_error":True,
                        "content":"tool-only"}]),
                   message("assistant", [{"type":"thinking", "thinking":"thinking-only"},
                                         {"type":"text", "text":"reply-example"}],
                           stop_reason="end_turn", usage={"input_tokens":50,
                               "cache_read_input_tokens":100, "cache_creation_input_tokens":70}))
        r = self.row()
        self.assertEqual((r["turns"], r["calls"], r["pending"], r["errors"]), (1,1,0,1))
        self.assertEqual((r["used"],r["limit"],r["state"]), (220,0,"done"))
        self.assertFalse(self.v.query("tool-only")["rows"])
        self.assertFalse(self.v.query("thinking-only")["rows"])
        self.assertTrue(self.v.query("reply-example")["rows"])

    def test_claude_interruption(self):
        self.write(self.b, message("user", "sample"), message("user", "[Request interrupted by user]"))
        row = self.row()
        self.assertEqual((row["state"],row["turns"]), ("aborted",1))

    def test_broken_tail_repairs_on_next_refresh(self):
        path = self.write(self.a, event("task_started"))
        with path.open("ab") as f:
            f.write(b'{"type":"event_msg","payload":{"type":"task_com')
        self.assertIn("partial", self.row()["flags"])
        with path.open("ab") as f:
            f.write(b'plete"}}')
        self.assertEqual(self.row()["state"], "done")
        self.assertFalse(self.row()["flags"])

    def test_snapshot_cache_removed_and_changed_files(self):
        path = self.write(self.a, event("task_started"))
        self.write(self.b, message("user", "test"))
        before = {p: (p.read_bytes(),p.stat().st_mtime_ns) for p in self.root.rglob("*.jsonl")}
        self.v.scan()
        with patch("session_vault.vault.read_jsonl") as reader:
            self.v.scan()
            reader.assert_not_called()
        self.assertEqual(len(self.v.records), 2)
        self.assertEqual(before, {p: (p.read_bytes(),p.stat().st_mtime_ns)
                                  for p in self.root.rglob("*.jsonl")})
        path.unlink()
        self.assertEqual(self.row()["client"], "claude")
        self.assertEqual(len(self.v.records), 1)

    def test_failure_preserves_but_marks_stale(self):
        self.write(self.a, event("task_started"))
        self.assertEqual(self.row()["state"], "running")
        with patch("session_vault.vault.version", side_effect=PermissionError(MARK)):
            row = self.row()
            self.assertEqual(row["state"], "unknown")
            self.assertIn("stale", row["flags"])
            self.assertNotIn(MARK, json.dumps(self.v.query()))
        self.assertEqual(self.row()["state"], "running")

    def test_same_second_legacy_user_and_completion(self):
        self.write(self.a, event("user_message", message=MARK),
                   {**event("task_complete"), "timestamp":NOW})
        r = self.row()
        self.assertEqual((r["turns"], r["state"]), (1, "done"))
        self.assertIn("最近轮次",self.v.detail(r["id"])["markdown"])

    def test_input_not_echoed_in_timeline(self):
        self.write(self.b, message("user", "<div>synthetic</div>"),
                   message("assistant", [{"type":"tool_use", "id":"one"}]),
                   message("user", [{"type":"tool_result", "tool_use_id":"one","is_error":True}]),
                   message("user", "synthetic follow up"),
                   message("assistant", "synthetic result", stop_reason="end_turn"))
        r = self.row()
        self.assertEqual((r["turns"],r["errors"],r["state"]),(2,1,"done"))
        md = self.v.detail(r["id"])["markdown"]
        self.assertIn("调用 1 次 · 错误 1 次", md)
        self.assertNotIn("synthetic", md)

    def test_unsupported_and_missing_sources_are_isolated(self):
        other = self.b / "absent"
        nested = self.b / "project" / "subagents"
        nested.mkdir(parents=True)
        self.write(nested, message("user", MARK))
        self.write(self.a, event("task_started"))
        self.v.roots.append(Source("ag", other, 0))
        self.v.scan()
        self.assertEqual(self.v.query()["counts"], {"codex":1})
        self.assertFalse(self.v.query(MARK)["rows"])
        self.assertFalse(other.exists())

    def test_empty_and_invalid_lines(self):
        path = self.write(self.a)
        self.assertIn("partial", self.row()["flags"])
        path.write_bytes(b'not json\n[]\n{"type":"event_msg","payload":{"type":"error"}}\n')
        row = self.row()
        self.assertIn("partial",row["flags"])
        self.assertIn("error",row["flags"])

    def test_health_clock_and_thresholds(self):
        s = Session.create("codex", "synthetic")
        s.event(NOW, "start")
        s.calls, s.used = 65, 150000
        self.assertEqual(s.summary(NOW+899)["state"], "running")
        self.assertEqual(s.summary(NOW+900)["flags"], ["stalled","large","long"])
        self.assertIn("clock", s.summary(NOW-400)["flags"])
        s.event(NOW+910,"done")
        self.assertEqual(s.summary(NOW+9999)["state"], "done")
