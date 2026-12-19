//! NOAA/EAS SAME 520.83-baud AFSK demodulator, 3-burst bit voter, ZCZC parser, and 10.86s dedup (`RF-003`).

use std::collections::HashMap;
use std::f64::consts::PI;
use std::fmt;

/// SAME AFSK baud rate (520.833... baud, 1.92 ms per bit).
pub const SAME_BAUD_RATE: f64 = 520.833_333_333_333_4;
/// SAME mark frequency (Hz, bit 1).
pub const SAME_MARK_HZ: f64 = 2083.333_333_333_333_5;
/// SAME space frequency (Hz, bit 0).
pub const SAME_SPACE_HZ: f64 = 1562.5;
/// SAME preamble byte (`0xAB`, transmitted LSB-first).
pub const SAME_PREAMBLE_BYTE: u8 = 0xAB;
/// Number of preamble bytes per burst.
pub const SAME_PREAMBLE_COUNT: usize = 16;
/// Duplicate header suppression window (10.86 seconds = 10,860 ms).
pub const SUPPRESSION_WINDOW_MS: u64 = 10_860;

/// Errors returned by SAME demodulation, voting, or ZCZC parsing.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SameError {
    NoPreambleFound,
    InvalidBurstCount(usize),
    InvalidUtf8,
    MalformedHeader(String),
}

impl fmt::Display for SameError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::NoPreambleFound => write!(f, "no SAME 0xAB preamble found in audio"),
            Self::InvalidBurstCount(n) => write!(f, "expected 3 SAME bursts for voting, got {n}"),
            Self::InvalidUtf8 => write!(f, "voted SAME header is not valid ASCII/UTF-8"),
            Self::MalformedHeader(s) => write!(f, "malformed SAME ZCZC header: {s}"),
        }
    }
}

impl std::error::Error for SameError {}

/// Parsed `ZCZC-ORG-EEE-PSSCCC+TTTT-JJJHHMM-LLLLLLLL-` header.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SameHeader {
    pub originator: String,
    pub event: String,
    pub fips: Vec<String>,
    pub duration: String,
    pub duration_minutes: u32,
    pub issue_time: String,
    pub callsign: String,
    pub raw: String,
}

impl SameHeader {
    /// Parse a SAME ZCZC header string.
    pub fn parse(raw: &str) -> Result<Self, SameError> {
        let trimmed = raw.trim();
        let body = trimmed
            .strip_prefix("ZCZC-")
            .and_then(|s| s.strip_suffix('-'))
            .ok_or_else(|| SameError::MalformedHeader(trimmed.to_string()))?;

        // Expected structure: ORG-EEE-PSSCCC[-PSSCCC...]+TTTT-JJJHHMM-LLLLLLLL
        let plus_idx = body
            .find('+')
            .ok_or_else(|| SameError::MalformedHeader(trimmed.to_string()))?;
        let left = &body[..plus_idx];
        let right = &body[plus_idx + 1..];

        let left_parts: Vec<&str> = left.split('-').collect();
        if left_parts.len() < 3 {
            return Err(SameError::MalformedHeader(trimmed.to_string()));
        }
        let originator = left_parts[0];
        let event = left_parts[1];
        if originator.len() != 3 || event.len() != 3 {
            return Err(SameError::MalformedHeader(trimmed.to_string()));
        }
        let fips: Vec<String> = left_parts[2..].iter().map(|s| (*s).to_string()).collect();
        if fips.is_empty() || fips.iter().any(|c| c.len() != 6 || !c.chars().all(|ch| ch.is_ascii_digit())) {
            return Err(SameError::MalformedHeader(trimmed.to_string()));
        }

        let right_parts: Vec<&str> = right.split('-').collect();
        if right_parts.len() != 3 {
            return Err(SameError::MalformedHeader(trimmed.to_string()));
        }
        let duration = right_parts[0];
        let issue_time = right_parts[1];
        let callsign = right_parts[2];

        if duration.len() != 4 || !duration.chars().all(|c| c.is_ascii_digit()) {
            return Err(SameError::MalformedHeader(trimmed.to_string()));
        }
        let hh: u32 = duration[..2].parse().map_err(|_| SameError::MalformedHeader(trimmed.to_string()))?;
        let mm: u32 = duration[2..].parse().map_err(|_| SameError::MalformedHeader(trimmed.to_string()))?;
        let duration_minutes = hh * 60 + mm;

        if issue_time.len() != 7 || !issue_time.chars().all(|c| c.is_ascii_digit()) {
            return Err(SameError::MalformedHeader(trimmed.to_string()));
        }
        if callsign.is_empty() {
            return Err(SameError::MalformedHeader(trimmed.to_string()));
        }

        Ok(Self {
            originator: originator.to_string(),
            event: event.to_string(),
            fips,
            duration: duration.to_string(),
            duration_minutes,
            issue_time: issue_time.to_string(),
            callsign: callsign.to_string(),
            raw: trimmed.to_string(),
        })
    }

    /// Canonical deduplication key (ignores nothing; full ZCZC header).
    pub fn dedup_key(&self) -> &str {
        &self.raw
    }
}

/// Encode a SAME header into a single 520.83-baud AFSK audio burst (with 16× `0xAB` preamble).
pub fn encode_afsk_burst(header: &str, sample_rate_hz: u32) -> Vec<f32> {
    let mut bytes = Vec::with_capacity(SAME_PREAMBLE_COUNT + header.len());
    bytes.resize(SAME_PREAMBLE_COUNT, SAME_PREAMBLE_BYTE);
    bytes.extend_from_slice(header.as_bytes());

    let samples_per_bit = f64::from(sample_rate_hz) / SAME_BAUD_RATE;
    let total_bits = bytes.len() * 8;
    let total_samples = (total_bits as f64 * samples_per_bit).ceil() as usize;
    let mut out = Vec::with_capacity(total_samples);
    let mut phase = 0.0_f64;

    for byte in bytes {
        for bit_idx in 0..8 {
            let bit = (byte >> bit_idx) & 1;
            let freq = if bit == 1 { SAME_MARK_HZ } else { SAME_SPACE_HZ };
            let phase_step = 2.0 * PI * freq / f64::from(sample_rate_hz);
            let bit_start_sample = out.len();
            let target_end = ((bit_start_sample as f64 / samples_per_bit).round() + 1.0) * samples_per_bit;
            let count = (target_end.round() as usize).saturating_sub(bit_start_sample).max(1);
            for _ in 0..count {
                out.push(phase.sin() as f32);
                phase += phase_step;
                if phase > 2.0 * PI {
                    phase -= 2.0 * PI;
                }
            }
        }
    }
    out
}

/// Demodulate a single 520.83-baud AFSK burst into raw header bytes (starting at `ZCZC-`).
pub fn demodulate_afsk_burst(samples: &[f32], sample_rate_hz: u32) -> Result<Vec<u8>, SameError> {
    let samples_per_bit = f64::from(sample_rate_hz) / SAME_BAUD_RATE;
    let bit_len = samples_per_bit.round() as usize;
    if bit_len < 4 || samples.len() < bit_len * 24 {
        return Err(SameError::NoPreambleFound);
    }

    // Coarse-to-fine search over bit offset (quarter-bit steps) for two consecutive 0xAB bytes.
    let step = (bit_len / 4).max(1);
    let mut start_sample = None;

    'outer: for offset in (0..samples.len().saturating_sub(bit_len * 16)).step_by(step) {
        let b0 = decode_byte_at(samples, offset as f64, samples_per_bit, sample_rate_hz);
        if b0 == SAME_PREAMBLE_BYTE {
            let b1 = decode_byte_at(
                samples,
                offset as f64 + 8.0 * samples_per_bit,
                samples_per_bit,
                sample_rate_hz,
            );
            if b1 == SAME_PREAMBLE_BYTE {
                start_sample = Some(offset as f64);
                break 'outer;
            }
        }
    }

    let mut cursor = start_sample.ok_or(SameError::NoPreambleFound)?;
    let byte_len = 8.0 * samples_per_bit;

    // Skip all remaining 0xAB preamble bytes.
    while (cursor + byte_len) as usize <= samples.len() {
        let b = decode_byte_at(samples, cursor, samples_per_bit, sample_rate_hz);
        cursor += byte_len;
        if b != SAME_PREAMBLE_BYTE {
            // Re-collect this first non-preamble byte and continue.
            let mut out = vec![b];
            while (cursor + byte_len) as usize <= samples.len() {
                let next_b = decode_byte_at(samples, cursor, samples_per_bit, sample_rate_hz);
                cursor += byte_len;
                if next_b == 0 || next_b == SAME_PREAMBLE_BYTE {
                    break;
                }
                out.push(next_b);
            }
            return Ok(out);
        }
    }

    Err(SameError::NoPreambleFound)
}

fn decode_byte_at(samples: &[f32], start: f64, samples_per_bit: f64, sample_rate_hz: u32) -> u8 {
    let mut byte = 0u8;
    for bit_idx in 0..8 {
        let bit_start = (start + (bit_idx as f64) * samples_per_bit).round() as usize;
        let bit_end = (start + ((bit_idx + 1) as f64) * samples_per_bit).round() as usize;
        if bit_end > samples.len() {
            return 0;
        }
        let slice = &samples[bit_start..bit_end];
        let mark = tone_power(slice, sample_rate_hz, SAME_MARK_HZ);
        let space = tone_power(slice, sample_rate_hz, SAME_SPACE_HZ);
        if mark > space {
            byte |= 1 << bit_idx;
        }
    }
    byte
}

fn tone_power(samples: &[f32], sample_rate_hz: u32, freq_hz: f64) -> f64 {
    let omega = 2.0 * PI * freq_hz / f64::from(sample_rate_hz);
    let mut re = 0.0_f64;
    let mut im = 0.0_f64;
    for (idx, &x) in samples.iter().enumerate() {
        let (s, c) = (omega * idx as f64).sin_cos();
        re += f64::from(x) * c;
        im += f64::from(x) * s;
    }
    re * re + im * im
}

/// Perform 2-of-3 bit-level majority voting across 3 SAME bursts.
pub fn vote_bursts(bursts: &[&[u8]]) -> Result<String, SameError> {
    if bursts.len() != 3 {
        return Err(SameError::InvalidBurstCount(bursts.len()));
    }
    let min_len = bursts.iter().map(|b| b.len()).min().unwrap_or(0);
    if min_len == 0 {
        return Err(SameError::MalformedHeader("empty burst".to_string()));
    }

    let mut voted = Vec::with_capacity(min_len);
    for i in 0..min_len {
        let a = bursts[0][i];
        let b = bursts[1][i];
        let c = bursts[2][i];
        // Bitwise 2-of-3 majority across all 8 bits simultaneously.
        voted.push((a & b) | (b & c) | (a & c));
    }

    String::from_utf8(voted).map_err(|_| SameError::InvalidUtf8)
}

/// Outcome of checking a SAME header against the 10.86s duplicate suppression window.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DedupOutcome {
    Accepted,
    SuppressedDuplicate,
}

/// Deterministic 10.86-second SAME header deduplicator.
#[derive(Debug, Default)]
pub struct SameDeduplicator {
    seen: HashMap<String, u64>,
}

impl SameDeduplicator {
    pub fn new() -> Self {
        Self::default()
    }

    /// Record a header at `now_ms`, suppressing duplicates within [`SUPPRESSION_WINDOW_MS`] (10.86s).
    pub fn check_and_record(&mut self, header: &SameHeader, now_ms: u64) -> DedupOutcome {
        let key = header.dedup_key();
        if let Some(&prev_ms) = self.seen.get(key) {
            if now_ms.saturating_sub(prev_ms) <= SUPPRESSION_WINDOW_MS {
                return DedupOutcome::SuppressedDuplicate;
            }
        }
        self.seen.insert(key.to_string(), now_ms);
        DedupOutcome::Accepted
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const NYC_TOR_HEADER: &str = "ZCZC-WXR-TOR-036061+0030-3521845-KOKX/NWS-";

    #[test]
    fn round_trip_afsk_vote_and_parse_nyc_tornado() {
        let sample_rate = 48_000;
        let clean_burst = encode_afsk_burst(NYC_TOR_HEADER, sample_rate);

        let b0 = demodulate_afsk_burst(&clean_burst, sample_rate).expect("burst 0");
        let mut b1 = demodulate_afsk_burst(&clean_burst, sample_rate).expect("burst 1");
        let mut b2 = demodulate_afsk_burst(&clean_burst, sample_rate).expect("burst 2");

        // Inject distinct single-bit corruptions into bursts 1 and 2; 2-of-3 voter must recover cleanly.
        b1[6] ^= 0x04;
        b2[12] ^= 0x10;

        let voted = vote_bursts(&[&b0, &b1, &b2]).expect("voted header");
        assert_eq!(voted, NYC_TOR_HEADER);

        let parsed = SameHeader::parse(&voted).expect("parsed ZCZC");
        assert_eq!(parsed.originator, "WXR");
        assert_eq!(parsed.event, "TOR");
        assert_eq!(parsed.fips, vec!["036061"]);
        assert_eq!(parsed.duration, "0030");
        assert_eq!(parsed.duration_minutes, 30);
        assert_eq!(parsed.issue_time, "3521845");
        assert_eq!(parsed.callsign, "KOKX/NWS");
    }

    #[test]
    fn duplicate_suppression_window_10_86s() {
        let header = SameHeader::parse(NYC_TOR_HEADER).unwrap();
        let mut dedup = SameDeduplicator::new();

        assert_eq!(dedup.check_and_record(&header, 1_000), DedupOutcome::Accepted);
        assert_eq!(
            dedup.check_and_record(&header, 11_860),
            DedupOutcome::SuppressedDuplicate
        );
        assert_eq!(dedup.check_and_record(&header, 11_861), DedupOutcome::Accepted);
    }
}
