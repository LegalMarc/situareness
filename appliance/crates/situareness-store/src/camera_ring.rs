//! Bounded per-camera snapshot ring buffer and statutory-camera URL validation (`APP-004`).

use std::collections::{HashMap, VecDeque};
use std::net::{Ipv4Addr, Ipv6Addr};

pub const FRAMES_PER_CAMERA: usize = 10;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Frame {
    pub captured_ms: u64,
    pub bytes: Vec<u8>,
}

/// Ring buffer holding at most [`FRAMES_PER_CAMERA`] frames per camera.
#[derive(Debug, Default)]
pub struct CameraRing {
    cams: HashMap<String, VecDeque<Frame>>,
}

impl CameraRing {
    pub fn new() -> Self {
        Self::default()
    }

    /// Push a frame; returns the evicted oldest frame if the ring was full.
    pub fn push(&mut self, camera_id: &str, frame: Frame) -> Option<Frame> {
        let q = self.cams.entry(camera_id.to_string()).or_default();
        let ev = if q.len() >= FRAMES_PER_CAMERA { q.pop_front() } else { None };
        q.push_back(frame);
        ev
    }
    pub fn len(&self, camera_id: &str) -> usize {
        self.cams.get(camera_id).map_or(0, |q| q.len())
    }
    pub fn latest(&self, camera_id: &str) -> Option<&Frame> {
        self.cams.get(camera_id)?.back()
    }
    pub fn frames(&self, camera_id: &str) -> Vec<&Frame> {
        self.cams.get(camera_id).map(|q| q.iter().collect()).unwrap_or_default()
    }
    pub fn total_bytes(&self) -> usize {
        self.cams.values().flatten().map(|f| f.bytes.len()).sum()
    }
    pub fn remove_camera(&mut self, camera_id: &str) {
        self.cams.remove(camera_id);
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CameraUrlError {
    Empty,
    BadScheme,
    Rtsp,
    UserInfo,
    NoHost,
    BadPort,
    PrivateAddress,
    LocalHostname,
}

impl std::fmt::Display for CameraUrlError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "camera url rejected: {self:?}")
    }
}
impl std::error::Error for CameraUrlError {}

pub fn is_private_v4(ip: Ipv4Addr) -> bool {
    let o = ip.octets();
    o[0] == 0
        || o[0] == 10
        || o[0] == 127
        || (o[0] == 100 && (64..=127).contains(&o[1]))
        || (o[0] == 169 && o[1] == 254)
        || (o[0] == 172 && (16..=31).contains(&o[1]))
        || (o[0] == 192 && o[1] == 168)
        || o[0] >= 224
}

pub fn is_private_v6(ip: Ipv6Addr) -> bool {
    if let Some(v4) = ip.to_ipv4_mapped() {
        return is_private_v4(v4);
    }
    let s = ip.segments();
    ip.is_loopback()
        || ip.is_unspecified()
        || (s[0] & 0xfe00) == 0xfc00 // ULA fc00::/7
        || (s[0] & 0xffc0) == 0xfe80 // link-local
}

/// Strictly validate a camera snapshot URL: public http(s) host only, no credentials.
pub fn validate_camera_url(url: &str) -> Result<(), CameraUrlError> {
    let url = url.trim();
    if url.is_empty() {
        return Err(CameraUrlError::Empty);
    }
    let (scheme, rest) = url.split_once("://").ok_or(CameraUrlError::BadScheme)?;
    let scheme = scheme.to_ascii_lowercase();
    if scheme.starts_with("rtsp") {
        return Err(CameraUrlError::Rtsp);
    }
    if scheme != "http" && scheme != "https" {
        return Err(CameraUrlError::BadScheme);
    }
    let end = rest.find(['/', '?', '#']).unwrap_or(rest.len());
    let authority = &rest[..end];
    if authority.contains('@') {
        return Err(CameraUrlError::UserInfo);
    }
    let (host, port) = if let Some(r) = authority.strip_prefix('[') {
        let (h, after) = r.split_once(']').ok_or(CameraUrlError::NoHost)?;
        (h, after.strip_prefix(':'))
    } else {
        match authority.rsplit_once(':') {
            Some((h, p)) => (h, Some(p)),
            None => (authority, None),
        }
    };
    if let Some(p) = port {
        if p.is_empty() || p.parse::<u16>().map_or(true, |n| n == 0) {
            return Err(CameraUrlError::BadPort);
        }
    }
    if host.is_empty() {
        return Err(CameraUrlError::NoHost);
    }
    if authority.starts_with('[') {
        let ip: Ipv6Addr = host.parse().map_err(|_| CameraUrlError::NoHost)?;
        return if is_private_v6(ip) { Err(CameraUrlError::PrivateAddress) } else { Ok(()) };
    }
    let h = host.trim_end_matches('.').to_ascii_lowercase();
    if let Ok(ip) = h.parse::<Ipv4Addr>() {
        return if is_private_v4(ip) { Err(CameraUrlError::PrivateAddress) } else { Ok(()) };
    }
    // Reject numeric-looking hosts that are not canonical dotted quads (e.g. 0x7f.1, 2130706433).
    if h.chars().all(|c| c.is_ascii_digit() || c == '.') || h.starts_with("0x") {
        return Err(CameraUrlError::PrivateAddress);
    }
    if h == "localhost" || h.ends_with(".localhost") {
        return Err(CameraUrlError::LocalHostname);
    }
    for suffix in [".local", ".lan", ".home", ".internal", ".localdomain", ".home.arpa"] {
        if h.ends_with(suffix) {
            return Err(CameraUrlError::LocalHostname);
        }
    }
    if !h.contains('.') {
        return Err(CameraUrlError::LocalHostname); // bare intranet names
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ring_evicts_oldest() {
        let mut r = CameraRing::new();
        for i in 0..12u64 {
            let ev = r.push("nyc-1", Frame { captured_ms: i, bytes: vec![0; 4] });
            assert_eq!(ev.is_some(), i >= 10);
        }
        assert_eq!(r.len("nyc-1"), 10);
        assert_eq!(r.frames("nyc-1")[0].captured_ms, 2);
        assert_eq!(r.latest("nyc-1").unwrap().captured_ms, 11);
        assert_eq!(r.total_bytes(), 40);
        assert_eq!(r.len("other"), 0);
    }

    #[test]
    fn accepts_public() {
        for u in [
            "https://webcams.nyctmc.org/api/cameras/nyc-1/image",
            "http://511ny.org/cam.jpg",
            "https://example.gov:8443/dc/cam1.jpg?x=1",
            "https://[2001:4860:4860::8888]/c.jpg",
            "https://8.8.8.8/c.jpg",
        ] {
            assert_eq!(validate_camera_url(u), Ok(()), "{u}");
        }
    }

    #[test]
    fn rejects_bad() {
        let bad = [
            "rtsp://example.gov/stream",
            "ftp://example.gov/a.jpg",
            "file:///etc/passwd",
            "https://admin:pw@example.gov/a.jpg",
            "http://10.0.0.5/a.jpg",
            "http://127.0.0.1/a.jpg",
            "http://172.16.0.1/a.jpg",
            "http://172.32.0.1/a.jpg_ok_placeholder",
            "http://192.168.1.10/a.jpg",
            "http://169.254.1.1/a.jpg",
            "http://100.64.0.1/a.jpg",
            "http://0.0.0.0/a.jpg",
            "http://0.1.2.3/a.jpg",
            "http://[::1]/a.jpg",
            "http://[fd00::1]/a.jpg",
            "http://[fe80::1]/a.jpg",
            "http://[::ffff:10.0.0.1]/a.jpg",
            "http://cam.local/a.jpg",
            "http://cam.lan/a.jpg",
            "http://cam.home/a.jpg",
            "http://localhost/a.jpg",
            "http://camera/a.jpg",
            "http://2130706433/a.jpg",
            "http://example.gov:0/a.jpg",
            "",
        ];
        for u in bad {
            if u.contains("172.32") {
                assert!(validate_camera_url(u).is_ok()); // public 172.32/12 boundary
                continue;
            }
            assert!(validate_camera_url(u).is_err(), "{u}");
        }
        assert_eq!(validate_camera_url("rtsp://x.gov/a"), Err(CameraUrlError::Rtsp));
    }
}
