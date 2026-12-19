//! `situarenessd` CLI daemon entrypoint.

use std::env;
use std::process;

use situareness_server::{AppState, MdnsDescriptor, Server, ServerConfig};

fn main() {
    let args: Vec<String> = env::args().skip(1).collect();
    let cfg = match ServerConfig::parse_args(args) {
        Ok(c) => c,
        Err(msg) => {
            eprintln!("{msg}");
            process::exit(2);
        }
    };

    let suffix = cfg.instance_suffix.clone();
    let mode = cfg.mode.clone();
    let pairing_open = cfg.pairing_open;

    let state = match AppState::from_config(cfg) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("situarenessd: failed to initialize state: {e}");
            process::exit(1);
        }
    };

    let server = match Server::bind(state) {
        Ok(s) => s,
        Err(e) => {
            eprintln!("situarenessd: failed to bind listener: {e}");
            process::exit(1);
        }
    };

    let addr = server.local_addr();
    let mdns = MdnsDescriptor::new(&suffix, addr.port(), mode, pairing_open, "00000000");
    eprintln!(
        "situarenessd listening on http://{addr} (mDNS: {} -> {})",
        mdns.instance_name(),
        mdns.hostname()
    );

    if let Err(e) = server.run() {
        eprintln!("situarenessd: server error: {e}");
        process::exit(1);
    }
}
