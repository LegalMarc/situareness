//! Minimal pure-Rust HTTP/1.1 request parser and response writer.

use std::io::{self, BufRead, BufReader, Read, Write};
use std::net::TcpStream;

/// Maximum total header bytes accepted per request.
const MAX_HEADER_BYTES: usize = 16 * 1024;
/// Maximum request body bytes accepted (pairing JSON payloads are tiny).
const MAX_BODY_BYTES: usize = 256 * 1024;

/// Parsed HTTP/1.1 request.
#[derive(Debug, Clone)]
pub struct HttpRequest {
    pub method: String,
    pub target: String,
    pub path: String,
    pub query: Option<String>,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

impl HttpRequest {
    /// Case-insensitive header lookup.
    pub fn header(&self, name: &str) -> Option<&str> {
        self.headers
            .iter()
            .find(|(k, _)| k.eq_ignore_ascii_case(name))
            .map(|(_, v)| v.as_str())
    }

    /// Extract the Bearer token from `Authorization: Bearer <token>`.
    pub fn bearer_token(&self) -> Option<&str> {
        let val = self.header("authorization")?.trim();
        let (scheme, token) = val.split_once(' ')?;
        if scheme.eq_ignore_ascii_case("bearer") {
            let t = token.trim();
            if !t.is_empty() {
                return Some(t);
            }
        }
        None
    }
}

/// HTTP response (buffered body).
#[derive(Debug, Clone)]
pub struct HttpResponse {
    pub status: u16,
    pub reason: &'static str,
    pub headers: Vec<(String, String)>,
    pub body: Vec<u8>,
}

impl HttpResponse {
    pub fn new(status: u16, reason: &'static str, content_type: &str, body: Vec<u8>) -> Self {
        Self {
            status,
            reason,
            headers: vec![("Content-Type".to_string(), content_type.to_string())],
            body,
        }
    }

    pub fn json(status: u16, reason: &'static str, body: String) -> Self {
        Self::new(status, reason, "application/json", body.into_bytes())
    }

    pub fn error_json(status: u16, reason: &'static str, message: &str) -> Self {
        let body = situareness_core::json::Json::obj()
            .with("error", message)
            .render();
        Self::json(status, reason, body)
    }

    pub fn empty(status: u16, reason: &'static str) -> Self {
        Self {
            status,
            reason,
            headers: Vec::new(),
            body: Vec::new(),
        }
    }

    pub fn with_header(mut self, name: impl Into<String>, value: impl Into<String>) -> Self {
        self.headers.push((name.into(), value.into()));
        self
    }

    /// Write the full HTTP/1.1 response to `writer`.
    pub fn write_to(&self, writer: &mut impl Write) -> io::Result<()> {
        write!(writer, "HTTP/1.1 {} {}\r\n", self.status, self.reason)?;
        let mut has_len = false;
        let mut has_conn = false;
        for (k, v) in &self.headers {
            if k.eq_ignore_ascii_case("content-length") {
                has_len = true;
            }
            if k.eq_ignore_ascii_case("connection") {
                has_conn = true;
            }
            write!(writer, "{k}: {v}\r\n")?;
        }
        if !has_len {
            write!(writer, "Content-Length: {}\r\n", self.body.len())?;
        }
        if !has_conn {
            write!(writer, "Connection: close\r\n")?;
        }
        writer.write_all(b"\r\n")?;
        if !self.body.is_empty() {
            writer.write_all(&self.body)?;
        }
        writer.flush()
    }
}

/// Read one HTTP/1.1 request from a TCP stream.
/// Returns `Ok(None)` on clean EOF before any bytes were received.
pub fn read_request(stream: &TcpStream) -> io::Result<Option<HttpRequest>> {
    let mut reader = BufReader::new(stream);
    let mut request_line = String::new();
    let n = reader.read_line(&mut request_line)?;
    if n == 0 {
        return Ok(None);
    }
    let mut total_header_bytes = n;
    let trimmed = request_line.trim_end_matches(['\r', '\n']);
    let mut parts = trimmed.split_whitespace();
    let method = parts
        .next()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "missing method"))?
        .to_string();
    let target = parts
        .next()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "missing target"))?
        .to_string();
    let _version = parts
        .next()
        .ok_or_else(|| io::Error::new(io::ErrorKind::InvalidData, "missing http version"))?;

    let (path, query) = match target.split_once('?') {
        Some((p, q)) => (p.to_string(), Some(q.to_string())),
        None => (target.clone(), None),
    };

    let mut headers = Vec::new();
    loop {
        let mut line = String::new();
        let read = reader.read_line(&mut line)?;
        if read == 0 {
            break;
        }
        total_header_bytes += read;
        if total_header_bytes > MAX_HEADER_BYTES {
            return Err(io::Error::new(
                io::ErrorKind::InvalidData,
                "headers too large",
            ));
        }
        let line = line.trim_end_matches(['\r', '\n']);
        if line.is_empty() {
            break;
        }
        if let Some((k, v)) = line.split_once(':') {
            headers.push((k.trim().to_string(), v.trim().to_string()));
        }
    }

    let content_len: usize = headers
        .iter()
        .find(|(k, _)| k.eq_ignore_ascii_case("content-length"))
        .and_then(|(_, v)| v.parse::<usize>().ok())
        .unwrap_or(0);

    if content_len > MAX_BODY_BYTES {
        return Err(io::Error::new(io::ErrorKind::InvalidData, "body too large"));
    }

    let mut body = vec![0u8; content_len];
    if content_len > 0 {
        reader.read_exact(&mut body)?;
    }

    Ok(Some(HttpRequest {
        method,
        target,
        path,
        query,
        headers,
        body,
    }))
}

/// Extract a string field from a flat JSON object body (e.g. `{"pin":"123456"}`).
pub fn extract_json_string_field(body: &str, field: &str) -> Option<String> {
    let needle = format!("\"{field}\"");
    let start = body.find(&needle)? + needle.len();
    let rest = body[start..].trim_start();
    let rest = rest.strip_prefix(':')?.trim_start();
    let rest = rest.strip_prefix('"')?;
    let mut out = String::new();
    let mut chars = rest.chars();
    while let Some(c) = chars.next() {
        match c {
            '"' => return Some(out),
            '\\' => {
                let esc = chars.next()?;
                out.push(esc);
            }
            other => out.push(other),
        }
    }
    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn extracts_pin_from_json() {
        assert_eq!(
            extract_json_string_field(r#"{"pin": "654321"}"#, "pin").as_deref(),
            Some("654321")
        );
        assert_eq!(
            extract_json_string_field(r#"{"other":"x","pin":"000111"}"#, "pin").as_deref(),
            Some("000111")
        );
        assert_eq!(extract_json_string_field(r#"{"other":"x"}"#, "pin"), None);
    }
}
