//! HTTP route dispatch, strict CORS lock, Bearer SHA-256 auth, SSE framing,
//! PMTiles HTTP Range, and Home Assistant verbatim envelope serving.

use std::fs::File;
use std::io::{Read, Seek, SeekFrom, Write};
use std::net::TcpStream;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::Arc;

use situareness_core::json::Json;
use situareness_store::pmtiles::{
    content_range, parse_range, unsatisfied_content_range, RangeError,
};

use crate::auth::PairError;
use crate::http::{extract_json_string_field, HttpRequest, HttpResponse};
use crate::state::{read_ram_mb, read_temp_c, SharedState};

/// Outcome of handling an HTTP request.
pub enum RouteOutcome {
    Response(HttpResponse),
    /// SSE stream was already written directly to the socket.
    Streamed,
}

/// Handle a single HTTP request on `stream`.
pub fn handle_request(
    req: &HttpRequest,
    state: &SharedState,
    stream: &mut TcpStream,
    shutdown: &Arc<AtomicBool>,
) -> std::io::Result<RouteOutcome> {
    // 1. Strict CORS lock: if Origin header is present, it MUST match chrome-extension://<EXTENSION_ID>.
    let cors_origin = match check_cors(req, state) {
        Ok(origin) => origin,
        Err(resp) => return Ok(RouteOutcome::Response(resp)),
    };

    // Handle CORS preflight cleanly for matching origin.
    if req.method == "OPTIONS" {
        let mut resp = HttpResponse::empty(204, "No Content")
            .with_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            .with_header(
                "Access-Control-Allow-Headers",
                "Authorization, Content-Type, Range",
            )
            .with_header("Access-Control-Max-Age", "600");
        if let Some(ref o) = cors_origin {
            resp = resp
                .with_header("Access-Control-Allow-Origin", o.as_str())
                .with_header("Vary", "Origin");
        }
        return Ok(RouteOutcome::Response(resp));
    }

    // 2. Public routes (unauthenticated).
    if req.method == "GET" && req.path == "/api/v1/health" {
        let resp = attach_cors(handle_health(state), cors_origin.as_deref());
        return Ok(RouteOutcome::Response(resp));
    }
    if req.method == "POST" && req.path == "/api/v1/pair" {
        let resp = attach_cors(handle_pair(req, state), cors_origin.as_deref());
        return Ok(RouteOutcome::Response(resp));
    }

    // 3. Protected routes require valid Bearer token verified by constant-time SHA-256 comparison.
    if is_protected_path(&req.path) {
        let authorized = {
            let guard = state.lock().unwrap();
            req.bearer_token()
                .map(|t| guard.auth.verify_bearer(t))
                .unwrap_or(false)
        };
        if !authorized {
            let resp = HttpResponse::error_json(401, "Unauthorized", "missing or invalid bearer token")
                .with_header("WWW-Authenticate", "Bearer");
            return Ok(RouteOutcome::Response(attach_cors(resp, cors_origin.as_deref())));
        }
    }

    // 4. Protected route dispatch.
    match (req.method.as_str(), req.path.as_str()) {
        ("GET", "/api/v1/events") => {
            let resp = handle_events(state);
            Ok(RouteOutcome::Response(attach_cors(resp, cors_origin.as_deref())))
        }
        ("GET", "/api/v1/stream") => {
            handle_sse_stream(state, stream, cors_origin.as_deref(), shutdown)?;
            Ok(RouteOutcome::Streamed)
        }
        ("GET", "/api/v1/cameras") => {
            let resp = handle_cameras(state);
            Ok(RouteOutcome::Response(attach_cors(resp, cors_origin.as_deref())))
        }
        ("GET", "/api/v1/rf/status") => {
            let resp = handle_rf_status(state);
            Ok(RouteOutcome::Response(attach_cors(resp, cors_origin.as_deref())))
        }
        ("GET", "/api/v1/ha/envelopes") => {
            let resp = handle_ha_envelopes(state);
            Ok(RouteOutcome::Response(attach_cors(resp, cors_origin.as_deref())))
        }
        ("GET", "/tiles/basemap.pmtiles") => {
            let resp = handle_pmtiles(req, state);
            Ok(RouteOutcome::Response(attach_cors(resp, cors_origin.as_deref())))
        }
        ("GET", path) if path.starts_with("/api/v1/rf/clips/") => {
            let resp = handle_rf_clip(path, state);
            Ok(RouteOutcome::Response(attach_cors(resp, cors_origin.as_deref())))
        }
        _ => {
            let resp = HttpResponse::error_json(404, "Not Found", "route not found");
            Ok(RouteOutcome::Response(attach_cors(resp, cors_origin.as_deref())))
        }
    }
}

fn is_protected_path(path: &str) -> bool {
    matches!(
        path,
        "/api/v1/events"
            | "/api/v1/stream"
            | "/api/v1/cameras"
            | "/api/v1/rf/status"
            | "/api/v1/ha/envelopes"
    ) || path.starts_with("/api/v1/rf/clips/")
        || path.starts_with("/tiles/")
}

/// Validate `Origin` header against configured `chrome-extension://<EXTENSION_ID>`.
fn check_cors(req: &HttpRequest, state: &SharedState) -> Result<Option<String>, HttpResponse> {
    let Some(origin) = req.header("origin") else {
        return Ok(None);
    };
    let expected = state.lock().unwrap().config.allowed_origin();
    match expected {
        Some(ref allowed) if origin == allowed => Ok(Some(allowed.clone())),
        _ => Err(HttpResponse::error_json(
            403,
            "Forbidden",
            "origin not allowed",
        )),
    }
}

fn attach_cors(resp: HttpResponse, cors_origin: Option<&str>) -> HttpResponse {
    match cors_origin {
        Some(o) => resp
            .with_header("Access-Control-Allow-Origin", o)
            .with_header("Vary", "Origin"),
        None => resp,
    }
}

fn handle_health(state: &SharedState) -> HttpResponse {
    let guard = state.lock().unwrap();
    let (ram_used_mb, ram_total_mb) = read_ram_mb();
    let temp_c = read_temp_c();
    let sdr = Json::obj()
        .with("dongle", guard.rf_status.dongle.as_str())
        .with("profile_id", guard.rf_status.profile_id.as_str())
        .with("center_hz", guard.rf_status.center_hz)
        .with("hardware_agc", guard.rf_status.hardware_agc)
        .with("active_channels", guard.rf_status.active_channels);
    let body = Json::obj()
        .with("status", "ok")
        .with("uptime_secs", guard.uptime_secs())
        .with("ram_used_mb", ram_used_mb)
        .with("ram_total_mb", ram_total_mb)
        .with("temp_c", temp_c)
        .with("mode", guard.config.mode.as_str())
        .with("pairing_open", guard.auth.is_pairing_open())
        .with("sdr", sdr)
        .render();
    HttpResponse::json(200, "OK", body)
}

fn handle_pair(req: &HttpRequest, state: &SharedState) -> HttpResponse {
    let body_str = std::str::from_utf8(&req.body).unwrap_or("");
    let pin = extract_json_string_field(body_str, "pin")
        .or_else(|| req.header("x-pairing-pin").map(|s| s.to_string()))
        .unwrap_or_else(|| body_str.trim().to_string());

    let mut guard = state.lock().unwrap();
    let AppStateRef { auth, store } = {
        let s = &mut *guard;
        AppStateRef {
            auth: &mut s.auth,
            store: s.store.as_mut().map(|st| &mut st.appliance_state),
        }
    };
    match auth.pair(&pin, store) {
        Ok(token) => {
            let body = Json::obj()
                .with("token", token)
                .with("token_type", "Bearer")
                .render();
            HttpResponse::json(200, "OK", body)
        }
        Err(PairError::WindowClosed) => {
            HttpResponse::error_json(403, "Forbidden", "pairing window is closed")
        }
        Err(PairError::InvalidPin) => {
            HttpResponse::error_json(403, "Forbidden", "invalid pairing pin")
        }
    }
}

struct AppStateRef<'a> {
    auth: &'a mut crate::auth::AuthManager,
    store: Option<&'a mut situareness_store::AtomicStore>,
}

fn handle_events(state: &SharedState) -> HttpResponse {
    let guard = state.lock().unwrap();
    let items: Vec<Json> = guard.events.iter().map(|e| e.to_json_value()).collect();
    let body = Json::obj()
        .with("count", items.len())
        .with("events", Json::Arr(items))
        .render();
    HttpResponse::json(200, "OK", body)
}

fn handle_sse_stream(
    state: &SharedState,
    stream: &mut TcpStream,
    cors_origin: Option<&str>,
    shutdown: &Arc<AtomicBool>,
) -> std::io::Result<()> {
    let snapshot: Vec<(String, String)> = {
        let guard = state.lock().unwrap();
        guard
            .events
            .iter()
            .map(|e| (e.id.clone(), e.to_json_value().render()))
            .collect()
    };

    write!(
        stream,
        "HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nCache-Control: no-cache\r\nConnection: keep-alive\r\n"
    )?;
    if let Some(o) = cors_origin {
        write!(
            stream,
            "Access-Control-Allow-Origin: {o}\r\nVary: Origin\r\n"
        )?;
    }
    stream.write_all(b"\r\n")?;

    // Emit initial event frames.
    for (id, payload) in &snapshot {
        write!(stream, "id: {id}\nevent: alert\ndata: {payload}\n\n")?;
    }
    // Emit keepalive comment immediately so clients/tests observe framing + keepalive.
    stream.write_all(b": keepalive\n\n")?;
    stream.flush()?;

    // Keep stream alive briefly or until shutdown/client disconnect, sending periodic keepalives.
    let _ = stream.set_read_timeout(Some(std::time::Duration::from_millis(250)));
    let mut probe = [0u8; 1];
    let mut ticks = 0u32;
    while !shutdown.load(Ordering::Relaxed) {
        match stream.read(&mut probe) {
            Ok(0) => break, // client closed connection
            Ok(_) => {}
            Err(e)
                if matches!(
                    e.kind(),
                    std::io::ErrorKind::WouldBlock | std::io::ErrorKind::TimedOut
                ) =>
            {
                ticks += 1;
                if ticks % 60 == 0 {
                    if stream.write_all(b": keepalive\n\n").is_err() || stream.flush().is_err() {
                        break;
                    }
                }
            }
            Err(_) => break,
        }
    }
    Ok(())
}

fn handle_cameras(state: &SharedState) -> HttpResponse {
    let guard = state.lock().unwrap();
    let sel = guard.selected_cameras();
    let cams: Vec<Json> = sel
        .cameras
        .iter()
        .map(|s| {
            let cached_frames = guard.camera_ring.len(&s.camera.id);
            let latest_captured_ms = guard
                .camera_ring
                .latest(&s.camera.id)
                .map(|f| f.captured_ms);
            Json::obj()
                .with("id", s.camera.id.as_str())
                .with("source", s.camera.source.as_str())
                .with("lat", s.camera.location.lat)
                .with("lon", s.camera.location.lon)
                .with("snapshot_url", s.camera.snapshot_url.as_str())
                .with("distance_miles", (s.distance_miles * 100.0).round() / 100.0)
                .with("warning_id", s.warning_id.clone())
                .with("cached_frames", cached_frames)
                .with("latest_captured_ms", latest_captured_ms)
        })
        .collect();
    let body = Json::obj()
        .with("count", cams.len())
        .with("shortfall", sel.shortfall)
        .with("rejected_count", sel.rejected.len())
        .with("cameras", Json::Arr(cams))
        .render();
    HttpResponse::json(200, "OK", body)
}

fn handle_rf_status(state: &SharedState) -> HttpResponse {
    let json = state.lock().unwrap().rf_status.to_json();
    HttpResponse::json(200, "OK", json)
}

fn handle_rf_clip(path: &str, state: &SharedState) -> HttpResponse {
    let Some(rest) = path.strip_prefix("/api/v1/rf/clips/") else {
        return HttpResponse::error_json(404, "Not Found", "clip not found");
    };
    let Some(id_str) = rest.strip_suffix(".opus") else {
        return HttpResponse::error_json(404, "Not Found", "clip not found");
    };
    let Ok(id) = id_str.parse::<u64>() else {
        return HttpResponse::error_json(404, "Not Found", "invalid clip id");
    };
    let guard = state.lock().unwrap();
    match guard.clip_ring.get(id) {
        Some(clip) => HttpResponse::new(200, "OK", "audio/ogg", clip.ogg.clone()),
        None => HttpResponse::error_json(404, "Not Found", "clip not found"),
    }
}

fn handle_ha_envelopes(state: &SharedState) -> HttpResponse {
    let guard = state.lock().unwrap();
    // Defense-in-depth filter: emit ONLY primary-role verbatim records.
    let items: Vec<Json> = guard
        .ha_records
        .iter()
        .filter(|r| r.provenance.ha_relay_eligible())
        .map(|r| r.to_json_value())
        .collect();
    let body = Json::obj()
        .with("count", items.len())
        .with("envelopes", Json::Arr(items))
        .render();
    HttpResponse::json(200, "OK", body)
}

fn handle_pmtiles(req: &HttpRequest, state: &SharedState) -> HttpResponse {
    let path = {
        let guard = state.lock().unwrap();
        guard.pmtiles_path().cloned()
    };
    let Some(path) = path else {
        return HttpResponse::error_json(404, "Not Found", "no pmtiles archive configured");
    };
    let Ok(mut file) = File::open(&path) else {
        return HttpResponse::error_json(404, "Not Found", "pmtiles archive not found");
    };
    let Ok(meta) = file.metadata() else {
        return HttpResponse::error_json(500, "Internal Server Error", "failed to stat archive");
    };
    let total = meta.len();

    if let Some(range_hdr) = req.header("range") {
        match parse_range(range_hdr, total) {
            Ok((start, end)) => {
                let len = (end - start + 1) as usize;
                let mut buf = vec![0u8; len];
                if file.seek(SeekFrom::Start(start)).is_err() || file.read_exact(&mut buf).is_err() {
                    return HttpResponse::error_json(
                        500,
                        "Internal Server Error",
                        "failed to read archive range",
                    );
                }
                return HttpResponse::new(
                    206,
                    "Partial Content",
                    "application/vnd.pmtiles",
                    buf,
                )
                .with_header("Accept-Ranges", "bytes")
                .with_header("Content-Range", content_range(start, end, total));
            }
            Err(RangeError::Unsatisfiable) => {
                return HttpResponse::empty(416, "Range Not Satisfiable")
                    .with_header("Accept-Ranges", "bytes")
                    .with_header("Content-Range", unsatisfied_content_range(total));
            }
            Err(RangeError::Malformed) => {
                // RFC 9110: ignore malformed Range header and serve full representation.
            }
        }
    }

    let mut buf = Vec::with_capacity(total as usize);
    if file.read_to_end(&mut buf).is_err() {
        return HttpResponse::error_json(500, "Internal Server Error", "failed to read archive");
    }
    HttpResponse::new(200, "OK", "application/vnd.pmtiles", buf)
        .with_header("Accept-Ranges", "bytes")
}
