use crate::{
    evidence::{Tools, problem},
    model::*,
    snapshot::Result,
};
use percent_encoding::percent_decode_str;
use rusqlite::{Connection, types::ValueRef};
use serde_json::Value as V;

enum Field<'a> {
    Number(u64),
    Bytes(&'a [u8]),
}
fn var(data: &mut &[u8]) -> Result<u64> {
    let mut n = 0;
    for shift in (0..70).step_by(7) {
        let (&b, next) = data.split_first().ok_or("short field")?;
        *data = next;
        if shift == 63 && b > 1 {
            break;
        }
        n |= u64::from(b & 127) << shift;
        if b < 128 {
            return Ok(n);
        }
    }
    Err("invalid integer".into())
}
fn field(mut data: &[u8], tag: u64) -> Result<Option<Field<'_>>> {
    while !data.is_empty() {
        let key = var(&mut data)?;
        if key < 8 {
            return Err("invalid tag".into());
        }
        let value = match key & 7 {
            0 => Field::Number(var(&mut data)?),
            wire => {
                let n = match wire {
                    1 => 8,
                    2 => usize::try_from(var(&mut data)?)?,
                    5 => 4,
                    _ => return Err("invalid wire".into()),
                };
                let (bytes, next) = data.split_at_checked(n).ok_or("truncated")?;
                data = next;
                Field::Bytes(bytes)
            }
        };
        if key >> 3 == tag {
            return Ok(Some(value));
        }
    }
    Ok(None)
}
fn bytes(data: &[u8], tag: u64) -> Result<Option<&[u8]>> {
    match field(data, tag)? {
        Some(Field::Bytes(b)) => Ok(Some(b)),
        None => Ok(None),
        _ => Err("invalid data".into()),
    }
}
fn extract(kind: i64, payload: &[u8]) -> Result<&str> {
    let request = bytes(payload, if kind == 15 { 20 } else { 19 })?.ok_or("missing payload")?;
    let mut text = bytes(request, if kind == 15 { 1 } else { 2 })?.unwrap_or_default();
    if kind == 14
        && text.is_empty()
        && let Some(inner) = bytes(request, 3)?
    {
        text = bytes(inner, 1)?.unwrap_or_default()
    }
    Ok(std::str::from_utf8(text)?)
}
fn location(blob: &[u8]) -> Option<String> {
    let uri = bytes(blob, 7)
        .ok()?
        .or_else(|| bytes(bytes(blob, 1).ok()??, 1).ok().flatten())?;
    let uri = std::str::from_utf8(uri).ok()?.strip_prefix("file://")?;
    if !uri.starts_with('/') {
        return None;
    }
    let path = percent_decode_str(uri.split(['?', '#']).next()?)
        .decode_utf8()
        .ok()?;
    if path.starts_with("//")
        || path.contains(['\0', '\r', '\n'])
        || path.split(['\\', '/']).any(|p| p == "..")
        || clean(&path) != path
    {
        return None;
    }
    let path = if cfg!(windows) && path.as_bytes().get(2) == Some(&b':') {
        &path[1..]
    } else {
        &path
    };
    Some(
        std::path::Path::new(path)
            .components()
            .collect::<std::path::PathBuf>()
            .to_string_lossy()
            .into(),
    )
}
fn exists(db: &Connection, table: &str) -> rusqlite::Result<bool> {
    db.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_master WHERE name=? AND type='table')",
        [table],
        |row| row.get(0),
    )
}
fn workspace(db: &Connection) -> rusqlite::Result<String> {
    if exists(db, "trajectory_metadata_blob")? {
        let mut stmt = db.prepare("SELECT data FROM trajectory_metadata_blob LIMIT 1")?;
        if let Some(row) = stmt.query([])?.next()?
            && let ValueRef::Blob(b) = row.get_ref(0)?
        {
            return Ok(location(b).unwrap_or_default());
        }
    }
    Ok(String::new())
}
fn tool(meta: &[u8]) -> Result<(String, V)> {
    let Some(desc) = bytes(meta, 4)? else {
        return Ok((String::new(), V::Null));
    };
    let read = |tag| -> Result<String> {
        Ok(String::from_utf8_lossy(bytes(desc, tag)?.unwrap_or_default()).into_owned())
    };
    Ok((read(2)?, V::from(read(3)?)))
}
pub fn parse(s: &mut Session, db: &Connection) -> Result<()> {
    if !exists(db, "steps")? {
        return Err("missing steps".into());
    }
    match workspace(db) {
        Ok(path) => s.cwd = path,
        Err(_) => s.partial = true,
    }
    let mut tools = Tools::default();
    let mut stmt = db.prepare(
        "SELECT step_type,status,substr(error_details,1,8192),metadata,
        CASE WHEN step_type IN (14,15) THEN step_payload END FROM steps ORDER BY idx",
    )?;
    let mut rows = stmt.query([])?;
    let mut index = 0;
    while let Some(row) = rows.next()? {
        let kind = row.get::<_, i64>(0).unwrap_or(-1);
        let status = row.get::<_, i64>(1).unwrap_or(-1);
        let error = match row.get_ref(2)? {
            ValueRef::Text(b) | ValueRef::Blob(b) => b,
            _ => &[][..],
        };
        let meta = row.get_ref(3)?.as_blob().unwrap_or_default();
        let at = match bytes(meta, 1)
            .ok()
            .flatten()
            .and_then(|b| field(b, 1).ok().flatten())
        {
            Some(Field::Number(n)) => valid_time(n as i64),
            _ => 0,
        };
        if at == 0 {
            s.partial = true
        }
        if matches!(kind, 14 | 15) {
            match extract(kind, row.get_ref(4)?.as_blob().unwrap_or_default()) {
                Ok(text) => s.text(Some(at), text, kind == 14),
                Err(_) => s.partial = true,
            }
        }
        if kind == 132 {
            let id = index.to_string();
            let (name, args) = tool(meta).unwrap_or_else(|_| {
                s.partial = true;
                Default::default()
            });
            tools.call(s, at, &id, &name, &args);
            if status == 3 && error.is_empty() {
                tools.result(s, at, &id, &V::Null, false, false)
            } else if matches!(status, 6 | 7) || !error.is_empty() {
                tools.active.remove(&id);
            }
        } else {
            s.event(
                at,
                match kind {
                    14 => "user",
                    15 => "reply",
                    _ => "step",
                },
            )
        }
        if status == 6 {
            s.event(at, "aborted")
        } else if !error.is_empty() || status == 7 {
            let text = String::from_utf8_lossy(error);
            let hidden = matches!(row.get_ref(2)?, ValueRef::Blob(_))
                && text.chars().any(|c| c.is_control() && !c.is_whitespace());
            problem(s, at, &V::from(if hidden { "" } else { &text }))
        } else {
            s.state = match status {
                3 if kind == 15 => "idle",
                1..=3 => "running",
                _ => "unknown",
            }
        }
        index += 1;
    }
    tools.finish(s);
    Ok(())
}
