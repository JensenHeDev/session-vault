//! Static allowlist, same-origin POSTs only. Never log bodies, paths, or errors.
use crate::{local, model::*, snapshot::Result, vault::Vault};
use axum::{
    Router,
    body::{Body, to_bytes},
    extract::{Request, State},
    http::{HeaderMap, Method, StatusCode as Status, header::*},
    response::{IntoResponse, Response},
};
use serde_json::{Value as V, json};
use sha2::{Digest, Sha256};
use std::{path::Path, sync::Arc, time::Duration};

pub struct Server {
    pub vault: Arc<Vault>,
    pub host: String,
    pub access: String,
}
impl Server {
    pub fn router(self) -> Router {
        Router::new().fallback(serve).with_state(Arc::new(self))
    }
    fn post(&self, path: &str, body: &V, origin: bool) -> Result<(Status, V)> {
        let v = &self.vault;
        let key = body["id"].as_str();
        let local = body["mode"] == "local";
        let bad = |status| Ok((status, V::Null));
        let data = match path {
            "/api/query" => {
                let q = match body.get("q") {
                    None => "",
                    Some(V::String(q)) if q.chars().count() <= 200 => q,
                    _ => return bad(Status::BAD_REQUEST),
                };
                v.query(q, body["refresh"] == true, local)
            }
            "/api/detail" if key.is_some() => {
                let Some(data) = v.detail(key.unwrap(), local) else {
                    return bad(Status::NOT_FOUND);
                };
                data
            }
            _ if !origin => return bad(Status::FORBIDDEN),
            "/api/exports" if body.as_object().unwrap().is_empty() => {
                let folder = v.state.lock().unwrap().folder("exports", false)?;
                local::reveal(&folder)?;
                json!({})
            }
            _ if key.is_none() => return bad(Status::BAD_REQUEST),
            "/api/review" if body["ignore"].is_boolean() => {
                if !v.review(
                    key.unwrap(),
                    string(&body["incident"]),
                    body["ignore"] == true,
                )? {
                    return bad(Status::CONFLICT);
                }
                json!({})
            }
            "/api/folder" if body.as_object().unwrap().len() == 1 => {
                let g = v.current();
                let s = g
                    .records
                    .get(key.unwrap())
                    .filter(|s| !s.stale && !v.demo)
                    .ok_or("invalid folder")?;
                local::reveal(Path::new(&s.cwd))?;
                json!({})
            }
            "/api/save" if local || body["mode"] == "share" => {
                let Some(report) = v.detail(key.unwrap(), local) else {
                    return bad(Status::CONFLICT);
                };
                let text = string(&report["markdown"]);
                if body["last"] != report["row"]["last"]
                    || report["row"]["flags"]
                        .as_array()
                        .unwrap()
                        .iter()
                        .any(|f| f == "stale")
                    || body["preview"] != format!("{:x}", Sha256::digest(text.as_bytes()))
                {
                    return bad(Status::CONFLICT);
                }
                json!({"name":v.state.lock().unwrap().save(text,!local)?})
            }
            _ => return bad(Status::NOT_FOUND),
        };
        Ok((Status::OK, data))
    }
}

fn single(headers: &HeaderMap, name: &str, value: &str, optional: bool) -> bool {
    let mut all = headers.get_all(name).iter();
    let Some(first) = all.next() else {
        return optional;
    };
    first == value && all.next().is_none()
}
fn asset(path: &str) -> Response {
    let (mime, body) = match path {
        "/" => ("text/html", include_str!("../session_vault/web/index.html")),
        "/style.css" => ("text/css", include_str!("../session_vault/web/style.css")),
        "/app.js" => (
            "text/javascript",
            include_str!("../session_vault/web/app.js"),
        ),
        "/report.js" => (
            "text/javascript",
            include_str!("../session_vault/web/report.js"),
        ),
        "/icons.js" => (
            "text/javascript",
            include_str!("../session_vault/web/icons.js"),
        ),
        "/mark.svg" => (
            "image/svg+xml",
            include_str!("../session_vault/web/mark.svg"),
        ),
        _ => return Status::NOT_FOUND.into_response(),
    };
    ([(CONTENT_TYPE, format!("{mime}; charset=utf-8"))], body).into_response()
}
pub(crate) async fn serve(State(server): State<Arc<Server>>, req: Request) -> Response {
    let mut response = handle(server, req)
        .await
        .unwrap_or_else(IntoResponse::into_response);
    for (key, value) in [
        ("cache-control", "no-store"),
        ("x-content-type-options", "nosniff"),
        ("x-frame-options", "DENY"),
        ("cross-origin-resource-policy", "same-origin"),
        ("referrer-policy", "no-referrer"),
        (
            "content-security-policy",
            "default-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'",
        ),
    ] {
        response
            .headers_mut()
            .insert(key, HeaderValue::from_static(value));
    }
    response
}
async fn handle(server: Arc<Server>, req: Request) -> std::result::Result<Response, Status> {
    let (parts, body) = req.into_parts();
    let h = &parts.headers;
    let path = parts.uri.path_and_query().map_or("", |p| p.as_str());
    let local = single(h, "host", &server.host, false)
        && single(h, "origin", &format!("http://{}", server.host), true);
    if parts.method == Method::GET {
        return if local {
            Ok(asset(path))
        } else {
            Err(Status::FORBIDDEN)
        };
    }
    if parts.method != Method::POST {
        return Err(Status::METHOD_NOT_ALLOWED);
    }
    let raw = tokio::time::timeout(Duration::from_secs(8), to_bytes(body, 8192))
        .await
        .map_err(|_| Status::REQUEST_TIMEOUT)?;
    if !local
        || !single(h, "x-session-vault", "1", false)
        || !single(h, "sec-fetch-site", "same-origin", true)
        || !server.access.is_empty() && !single(h, "x-vault-access", &server.access, false)
    {
        return Err(Status::FORBIDDEN);
    }
    if !h
        .get(CONTENT_TYPE)
        .and_then(|x| x.to_str().ok())
        .is_some_and(|t| {
            t.split(';')
                .next()
                .unwrap_or("")
                .trim()
                .eq_ignore_ascii_case("application/json")
        })
    {
        return Err(Status::UNSUPPORTED_MEDIA_TYPE);
    }
    let raw = raw.map_err(|_| Status::PAYLOAD_TOO_LARGE)?;
    if raw.is_empty() || raw.len() > 4096 || !h.contains_key(CONTENT_LENGTH) {
        return Err(Status::PAYLOAD_TOO_LARGE);
    }
    let body = serde_json::from_slice::<V>(&raw)
        .ok()
        .filter(V::is_object)
        .ok_or(Status::BAD_REQUEST)?;
    let path = path.to_string();
    let origin = h.contains_key(ORIGIN);
    tokio::task::spawn_blocking(move || {
        let (status, data) = server
            .post(&path, &body, origin)
            .map_err(|_| Status::UNPROCESSABLE_ENTITY)?;
        if !status.is_success() {
            return Err(status);
        }
        Ok((
            [(CONTENT_TYPE, "application/json; charset=utf-8")],
            Body::from(serde_json::to_vec(&data).map_err(|_| Status::INTERNAL_SERVER_ERROR)?),
        )
            .into_response())
    })
    .await
    .map_err(|_| Status::INTERNAL_SERVER_ERROR)?
}
