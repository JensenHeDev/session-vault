use crate::{
    ag, local, logs,
    model::*,
    projects, report, snapshot,
    vault::{Source, Vault},
};
use rusqlite::{Connection, params};
use serde_json::{Value as V, json};
use std::{
    fs,
    io::Cursor,
    path::{Path, PathBuf},
    sync::Arc,
};
use tempfile::TempDir;

fn parsed(client: Kind, rows: &[V]) -> Session {
    let data = rows.iter().map(V::to_string).collect::<Vec<_>>().join("\n");
    let mut s = Session::new(client);
    logs::parse(&mut s, Cursor::new(data)).unwrap();
    s.finish(50);
    s
}
fn event(kind: &str, at: i64, extra: V) -> V {
    let mut p = extra;
    p["type"] = kind.into();
    json!({"timestamp":at,"type":"event_msg","payload":p})
}
fn response(kind: &str, extra: V) -> V {
    let mut p = extra;
    p["type"] = kind.into();
    json!({"timestamp":20,"type":"response_item","payload":p})
}
#[test]
fn split_and_clipped_sensitive_lines_never_enter_evidence() {
    let label = ["pass", "word"].concat();
    let begin = ["-----BEGIN ", "PRIVATE", " KEY-----"].concat();
    let end = ["-----END ", "PRIVATE", " KEY-----"].concat();
    for newline in ["\n", "\r", "\r\n", "\u{2028}"] {
        let text = [
            "allowed",
            &format!("{label}:"),
            "omit-a",
            &begin,
            "omit-b",
            &end,
            "tail",
        ]
        .join(newline);
        assert_eq!(clean(&text), "allowed\ntail");
        let s = parsed(
            "codex",
            &[event("user_message", 12, json!({"message":text}))],
        );
        assert!(!s.matches(&["omit"], ""));
        assert_eq!(s.latest, "allowed\ntail");
        assert_eq!(clean(&format!("omit\n{end}\nkept")), "kept")
    }
}
#[test]
fn search_compresses_after_prefix_and_suffix_budget() {
    let mut s = Session::new("claude");
    s.text(
        None,
        &format!(
            "Straße{}gapped{}tail",
            "a".repeat(530000),
            "b".repeat(2 << 20)
        ),
        true,
    );
    s.finish(10);
    assert!(s.limited && s.matches(&["strasse", "tail"], ""));
    assert!(!s.matches(&["gapped"], ""));
    assert_eq!(s.index_bytes().len(), 2 << 20);
    assert!(s.stale().index_bytes().is_empty());
}
#[test]
fn read_limit_and_bad_tail_do_not_hide_valid_records() {
    let mut items = vec![];
    logs::lines(Cursor::new(b"{}\n123456789\n{}\nbad"), 5, |v| {
        items.push(v.is_some())
    })
    .unwrap();
    assert_eq!(items, [true, false, true, false]);
    let mut s = Session::new("codex");
    logs::parse(
        &mut s,
        Cursor::new(format!(
            "{}\n{{",
            event("user_message", 20, json!({"message":"first"}))
        )),
    )
    .unwrap();
    assert!(s.partial);
    assert_eq!(s.turns, 1);
}
#[test]
fn codex_turns_compactions_and_millisecond_clock() {
    let rows = [
        event("turn_started", 10, json!({})),
        event("user_message", 11, json!({"message":"hello"})),
        response("message", json!({"role":"user","content":"hello"})),
        event(
            "token_count",
            21,
            json!({"info":{"last_token_usage":{"total_tokens":900},"model_context_window":1000}}),
        ),
        event("context_compacted", 22, json!({})),
        json!({"type":"compacted","timestamp":23}),
        event("task_complete", 24, json!({})),
        event("user_message", 24, json!({"message":"hello"})),
    ];
    let s = parsed("codex", &rows);
    assert_eq!(
        (s.turns, s.compactions, s.used, s.state),
        (2, 1, 0, "running")
    );
    assert_eq!(stamp(&json!(1700000000123u64)), 1700000000);
    assert_eq!(stamp(&json!("2024-01-01T00:00:00Z")), 1704067200);
}
#[test]
fn claude_tools_wait_and_resume_with_cached_usage() {
    let mut rows = vec![
        json!({"type":"assistant","timestamp":25,"message":{"content":[
        {"type":"tool_use","name":"AskUserQuestion","id":"a","input":{"questions":[{"question":"Which?"}]}},
        {"type":"tool_use","name":"AskUserQuestion","id":"a"}],
        "usage":{"input_tokens":11,"cache_creation_input_tokens":5,"cache_read_input_tokens":3}}}),
    ];
    let s = parsed("claude", &rows);
    assert_eq!((s.state, s.used, s.pending, s.calls), ("waiting", 19, 1, 1));
    rows.push(json!({"type":"user","timestamp":26,"message":{"content":[{"type":"tool_result","tool_use_id":"a"}]}}));
    let s = parsed("claude", &rows);
    assert_eq!((s.state, s.pending), ("running", 0));
}
#[test]
fn edits_require_success_and_late_receipts_preserve_terminal_state() {
    for (status, count) in [("failed", 0), ("cancelled", 0), ("completed", 1)] {
        let s = parsed(
            "codex",
            &[
                response(
                    "function_call",
                    json!({"name":"apply_edits","call_id":"c","arguments":{"edits":[{"path":"src/test.rs"}]}}),
                ),
                event("task_complete", 20, json!({})),
                response(
                    "function_call_output",
                    json!({"status":status,"call_id":"c"}),
                ),
            ],
        );
        assert_eq!(s.files.len(), count);
        assert_eq!(s.pending, 0);
        assert_eq!(
            s.state,
            if status == "cancelled" {
                "aborted"
            } else {
                "done"
            }
        )
    }
}
#[test]
fn wrapper_extracts_only_literals() {
    let s = parsed(
        "codex",
        &[
            response(
                "function_call",
                json!({"name":"functions.exec","call_id":"c",
        "arguments":"tools.exec_command({cmd:'echo test'});tools.apply_edits({path:'app.rs'})"}),
            ),
            response(
                "function_call_output",
                json!({"call_id":"c","output":"Exit code: 0"}),
            ),
        ],
    );
    assert!(s.files.contains_key("app.rs") && s.trail.iter().any(|t| t.2 == "echo test"));
}
#[test]
fn share_is_closed_vocabulary_and_events_are_bounded() {
    let mut s = Session::new("codex");
    s.topics = vec!["private-marker", "代码审查"];
    s.cwd = "private-marker".into();
    for t in 1..=800 {
        s.event(t, "user");
        s.note(t, "user", "private-marker")
    }
    assert_eq!((s.events.len(), s.trail.len(), s.turns), (500, 240, 800));
    let out = report::share(s.summary(810), s.events.iter().copied());
    assert!(!out.to_string().contains("private-marker"));
    assert_eq!(out["timeline"].as_array().unwrap().len(), 8);
    assert!(out["row"].get("id").is_none());
}
#[test]
fn health_signals_and_deliberate_stop() {
    let mut s = Session::new("codex");
    s.event(10, "start");
    s.limit = 100;
    s.used = 80;
    assert_eq!(s.summary(909)["flags"], json!(["context"]));
    assert_eq!(s.summary(910)["state"], "stalled");
    s.text(Some(911), "请立即刹车", true);
    s.event(911, "done");
    assert_eq!(s.summary(912)["state"], "aborted");
    assert_eq!(s.summary(1)["state"], "unknown")
}
#[test]
fn relay_requires_the_same_client_project_and_scope() {
    let mut records = projects::Records::new();
    for (key, client, path, scope) in [
        ("a", "codex", "C:/app", "1"),
        ("b", "claude", "C:/app", "1"),
        ("c", "codex", "C:/app", "2"),
        ("d", "codex", "C:/other", "1"),
        ("e", "codex", "c:/APP", "1"),
    ] {
        let mut s = Session::new(client);
        s.key = key.into();
        s.relay = "group".into();
        s.cwd = path.into();
        s.source_id = scope.into();
        records.insert(s.key.clone(), Arc::new(s));
    }
    let g = projects::organize(&records, &Default::default());
    assert_eq!(g.chains["a"], ["a", "e"]);
    assert_eq!(g.chains.len(), 4);
    assert_eq!(projects::identity("C:/a/../b").0, "")
}
fn fixture(client: Kind) -> (TempDir, PathBuf, Vault) {
    let dir = tempfile::tempdir().unwrap();
    let root = dir.path().join("client/sessions");
    fs::create_dir_all(&root).unwrap();
    let v = Vault::new(
        vec![Source {
            client,
            root: root.clone(),
            depth: 0,
        }],
        false,
    );
    v.state.lock().unwrap().home = dir.path().join("state");
    (dir, root, v)
}
#[test]
fn parallel_scan_reuses_identical_snapshots_and_removes_deleted_files() {
    let (_d, root, v) = fixture("codex");
    for i in 0..20 {
        fs::write(
            root.join(format!("{i}.jsonl")),
            event("user_message", 10, json!({"message":"match"})).to_string(),
        )
        .unwrap()
    }
    v.scan();
    let first = v.current();
    assert_eq!(first.records.len(), 20);
    fs::remove_file(root.join("3.jsonl")).unwrap();
    v.scan();
    let next = v.current();
    assert_eq!(next.records.len(), 19);
    assert!(
        next.records
            .iter()
            .all(|(k, s)| Arc::ptr_eq(s, &first.records[k]))
    );
    assert_eq!(
        v.query("match", false, true)["rows"]
            .as_array()
            .unwrap()
            .len(),
        19
    );
}
#[test]
fn changed_sources_drop_private_content_and_retry() {
    let (dir, root, v) = fixture("codex");
    let path = root.join("example.jsonl");
    fs::write(
        &path,
        event("user_message", 10, json!({"message":"visible"})).to_string(),
    )
    .unwrap();
    v.scan();
    let first = v.current();
    let key = first.records.keys().next().unwrap();
    let twin = dir.path().join("twin");
    fs::hard_link(&path, &twin).unwrap();
    v.scan();
    assert!(v.current().records[key].stale);
    assert!(!v.detail(key, true).unwrap().to_string().contains("visible"));
    assert_eq!(v.query("visible", false, true)["rows"], json!([]));
    fs::remove_file(twin).unwrap();
    v.scan();
    assert!(!v.current().records[key].stale)
}
#[test]
fn review_marker_is_empty_versioned_and_isolated() {
    let (dir, root, v) = fixture("codex");
    let path = root.join("example.jsonl");
    fs::write(&path, event("error", 20, json!({})).to_string()).unwrap();
    v.scan();
    let q = v.query("", false, true);
    let r = &q["rows"][0];
    let key = string(&r["id"]);
    let id = string(&r["incident"]);
    assert!(v.review(key, id, true).unwrap());
    assert!(v.detail(key, true).unwrap()["row"]["ignored"] == true);
    assert_eq!(
        fs::metadata(dir.path().join(format!("state/reviewed/{id}.ack")))
            .unwrap()
            .len(),
        0
    );
    fs::write(
        &path,
        event("error", 20, json!({"message":"different"})).to_string(),
    )
    .unwrap();
    v.scan();
    assert!(!v.review(key, id, false).unwrap());
    assert_eq!(v.detail(key, true).unwrap()["row"]["ignored"], false);
    let mut st = v.state.lock().unwrap();
    st.home = root.join("invalid");
    assert!(st.save("text", false).is_err());
    assert!(!st.home.exists())
}
#[test]
fn unsafe_directories_and_nonempty_markers_are_rejected() {
    assert!(local::directory(Path::new("relative")).is_err());
    let (_dir, _root, v) = fixture("codex");
    let mut st = v.state.lock().unwrap();
    let id = "0".repeat(20);
    let p = st
        .folder("reviewed", true)
        .unwrap()
        .join(format!("{id}.ack"));
    fs::write(&p, "foreign").unwrap();
    assert!(st.review(&id, false).is_err());
    assert!(p.exists());
    st.reload();
    assert!(st.unavailable)
}
fn wal(path: &Path) -> Connection {
    let db = Connection::open(path).unwrap();
    db.execute_batch("PRAGMA journal_mode=WAL;PRAGMA wal_autocheckpoint=0;
        CREATE TABLE steps(idx INTEGER PRIMARY KEY,step_type,status,error_details,metadata,step_payload);").unwrap();
    let payload: Vec<u8> = vec![154, 1, 5, 18, 3, 97, 98, 99];
    db.execute(
        "INSERT INTO steps VALUES(1,14,3,NULL,?,?)",
        params![vec![10u8, 2, 8, 35], payload],
    )
    .unwrap();
    db
}
#[test]
fn live_wal_is_read_only_and_uncommitted_rows_are_invisible() {
    let (_dir, root, v) = fixture("ag");
    let path = root.join("live.db");
    let writer = wal(&path);
    writer
        .execute_batch("BEGIN IMMEDIATE;INSERT INTO steps VALUES(2,132,3,NULL,NULL,NULL);")
        .unwrap();
    let before = snapshot::version(&path).unwrap();
    v.scan();
    let q = v.query("abc", false, true);
    assert_eq!(q["rows"][0]["turns"], 1);
    assert_eq!(q["rows"][0]["calls"], 0);
    assert_eq!(before, snapshot::version(&path).unwrap());
    let db = snapshot::database(&path, &before).unwrap();
    assert!(db.execute_batch("DELETE FROM steps").is_err());
    writer.execute_batch("ROLLBACK").unwrap();
    drop(writer);
    v.scan();
    assert_eq!(v.current().records.len(), 1)
}
#[test]
fn torn_wal_and_active_journal_are_rejected() {
    let (_dir, root, _v) = fixture("ag");
    let path = root.join("live.db");
    let _writer = wal(&path);
    let copy = root.join("copy.db");
    fs::copy(&path, &copy).unwrap();
    let mut data = fs::read(snapshot::side(&path, "-wal")).unwrap();
    data[60] ^= 1;
    fs::write(snapshot::side(&copy, "-wal"), data).unwrap();
    assert!(snapshot::database(&copy, &snapshot::version(&copy).unwrap()).is_err());
    fs::write(snapshot::side(&copy, "-journal"), [1]).unwrap();
    assert!(snapshot::database(&copy, &snapshot::version(&copy).unwrap()).is_err());
}
#[test]
fn unknown_ag_payload_does_not_expose_other_fields() {
    let db = Connection::open_in_memory().unwrap();
    db.execute_batch(
        "CREATE TABLE steps(idx,step_type,status,error_details,metadata,step_payload);
        INSERT INTO steps VALUES(1,15,3,NULL,X'0A020819',X'A201051A03616263');
        INSERT INTO steps VALUES(2,15,3,NULL,NULL,X'FFFF');",
    )
    .unwrap();
    let mut s = Session::new("ag");
    ag::parse(&mut s, &db).unwrap();
    s.finish(0);
    assert!(s.partial && s.answer.is_empty() && !s.matches(&["abc"], ""))
}
