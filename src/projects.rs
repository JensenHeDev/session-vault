use crate::{model::*, snapshot::Version};
use serde_json::{Value as V, json};
use std::{
    collections::{HashMap, HashSet},
    fmt::Write,
    path::Path,
    sync::Arc,
};

// Match Python's ensure_ascii=True string representation. IDs and review
// markers remain stable across the two runtimes, including non-ASCII paths.
pub fn quoted(t: &str) -> String {
    let mut out = String::new();
    for c in serde_json::to_string(t).unwrap().encode_utf16() {
        if c >= 127 {
            write!(&mut out, "\\u{c:04x}").unwrap()
        } else {
            out.push(c as u8 as char)
        }
    }
    out
}
fn normalized(path: &Path) -> String {
    let path = std::path::absolute(path).unwrap_or_else(|_| path.into());
    let s = path.to_string_lossy();
    if cfg!(windows) {
        s.replace('/', "\\").to_lowercase()
    } else {
        s.into()
    }
}
pub fn identify(s: &mut Session, root: &Path, path: &Path, v: &Version) {
    let base = normalized(root.parent().unwrap_or(root));
    s.source_id = digest(&quoted(&base));
    let mut origin = quoted(&s.origin);
    let parent = if s.client == "codex" {
        origin = format!("[{origin}, {}]", quoted(&identity(&s.cwd).0));
        base
    } else {
        normalized(path.parent().unwrap_or(root))
    };
    let name = path.file_name().unwrap_or_default().to_string_lossy();
    s.key = digest(&format!(
        "[{}, {}, {}, {origin}]",
        quoted(s.client),
        quoted(&parent),
        quoted(&name)
    ));
    let parts = v
        .iter()
        .map(|sig| format!("({}, {}, {})", sig.0, sig.1, sig.2))
        .collect::<Vec<_>>()
        .join(", ");
    s.revision = digest(&format!(
        "({}{})",
        parts,
        if v.len() == 1 { "," } else { "" }
    ));
}
pub fn identity(cwd: &str) -> (String, String) {
    let unknown = || (String::new(), "未识别项目".into());
    if cwd.is_empty() || cwd.contains(['\0', '\r', '\n']) {
        return unknown();
    }
    if cwd.starts_with('/') && !cwd.starts_with("//") {
        if cwd.split('/').any(|c| c == "..") {
            return unknown();
        }
        let key = cwd.trim_end_matches('/');
        return if key.is_empty() {
            ("/".into(), "/".into())
        } else {
            (key.into(), key.rsplit('/').next().unwrap().into())
        };
    }
    let raw = cwd.trim_start_matches("\\\\?\\").replace('/', "\\");
    if !re!(r"^[a-zA-Z]:\\").is_match(&raw)
        || raw.split('\\').any(|c| c == "..")
        || raw[2..].contains(':')
    {
        return unknown();
    }
    let parts = raw[3..]
        .split('\\')
        .filter(|c| !c.is_empty() && *c != ".")
        .collect::<Vec<_>>();
    let path = format!("{}{}", &raw[..3], parts.join("\\"));
    (
        path.to_lowercase(),
        parts.last().copied().unwrap_or(&path).into(),
    )
}
fn refs(text: &str) -> HashSet<String> {
    re!(r"(?i)[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
        .find_iter(text)
        .filter(|m| {
            !text.as_bytes()[..m.start()]
                .last()
                .is_some_and(u8::is_ascii_hexdigit)
                && !text
                    .as_bytes()
                    .get(m.end())
                    .is_some_and(u8::is_ascii_hexdigit)
        })
        .map(|m| m.as_str().to_ascii_lowercase())
        .collect()
}
fn reference(text: &str) -> String {
    if text.len() == 36 && !refs(text).is_empty() {
        text.to_ascii_lowercase()
    } else {
        text.into()
    }
}
fn repr(t: &str) -> String {
    let quote = if t.contains('\'') && !t.contains('"') {
        '"'
    } else {
        '\''
    };
    let mut out = String::from(quote);
    for c in t.chars() {
        match c {
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\n' => out.push_str("\\n"),
            '\\' => out.push_str("\\\\"),
            c if c == quote => {
                out.push('\\');
                out.push(c)
            }
            ' ' => out.push(c),
            c if re!(r"[\p{C}\p{Z}]").is_match(c.encode_utf8(&mut [0; 4])) => {
                let n = c as u32;
                if n <= 255 {
                    write!(out, "\\x{n:02x}").unwrap()
                } else if n <= 65535 {
                    write!(out, "\\u{n:04x}").unwrap()
                } else {
                    write!(out, "\\U{n:08x}").unwrap()
                }
            }
            _ => out.push(c),
        }
    }
    out.push(quote);
    out
}
pub type Records = HashMap<String, Arc<Session>>;
#[derive(Default)]
pub struct Groups {
    pub info: HashMap<String, V>,
    pub chains: HashMap<String, Vec<String>>,
}
pub fn organize(records: &Records, names: &HashMap<String, String>) -> Groups {
    let mut g = Groups::default();
    let mut ordered = records.values().map(Arc::as_ref).collect::<Vec<_>>();
    ordered.sort_by_key(|s| (s.started, s.last, &s.key));
    let mut previous = HashMap::new();
    let mut origins = HashMap::new();
    let mut explicit = HashMap::new();
    for s in ordered {
        let (path, project) = identity(&s.cwd);
        let scope = (&s.source_id, s.client, path.clone());
        let hint = re!(r"(?i)【codex[ -]relay[ -]guard\s*启动标记[｜|][^】\n]*】")
            .replace_all(head(&s.first, 900), "");
        let hint = hint.trim();
        let relay=re!(r"(?is)自动接力|接力(?:窗口|任务|续接)|第\s*\d+\s*棒|(?:先读|请读|先看|接续|续接|继续|读取|接手|交接|上一窗|read|resume).{0,60}handoff\.md|handoff\.md.{0,60}(?:继续|接力|接手|续接|resume)").is_match(hint);
        let mut ancestor: Option<&Session> = None;
        let mut basis = "";
        if !path.is_empty() && !s.stale {
            if !s.relay.is_empty() {
                ancestor = explicit.insert((scope.clone(), &s.relay), s);
                basis = "接力标识"
            }
            if ancestor.is_none() && !s.parent.is_empty() {
                ancestor = origins
                    .get(&(scope.clone(), reference(&s.parent)))
                    .copied()
                    .flatten();
                basis = "上游会话";
            }
            if relay && ancestor.is_none() && s.relay.is_empty() && s.parent.is_empty() {
                let ids = refs(hint);
                if ids.len() == 1 {
                    ancestor = origins
                        .get(&(scope.clone(), ids.iter().next().unwrap().clone()))
                        .copied()
                        .flatten();
                    basis = "交接引用";
                }
                let last: Option<&&Session> = previous.get(&scope);
                if ids.is_empty()
                    && let Some(&last) = last
                    && last.started > 0
                    && last.started < s.started
                    && !matches!(last.state, "running" | "waiting" | "error")
                    && (-30..=48 * 3600).contains(&(s.started - last.last))
                    && (last.answer.to_lowercase().contains("handoff.md")
                        || last.files.keys().any(|f| {
                            f.rsplit(['\\', '/'])
                                .next()
                                .unwrap()
                                .eq_ignore_ascii_case("handoff.md")
                        })
                        || re!(r"(?i)^(?:请)?(?:自动接力|接力窗口)[，,：:\s].{0,60}handoff\.md")
                            .is_match(hint))
                {
                    ancestor = Some(last);
                    basis = "交接提示推断";
                }
            }
            previous.insert(scope.clone(), s);
            if !s.origin.is_empty() {
                origins
                    .entry((scope, reference(&s.origin)))
                    .and_modify(|x| *x = None)
                    .or_insert(Some(s));
            }
        }
        let chain = ancestor
            .map(|a| string(&g.info[&a.key]["chain"]))
            .unwrap_or(&s.key)
            .to_owned();
        let members = g.chains.entry(chain.clone()).or_default();
        members.push(s.key.clone());
        let title = names
            .get(&s.key)
            .filter(|n| !n.is_empty())
            .unwrap_or(&s.title);
        let mut display = brief(if title.is_empty() { &s.first } else { title }, 150);
        if display.is_empty() {
            display = s.topics.join(" · ")
        }
        if display.is_empty() {
            display = "未命名会话".into()
        }
        g.info.insert(s.key.clone(),json!({"project":project,"projectId":digest(&path),"chain":chain,"position":members.len(),
            "basis":if ancestor.is_some(){basis}else{""},"title":display,"named":!title.is_empty(),
            "excerpt":brief(if s.answer.is_empty(){&s.latest}else{&s.answer},110)}));
    }
    for (chain, keys) in &g.chains {
        let title = g.info[chain]["title"].clone();
        let parts = keys
            .iter()
            .map(|k| {
                format!(
                    "('{}', '{}', {}, {})",
                    k,
                    records[k].revision,
                    if records[k].stale { "True" } else { "False" },
                    repr(string(&g.info[k]["title"]))
                )
            })
            .collect::<Vec<_>>();
        let revision = digest(&format!("[{}]", parts.join(", ")));
        for k in keys {
            let o = g.info.get_mut(k).unwrap();
            o["chainSize"] = keys.len().into();
            o["mainTitle"] = title.clone();
            o["revision"] = revision.clone().into();
        }
    }
    g
}
