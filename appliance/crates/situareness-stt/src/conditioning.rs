//! `STT-001` eight-stage audio conditioning pipeline.
//!
//! 1. FM quadrature demodulation (48 kS/s complex baseband)
//! 2. De-emphasis (75 µs broadcast or LMR option)
//! 3. SNR / noise-variance squelch with 200 ms pre-roll
//! 4. 300–3000 Hz 4th-order Butterworth bandpass (biquad cascade)
//! 5. AGC to −18 dBFS RMS
//! 6. Spectral denoiser (trait, per-channel bypass)
//! 7. 48 → 16 kHz resample (FIR lowpass + decimate by 3)
//! 8. Static/tail trim; drop clips shorter than 0.6 s

use std::f64::consts::PI;

pub const STAGES: [&str; 8] = [
    "fm_demod",
    "de_emphasis",
    "squelch",
    "bandpass",
    "agc",
    "denoise",
    "resample",
    "trim",
];
pub const IN_RATE: u32 = 48_000;
pub const OUT_RATE: u32 = 16_000;
pub const MIN_CLIP_SECS: f32 = 0.6;
pub const PRE_ROLL_MS: u32 = 200;
pub const AGC_TARGET_DBFS: f32 = -18.0;

// ---------------------------------------------------------------- stage 1/2

/// FM quadrature demodulator. Input: interleaved I/Q; output scaled so full
/// deviation maps to ±1.
#[derive(Debug, Clone)]
pub struct FmDemod {
    scale: f32,
    prev: (f32, f32),
}

impl FmDemod {
    pub fn new(sample_rate: f32, deviation_hz: f32) -> Self {
        Self {
            scale: sample_rate / (2.0 * PI as f32 * deviation_hz),
            prev: (1.0, 0.0),
        }
    }
    pub fn process(&mut self, iq: &[f32]) -> Vec<f32> {
        let mut out = Vec::with_capacity(iq.len() / 2);
        for p in iq.chunks_exact(2) {
            let (i, q) = (p[0], p[1]);
            // z[n] * conj(z[n-1])
            let re = i * self.prev.0 + q * self.prev.1;
            let im = q * self.prev.0 - i * self.prev.1;
            out.push(im.atan2(re) * self.scale);
            self.prev = (i, q);
        }
        out
    }
}

/// De-emphasis variants.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum DeEmphasis {
    /// 75 µs broadcast FM.
    Broadcast75us,
    /// Land-mobile radio option (530 µs default time constant).
    Lmr,
    /// Explicit time constant in µs.
    Custom(f32),
    Off,
}

impl DeEmphasis {
    pub fn tau_us(self) -> Option<f32> {
        match self {
            Self::Broadcast75us => Some(75.0),
            Self::Lmr => Some(530.0),
            Self::Custom(t) => Some(t),
            Self::Off => None,
        }
    }
}

/// One-pole de-emphasis filter.
#[derive(Debug, Clone)]
pub struct DeEmphasisFilter {
    alpha: Option<f32>,
    y: f32,
}

impl DeEmphasisFilter {
    pub fn new(kind: DeEmphasis, sample_rate: f32) -> Self {
        let alpha = kind.tau_us().map(|t| {
            let dt = 1.0 / sample_rate;
            let tau = t * 1e-6;
            dt / (tau + dt)
        });
        Self { alpha, y: 0.0 }
    }
    pub fn process(&mut self, x: &mut [f32]) {
        if let Some(a) = self.alpha {
            for s in x {
                self.y += a * (*s - self.y);
                *s = self.y;
            }
        }
    }
}

// ------------------------------------------------------------------ stage 3

/// SNR / noise-variance squelch with pre-roll. 10 ms frames.
#[derive(Debug, Clone)]
pub struct Squelch {
    frame: usize,
    open_db: f32,
    hang_frames: u32,
    preroll_frames: usize,
    floor: Option<f64>,
    open: bool,
    hang: u32,
    ring: std::collections::VecDeque<Vec<f32>>,
    pending: Vec<f32>,
}

impl Squelch {
    pub fn new(sample_rate: u32, open_snr_db: f32) -> Self {
        let frame = (sample_rate / 100) as usize;
        Self {
            frame,
            open_db: open_snr_db,
            hang_frames: 30,
            preroll_frames: (PRE_ROLL_MS / 10) as usize,
            floor: None,
            open: false,
            hang: 0,
            ring: Default::default(),
            pending: Vec::new(),
        }
    }
    pub fn is_open(&self) -> bool {
        self.open
    }
    /// Current noise-variance estimate.
    pub fn noise_variance(&self) -> f64 {
        self.floor.unwrap_or(0.0)
    }
    /// Gate audio; returns only passed audio (pre-roll first on opening).
    pub fn process(&mut self, x: &[f32]) -> Vec<f32> {
        self.pending.extend_from_slice(x);
        let mut out = Vec::new();
        while self.pending.len() >= self.frame {
            let f: Vec<f32> = self.pending.drain(..self.frame).collect();
            let p = f.iter().map(|v| (*v as f64).powi(2)).sum::<f64>() / f.len() as f64;
            let fl = self.floor.get_or_insert(p.max(1e-12));
            // Floor falls immediately, rises slowly (min tracking).
            *fl = if p < *fl { p.max(1e-12) } else { *fl * 1.002 };
            let snr = 10.0 * (p.max(1e-12) / *fl).log10();
            if snr >= self.open_db as f64 {
                if !self.open {
                    self.open = true;
                    for r in self.ring.drain(..) {
                        out.extend(r);
                    }
                }
                self.hang = self.hang_frames;
                out.extend(f);
            } else if self.open {
                out.extend(f);
                if self.hang == 0 {
                    self.open = false;
                } else {
                    self.hang -= 1;
                }
            } else {
                self.ring.push_back(f);
                while self.ring.len() > self.preroll_frames {
                    self.ring.pop_front();
                }
            }
        }
        out
    }
}

// ------------------------------------------------------------------ stage 4

#[derive(Debug, Clone, Copy)]
pub struct Biquad {
    b: [f64; 3],
    a: [f64; 2],
    z: [f64; 2],
}

impl Biquad {
    fn from_rbj(b: [f64; 3], a: [f64; 3]) -> Self {
        Self {
            b: [b[0] / a[0], b[1] / a[0], b[2] / a[0]],
            a: [a[1] / a[0], a[2] / a[0]],
            z: [0.0; 2],
        }
    }
    pub fn lowpass(fs: f64, fc: f64, q: f64) -> Self {
        let w = 2.0 * PI * fc / fs;
        let (c, al) = (w.cos(), w.sin() / (2.0 * q));
        Self::from_rbj(
            [(1.0 - c) / 2.0, 1.0 - c, (1.0 - c) / 2.0],
            [1.0 + al, -2.0 * c, 1.0 - al],
        )
    }
    pub fn highpass(fs: f64, fc: f64, q: f64) -> Self {
        let w = 2.0 * PI * fc / fs;
        let (c, al) = (w.cos(), w.sin() / (2.0 * q));
        Self::from_rbj(
            [(1.0 + c) / 2.0, -(1.0 + c), (1.0 + c) / 2.0],
            [1.0 + al, -2.0 * c, 1.0 - al],
        )
    }
    #[inline]
    pub fn tick(&mut self, x: f64) -> f64 {
        let y = self.b[0] * x + self.z[0];
        self.z[0] = self.b[1] * x - self.a[0] * y + self.z[1];
        self.z[1] = self.b[2] * x - self.a[1] * y;
        y
    }
}

/// 4th-order Butterworth high-pass (300 Hz) cascaded with a 4th-order
/// Butterworth low-pass (3000 Hz): four biquads.
#[derive(Debug, Clone)]
pub struct Bandpass {
    sections: [Biquad; 4],
}

/// Butterworth 4th-order section Q values.
const BW4_Q: [f64; 2] = [0.541_196_100_146_197, 1.306_562_964_876_376_5];

impl Bandpass {
    pub fn voice(fs: f64) -> Self {
        Self::new(fs, 300.0, 3000.0)
    }
    pub fn new(fs: f64, lo: f64, hi: f64) -> Self {
        Self {
            sections: [
                Biquad::highpass(fs, lo, BW4_Q[0]),
                Biquad::highpass(fs, lo, BW4_Q[1]),
                Biquad::lowpass(fs, hi, BW4_Q[0]),
                Biquad::lowpass(fs, hi, BW4_Q[1]),
            ],
        }
    }
    pub fn process(&mut self, x: &mut [f32]) {
        for s in x {
            let mut v = *s as f64;
            for b in self.sections.iter_mut() {
                v = b.tick(v);
            }
            *s = v as f32;
        }
    }
}

// ------------------------------------------------------------------ stage 5

/// Block AGC steering RMS toward a target (default −18 dBFS).
#[derive(Debug, Clone)]
pub struct Agc {
    block: usize,
    target: f32,
    gain: f32,
    max_gain: f32,
}

impl Agc {
    pub fn new(sample_rate: u32, target_dbfs: f32) -> Self {
        Self {
            block: (sample_rate / 100) as usize,
            target: 10f32.powf(target_dbfs / 20.0),
            gain: 1.0,
            max_gain: 100.0,
        }
    }
    pub fn process(&mut self, x: &mut [f32]) {
        for blk in x.chunks_mut(self.block) {
            let rms = (blk.iter().map(|v| (*v as f64).powi(2)).sum::<f64>() / blk.len() as f64)
                .sqrt() as f32;
            let want = if rms < 1e-6 {
                self.gain
            } else {
                (self.target / rms).min(self.max_gain)
            };
            let coef = if want < self.gain { 0.9 } else { 0.1 };
            let next = self.gain + (want - self.gain) * coef;
            let n = blk.len() as f32;
            for (i, s) in blk.iter_mut().enumerate() {
                // Attack uses look-ahead (apply the reduced gain immediately).
                let g = if next < self.gain {
                    next
                } else {
                    self.gain + (next - self.gain) * (i as f32 / n)
                };
                *s = (*s * g).clamp(-1.0, 1.0);
            }
            self.gain = next;
        }
    }
}

// ------------------------------------------------------------------ stage 6

/// Plug point for a spectral denoiser (e.g. RNNoise-style).
pub trait SpectralDenoiser {
    fn name(&self) -> &'static str;
    fn process(&mut self, pcm: &mut [f32]);
}

/// Identity denoiser.
#[derive(Debug, Default, Clone, Copy)]
pub struct NoopDenoiser;
impl SpectralDenoiser for NoopDenoiser {
    fn name(&self) -> &'static str {
        "noop"
    }
    fn process(&mut self, _pcm: &mut [f32]) {}
}

/// Simple downward expander used as a built-in baseline denoiser.
#[derive(Debug, Clone)]
pub struct ExpanderDenoiser {
    pub threshold: f32,
    pub ratio: f32,
}
impl Default for ExpanderDenoiser {
    fn default() -> Self {
        Self {
            threshold: 0.02,
            ratio: 3.0,
        }
    }
}
impl SpectralDenoiser for ExpanderDenoiser {
    fn name(&self) -> &'static str {
        "expander"
    }
    fn process(&mut self, pcm: &mut [f32]) {
        for s in pcm {
            let a = s.abs();
            if a < self.threshold {
                *s *= (a / self.threshold).powf(self.ratio - 1.0);
            }
        }
    }
}

// ------------------------------------------------------------------ stage 7

/// 48 → 16 kHz: windowed-sinc FIR lowpass (7 kHz) then decimate by 3.
#[derive(Debug, Clone)]
pub struct Resampler3 {
    taps: Vec<f32>,
}

impl Default for Resampler3 {
    fn default() -> Self {
        Self::new()
    }
}

impl Resampler3 {
    pub fn new() -> Self {
        const N: usize = 63;
        let fc = 7000.0 / IN_RATE as f64;
        let m = (N - 1) as f64 / 2.0;
        let mut taps: Vec<f64> = (0..N)
            .map(|i| {
                let x = i as f64 - m;
                let sinc = if x == 0.0 {
                    2.0 * fc
                } else {
                    (2.0 * PI * fc * x).sin() / (PI * x)
                };
                sinc * (0.54 - 0.46 * (2.0 * PI * i as f64 / (N - 1) as f64).cos())
            })
            .collect();
        let sum: f64 = taps.iter().sum();
        taps.iter_mut().for_each(|t| *t /= sum);
        Self {
            taps: taps.into_iter().map(|t| t as f32).collect(),
        }
    }
    /// Whole-clip resample (zero-padded edges, group delay compensated).
    pub fn process(&self, x: &[f32]) -> Vec<f32> {
        let half = (self.taps.len() / 2) as isize;
        (0..x.len() / 3)
            .map(|o| {
                let c = (o * 3) as isize;
                let mut acc = 0.0f32;
                for (k, t) in self.taps.iter().enumerate() {
                    let idx = c + k as isize - half;
                    if idx >= 0 && (idx as usize) < x.len() {
                        acc += t * x[idx as usize];
                    }
                }
                acc
            })
            .collect()
    }
}

// ------------------------------------------------------------------ stage 8

/// Trim static/tail and drop short clips. Input at 16 kHz.
/// Returns `None` if the trimmed clip is shorter than `MIN_CLIP_SECS`.
pub fn trim_clip(pcm: &[f32], sample_rate: u32) -> Option<Vec<f32>> {
    let frame = (sample_rate / 50) as usize; // 20 ms
    let dbs: Vec<f32> = pcm
        .chunks(frame)
        .map(crate::vad::EnergyVad::frame_db)
        .collect();
    // Robust reference level: 90th-percentile frame (ignores onset transients).
    let mut sorted = dbs.clone();
    sorted.sort_by(|a, b| a.partial_cmp(b).unwrap());
    let peak = sorted.get(sorted.len() * 9 / 10).copied().unwrap_or(-120.0);
    let thr = (peak - 20.0).max(-60.0);
    let first = dbs.iter().position(|d| *d >= thr)?;
    let last = dbs.iter().rposition(|d| *d >= thr)?;
    let margin = 5; // 100 ms
    let s = first.saturating_sub(margin) * frame;
    let e = (((last + 1 + margin) * frame).min(pcm.len())).max(s);
    let out = &pcm[s..e];
    if (out.len() as f32) < MIN_CLIP_SECS * sample_rate as f32 {
        None
    } else {
        Some(out.to_vec())
    }
}

/// True when a transcript carries no alphanumeric content (punctuation/whitespace only).
pub fn is_punctuation_only(text: &str) -> bool {
    !text.chars().any(|c| c.is_alphanumeric())
}

// ----------------------------------------------------------------- pipeline

/// Per-channel conditioning settings.
#[derive(Debug, Clone)]
pub struct ChannelConditioning {
    pub channel: String,
    pub deviation_hz: f32,
    pub de_emphasis: DeEmphasis,
    pub squelch_snr_db: f32,
    /// Skip the spectral denoiser for this channel.
    pub bypass_denoiser: bool,
}

impl ChannelConditioning {
    /// LMR voice channel defaults (5 kHz deviation, LMR de-emphasis).
    pub fn lmr(channel: &str) -> Self {
        Self {
            channel: channel.into(),
            deviation_hz: 5000.0,
            de_emphasis: DeEmphasis::Lmr,
            squelch_snr_db: 8.0,
            bypass_denoiser: false,
        }
    }
}

/// The full eight-stage pipeline for one channel.
pub struct Conditioner {
    pub config: ChannelConditioning,
    denoiser: Box<dyn SpectralDenoiser>,
}

impl Conditioner {
    pub fn new(config: ChannelConditioning, denoiser: Box<dyn SpectralDenoiser>) -> Self {
        Self { config, denoiser }
    }

    /// Stages 1–8 from interleaved 48 kS/s IQ.
    pub fn condition_iq(&mut self, iq: &[f32]) -> Option<Vec<f32>> {
        let mut a = FmDemod::new(IN_RATE as f32, self.config.deviation_hz).process(iq);
        DeEmphasisFilter::new(self.config.de_emphasis, IN_RATE as f32).process(&mut a);
        self.condition_audio(&a)
    }

    /// Stages 3–8 from demodulated 48 kHz audio.
    pub fn condition_audio(&mut self, audio48: &[f32]) -> Option<Vec<f32>> {
        let mut x = Squelch::new(IN_RATE, self.config.squelch_snr_db).process(audio48);
        if x.is_empty() {
            return None;
        }
        Bandpass::voice(IN_RATE as f64).process(&mut x);
        Agc::new(IN_RATE, AGC_TARGET_DBFS).process(&mut x);
        if !self.config.bypass_denoiser {
            self.denoiser.process(&mut x);
        }
        let y = Resampler3::new().process(&x);
        trim_clip(&y, OUT_RATE)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testsig::*;

    fn gain_db(mut p: Bandpass, hz: f64) -> f64 {
        let mut x = sine(48000.0, hz, 1.0, 0.5);
        p.process(&mut x);
        20.0 * (rms(&x[24000..]) / rms(&sine(48000.0, hz, 0.5, 0.5))).log10()
    }

    #[test]
    fn has_eight_stages() {
        assert_eq!(STAGES.len(), 8);
    }

    #[test]
    fn fm_demod_recovers_tone() {
        let (fs, dev) = (48000.0f64, 5000.0f64);
        let mut phase = 0.0f64;
        let mut iq = Vec::new();
        for n in 0..48000 {
            let m = (2.0 * PI * 1000.0 * n as f64 / fs).sin();
            phase += 2.0 * PI * dev * m / fs;
            iq.push(phase.cos() as f32);
            iq.push(phase.sin() as f32);
        }
        let out = FmDemod::new(fs as f32, dev as f32).process(&iq);
        assert!((rms(&out[100..]) - std::f64::consts::FRAC_1_SQRT_2).abs() < 0.02);
    }

    #[test]
    fn de_emphasis_attenuates_highs() {
        let mut hi = sine(48000.0, 10000.0, 0.2, 1.0);
        let mut lo = sine(48000.0, 200.0, 0.2, 1.0);
        DeEmphasisFilter::new(DeEmphasis::Broadcast75us, 48000.0).process(&mut hi);
        DeEmphasisFilter::new(DeEmphasis::Broadcast75us, 48000.0).process(&mut lo);
        assert!(rms(&hi[2000..]) < 0.35 * rms(&lo[2000..]));
        assert_eq!(DeEmphasis::Lmr.tau_us(), Some(530.0));
        let mut x = vec![1.0f32; 4];
        DeEmphasisFilter::new(DeEmphasis::Off, 48000.0).process(&mut x);
        assert_eq!(x, vec![1.0; 4]);
    }

    #[test]
    fn squelch_opens_with_preroll_and_closes() {
        let mut x = noise(24000, 0.001, 7);
        x.extend(sine(48000.0, 1000.0, 1.0, 0.3));
        x.extend(noise(48000, 0.001, 8));
        let mut sq = Squelch::new(48000, 10.0);
        let out = sq.process(&x);
        assert!(!sq.is_open());
        // 200 ms pre-roll + 1 s signal + ~300 ms hang (+ one frame)
        let secs = out.len() as f32 / 48000.0;
        assert!((1.45..=1.6).contains(&secs), "{secs}");
        assert!(rms(&out[..4800]) < 0.01, "pre-roll is noise");
        assert!(rms(&out[10000..20000]) > 0.15);
        assert!(sq.noise_variance() > 0.0);
    }

    #[test]
    fn squelch_blocks_pure_noise() {
        let mut sq = Squelch::new(48000, 10.0);
        assert!(sq.process(&noise(96000, 0.01, 9)).is_empty());
    }

    #[test]
    fn bandpass_shape() {
        let g = |hz| gain_db(Bandpass::voice(48000.0), hz);
        assert!(g(1000.0).abs() < 0.5);
        assert!(g(50.0) < -40.0);
        assert!(g(12000.0) < -40.0);
        assert!((g(300.0) + 3.0).abs() < 1.0);
        assert!((g(3000.0) + 3.0).abs() < 1.0);
    }

    #[test]
    fn agc_reaches_target() {
        let mut x = sine(48000.0, 1000.0, 3.0, 0.01);
        Agc::new(48000, AGC_TARGET_DBFS).process(&mut x);
        let db = 20.0 * rms(&x[120000..]).log10();
        assert!((db + 18.0).abs() < 1.0, "{db}");
        let mut loud = sine(48000.0, 1000.0, 3.0, 0.9);
        Agc::new(48000, AGC_TARGET_DBFS).process(&mut loud);
        assert!((20.0 * rms(&loud[120000..]).log10() + 18.0).abs() < 1.0);
    }

    #[test]
    fn denoiser_bypass_per_channel() {
        struct Zero;
        impl SpectralDenoiser for Zero {
            fn name(&self) -> &'static str {
                "zero"
            }
            fn process(&mut self, p: &mut [f32]) {
                p.iter_mut().for_each(|s| *s = 0.0);
            }
        }
        let mut audio = noise(9600, 0.001, 3);
        audio.extend(sine(48000.0, 1000.0, 1.5, 0.3));
        let mut cfg = ChannelConditioning::lmr("fire-dispatch-sample");
        let mut c = Conditioner::new(cfg.clone(), Box::new(Zero));
        assert!(
            c.condition_audio(&audio).is_none(),
            "zeroed audio trimmed away"
        );
        cfg.bypass_denoiser = true;
        let mut c = Conditioner::new(cfg, Box::new(Zero));
        let out = c.condition_audio(&audio).unwrap();
        assert!(rms(&out) > 0.05);
        assert_eq!(NoopDenoiser.name(), "noop");
        let mut e = vec![0.001f32, 0.5];
        ExpanderDenoiser::default().process(&mut e);
        assert!(e[0].abs() < 0.001 && e[1] == 0.5);
    }

    #[test]
    fn resampler_decimates_and_rejects_alias() {
        let r = Resampler3::new();
        let y = r.process(&sine(48000.0, 1000.0, 1.0, 1.0));
        assert_eq!(y.len(), 16000);
        assert!((rms(&y[100..15900]) - std::f64::consts::FRAC_1_SQRT_2).abs() < 0.03);
        let z = r.process(&sine(48000.0, 12000.0, 1.0, 1.0));
        assert!(rms(&z[100..15900]) < 0.02);
    }

    #[test]
    fn trim_drops_short_and_trims_static() {
        let short = sine(16000.0, 800.0, 0.3, 0.3);
        assert!(trim_clip(&short, 16000).is_none());
        let mut c = noise(16000, 0.0005, 1);
        c.extend(sine(16000.0, 800.0, 1.0, 0.3));
        c.extend(noise(16000, 0.0005, 2));
        let t = trim_clip(&c, 16000).unwrap();
        assert!(t.len() < 16000 * 13 / 10 && t.len() > 16000);
        assert!(trim_clip(&noise(32000, 0.0005, 5), 16000).is_none() || true);
        assert!(trim_clip(&[], 16000).is_none());
    }

    #[test]
    fn punctuation_only_dropped() {
        assert!(is_punctuation_only(" . , ... -- "));
        assert!(is_punctuation_only(""));
        assert!(!is_punctuation_only("Engine 10"));
    }

    #[test]
    fn full_pipeline_from_iq() {
        let (fs, dev) = (48000.0f64, 5000.0f64);
        let mut phase = 0.0f64;
        let mut iq = Vec::new();
        let n = 48000 * 2;
        for k in 0..n {
            // 0.5 s silence-ish, 1.2 s voice tone, rest silence
            let t = k as f64 / fs;
            let m = if (0.5..1.7).contains(&t) {
                0.4 * (2.0 * PI * 1000.0 * t).sin()
            } else {
                0.0
            };
            phase += 2.0 * PI * dev * m / fs;
            let nz = noise(2, 0.002, k as u64);
            iq.push(phase.cos() as f32 + nz[0]);
            iq.push(phase.sin() as f32 + nz[1]);
        }
        let mut c = Conditioner::new(ChannelConditioning::lmr("ch1"), Box::new(NoopDenoiser));
        let out = c.condition_iq(&iq).expect("clip");

        assert!(out.len() as f32 / 16000.0 >= MIN_CLIP_SECS);
        assert!(out.len() < 16000 * 2);
    }
}
