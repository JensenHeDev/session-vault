use crate::model::*;
use serde_json::Value as V;
use std::collections::{HashMap, HashSet};

fn patches(raw: &str, paths: &mut Vec<String>) {
    for m in
        re!(r"(?m)^\*\*\* (?:(?:Add|Update|Delete) File|Move to): (.+?)\s*$").captures_iter(raw)
    {
        if paths.len() >= 60 {
            break;
        }
        paths.push(m[1].into());
    }
}
fn args(raw: &V) -> Option<V> {
    raw.as_str()
        .filter(|s| head(s, 512000).len() == s.len())
        .and_then(|s| serde_json::from_str(s).ok())
}
pub fn command(value: &V) -> String {
    value
        .as_array()
        .map(|a| a.iter().filter_map(V::as_str).collect::<Vec<_>>().join(" "))
        .unwrap_or_else(|| string(value).into())
}

// Only recognize quoted literal arguments. Never run the wrapper or interpolate it.
fn literals(raw: &str, commands: &mut Vec<String>, paths: &mut Vec<String>) {
    let prefix = re!(
        r#"(?:(?:\b(cmd|command|path)["']?\s*:\s*)|(?:apply_patch|applyPatch)\(\s*(?:String\.raw)?)(["'\x60])"#
    );
    let mut rest = head(raw, 64000);
    while let Some(m) = prefix.captures(rest) {
        let quote = m[2].as_bytes()[0];
        rest = &rest[m.get(0).unwrap().end()..];
        let mut escaped = false;
        let Some(end) = rest.char_indices().take(32001).find_map(|(i, c)| {
            if !escaped && c == quote as char {
                return Some(i);
            }
            escaped = !escaped && c == '\\';
            None
        }) else {
            continue;
        };
        if end == 0 {
            continue;
        }
        let text = &rest[..end];
        let decoded = if quote == b'"' {
            serde_json::from_str::<String>(&format!("\"{text}\"")).ok()
        } else {
            None
        };
        let text = decoded.as_deref().unwrap_or(text);
        match m.get(1).map(|v| v.as_str()) {
            Some("cmd" | "command") if commands.len() < 12 => commands.push(text.into()),
            Some("path") if paths.len() < 60 && raw.contains("apply_edits") => {
                paths.push(text.into())
            }
            None => patches(&text.replace("\\n", "\n"), paths),
            _ => (),
        }
        rest = &rest[end + 1..];
    }
}

#[derive(Default)]
pub struct Tools {
    pub active: HashMap<String, Vec<String>>,
    questions: HashSet<String>,
    deferred: HashSet<String>,
    pub waiting: bool,
}
impl Tools {
    pub fn files(&self, s: &mut Session, at: i64, paths: impl IntoIterator<Item = String>) {
        for path in paths {
            let path = head(&clean(&path), 500).to_owned();
            if path.is_empty() || s.files.get(&path).is_some_and(|t| t.abs_diff(at) <= 2) {
                continue;
            }
            if s.files.len() >= 100 && !s.files.contains_key(&path) {
                s.clipped = true;
                continue;
            }
            s.note(at, "file", &path);
            s.files.insert(path, at);
        }
    }
    pub fn call(&mut self, s: &mut Session, at: i64, id: &str, name: &str, raw: &V) {
        let name = clean(name).to_lowercase();
        let name = head(name.rsplit('.').next().unwrap_or_default(), 80);
        let name = if name.is_empty() { "工具" } else { name };
        let parsed = args(raw);
        let a = parsed.as_ref().unwrap_or(raw);
        let mut commands = vec![];
        let mut paths = vec![];
        match name {
            "bash" | "exec_command" | "shell" | "shell_command" | "local_shell_call"
            | "run_command" => commands.push(command(first(a, &["cmd", "command", "CommandLine"]))),
            "edit"
            | "write"
            | "multiedit"
            | "notebookedit"
            | "edit_file"
            | "write_to_file"
            | "multi_replace_file_content"
            | "replace_file_content"
            | "apply_patch"
            | "apply_edits" => {
                paths.push(string(first(a, &["file_path", "path", "TargetFile", "Path"])).into());
                if let Some(edits) = a["edits"].as_array() {
                    paths.extend(
                        edits
                            .iter()
                            .take(60)
                            .filter(|e| e.is_object())
                            .map(|e| string(&e["path"]).to_owned()),
                    )
                }
                if name == "apply_patch" {
                    patches(string(a.get("patch").unwrap_or(raw)), &mut paths)
                }
            }
            "exec" => literals(string(raw), &mut commands, &mut paths),
            _ => (),
        }
        s.event(at, "call");
        s.note(at, "tool", name);
        for cmd in commands.into_iter().take(12) {
            s.note(at, "command", &clean(&cmd))
        }
        if !id.is_empty() {
            self.active.insert(
                id.into(),
                paths
                    .into_iter()
                    .take(60)
                    .map(|p| head(&clean(&p), 500).to_owned())
                    .filter(|p| !p.is_empty())
                    .collect(),
            );
        } else {
            s.partial = true
        }
        if matches!(
            name,
            "request_user_input"
                | "request_user_input_async"
                | "askuserquestion"
                | "exitplanmode"
                | "request_approval"
                | "ask_user"
                | "ask_user_question"
        ) {
            self.waiting = true;
            if !id.is_empty() {
                if name.ends_with("_async") {
                    self.deferred.insert(id.into());
                } else {
                    self.questions.insert(id.into());
                }
            }
            s.event(at, "waiting");
            if let Some(questions) = a["questions"].as_array() {
                for q in questions.iter().take(5) {
                    s.note(
                        at,
                        "question",
                        &clean(string(first(q, &["question", "title"]))),
                    )
                }
            }
        }
    }
    pub fn answered(&mut self, s: &mut Session) {
        if s.state == "waiting" {
            s.state = "running"
        }
        self.waiting = false;
        for id in self.questions.drain() {
            self.active.remove(&id);
        }
        self.deferred.clear();
    }
    pub fn result(
        &mut self,
        s: &mut Session,
        at: i64,
        id: &str,
        mut output: &V,
        mut failed: bool,
        mut cancelled: bool,
    ) {
        if id.is_empty() {
            s.partial = true
        }
        let paths = self.active.remove(id).unwrap_or_default();
        if self.questions.remove(id) {
            self.waiting = !self.questions.is_empty() || !self.deferred.is_empty()
        }
        if output.is_object() {
            let code = output.get("exit_code").unwrap_or(&output["exitCode"]);
            cancelled |= cancel(string(&output["status"]));
            failed |= code.as_i64().is_some_and(|i| i != 0)
                || output["is_error"] == true
                || matches!(string(&output["status"]), "failed" | "error");
            output = first(output, &["stderr", "error", "output"]);
        }
        let joined = output.as_array().map(|list| {
            list.iter()
                .filter_map(|v| v["text"].as_str())
                .collect::<Vec<_>>()
                .join("\n")
        });
        let text = joined.as_deref().unwrap_or_else(|| string(output));
        let status = re!(
            r#"(?im)(?:^Process exited with code |^Exit code:\s*|"exit_code"\s*:\s*)(-?\d{1,8})\b"#
        )
        .captures(head(text, 4096))
        .and_then(|m| m[1].parse::<i32>().ok());
        failed |= status.is_some_and(|c| c != 0)
            || [
                "Failed to apply patch",
                "apply_patch verification failed",
                "Error:",
            ]
            .iter()
            .any(|k| text.starts_with(k));
        if (failed || cancelled) && self.deferred.remove(id) {
            self.waiting = !self.questions.is_empty() || !self.deferred.is_empty()
        }
        if cancelled||(failed&&re!(r"(?i)interrupted by user|user (?:cancelled|canceled|denied|rejected)|用户(?:取消|拒绝|中止)").is_match(head(text,350))){
            s.event(at,"aborted");return
        }
        if failed {
            s.event(at, "failed");
            let t = clean(text);
            s.note(
                at,
                "failed",
                if t.is_empty() {
                    "工具执行失败，未提供错误详情"
                } else {
                    &t
                },
            )
        } else {
            s.event(at, "result");
            if status.is_some() {
                s.note(at, "outcome", "退出码 0")
            }
            self.files(s, at, paths);
        }
    }
    pub fn finish(self, s: &mut Session) {
        s.pending = self.active.len();
        if (self.waiting&&!matches!(s.state,"aborted"|"error"|"done"))||
            (matches!(s.state,"running"|"done")&&s.trail.back().is_some_and(|t|t.1=="reply")&&
            re!(r"(?i)(?:请(?:先)?(?:你)?(?:确认|回复|选择|批准).{0,60}(?:我再|后[，, ]*再|才[能会])|等(?:待)?你(?:的)?(?:确认|回复|授权|选择)(?:后|。|$)|waiting for (?:your|user) (?:confirmation|approval|response))").is_match(tail(&s.answer,220))){
            s.state="waiting"
        }
    }
}
pub fn cancel(t: &str) -> bool {
    matches!(t, "cancelled" | "canceled" | "declined" | "rejected")
}
pub fn problem(s: &mut Session, at: i64, value: &V) {
    let value = if value.is_object() {
        first(value, &["message", "detail"])
    } else {
        value
    };
    let text = clean(string(value));
    if re!(r"(?i)^(?:(?:request|operation|turn|task) )?(?:aborted|cancelled|canceled|interrupted) by (?:the )?user|用户(?:主动)?(?:取消|中止|中断)").is_match(&text){
        s.event(at,"aborted")
    }else{
        s.event(at,"error");s.note(at,"error",if text.is_empty(){"客户端记录异常，未提供错误详情"}else{&text})
    }
}
