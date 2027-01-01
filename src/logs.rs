use crate::{evidence::*, model::*};
use serde_json::Value as V;
use std::{
    collections::HashSet,
    hash::{DefaultHasher, Hash, Hasher},
    io::{self, BufRead, Read},
};

fn hash(text: &str) -> u64 {
    let mut h = DefaultHasher::new();
    text.hash(&mut h);
    h.finish()
}
fn workspace(v: &V) -> String {
    let path = string(v);
    if path.contains(['\0', '\r', '\n']) || clean(path) != path {
        String::new()
    } else {
        path.into()
    }
}
fn parts(v: &V) -> impl Iterator<Item = &V> {
    v.as_array().into_iter().flatten().filter(|p| p.is_object())
}
fn texts(v: &V) -> impl Iterator<Item = &str> {
    v.as_str().into_iter().chain(
        parts(v)
            .filter(|p| matches!(string(&p["type"]), "text" | "input_text" | "output_text"))
            .filter_map(|p| p["text"].as_str()),
    )
}
fn joined(v: &V) -> String {
    texts(v).collect::<Vec<_>>().join("\n")
}
fn update(old: &mut u64, n: u64) {
    if n > 0 {
        *old = n
    }
}
fn title(s: &mut Session, t: &V) {
    let name = clean(string(t));
    if !name.is_empty() {
        s.title = head(&name, 200).into()
    }
}

#[derive(Default)]
struct Parser {
    tools: Tools,
    started: usize,
    requests: usize,
    awaiting: bool,
    lanes: u8,
    recent: [Option<u64>; 2],
    compact: Kind,
    seen: HashSet<String>,
}
impl Parser {
    fn text(&mut self, s: &mut Session, at: i64, text: &str, user: bool) {
        let h = Some(hash(text));
        if !text.trim().is_empty() && self.recent[user as usize] != h {
            s.text(Some(at), text, user);
            self.recent[user as usize] = h
        }
    }
    fn request<'a>(
        &mut self,
        s: &mut Session,
        at: i64,
        items: impl Iterator<Item = &'a str>,
        lane: u8,
    ) {
        let valid = items
            .filter(|t| {
                let t = t.trim_start();
                !t.is_empty()
                    && ![
                        "# AGENTS.md",
                        "<environment_context>",
                        "<turn_aborted>",
                        "<permissions ",
                        "<user_instructions>",
                        "<skill>",
                        "<system-reminder>",
                    ]
                    .iter()
                    .any(|p| t.starts_with(p))
            })
            .collect::<Vec<_>>()
            .join("\n");
        if valid.is_empty() {
            return;
        }
        if self.lanes == 0 || self.lanes & lane != 0 || self.recent[1] != Some(hash(&valid)) {
            self.requests += 1;
            self.lanes = 0;
            self.recent = [None; 2];
            self.tools.answered(s);
            if !self.awaiting || matches!(s.state, "done" | "aborted" | "error") {
                s.event(at, "user")
            }
            self.awaiting = false;
        }
        self.lanes |= lane;
        self.text(s, at, &valid, true);
    }
    fn compact(&mut self, s: &mut Session, at: i64, source: Kind) {
        if !self.compact.is_empty()
            && self.compact != source
            && s.events
                .back()
                .is_some_and(|(t, k)| *k == "compact" && t.abs_diff(at) <= 5)
        {
            self.compact = "";
            return;
        }
        self.compact = source;
        s.event(at, "compact")
    }
    fn completed(&mut self, s: &mut Session, at: i64, item: &V) {
        let k = string(&item["type"]);
        let status = string(&item["status"]);
        match k {
            "UserMessage" | "userMessage" | "user_message" => {
                self.request(s, at, texts(&item["content"]), 2)
            }
            "AgentMessage" | "agentMessage" | "agent_message" => {
                self.text(s, at, &joined(first(item, &["content", "text"])), false);
                if item["phase"] == "final_answer" {
                    s.event(at, "done")
                }
            }
            "CommandExecution" | "commandExecution" | "command_execution" => {
                let mut cmd = &item["command"];
                if let Some(a) = cmd.as_array().filter(|a| {
                    a.len() > 2
                        && matches!(string(&a[a.len() - 2]), "-Command" | "-c" | "/c" | "-lc")
                }) {
                    cmd = &a[a.len() - 1]
                }
                let cmd = clean(&command(cmd));
                if !s
                    .trail
                    .iter()
                    .rev()
                    .take(8)
                    .any(|(_, k, t)| *k == "command" && *t == cmd)
                {
                    s.note(at, "command", &cmd)
                }
            }
            _ => (),
        }
        let code = item
            .get("exit_code")
            .unwrap_or(&item["exitCode"])
            .as_i64()
            .unwrap_or(0);
        if cancel(status) {
            s.event(at, "aborted")
        } else if code != 0 || matches!(status, "failed" | "Failed") {
            s.event(at, "failed");
            let mut text = clean(string(first(
                item,
                &["error", "stderr", "aggregated_output"],
            )));
            if text.is_empty() {
                text = if code != 0 {
                    format!("执行失败，退出码 {code}")
                } else {
                    "执行失败".into()
                }
            }
            s.note(at, "failed", &text)
        } else if matches!(k, "FileChange" | "fileChange" | "file_change")
            && matches!(status, "completed" | "Completed" | "success")
        {
            let changes = &item["changes"];
            if let Some(o) = changes.as_object() {
                self.tools.files(s, at, o.keys().cloned())
            } else {
                self.tools
                    .files(s, at, parts(changes).map(|c| string(&c["path"]).into()))
            }
        }
    }
    fn codex(&mut self, s: &mut Session, at: i64, row: &V) {
        let p = &row["payload"];
        let k = string(&p["type"]);
        match string(&row["type"]) {
            "session_meta" => {
                s.cwd = workspace(&p["cwd"]);
                s.origin = clean(string(first(p, &["id", "session_id"])));
                s.title.clear();
                title(s, first(p, &["title", "thread_name"]));
                s.relay = clean(string(first(p, &["relay_id", "chain_id"])));
                s.parent = clean(string(first(
                    p,
                    &["previous_thread_id", "parent_session_id"],
                )));
                update(&mut s.limit, number(&p["context_window"]));
            }
            "turn_context" if s.cwd.is_empty() => s.cwd = workspace(&p["cwd"]),
            "compacted" => self.compact(s, at, "compacted"),
            "event_msg" => match k {
                "task_started" | "turn_started" => {
                    self.tools.answered(s);
                    self.started += 1;
                    self.awaiting = true;
                    self.lanes = 0;
                    self.recent = [None; 2];
                    s.event(at, "start");
                    update(&mut s.limit, number(&p["model_context_window"]))
                }
                "user_message" => self.request(s, at, p["message"].as_str().into_iter(), 1),
                "agent_message" => {
                    self.text(s, at, string(&p["message"]), false);
                    if p["phase"] == "final_answer" {
                        s.event(at, "done")
                    }
                }
                "request_user_input"
                | "approval_request"
                | "exec_approval_request"
                | "apply_patch_approval_request"
                | "elicitation_request" => {
                    self.tools.waiting = true;
                    s.event(at, "waiting");
                    s.note(
                        at,
                        "question",
                        &clean(string(first(p, &["question", "reason"]))),
                    )
                }
                "user_input_response"
                | "approval_response"
                | "exec_approval_response"
                | "apply_patch_approval_response"
                | "elicitation_response" => {
                    self.tools.answered(s);
                    s.event(
                        at,
                        if matches!(string(&p["decision"]), "abort" | "cancel" | "cancelled") {
                            "aborted"
                        } else {
                            "result"
                        },
                    )
                }
                "thread_name_updated" => title(s, &p["thread_name"]),
                "item_completed" => self.completed(s, at, &p["item"]),
                "task_complete" | "turn_complete" => {
                    self.text(s, at, string(&p["last_agent_message"]), false);
                    if !matches!(s.state, "error" | "aborted")
                        || (s.state == "error" && truth(&p["last_agent_message"]))
                    {
                        s.event(at, "done")
                    }
                }
                "turn_aborted" | "task_aborted" => {
                    if matches!(
                        string(&p["reason"]),
                        "error" | "failed" | "crash" | "internal_error"
                    ) {
                        problem(s, at, first(p, &["message", "error"]))
                    } else {
                        s.event(at, "aborted")
                    }
                }
                "error" | "stream_error" => problem(s, at, first(p, &["message", "error"])),
                "context_compacted" => self.compact(s, at, "context_compacted"),
                "token_count" => {
                    let info = &p["info"];
                    let usage = &info["last_token_usage"];
                    update(&mut s.used, number(&usage["input_tokens"]));
                    update(&mut s.used, number(&usage["total_tokens"]));
                    update(&mut s.limit, number(&info["model_context_window"]));
                }
                _ => (),
            },
            "response_item" => match k {
                "function_call" | "custom_tool_call" | "local_shell_call" => self.tools.call(
                    s,
                    at,
                    string(&p["call_id"]),
                    if truth(&p["name"]) {
                        string(&p["name"])
                    } else {
                        k
                    },
                    first(p, &["arguments", "input", "action"]),
                ),
                "function_call_output" | "custom_tool_call_output" => {
                    let status = string(&p["status"]);
                    self.tools.result(
                        s,
                        at,
                        string(&p["call_id"]),
                        &p["output"],
                        matches!(status, "failed" | "error"),
                        cancel(status),
                    )
                }
                "message" if p["role"] == "user" => self.request(s, at, texts(&p["content"]), 4),
                "message" if p["role"] == "assistant" => {
                    let value = joined(&p["content"]);
                    let duplicate = self.recent[0] == Some(hash(&value));
                    self.text(s, at, &value, false);
                    if !duplicate || s.state != "done" {
                        s.event(at, "reply")
                    }
                    if p["phase"] == "final_answer" {
                        s.event(at, "done")
                    }
                }
                _ => (),
            },
            _ => (),
        }
    }
    fn claude(&mut self, s: &mut Session, at: i64, row: &V) {
        let msg = &row["message"];
        let content = &msg["content"];
        if s.cwd.is_empty() {
            s.cwd = workspace(&row["cwd"])
        }
        if s.origin.is_empty() {
            s.origin = clean(string(&row["sessionId"]))
        }
        if s.parent.is_empty() {
            s.parent = clean(string(&row["previousSessionId"]))
        }
        if s.relay.is_empty() {
            s.relay = clean(string(&row["relayId"]))
        }
        match string(&row["type"]) {
            "custom-title" | "ai-title" | "summary" => {
                title(s, first(row, &["customTitle", "aiTitle", "summary"]))
            }
            "user" => {
                for part in parts(content).filter(|p| p["type"] == "tool_result") {
                    self.tools.result(
                        s,
                        at,
                        string(&part["tool_use_id"]),
                        &part["content"],
                        truth(&part["is_error"]),
                        false,
                    )
                }
                if !truth(&row["isMeta"]) {
                    let text = joined(content);
                    if text.trim_start().starts_with("[Request interrupted") {
                        s.event(at, "aborted")
                    } else if !text.trim().is_empty() {
                        self.tools.answered(s);
                        s.text(Some(at), &text, true);
                        s.event(at, "user")
                    }
                }
            }
            "assistant" => {
                update(
                    &mut s.used,
                    [
                        "input_tokens",
                        "cache_read_input_tokens",
                        "cache_creation_input_tokens",
                    ]
                    .iter()
                    .map(|k| number(&msg["usage"][*k]))
                    .sum(),
                );
                let text = joined(content);
                if !text.trim().is_empty() {
                    s.text(Some(at), &text, false);
                    s.event(at, "reply")
                }
                for part in parts(content).filter(|p| p["type"] == "tool_use") {
                    let id = string(&part["id"]);
                    if !id.is_empty() && !self.seen.insert(id.into()) {
                        continue;
                    }
                    self.tools
                        .call(s, at, id, string(&part["name"]), &part["input"])
                }
                if truth(&row["isApiErrorMessage"]) {
                    problem(s, at, &V::from(text))
                } else {
                    match string(&msg["stop_reason"]) {
                        "end_turn" | "stop_sequence" => s.event(at, "done"),
                        "max_tokens" => problem(s, at, &V::from("回复达到输出上限")),
                        _ => (),
                    }
                }
            }
            "system" => match string(&row["subtype"]) {
                "compact_boundary" => s.event(at, "compact"),
                "turn_duration" if s.state == "running" && !self.tools.waiting => {
                    s.event(at, "done")
                }
                k if row["level"] == "error" || k == "api_error" => {
                    problem(s, at, first(row, &["error", "content"]))
                }
                _ => (),
            },
            _ => (),
        }
    }
}

// Limit the read itself, including an unterminated last line. Never interpret
// the remainder of an oversized record as a separate event.
pub fn lines(
    mut stream: impl BufRead,
    limit: u64,
    mut visit: impl FnMut(Option<V>),
) -> io::Result<()> {
    let mut buf = Vec::new();
    loop {
        buf.clear();
        let n = (&mut stream).take(limit).read_until(b'\n', &mut buf)?;
        if n == 0 {
            break;
        }
        if !buf.ends_with(b"\n") && !stream.fill_buf()?.is_empty() {
            stream.skip_until(b'\n')?;
            visit(None);
            continue;
        }
        if buf.iter().all(u8::is_ascii_whitespace) {
            continue;
        }
        visit(
            serde_json::from_slice::<V>(buf.strip_prefix(b"\xef\xbb\xbf").unwrap_or(&buf))
                .ok()
                .filter(V::is_object),
        );
    }
    Ok(())
}
pub fn parse(s: &mut Session, stream: impl BufRead) -> io::Result<()> {
    let mut p = Parser::default();
    lines(stream, 8 * 1024 * 1024, |row| {
        if let Some(row) = row {
            let at = stamp(&row["timestamp"]);
            s.observe(at);
            if s.client == "codex" {
                p.codex(s, at, &row)
            } else {
                p.claude(s, at, &row)
            }
        } else {
            s.partial = true
        }
    })?;
    s.turns = s.turns.max(p.started).max(p.requests);
    p.tools.finish(s);
    Ok(())
}
