//! Loopback-only `trunk-recorder` PCM/talkgroup adapter with ECPA / 47 U.S.C. § 605 gate (`RF-006`, `RF-007`).

use std::fmt;
use std::net::{IpAddr, SocketAddr};

/// P25 Algorithm ID for unencrypted (clear) voice.
pub const P25_ALGID_CLEAR: u8 = 0x80;

/// Digital voice modulation/protocol metadata for ECPA gating.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum VoiceProtocol {
    /// Analog FM/NBFM talkgroup audio.
    Analog,
    /// Project 25 Phase I/II with Algorithm ID (`0x80` = clear).
    P25 { algid: u8 },
    /// Digital Mobile Radio with privacy bit (`false` = clear).
    Dmr { privacy_bit: bool },
}

/// Reason a frame was muted and discarded by the ECPA gate.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DiscardReason {
    /// P25 `algid != 0x80`.
    P25Encrypted { algid: u8 },
    /// DMR privacy bit set.
    DmrPrivacyEnabled,
}

/// Incoming `trunk-recorder` PCM + talkgroup metadata frame.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TrunkFrame {
    pub system_id: String,
    pub talkgroup_id: u32,
    pub talkgroup_tag: String,
    pub sample_rate_hz: u32,
    pub protocol: VoiceProtocol,
    pub pcm_i16: Vec<i16>,
}

/// Clear (unencrypted) frame passed forward to local STT.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ClearTrunkFrame {
    pub system_id: String,
    pub talkgroup_id: u32,
    pub talkgroup_tag: String,
    pub sample_rate_hz: u32,
    pub pcm_i16: Vec<i16>,
}

/// Result of passing a [`TrunkFrame`] through the ECPA / 47 U.S.C. § 605 gate.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum FrameDisposition {
    /// Unencrypted frame cleared for local-only STT/monitoring.
    Clear(ClearTrunkFrame),
    /// Encrypted or privacy-flagged frame immediately muted and discarded (zero audio retained).
    Discarded {
        talkgroup_id: u32,
        reason: DiscardReason,
    },
}

/// Errors returned by the loopback `trunk-recorder` adapter.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TrunkError {
    NonLoopbackRejected(String),
    InvalidPort(u16),
}

impl fmt::Display for TrunkError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NonLoopbackRejected(addr) => {
                write!(f, "non-loopback trunk-recorder endpoint rejected: {addr}")
            }
            Self::InvalidPort(port) => write!(f, "invalid trunk-recorder port: {port}"),
        }
    }
}

impl std::error::Error for TrunkError {}

/// Loopback-only configuration for the local `trunk-recorder` ingest adapter.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TrunkAdapterConfig {
    pub bind_host: String,
    pub port: u16,
}

impl TrunkAdapterConfig {
    /// Validate that `bind_host` is strictly loopback (`127.0.0.1`, `::1`, or `localhost`).
    pub fn new(bind_host: impl Into<String>, port: u16) -> Result<Self, TrunkError> {
        let host = bind_host.into();
        if port == 0 {
            return Err(TrunkError::InvalidPort(port));
        }
        if !is_loopback_host(&host) {
            return Err(TrunkError::NonLoopbackRejected(host));
        }
        Ok(Self {
            bind_host: host,
            port,
        })
    }

    /// Validate a [`SocketAddr`] is strictly loopback.
    pub fn validate_socket_addr(addr: SocketAddr) -> Result<(), TrunkError> {
        if !addr.ip().is_loopback() || addr.port() == 0 {
            return Err(TrunkError::NonLoopbackRejected(addr.to_string()));
        }
        Ok(())
    }
}

/// Return `true` only if `host` is an explicit loopback address or `"localhost"`.
pub fn is_loopback_host(host: &str) -> bool {
    let trimmed = host.trim().trim_start_matches('[').trim_end_matches(']');
    if trimmed.eq_ignore_ascii_case("localhost") {
        return true;
    }
    trimmed.parse::<IpAddr>().is_ok_and(|ip| ip.is_loopback())
}

/// Stateful ECPA / 47 U.S.C. § 605 gate tracking accepted and discarded frames.
#[derive(Debug, Default, Clone)]
pub struct EcpaTrunkGate {
    pub accepted_frames: u64,
    pub discarded_frames: u64,
}

impl EcpaTrunkGate {
    pub fn new() -> Self {
        Self::default()
    }

    /// Inspect `frame` and immediately mute/discard encrypted P25 (`algid != 0x80`)
    /// or DMR (`privacy_bit == true`) audio with zero samples retained.
    pub fn filter(&mut self, mut frame: TrunkFrame) -> FrameDisposition {
        match frame.protocol {
            VoiceProtocol::P25 {
                algid: P25_ALGID_CLEAR,
            }
            | VoiceProtocol::Analog
            | VoiceProtocol::Dmr { privacy_bit: false } => {
                self.accepted_frames += 1;
                FrameDisposition::Clear(ClearTrunkFrame {
                    system_id: frame.system_id,
                    talkgroup_id: frame.talkgroup_id,
                    talkgroup_tag: frame.talkgroup_tag,
                    sample_rate_hz: frame.sample_rate_hz,
                    pcm_i16: frame.pcm_i16,
                })
            }
            VoiceProtocol::P25 { algid } => {
                frame.pcm_i16.clear();
                self.discarded_frames += 1;
                FrameDisposition::Discarded {
                    talkgroup_id: frame.talkgroup_id,
                    reason: DiscardReason::P25Encrypted { algid },
                }
            }
            VoiceProtocol::Dmr { privacy_bit: true } => {
                frame.pcm_i16.clear();
                self.discarded_frames += 1;
                FrameDisposition::Discarded {
                    talkgroup_id: frame.talkgroup_id,
                    reason: DiscardReason::DmrPrivacyEnabled,
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_non_loopback_endpoints() {
        assert!(TrunkAdapterConfig::new("127.0.0.1", 9100).is_ok());
        assert!(TrunkAdapterConfig::new("::1", 9100).is_ok());
        assert!(TrunkAdapterConfig::new("localhost", 9100).is_ok());

        assert_eq!(
            TrunkAdapterConfig::new("0.0.0.0", 9100),
            Err(TrunkError::NonLoopbackRejected("0.0.0.0".to_string()))
        );
        assert_eq!(
            TrunkAdapterConfig::new("192.168.1.50", 9100),
            Err(TrunkError::NonLoopbackRejected("192.168.1.50".to_string()))
        );
    }

    #[test]
    fn ecpa_gate_discards_encrypted_p25_and_dmr_privacy_frames() {
        let mut gate = EcpaTrunkGate::new();

        let clear = TrunkFrame {
            system_id: "dc_fems".to_string(),
            talkgroup_id: 101,
            talkgroup_tag: "DC FEMS Dispatch".to_string(),
            sample_rate_hz: 8_000,
            protocol: VoiceProtocol::P25 {
                algid: P25_ALGID_CLEAR,
            },
            pcm_i16: vec![120, -240, 360],
        };
        assert!(matches!(gate.filter(clear), FrameDisposition::Clear(_)));

        let enc_p25 = TrunkFrame {
            system_id: "dc_fems".to_string(),
            talkgroup_id: 202,
            talkgroup_tag: "Encrypted Tac".to_string(),
            sample_rate_hz: 8_000,
            protocol: VoiceProtocol::P25 { algid: 0x84 },
            pcm_i16: vec![999, -999],
        };
        assert_eq!(
            gate.filter(enc_p25),
            FrameDisposition::Discarded {
                talkgroup_id: 202,
                reason: DiscardReason::P25Encrypted { algid: 0x84 },
            }
        );

        let dmr_priv = TrunkFrame {
            system_id: "local_dmr".to_string(),
            talkgroup_id: 303,
            talkgroup_tag: "Private".to_string(),
            sample_rate_hz: 8_000,
            protocol: VoiceProtocol::Dmr { privacy_bit: true },
            pcm_i16: vec![42, 43],
        };
        assert_eq!(
            gate.filter(dmr_priv),
            FrameDisposition::Discarded {
                talkgroup_id: 303,
                reason: DiscardReason::DmrPrivacyEnabled,
            }
        );

        assert_eq!(gate.accepted_frames, 1);
        assert_eq!(gate.discarded_frames, 2);
    }
}
