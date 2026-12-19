//! SQLite configuration for the split-database durability architecture (`APP-002`).
//!
//! No SQLite library is linked here; this module holds the pragmas, checkpoint
//! policy and schema SQL, and a [`SqlDriver`] trait that a driver crate implements.

use std::time::Duration;

pub const AWARENESS_DB: &str = "awareness.db";
pub const APPLIANCE_STATE_DB: &str = "appliance_state.db";

/// Checkpoint interval for `awareness.db`.
pub const CHECKPOINT_INTERVAL: Duration = Duration::from_secs(5 * 60);
pub const CHECKPOINT_PRAGMA: &str = "PRAGMA wal_checkpoint(TRUNCATE);";

/// Pragmas for `awareness.db` (high-rate, loss-tolerant: `synchronous=NORMAL`).
pub fn awareness_pragmas() -> Vec<&'static str> {
    vec![
        "PRAGMA journal_mode=WAL;",
        "PRAGMA synchronous=NORMAL;",
        "PRAGMA busy_timeout=5000;",
    ]
}

/// Pragmas for `appliance_state.db` (pairing tokens, locations, Plane 2 outbox:
/// `synchronous=FULL`).
///
/// `SQLITE_POWERSAFE_OVERWRITE` is a compile-time / VFS URI option
/// (`file:appliance_state.db?psow=0`), not a pragma. For this database it must be
/// treated as *off* (`psow=0`) so a sector-level partial overwrite on power loss is
/// not assumed safe; combined with `synchronous=FULL` this protects commits.
pub fn appliance_state_pragmas() -> Vec<&'static str> {
    vec![
        "PRAGMA journal_mode=WAL;",
        "PRAGMA synchronous=FULL;",
        "PRAGMA busy_timeout=5000;",
    ]
}

/// URI used to open `appliance_state.db` with powersafe-overwrite disabled.
pub const APPLIANCE_STATE_URI: &str = "file:appliance_state.db?psow=0";

pub const AWARENESS_SCHEMA: &str = "\
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  source TEXT NOT NULL,
  tier TEXT NOT NULL,
  observed_ms INTEGER NOT NULL,
  lat REAL,
  lon REAL,
  payload TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS events_observed ON events(observed_ms);
CREATE VIRTUAL TABLE IF NOT EXISTS events_rtree USING rtree(
  id, min_lat, max_lat, min_lon, max_lon
);
";

pub const APPLIANCE_STATE_SCHEMA: &str = "\
CREATE TABLE IF NOT EXISTS pairing_tokens (
  id INTEGER PRIMARY KEY,
  token_sha256 TEXT NOT NULL UNIQUE, -- SHA-256 hex digest only; plaintext is never stored
  created_ms INTEGER NOT NULL,
  expires_ms INTEGER NOT NULL,
  revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS locations (
  id INTEGER PRIMARY KEY,
  label TEXT NOT NULL,
  lat REAL NOT NULL,
  lon REAL NOT NULL,
  radius_miles REAL NOT NULL DEFAULT 25.0
);
CREATE TABLE IF NOT EXISTS plane2_outbox (
  id INTEGER PRIMARY KEY,
  kind TEXT NOT NULL,          -- CAP | SAME
  payload TEXT NOT NULL,
  enqueued_ms INTEGER NOT NULL,
  delivered_ms INTEGER
);
";

/// SQL to insert a pairing-token hash (the caller hashes with [`crate::sha256_hex`]).
pub const INSERT_PAIRING_TOKEN: &str =
    "INSERT INTO pairing_tokens (token_sha256, created_ms, expires_ms) VALUES (?1, ?2, ?3);";

/// Spatial query via R*Tree bounding box.
pub const EVENTS_IN_BBOX: &str = "SELECT e.* FROM events e JOIN events_rtree r ON r.id = e.id \
WHERE r.min_lat <= ?2 AND r.max_lat >= ?1 AND r.min_lon <= ?4 AND r.max_lon >= ?3;";

/// Minimal driver abstraction implemented by whichever SQLite binding is adopted.
pub trait SqlDriver {
    type Error;
    fn execute_batch(&mut self, sql: &str) -> Result<(), Self::Error>;
}

/// Apply pragmas + schema for `awareness.db`.
pub fn init_awareness<D: SqlDriver>(d: &mut D) -> Result<(), D::Error> {
    for p in awareness_pragmas() {
        d.execute_batch(p)?;
    }
    d.execute_batch(AWARENESS_SCHEMA)
}

/// Apply pragmas + schema for `appliance_state.db`.
pub fn init_appliance_state<D: SqlDriver>(d: &mut D) -> Result<(), D::Error> {
    for p in appliance_state_pragmas() {
        d.execute_batch(p)?;
    }
    d.execute_batch(APPLIANCE_STATE_SCHEMA)
}

/// Tracks when the next WAL checkpoint is due.
#[derive(Debug, Clone, Copy)]
pub struct CheckpointPolicy {
    last_ms: u64,
}

impl CheckpointPolicy {
    pub fn new(now_ms: u64) -> Self {
        Self { last_ms: now_ms }
    }
    pub fn due(&self, now_ms: u64) -> bool {
        now_ms.saturating_sub(self.last_ms) >= CHECKPOINT_INTERVAL.as_millis() as u64
    }
    /// Runs the checkpoint if due; returns whether it ran.
    pub fn run_if_due<D: SqlDriver>(&mut self, d: &mut D, now_ms: u64) -> Result<bool, D::Error> {
        if !self.due(now_ms) {
            return Ok(false);
        }
        d.execute_batch(CHECKPOINT_PRAGMA)?;
        self.last_ms = now_ms;
        Ok(true)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[derive(Default)]
    struct Rec(Vec<String>);
    impl SqlDriver for Rec {
        type Error = ();
        fn execute_batch(&mut self, sql: &str) -> Result<(), ()> {
            self.0.push(sql.to_string());
            Ok(())
        }
    }

    #[test]
    fn pragmas_and_schema() {
        let a = awareness_pragmas().join(" ");
        assert!(a.contains("journal_mode=WAL") && a.contains("synchronous=NORMAL") && a.contains("busy_timeout=5000"));
        assert!(appliance_state_pragmas().join(" ").contains("synchronous=FULL"));
        assert!(AWARENESS_SCHEMA.contains("rtree(\n  id, min_lat, max_lat, min_lon, max_lon"));
        assert!(APPLIANCE_STATE_SCHEMA.contains("token_sha256"));
        assert!(!APPLIANCE_STATE_SCHEMA.contains("plaintext TEXT"));
        let mut r = Rec::default();
        init_appliance_state(&mut r).unwrap();
        assert_eq!(r.0.len(), 4);
    }

    #[test]
    fn checkpoint_every_five_minutes() {
        let mut p = CheckpointPolicy::new(0);
        let mut r = Rec::default();
        assert!(!p.run_if_due(&mut r, 299_999).unwrap());
        assert!(p.run_if_due(&mut r, 300_000).unwrap());
        assert!(!p.run_if_due(&mut r, 400_000).unwrap());
        assert_eq!(r.0, vec![CHECKPOINT_PRAGMA.to_string()]);
    }
}
