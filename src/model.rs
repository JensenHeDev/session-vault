use blake2::{Blake2s, Digest, digest::consts::U10};
use chrono::{DateTime, Local, NaiveDateTime, TimeZone};
use indexmap::IndexMap;
use regex::Regex;
use serde_json::{Value as V, json};
use std::{collections::VecDeque, sync::LazyLock};
use unicode_casefold::UnicodeCaseFold;

macro_rules! re {
    ($pat:literal) => {{
        static RE: std::sync::LazyLock<regex::Regex> =
            std::sync::LazyLock::new(|| regex::Regex::new($pat).unwrap());
        &*RE
    }};
}
pub(crate) use re;
pub static LABELS: LazyLock<V> =
    LazyLock::new(|| serde_json::from_str(include_str!("labels.json")).unwrap());
static TOPICS: LazyLock<Vec<(&str, Regex)>> = LazyLock::new(|| {
    LABELS["topics"]
        .as_object()
        .unwrap()
        .iter()
        .map(|(key, pat)| (key.as_str(), Regex::new(string(pat)).unwrap()))
        .collect()
});

pub fn digest(value: &str) -> String {
    format!("{:x}", Blake2s::<U10>::digest(value.as_bytes()))
}
pub fn now() -> i64 {
    Local::now().timestamp()
}
pub fn number(v: &V) -> u64 {
    v.as_u64().filter(|n| *n < 1_000_000_000_000).unwrap_or(0)
}
pub fn string(v: &V) -> &str {
    v.as_str().unwrap_or("")
}
pub fn first<'a>(v: &'a V, keys: &[&str]) -> &'a V {
    keys.iter()
        .map(|k| &v[*k])
        .find(|v| truth(v))
        .unwrap_or(&V::Null)
}
pub fn truth(v: &V) -> bool {
    match v {
        V::Null => false,
        V::Bool(b) => *b,
        V::Number(n) => n.as_f64() != Some(0.),
        V::String(t) => !t.is_empty(),
        V::Array(a) => !a.is_empty(),
        V::Object(o) => !o.is_empty(),
    }
}
pub fn stamp(v: &V) -> i64 {
    if let Some(t) = v.as_str() {
        let at = DateTime::parse_from_rfc3339(t)
            .map(|d| d.timestamp())
            .ok()
            .or_else(|| {
                NaiveDateTime::parse_from_str(&t.replace('T', " "), "%Y-%m-%d %H:%M:%S%.f")
                    .ok()
                    .and_then(|d| Local.from_local_datetime(&d).earliest())
                    .map(|d| d.timestamp())
            });
        return valid_time(at.unwrap_or_default());
    }
    valid_time(v.as_f64().unwrap_or(0.) as i64)
}
pub fn valid_time(mut at: i64) -> i64 {
    if at >= 100_000_000_000 {
        at /= 1000;
    }
    if (1..32_503_680_000).contains(&at) {
        at
    } else {
        0
    }
}
pub fn head(s: &str, n: usize) -> &str {
    &s[..s.char_indices().nth(n).map_or(s.len(), |x| x.0)]
}
pub fn tail(s: &str, n: usize) -> &str {
    &s[s.char_indices()
        .rev()
        .nth(n)
        .map_or(0, |(i, c)| i + c.len_utf8())..]
}
pub fn brief(s: &str, n: usize) -> String {
    let line = s.split_whitespace().collect::<Vec<_>>().join(" ");
    let part = head(&line, n);
    if part.len() < line.len() {
        format!("{part}…")
    } else {
        line
    }
}
pub fn fold(s: &str) -> String {
    s.case_fold().collect()
}

// A match rejects the complete line. Handle wrapped values and clipped key blocks
// before truncating, extracting titles, or feeding either evidence or search.
pub fn clean(s: &str) -> String {
    let sensitive = re!(r#"(?ix)
      \b(?:authorization|proxy-authorization|cookie|set-cookie|x-api-key)["']?\s*[:=]
      | \bbearer\s+\S+
      | --(?:api[_-]?key|access[_-]?token|password|token|secret)(?:\s+|=|$)
      | (?:api[_-]?key|access[_-]?key|private[_-]?key|password|passwd|secret|token|密钥|密码)
        ["'\x60]?\s*(?:[:=：]|\s+is\s+)
      | (?:^|[^a-z0-9])(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-|AKIA|AIza)[a-z0-9_-]{8,}
      | \beyJ[a-z0-9_-]{8,}\.[a-z0-9_-]+\.[a-z0-9_-]+
      | ://[^\s/@:]+:[^\s/@]+@"#);
    let (mut private, mut continuation) = (false, false);
    let mut kept = String::new();
    let mut cr = false;
    for chunk in s.split_inclusive([
        '\r', '\n', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}', '\u{2029}',
    ]) {
        let skip = cr && chunk == "\n";
        cr = chunk.ends_with('\r');
        if skip {
            continue;
        }
        let line = chunk
            .strip_suffix([
                '\r', '\n', '\x0b', '\x0c', '\x1c', '\x1d', '\x1e', '\u{85}', '\u{2028}',
                '\u{2029}',
            ])
            .unwrap_or(chunk);
        if re!(r"(?i)-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----").is_match(line) {
            private = true;
        }
        let end = re!(r"(?i)-----END [A-Z0-9 ]*PRIVATE KEY-----").is_match(line);
        if private {
            private = !end;
            continuation = false;
            continue;
        }
        if end {
            kept.clear();
            continue;
        }
        if continuation || sensitive.is_match(line) {
            continuation = line.trim().is_empty()
                || line
                    .trim_end()
                    .ends_with([':', '：', '=', '\\', '\x60', '^']);
        } else {
            if !kept.is_empty() {
                kept.push('\n');
            }
            kept.push_str(line);
        }
    }
    if kept.len() != kept.trim().len() {
        kept.trim().into()
    } else {
        kept
    }
}

const PREFIX: usize = 512 * 1024;
const BUDGET: usize = 2 * 1024 * 1024;
#[derive(Default)]
struct Search {
    head: Vec<u8>,
    tail: VecDeque<u8>,
    packed: Vec<u8>,
}
impl Search {
    fn append(&mut self, text: &str) -> bool {
        let mut limited = false;
        for bytes in [text.as_bytes(), b"\n"] {
            let n = bytes.len().min(PREFIX - self.head.len());
            self.head.extend_from_slice(&bytes[..n]);
            let rest = &bytes[n..];
            let over = (self.tail.len() + rest.len()).saturating_sub(BUDGET - PREFIX - 1);
            limited |= over > 0;
            let drain = over.min(self.tail.len());
            self.tail.drain(..drain);
            self.tail.extend(&rest[over - drain..]);
        }
        limited
    }
    fn finish(&mut self, limited: bool) {
        let mut full = std::mem::take(&mut self.head);
        if limited {
            full.push(b'\n')
        }
        full.extend(std::mem::take(&mut self.tail));
        self.packed = lz4_flex::compress_prepend_size(&full);
        self.packed.shrink_to_fit();
    }
    fn unpack(&self) -> Vec<u8> {
        lz4_flex::decompress_size_prepended(&self.packed).unwrap_or_default()
    }
}

pub type Kind = &'static str;
#[derive(Default)]
pub struct Session {
    pub client: Kind,
    pub key: String,
    pub source_id: String,
    pub revision: String,
    pub started: i64,
    pub last: i64,
    pub state: Kind,
    pub turns: usize,
    pub calls: usize,
    pub pending: usize,
    pub errors: usize,
    pub used: u64,
    pub limit: u64,
    pub partial: bool,
    pub stale: bool,
    pub topics: Vec<Kind>,
    pub cwd: String,
    pub title: String,
    pub origin: String,
    pub parent: String,
    pub relay: String,
    pub first: String,
    pub latest: String,
    pub answer: String,
    pub compactions: usize,
    pub clipped: bool,
    pub limited: bool,
    pub files: IndexMap<String, i64>,
    pub events: VecDeque<(i64, Kind)>,
    pub trail: VecDeque<(i64, Kind, String)>,
    length: usize,
    search: Search,
}
impl Session {
    #[cfg(test)]
    pub fn index_bytes(&self) -> Vec<u8> {
        self.search.unpack()
    }
    pub fn new(client: Kind) -> Self {
        Self {
            client,
            state: "unknown",
            ..Default::default()
        }
    }
    pub fn stale(&self) -> Self {
        Self {
            client: self.client,
            key: self.key.clone(),
            source_id: self.source_id.clone(),
            revision: self.revision.clone(),
            started: self.started,
            last: self.last,
            state: self.state,
            turns: self.turns,
            calls: self.calls,
            pending: self.pending,
            errors: self.errors,
            used: self.used,
            limit: self.limit,
            partial: self.partial,
            stale: true,
            topics: self.topics.clone(),
            compactions: self.compactions,
            clipped: self.clipped,
            limited: self.limited,
            events: self.events.clone(),
            ..Default::default()
        }
    }
    pub fn observe(&mut self, at: i64) {
        if at > 0 {
            if self.started == 0 || self.started > at {
                self.started = at
            }
            self.last = self.last.max(at);
        }
    }
    pub fn note(&mut self, at: i64, kind: Kind, text: &str) {
        if text.is_empty() {
            return;
        }
        let value = if head(text, 2400).len() < text.len() {
            self.clipped = true;
            format!("{}\n…（节选）…\n{}", head(text, 1600), tail(text, 750))
        } else {
            text.into()
        };
        self.length += value.chars().count();
        self.trail
            .push_back((if at == 0 { self.last } else { at }, kind, value));
        while self.trail.len() > 240 || self.length > 64000 {
            self.length -= self.trail.pop_front().unwrap().2.chars().count();
            self.clipped = true;
        }
    }
    pub fn event(&mut self, at: i64, kind: Kind) {
        self.observe(at);
        if self.events.len() == 500 {
            self.events.pop_front();
        }
        self.events
            .push_back((if at == 0 { self.last } else { at }, kind));
        match kind {
            "user" => self.turns += 1,
            "call" => self.calls += 1,
            "error" | "failed" => self.errors += 1,
            "compact" => {
                self.compactions += 1;
                self.used = 0;
                self.note(at, kind, "上下文压缩");
            }
            _ => (),
        }
        match kind {
            "result" | "failed" if matches!(self.state, "done" | "aborted" | "error") => (),
            "start" | "user" | "call" | "result" | "reply" | "failed" => self.state = "running",
            "done" | "error" | "aborted" | "waiting" => self.state = kind,
            _ => (),
        }
    }
    pub fn text(&mut self, at: Option<i64>, raw: &str, user: bool) {
        let visible = clean(raw);
        if visible.is_empty() {
            return;
        }
        if user {
            self.latest = head(&visible, 1600).into();
            if self.first.is_empty() {
                self.first = self.latest.clone()
            }
        } else {
            self.answer = tail(&visible, 1600).into()
        }
        if let Some(at) = at {
            self.note(at, if user { "user" } else { "reply" }, &visible)
        }
        let text = fold(&visible);
        if user && self.topics.len() < 3 {
            let prefix = head(&text, 1000);
            let mut hits: Vec<_> = TOPICS
                .iter()
                .filter(|(label, _)| !self.topics.contains(label))
                .filter_map(|(label, pattern)| pattern.find(prefix).map(|m| (m.start(), *label)))
                .collect();
            hits.sort_unstable();
            self.topics
                .extend(hits.into_iter().take(3 - self.topics.len()).map(|(_, l)| l));
        }
        self.limited |= self.search.append(&text);
    }
    pub fn finish(&mut self, fallback: i64) {
        if self.last == 0 {
            self.partial = true;
            self.started = valid_time(fallback);
            self.last = self.started
        }
        self.search.finish(self.limited);
        self.trail.shrink_to_fit();
        self.events.shrink_to_fit();
    }
    pub fn matches(&self, words: &[&str], title: &str) -> bool {
        if words.is_empty() {
            return true;
        }
        let labels = fold(
            &[
                string(&LABELS["clients"][self.client]),
                &self.key,
                &self.cwd,
                title,
                &self.title,
            ]
            .into_iter()
            .chain(self.topics.iter().copied())
            .chain(self.files.keys().map(String::as_str))
            .collect::<Vec<_>>()
            .join(" "),
        );
        let mut bytes = None;
        words.iter().all(|word| {
            labels.contains(word)
                || memchr::memmem::find(
                    bytes.get_or_insert_with(|| self.search.unpack()),
                    word.as_bytes(),
                )
                .is_some()
        })
    }
    pub fn summary(&self, now: i64) -> V {
        let mut state = self.state;
        if state=="done"&&re!(r"(?i)^(?:准备交接|写\s*handoff(?:\.md)?|注意上下文额度|该开新窗口接力了|请?停止(?:当前)?(?:工作|开发)|请?立即刹车)(?:[。！!，,\s]|$)").is_match(&self.latest){state="aborted"}
        if state == "running" && now - self.last >= 900 {
            state = "stalled"
        }
        if self.stale || self.last > now + 300 {
            state = "unknown"
        }
        let mut flags = vec![];
        if matches!(state, "error" | "aborted" | "stalled" | "waiting") {
            flags.push(state)
        }
        if self.pending > 0 && !matches!(state, "running" | "waiting" | "done") {
            flags.push("pending")
        }
        if self.limit > 0 && self.used * 5 >= self.limit * 4 {
            flags.push("context")
        } else if self.limit == 0 && self.used >= 150000 {
            flags.push("large")
        }
        if self.compactions > 0 {
            flags.push("compact")
        }
        if self.calls >= 65 && matches!(state, "running" | "waiting" | "stalled") {
            flags.push("long")
        }
        if self.last > now + 300 {
            flags.push("clock")
        }
        if self.partial {
            flags.push("partial")
        }
        if self.limited {
            flags.push("limited")
        }
        if self.stale {
            flags.push("stale")
        }
        let attention = matches!(state, "error" | "stalled" | "waiting")
            || (state == "running"
                && flags
                    .iter()
                    .any(|k| matches!(*k, "context" | "long" | "large")));
        let topics: Vec<_> = self
            .topics
            .iter()
            .filter(|t| LABELS["topics"].get(**t).is_some())
            .collect();
        json!({"id":self.key,"client":self.client,"start":self.started,"last":self.last,"state":state,
          "turns":self.turns,"calls":self.calls,"errors":self.errors,"used":self.used,"limit":self.limit,
          "pending":self.pending,"topics":topics,"flags":flags,"compactions":self.compactions,"attention":attention})
    }
}
