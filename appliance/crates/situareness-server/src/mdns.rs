//! Pure-std mDNS / DNS-SD TXT descriptor helper for `_situareness._tcp.local.` (`APP-007`).

/// mDNS service type advertised on the LAN.
pub const SERVICE_TYPE: &str = "_situareness._tcp.local.";

/// Pure-std mDNS service descriptor for a Situareness LAN appliance.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct MdnsDescriptor {
    /// Short 4-char lowercase hex identifier (e.g. `a1b2` -> `situareness-a1b2.local.`).
    pub instance_suffix: String,
    pub port: u16,
    pub api_version: u8,
    pub mode: String,
    pub pairing_open: bool,
    pub fingerprint: String,
}

impl MdnsDescriptor {
    /// Create a descriptor, normalizing `instance_suffix` to 4 lowercase hex chars.
    pub fn new(
        instance_suffix: &str,
        port: u16,
        mode: impl Into<String>,
        pairing_open: bool,
        fingerprint: impl Into<String>,
    ) -> Self {
        let cleaned: String = instance_suffix
            .chars()
            .filter(|c| c.is_ascii_hexdigit())
            .take(4)
            .map(|c| c.to_ascii_lowercase())
            .collect();
        let suffix = if cleaned.len() == 4 {
            cleaned
        } else {
            format!("{cleaned:0>4}")
        };
        Self {
            instance_suffix: suffix,
            port,
            api_version: 1,
            mode: mode.into(),
            pairing_open,
            fingerprint: fingerprint.into(),
        }
    }

    /// Hostname in `.local.` domain (`situareness-XXXX.local.`).
    pub fn hostname(&self) -> String {
        format!("situareness-{}.local.", self.instance_suffix)
    }

    /// Service instance name (`situareness-XXXX._situareness._tcp.local.`).
    pub fn instance_name(&self) -> String {
        format!("situareness-{}.{}", self.instance_suffix, SERVICE_TYPE)
    }

    /// RFC 6763 `key=value` TXT entries.
    pub fn txt_entries(&self) -> Vec<String> {
        vec![
            format!("v={}", self.api_version),
            format!("mode={}", self.mode),
            format!("pair={}", if self.pairing_open { "1" } else { "0" }),
            format!("fp={}", self.fingerprint),
            format!("path=/api/v1/health"),
        ]
    }

    /// Encode TXT entries into DNS wire-format RDATA (1-byte length prefix per string, RFC 1035).
    pub fn encode_txt_rdata(&self) -> Vec<u8> {
        let mut out = Vec::new();
        for entry in self.txt_entries() {
            let bytes = entry.as_bytes();
            let len = bytes.len().min(255);
            out.push(len as u8);
            out.extend_from_slice(&bytes[..len]);
        }
        out
    }

    /// Decode DNS wire-format TXT RDATA back into strings.
    pub fn decode_txt_rdata(data: &[u8]) -> Option<Vec<String>> {
        let mut out = Vec::new();
        let mut pos = 0;
        while pos < data.len() {
            let len = data[pos] as usize;
            pos += 1;
            let end = pos.checked_add(len)?;
            let slice = data.get(pos..end)?;
            let s = std::str::from_utf8(slice).ok()?;
            out.push(s.to_string());
            pos = end;
        }
        Some(out)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn formats_hostname_and_roundtrips_txt_rdata() {
        let d = MdnsDescriptor::new("A1B2", 8787, "appliance", true, "deadbeef");
        assert_eq!(d.hostname(), "situareness-a1b2.local.");
        assert_eq!(
            d.instance_name(),
            "situareness-a1b2._situareness._tcp.local."
        );
        let rdata = d.encode_txt_rdata();
        let decoded = MdnsDescriptor::decode_txt_rdata(&rdata).unwrap();
        assert_eq!(decoded, d.txt_entries());
        assert!(decoded.contains(&"v=1".to_string()));
        assert!(decoded.contains(&"pair=1".to_string()));
        assert!(decoded.contains(&"fp=deadbeef".to_string()));
    }
}
