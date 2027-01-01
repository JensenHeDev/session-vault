use crate::{
    local,
    server::{Server, serve},
    vault::Vault,
};
use axum::{
    body::{Body, to_bytes},
    extract::{Request, State},
    http::StatusCode,
};
use serde_json::{Value as V, json};
use sha2::{Digest, Sha256};
use std::sync::Arc;

struct Client {
    server: Arc<Server>,
    rt: tokio::runtime::Runtime,
    dir: tempfile::TempDir,
}
impl Client {
    fn new() -> Self {
        let dir = tempfile::tempdir().unwrap();
        let vault = Arc::new(Vault::new(vec![], true));
        vault.state.lock().unwrap().home = dir.path().to_owned();
        Self {
            dir,
            server: Arc::new(Server {
                vault,
                host: "127.0.0.1:8765".into(),
                access: local::random(32),
            }),
            rt: tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
                .unwrap(),
        }
    }
    fn request(&self, path: &str, body: &str, omit: &str) -> (StatusCode, V) {
        let mut req = Request::builder()
            .method(if body.is_empty() { "GET" } else { "POST" })
            .uri(path)
            .header("Content-Length", body.len());
        for (k, v) in [
            ("Host", self.server.host.as_str()),
            ("X-Session-Vault", "1"),
            ("X-Vault-Access", &self.server.access),
            ("Origin", "http://127.0.0.1:8765"),
            ("Content-Type", "application/json"),
        ] {
            if k != omit {
                req = req.header(k, v)
            }
        }
        if omit == "cross" {
            req = req.header("Sec-Fetch-Site", "cross-site")
        }
        if omit == "extra" {
            req = req.header("Host", "example.invalid")
        }
        let response = self.rt.block_on(serve(
            State(self.server.clone()),
            req.body(Body::from(body.to_string())).unwrap(),
        ));
        assert_eq!(response.headers()["cache-control"], "no-store");
        assert_eq!(response.headers()["x-frame-options"], "DENY");
        let status = response.status();
        let raw = self
            .rt
            .block_on(to_bytes(response.into_body(), 4 << 20))
            .unwrap();
        (status, serde_json::from_slice(&raw).unwrap_or_default())
    }
    fn post(&self, path: &str, v: V) -> (StatusCode, V) {
        self.request(path, &v.to_string(), "")
    }
}
#[test]
fn static_allowlist_and_private_origin_checks() {
    let c = Client::new();
    for p in [
        "/",
        "/app.js",
        "/style.css",
        "/report.js",
        "/icons.js",
        "/mark.svg",
    ] {
        assert_eq!(c.request(p, "", "").0, 200)
    }
    assert_eq!(c.request("/src/main.rs", "", "").0, 404);
    for omit in [
        "Host",
        "X-Session-Vault",
        "X-Vault-Access",
        "cross",
        "extra",
    ] {
        assert_eq!(c.request("/api/query", "{}", omit).0, 403)
    }
    assert_eq!(c.request("/api/save", "{}", "Origin").0, 403);
    assert_eq!(c.request("/api/query", "{}", "Content-Type").0, 415);
    assert_eq!(c.request("/api/query", &"x".repeat(4097), "").0, 413);
    assert_eq!(c.post("/api/query", json!({"q":"a".repeat(201)})).0, 400);
    assert_eq!(c.post("/api/query", json!([])).0, 400);
    assert_eq!(c.post("/api/detail", json!({"id":"missing"})).0, 404)
}
#[test]
fn preview_hash_and_mode_bound_exports() {
    let c = Client::new();
    let (_, q) = c.post("/api/query", json!({"q":"database","mode":"local"}));
    assert_eq!(q["rows"].as_array().unwrap().len(), 4);
    let row = &q["rows"][0];
    let (_, share) = c.post("/api/detail", json!({"id":row["id"],"mode":"share"}));
    assert!(!share.to_string().contains("Atlas"));
    let mut body = json!({"id":row["id"],"last":row["last"],"mode":"share"});
    assert_eq!(c.post("/api/save", body.clone()).0, 409);
    let text = share["markdown"].as_str().unwrap();
    body["preview"] = format!("{:x}", Sha256::digest(text)).into();
    let (status, output) = c.post("/api/save", body.clone());
    assert_eq!(status, 200);
    let file = c
        .dir
        .path()
        .join("exports")
        .join(output["name"].as_str().unwrap());
    assert_eq!(std::fs::read_to_string(file).unwrap(), text);
    body["mode"] = "local".into();
    assert_eq!(c.post("/api/save", body).0, 409)
}
