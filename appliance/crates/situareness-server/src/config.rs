//! CLI configuration for `situarenessd`.

use std::path::PathBuf;

/// Default bind address (loopback-safe by default; pass `--bind 0.0.0.0` for LAN).
pub const DEFAULT_BIND: &str = "127.0.0.1";
/// Default HTTP port.
pub const DEFAULT_PORT: u16 = 8787;
/// Default 6-digit pairing PIN for local development (override via `--pin`).
pub const DEFAULT_PIN: &str = "123456";

/// Runtime configuration for `situarenessd`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ServerConfig {
    pub bind: String,
    pub port: u16,
    pub data_dir: Option<PathBuf>,
    pub pmtiles: Option<PathBuf>,
    pub extension_id: Option<String>,
    pub pin: String,
    pub pairing_open: bool,
    pub instance_suffix: String,
    pub mode: String,
}

impl Default for ServerConfig {
    fn default() -> Self {
        Self {
            bind: DEFAULT_BIND.to_string(),
            port: DEFAULT_PORT,
            data_dir: None,
            pmtiles: None,
            extension_id: None,
            pin: DEFAULT_PIN.to_string(),
            pairing_open: false,
            instance_suffix: "0001".to_string(),
            mode: "appliance".to_string(),
        }
    }
}

impl ServerConfig {
    /// Socket address string (`host:port`).
    pub fn bind_addr(&self) -> String {
        format!("{}:{}", self.bind, self.port)
    }

    /// Expected Chrome extension origin (`chrome-extension://<EXTENSION_ID>`), if configured.
    pub fn allowed_origin(&self) -> Option<String> {
        self.extension_id
            .as_deref()
            .filter(|s| !s.is_empty())
            .map(|id| format!("chrome-extension://{id}"))
    }

    /// Parse CLI arguments (excluding argv[0]).
    pub fn parse_args<I, S>(args: I) -> Result<Self, String>
    where
        I: IntoIterator<Item = S>,
        S: AsRef<str>,
    {
        let mut cfg = Self::default();
        let mut it = args.into_iter().map(|s| s.as_ref().to_string());
        while let Some(arg) = it.next() {
            match arg.as_str() {
                "--bind" => {
                    cfg.bind = next_val(&mut it, "--bind")?;
                }
                "--port" => {
                    let v = next_val(&mut it, "--port")?;
                    cfg.port = v
                        .parse::<u16>()
                        .map_err(|_| format!("invalid --port value: {v}"))?;
                }
                "--data-dir" => {
                    cfg.data_dir = Some(PathBuf::from(next_val(&mut it, "--data-dir")?));
                }
                "--pmtiles" => {
                    cfg.pmtiles = Some(PathBuf::from(next_val(&mut it, "--pmtiles")?));
                }
                "--extension-id" => {
                    let v = next_val(&mut it, "--extension-id")?;
                    if v.is_empty()
                        || !v
                            .bytes()
                            .all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_')
                    {
                        return Err(format!("invalid --extension-id: {v}"));
                    }
                    cfg.extension_id = Some(v);
                }
                "--pin" => {
                    let v = next_val(&mut it, "--pin")?;
                    if !is_valid_pin(&v) {
                        return Err("invalid --pin: must be exactly 6 ASCII digits".to_string());
                    }
                    cfg.pin = v;
                }
                "--pairing-open" => {
                    cfg.pairing_open = true;
                }
                "--help" | "-h" => {
                    return Err(usage());
                }
                other => {
                    return Err(format!("unknown argument: {other}\n\n{}", usage()));
                }
            }
        }
        Ok(cfg)
    }
}

fn next_val<I: Iterator<Item = String>>(it: &mut I, flag: &str) -> Result<String, String> {
    it.next()
        .ok_or_else(|| format!("missing value for {flag}"))
}

/// Validate that a pairing PIN is exactly 6 ASCII digits.
pub fn is_valid_pin(pin: &str) -> bool {
    pin.len() == 6 && pin.bytes().all(|b| b.is_ascii_digit())
}

/// CLI help text.
pub fn usage() -> String {
    [
        "Usage: situarenessd [OPTIONS]",
        "  --bind <ADDR>           Bind address (default: 127.0.0.1)",
        "  --port <PORT>           TCP port (default: 8787; 0 for ephemeral)",
        "  --data-dir <DIR>        Directory for split WAL stores",
        "  --pmtiles <PATH>        Path to basemap.pmtiles archive",
        "  --extension-id <ID>     Chrome extension ID for strict CORS lock",
        "  --pin <6-DIGITS>        6-digit pairing PIN (default: 123456)",
        "  --pairing-open          Open the 5-minute physical-button pairing window at startup",
    ]
    .join("\n")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_all_cli_flags() {
        let cfg = ServerConfig::parse_args([
            "--bind",
            "0.0.0.0",
            "--port",
            "9090",
            "--data-dir",
            "/tmp/situ-data",
            "--pmtiles",
            "/tmp/basemap.pmtiles",
            "--extension-id",
            "abcdefghijklmnopabcdefghijklmnop",
            "--pin",
            "654321",
            "--pairing-open",
        ])
        .unwrap();
        assert_eq!(cfg.bind, "0.0.0.0");
        assert_eq!(cfg.port, 9090);
        assert_eq!(cfg.data_dir, Some(PathBuf::from("/tmp/situ-data")));
        assert_eq!(cfg.pmtiles, Some(PathBuf::from("/tmp/basemap.pmtiles")));
        assert_eq!(
            cfg.allowed_origin().as_deref(),
            Some("chrome-extension://abcdefghijklmnopabcdefghijklmnop")
        );
        assert_eq!(cfg.pin, "654321");
        assert!(cfg.pairing_open);
    }

    #[test]
    fn rejects_bad_pin_and_port() {
        assert!(ServerConfig::parse_args(["--pin", "12345"]).is_err());
        assert!(ServerConfig::parse_args(["--pin", "abcdef"]).is_err());
        assert!(ServerConfig::parse_args(["--port", "99999"]).is_err());
    }
}
