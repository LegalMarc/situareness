//! `situareness-core`: domain schema, severity taxonomy, provenance Golden Rule,
//! anti-fatigue policy and the deterministic correlation engine.
//!
//! Pure Rust std; no I/O. All time values are Unix epoch milliseconds supplied by
//! the caller so policy is deterministic and testable.

pub mod correlation;
pub mod dedup;
pub mod geo;
pub mod json;
pub mod latency;
pub mod policy;
pub mod provenance;
pub mod tier;

pub use provenance::{authorize, GoldenRuleViolation, ProvenanceAuthority, AUTO_STT_BADGE};
pub use tier::SeverityTier;
