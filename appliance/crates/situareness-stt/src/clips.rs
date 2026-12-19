//! `STT-005` bounded Ogg/Opus clip ring buffer (500 clips, 10–15 MiB).
//!
//! The Opus codec is a plug point ([`OpusEncoder`]); this module owns valid
//! Ogg framing (`OggS`, CRC-32 poly 0x04C11DB7, `OpusHead`/`OpusTags`).

use std::collections::VecDeque;

pub const MAX_CLIPS: usize = 500;
pub const MIN_BUDGET: usize = 10 * 1024 * 1024;
pub const MAX_BUDGET: usize = 15 * 1024 * 1024;
pub const SAMPLE_RATE: u32 = 16_000;
/// 20 ms frame at 16 kHz.
pub const FRAME_SAMPLES: usize = 320;
/// Ogg Opus granule positions always count at 48 kHz.
pub const GRANULE_PER_FRAME: u64 = 960;
const PACKETS_PER_PAGE: usize = 50;

/// Opus encoder plug point (16 kHz mono, 20 ms frames).
pub trait OpusEncoder {
    /// Encode one `FRAME_SAMPLES` frame into one Opus packet.
    fn encode_frame(&mut self, pcm: &[f32]) -> Vec<u8>;
    /// Target bitrate in bits per second (16 000–24 000, CBR).
    fn bitrate(&self) -> u32;
    /// Samples of encoder lookahead (OpusHead pre-skip at 48 kHz).
    fn pre_skip(&self) -> u16 {
        312
    }
}

/// Deterministic constant-bitrate stand-in: packet size = bitrate*20ms/8.
#[derive(Debug, Clone)]
pub struct MockOpusEncoder {
    bitrate: u32,
}

impl MockOpusEncoder {
    pub fn new(bitrate: u32) -> Result<Self, ClipError> {
        if !(16_000..=24_000).contains(&bitrate) {
            return Err(ClipError::BadBitrate(bitrate));
        }
        Ok(Self { bitrate })
    }
}

impl OpusEncoder for MockOpusEncoder {
    fn encode_frame(&mut self, pcm: &[f32]) -> Vec<u8> {
        let n = (self.bitrate / 400) as usize; // bitrate * 0.02 / 8
        let e: f32 = pcm.iter().map(|v| v.abs()).sum();
        let seed = (e * 1000.0) as u32 as u8;
        // TOC byte: config 0 (SILK NB 10ms-ish placeholder), code 0.
        let mut v = vec![0x08u8];
        v.extend((1..n).map(|i| seed.wrapping_add(i as u8)));
        v
    }
    fn bitrate(&self) -> u32 {
        self.bitrate
    }
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ClipError {
    BadBitrate(u32),
    BadBudget(usize),
    Empty,
    TooLarge { bytes: usize, budget: usize },
}

impl std::fmt::Display for ClipError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for ClipError {}

// ------------------------------------------------------------------- Ogg

fn crc_table() -> [u32; 256] {
    let mut t = [0u32; 256];
    for (i, e) in t.iter_mut().enumerate() {
        let mut r = (i as u32) << 24;
        for _ in 0..8 {
            r = if r & 0x8000_0000 != 0 {
                (r << 1) ^ 0x04C1_1DB7
            } else {
                r << 1
            };
        }
        *e = r;
    }
    t
}

/// Ogg CRC-32 (poly 0x04C11DB7, init 0, no reflection, no final xor).
pub fn ogg_crc(data: &[u8]) -> u32 {
    let t = crc_table();
    data.iter()
        .fold(0u32, |c, b| (c << 8) ^ t[(((c >> 24) as u8) ^ b) as usize])
}

/// Build one Ogg page. `packets` are whole packets (none continued across pages).
pub fn ogg_page(
    serial: u32,
    seq: u32,
    header_type: u8,
    granule: u64,
    packets: &[&[u8]],
) -> Vec<u8> {
    let mut lacing = Vec::new();
    for p in packets {
        let mut n = p.len();
        while n >= 255 {
            lacing.push(255u8);
            n -= 255;
        }
        lacing.push(n as u8);
    }
    assert!(lacing.len() <= 255, "too many segments for one page");
    let mut pg = Vec::new();
    pg.extend_from_slice(b"OggS");
    pg.push(0);
    pg.push(header_type);
    pg.extend_from_slice(&granule.to_le_bytes());
    pg.extend_from_slice(&serial.to_le_bytes());
    pg.extend_from_slice(&seq.to_le_bytes());
    pg.extend_from_slice(&[0; 4]);
    pg.push(lacing.len() as u8);
    pg.extend_from_slice(&lacing);
    for p in packets {
        pg.extend_from_slice(p);
    }
    let crc = ogg_crc(&pg);
    pg[22..26].copy_from_slice(&crc.to_le_bytes());
    pg
}

pub fn opus_head(pre_skip: u16, input_rate: u32) -> Vec<u8> {
    let mut h = b"OpusHead".to_vec();
    h.push(1); // version
    h.push(1); // channels
    h.extend_from_slice(&pre_skip.to_le_bytes());
    h.extend_from_slice(&input_rate.to_le_bytes());
    h.extend_from_slice(&0i16.to_le_bytes()); // gain
    h.push(0); // mapping family
    h
}

pub fn opus_tags(vendor: &str) -> Vec<u8> {
    let mut t = b"OpusTags".to_vec();
    t.extend_from_slice(&(vendor.len() as u32).to_le_bytes());
    t.extend_from_slice(vendor.as_bytes());
    t.extend_from_slice(&0u32.to_le_bytes());
    t
}

/// Mux Opus packets (20 ms each) into a complete Ogg Opus stream.
#[allow(clippy::explicit_counter_loop)]
pub fn mux_ogg_opus(serial: u32, pre_skip: u16, packets: &[Vec<u8>]) -> Vec<u8> {
    let mut out = ogg_page(serial, 0, 0x02, 0, &[&opus_head(pre_skip, SAMPLE_RATE)]);
    out.extend(ogg_page(serial, 1, 0, 0, &[&opus_tags("situareness-stt")]));
    let mut seq = 2;
    let mut granule = 0u64;
    let chunks: Vec<&[Vec<u8>]> = packets.chunks(PACKETS_PER_PAGE).collect();
    for (i, ch) in chunks.iter().enumerate() {
        granule += ch.len() as u64 * GRANULE_PER_FRAME;
        let refs: Vec<&[u8]> = ch.iter().map(|p| p.as_slice()).collect();
        let ht = if i + 1 == chunks.len() { 0x04 } else { 0 };
        out.extend(ogg_page(serial, seq, ht, granule, &refs));
        seq += 1;
    }
    out
}

/// Parsed page summary used for validation.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct PageInfo {
    pub header_type: u8,
    pub granule: u64,
    pub serial: u32,
    pub seq: u32,
    pub payload_len: usize,
}

/// Walk and CRC-verify every page. `None` if malformed.
pub fn parse_pages(buf: &[u8]) -> Option<Vec<PageInfo>> {
    let mut pos = 0;
    let mut v = Vec::new();
    while pos < buf.len() {
        let h = buf.get(pos..pos + 27)?;
        if &h[..4] != b"OggS" || h[4] != 0 {
            return None;
        }
        let nseg = h[26] as usize;
        let lac = buf.get(pos + 27..pos + 27 + nseg)?;
        let payload: usize = lac.iter().map(|b| *b as usize).sum();
        let end = pos + 27 + nseg + payload;
        let mut page = buf.get(pos..end)?.to_vec();
        let stored = u32::from_le_bytes(page[22..26].try_into().ok()?);
        page[22..26].fill(0);
        if ogg_crc(&page) != stored {
            return None;
        }
        v.push(PageInfo {
            header_type: h[5],
            granule: u64::from_le_bytes(h[6..14].try_into().ok()?),
            serial: u32::from_le_bytes(h[14..18].try_into().ok()?),
            seq: u32::from_le_bytes(h[18..22].try_into().ok()?),
            payload_len: payload,
        });
        pos = end;
    }
    Some(v)
}

// ------------------------------------------------------------------ ring

#[derive(Debug, Clone, PartialEq)]
pub struct ClipMeta {
    pub id: u64,
    pub channel: String,
    pub start_unix_ms: u64,
    pub duration_ms: u32,
    pub bytes: usize,
}

#[derive(Debug, Clone)]
pub struct Clip {
    pub meta: ClipMeta,
    /// Complete Ogg Opus file.
    pub ogg: Vec<u8>,
}

/// Bounded ring: at most 500 clips and a byte budget, evicting oldest first.
#[derive(Debug)]
pub struct ClipRing {
    clips: VecDeque<Clip>,
    budget: usize,
    max_clips: usize,
    bytes: usize,
    next_id: u64,
}

impl Default for ClipRing {
    fn default() -> Self {
        Self::new(12 * 1024 * 1024).unwrap()
    }
}

impl ClipRing {
    /// `budget_bytes` must be within 10–15 MiB.
    pub fn new(budget_bytes: usize) -> Result<Self, ClipError> {
        if !(MIN_BUDGET..=MAX_BUDGET).contains(&budget_bytes) {
            return Err(ClipError::BadBudget(budget_bytes));
        }
        Ok(Self::unchecked(budget_bytes, MAX_CLIPS))
    }
    fn unchecked(budget: usize, max_clips: usize) -> Self {
        Self {
            clips: VecDeque::new(),
            budget,
            max_clips,
            bytes: 0,
            next_id: 1,
        }
    }
    pub fn len(&self) -> usize {
        self.clips.len()
    }
    pub fn is_empty(&self) -> bool {
        self.clips.is_empty()
    }
    pub fn total_bytes(&self) -> usize {
        self.bytes
    }

    /// Encode 16 kHz mono PCM and store it; returns the new clip id.
    pub fn insert(
        &mut self,
        enc: &mut dyn OpusEncoder,
        pcm: &[f32],
        channel: &str,
        start_unix_ms: u64,
    ) -> Result<u64, ClipError> {
        if pcm.is_empty() {
            return Err(ClipError::Empty);
        }
        let mut packets = Vec::new();
        for f in pcm.chunks(FRAME_SAMPLES) {
            let mut frame = f.to_vec();
            frame.resize(FRAME_SAMPLES, 0.0);
            packets.push(enc.encode_frame(&frame));
        }
        let id = self.next_id;
        let ogg = mux_ogg_opus(id as u32 ^ 0x5354_5400, enc.pre_skip(), &packets);
        let duration_ms = (packets.len() * 20) as u32;
        self.insert_ogg(ogg, channel, start_unix_ms, duration_ms)
    }

    /// Store an already-muxed Ogg Opus file.
    pub fn insert_ogg(
        &mut self,
        ogg: Vec<u8>,
        channel: &str,
        start_unix_ms: u64,
        duration_ms: u32,
    ) -> Result<u64, ClipError> {
        if ogg.len() > self.budget {
            return Err(ClipError::TooLarge {
                bytes: ogg.len(),
                budget: self.budget,
            });
        }
        while self.clips.len() >= self.max_clips || self.bytes + ogg.len() > self.budget {
            let old = self.clips.pop_front().expect("budget invariant");
            self.bytes -= old.ogg.len();
        }
        let id = self.next_id;
        self.next_id += 1;
        self.bytes += ogg.len();
        self.clips.push_back(Clip {
            meta: ClipMeta {
                id,
                channel: channel.into(),
                start_unix_ms,
                duration_ms,
                bytes: ogg.len(),
            },
            ogg,
        });
        Ok(id)
    }

    pub fn get(&self, id: u64) -> Option<&Clip> {
        let first = self.clips.front()?.meta.id;
        if id < first {
            return None;
        }
        self.clips
            .get((id - first) as usize)
            .filter(|c| c.meta.id == id)
    }

    /// Metadata, oldest first.
    pub fn list_meta(&self) -> Vec<ClipMeta> {
        self.clips.iter().map(|c| c.meta.clone()).collect()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testsig::sine;

    #[test]
    fn crc_known_vector() {
        // CRC-32/BZIP2-style (MSB-first, init 0, no xor) check value for "123456789".
        assert_eq!(ogg_crc(b"123456789"), 0x89A1_897F);
    }

    #[test]
    fn valid_ogg_structure() {
        let mut enc = MockOpusEncoder::new(20_000).unwrap();
        let mut ring = ClipRing::default();
        let id = ring
            .insert(&mut enc, &sine(16000.0, 600.0, 3.0, 0.3), "ch1", 1_000)
            .unwrap();
        let clip = ring.get(id).unwrap();
        assert!(clip.ogg.starts_with(b"OggS"));
        assert_eq!(clip.meta.duration_ms, 3000);
        let pages = parse_pages(&clip.ogg).expect("valid crc");
        assert_eq!(pages[0].header_type, 0x02); // BOS
        assert!(clip.ogg.windows(8).any(|w| w == b"OpusHead"));
        assert!(clip.ogg.windows(8).any(|w| w == b"OpusTags"));
        assert_eq!(pages.last().unwrap().header_type & 0x04, 0x04); // EOS
        assert_eq!(pages.last().unwrap().granule, 150 * 960);
        for (i, p) in pages.iter().enumerate() {
            assert_eq!(p.seq, i as u32);
        }
        // 20 kbps CBR → 50 byte packets
        let audio: usize = pages[2..].iter().map(|p| p.payload_len).sum();
        assert_eq!(audio, 150 * 50);
        // tamper detection
        let mut bad = clip.ogg.clone();
        let n = bad.len();
        bad[n - 1] ^= 1;
        assert!(parse_pages(&bad).is_none());
    }

    #[test]
    fn long_packets_use_lacing() {
        let big = vec![7u8; 600];
        let pg = ogg_page(1, 0, 0, 0, &[&big]);
        assert_eq!(pg[26], 3); // 255+255+90
        assert!(parse_pages(&pg).is_some());
    }

    #[test]
    fn bitrate_and_budget_validation() {
        assert!(MockOpusEncoder::new(8_000).is_err());
        assert!(MockOpusEncoder::new(32_000).is_err());
        assert!(ClipRing::new(1024).is_err());
        assert!(ClipRing::new(16 * 1024 * 1024).is_err());
        assert!(ClipRing::new(10 * 1024 * 1024).is_ok());
        assert_eq!(
            ClipRing::default().insert_ogg(vec![0; 13 * 1024 * 1024], "c", 0, 0),
            Err(ClipError::TooLarge {
                bytes: 13 * 1024 * 1024,
                budget: 12 * 1024 * 1024
            })
        );
    }

    #[test]
    fn count_cap_evicts_oldest() {
        let mut ring = ClipRing::default();
        for i in 0..520u64 {
            ring.insert_ogg(vec![1; 100], "c", i, 1).unwrap();
        }
        assert_eq!(ring.len(), 500);
        assert!(ring.get(20).is_none());
        assert!(ring.get(21).is_some());
        assert!(ring.get(520).is_some());
        assert!(ring.get(521).is_none());
        let m = ring.list_meta();
        assert_eq!(m.first().unwrap().id, 21);
        assert_eq!(m.last().unwrap().id, 520);
    }

    #[test]
    fn byte_budget_evicts_oldest() {
        let mut ring = ClipRing::new(10 * 1024 * 1024).unwrap();
        let mb = 1024 * 1024;
        for _ in 0..25 {
            ring.insert_ogg(vec![0; mb], "c", 0, 0).unwrap();
        }
        assert_eq!(ring.len(), 10);
        assert_eq!(ring.total_bytes(), 10 * mb);
        assert!(ring.get(15).is_none());
        assert!(ring.get(16).is_some());
        // big clip evicts several
        ring.insert_ogg(vec![0; 4 * mb], "c", 0, 0).unwrap();
        assert!(ring.total_bytes() <= 10 * mb);
        assert_eq!(ring.len(), 7);
        assert_eq!(
            ring.insert(&mut MockOpusEncoder::new(16000).unwrap(), &[], "c", 0),
            Err(ClipError::Empty)
        );
    }
}
