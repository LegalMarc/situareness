//! `situareness-ingest`: camera selection/cadence, parser canary quarantine and source
//! poll scheduling. Pure Rust `std`, no `unsafe`, no external dependencies.

pub mod cameras;
pub mod canary;
pub mod scheduler;
