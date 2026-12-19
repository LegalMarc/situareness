//! Pairing window, 256-bit Bearer token issuance, SHA-256 hash-only storage,
//! and constant-time verification (`APP-006`).

use std::fs::File;
use std::io::Read;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};

use situareness_store::sha256::{sha256, to_hex};
use situareness_store::AtomicStore;

use crate::config::is_valid_pin;

/// Physical-button pairing window duration (5 minutes).
pub const PAIRING_WINDOW: Duration = Duration::from_secs(5 * 60);

/// Token record prefix in `appliance_state` WAL (stores ONLY 64-char SHA-256 hex).
const TOKEN_RECORD_PREFIX: &[u8] = b"token_sha256:";

static ENTROPY_COUNTER: AtomicU64 = AtomicU64::new(1);

/// Pairing error returned by [`AuthManager::pair`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PairError {
    WindowClosed,
    InvalidPin,
}

/// Constant-time comparison of two 32-byte digests.
#[inline(never)]
pub fn ct_eq_32(a: &[u8; 32], b: &[u8; 32]) -> bool {
    let mut diff = 0u8;
    for i in 0..32 {
        diff |= a[i] ^ b[i];
    }
    diff == 0
}

/// Constant-time comparison of two arbitrary byte slices.
#[inline(never)]
pub fn ct_eq_bytes(a: &[u8], b: &[u8]) -> bool {
    if a.len() != b.len() {
        return false;
    }
    let mut diff = 0u8;
    for (&x, &y) in a.iter().zip(b.iter()) {
        diff |= x ^ y;
    }
    diff == 0
}

/// Generate a 256-bit random Bearer token (64 lowercase hex characters).
pub fn generate_token_256bit() -> String {
    let mut bytes = [0u8; 32];
    if let Ok(mut f) = File::open("/dev/urandom") {
        if f.read_exact(&mut bytes).is_ok() {
            return to_hex(&bytes);
        }
    }
    // Pure-std fallback if /dev/urandom is unavailable on a platform.
    let now_ns = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_nanos())
        .unwrap_or(0);
    let seq = ENTROPY_COUNTER.fetch_add(1, Ordering::Relaxed);
    let pid = std::process::id();
    let mut seed = Vec::with_capacity(48);
    seed.extend_from_slice(&now_ns.to_le_bytes());
    seed.extend_from_slice(&seq.to_le_bytes());
    seed.extend_from_slice(&pid.to_le_bytes());
    let digest = sha256(&seed);
    to_hex(&digest)
}

/// Decode a 64-character hex SHA-256 digest into 32 bytes.
pub fn decode_hex_32(hex: &str) -> Option<[u8; 32]> {
    let hex = hex.trim();
    if hex.len() != 64 {
        return None;
    }
    let mut out = [0u8; 32];
    let bytes = hex.as_bytes();
    for i in 0..32 {
        let hi = from_hex_digit(bytes[2 * i])?;
        let lo = from_hex_digit(bytes[2 * i + 1])?;
        out[i] = (hi << 4) | lo;
    }
    Some(out)
}

fn from_hex_digit(b: u8) -> Option<u8> {
    match b {
        b'0'..=b'9' => Some(b - b'0'),
        b'a'..=b'f' => Some(b - b'a' + 10),
        b'A'..=b'F' => Some(b - b'A' + 10),
        _ => None,
    }
}

/// Manages the physical-button pairing window and SHA-256 hashed Bearer tokens.
///
/// Plaintext Bearer tokens are NEVER stored here or persisted to disk.
#[derive(Debug)]
pub struct AuthManager {
    pin: String,
    pairing_opened_at: Option<Instant>,
    /// Stored SHA-256 digests of issued Bearer tokens (never plaintext).
    token_hashes: Vec<[u8; 32]>,
}

impl AuthManager {
    pub fn new(pin: String, pairing_open: bool) -> Self {
        Self {
            pin,
            pairing_opened_at: if pairing_open {
                Some(Instant::now())
            } else {
                None
            },
            token_hashes: Vec::new(),
        }
    }

    /// Load persisted SHA-256 token hashes from `appliance_state` WAL.
    pub fn load_from_store(&mut self, store: &AtomicStore) {
        for rec in store.records() {
            if let Some(rest) = rec.strip_prefix(TOKEN_RECORD_PREFIX) {
                if let Ok(hex) = std::str::from_utf8(rest) {
                    if let Some(digest) = decode_hex_32(hex) {
                        if !self.token_hashes.iter().any(|h| ct_eq_32(h, &digest)) {
                            self.token_hashes.push(digest);
                        }
                    }
                }
            }
        }
    }

    /// Open the 5-minute physical-button pairing window now.
    pub fn open_pairing_window(&mut self) {
        self.pairing_opened_at = Some(Instant::now());
    }

    /// Explicitly close the pairing window.
    pub fn close_pairing_window(&mut self) {
        self.pairing_opened_at = None;
    }

    /// Simulate an expired window (primarily for testing).
    pub fn set_pairing_opened_at(&mut self, at: Option<Instant>) {
        self.pairing_opened_at = at;
    }

    /// Whether the 5-minute pairing window is currently active.
    pub fn is_pairing_open(&self) -> bool {
        match self.pairing_opened_at {
            Some(opened) => opened.elapsed() <= PAIRING_WINDOW,
            None => false,
        }
    }

    /// Number of registered token hashes.
    pub fn token_count(&self) -> usize {
        self.token_hashes.len()
    }

    /// Read-only view of stored SHA-256 hashes (for verification/tests).
    pub fn stored_hashes(&self) -> &[[u8; 32]] {
        &self.token_hashes
    }

    /// Register a pre-hashed token digest (or hash of a test token) without storing plaintext.
    pub fn register_token_hash(&mut self, digest: [u8; 32], store: Option<&mut AtomicStore>) {
        if !self.token_hashes.iter().any(|h| ct_eq_32(h, &digest)) {
            self.token_hashes.push(digest);
            if let Some(s) = store {
                let mut rec = Vec::with_capacity(TOKEN_RECORD_PREFIX.len() + 64);
                rec.extend_from_slice(TOKEN_RECORD_PREFIX);
                rec.extend_from_slice(to_hex(&digest).as_bytes());
                let _ = s.append(&rec);
            }
        }
    }

    /// Attempt pairing: checks active 5-minute window and 6-digit PIN, then issues
    /// a 256-bit Bearer token and stores ONLY its SHA-256 digest.
    pub fn pair(
        &mut self,
        provided_pin: &str,
        store: Option<&mut AtomicStore>,
    ) -> Result<String, PairError> {
        if !self.is_pairing_open() {
            return Err(PairError::WindowClosed);
        }
        let provided = provided_pin.trim();
        if !is_valid_pin(provided) || !ct_eq_bytes(provided.as_bytes(), self.pin.as_bytes()) {
            return Err(PairError::InvalidPin);
        }
        let token = generate_token_256bit();
        let digest = sha256(token.as_bytes());
        self.register_token_hash(digest, store);
        Ok(token)
    }

    /// Verify a presented Bearer token via constant-time SHA-256 comparison across all stored hashes.
    pub fn verify_bearer(&self, token: &str) -> bool {
        if token.is_empty() {
            return false;
        }
        let candidate = sha256(token.as_bytes());
        let mut matched = false;
        for stored in &self.token_hashes {
            // Evaluate all entries without short-circuiting.
            matched |= ct_eq_32(stored, &candidate);
        }
        matched
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn pairing_stores_only_sha256_hash_and_verifies() {
        let mut auth = AuthManager::new("654321".into(), true);
        let token = auth.pair("654321", None).unwrap();
        assert_eq!(token.len(), 64);
        assert!(auth.verify_bearer(&token));
        assert!(!auth.verify_bearer("example-wrong-token"));
        assert_eq!(auth.stored_hashes(), &[sha256(token.as_bytes())]);
    }

    #[test]
    fn closed_or_expired_window_and_wrong_pin_fail() {
        let mut closed = AuthManager::new("123456".into(), false);
        assert_eq!(closed.pair("123456", None), Err(PairError::WindowClosed));

        let mut open = AuthManager::new("123456".into(), true);
        assert_eq!(open.pair("000000", None), Err(PairError::InvalidPin));
        assert_eq!(open.pair("12345", None), Err(PairError::InvalidPin));

        // Simulate expired window (> 5 minutes ago).
        if let Some(past) = Instant::now().checked_sub(Duration::from_secs(301)) {
            open.set_pairing_opened_at(Some(past));
            assert!(!open.is_pairing_open());
            assert_eq!(open.pair("123456", None), Err(PairError::WindowClosed));
        }
    }
}
