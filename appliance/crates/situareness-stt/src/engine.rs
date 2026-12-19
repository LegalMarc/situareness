//! `STT-002`/`STT-003` engine trait, tier configs, accelerator policy,
//! whisper guard, hotword generation and a deterministic mock engine.

use situareness_core::geo::{haversine_km, LatLon};
use std::fmt;

/// Hardware tiers.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HardwareTier {
    Rk3566,
    Cm5,
    X86,
}

/// Compute accelerator. The RK3566 vendor-BSP NPU path is rejected.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Accelerator {
    Cpu,
    Vulkan,
    Cuda,
    /// Vendor BSP NPU; always rejected.
    Rk3566Rknn,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum SttError {
    AcceleratorRejected(&'static str),
    TooManyThreads { requested: u32, max: u32 },
    WhisperGuardNotAllowed(HardwareTier),
    InvalidConfig(String),
    Engine(String),
}

impl fmt::Display for SttError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::AcceleratorRejected(s) => write!(f, "accelerator rejected: {s}"),
            Self::TooManyThreads { requested, max } => {
                write!(f, "num_threads {requested} exceeds maximum {max}")
            }
            Self::WhisperGuardNotAllowed(t) => write!(f, "whisper guard not allowed on {t:?}"),
            Self::InvalidConfig(s) => write!(f, "invalid config: {s}"),
            Self::Engine(s) => write!(f, "engine error: {s}"),
        }
    }
}
impl std::error::Error for SttError {}

impl Accelerator {
    pub fn validate(self) -> Result<Self, SttError> {
        match self {
            Self::Rk3566Rknn => Err(SttError::AcceleratorRejected(
                "RK3566 vendor-BSP NPU (RKNN) is rejected; use CPU",
            )),
            other => Ok(other),
        }
    }
}

pub const MAX_STREAMING_THREADS: u32 = 3;

/// Zipformer EN 20M INT8 streaming recognizer.
#[derive(Debug, Clone, PartialEq)]
pub struct ZipformerConfig {
    pub model: &'static str,
    pub decoding_method: &'static str,
    pub num_threads: u32,
    pub accelerator: Accelerator,
    pub hotwords_file: Option<String>,
    pub hotwords_score: f32,
}

impl ZipformerConfig {
    pub fn new(num_threads: u32, accelerator: Accelerator) -> Result<Self, SttError> {
        let c = Self {
            model: "zipformer-en-20M-int8",
            decoding_method: "modified_beam_search",
            num_threads,
            accelerator,
            hotwords_file: Some("local_hotwords.txt".into()),
            hotwords_score: 1.5,
        };
        c.validate()?;
        Ok(c)
    }
    pub fn validate(&self) -> Result<(), SttError> {
        self.accelerator.validate()?;
        if self.num_threads == 0 || self.num_threads > MAX_STREAMING_THREADS {
            return Err(SttError::TooManyThreads {
                requested: self.num_threads,
                max: MAX_STREAMING_THREADS,
            });
        }
        if self.decoding_method != "modified_beam_search" {
            return Err(SttError::InvalidConfig("decoding_method".into()));
        }
        Ok(())
    }
}

/// SenseVoice Small INT8 batch rescorer.
#[derive(Debug, Clone, PartialEq)]
pub struct SenseVoiceConfig {
    pub model: &'static str,
    pub num_threads: u32,
    pub accelerator: Accelerator,
    pub use_itn: bool,
}

impl SenseVoiceConfig {
    pub fn new(num_threads: u32, accelerator: Accelerator) -> Result<Self, SttError> {
        accelerator.validate()?;
        if num_threads == 0 {
            return Err(SttError::InvalidConfig("num_threads".into()));
        }
        Ok(Self {
            model: "sensevoice-small-int8",
            num_threads,
            accelerator,
            use_itn: true,
        })
    }
}

/// Parakeet TDT 0.11B Pro tier (CM5 / x86 only).
#[derive(Debug, Clone, PartialEq)]
pub struct ParakeetConfig {
    pub model: &'static str,
    pub tier: HardwareTier,
    pub num_threads: u32,
    pub accelerator: Accelerator,
}

impl ParakeetConfig {
    pub fn new(
        tier: HardwareTier,
        num_threads: u32,
        accelerator: Accelerator,
    ) -> Result<Self, SttError> {
        accelerator.validate()?;
        if tier == HardwareTier::Rk3566 {
            return Err(SttError::InvalidConfig(
                "Parakeet tier requires CM5 or x86".into(),
            ));
        }
        Ok(Self {
            model: "parakeet-tdt-0.11b-pro",
            tier,
            num_threads: num_threads.max(1),
            accelerator,
        })
    }
}

/// Optional Whisper hallucination guard.
#[derive(Debug, Clone, PartialEq)]
pub struct WhisperGuard {
    pub no_context: bool,
    pub no_speech_thold: f32,
    pub entropy_thold: f32,
    pub logprob_thold: f32,
}

impl WhisperGuard {
    pub fn for_tier(tier: HardwareTier) -> Result<Self, SttError> {
        match tier {
            HardwareTier::Cm5 | HardwareTier::X86 => Ok(Self {
                no_context: true,
                no_speech_thold: 0.6,
                entropy_thold: 2.4,
                logprob_thold: -1.0,
            }),
            t => Err(SttError::WhisperGuardNotAllowed(t)),
        }
    }
}

/// A named place for hotword generation.
#[derive(Debug, Clone)]
pub struct NamedPlace {
    pub name: String,
    pub loc: LatLon,
}

impl NamedPlace {
    pub fn new(name: &str, lat: f64, lon: f64) -> Self {
        Self {
            name: name.into(),
            loc: LatLon::new(lat, lon),
        }
    }
}

pub const HOTWORD_RADIUS_KM: f64 = 15.0;

/// Build `local_hotwords.txt` content: unique place names within 15 km of
/// `center`, nearest first, one per line.
pub fn generate_hotwords(center: LatLon, places: &[NamedPlace]) -> String {
    let mut near: Vec<(f64, &str)> = places
        .iter()
        .map(|p| (haversine_km(center, p.loc), p.name.trim()))
        .filter(|(d, n)| *d <= HOTWORD_RADIUS_KM && !n.is_empty())
        .collect();
    near.sort_by(|a, b| a.0.partial_cmp(&b.0).unwrap().then(a.1.cmp(b.1)));
    let mut seen = std::collections::HashSet::new();
    let mut out = String::new();
    for (_, n) in near {
        if seen.insert(n.to_lowercase()) {
            out.push_str(&n.to_uppercase());
            out.push('\n');
        }
    }
    out
}

/// Result of one transcription.
#[derive(Debug, Clone, PartialEq)]
pub struct SttResult {
    pub text: String,
    pub confidence: f32,
}

/// Speech-to-text engine over 16 kHz mono f32 audio.
pub trait SttEngine {
    fn name(&self) -> &str;
    fn transcribe(&mut self, pcm16k: &[f32]) -> Result<SttResult, SttError>;
}

/// Deterministic scripted engine: pops scripted outputs, then falls back to a
/// text derived from the audio length.
#[derive(Debug, Default)]
pub struct MockEngine {
    script: std::collections::VecDeque<SttResult>,
    pub calls: usize,
}

impl MockEngine {
    pub fn new() -> Self {
        Self::default()
    }
    pub fn with_script<I: IntoIterator<Item = (&'static str, f32)>>(items: I) -> Self {
        Self {
            script: items
                .into_iter()
                .map(|(t, c)| SttResult {
                    text: t.into(),
                    confidence: c,
                })
                .collect(),
            calls: 0,
        }
    }
}

impl SttEngine for MockEngine {
    fn name(&self) -> &str {
        "mock"
    }
    fn transcribe(&mut self, pcm: &[f32]) -> Result<SttResult, SttError> {
        self.calls += 1;
        Ok(self.script.pop_front().unwrap_or_else(|| SttResult {
            text: format!("mock transcript {} samples", pcm.len()),
            confidence: 0.5,
        }))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use situareness_core::geo::{DC_CAPITOL, NYC_CITY_HALL};

    #[test]
    fn rknn_rejected_everywhere() {
        assert!(matches!(
            Accelerator::Rk3566Rknn.validate(),
            Err(SttError::AcceleratorRejected(_))
        ));
        assert!(ZipformerConfig::new(2, Accelerator::Rk3566Rknn).is_err());
        assert!(SenseVoiceConfig::new(2, Accelerator::Rk3566Rknn).is_err());
        assert!(ParakeetConfig::new(HardwareTier::X86, 4, Accelerator::Rk3566Rknn).is_err());
        assert!(Accelerator::Cpu.validate().is_ok());
    }

    #[test]
    fn zipformer_thread_cap() {
        let z = ZipformerConfig::new(3, Accelerator::Cpu).unwrap();
        assert_eq!(z.decoding_method, "modified_beam_search");
        assert_eq!(
            ZipformerConfig::new(4, Accelerator::Cpu),
            Err(SttError::TooManyThreads {
                requested: 4,
                max: 3
            })
        );
        assert!(ZipformerConfig::new(0, Accelerator::Cpu).is_err());
    }

    #[test]
    fn parakeet_tier_gate() {
        assert!(ParakeetConfig::new(HardwareTier::Cm5, 4, Accelerator::Cpu).is_ok());
        assert!(ParakeetConfig::new(HardwareTier::Rk3566, 2, Accelerator::Cpu).is_err());
        assert!(SenseVoiceConfig::new(2, Accelerator::Cpu).unwrap().use_itn);
    }

    #[test]
    fn whisper_guard_tiers() {
        let g = WhisperGuard::for_tier(HardwareTier::Cm5).unwrap();
        assert!(g.no_context);
        assert_eq!(g.no_speech_thold, 0.6);
        assert_eq!(g.entropy_thold, 2.4);
        assert_eq!(g.logprob_thold, -1.0);
        assert!(WhisperGuard::for_tier(HardwareTier::X86).is_ok());
        assert_eq!(
            WhisperGuard::for_tier(HardwareTier::Rk3566),
            Err(SttError::WhisperGuardNotAllowed(HardwareTier::Rk3566))
        );
    }

    #[test]
    fn hotwords_within_15km() {
        let places = vec![
            NamedPlace::new("Liberty Street", 40.7094, -74.0113),
            NamedPlace::new("Engine 10", 40.7096, -74.0110),
            NamedPlace::new("Ladder 10", 40.7096, -74.0110),
            NamedPlace::new("engine 10", 40.7097, -74.0111),
            NamedPlace::new("Pennsylvania Avenue", 38.8951, -77.0364),
            NamedPlace::new("Far Away", 41.5, -74.0),
        ];
        let nyc = generate_hotwords(NYC_CITY_HALL, &places);
        assert_eq!(nyc.lines().count(), 3);
        assert!(nyc.contains("LIBERTY STREET\n") && nyc.contains("ENGINE 10\n"));
        assert!(!nyc.contains("PENNSYLVANIA") && !nyc.contains("FAR AWAY"));
        let dc = generate_hotwords(DC_CAPITOL, &places);
        assert_eq!(dc, "PENNSYLVANIA AVENUE\n");
    }

    #[test]
    fn mock_engine_deterministic() {
        let mut m = MockEngine::with_script([("engine 10 responding", 0.9)]);
        assert_eq!(
            m.transcribe(&[0.0; 10]).unwrap().text,
            "engine 10 responding"
        );
        let a = m.transcribe(&[0.0; 160]).unwrap();
        let b = MockEngine::new().transcribe(&[0.0; 160]).unwrap();
        assert_eq!(a, b);
        assert_eq!(m.calls, 2);
    }
}
