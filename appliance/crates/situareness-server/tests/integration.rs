//! End-to-end localhost TCP integration tests (`127.0.0.1:0` ephemeral ports).

use std::fs;
use std::io::{Read, Write};
use std::net::{SocketAddr, TcpStream};
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::Duration;

use situareness_core::geo::{LatLon, NYC_CITY_HALL};
use situareness_core::provenance::{tiers, Alert, AuthDist, HaRelayEnvelope, Originator};
use situareness_core::{ProvenanceAuthority, SeverityTier};
use situareness_ingest::cameras::Camera;
use situareness_server::http::extract_json_string_field;
use situareness_server::{
    AppState, EventRecord, HaRejectReason, MdnsDescriptor, Server, ServerConfig, ServerHandle,
    VerbatimKind,
};
use situareness_store::camera_ring::Frame;
use situareness_store::sha256::sha256;
use situareness_stt::clips::MockOpusEncoder;
use situareness_stt::quarantine::Transcript;

static TEST_SEQ: AtomicU64 = AtomicU64::new(1);

fn temp_dir(tag: &str) -> PathBuf {
    let n = TEST_SEQ.fetch_add(1, Ordering::Relaxed);
    let d = std::env::temp_dir().join(format!(
        "situareness-server-test-{tag}-{}-{n}",
        std::process::id()
    ));
    let _ = fs::remove_dir_all(&d);
    fs::create_dir_all(&d).unwrap();
    d
}

struct RawHttpResponse {
    status: u16,
    headers: Vec<(String, String)>,
    body: Vec<u8>,
}

impl RawHttpResponse {
    fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }

    fn body_str(&self) -> String {
        String::from_utf8_lossy(&self.body).into_owned()
    }
}

fn send_http(
    addr: SocketAddr,
    method: &str,
    path: &str,
    headers: &[(&str, &str)],
    body: &[u8],
) -> RawHttpResponse {
    let mut stream = TcpStream::connect(addr).expect("connect localhost");
    stream
        .set_read_timeout(Some(Duration::from_secs(3)))
        .unwrap();
    let mut req = format!("{method} {path} HTTP/1.1\r\nHost: localhost\r\n");
    for (k, v) in headers {
        req.push_str(&format!("{k}: {v}\r\n"));
    }
    if !body.is_empty() {
        req.push_str(&format!("Content-Length: {}\r\n", body.len()));
    }
    req.push_str("\r\n");
    stream.write_all(req.as_bytes()).unwrap();
    if !body.is_empty() {
        stream.write_all(body).unwrap();
    }
    stream.flush().unwrap();

    let mut raw = Vec::new();
    stream.read_to_end(&mut raw).unwrap();

    let sep = raw
        .windows(4)
        .position(|w| w == b"\r\n\r\n")
        .expect("HTTP header separator");
    let head = String::from_utf8_lossy(&raw[..sep]);
    let body = raw[sep + 4..].to_vec();

    let mut lines = head.lines();
    let status_line = lines.next().expect("status line");
    let status: u16 = status_line
        .split_whitespace()
        .nth(1)
        .expect("status code")
        .parse()
        .unwrap();
    let mut resp_headers = Vec::new();
    for line in lines {
        if let Some((k, v)) = line.split_once(':') {
            resp_headers.push((k.trim().to_string(), v.trim().to_string()));
        }
    }
    RawHttpResponse {
        status,
        headers: resp_headers,
        body,
    }
}

fn spawn_test_server(cfg: ServerConfig) -> ServerHandle {
    let state = AppState::from_config(cfg).unwrap();
    Server::bind(state).unwrap().spawn()
}

#[test]
fn health_endpoint_is_unauthenticated_and_reports_appliance_status() {
    let cfg = ServerConfig {
        bind: "127.0.0.1".into(),
        port: 0,
        ..ServerConfig::default()
    };
    let srv = spawn_test_server(cfg);
    let resp = send_http(srv.addr(), "GET", "/api/v1/health", &[], &[]);
    assert_eq!(resp.status, 200);
    let text = resp.body_str();
    assert!(text.contains("\"status\":\"ok\""));
    assert!(text.contains("\"uptime_secs\":"));
    assert!(text.contains("\"mode\":\"appliance\""));
    assert!(text.contains("\"sdr\":{"));
    assert!(text.contains("\"hardware_agc\":false"));
}

#[test]
fn pairing_success_closed_window_wrong_pin_and_hash_only_storage() {
    let dir = temp_dir("pair");
    let cfg = ServerConfig {
        bind: "127.0.0.1".into(),
        port: 0,
        data_dir: Some(dir.clone()),
        pin: "482910".into(),
        pairing_open: false,
        ..ServerConfig::default()
    };
    let srv = spawn_test_server(cfg);

    // 1. Closed pairing window -> 403
    let closed = send_http(
        srv.addr(),
        "POST",
        "/api/v1/pair",
        &[("Content-Type", "application/json")],
        br#"{"pin":"482910"}"#,
    );
    assert_eq!(closed.status, 403);

    // 2. Open pairing window -> wrong PIN -> 403
    srv.state().lock().unwrap().auth.open_pairing_window();
    let wrong_pin = send_http(
        srv.addr(),
        "POST",
        "/api/v1/pair",
        &[("Content-Type", "application/json")],
        br#"{"pin":"000000"}"#,
    );
    assert_eq!(wrong_pin.status, 403);

    // 3. Correct PIN in open window -> 200 with 256-bit Bearer token
    let ok = send_http(
        srv.addr(),
        "POST",
        "/api/v1/pair",
        &[("Content-Type", "application/json")],
        br#"{"pin":"482910"}"#,
    );
    assert_eq!(ok.status, 200);
    let body = ok.body_str();
    let token = extract_json_string_field(&body, "token").expect("token in pair response");
    assert_eq!(token.len(), 64, "256-bit hex token");

    // 4. Verify ONLY SHA-256 hash is stored on disk (never plaintext token)
    let persisted = fs::read(dir.join("appliance_state.db")).unwrap();
    let persisted_str = String::from_utf8_lossy(&persisted);
    assert!(
        !persisted_str.contains(&token),
        "plaintext token must never be persisted"
    );
    let expected_hex = situareness_store::sha256_hex(token.as_bytes());
    assert!(
        persisted_str.contains(&expected_hex),
        "SHA-256 digest must be persisted"
    );

    // 5. Verify returned token authenticates protected route
    let auth_hdr = format!("Bearer {token}");
    let ev = send_http(
        srv.addr(),
        "GET",
        "/api/v1/events",
        &[("Authorization", auth_hdr.as_str())],
        &[],
    );
    assert_eq!(ev.status, 200);

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn bearer_auth_rejects_missing_and_wrong_tokens_across_protected_routes() {
    let cfg = ServerConfig {
        bind: "127.0.0.1".into(),
        port: 0,
        ..ServerConfig::default()
    };
    let srv = spawn_test_server(cfg);
    let valid_placeholder = "placeholder-bearer-token-nyc-dc-test-001";
    srv.state()
        .lock()
        .unwrap()
        .auth
        .register_token_hash(sha256(valid_placeholder.as_bytes()), None);

    let protected_paths = [
        "/api/v1/events",
        "/api/v1/stream",
        "/api/v1/cameras",
        "/api/v1/rf/status",
        "/api/v1/rf/clips/1.opus",
        "/api/v1/ha/envelopes",
        "/tiles/basemap.pmtiles",
    ];

    for path in protected_paths {
        let missing = send_http(srv.addr(), "GET", path, &[], &[]);
        assert_eq!(missing.status, 401, "missing token on {path}");
        assert_eq!(missing.header("www-authenticate"), Some("Bearer"));

        let wrong = send_http(
            srv.addr(),
            "GET",
            path,
            &[("Authorization", "Bearer example-invalid-token")],
            &[],
        );
        assert_eq!(wrong.status, 401, "wrong token on {path}");
    }

    let ok = send_http(
        srv.addr(),
        "GET",
        "/api/v1/rf/status",
        &[("Authorization", &format!("Bearer {valid_placeholder}"))],
        &[],
    );
    assert_eq!(ok.status, 200);
    assert!(ok.body_str().contains("\"dongle\":\"nesdr_smart_v5\""));
}

#[test]
fn strict_cors_lock_enforces_matching_chrome_extension_origin() {
    let ext_id = "exampleextensionidnyc000000000001";
    let expected_origin = format!("chrome-extension://{ext_id}");
    let cfg = ServerConfig {
        bind: "127.0.0.1".into(),
        port: 0,
        extension_id: Some(ext_id.into()),
        ..ServerConfig::default()
    };
    let srv = spawn_test_server(cfg);
    let placeholder_token = "placeholder-cors-token-001";
    srv.state()
        .lock()
        .unwrap()
        .auth
        .register_token_hash(sha256(placeholder_token.as_bytes()), None);

    // Mismatched origin -> 403, no ACAO header
    let bad_web = send_http(
        srv.addr(),
        "GET",
        "/api/v1/health",
        &[("Origin", "https://example.com")],
        &[],
    );
    assert_eq!(bad_web.status, 403);
    assert_eq!(bad_web.header("access-control-allow-origin"), None);

    let bad_ext = send_http(
        srv.addr(),
        "OPTIONS",
        "/api/v1/events",
        &[("Origin", "chrome-extension://otherextensionid")],
        &[],
    );
    assert_eq!(bad_ext.status, 403);
    assert_eq!(bad_ext.header("access-control-allow-origin"), None);

    // Matching origin OPTIONS preflight -> 204 with ACAO
    let preflight = send_http(
        srv.addr(),
        "OPTIONS",
        "/api/v1/events",
        &[("Origin", expected_origin.as_str())],
        &[],
    );
    assert_eq!(preflight.status, 204);
    assert_eq!(
        preflight.header("access-control-allow-origin"),
        Some(expected_origin.as_str())
    );

    // Matching origin authenticated GET -> 200 with ACAO
    let ok = send_http(
        srv.addr(),
        "GET",
        "/api/v1/events",
        &[
            ("Origin", expected_origin.as_str()),
            ("Authorization", &format!("Bearer {placeholder_token}")),
        ],
        &[],
    );
    assert_eq!(ok.status, 200);
    assert_eq!(
        ok.header("access-control-allow-origin"),
        Some(expected_origin.as_str())
    );
}

#[test]
fn pmtiles_range_206_416_and_unconfigured_404() {
    let placeholder_token = "placeholder-pmtiles-token-001";
    let auth = format!("Bearer {placeholder_token}");

    // Unconfigured archive -> 404
    let srv_none = spawn_test_server(ServerConfig {
        bind: "127.0.0.1".into(),
        port: 0,
        pmtiles: None,
        ..ServerConfig::default()
    });
    srv_none
        .state()
        .lock()
        .unwrap()
        .auth
        .register_token_hash(sha256(placeholder_token.as_bytes()), None);
    let r404 = send_http(
        srv_none.addr(),
        "GET",
        "/tiles/basemap.pmtiles",
        &[("Authorization", auth.as_str())],
        &[],
    );
    assert_eq!(r404.status, 404);

    // Configured archive -> Range 206 and Range 416
    let dir = temp_dir("pmtiles");
    let archive_path = dir.join("basemap.pmtiles");
    let payload = b"PMTiles\x030123456789abcdefghijklmnopqrstuvwxyz";
    fs::write(&archive_path, payload).unwrap();

    let srv = spawn_test_server(ServerConfig {
        bind: "127.0.0.1".into(),
        port: 0,
        pmtiles: Some(archive_path),
        ..ServerConfig::default()
    });
    srv.state()
        .lock()
        .unwrap()
        .auth
        .register_token_hash(sha256(placeholder_token.as_bytes()), None);

    let r206 = send_http(
        srv.addr(),
        "GET",
        "/tiles/basemap.pmtiles",
        &[("Authorization", auth.as_str()), ("Range", "bytes=0-7")],
        &[],
    );
    assert_eq!(r206.status, 206);
    assert_eq!(
        r206.header("content-range"),
        Some(format!("bytes 0-7/{}", payload.len()).as_str())
    );
    assert_eq!(r206.body, b"PMTiles\x03");

    let r416 = send_http(
        srv.addr(),
        "GET",
        "/tiles/basemap.pmtiles",
        &[("Authorization", auth.as_str()), ("Range", "bytes=9999-10000")],
        &[],
    );
    assert_eq!(r416.status, 416);
    assert_eq!(
        r416.header("content-range"),
        Some(format!("bytes */{}", payload.len()).as_str())
    );

    let _ = fs::remove_dir_all(&dir);
}

#[test]
fn rf_clips_200_ogg_and_404_missing_plus_cameras_reject_private_ips() {
    let placeholder_token = "placeholder-media-token-001";
    let auth = format!("Bearer {placeholder_token}");
    let srv = spawn_test_server(ServerConfig {
        bind: "127.0.0.1".into(),
        port: 0,
        ..ServerConfig::default()
    });

    let clip_id = {
        let state = srv.state();
        let mut st = state.lock().unwrap();
        st.auth
            .register_token_hash(sha256(placeholder_token.as_bytes()), None);
        let mut enc = MockOpusEncoder::new(20_000).unwrap();
        let pcm = vec![0.1f32; 640];
        let id = st
            .clip_ring
            .insert(&mut enc, &pcm, "nyc-fire-sample", 1_700_000_000_000)
            .unwrap();

        // Populate statutory NYC camera + private-IP camera (must be rejected)
        st.origin = NYC_CITY_HALL;
        st.cameras.push(Camera {
            id: "nycdot-city-hall".into(),
            source: "NYCDOT".into(),
            location: LatLon::new(40.7130, -74.0062),
            snapshot_url: "https://webcams.nyctmc.org/api/cameras/nyc-1/image".into(),
        });
        st.cameras.push(Camera {
            id: "private-lan-cam".into(),
            source: "PRIVATE".into(),
            location: LatLon::new(40.7131, -74.0061),
            snapshot_url: "http://192.168.1.50/snap.jpg".into(),
        });
        st.camera_ring.push(
            "nycdot-city-hall",
            Frame {
                captured_ms: 1_700_000_000_500,
                bytes: vec![0xff, 0xd8, 0xff, 0xd9],
            },
        );
        id
    };

    // Clip 200
    let ok = send_http(
        srv.addr(),
        "GET",
        &format!("/api/v1/rf/clips/{clip_id}.opus"),
        &[("Authorization", auth.as_str())],
        &[],
    );
    assert_eq!(ok.status, 200);
    assert_eq!(ok.header("content-type"), Some("audio/ogg"));
    assert!(ok.body.starts_with(b"OggS"));

    // Clip 404
    let missing = send_http(
        srv.addr(),
        "GET",
        "/api/v1/rf/clips/99999.opus",
        &[("Authorization", auth.as_str())],
        &[],
    );
    assert_eq!(missing.status, 404);

    // Cameras list excludes private IP
    let cams = send_http(
        srv.addr(),
        "GET",
        "/api/v1/cameras",
        &[("Authorization", auth.as_str())],
        &[],
    );
    assert_eq!(cams.status, 200);
    let body = cams.body_str();
    assert!(body.contains("nycdot-city-hall"));
    assert!(body.contains("\"cached_frames\":1"));
    assert!(!body.contains("private-lan-cam"));
    assert!(body.contains("\"rejected_count\":1"));
}

#[test]
fn sse_stream_emits_event_stream_headers_event_frames_and_keepalive() {
    let placeholder_token = "placeholder-sse-token-001";
    let srv = spawn_test_server(ServerConfig {
        bind: "127.0.0.1".into(),
        port: 0,
        ..ServerConfig::default()
    });
    {
        let state = srv.state();
        let mut st = state.lock().unwrap();
        st.auth
            .register_token_hash(sha256(placeholder_token.as_bytes()), None);
        let ev = EventRecord::new(
            "nws-dc-1",
            "NWS",
            ProvenanceAuthority::Originator,
            false,
            SeverityTier::Level1,
            "Flash Flood Warning, District of Columbia",
            1_700_000_001_000,
            None,
        )
        .unwrap();
        st.push_event(ev);
    }

    let mut stream = TcpStream::connect(srv.addr()).unwrap();
    stream
        .set_read_timeout(Some(Duration::from_secs(2)))
        .unwrap();
    let req = format!(
        "GET /api/v1/stream HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer {placeholder_token}\r\n\r\n"
    );
    stream.write_all(req.as_bytes()).unwrap();
    stream.flush().unwrap();

    // Read until we have observed the keepalive comment frame.
    let mut collected = String::new();
    let mut buf = [0u8; 1024];
    for _ in 0..16 {
        let n = stream.read(&mut buf).unwrap_or(0);
        if n == 0 {
            break;
        }
        collected.push_str(&String::from_utf8_lossy(&buf[..n]));
        if collected.contains(": keepalive\n\n") {
            break;
        }
    }
    drop(stream);

    assert!(collected.starts_with("HTTP/1.1 200 OK\r\n"));
    assert!(collected.contains("Content-Type: text/event-stream\r\n"));
    assert!(collected.contains("id: nws-dc-1\n"));
    assert!(collected.contains("event: alert\n"));
    assert!(collected.contains("data: "));
    assert!(collected.contains("Flash Flood Warning, District of Columbia"));
    assert!(collected.contains(": keepalive\n\n"));
}

#[test]
fn ha_relay_endpoint_admits_only_verbatim_cap_and_voted_same_and_excludes_untrusted_roles() {
    let placeholder_token = "placeholder-ha-token-001";
    let auth = format!("Bearer {placeholder_token}");
    let srv = spawn_test_server(ServerConfig {
        bind: "127.0.0.1".into(),
        port: 0,
        ..ServerConfig::default()
    });

    let cap_xml = "<?xml version=\"1.0\"?><alert><identifier>NWS-NYC-001</identifier><event>Tornado Warning</event></alert>";
    let same_raw = "ZCZC-WXR-TOR-036061+0030-1501200-KOKX/NWS-";

    {
        let state = srv.state();
        let mut st = state.lock().unwrap();
        st.auth
            .register_token_hash(sha256(placeholder_token.as_bytes()), None);

        // 1. Valid verbatim CAP XML via compile-time checked alert
        let cap_alert = Alert::<Originator, tiers::Level1>::new("cap-nyc-1", "Tornado Warning");
        let cap_env = HaRelayEnvelope::from_alert(&cap_alert, cap_xml);
        st.push_ha_envelope(cap_env, VerbatimKind::CapXml, 1_700_000_002_000)
            .unwrap();

        // 2. Valid 3-burst voted SAME header via compile-time checked alert
        let same_alert = Alert::<AuthDist, tiers::Level1>::new("same-nyc-1", "NOAA SAME TOR");
        let same_env = HaRelayEnvelope::from_alert(&same_alert, same_raw);
        st.push_ha_envelope(same_env, VerbatimKind::SameVoted, 1_700_000_003_000)
            .unwrap();

        // 3. Structural rejection of non-primary roles
        let stt_role = ProvenanceAuthority::AutoStt;
        let osint_role = ProvenanceAuthority::OsintEst;
        let sec_role = ProvenanceAuthority::Secondary;
        for (id, role, tier) in [
            ("rej-stt", stt_role, SeverityTier::Level3),
            ("rej-osint", osint_role, SeverityTier::Level2),
            ("rej-sec", sec_role, SeverityTier::Level2),
        ] {
            assert_eq!(
                st.try_admit_ha_record(
                    id,
                    role,
                    tier,
                    VerbatimKind::CapXml,
                    cap_xml,
                    1_700_000_004_000,
                ),
                Err(HaRejectReason::IneligibleProvenance)
            );
        }

        // 4. Structural rejection of scraper / non-verbatim payloads even if claimed primary
        assert_eq!(
            st.try_admit_ha_record(
                "rej-scraper",
                ProvenanceAuthority::Originator,
                SeverityTier::Level1,
                VerbatimKind::CapXml,
                "scraped web summary: storm in NYC",
                1_700_000_005_000,
            ),
            Err(HaRejectReason::NotVerbatimCapXml)
        );
        assert_eq!(
            st.try_admit_ha_record(
                "rej-bad-same",
                ProvenanceAuthority::AuthDist,
                SeverityTier::Level1,
                VerbatimKind::SameVoted,
                "not-a-zczc-header",
                1_700_000_006_000,
            ),
            Err(HaRejectReason::InvalidSameHeader)
        );

        // Also push a quarantined transcript to regular /api/v1/events (never to HA relay)
        let tr = Transcript::new(1, "fdny-sample", "Engine 10 responding", 0.85);
        st.push_event(EventRecord::from_transcript(&tr, 1_700_000_007_000));
    }

    let endpoint = "/api/v1/ha/envelopes";
    let resp = send_http(
        srv.addr(),
        "GET",
        endpoint,
        &[("Authorization", auth.as_str())],
        &[],
    );
    assert_eq!(resp.status, 200);
    let body = resp.body_str();
    assert!(body.contains("\"count\":2"));
    assert!(body.contains("NWS-NYC-001"));
    assert!(body.contains(same_raw));
    assert!(!body.contains("rej-stt"));
    assert!(!body.contains("rej-osint"));
    assert!(!body.contains("rej-sec"));
    assert!(!body.contains("rej-scraper"));
    assert!(!body.contains("Engine 10"));

    // Verify mDNS descriptor helper produces expected local hostname & TXT records
    let mdns = MdnsDescriptor::new("dc01", srv.addr().port(), "appliance", false, "abcdef12");
    assert_eq!(mdns.hostname(), "situareness-dc01.local.");
    assert_eq!(
        mdns.instance_name(),
        "situareness-dc01._situareness._tcp.local."
    );
}
