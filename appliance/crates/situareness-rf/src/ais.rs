//! Marine AIS `!AIVDM` 6-bit NMEA decoder (`RF-005`).
//!
//! Recognizes AIS message types 1–27, decodes Class A/B position reports
//! (types 1, 2, 3, 18), and flags SART (`970`), MOB (`972`), and EPIRB (`974`)
//! safety-of-life MMSI prefixes.

use std::fmt;

/// Safety-of-life AIS transmitter category identified by MMSI prefix.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum SafetyDevice {
    /// MMSI prefix `970`: Search and Rescue Transponder (AIS-SART).
    Sart,
    /// MMSI prefix `972`: Man Overboard (MOB) device.
    Mob,
    /// MMSI prefix `974`: Emergency Position Indicating Radio Beacon (EPIRB-AIS).
    Epirb,
}

impl SafetyDevice {
    /// Classify an MMSI by its 3-digit safety prefix (`970`, `972`, `974`).
    pub fn from_mmsi(mmsi: u32) -> Option<Self> {
        let formatted = format!("{mmsi:09}");
        match &formatted[..3] {
            "970" => Some(Self::Sart),
            "972" => Some(Self::Mob),
            "974" => Some(Self::Epirb),
            _ => None,
        }
    }
}

/// Decoded AIS position report (types 1, 2, 3, or 18).
#[derive(Debug, Clone, PartialEq)]
pub struct AisPosition {
    pub nav_status: Option<u8>,
    pub sog_knots: f64,
    pub lon_deg: f64,
    pub lat_deg: f64,
    pub cog_deg: f64,
    pub true_heading: Option<u16>,
}

/// Decoded `!AIVDM` message.
#[derive(Debug, Clone, PartialEq)]
pub struct AisMessage {
    pub message_type: u8,
    pub repeat_indicator: u8,
    pub mmsi: u32,
    pub safety_device: Option<SafetyDevice>,
    pub position: Option<AisPosition>,
}

/// Errors returned by `!AIVDM` parsing.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum AisError {
    InvalidSentence,
    ChecksumMismatch,
    UnsupportedFragmentation,
    InvalidPayloadChar(u8),
    PayloadTooShort,
    UnsupportedMessageType(u8),
}

impl fmt::Display for AisError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidSentence => write!(f, "invalid !AIVDM NMEA sentence"),
            Self::ChecksumMismatch => write!(f, "NMEA checksum mismatch"),
            Self::UnsupportedFragmentation => write!(f, "multi-part !AIVDM requires reassembly"),
            Self::InvalidPayloadChar(b) => write!(f, "invalid 6-bit AIS payload char: {b:#x}"),
            Self::PayloadTooShort => write!(f, "AIS payload too short for message type"),
            Self::UnsupportedMessageType(t) => write!(f, "unrecognized AIS message type {t}"),
        }
    }
}

impl std::error::Error for AisError {}

/// Parse and decode a single-fragment `!AIVDM` (or `!AIVDO`) NMEA sentence.
pub fn decode_aivdm(sentence: &str) -> Result<AisMessage, AisError> {
    let trimmed = sentence.trim();
    let star_idx = trimmed.rfind('*').ok_or(AisError::InvalidSentence)?;
    let body = trimmed
        .strip_prefix('!')
        .and_then(|s| s.get(..star_idx - 1))
        .ok_or(AisError::InvalidSentence)?;
    let expected_csum = u8::from_str_radix(trimmed.get(star_idx + 1..).ok_or(AisError::InvalidSentence)?, 16)
        .map_err(|_| AisError::InvalidSentence)?;
    let actual_csum = body.bytes().fold(0u8, |acc, b| acc ^ b);
    if actual_csum != expected_csum {
        return Err(AisError::ChecksumMismatch);
    }

    let fields: Vec<&str> = body.split(',').collect();
    if fields.len() != 7 || (fields[0] != "AIVDM" && fields[0] != "AIVDO") {
        return Err(AisError::InvalidSentence);
    }
    let total_frags: u8 = fields[1].parse().map_err(|_| AisError::InvalidSentence)?;
    let frag_num: u8 = fields[2].parse().map_err(|_| AisError::InvalidSentence)?;
    if total_frags != 1 || frag_num != 1 {
        return Err(AisError::UnsupportedFragmentation);
    }
    let fill_bits: usize = fields[6].parse().map_err(|_| AisError::InvalidSentence)?;

    let bits = unpack_six_bit_payload(fields[5], fill_bits)?;
    decode_payload_bits(&bits)
}

/// Unpack 6-bit ASCII-armored AIS payload characters into a bit vector (`0` or `1` per bit).
pub fn unpack_six_bit_payload(payload: &str, fill_bits: usize) -> Result<Vec<u8>, AisError> {
    let mut bits = Vec::with_capacity(payload.len() * 6);
    for b in payload.bytes() {
        if !(48..=119).contains(&b) || (88..=95).contains(&b) {
            return Err(AisError::InvalidPayloadChar(b));
        }
        let mut val = b - 48;
        if val > 40 {
            val -= 8;
        }
        for shift in (0..6).rev() {
            bits.push((val >> shift) & 1);
        }
    }
    if fill_bits > 0 && bits.len() >= fill_bits {
        bits.truncate(bits.len() - fill_bits);
    }
    Ok(bits)
}

/// Decode an unpacked AIS bit vector into [`AisMessage`].
pub fn decode_payload_bits(bits: &[u8]) -> Result<AisMessage, AisError> {
    if bits.len() < 38 {
        return Err(AisError::PayloadTooShort);
    }
    let message_type = read_u32(bits, 0, 6) as u8;
    if !(1..=27).contains(&message_type) {
        return Err(AisError::UnsupportedMessageType(message_type));
    }
    let repeat_indicator = read_u32(bits, 6, 2) as u8;
    let mmsi = read_u32(bits, 8, 30);
    let safety_device = SafetyDevice::from_mmsi(mmsi);

    let position = match message_type {
        1..=3 => {
            if bits.len() < 168 {
                return Err(AisError::PayloadTooShort);
            }
            let nav_status = read_u32(bits, 38, 4) as u8;
            let sog_raw = read_u32(bits, 50, 10);
            let lon_raw = read_i32(bits, 61, 28);
            let lat_raw = read_i32(bits, 89, 27);
            let cog_raw = read_u32(bits, 116, 12);
            let hdg_raw = read_u32(bits, 128, 9) as u16;
            Some(AisPosition {
                nav_status: Some(nav_status),
                sog_knots: f64::from(sog_raw) / 10.0,
                lon_deg: f64::from(lon_raw) / 600_000.0,
                lat_deg: f64::from(lat_raw) / 600_000.0,
                cog_deg: f64::from(cog_raw) / 10.0,
                true_heading: if hdg_raw < 360 { Some(hdg_raw) } else { None },
            })
        }
        18 => {
            if bits.len() < 168 {
                return Err(AisError::PayloadTooShort);
            }
            let sog_raw = read_u32(bits, 46, 10);
            let lon_raw = read_i32(bits, 57, 28);
            let lat_raw = read_i32(bits, 85, 27);
            let cog_raw = read_u32(bits, 112, 12);
            let hdg_raw = read_u32(bits, 124, 9) as u16;
            Some(AisPosition {
                nav_status: None,
                sog_knots: f64::from(sog_raw) / 10.0,
                lon_deg: f64::from(lon_raw) / 600_000.0,
                lat_deg: f64::from(lat_raw) / 600_000.0,
                cog_deg: f64::from(cog_raw) / 10.0,
                true_heading: if hdg_raw < 360 { Some(hdg_raw) } else { None },
            })
        }
        _ => None,
    };

    Ok(AisMessage {
        message_type,
        repeat_indicator,
        mmsi,
        safety_device,
        position,
    })
}

fn read_u32(bits: &[u8], start: usize, len: usize) -> u32 {
    let mut val = 0u32;
    for &b in &bits[start..start + len] {
        val = (val << 1) | u32::from(b);
    }
    val
}

fn read_i32(bits: &[u8], start: usize, len: usize) -> i32 {
    let raw = read_u32(bits, start, len);
    let sign_bit = 1u32 << (len - 1);
    if raw & sign_bit != 0 {
        (raw | (!0u32 << len)) as i32
    } else {
        raw as i32
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn encode_aivdm(bits: &[u8]) -> String {
        let mut padded = bits.to_vec();
        let fill = (6 - (padded.len() % 6)) % 6;
        padded.resize(padded.len() + fill, 0);
        let mut payload = String::new();
        for chunk in padded.chunks_exact(6) {
            let mut val = 0u8;
            for &b in chunk {
                val = (val << 1) | b;
            }
            let ch = if val < 40 { val + 48 } else { val + 56 };
            payload.push(ch as char);
        }
        let body = format!("AIVDM,1,1,,A,{payload},{fill}");
        let csum = body.bytes().fold(0u8, |acc, b| acc ^ b);
        format!("!{body}*{csum:02X}")
    }

    fn push_bits(out: &mut Vec<u8>, val: u32, len: usize) {
        for shift in (0..len).rev() {
            out.push(((val >> shift) & 1) as u8);
        }
    }

    #[test]
    fn decodes_aivdm_type1_nyc_harbor_position() {
        // Standard ITU-R M.1371 Type 1 example sentence.
        let sentence = "!AIVDM,1,1,,B,177KQJ5000G?tO`K>RA1wUbN0TKH,0*5C";
        let msg = decode_aivdm(sentence).expect("valid AIVDM");
        assert_eq!(msg.message_type, 1);
        assert_eq!(msg.mmsi, 477_553_000);
        assert_eq!(msg.safety_device, None);
        let pos = msg.position.expect("type 1 position");
        assert!((pos.lat_deg - 47.5828).abs() < 0.001);
        assert!((pos.lon_deg + 122.3458).abs() < 0.001);
    }

    #[test]
    fn detects_sart_mob_epirb_prefixes_and_type18() {
        for (mmsi, expected) in [
            (970_123_456, SafetyDevice::Sart),
            (972_000_001, SafetyDevice::Mob),
            (974_999_999, SafetyDevice::Epirb),
        ] {
            let mut bits = Vec::with_capacity(168);
            push_bits(&mut bits, 18, 6); // Type 18 Class B
            push_bits(&mut bits, 0, 2);
            push_bits(&mut bits, mmsi, 30);
            push_bits(&mut bits, 0, 8); // reserved
            push_bits(&mut bits, 55, 10); // SOG 5.5 kt
            push_bits(&mut bits, 1, 1); // accuracy
            // NYC Harbor: lon -74.0445 deg, lat +40.6892 deg
            let lon_raw = (-74.0445_f64 * 600_000.0).round() as i32 as u32;
            let lat_raw = (40.6892_f64 * 600_000.0).round() as i32 as u32;
            push_bits(&mut bits, lon_raw, 28);
            push_bits(&mut bits, lat_raw, 27);
            push_bits(&mut bits, 1800, 12); // COG 180.0
            push_bits(&mut bits, 180, 9); // heading 180
            bits.resize(168, 0);

            let sentence = encode_aivdm(&bits);
            let msg = decode_aivdm(&sentence).expect("valid type 18");
            assert_eq!(msg.message_type, 18);
            assert_eq!(msg.safety_device, Some(expected));
            let pos = msg.position.unwrap();
            assert!((pos.lon_deg + 74.0445).abs() < 0.0005);
            assert!((pos.lat_deg - 40.6892).abs() < 0.0005);
        }
    }
}
