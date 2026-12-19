//! `situareness-store`: durability, camera ring buffer and PMTiles reader.
//!
//! Pure Rust `std`, zero external dependencies, no `unsafe`.

pub mod camera_ring;
pub mod pmtiles;
pub mod sha256;
pub mod sqlite;
pub mod wal;

pub use camera_ring::{validate_camera_url, CameraRing, CameraUrlError};
pub use sha256::{sha256, sha256_hex};
pub use wal::{AtomicStore, DurabilityMode, SplitStore};
