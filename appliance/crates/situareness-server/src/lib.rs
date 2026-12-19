//! `situareness-server`: pure-Rust `std` HTTP/1.1 + SSE LAN server (`situarenessd`)
//! wiring `situareness-core`, `situareness-store`, `situareness-ingest`,
//! `situareness-rf`, and `situareness-stt`.

pub mod auth;
pub mod config;
pub mod http;
pub mod mdns;
pub mod routes;
pub mod server;
pub mod state;

pub use config::ServerConfig;
pub use mdns::{MdnsDescriptor, SERVICE_TYPE};
pub use server::{Server, ServerHandle};
pub use state::{AppState, EventRecord, HaRejectReason, SharedState, VerbatimKind, VerifiedHaRecord};
