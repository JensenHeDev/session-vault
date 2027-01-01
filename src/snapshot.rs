//! Refuse aliases before reading. SQLite receives only an owned memory image.
use rusqlite::{Connection, ffi, limits::Limit, serialize::OwnedData};
use std::{
    collections::HashMap,
    fs::{self, File, OpenOptions},
    io::{self, Read},
    path::{Path, PathBuf},
    ptr::NonNull,
};
pub type Result<T> = std::result::Result<T, Box<dyn std::error::Error + Send + Sync>>;
pub fn require(ok: bool) -> io::Result<()> {
    if ok {
        Ok(())
    } else {
        Err(io::Error::other("snapshot rejected"))
    }
}

pub fn plain(m: &fs::Metadata) -> bool {
    #[cfg(windows)]
    {
        use std::os::windows::fs::MetadataExt;
        if m.file_attributes() & 0x400 != 0 {
            return false;
        }
    }
    !m.is_symlink()
}
pub fn parents(path: &Path) -> io::Result<()> {
    for p in path
        .ancestors()
        .skip(1)
        .collect::<Vec<_>>()
        .into_iter()
        .rev()
    {
        let m = p.symlink_metadata()?;
        require(plain(&m) && m.is_dir())?;
    }
    Ok(())
}

#[derive(Debug, Default, Copy, Clone, PartialEq, Eq)]
pub struct Sig(pub u64, pub i128, pub u128);
pub type Version = Vec<Sig>;
pub fn signature(file: &File) -> io::Result<Sig> {
    let m = file.metadata()?;
    require(m.is_file() && plain(&m))?;
    #[cfg(windows)]
    {
        use std::os::windows::{fs::MetadataExt, io::AsRawHandle};
        use windows_sys::Win32::Storage::FileSystem::*;
        let mut info = BY_HANDLE_FILE_INFORMATION::default();
        let mut id = FILE_ID_INFO::default();
        // SAFETY: the borrowed handle stays open and the outputs have API-defined sizes.
        unsafe {
            require(
                GetFileInformationByHandle(file.as_raw_handle(), &mut info) != 0
                    && info.nNumberOfLinks == 1,
            )?;
            require(
                GetFileInformationByHandleEx(
                    file.as_raw_handle(),
                    FileIdInfo,
                    (&mut id as *mut FILE_ID_INFO).cast(),
                    size_of::<FILE_ID_INFO>() as u32,
                ) != 0,
            )?;
        }
        Ok(Sig(
            m.len(),
            (m.last_write_time() as i128 - 116444736000000000) * 100,
            u128::from_le_bytes(id.FileId.Identifier),
        ))
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        require(m.nlink() == 1)?;
        Ok(Sig(
            m.len(),
            m.mtime() as i128 * 1_000_000_000 + m.mtime_nsec() as i128,
            m.ino() as u128,
        ))
    }
}
fn open(path: &Path) -> io::Result<File> {
    let m = path.symlink_metadata()?;
    require(plain(&m) && m.is_file())?;
    let mut opts = OpenOptions::new();
    opts.read(true);
    #[cfg(windows)]
    {
        use std::os::windows::fs::OpenOptionsExt;
        opts.custom_flags(windows_sys::Win32::Storage::FileSystem::FILE_FLAG_OPEN_REPARSE_POINT);
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::OpenOptionsExt;
        opts.custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK);
    }
    opts.open(path)
}
pub fn info(path: &Path) -> io::Result<Sig> {
    signature(&open(path)?)
}
pub fn side(path: &Path, suffix: &str) -> PathBuf {
    let mut s = path.as_os_str().to_owned();
    s.push(suffix);
    s.into()
}
pub fn version(path: &Path) -> io::Result<Version> {
    parents(path)?;
    let mut v = vec![info(path)?];
    if path
        .extension()
        .is_some_and(|e| e.eq_ignore_ascii_case("db"))
    {
        for suffix in ["-wal", "-journal"] {
            match info(&side(path, suffix)) {
                Ok(sig) => v.push(sig),
                Err(e) if e.kind() == io::ErrorKind::NotFound => v.push(Sig::default()),
                Err(e) => return Err(e),
            }
        }
    }
    Ok(v)
}
pub fn checked<T>(
    path: &Path,
    expected: Sig,
    read: impl FnOnce(&mut File) -> Result<T>,
) -> Result<T> {
    parents(path)?;
    let mut file = open(path)?;
    require(signature(&file)? == expected)?;
    let value = read(&mut file)?;
    parents(path)?;
    require(signature(&file)? == expected && info(path)? == expected)?;
    Ok(value)
}
fn word(buf: &[u8], i: usize) -> u32 {
    u32::from_be_bytes(buf[i..i + 4].try_into().unwrap())
}
fn sum(bytes: &[u8], big: bool, (mut a, mut b): (u32, u32)) -> (u32, u32) {
    for chunk in bytes.as_chunks::<8>().0 {
        let n = |offset| {
            let x = word(chunk, offset);
            if big { x } else { x.swap_bytes() }
        };
        a = a.wrapping_add(n(0)).wrapping_add(b);
        b = b.wrapping_add(n(4)).wrapping_add(a);
    }
    (a, b)
}
const LIVE: usize = 128 << 20;
fn overlay(image: &mut Vec<u8>, wal: &mut File, size: usize) -> Result<()> {
    let mut header = [0; 32];
    wal.read_exact(&mut header)?;
    let magic = word(&header, 0);
    let page = word(&header, 8) as usize;
    require(
        matches!(magic, 0x377f0682 | 0x377f0683)
            && word(&header, 4) == 3007000
            && (512..=65536).contains(&page)
            && page.is_power_of_two()
            && size >= 32
            && (size - 32).is_multiple_of(page + 24),
    )?;
    require(
        image.is_empty()
            || (image.len().is_multiple_of(page)
                && u16::from_be_bytes([image[16], image[17]]) as usize
                    == if page == 65536 { 1 } else { page }),
    )?;
    let big = magic == 0x377f0683;
    let mut pair = sum(&header[..24], big, (0, 0));
    require(pair == (word(&header, 24), word(&header, 28)))?;
    let mut pending = HashMap::new();
    let mut frame = vec![0; 24 + page];
    for _ in 0..(size - 32) / (24 + page) {
        wal.read_exact(&mut frame)?;
        if frame[8..16] != header[16..24] {
            break;
        }
        pair = sum(&frame[24..], big, sum(&frame[..8], big, pair));
        require(pair == (word(&frame, 16), word(&frame, 20)))?;
        let (idx, end) = (word(&frame, 0) as usize, word(&frame, 4) as usize);
        require(idx != 0 && idx.max(end) <= LIVE / page)?;
        pending.insert(idx, frame[24..].to_vec());
        if end > 0 {
            image.resize(end * page, 0);
            for (i, bytes) in pending.drain() {
                if i <= end {
                    image[(i - 1) * page..i * page].copy_from_slice(&bytes)
                }
            }
        }
    }
    Ok(())
}
// Use SQLite's allocator for the final image. Establish RAII ownership before
// any fallible reads, so short reads and cancellations free the allocation.
fn image(size: usize, fill: impl FnOnce(&mut [u8]) -> Result<()>) -> Result<OwnedData> {
    require(size >= 100)?;
    // SAFETY: sqlite3_malloc64 returns size bytes owned solely by OwnedData.
    // Initialize them before lending a mutable slice to the reader.
    unsafe {
        let ptr =
            NonNull::new(ffi::sqlite3_malloc64(size as u64).cast::<u8>()).ok_or("no memory")?;
        let owned = OwnedData::from_raw_nonnull(ptr, size);
        ptr.as_ptr().write_bytes(0, size);
        let data = std::slice::from_raw_parts_mut(ptr.as_ptr(), size);
        fill(data)?;
        require(&data[..16] == b"SQLite format 3\0")?;
        data[18..20].copy_from_slice(&[1, 1]);
        Ok(owned)
    }
}
pub fn database(path: &Path, v: &Version) -> Result<Connection> {
    let (main, wal, journal) = (v[0], v[1], v[2]);
    require(journal.0 == 0)?;
    let data = if wal.0 == 0 {
        require(main.0 <= 256 << 20)?;
        checked(path, main, |f| {
            image(main.0 as usize, |buf| Ok(f.read_exact(buf)?))
        })?
    } else {
        require(main.0.saturating_add(wal.0) <= LIVE as u64)?;
        let mut data = vec![0; main.0 as usize];
        checked(path, main, |f| Ok(f.read_exact(&mut data)?))?;
        checked(&side(path, "-wal"), wal, |f| {
            overlay(&mut data, f, wal.0 as usize)
        })?;
        image(data.len(), |buf| {
            buf.copy_from_slice(&data);
            Ok(())
        })?
    };
    let mut db = Connection::open_in_memory()?;
    db.deserialize("main", data, true)?;
    db.execute_batch("PRAGMA trusted_schema=OFF;PRAGMA temp_store=MEMORY;PRAGMA query_only=ON;")?;
    db.set_limit(Limit::SQLITE_LIMIT_LENGTH, 16 << 20)?;
    Ok(db)
}
