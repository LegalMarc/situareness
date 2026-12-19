//! File-backed CRC32-framed append log with torn-tail recovery and atomic compaction.
//!
//! Frame: `len: u32 LE | crc32(payload): u32 LE | payload`.

use std::fs::{self, File, OpenOptions};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};

use crate::sqlite::{APPLIANCE_STATE_DB, AWARENESS_DB};

/// Maximum accepted record size (guards against corrupted length fields).
pub const MAX_RECORD: usize = 16 * 1024 * 1024;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DurabilityMode {
    /// Append is written to the OS; fsync only on explicit [`AtomicStore::sync`].
    Normal,
    /// Every append fsyncs the file; creation/rename also syncs the directory.
    Full,
}

pub fn crc32(data: &[u8]) -> u32 {
    let mut crc = !0u32;
    for &b in data {
        crc ^= b as u32;
        for _ in 0..8 {
            crc = if crc & 1 != 0 { (crc >> 1) ^ 0xEDB8_8320 } else { crc >> 1 };
        }
    }
    !crc
}

fn frame(payload: &[u8]) -> Vec<u8> {
    let mut v = Vec::with_capacity(payload.len() + 8);
    v.extend_from_slice(&(payload.len() as u32).to_le_bytes());
    v.extend_from_slice(&crc32(payload).to_le_bytes());
    v.extend_from_slice(payload);
    v
}

/// Scan frames; returns the records and the byte length of the valid prefix.
fn scan(buf: &[u8]) -> (Vec<Vec<u8>>, usize) {
    let mut out = Vec::new();
    let mut pos = 0;
    while pos + 8 <= buf.len() {
        let len = u32::from_le_bytes([buf[pos], buf[pos + 1], buf[pos + 2], buf[pos + 3]]) as usize;
        let crc = u32::from_le_bytes([buf[pos + 4], buf[pos + 5], buf[pos + 6], buf[pos + 7]]);
        if len > MAX_RECORD || pos + 8 + len > buf.len() {
            break;
        }
        let p = &buf[pos + 8..pos + 8 + len];
        if crc32(p) != crc {
            break;
        }
        out.push(p.to_vec());
        pos += 8 + len;
    }
    (out, pos)
}

fn sync_dir(dir: &Path) -> io::Result<()> {
    // Directory fsync is unsupported on some platforms; ignore open failures there.
    match File::open(dir) {
        Ok(d) => d.sync_all().or_else(|e| if cfg!(windows) { Ok(()) } else { Err(e) }),
        Err(e) if cfg!(windows) => {
            let _ = e;
            Ok(())
        }
        Err(e) => Err(e),
    }
}

pub struct AtomicStore {
    path: PathBuf,
    mode: DurabilityMode,
    file: File,
    records: Vec<Vec<u8>>,
    recovered_torn_bytes: usize,
}

impl AtomicStore {
    /// Open (or create) the log, replaying valid records and truncating any torn tail.
    pub fn open(path: impl AsRef<Path>, mode: DurabilityMode) -> io::Result<Self> {
        let path = path.as_ref().to_path_buf();
        let dir = path.parent().filter(|p| !p.as_os_str().is_empty()).unwrap_or(Path::new("."));
        fs::create_dir_all(dir)?;
        let existed = path.exists();
        let mut buf = Vec::new();
        if existed {
            File::open(&path)?.read_to_end(&mut buf)?;
        }
        let (records, valid) = scan(&buf);
        let torn = buf.len() - valid;
        let file = OpenOptions::new().create(true).read(true).write(true).open(&path)?;
        if torn > 0 {
            file.set_len(valid as u64)?;
            file.sync_all()?;
        }
        let mut file = file;
        io::Seek::seek(&mut file, io::SeekFrom::End(0))?;
        if !existed && mode == DurabilityMode::Full {
            file.sync_all()?;
            sync_dir(dir)?;
        }
        Ok(Self { path, mode, file, records, recovered_torn_bytes: torn })
    }

    pub fn mode(&self) -> DurabilityMode {
        self.mode
    }
    pub fn path(&self) -> &Path {
        &self.path
    }
    pub fn records(&self) -> &[Vec<u8>] {
        &self.records
    }
    /// Bytes discarded from a torn tail during `open`.
    pub fn recovered_torn_bytes(&self) -> usize {
        self.recovered_torn_bytes
    }

    pub fn append(&mut self, payload: &[u8]) -> io::Result<()> {
        if payload.len() > MAX_RECORD {
            return Err(io::Error::new(io::ErrorKind::InvalidInput, "record too large"));
        }
        self.file.write_all(&frame(payload))?;
        if self.mode == DurabilityMode::Full {
            self.file.sync_all()?;
        }
        self.records.push(payload.to_vec());
        Ok(())
    }

    pub fn sync(&mut self) -> io::Result<()> {
        self.file.sync_all()
    }

    /// Atomically replace the log with `keep`: write temp, fsync, rename, sync dir.
    pub fn compact(&mut self, keep: Vec<Vec<u8>>) -> io::Result<()> {
        let tmp = self.path.with_extension("compact.tmp");
        {
            let mut t = File::create(&tmp)?;
            for r in &keep {
                t.write_all(&frame(r))?;
            }
            t.sync_all()?;
        }
        fs::rename(&tmp, &self.path)?;
        if let Some(dir) = self.path.parent().filter(|p| !p.as_os_str().is_empty()) {
            sync_dir(dir)?;
        }
        let mut file = OpenOptions::new().read(true).write(true).open(&self.path)?;
        io::Seek::seek(&mut file, io::SeekFrom::End(0))?;
        self.file = file;
        self.records = keep;
        Ok(())
    }
}

/// Split durability: loss-tolerant awareness data vs. fully-synced appliance state.
pub struct SplitStore {
    pub awareness: AtomicStore,
    pub appliance_state: AtomicStore,
}

impl SplitStore {
    pub fn open(dir: impl AsRef<Path>) -> io::Result<Self> {
        let dir = dir.as_ref();
        Ok(Self {
            awareness: AtomicStore::open(dir.join(AWARENESS_DB), DurabilityMode::Normal)?,
            appliance_state: AtomicStore::open(dir.join(APPLIANCE_STATE_DB), DurabilityMode::Full)?,
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn tmpdir(name: &str) -> PathBuf {
        let d = std::env::temp_dir().join(format!("situ-store-{name}-{}", std::process::id()));
        let _ = fs::remove_dir_all(&d);
        fs::create_dir_all(&d).unwrap();
        d
    }

    #[test]
    fn crc_vector() {
        assert_eq!(crc32(b"123456789"), 0xCBF4_3926);
    }

    #[test]
    fn roundtrip_and_reopen() {
        let d = tmpdir("rt");
        let p = d.join("a.log");
        let mut s = AtomicStore::open(&p, DurabilityMode::Full).unwrap();
        s.append(b"one").unwrap();
        s.append(b"two").unwrap();
        drop(s);
        let s = AtomicStore::open(&p, DurabilityMode::Normal).unwrap();
        assert_eq!(s.records(), &[b"one".to_vec(), b"two".to_vec()]);
        assert_eq!(s.recovered_torn_bytes(), 0);
    }

    #[test]
    fn torn_tail_recovered() {
        let d = tmpdir("torn");
        let p = d.join("a.log");
        let mut s = AtomicStore::open(&p, DurabilityMode::Normal).unwrap();
        s.append(b"good").unwrap();
        s.append(b"partial-record").unwrap();
        s.sync().unwrap();
        drop(s);
        let len = fs::metadata(&p).unwrap().len();
        OpenOptions::new().write(true).open(&p).unwrap().set_len(len - 3).unwrap();
        let mut s = AtomicStore::open(&p, DurabilityMode::Normal).unwrap();
        assert_eq!(s.records(), &[b"good".to_vec()]);
        assert!(s.recovered_torn_bytes() > 0);
        s.append(b"next").unwrap();
        drop(s);
        let s = AtomicStore::open(&p, DurabilityMode::Normal).unwrap();
        assert_eq!(s.records().len(), 2);
    }

    #[test]
    fn corrupt_crc_stops_replay() {
        let d = tmpdir("crc");
        let p = d.join("a.log");
        let mut s = AtomicStore::open(&p, DurabilityMode::Normal).unwrap();
        s.append(b"aaaa").unwrap();
        s.append(b"bbbb").unwrap();
        drop(s);
        let mut b = fs::read(&p).unwrap();
        let n = b.len();
        b[n - 1] ^= 0xFF;
        fs::write(&p, b).unwrap();
        let s = AtomicStore::open(&p, DurabilityMode::Normal).unwrap();
        assert_eq!(s.records().len(), 1);
    }

    #[test]
    fn compaction_is_atomic_and_appendable() {
        let d = tmpdir("cmp");
        let p = d.join("a.log");
        let mut s = AtomicStore::open(&p, DurabilityMode::Full).unwrap();
        for i in 0..10u8 {
            s.append(&[i]).unwrap();
        }
        s.compact(vec![vec![8], vec![9]]).unwrap();
        s.append(&[10]).unwrap();
        assert!(!p.with_extension("compact.tmp").exists());
        drop(s);
        let s = AtomicStore::open(&p, DurabilityMode::Full).unwrap();
        assert_eq!(s.records(), &[vec![8], vec![9], vec![10]]);
    }

    #[test]
    fn split_store_modes() {
        let d = tmpdir("split");
        let s = SplitStore::open(&d).unwrap();
        assert_eq!(s.awareness.mode(), DurabilityMode::Normal);
        assert_eq!(s.appliance_state.mode(), DurabilityMode::Full);
        assert!(d.join("awareness.db").exists() && d.join("appliance_state.db").exists());
    }
}
