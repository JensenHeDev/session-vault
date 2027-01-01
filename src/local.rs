//! The only permitted persistent destinations are explicit exports and empty review markers.
use crate::{
    model::*,
    snapshot::{self, Result, parents, plain, require},
};
use chrono::Local;
use serde_json::Value as V;
use std::{
    collections::HashSet,
    env,
    fs::{self, File},
    io::{self, Write},
    path::{Component, Path, PathBuf},
};

pub fn random(n: usize) -> String {
    let mut data = vec![0; n];
    getrandom::fill(&mut data).expect("random source unavailable");
    data.iter().map(|b| format!("{b:02x}")).collect()
}
pub fn incident(row: &V, revision: &str) -> String {
    let mut parts: Vec<_> = [
        "id",
        "state",
        "last",
        "turns",
        "calls",
        "errors",
        "used",
        "compactions",
    ]
    .iter()
    .map(|k| {
        row[*k]
            .as_str()
            .map(str::to_string)
            .unwrap_or_else(|| row[*k].to_string())
    })
    .collect();
    parts.push(revision.into());
    digest(&parts.join("|"))
}
pub fn local(path: &Path) -> io::Result<()> {
    let t = path.to_str().ok_or(io::ErrorKind::InvalidInput)?;
    require(
        path.is_absolute()
            && !t.starts_with("\\\\")
            && !t.starts_with("//")
            && !t.contains('\0')
            && !path.components().any(|p| matches!(p, Component::ParentDir)),
    )?;
    #[cfg(windows)]
    {
        use windows_sys::Win32::Storage::FileSystem::GetDriveTypeW;
        require(
            t.as_bytes().get(1) == Some(&b':')
                && t.as_bytes()[0].is_ascii_alphabetic()
                && !t[2..].contains(':'),
        )?;
        let drive = [t.as_bytes()[0] as u16, 58, 92, 0];
        // SAFETY: drive is a NUL-terminated UTF-16 root, never a UNC path.
        require(unsafe { GetDriveTypeW(drive.as_ptr()) } == 3)?;
        for part in t[2..].split(['\\', '/']) {
            require(!part.ends_with([' ','.'])&&!re!(r"(?i)^(?:con|conin\$|conout\$|nul|prn|aux|com[1-9¹²³]|lpt[1-9¹²³]) *(?:\.|$)").is_match(part))?
        }
    }
    Ok(())
}
pub fn directory(path: &Path) -> io::Result<()> {
    local(path)?;
    parents(path)?;
    let m = path.symlink_metadata()?;
    require(plain(&m) && m.is_dir())
}
fn resolved(path: &Path) -> io::Result<PathBuf> {
    let mut missing = vec![];
    let mut p = path;
    loop {
        match p.canonicalize() {
            Ok(mut real) => {
                for name in missing.into_iter().rev() {
                    real.push(name)
                }
                return Ok(real);
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                missing.push(p.file_name().ok_or(io::ErrorKind::InvalidInput)?);
                p = p.parent().ok_or(io::ErrorKind::InvalidInput)?;
            }
            Err(e) => return Err(e),
        }
    }
}
fn normalized(p: &Path) -> PathBuf {
    if cfg!(windows) {
        p.to_string_lossy()
            .trim_start_matches("\\\\?\\")
            .replace('/', "\\")
            .to_lowercase()
            .into()
    } else {
        p.into()
    }
}
pub fn reveal(path: &Path) -> Result<()> {
    directory(path)?;
    #[cfg(windows)]
    {
        use std::os::windows::ffi::OsStrExt;
        use windows_sys::Win32::UI::Shell::ShellExecuteW;
        let path: Vec<_> = path.as_os_str().encode_wide().chain([0]).collect();
        let verb: Vec<_> = "explore\0".encode_utf16().collect();
        // SAFETY: both strings are terminated and the directory has been validated.
        let rc = unsafe {
            ShellExecuteW(
                std::ptr::null_mut(),
                verb.as_ptr(),
                path.as_ptr(),
                std::ptr::null(),
                std::ptr::null(),
                1,
            )
        };
        require(rc as isize > 32)?;
    }
    #[cfg(unix)]
    std::process::Command::new(if cfg!(target_os = "macos") {
        "open"
    } else {
        "xdg-open"
    })
    .arg(path)
    .spawn()?;
    Ok(())
}
fn valid(id: &str) -> bool {
    id.len() == 20
        && id
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
}
fn marker(path: &Path) -> io::Result<()> {
    require(snapshot::info(path)?.0 == 0)
}
pub fn setting(name: &str, default: PathBuf) -> PathBuf {
    env::var_os(name)
        .filter(|p| !p.is_empty())
        .map(PathBuf::from)
        .unwrap_or(default)
}
pub struct State {
    pub home: PathBuf,
    pub blocked: Vec<PathBuf>,
    pub demo: bool,
    pub ignored: HashSet<String>,
    pub unavailable: bool,
}
impl State {
    pub fn new(blocked: Vec<PathBuf>, demo: bool) -> Self {
        let home = env::home_dir().unwrap_or_default();
        let home = if cfg!(windows) {
            setting("LOCALAPPDATA", home.join("AppData/Local")).join("SessionVault")
        } else {
            home.join(".local/state/session-vault")
        };
        Self {
            home,
            blocked,
            demo,
            ignored: HashSet::new(),
            unavailable: false,
        }
    }
    pub fn isolated(&self, path: &Path) -> io::Result<()> {
        local(path)?;
        let targets = [normalized(path), normalized(&resolved(path)?)];
        for root in &self.blocked {
            let root = std::path::absolute(root)?;
            local(&root)?;
            let base = root.parent().ok_or(io::ErrorKind::InvalidInput)?;
            for b in [
                normalized(base),
                normalized(&resolved(base)?),
                normalized(&resolved(&root)?),
            ] {
                require(
                    !targets
                        .iter()
                        .any(|t| t.starts_with(&b) || b.starts_with(t)),
                )?;
            }
        }
        Ok(())
    }
    pub fn profile(&self) -> Result<tempfile::TempDir> {
        let parent = setting("TEMP", setting("TMP", env::temp_dir()));
        directory(&parent)?;
        let prefix = format!("session-vault-{}", random(12));
        self.isolated(&parent.join(&prefix))?;
        let profile = tempfile::Builder::new()
            .prefix(&prefix)
            .tempdir_in(parent)?;
        self.isolated(profile.path())?;
        Ok(profile)
    }
    pub fn folder(&self, name: &str, create: bool) -> io::Result<PathBuf> {
        require(matches!(name, "reviewed" | "exports"))?;
        let path = self.home.join(name);
        self.isolated(&path)?;
        for part in path.ancestors().collect::<Vec<_>>().into_iter().rev() {
            match directory(part) {
                Ok(()) => (),
                Err(e) if create && e.kind() == io::ErrorKind::NotFound => {
                    match fs::create_dir(part) {
                        Ok(()) => (),
                        Err(e) if e.kind() == io::ErrorKind::AlreadyExists => (),
                        Err(e) => return Err(e),
                    }
                    directory(part)?;
                }
                Err(e) => return Err(e),
            }
        }
        self.isolated(&path)?;
        Ok(path)
    }
    pub fn reload(&mut self) {
        if self.demo {
            return;
        }
        self.ignored.clear();
        self.unavailable = false;
        match self.folder("reviewed", false).and_then(fs::read_dir) {
            Ok(list) => {
                for entry in list {
                    let Ok(e) = entry else {
                        self.unavailable = true;
                        continue;
                    };
                    let name = e.file_name();
                    let Some(id) = name
                        .to_str()
                        .and_then(|n| n.strip_suffix(".ack"))
                        .filter(|n| valid(n))
                    else {
                        continue;
                    };
                    if marker(&e.path()).is_ok() {
                        self.ignored.insert(id.into());
                    } else {
                        self.unavailable = true
                    }
                }
            }
            Err(e) => self.unavailable = e.kind() != io::ErrorKind::NotFound,
        }
    }
    pub fn review(&mut self, id: &str, ignore: bool) -> Result<()> {
        require(valid(id))?;
        if !self.demo {
            let path = self.folder("reviewed", true)?.join(format!("{id}.ack"));
            if ignore {
                match File::create_new(&path) {
                    Ok(_) => (),
                    Err(e) if e.kind() == io::ErrorKind::AlreadyExists => marker(&path)?,
                    Err(e) => return Err(e.into()),
                }
            } else {
                match marker(&path) {
                    Ok(()) => fs::remove_file(path)?,
                    Err(e) if e.kind() == io::ErrorKind::NotFound => (),
                    Err(e) => return Err(e.into()),
                }
            }
        }
        if ignore {
            self.ignored.insert(id.into());
        } else {
            self.ignored.remove(id);
        }
        Ok(())
    }
    pub fn save(&self, text: &str, share: bool) -> Result<String> {
        let folder = self.folder("exports", true)?;
        let name = format!(
            "{}-{}-{}.md",
            if share { "share" } else { "local" },
            Local::now().format("%Y%m%d-%H%M%S"),
            random(3)
        );
        let path = folder.join(&name);
        let mut file = File::create_new(&path)?;
        if let Err(e) = file.write_all(text.as_bytes()).and_then(|_| file.flush()) {
            drop(file);
            let _ = fs::remove_file(path);
            return Err(e.into());
        }
        Ok(name)
    }
}
