//! Pure-std multi-threaded TCP HTTP/1.1 + SSE server.

use std::io;
use std::net::{SocketAddr, TcpListener, TcpStream};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::thread::{self, JoinHandle};
use std::time::Duration;

use crate::http::{read_request, HttpResponse};
use crate::routes::{handle_request, RouteOutcome};
use crate::state::{AppState, SharedState};

/// Bound HTTP/1.1 + SSE server ready to run or spawn in the background.
pub struct Server {
    listener: TcpListener,
    addr: SocketAddr,
    state: SharedState,
    shutdown: Arc<AtomicBool>,
}

/// Handle to a background-running [`Server`], shutting it down cleanly on drop.
pub struct ServerHandle {
    addr: SocketAddr,
    state: SharedState,
    shutdown: Arc<AtomicBool>,
    join: Option<JoinHandle<()>>,
}

impl Server {
    /// Bind a new server to `state.config.bind_addr()`.
    pub fn bind(state: AppState) -> io::Result<Self> {
        let addr_str = state.config.bind_addr();
        let listener = TcpListener::bind(&addr_str)?;
        let addr = listener.local_addr()?;
        Ok(Self {
            listener,
            addr,
            state: Arc::new(Mutex::new(state)),
            shutdown: Arc::new(AtomicBool::new(false)),
        })
    }

    pub fn local_addr(&self) -> SocketAddr {
        self.addr
    }

    pub fn state(&self) -> SharedState {
        Arc::clone(&self.state)
    }

    /// Run the accept loop in the current thread until shutdown is signaled.
    pub fn run(self) -> io::Result<()> {
        accept_loop(self.listener, self.state, self.shutdown);
        Ok(())
    }

    /// Spawn the accept loop on a background thread and return a [`ServerHandle`].
    pub fn spawn(self) -> ServerHandle {
        let addr = self.addr;
        let state = Arc::clone(&self.state);
        let shutdown = Arc::clone(&self.shutdown);
        let listener = self.listener;
        let state_bg = Arc::clone(&state);
        let shutdown_bg = Arc::clone(&shutdown);
        let join = thread::spawn(move || {
            accept_loop(listener, state_bg, shutdown_bg);
        });
        ServerHandle {
            addr,
            state,
            shutdown,
            join: Some(join),
        }
    }
}

impl ServerHandle {
    pub fn addr(&self) -> SocketAddr {
        self.addr
    }

    pub fn state(&self) -> SharedState {
        Arc::clone(&self.state)
    }

    /// Signal the server to stop and join the accept thread.
    pub fn shutdown(mut self) {
        self.stop_inner();
    }

    fn stop_inner(&mut self) {
        self.shutdown.store(true, Ordering::SeqCst);
        // Wake blocking accept() with a dummy connect.
        let _ = TcpStream::connect(self.addr);
        if let Some(h) = self.join.take() {
            let _ = h.join();
        }
    }
}

impl Drop for ServerHandle {
    fn drop(&mut self) {
        self.stop_inner();
    }
}

fn accept_loop(listener: TcpListener, state: SharedState, shutdown: Arc<AtomicBool>) {
    for incoming in listener.incoming() {
        if shutdown.load(Ordering::SeqCst) {
            break;
        }
        let Ok(stream) = incoming else {
            continue;
        };
        if shutdown.load(Ordering::SeqCst) {
            break;
        }
        let state_c = Arc::clone(&state);
        let shutdown_c = Arc::clone(&shutdown);
        thread::spawn(move || {
            handle_connection(stream, state_c, shutdown_c);
        });
    }
}

fn handle_connection(mut stream: TcpStream, state: SharedState, shutdown: Arc<AtomicBool>) {
    let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
    let _ = stream.set_write_timeout(Some(Duration::from_secs(5)));
    match read_request(&stream) {
        Ok(Some(req)) => match handle_request(&req, &state, &mut stream, &shutdown) {
            Ok(RouteOutcome::Response(resp)) => {
                let _ = resp.write_to(&mut stream);
            }
            Ok(RouteOutcome::Streamed) => {}
            Err(_) => {}
        },
        Ok(None) => {}
        Err(_) => {
            let resp = HttpResponse::error_json(400, "Bad Request", "malformed HTTP request");
            let _ = resp.write_to(&mut stream);
        }
    }
}
