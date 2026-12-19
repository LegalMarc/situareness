//! PMTiles v3 reader (`APP-003`): header, directories, Hilbert tile ids, gzip, file backend,
//! bounded LRU directory cache and HTTP `Range` parsing. No `mmap`; reads use seek+read.

use std::collections::VecDeque;
use std::fs::File;
use std::io::{self, Read, Seek, SeekFrom};
use std::path::Path;
use std::sync::{Arc, Mutex};

use crate::wal::crc32;

pub const HEADER_LEN: usize = 127;

#[derive(Debug)]
pub enum PmError {
    Io(io::Error),
    BadMagic,
    BadVersion(u8),
    Truncated,
    Corrupt(&'static str),
    UnsupportedCompression(u8),
    TooDeep,
}
impl From<io::Error> for PmError {
    fn from(e: io::Error) -> Self {
        PmError::Io(e)
    }
}
impl std::fmt::Display for PmError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "pmtiles: {self:?}")
    }
}
impl std::error::Error for PmError {}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Compression {
    Unknown,
    None,
    Gzip,
    Brotli,
    Zstd,
}
impl Compression {
    fn from_u8(v: u8) -> Self {
        match v {
            1 => Self::None,
            2 => Self::Gzip,
            3 => Self::Brotli,
            4 => Self::Zstd,
            _ => Self::Unknown,
        }
    }
}

#[derive(Debug, Clone, PartialEq)]
pub struct Header {
    pub root_offset: u64,
    pub root_length: u64,
    pub metadata_offset: u64,
    pub metadata_length: u64,
    pub leaf_offset: u64,
    pub leaf_length: u64,
    pub tile_data_offset: u64,
    pub tile_data_length: u64,
    pub addressed_tiles: u64,
    pub tile_entries: u64,
    pub tile_contents: u64,
    pub clustered: bool,
    pub internal_compression: Compression,
    pub tile_compression: Compression,
    pub tile_type: u8,
    pub min_zoom: u8,
    pub max_zoom: u8,
    pub min_lon_e7: i32,
    pub min_lat_e7: i32,
    pub max_lon_e7: i32,
    pub max_lat_e7: i32,
    pub center_zoom: u8,
    pub center_lon_e7: i32,
    pub center_lat_e7: i32,
}

fn u64_at(b: &[u8], o: usize) -> u64 {
    let mut a = [0u8; 8];
    a.copy_from_slice(&b[o..o + 8]);
    u64::from_le_bytes(a)
}
fn i32_at(b: &[u8], o: usize) -> i32 {
    i32::from_le_bytes([b[o], b[o + 1], b[o + 2], b[o + 3]])
}

impl Header {
    pub fn parse(b: &[u8]) -> Result<Header, PmError> {
        if b.len() < HEADER_LEN {
            return Err(PmError::Truncated);
        }
        if &b[0..7] != b"PMTiles" {
            return Err(PmError::BadMagic);
        }
        if b[7] != 3 {
            return Err(PmError::BadVersion(b[7]));
        }
        Ok(Header {
            root_offset: u64_at(b, 8),
            root_length: u64_at(b, 16),
            metadata_offset: u64_at(b, 24),
            metadata_length: u64_at(b, 32),
            leaf_offset: u64_at(b, 40),
            leaf_length: u64_at(b, 48),
            tile_data_offset: u64_at(b, 56),
            tile_data_length: u64_at(b, 64),
            addressed_tiles: u64_at(b, 72),
            tile_entries: u64_at(b, 80),
            tile_contents: u64_at(b, 88),
            clustered: b[96] == 1,
            internal_compression: Compression::from_u8(b[97]),
            tile_compression: Compression::from_u8(b[98]),
            tile_type: b[99],
            min_zoom: b[100],
            max_zoom: b[101],
            min_lon_e7: i32_at(b, 102),
            min_lat_e7: i32_at(b, 106),
            max_lon_e7: i32_at(b, 110),
            max_lat_e7: i32_at(b, 114),
            center_zoom: b[118],
            center_lon_e7: i32_at(b, 119),
            center_lat_e7: i32_at(b, 123),
        })
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Entry {
    pub tile_id: u64,
    pub offset: u64,
    pub length: u32,
    /// `0` means this entry points at a leaf directory.
    pub run_length: u32,
}

pub fn read_varint(b: &[u8], pos: &mut usize) -> Result<u64, PmError> {
    let mut v: u64 = 0;
    for shift in (0..70).step_by(7) {
        let byte = *b.get(*pos).ok_or(PmError::Truncated)?;
        *pos += 1;
        if shift == 63 && byte > 1 {
            return Err(PmError::Corrupt("varint overflow"));
        }
        v |= ((byte & 0x7f) as u64) << shift;
        if byte & 0x80 == 0 {
            return Ok(v);
        }
    }
    Err(PmError::Corrupt("varint too long"))
}

/// Decode a (decompressed) directory.
pub fn decode_directory(b: &[u8]) -> Result<Vec<Entry>, PmError> {
    let mut pos = 0;
    let n = read_varint(b, &mut pos)? as usize;
    if n > b.len() {
        return Err(PmError::Corrupt("entry count"));
    }
    let mut es = vec![Entry { tile_id: 0, offset: 0, length: 0, run_length: 0 }; n];
    let mut last = 0u64;
    for e in es.iter_mut() {
        last = last.checked_add(read_varint(b, &mut pos)?).ok_or(PmError::Corrupt("tile id"))?;
        e.tile_id = last;
    }
    for e in es.iter_mut() {
        e.run_length = read_varint(b, &mut pos)? as u32;
    }
    for e in es.iter_mut() {
        e.length = read_varint(b, &mut pos)? as u32;
    }
    for i in 0..n {
        let v = read_varint(b, &mut pos)?;
        es[i].offset = if v == 0 && i > 0 {
            es[i - 1].offset + es[i - 1].length as u64
        } else {
            v.checked_sub(1).ok_or(PmError::Corrupt("offset"))?
        };
    }
    Ok(es)
}

/// Encode a directory (used by tests and tooling).
pub fn encode_directory(es: &[Entry]) -> Vec<u8> {
    fn put(out: &mut Vec<u8>, mut v: u64) {
        while v >= 0x80 {
            out.push((v as u8 & 0x7f) | 0x80);
            v >>= 7;
        }
        out.push(v as u8);
    }
    let mut o = Vec::new();
    put(&mut o, es.len() as u64);
    let mut last = 0;
    for e in es {
        put(&mut o, e.tile_id - last);
        last = e.tile_id;
    }
    for e in es {
        put(&mut o, e.run_length as u64);
    }
    for e in es {
        put(&mut o, e.length as u64);
    }
    for (i, e) in es.iter().enumerate() {
        if i > 0 && e.offset == es[i - 1].offset + es[i - 1].length as u64 {
            put(&mut o, 0);
        } else {
            put(&mut o, e.offset + 1);
        }
    }
    o
}

/// Hilbert-curve tile id for `z/x/y`.
pub fn zxy_to_tile_id(z: u8, x: u32, y: u32) -> Option<u64> {
    if z > 31 {
        return None;
    }
    let n: u64 = 1u64 << z;
    if (x as u64) >= n || (y as u64) >= n {
        return None;
    }
    let base: u64 = ((1u64 << (2 * z as u32)) - 1) / 3;
    let (mut tx, mut ty) = (x as u64, y as u64);
    let mut d = 0u64;
    let mut s = n / 2;
    while s > 0 {
        let rx = u64::from(tx & s > 0);
        let ry = u64::from(ty & s > 0);
        d += s * s * ((3 * rx) ^ ry);
        if ry == 0 {
            if rx == 1 {
                tx = s.wrapping_sub(1).wrapping_sub(tx) & (n - 1);
                ty = s.wrapping_sub(1).wrapping_sub(ty) & (n - 1);
            }
            std::mem::swap(&mut tx, &mut ty);
        }
        s /= 2;
    }
    Some(base + d)
}

// ---------------------------------------------------------------- inflate (RFC 1951)

struct Bits<'a> {
    d: &'a [u8],
    pos: usize,
    bit: u32,
    nbits: u32,
}
impl<'a> Bits<'a> {
    fn need(&mut self, n: u32) -> Result<u32, PmError> {
        while self.nbits < n {
            let b = *self.d.get(self.pos).ok_or(PmError::Truncated)?;
            self.pos += 1;
            self.bit |= (b as u32) << self.nbits;
            self.nbits += 8;
        }
        let v = self.bit & ((1u64 << n) - 1) as u32;
        self.bit = ((self.bit as u64) >> n) as u32;
        self.nbits -= n;
        Ok(v)
    }
}

struct Huff {
    counts: [u16; 16],
    symbols: Vec<u16>,
}
impl Huff {
    fn new(lengths: &[u8]) -> Result<Huff, PmError> {
        let mut counts = [0u16; 16];
        for &l in lengths {
            counts[l as usize] += 1;
        }
        counts[0] = 0;
        let mut left: i32 = 1;
        for c in counts.iter().skip(1) {
            left = (left << 1) - *c as i32;
            if left < 0 {
                return Err(PmError::Corrupt("over-subscribed huffman"));
            }
        }
        let mut offs = [0u16; 16];
        for i in 1..15 {
            offs[i + 1] = offs[i] + counts[i];
        }
        let mut symbols = vec![0u16; lengths.len()];
        for (s, &l) in lengths.iter().enumerate() {
            if l != 0 {
                symbols[offs[l as usize] as usize] = s as u16;
                offs[l as usize] += 1;
            }
        }
        Ok(Huff { counts, symbols })
    }
    fn decode(&self, b: &mut Bits) -> Result<u16, PmError> {
        let (mut code, mut first, mut index) = (0i32, 0i32, 0i32);
        for len in 1..16 {
            code |= b.need(1)? as i32;
            let count = self.counts[len] as i32;
            if code - count < first {
                return Ok(self.symbols[(index + (code - first)) as usize]);
            }
            index += count;
            first = (first + count) << 1;
            code <<= 1;
        }
        Err(PmError::Corrupt("bad huffman code"))
    }
}

const LBASE: [u16; 29] = [
    3, 4, 5, 6, 7, 8, 9, 10, 11, 13, 15, 17, 19, 23, 27, 31, 35, 43, 51, 59, 67, 83, 99, 115, 131, 163, 195, 227, 258,
];
const LEXT: [u8; 29] = [0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 2, 2, 2, 2, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5, 0];
const DBASE: [u16; 30] = [
    1, 2, 3, 4, 5, 7, 9, 13, 17, 25, 33, 49, 65, 97, 129, 193, 257, 385, 513, 769, 1025, 1537, 2049, 3073, 4097, 6145,
    8193, 12289, 16385, 24577,
];
const DEXT: [u8; 30] = [
    0, 0, 0, 0, 1, 1, 2, 2, 3, 3, 4, 4, 5, 5, 6, 6, 7, 7, 8, 8, 9, 9, 10, 10, 11, 11, 12, 12, 13, 13,
];

/// Maximum inflated size accepted (zip-bomb guard).
pub const MAX_INFLATE: usize = 256 * 1024 * 1024;

fn codes(b: &mut Bits, out: &mut Vec<u8>, lit: &Huff, dist: &Huff) -> Result<(), PmError> {
    loop {
        let sym = lit.decode(b)? as usize;
        match sym {
            0..=255 => out.push(sym as u8),
            256 => return Ok(()),
            257..=285 => {
                let i = sym - 257;
                let len = LBASE[i] as usize + b.need(LEXT[i] as u32)? as usize;
                let ds = dist.decode(b)? as usize;
                if ds >= 30 {
                    return Err(PmError::Corrupt("bad distance symbol"));
                }
                let d = DBASE[ds] as usize + b.need(DEXT[ds] as u32)? as usize;
                if d > out.len() {
                    return Err(PmError::Corrupt("distance too far"));
                }
                for _ in 0..len {
                    out.push(out[out.len() - d]);
                }
            }
            _ => return Err(PmError::Corrupt("bad literal symbol")),
        }
        if out.len() > MAX_INFLATE {
            return Err(PmError::Corrupt("inflate too large"));
        }
    }
}

/// Raw DEFLATE decode. Returns output and number of input bytes consumed.
pub fn inflate(data: &[u8]) -> Result<(Vec<u8>, usize), PmError> {
    let mut b = Bits { d: data, pos: 0, bit: 0, nbits: 0 };
    let mut out = Vec::new();
    loop {
        let last = b.need(1)?;
        match b.need(2)? {
            0 => {
                b.bit = 0;
                b.nbits = 0;
                let p = b.pos;
                if p + 4 > data.len() {
                    return Err(PmError::Truncated);
                }
                let len = u16::from_le_bytes([data[p], data[p + 1]]) as usize;
                let nlen = u16::from_le_bytes([data[p + 2], data[p + 3]]) as usize;
                if len != (!nlen & 0xffff) {
                    return Err(PmError::Corrupt("stored length"));
                }
                if p + 4 + len > data.len() {
                    return Err(PmError::Truncated);
                }
                out.extend_from_slice(&data[p + 4..p + 4 + len]);
                b.pos = p + 4 + len;
            }
            1 => {
                let mut l = [8u8; 288];
                l[144..256].fill(9);
                l[256..280].fill(7);
                codes(&mut b, &mut out, &Huff::new(&l)?, &Huff::new(&[5u8; 30])?)?;
            }
            2 => {
                let nlen = b.need(5)? as usize + 257;
                let ndist = b.need(5)? as usize + 1;
                let ncode = b.need(4)? as usize + 4;
                if nlen > 286 || ndist > 30 {
                    return Err(PmError::Corrupt("too many codes"));
                }
                const ORDER: [usize; 19] = [16, 17, 18, 0, 8, 7, 9, 6, 10, 5, 11, 4, 12, 3, 13, 2, 14, 1, 15];
                let mut cl = [0u8; 19];
                for &o in ORDER.iter().take(ncode) {
                    cl[o] = b.need(3)? as u8;
                }
                let ch = Huff::new(&cl)?;
                let mut lens = vec![0u8; nlen + ndist];
                let mut i = 0;
                while i < nlen + ndist {
                    let s = ch.decode(&mut b)?;
                    if s < 16 {
                        lens[i] = s as u8;
                        i += 1;
                    } else {
                        let (v, rep) = match s {
                            16 => {
                                if i == 0 {
                                    return Err(PmError::Corrupt("repeat with no previous"));
                                }
                                (lens[i - 1], 3 + b.need(2)? as usize)
                            }
                            17 => (0, 3 + b.need(3)? as usize),
                            _ => (0, 11 + b.need(7)? as usize),
                        };
                        if i + rep > nlen + ndist {
                            return Err(PmError::Corrupt("repeat overflow"));
                        }
                        lens[i..i + rep].fill(v);
                        i += rep;
                    }
                }
                codes(&mut b, &mut out, &Huff::new(&lens[..nlen])?, &Huff::new(&lens[nlen..])?)?;
            }
            _ => return Err(PmError::Corrupt("bad block type")),
        }
        if last == 1 {
            return Ok((out, b.pos));
        }
    }
}

/// Decode a gzip member (verifies CRC32 and ISIZE).
pub fn gunzip(data: &[u8]) -> Result<Vec<u8>, PmError> {
    if data.len() < 18 || data[0] != 0x1f || data[1] != 0x8b || data[2] != 8 {
        return Err(PmError::Corrupt("gzip header"));
    }
    let flg = data[3];
    let mut p = 10;
    if flg & 4 != 0 {
        let xlen = u16::from_le_bytes([*data.get(p).ok_or(PmError::Truncated)?, *data.get(p + 1).ok_or(PmError::Truncated)?]);
        p += 2 + xlen as usize;
    }
    for bit in [8u8, 16] {
        if flg & bit != 0 {
            while *data.get(p).ok_or(PmError::Truncated)? != 0 {
                p += 1;
            }
            p += 1;
        }
    }
    if flg & 2 != 0 {
        p += 2;
    }
    if p > data.len() {
        return Err(PmError::Truncated);
    }
    let (out, used) = inflate(&data[p..])?;
    let t = p + used;
    if t + 8 > data.len() {
        return Err(PmError::Truncated);
    }
    let crc = u32::from_le_bytes([data[t], data[t + 1], data[t + 2], data[t + 3]]);
    let isz = u32::from_le_bytes([data[t + 4], data[t + 5], data[t + 6], data[t + 7]]);
    if crc != crc32(&out) || isz != out.len() as u32 {
        return Err(PmError::Corrupt("gzip checksum"));
    }
    Ok(out)
}

fn decompress(c: Compression, data: &[u8]) -> Result<Vec<u8>, PmError> {
    match c {
        Compression::None => Ok(data.to_vec()),
        Compression::Gzip => gunzip(data),
        Compression::Unknown => Ok(data.to_vec()),
        Compression::Brotli => Err(PmError::UnsupportedCompression(3)),
        Compression::Zstd => Err(PmError::UnsupportedCompression(4)),
    }
}

// ---------------------------------------------------------------- backends

pub trait Backend {
    fn read_at(&self, offset: u64, length: u64) -> io::Result<Vec<u8>>;
}

/// Seek+read file backend (no `mmap`, so reads never fault on async workers).
pub struct FileBackend {
    file: Mutex<File>,
}
impl FileBackend {
    pub fn open(p: impl AsRef<Path>) -> io::Result<Self> {
        Ok(Self { file: Mutex::new(File::open(p)?) })
    }
}
impl Backend for FileBackend {
    fn read_at(&self, offset: u64, length: u64) -> io::Result<Vec<u8>> {
        let mut f = self.file.lock().map_err(|_| io::Error::new(io::ErrorKind::Other, "poisoned"))?;
        f.seek(SeekFrom::Start(offset))?;
        let mut buf = Vec::new();
        f.by_ref().take(length).read_to_end(&mut buf)?;
        if (buf.len() as u64) < length {
            return Err(io::Error::new(io::ErrorKind::UnexpectedEof, "short read"));
        }
        Ok(buf)
    }
}

pub struct MemBackend(pub Vec<u8>);
impl Backend for MemBackend {
    fn read_at(&self, offset: u64, length: u64) -> io::Result<Vec<u8>> {
        let (o, l) = (offset as usize, length as usize);
        self.0
            .get(o..o.checked_add(l).ok_or(io::ErrorKind::InvalidInput)?)
            .map(|s| s.to_vec())
            .ok_or_else(|| io::ErrorKind::UnexpectedEof.into())
    }
}

/// Bounded LRU cache of decoded directories keyed by absolute file offset.
pub struct DirCache {
    cap: usize,
    items: VecDeque<(u64, Arc<Vec<Entry>>)>,
}
impl DirCache {
    pub fn new(cap: usize) -> Self {
        Self { cap: cap.max(1), items: VecDeque::new() }
    }
    pub fn get(&mut self, key: u64) -> Option<Arc<Vec<Entry>>> {
        let i = self.items.iter().position(|(k, _)| *k == key)?;
        let it = self.items.remove(i)?;
        let v = it.1.clone();
        self.items.push_front(it);
        Some(v)
    }
    pub fn insert(&mut self, key: u64, v: Arc<Vec<Entry>>) {
        self.items.retain(|(k, _)| *k != key);
        self.items.push_front((key, v));
        while self.items.len() > self.cap {
            self.items.pop_back();
        }
    }
    pub fn len(&self) -> usize {
        self.items.len()
    }
    pub fn is_empty(&self) -> bool {
        self.items.is_empty()
    }
}

pub struct PmTiles<B: Backend> {
    backend: B,
    pub header: Header,
    cache: Mutex<DirCache>,
}

impl<B: Backend> PmTiles<B> {
    pub fn new(backend: B, cache_entries: usize) -> Result<Self, PmError> {
        let header = Header::parse(&backend.read_at(0, HEADER_LEN as u64)?)?;
        Ok(Self { backend, header, cache: Mutex::new(DirCache::new(cache_entries)) })
    }

    pub fn cached_dirs(&self) -> usize {
        self.cache.lock().map(|c| c.len()).unwrap_or(0)
    }

    pub fn metadata(&self) -> Result<Vec<u8>, PmError> {
        let raw = self.backend.read_at(self.header.metadata_offset, self.header.metadata_length)?;
        decompress(self.header.internal_compression, &raw)
    }

    fn directory(&self, offset: u64, length: u64) -> Result<Arc<Vec<Entry>>, PmError> {
        if let Some(d) = self.cache.lock().ok().and_then(|mut c| c.get(offset)) {
            return Ok(d);
        }
        let raw = self.backend.read_at(offset, length)?;
        let d = Arc::new(decode_directory(&decompress(self.header.internal_compression, &raw)?)?);
        if let Ok(mut c) = self.cache.lock() {
            c.insert(offset, d.clone());
        }
        Ok(d)
    }

    /// Raw (still tile-compressed) tile bytes, or `None` when absent.
    pub fn get_tile(&self, z: u8, x: u32, y: u32) -> Result<Option<Vec<u8>>, PmError> {
        let Some(id) = zxy_to_tile_id(z, x, y) else { return Ok(None) };
        let h = &self.header;
        let (mut off, mut len) = (h.root_offset, h.root_length);
        for depth in 0..4 {
            let dir = self.directory(off, len)?;
            let idx = dir.partition_point(|e| e.tile_id <= id);
            if idx == 0 {
                return Ok(None);
            }
            let e = dir[idx - 1];
            if e.run_length > 0 {
                if id - e.tile_id < e.run_length as u64 {
                    return Ok(Some(self.backend.read_at(h.tile_data_offset + e.offset, e.length as u64)?));
                }
                return Ok(None);
            }
            if depth == 3 {
                return Err(PmError::TooDeep);
            }
            off = h.leaf_offset + e.offset;
            len = e.length as u64;
        }
        Err(PmError::TooDeep)
    }

    /// Tile bytes decompressed according to the header's tile compression.
    pub fn get_tile_decompressed(&self, z: u8, x: u32, y: u32) -> Result<Option<Vec<u8>>, PmError> {
        match self.get_tile(z, x, y)? {
            Some(t) => Ok(Some(decompress(self.header.tile_compression, &t)?)),
            None => Ok(None),
        }
    }
}

// ---------------------------------------------------------------- HTTP Range

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum RangeError {
    /// Syntax not understood (or multi-range): serve the full body (`200`).
    Malformed,
    /// Valid syntax but outside the resource: respond `416` with `Content-Range: bytes */total`.
    Unsatisfiable,
}

/// Parse a single `Range: bytes=...` header into an inclusive `(start, end)`.
pub fn parse_range(header: &str, total: u64) -> Result<(u64, u64), RangeError> {
    let spec = header.trim().strip_prefix("bytes=").ok_or(RangeError::Malformed)?.trim();
    if spec.contains(',') {
        return Err(RangeError::Malformed);
    }
    let (a, b) = spec.split_once('-').ok_or(RangeError::Malformed)?;
    let (a, b) = (a.trim(), b.trim());
    let num = |s: &str| -> Result<u64, RangeError> {
        if s.is_empty() || !s.bytes().all(|c| c.is_ascii_digit()) {
            return Err(RangeError::Malformed);
        }
        s.parse::<u64>().map_err(|_| RangeError::Unsatisfiable)
    };
    if a.is_empty() {
        let n = num(b)?;
        if n == 0 || total == 0 {
            return Err(RangeError::Unsatisfiable);
        }
        return Ok((total.saturating_sub(n), total - 1));
    }
    let start = num(a)?;
    let end = if b.is_empty() { u64::MAX } else { num(b)? };
    if end < start {
        return Err(RangeError::Malformed);
    }
    if start >= total {
        return Err(RangeError::Unsatisfiable);
    }
    Ok((start, end.min(total - 1)))
}

/// `Content-Range` value for a `206`.
pub fn content_range(start: u64, end: u64, total: u64) -> String {
    format!("bytes {start}-{end}/{total}")
}

/// `Content-Range` value for a `416`.
pub fn unsatisfied_content_range(total: u64) -> String {
    format!("bytes */{total}")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn tile_ids() {
        assert_eq!(zxy_to_tile_id(0, 0, 0), Some(0));
        assert_eq!(zxy_to_tile_id(1, 0, 0), Some(1));
        assert_eq!(zxy_to_tile_id(1, 0, 1), Some(2));
        assert_eq!(zxy_to_tile_id(1, 1, 1), Some(3));
        assert_eq!(zxy_to_tile_id(1, 1, 0), Some(4));
        assert_eq!(zxy_to_tile_id(2, 0, 0), Some(5));
        assert_eq!(zxy_to_tile_id(1, 2, 0), None);
        let mut seen = std::collections::HashSet::new();
        for x in 0..8 {
            for y in 0..8 {
                assert!(seen.insert(zxy_to_tile_id(3, x, y).unwrap()));
            }
        }
        assert_eq!(seen.iter().min(), Some(&21));
        assert_eq!(seen.iter().max(), Some(&84));
    }

    #[test]
    fn varint_and_directory_roundtrip() {
        let es = vec![
            Entry { tile_id: 1, offset: 0, length: 10, run_length: 1 },
            Entry { tile_id: 5, offset: 10, length: 7, run_length: 3 }, // contiguous -> 0
            Entry { tile_id: 200, offset: 500, length: 300, run_length: 0 },
        ];
        let enc = encode_directory(&es);
        assert_eq!(decode_directory(&enc).unwrap(), es);
        let mut p = 0;
        assert_eq!(read_varint(&[0xac, 0x02], &mut p).unwrap(), 300);
        assert!(read_varint(&[0x80], &mut 0).is_err());
    }

    fn header_bytes(root: (u64, u64), leaf: (u64, u64), td: u64, comp: u8) -> Vec<u8> {
        let mut h = vec![0u8; HEADER_LEN];
        h[0..7].copy_from_slice(b"PMTiles");
        h[7] = 3;
        for (o, v) in [(8, root.0), (16, root.1), (24, 0), (32, 0), (40, leaf.0), (48, leaf.1), (56, td)] {
            h[o..o + 8].copy_from_slice(&v.to_le_bytes());
        }
        h[97] = comp;
        h[98] = 1;
        h[100] = 0;
        h[101] = 3;
        h[102..106].copy_from_slice(&(-740_000_000i32).to_le_bytes());
        h
    }

    fn build_archive() -> Vec<u8> {
        // tile data: tile ids 1 ("AAA"), 2 ("BB"), and leaf-held id 10 ("leaf!") ; ids 3..4 share "RUN".
        let data: Vec<u8> = b"AAABBRUNleaf!".to_vec();
        let leaf = encode_directory(&[Entry { tile_id: 10, offset: 8, length: 5, run_length: 1 }]);
        let root = encode_directory(&[
            Entry { tile_id: 1, offset: 0, length: 3, run_length: 1 },
            Entry { tile_id: 2, offset: 3, length: 2, run_length: 1 },
            Entry { tile_id: 3, offset: 5, length: 3, run_length: 2 },
            Entry { tile_id: 10, offset: 0, length: leaf.len() as u32, run_length: 0 },
        ]);
        let root_off = HEADER_LEN as u64;
        let leaf_off = root_off + root.len() as u64;
        let td_off = leaf_off + leaf.len() as u64;
        let mut out = header_bytes((root_off, root.len() as u64), (leaf_off, leaf.len() as u64), td_off, 1);
        out.extend(root);
        out.extend(leaf);
        out.extend(data);
        out
    }

    #[test]
    fn lookup_runs_and_leaves() {
        let pm = PmTiles::new(MemBackend(build_archive()), 4).unwrap();
        assert_eq!(pm.header.max_zoom, 3);
        assert_eq!(pm.header.min_lon_e7, -740_000_000);
        assert_eq!(pm.get_tile(1, 0, 0).unwrap().unwrap(), b"AAA");
        assert_eq!(pm.get_tile(1, 0, 1).unwrap().unwrap(), b"BB");
        assert_eq!(pm.get_tile(1, 1, 1).unwrap().unwrap(), b"RUN"); // id 3
        assert_eq!(pm.get_tile(1, 1, 0).unwrap().unwrap(), b"RUN"); // id 4 (run)
        assert!(pm.get_tile(2, 0, 0).unwrap().is_none()); // id 5, between run and leaf
        // id 10 is z2 (id 5..20): find x,y
        let mut found = None;
        for x in 0..4 {
            for y in 0..4 {
                if zxy_to_tile_id(2, x, y) == Some(10) {
                    found = Some((x, y));
                }
            }
        }
        let (x, y) = found.unwrap();
        assert_eq!(pm.get_tile(2, x, y).unwrap().unwrap(), b"leaf!");
        assert!(pm.cached_dirs() >= 2);
    }

    #[test]
    fn bad_header() {
        assert!(matches!(Header::parse(b"short"), Err(PmError::Truncated)));
        let mut h = header_bytes((0, 0), (0, 0), 0, 1);
        h[0] = b'X';
        assert!(matches!(Header::parse(&h), Err(PmError::BadMagic)));
        h[0] = b'P';
        h[7] = 2;
        assert!(matches!(Header::parse(&h), Err(PmError::BadVersion(2))));
    }

    #[test]
    fn lru_bounded() {
        let mut c = DirCache::new(2);
        c.insert(1, Arc::new(vec![]));
        c.insert(2, Arc::new(vec![]));
        assert!(c.get(1).is_some()); // 1 is now most recent
        c.insert(3, Arc::new(vec![]));
        assert_eq!(c.len(), 2);
        assert!(c.get(2).is_none());
        assert!(c.get(1).is_some() && c.get(3).is_some());
    }

    #[test]
    fn file_backend_and_gzip_directory() {
        let dir = std::env::temp_dir().join(format!("situ-pm-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let p = dir.join("t.pmtiles");
        std::fs::write(&p, build_archive()).unwrap();
        let pm = PmTiles::new(FileBackend::open(&p).unwrap(), 2).unwrap();
        assert_eq!(pm.get_tile(1, 0, 0).unwrap().unwrap(), b"AAA");
        assert!(FileBackend::open(&p).unwrap().read_at(10_000_000, 4).is_err());
    }

    #[test]
    fn inflate_stored_and_fixed() {
        // stored block "abc"
        let stored = [0x01, 0x03, 0x00, 0xfc, 0xff, b'a', b'b', b'c'];
        assert_eq!(inflate(&stored).unwrap().0, b"abc");
        // fixed huffman "a" (from zlib raw deflate): 4b 04 00
        assert_eq!(inflate(&[0x4b, 0x04, 0x00]).unwrap().0, b"a");
        assert!(inflate(&[0x07]).is_err());
    }

    #[test]
    fn gunzip_dynamic_huffman_fixture() {
        // `gzip -9` of 400 pseudo-random words from a small NYC/DC vocabulary.
        const GZ: &[u8] = &[0x1f, 0x8b, 0x08, 0x00, 0x00, 0x00, 0x00, 0x00, 0x02, 0xff, 0x7d, 0x56, 0x8b, 0x6e, 0x83, 0x30, 0x0c, 0xfc, 0x95, 0xfe, 0x5a, 0x16, 0x98, 0xa8, 0x84, 0xc6, 0x84, 0x50, 0xb5, 0xfd, 0x7d, 0x4b, 0x12, 0xdb, 0x77, 0xb6, 0x41, 0x2a, 0x4f, 0x27, 0x7e, 0xdc, 0xd9, 0x47, 0xeb, 0x52, 0xf6, 0xf5, 0x39, 0x3f, 0xbe, 0xf6, 0xf2, 0xda, 0x1e, 0x73, 0x5d, 0xb6, 0x71, 0x3b, 0xd5, 0xf1, 0xfb, 0xf9, 0xff, 0x5c, 0xe6, 0xf5, 0x28, 0x66, 0x28, 0xeb, 0xef, 0x52, 0x9a, 0xe1, 0x3c, 0xfa, 0xd3, 0xe7, 0x75, 0xdb, 0x8d, 0x4b, 0xbf, 0xb7, 0xbf, 0x63, 0xdf, 0x8e, 0xb1, 0x22, 0x9e, 0xcd, 0x35, 0xf8, 0x69, 0xcf, 0x23, 0x7a, 0xbb, 0x17, 0x2f, 0xc3, 0x22, 0xf6, 0x16, 0xcd, 0xfc, 0xf4, 0x88, 0x75, 0x94, 0x03, 0x85, 0xc8, 0x76, 0x0b, 0xd6, 0x8c, 0x3d, 0x59, 0x57, 0x81, 0x25, 0x73, 0x1e, 0xe2, 0x4c, 0x3c, 0xc8, 0x55, 0x71, 0xe0, 0x98, 0xe7, 0x16, 0xcd, 0x15, 0x9c, 0xf6, 0x9b, 0x16, 0x0f, 0xbd, 0xca, 0xb5, 0xc7, 0xa4, 0xe2, 0x35, 0x0b, 0x1f, 0x39, 0x96, 0xcd, 0x5e, 0xa8, 0x18, 0xc6, 0xad, 0x95, 0x5f, 0x09, 0x0d, 0xa6, 0x27, 0xa6, 0xde, 0xf6, 0xf9, 0x74, 0xa1, 0x51, 0xfa, 0xb2, 0xfe, 0xa2, 0x9f, 0xb3, 0x9a, 0x01, 0x73, 0xc6, 0x4b, 0x02, 0x26, 0x26, 0xa2, 0x91, 0x1e, 0x84, 0x36, 0xc8, 0x56, 0x89, 0x70, 0x40, 0x5f, 0x10, 0x0f, 0x05, 0xe4, 0xbd, 0x17, 0xc1, 0xed, 0x6f, 0x14, 0x6a, 0x9c, 0x09, 0x6d, 0x1a, 0xdb, 0x85, 0x71, 0x21, 0xa5, 0x8c, 0x6f, 0x48, 0x08, 0xd2, 0xa2, 0xe5, 0xa7, 0x17, 0x7a, 0x81, 0x03, 0xa4, 0x39, 0xb0, 0xd1, 0xd2, 0x73, 0x2d, 0x6b, 0x9d, 0x20, 0x1b, 0xbb, 0x41, 0x83, 0x28, 0x75, 0x58, 0x04, 0x90, 0xcd, 0x45, 0xc8, 0x22, 0xcf, 0x68, 0x8a, 0xb8, 0x1b, 0x0f, 0xd4, 0x09, 0x6c, 0x24, 0xdf, 0x02, 0x1c, 0xb1, 0xf9, 0xa3, 0xc6, 0xf1, 0x23, 0xc2, 0x15, 0x03, 0xcd, 0x80, 0x52, 0xa6, 0x4e, 0xa6, 0x21, 0xd9, 0x90, 0xb2, 0x57, 0x5b, 0x8b, 0x55, 0xc4, 0xdc, 0x54, 0x28, 0xe0, 0x09, 0x88, 0x47, 0x26, 0xbd, 0xe3, 0x5c, 0x0f, 0xb8, 0x80, 0xc9, 0x8f, 0x3f, 0x9b, 0x45, 0xc6, 0xd2, 0xb9, 0xc1, 0xf4, 0xaf, 0x65, 0x9a, 0x4a, 0x1a, 0x7d, 0x8f, 0x24, 0x63, 0xeb, 0xc2, 0xb2, 0x0c, 0x7b, 0x02, 0x26, 0x21, 0x15, 0x4b, 0x4d, 0x38, 0x74, 0x9a, 0x1b, 0xb5, 0x0d, 0x10, 0xbd, 0x6a, 0x4b, 0x88, 0xc3, 0x11, 0x10, 0x8c, 0x28, 0xc7, 0x56, 0x68, 0x18, 0xd7, 0x3b, 0xac, 0x2e, 0xfb, 0xed, 0xbe, 0xcf, 0x6f, 0xd4, 0x31, 0x81, 0x8e, 0xe7, 0x9e, 0x51, 0x21, 0xdd, 0x8c, 0x72, 0x16, 0x06, 0x74, 0xaa, 0xa4, 0x03, 0xf4, 0x9d, 0xf7, 0x90, 0xb2, 0x58, 0x98, 0xd2, 0xe5, 0x04, 0xa4, 0xb2, 0xae, 0x69, 0x25, 0x8d, 0x2d, 0x4d, 0xc3, 0xa2, 0x13, 0xd4, 0xc3, 0xfd, 0x3f, 0xa8, 0xfc, 0x09, 0x4f, 0x68, 0xc7, 0x59, 0x1b, 0xe6, 0x37, 0x13, 0xaf, 0x0d, 0x42, 0x01, 0x09, 0x00, 0x00];
        let out = gunzip(GZ).unwrap();
        assert_eq!(out.len(), 2305);
        assert!(out.starts_with(b"charlie bravo echo b"));
        let mut bad = GZ.to_vec();
        let n = bad.len();
        bad[n - 6] ^= 1; // corrupt CRC
        assert!(gunzip(&bad).is_err());
    }

    #[test]
    fn range_parsing() {
        assert_eq!(parse_range("bytes=0-99", 1000), Ok((0, 99)));
        assert_eq!(parse_range("bytes=900-", 1000), Ok((900, 999)));
        assert_eq!(parse_range("bytes=990-5000", 1000), Ok((990, 999)));
        assert_eq!(parse_range("bytes=-100", 1000), Ok((900, 999)));
        assert_eq!(parse_range("bytes=-5000", 1000), Ok((0, 999)));
        assert_eq!(parse_range("bytes=1000-1001", 1000), Err(RangeError::Unsatisfiable));
        assert_eq!(parse_range("bytes=-0", 1000), Err(RangeError::Unsatisfiable));
        assert_eq!(parse_range("bytes=0-0", 0), Err(RangeError::Unsatisfiable));
        assert_eq!(parse_range("bytes=5-2", 1000), Err(RangeError::Malformed));
        assert_eq!(parse_range("bytes=0-1,5-6", 1000), Err(RangeError::Malformed));
        assert_eq!(parse_range("items=0-1", 1000), Err(RangeError::Malformed));
        assert_eq!(parse_range("bytes=a-b", 1000), Err(RangeError::Malformed));
        assert_eq!(content_range(0, 99, 1000), "bytes 0-99/1000");
        assert_eq!(unsatisfied_content_range(1000), "bytes */1000");
    }
}
