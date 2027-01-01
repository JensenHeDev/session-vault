//! Opt-in local comparison. No logs, identifiers or paths are printed.
use crate::{
    model::*,
    vault::{self, Vault},
};
use blake2::{Blake2s, Digest, digest::consts::U10};
use serde_json::json;
use std::{
    process::{Command, Stdio},
    time::Instant,
};
#[test]
#[ignore = "reads the current machine's local sources"]
fn local_parity() {
    let v = Vault::new(vault::sources(), false);
    let start = Instant::now();
    v.scan();
    let g = v.current();
    println!("scan ms {}", start.elapsed().as_millis());
    let mut all = json!({});
    for (key, s) in &g.records {
        let mut fields = json!({"source":s.revision,
            "index":format!("{:x}",Blake2s::<U10>::digest(s.index_bytes())),
            "events":digest(&serde_json::to_string(&s.events).unwrap())});
        for (local, scope) in [(false, "share"), (true, "local")] {
            let data = v.detail(key, local).unwrap();
            for (name, value) in data.as_object().unwrap() {
                if name == "row" {
                    for (k, x) in value.as_object().unwrap() {
                        fields[format!("{scope}.{k}")] = digest(&x.to_string()).into()
                    }
                } else {
                    fields[format!("{scope}.{name}")] = digest(&value.to_string()).into()
                }
            }
        }
        all[key] = fields;
    }
    let mut child = Command::new("python")
        .args(["-B", "-m", "tests.native_parity"])
        .stdin(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .unwrap();
    serde_json::to_writer(child.stdin.take().unwrap(), &all).unwrap();
    assert!(
        child.wait().unwrap().success(),
        "aggregate comparison failed"
    );
}
