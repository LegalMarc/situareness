//! Mode-S / ADS-B DF17, DF4, DF5, and DF21 decoder with CRC-24 and emergency squawk flagging (`RF-005`).

use std::fmt;

/// Mode-S CRC-24 generator polynomial (without the `x^24` term).
pub const MODE_S_CRC_POLY: u32 = 0xFF_F409;

/// Emergency transponder squawk codes.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum EmergencySquawk {
    /// Squawk `7700`: General emergency.
    GeneralEmergency,
    /// Squawk `7600`: Lost communications / radio failure.
    RadioFailure,
    /// Squawk `7500`: Unlawful interference / hijack.
    Hijack,
}

impl EmergencySquawk {
    pub fn from_squawk(squawk: &str) -> Option<Self> {
        match squawk {
            "7700" => Some(Self::GeneralEmergency),
            "7600" => Some(Self::RadioFailure),
            "7500" => Some(Self::Hijack),
            _ => None,
        }
    }
}

/// Decoded Mode-S frame (DF4, DF5, DF17, or DF21).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ModeSFrame {
    pub downlink_format: u8,
    pub icao: u32,
    pub type_code: Option<u8>,
    pub altitude_code: Option<u16>,
    pub squawk: Option<String>,
    pub emergency: Option<EmergencySquawk>,
}

/// Errors returned when decoding Mode-S frames.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AdsbError {
    InvalidHex,
    InvalidLength { df: u8, len: usize },
    CrcMismatch { expected: u32, actual: u32 },
    UnsupportedDownlinkFormat(u8),
}

impl fmt::Display for AdsbError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidHex => write!(f, "invalid Mode-S hex string"),
            Self::InvalidLength { df, len } => {
                write!(f, "invalid byte length {len} for Mode-S DF{df}")
            }
            Self::CrcMismatch { expected, actual } => {
                write!(f, "Mode-S CRC-24 mismatch: expected {expected:#08x}, got {actual:#08x}")
            }
            Self::UnsupportedDownlinkFormat(df) => {
                write!(f, "unsupported Mode-S downlink format DF{df}")
            }
        }
    }
}

impl std::error::Error for AdsbError {}

/// Compute the 24-bit Mode-S CRC over `data` (excluding the trailing 3-byte parity field).
pub fn mode_s_crc24(payload_without_parity: &[u8]) -> u32 {
    let mut crc = 0u32;
    for &byte in payload_without_parity {
        crc ^= u32::from(byte) << 16;
        for _ in 0..8 {
            if crc & 0x80_0000 != 0 {
                crc = ((crc << 1) ^ MODE_S_CRC_POLY) & 0xFF_FFFF;
            } else {
                crc = (crc << 1) & 0xFF_FFFF;
            }
        }
    }
    crc
}

/// Parse a hex-encoded Mode-S frame (14 hex chars = 56-bit, or 28 hex chars = 112-bit).
pub fn decode_hex(hex: &str) -> Result<ModeSFrame, AdsbError> {
    let trimmed = hex.trim();
    if trimmed.is_empty() || !trimmed.len().is_multiple_of(2) {
        return Err(AdsbError::InvalidHex);
    }
    let mut bytes = Vec::with_capacity(trimmed.len() / 2);
    for i in (0..trimmed.len()).step_by(2) {
        let b = u8::from_str_radix(&trimmed[i..i + 2], 16).map_err(|_| AdsbError::InvalidHex)?;
        bytes.push(b);
    }
    decode_bytes(&bytes)
}

/// Decode a raw Mode-S frame (`DF17`, `DF4`, `DF5`, `DF21`).
pub fn decode_bytes(bytes: &[u8]) -> Result<ModeSFrame, AdsbError> {
    if bytes.is_empty() {
        return Err(AdsbError::InvalidLength { df: 0, len: 0 });
    }
    let df = bytes[0] >> 3;
    let expected_len = match df {
        4 | 5 => 7,
        17 | 21 => 14,
        other => return Err(AdsbError::UnsupportedDownlinkFormat(other)),
    };
    if bytes.len() != expected_len {
        return Err(AdsbError::InvalidLength {
            df,
            len: bytes.len(),
        });
    }

    let parity_offset = bytes.len() - 3;
    let computed_crc = mode_s_crc24(&bytes[..parity_offset]);
    let ap = (u32::from(bytes[parity_offset]) << 16)
        | (u32::from(bytes[parity_offset + 1]) << 8)
        | u32::from(bytes[parity_offset + 2]);

    match df {
        17 => {
            if computed_crc != ap {
                return Err(AdsbError::CrcMismatch {
                    expected: computed_crc,
                    actual: ap,
                });
            }
            let icao = (u32::from(bytes[1]) << 16) | (u32::from(bytes[2]) << 8) | u32::from(bytes[3]);
            let type_code = bytes[4] >> 3;
            Ok(ModeSFrame {
                downlink_format: 17,
                icao,
                type_code: Some(type_code),
                altitude_code: None,
                squawk: None,
                emergency: None,
            })
        }
        4 => {
            let icao = computed_crc ^ ap;
            let ac = ((u16::from(bytes[2]) & 0x1F) << 8) | u16::from(bytes[3]);
            Ok(ModeSFrame {
                downlink_format: 4,
                icao,
                type_code: None,
                altitude_code: Some(ac),
                squawk: None,
                emergency: None,
            })
        }
        5 | 21 => {
            let icao = computed_crc ^ ap;
            let id13 = ((u16::from(bytes[2]) & 0x1F) << 8) | u16::from(bytes[3]);
            let squawk = decode_squawk_id13(id13);
            let emergency = EmergencySquawk::from_squawk(&squawk);
            Ok(ModeSFrame {
                downlink_format: df,
                icao,
                type_code: None,
                altitude_code: None,
                squawk: Some(squawk),
                emergency,
            })
        }
        _ => unreachable!(),
    }
}

/// Decode Mode-S 13-bit identity field (`C1 A1 C2 A2 C4 A4 0 B1 D1 B2 D2 B4 D4`) into 4 octal digits.
pub fn decode_squawk_id13(id13: u16) -> String {
    let a = ((id13 >> 7) & 1) | (((id13 >> 9) & 1) << 1) | (((id13 >> 11) & 1) << 2);
    let b = ((id13 >> 1) & 1) | (((id13 >> 3) & 1) << 1) | (((id13 >> 5) & 1) << 2);
    let c = ((id13 >> 8) & 1) | (((id13 >> 10) & 1) << 1) | (((id13 >> 12) & 1) << 2);
    let d = (id13 & 1) | (((id13 >> 2) & 1) << 1) | (((id13 >> 4) & 1) << 2);
    format!("{a}{b}{c}{d}")
}

/// Encode a 4-octal-digit squawk string (e.g. `"7700"`) into the Mode-S 13-bit ID field.
pub fn encode_squawk_id13(squawk: &str) -> Option<u16> {
    let bytes = squawk.as_bytes();
    if bytes.len() != 4 || bytes.iter().any(|&b| !(b'0'..=b'7').contains(&b)) {
        return None;
    }
    let a = u16::from(bytes[0] - b'0');
    let b = u16::from(bytes[1] - b'0');
    let c = u16::from(bytes[2] - b'0');
    let d = u16::from(bytes[3] - b'0');

    let mut id13 = 0u16;
    id13 |= ((c >> 2) & 1) << 12;
    id13 |= ((a >> 2) & 1) << 11;
    id13 |= ((c >> 1) & 1) << 10;
    id13 |= ((a >> 1) & 1) << 9;
    id13 |= (c & 1) << 8;
    id13 |= (a & 1) << 7;
    id13 |= ((b >> 2) & 1) << 5;
    id13 |= ((d >> 2) & 1) << 4;
    id13 |= ((b >> 1) & 1) << 3;
    id13 |= ((d >> 1) & 1) << 2;
    id13 |= (b & 1) << 1;
    id13 |= d & 1;
    Some(id13)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn build_df5_or_21(df: u8, icao: u32, squawk: &str) -> Vec<u8> {
        let len = if df == 5 { 7 } else { 14 };
        let mut bytes = vec![0u8; len];
        bytes[0] = df << 3;
        let id13 = encode_squawk_id13(squawk).unwrap();
        bytes[2] = ((id13 >> 8) & 0x1F) as u8;
        bytes[3] = (id13 & 0xFF) as u8;
        let crc = mode_s_crc24(&bytes[..len - 3]);
        let ap = crc ^ icao;
        bytes[len - 3] = ((ap >> 16) & 0xFF) as u8;
        bytes[len - 2] = ((ap >> 8) & 0xFF) as u8;
        bytes[len - 1] = (ap & 0xFF) as u8;
        bytes
    }

    #[test]
    fn decodes_df17_with_valid_crc24_and_rejects_corrupt() {
        // Real DF17 Airborne Position frame (ICAO 4840D6, TC 11).
        let hex = "8D4840D6202CC371C32CE0576098";
        let frame = decode_hex(hex).expect("valid DF17");
        assert_eq!(frame.downlink_format, 17);
        assert_eq!(frame.icao, 0x48_40D6);
        assert_eq!(frame.type_code, Some(4)); // TC=4 Aircraft Identification

        // Flip 1 bit in CRC.
        let corrupt = "8D4840D6202CC371C32CE0576099";
        assert!(matches!(decode_hex(corrupt), Err(AdsbError::CrcMismatch { .. })));
    }

    #[test]
    fn decodes_df5_and_df21_emergency_squawks() {
        for (squawk, expected_emg) in [
            ("7700", Some(EmergencySquawk::GeneralEmergency)),
            ("7600", Some(EmergencySquawk::RadioFailure)),
            ("7500", Some(EmergencySquawk::Hijack)),
            ("1200", None),
        ] {
            let df5 = build_df5_or_21(5, 0xA1_B2C3, squawk);
            let f5 = decode_bytes(&df5).unwrap();
            assert_eq!(f5.downlink_format, 5);
            assert_eq!(f5.icao, 0xA1_B2C3);
            assert_eq!(f5.squawk.as_deref(), Some(squawk));
            assert_eq!(f5.emergency, expected_emg);

            let df21 = build_df5_or_21(21, 0xDE_AD01, squawk);
            let f21 = decode_bytes(&df21).unwrap();
            assert_eq!(f21.downlink_format, 21);
            assert_eq!(f21.icao, 0xDE_AD01);
            assert_eq!(f21.squawk.as_deref(), Some(squawk));
            assert_eq!(f21.emergency, expected_emg);
        }
    }
}
