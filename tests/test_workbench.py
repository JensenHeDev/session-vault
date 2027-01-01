"""All data is synthetic. External sources live outside the application directory."""
from http.client import HTTPConnection
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
import tempfile
from threading import Thread
import time
import unittest
from unittest.mock import patch

from session_vault.__main__ import Server
from session_vault.local import LocalState, directory
from session_vault.model import Session
from session_vault.projects import organize
from session_vault.vault import Source, Vault
from tests.test_db import blob, integer, snapshot
from tests.test_logs import event, response, message

AT = int(time.time()) - 3600


class Workbench(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name)
        self.src = self.tmp / "client" / "sessions"
        self.src.mkdir(parents=True)
        self.home = self.tmp / "home"
        self.roots = [Source("codex", self.src, 0)]
        self.v = Vault(self.roots, state_home=self.home)

    def write(self, *rows, name="session", client="codex", start=AT):
        self.roots[0] = Source(client, self.src, 0)
        path = self.src / (name + ".jsonl")
        path.write_text("".join(json.dumps(dict(timestamp=start+i, **row)) + "\n"
                                for i, row in enumerate(rows)), encoding="utf-8")
        self.v.scan()
        return self.v.query(local=True)["rows"][0]

    def test_two_independent_projections_and_name_lookup(self):
        marker = "local-synthetic-only"
        title = marker + " title"
        (self.src.parent / "session_index.jsonl").write_text(json.dumps(
            dict(id="origin", thread_name=title)) + "\n", encoding="utf-8")
        r = self.write(dict(type="session_meta", payload=dict(id="origin", cwd="C:/Demo/" + marker)),
                       event("task_started"), event("user_message", message=marker + " request"),
                       response("reasoning", content="excluded-reasoning"),
                       response("function_call", name="exec_command", call_id="1",
                                arguments=json.dumps({"cmd": "echo " + marker})),
                       response("function_call_output", call_id="1", output="Exit code: 1\n" + marker),
                       response("custom_tool_call", name="apply_patch", call_id="2",
                                input="*** Begin Patch\n*** Update File: demo.py\n*** End Patch"),
                       response("custom_tool_call_output", call_id="2", output="OK"),
                       response("message", role="assistant", content=marker + " reply"),
                       event("task_complete"))
        self.assertEqual((r["title"], r["project"], r["state"]), (title, marker, "done"))
        self.assertTrue(self.v.query("title demo.py", local=True)["rows"])
        local = self.v.detail(r["id"], local=True)
        share = self.v.detail(r["id"])
        self.assertIn("echo " + marker, local["markdown"])
        self.assertIn("Exit code: 1", local["markdown"])
        self.assertIn("demo.py", local["handoff"])
        self.assertIn("本地时间", local["markdown"])
        self.assertNotIn("excluded-reasoning", json.dumps(local))
        for forbidden in (marker, "demo.py", "echo ", r["id"], "Exit code"):
            self.assertNotIn(forbidden, json.dumps(share))
        self.assertEqual(len(share["masks"]), 5)
        self.assertNotIn("发起工具调用", share["markdown"])

    def test_private_fields_scrubbed_even_locally_or_on_stale_data(self):
        probe = "synthetic-probe"
        sensitive = "pass" + "word=" + probe
        r = self.write(event("user_message", message="Visible Case\n" + sensitive),
                       response("function_call", name="exec_command", call_id="t",
                                arguments=json.dumps(dict(cmd=sensitive))),
                       event("error", message=sensitive))
        local = self.v.detail(r["id"], local=True)
        self.assertIn("Visible Case", local["markdown"])
        self.assertNotIn(probe, json.dumps(local))
        with patch("session_vault.vault.version", side_effect=PermissionError()):
            self.v.scan()
            self.assertNotIn("Visible Case", json.dumps(self.v.detail(r["id"], local=True)))
            self.assertFalse(self.v.query("Visible", local=True)["rows"])

    def test_codex_exec_wrapper_and_structured_events(self):
        r = self.write(event("task_started"),
                       response("custom_tool_call", name="exec", call_id="t",
                                input='await tools.exec_command({cmd:"python -m unittest"})'),
                       event("item_completed", item=dict(type="CommandExecution",
                             command=["git", "status"], exit_code=1, aggregated_output="synthetic-failure")),
                       event("item_completed", item=dict(type="FileChange", status="completed",
                                                         changes={"test.py": {}})),
                       event("item_completed", item=dict(type="FileChange", status="failed",
                                                         changes={"failed.py": {}})),
                       response("custom_tool_call_output", call_id="t", output="done"),
                       event("task_complete"))
        d = self.v.detail(r["id"], local=True)
        self.assertEqual(d["files"], ["test.py"])
        for value in ("python -m unittest", "git status", "synthetic-failure"):
            self.assertIn(value, d["markdown"])
        self.assertFalse(r["attention"])

    def test_lifecycle_and_long_health(self):
        for kind, state, attention in [
            ("error", "error", True), ("turn_aborted", "aborted", False),
            ("approval_request", "waiting", True), ("task_complete", "done", False),
            ("task_started", "stalled", True)]:
            row = self.write(event("task_started"), event(kind))
            self.assertEqual((row["state"], row["attention"]), (state, attention))
        row = self.write(event("task_started"), event("error", message="Cancelled by user"))
        self.assertEqual(row["state"], "aborted")
        row = self.write(event("task_started"), event("approval_request"),
                         event("approval_response"), event("task_complete"))
        self.assertEqual(row["state"], "done")
        row = self.write(event("task_started"), event("context_compacted"),
                         *[response("function_call", call_id=str(i)) for i in range(90)],
                         event("token_count", info=dict(model_context_window=1000,
                                                        last_token_usage=dict(input_tokens=890))),
                         event("task_complete"))
        self.assertEqual(row["compactions"], 1)
        self.assertFalse(row["attention"])
        self.assertEqual(row["flags"], ["context", "compact"])

    def test_user_waits_and_failed_tools_are_not_client_crashes(self):
        r = self.write(event("task_started"),
                       response("function_call",name="request_user_input_async",call_id="q"),
                       response("function_call_output",call_id="q",output="queued"))
        self.assertEqual(r["state"], "waiting")
        r = self.write(event("task_started"), event("approval_request"),
                       response("message",role="user",content="yes"))
        self.assertEqual(r["state"], "stalled")
        r = self.write(response("message",role="assistant",phase="final_answer",
                                content="请确认选项，我再开始。"))
        self.assertEqual(r["state"], "waiting")
        r = self.write(response("message",role="assistant",phase="final_answer",
                                content="是否还需要示例？"))
        self.assertEqual(r["state"], "done")
        r = self.write(event("task_started"),
                       event("item_completed", item={"type":"CommandExecution","exit_code":1}))
        self.assertEqual((r["state"],r["errors"]),("stalled",1))
        r = self.write(event("task_started"),event("turn_aborted", reason="crash"))
        self.assertEqual(r["state"],"error")
        r = self.write(event("user_message", message="准备交接。"),event("task_complete"))
        self.assertEqual((r["state"],r["attention"]),("aborted",False))
        r = self.write(event("context_compacted"), {"type":"compacted","payload":{}})
        self.assertEqual(r["compactions"],1)

    def test_claude_question_result_abort_and_terminal_error(self):
        question = message("assistant", [dict(type="tool_use", name="AskUserQuestion", id="q",
                            input={"questions": [{"question": "Synthetic question?"}]})])
        request = dict(message("user", "first"), cwd="C:/Demo/A")
        rows = [request, question]
        row = self.write(*rows, client="claude")
        self.assertEqual(row["state"], "waiting")
        self.assertIn("Synthetic question?",self.v.detail(row["id"],local=True)["markdown"])
        rows.append(message("user", [dict(type="tool_result", tool_use_id="q", content="ok")]))
        row = self.write(*rows, client="claude")
        self.assertEqual((row["state"], row["pending"]), ("stalled", 0))
        row = self.write(*rows, message("user", "[Request interrupted by user]"),
                         {"type":"system","subtype":"turn_duration"}, client="claude")
        self.assertEqual(row["state"], "aborted")
        row = self.write(*rows, {"type":"system","subtype":"api_error","error":{"message":"fixture"}},
                         {"type":"system","subtype":"turn_duration"}, client="claude")
        self.assertEqual(row["state"], "error")
        self.assertIn("fixture",self.v.detail(row["id"],local=True)["markdown"])

    def test_review_persists_only_marker_and_new_incident_returns(self):
        r = self.write(event("error", message="fixture"))
        before = snapshot(self.src)
        self.assertFalse(self.v.review(r["id"], "../outside", True))
        self.assertTrue(self.v.review(r["id"], r["incident"], True))
        markers = list(self.home.rglob("*.ack"))
        self.assertEqual([p.stat().st_size for p in markers], [0])
        other = Vault(self.roots, state_home=self.home)
        other.scan()
        seen = other.query(local=True)["rows"][0]
        self.assertTrue(seen["ignored"])
        self.assertFalse(seen["attention"])
        self.assertTrue(self.v.review(r["id"], r["incident"], False))
        self.assertFalse(markers[0].exists())
        self.assertTrue(self.v.review(r["id"], r["incident"], True))
        self.assertEqual(before,snapshot(self.src))
        updated = self.write(event("error",message="new"),start=AT+100)
        self.assertTrue(updated["attention"])
        self.assertFalse(updated["ignored"])
        self.assertFalse(self.v.review(r["id"], r["incident"], True))

    def test_no_state_or_exports_under_client_home(self):
        state = LocalState(self.roots, self.src / "bad")
        with self.assertRaises(ValueError):
            state.save("fixture", False)
        with self.assertRaises(ValueError):
            state.review("f"*20, True)
        self.assertEqual(list(self.src.iterdir()), [])
        for path in ("../other", "https://example.invalid", "//invalid/share", str(Path(__file__))):
            with self.assertRaises((ValueError, OSError)):
                directory(path)
        self.assertEqual(directory(str(self.tmp)), self.tmp)

    def test_relay_scope_sort_and_parallel_work(self):
        def make(key, cwd, start, relay="", parent="", request="first"):
            s = Session.create("codex", key)
            s.origin, s.relay, s.parent, s.cwd = key, relay, parent, cwd
            s.first = request
            s.started, s.last = start, start + 50
            return s
        a = make("a", "C:/One/App", 1, "link")
        b = make("b", "c:/one/app", 90, "link")
        c = make("c", "D:/Two/App", 170, "link")
        d = make("d", "C:/One/App", 180, parent="b")
        e = make("e", "C:/One/App", 400)
        f = make("f", "C:/One/App", 520, request="自动接力，请读取 HANDOFF.md")
        g = make("g", "C:/One/App", 530, request="自动接力，请读取 HANDOFF.md")
        h = make("h", "", 610, "link")
        info, chains = organize({s.key:s for s in [b,a,c,d,e,f,g,h]}, {})
        self.assertEqual(chains[a.key], [a.key,b.key,d.key])
        self.assertEqual(chains[e.key], [e.key,f.key])
        self.assertEqual(info[f.key]["basis"], "交接提示推断")
        self.assertNotEqual(info[c.key]["projectId"], info[b.key]["projectId"])
        self.assertEqual(info[g.key]["chainSize"], 1)
        self.assertEqual(info[h.key]["chainSize"], 1)

    def test_ag_metadata_workspace_and_tool(self):
        self.roots[0] = Source("ag",self.src,0)
        path = self.src / "fixture.db"
        db = sqlite3.connect(path)
        db.execute("CREATE TABLE trajectory_metadata_blob (data BLOB)")
        db.execute("INSERT INTO trajectory_metadata_blob VALUES (?)",(blob(7,b"file:///C:/Demo/My%20Project"),))
        db.execute("CREATE TABLE steps (idx INTEGER, step_type INTEGER, status INTEGER, error_details BLOB, metadata BLOB, step_payload BLOB)")
        meta = blob(1, integer(8)+integer(AT))
        params = json.dumps({"CommandLine":"python -V"}).encode()
        tool = blob(4,blob(2,b"run_command")+blob(3,params))
        db.execute("INSERT INTO steps VALUES(1,132,3,NULL,?,NULL)",(meta+tool,))
        db.execute("INSERT INTO steps VALUES(2,132,6,?, ?,NULL)",(b"cancelled",meta))
        db.commit()
        db.close()
        before = snapshot(self.src)
        self.v.scan()
        row = self.v.query(local=True)["rows"][0]
        self.assertEqual((row["project"],row["state"]), ("My Project","aborted"))
        self.assertIn("python -V",self.v.detail(row["id"],local=True)["markdown"])
        self.assertEqual(before,snapshot(self.src))

    def test_http_private_window_and_fixed_export_destination(self):
        r = self.write(dict(type="session_meta",payload={"cwd":"C:/Synthetic/Workspace"}),
                       event("user_message",message="synthetic-local-only"),event("task_complete"))
        before = snapshot(self.src)
        server = Server(0,self.v,private=True)
        self.addCleanup(server.server_close)
        Thread(target=server.serve_forever,daemon=True).start()
        self.addCleanup(server.shutdown)

        def post(path,body,access=True,origin=True):
            c = HTTPConnection(server.host,timeout=3)
            headers = {"X-Session-Vault":"1","Content-Type":"application/json"}
            if access:
                headers["X-Vault-Access"] = server.access
            if origin:
                headers["Origin"] = "http://" + server.host
            try:
                c.request("POST","/api/"+path,json.dumps(body),headers)
                response = c.getresponse()
                response.read()
                return response.status
            finally:
                c.close()

        body = {"id":r["id"]}
        self.assertEqual(post("detail",body,access=False),403)
        self.assertEqual(post("folder",body,origin=False),403)
        with patch("session_vault.vault.reveal") as open_dir:
            self.assertEqual(post("folder",dict(body,path="not-allowed")),404)
            self.assertEqual(post("folder",body),200)
            open_dir.assert_called_once_with("C:/Synthetic/Workspace")
        self.assertEqual(post("save",dict(body,mode="share",last=0)),409)
        for mode in ("local","share"):
            md = self.v.detail(r["id"], local=mode == "local")["markdown"]
            preview = sha256(md.encode()).hexdigest()
            self.assertEqual(post("save",dict(body,mode=mode,last=r["last"])),409)
            self.assertEqual(post("save",dict(body,mode=mode,last=r["last"],preview=preview)),200)
            file = next((self.home/"exports").glob(mode+"-*.md"))
            self.assertEqual(file.read_bytes(), md.encode())
            self.assertEqual("synthetic-local-only" in file.read_text(encoding="utf-8"),mode=="local")
        self.assertEqual(before,snapshot(self.src))
        md = self.v.detail(r["id"], local=True)["markdown"]
        self.write(dict(type="session_meta",payload={"cwd":"C:/Synthetic/Workspace"}),
                   event("user_message",message="updated"),event("task_complete"))
        self.assertEqual(post("save",dict(body,mode="local",last=r["last"],
                                          preview=sha256(md.encode()).hexdigest())),409)
        self.assertEqual(len(list((self.home/"exports").iterdir())),2)
