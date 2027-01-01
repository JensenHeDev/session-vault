//! A single scan writer publishes immutable generations. Readers never hold
//! the publication lock during search, report rendering, or source I/O.
use crate::{
    ag,
    local::{self, State},
    logs,
    model::*,
    projects::{self, Groups, Records},
    report,
    snapshot::{self, Result, Version, require},
};
use indexmap::IndexMap;
use serde_json::{Value as V, json};
use std::{
    collections::{HashMap, HashSet},
    fs,
    io::{self, BufReader, Read},
    path::{Path, PathBuf},
    sync::{
        Arc, Condvar, Mutex, RwLock,
        atomic::{AtomicBool, Ordering::Relaxed},
        mpsc,
    },
    thread,
    time::{Duration, Instant},
};

#[derive(Clone)]
pub struct Source {
    pub client: Kind,
    pub root: PathBuf,
    pub depth: u8,
}
pub fn sources() -> Vec<Source> {
    let home = std::env::home_dir().unwrap_or_default();
    let codex = local::setting("CODEX_HOME", home.join(".codex"));
    let claude = local::setting("CLAUDE_CONFIG_DIR", home.join(".claude"));
    let ag = local::setting("SESSION_VAULT_AG_HOME", home.join(".gemini/antigravity"));
    vec![
        Source {
            client: "codex",
            root: codex.join("sessions"),
            depth: 3,
        },
        Source {
            client: "codex",
            root: codex.join("archived_sessions"),
            depth: 0,
        },
        Source {
            client: "claude",
            root: claude.join("projects"),
            depth: 1,
        },
        Source {
            client: "ag",
            root: ag.join("conversations"),
            depth: 0,
        },
    ]
}
fn titles(path: &Path) -> Result<HashMap<String, String>> {
    snapshot::parents(path)?;
    let sig = snapshot::info(path)?;
    require(sig.0 <= 16 << 20)?;
    snapshot::checked(path, sig, |file| {
        let mut map = HashMap::new();
        logs::lines(BufReader::new(file.take(sig.0)), 65536, |v| {
            if let Some(row) = v
                && let Some(id) = row["id"].as_str()
            {
                let title = clean(string(first(&row, &["thread_name", "title"])));
                if !title.is_empty() {
                    map.insert(id.into(), head(&title, 200).into());
                }
            }
        })?;
        Ok(map)
    })
}
fn discover(
    root: &Path,
    ext: &str,
    depth: u8,
    paths: &mut Vec<PathBuf>,
    failures: &mut HashSet<PathBuf>,
) -> io::Result<()> {
    local::directory(root)?;
    for entry in fs::read_dir(root)? {
        let Ok(entry) = entry else {
            failures.insert(root.into());
            continue;
        };
        let path = entry.path();
        let result = entry.metadata().and_then(|m| {
            if !snapshot::plain(&m) {
                return Ok(());
            }
            if m.is_dir() && depth > 0 {
                discover(&path, ext, depth - 1, paths, failures)
            } else {
                if m.is_file()
                    && path
                        .extension()
                        .is_some_and(|e| e.eq_ignore_ascii_case(ext))
                {
                    paths.push(path.clone())
                }
                Ok(())
            }
        });
        if result.is_err_and(|e| e.kind() != io::ErrorKind::NotFound) {
            failures.insert(path);
        }
    }
    Ok(())
}
pub type Key = (usize, PathBuf);
type Entry = (Option<Version>, Arc<Session>);
type Cache = IndexMap<Key, Option<Entry>>;
type Job = (Key, Version);
fn parse(source: &Source, path: &Path, version: &Version) -> Result<Session> {
    let mut s = Session::new(source.client);
    if s.client == "ag" {
        ag::parse(&mut s, &snapshot::database(path, version)?)?
    } else {
        snapshot::checked(path, version[0], |f| {
            Ok(logs::parse(&mut s, BufReader::new(f.take(version[0].0)))?)
        })?
    }
    require(snapshot::version(path)? == *version)?;
    s.finish((version[0].1 / 1_000_000_000) as i64);
    projects::identify(&mut s, &source.root, path, version);
    Ok(s)
}

#[derive(Default)]
pub struct Generation {
    pub records: Records,
    pub groups: Groups,
    stats: V,
    pub synced: i64,
    progress: Option<(usize, usize)>,
}
const CLIENTS: [Kind; 3] = ["codex", "claude", "ag"];
fn stats(demo: bool) -> V {
    let mut stats = json!({});
    for client in CLIENTS {
        stats[client] = json!({"folders":u8::from(demo),"skipped":0})
    }
    stats
}
pub struct Vault {
    roots: Vec<Source>,
    cache: Mutex<Cache>,
    pub state: Mutex<State>,
    published: RwLock<Arc<Generation>>,
    pub demo: bool,
    pub stopped: AtomicBool,
    scanning: AtomicBool,
    failed: AtomicBool,
    wake: Mutex<bool>,
    ready: Condvar,
}
impl Vault {
    pub fn new(roots: Vec<Source>, demo: bool) -> Self {
        let state = State::new(roots.iter().map(|s| s.root.clone()).collect(), demo);
        let mut generation = Generation {
            stats: stats(demo),
            ..Default::default()
        };
        if demo {
            generation.records = crate::demo::examples();
            generation.groups = projects::organize(&generation.records, &HashMap::new());
            generation.synced = now()
        }
        Self {
            roots,
            cache: Mutex::default(),
            state: Mutex::new(state),
            published: RwLock::new(Arc::new(generation)),
            demo,
            stopped: false.into(),
            scanning: (!demo).into(),
            failed: false.into(),
            wake: Mutex::new(false),
            ready: Condvar::new(),
        }
    }
    pub fn current(&self) -> Arc<Generation> {
        self.published.read().unwrap().clone()
    }
    fn notify(&self) {
        *self.wake.lock().unwrap() = true;
        self.ready.notify_one()
    }
    pub fn stop(&self) {
        self.stopped.store(true, Relaxed);
        self.notify()
    }
    pub fn run(&self) {
        if self.demo {
            return;
        }
        while !self.stopped.load(Relaxed) {
            self.scan();
            let (mut wake, _) = self
                .ready
                .wait_timeout_while(self.wake.lock().unwrap(), Duration::from_secs(10), |wake| {
                    !*wake && !self.stopped.load(Relaxed)
                })
                .unwrap();
            *wake = false;
        }
    }
    pub fn scan(&self) {
        let mut prior = self.cache.lock().unwrap();
        if self.demo || self.stopped.load(Relaxed) {
            return;
        }
        self.scanning.store(true, Relaxed);
        let cold = self.current().synced == 0;
        let work =
            std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| self.build(&prior, cold)));
        match work {
            Ok(Some(cache)) => {
                *prior = cache;
                self.failed.store(false, Relaxed)
            }
            result => {
                self.failed.store(result.is_err(), Relaxed);
                if cold {
                    *self.published.write().unwrap() = Arc::new(Generation {
                        stats: stats(false),
                        ..Default::default()
                    })
                }
            }
        }
        self.scanning.store(false, Relaxed);
    }
    fn build(&self, prior: &Cache, cold: bool) -> Option<Cache> {
        self.state.lock().unwrap().reload();
        let mut next = Cache::new();
        let mut jobs = Vec::new();
        let mut indexes = HashMap::new();
        let mut report = stats(false);
        let stale = |key: &Key| {
            prior
                .get(key)?
                .as_ref()
                .map(|(_, s)| (None, Arc::new(s.stale())))
        };
        for (i, source) in self.roots.iter().enumerate() {
            if self.stopped.load(Relaxed) {
                return None;
            }
            let root = &source.root;
            let client = source.client;
            let mut paths = vec![];
            let mut failures = HashSet::new();
            if client == "codex"
                && root.ends_with("sessions")
                && let Some(base) = root.parent()
                && local::local(root).is_ok()
            {
                indexes.insert(
                    base,
                    titles(&base.join("session_index.jsonl")).unwrap_or_default(),
                );
            }
            let mut skipped = report[client]["skipped"].as_u64().unwrap();
            match discover(
                root,
                if client == "ag" { "db" } else { "jsonl" },
                source.depth,
                &mut paths,
                &mut failures,
            ) {
                Ok(()) => {
                    report[client]["folders"] =
                        (report[client]["folders"].as_u64().unwrap() + 1).into()
                }
                Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
                Err(_) => {
                    failures.insert(root.clone());
                }
            }
            skipped += failures.len() as u64;
            if !failures.is_empty() {
                for key in prior
                    .keys()
                    .filter(|(idx, path)| *idx == i && failures.iter().any(|p| path.starts_with(p)))
                {
                    next.insert(key.clone(), stale(key));
                }
            }
            for path in paths {
                if self.stopped.load(Relaxed) {
                    return None;
                }
                let key = (i, path);
                let Ok(sig) = snapshot::version(&key.1) else {
                    skipped += 1;
                    next.insert(key.clone(), stale(&key));
                    continue;
                };
                if let Some(Some((Some(old), s))) = prior.get(&key)
                    && *old == sig
                {
                    next.insert(key, Some((Some(sig), s.clone())));
                } else {
                    next.insert(key.clone(), None);
                    jobs.push((key, sig))
                }
            }
            report[client]["skipped"] = skipped.into();
        }
        if cold {
            jobs.sort_by_key(|(_, v)| std::cmp::Reverse(v.iter().map(|s| s.1).max()))
        }
        let mut last_preview = None;
        let mut done = 0;
        let mut publish = |index: usize, value: Option<Session>| {
            if self.stopped.load(Relaxed) {
                return;
            }
            done += 1;
            let (key, v) = &jobs[index];
            if let Some(item) = value {
                next.insert(key.clone(), Some((Some(v.clone()), Arc::new(item))));
                if cold
                    && done < jobs.len()
                    && (done == 8
                        || last_preview
                            .is_none_or(|t: Instant| t.elapsed() >= Duration::from_millis(400)))
                {
                    self.publish(&next, &indexes, &report, Some((done, jobs.len())));
                    last_preview = Some(Instant::now());
                }
            } else {
                let count = &mut report[self.roots[key.0].client]["skipped"];
                *count = (count.as_u64().unwrap() + 1).into();
                next.insert(key.clone(), stale(key));
            }
        };
        let workers = if cold && jobs.len() >= 8 {
            thread::available_parallelism().map_or(2, |n| n.get().saturating_sub(1).clamp(1, 3))
        } else {
            1
        };
        self.parse_jobs(&jobs, workers, &mut publish);
        if self.stopped.load(Relaxed) {
            return None;
        }
        next.retain(|_, v| v.is_some());
        self.publish(&next, &indexes, &report, None);
        Some(next)
    }
    fn parse_jobs(
        &self,
        jobs: &[Job],
        workers: usize,
        mut consume: impl FnMut(usize, Option<Session>),
    ) {
        // Bound both the queue and simultaneous database images. An oversized
        // database runs alone. JSONL input is read one bounded line at a time.
        let queue = Mutex::new((0usize, 0u64));
        let free = Condvar::new();
        let parse_one = |i: usize| {
            let ((idx, path), v) = &jobs[i];
            std::panic::catch_unwind(|| parse(&self.roots[*idx], path, v))
                .ok()
                .and_then(|r| r.ok())
        };
        thread::scope(|scope| {
            let (tx, rx) = mpsc::sync_channel(workers);
            let mut started = 0;
            if workers > 1 {
                for _ in 0..workers {
                    let (tx, queue, free, parse_one) = (tx.clone(), &queue, &free, &parse_one);
                    if thread::Builder::new()
                        .stack_size(4 << 20)
                        .spawn_scoped(scope, move || {
                            loop {
                                let (i, cost) = {
                                    let mut q = queue.lock().unwrap();
                                    loop {
                                        if self.stopped.load(Relaxed) || q.0 == jobs.len() {
                                            return;
                                        }
                                        let v = &jobs[q.0].1;
                                        let cost = if v.len() > 1 {
                                            v[0].0.saturating_add(v[1].0.saturating_mul(2))
                                        } else {
                                            1
                                        };
                                        if q.1 == 0 || q.1.saturating_add(cost) <= 48 << 20 {
                                            let i = q.0;
                                            q.0 += 1;
                                            q.1 += cost;
                                            break (i, cost);
                                        }
                                        q = free.wait(q).unwrap();
                                    }
                                };
                                let result = parse_one(i);
                                queue.lock().unwrap().1 -= cost;
                                free.notify_all();
                                if tx.send((i, result)).is_err() {
                                    return;
                                }
                            }
                        })
                        .is_ok()
                    {
                        started += 1
                    }
                }
            }
            drop(tx);
            if started == 0 {
                for i in 0..jobs.len() {
                    if self.stopped.load(Relaxed) {
                        break;
                    }
                    consume(i, parse_one(i))
                }
            } else {
                for (i, item) in rx {
                    consume(i, item)
                }
            }
        })
    }
    fn publish(
        &self,
        cache: &Cache,
        indexes: &HashMap<&Path, HashMap<String, String>>,
        report: &V,
        progress: Option<(usize, usize)>,
    ) {
        let mut records = Records::new();
        let mut names = HashMap::new();
        let mut ranks = HashMap::new();
        for ((idx, _), entry) in cache {
            let Some((v, s)) = entry else { continue };
            let rank = (
                !s.stale,
                s.last,
                !s.partial,
                v.as_ref().map_or(0, |v| v[0].1),
            );
            if ranks.get(&s.key).is_some_and(|r| *r >= rank) {
                continue;
            }
            ranks.insert(&s.key, rank);
            records.insert(s.key.clone(), s.clone());
            if !s.origin.is_empty()
                && s.client == "codex"
                && let Some(name) = self.roots[*idx]
                    .root
                    .parent()
                    .and_then(|p| indexes.get(p))
                    .and_then(|m| m.get(&s.origin))
            {
                names.insert(s.key.clone(), name.clone());
            }
        }
        let groups = projects::organize(&records, &names);
        let next = Generation {
            records,
            groups,
            stats: report.clone(),
            progress,
            synced: if progress.is_some() { 0 } else { now() },
        };
        if !self.stopped.load(Relaxed) {
            *self.published.write().unwrap() = Arc::new(next)
        }
    }
    pub fn query(&self, q: &str, refresh: bool, local: bool) -> V {
        if !self.demo && refresh && !self.scanning.load(Relaxed) {
            self.notify()
        }
        let at = now();
        let g = self.current();
        let q = fold(q);
        let words = q.split_whitespace().collect::<Vec<_>>();
        let (ignored, unavailable) = {
            let state = self.state.lock().unwrap();
            (state.ignored.clone(), state.unavailable)
        };
        let mut counts = json!({});
        let mut rows = vec![];
        let mut sorted = g.records.values().collect::<Vec<_>>();
        sorted.sort_by_key(|s| (-s.last, &s.key));
        for s in sorted {
            counts[s.client] = (counts[s.client].as_u64().unwrap_or_default() + 1).into();
            if s.matches(&words, string(&g.groups.info[&s.key]["title"])) {
                rows.push(if local {
                    g.row(s, at, &ignored, self.demo)
                } else {
                    s.summary(at)
                })
            }
        }
        let progress = g
            .progress
            .map(|(done, total)| json!({"done":done,"total":total}));
        json!({"rows":rows,"now":at,"report":g.stats,"counts":counts,"demo":self.demo,"synced":g.synced,
          "scanning":self.scanning.load(Relaxed)||*self.wake.lock().unwrap(),"failed":self.failed.load(Relaxed),"progress":progress,
          "clients":LABELS["clients"],"states":LABELS["states"],"signals":LABELS["signals"],"events":LABELS["events"],"stateUnavailable":unavailable})
    }
    pub fn detail(&self, key: &str, local: bool) -> Option<V> {
        let g = self.current();
        let s = g.records.get(key)?;
        let at = now();
        if !local {
            return Some(report::share(s.summary(at), s.events.iter().copied()));
        }
        let ignored = self.state.lock().unwrap().ignored.clone();
        let row = g.row(s, at, &ignored, self.demo);
        let chain = g.groups.chains[string(&row["chain"])]
            .iter()
            .map(|k| g.row(&g.records[k], at, &ignored, self.demo))
            .collect();
        Some(report::local(s, row, chain))
    }
    pub fn review(&self, key: &str, id: &str, ignore: bool) -> Result<bool> {
        let g = self.published.read().unwrap();
        let Some(s) = g.records.get(key) else {
            return Ok(false);
        };
        let mut state = self.state.lock().unwrap();
        let row = g.row(s, now(), &state.ignored, self.demo);
        if id.is_empty()
            || row["incident"] != id
            || !matches!(string(&row["state"]), "error" | "stalled")
        {
            return Ok(false);
        }
        state.review(id, ignore)?;
        Ok(true)
    }
}
impl Generation {
    fn row(&self, s: &Session, at: i64, ignored: &HashSet<String>, demo: bool) -> V {
        let mut row = s.summary(at);
        row.as_object_mut()
            .unwrap()
            .extend(self.groups.info[&s.key].as_object().unwrap().clone());
        row["folder"] = (!s.cwd.is_empty() && !demo).into();
        let id = if row["attention"] == true {
            local::incident(&row, &s.revision)
        } else {
            String::new()
        };
        let ignored = ignored.contains(&id);
        row["incident"] = id.into();
        row["ignored"] = ignored.into();
        if ignored {
            row["attention"] = false.into()
        }
        row
    }
}
