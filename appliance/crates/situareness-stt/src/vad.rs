//! Voice activity detection: trait plug point (Silero-style) + energy VAD.

/// Frame-level VAD. A neural implementation (e.g. Silero) can plug in here.
pub trait VoiceActivityDetector {
    /// Samples per frame this detector expects (16 kHz mono).
    fn frame_len(&self) -> usize;
    /// Classify one frame; may keep state (hysteresis).
    fn is_speech(&mut self, frame: &[f32]) -> bool;
    fn reset(&mut self);
}

/// Energy VAD with hysteresis and hangover.
#[derive(Debug, Clone)]
pub struct EnergyVad {
    frame: usize,
    on_db: f32,
    off_db: f32,
    hangover_frames: u32,
    active: bool,
    hang: u32,
}

impl EnergyVad {
    /// `sample_rate` Hz, 30 ms frames, on at -40 dBFS, off at -46 dBFS, 150 ms hangover.
    pub fn new(sample_rate: u32) -> Self {
        Self::with_params(sample_rate, 30, -40.0, -46.0, 150)
    }
    pub fn with_params(
        sample_rate: u32,
        frame_ms: u32,
        on_db: f32,
        off_db: f32,
        hang_ms: u32,
    ) -> Self {
        Self {
            frame: (sample_rate * frame_ms / 1000) as usize,
            on_db,
            off_db,
            hangover_frames: hang_ms.div_ceil(frame_ms),
            active: false,
            hang: 0,
        }
    }
    pub fn frame_db(frame: &[f32]) -> f32 {
        let e = frame.iter().map(|v| (*v as f64).powi(2)).sum::<f64>() / frame.len().max(1) as f64;
        (10.0 * (e + 1e-12).log10()) as f32
    }
}

impl VoiceActivityDetector for EnergyVad {
    fn frame_len(&self) -> usize {
        self.frame
    }
    fn is_speech(&mut self, frame: &[f32]) -> bool {
        let db = Self::frame_db(frame);
        if db >= self.on_db {
            self.active = true;
            self.hang = self.hangover_frames;
        } else if self.active && db >= self.off_db {
            self.hang = self.hangover_frames;
        } else if self.active {
            if self.hang > 0 {
                self.hang -= 1;
            } else {
                self.active = false;
            }
        }
        self.active
    }
    fn reset(&mut self) {
        self.active = false;
        self.hang = 0;
    }
}

/// Run a detector across audio, returning `(start_sample, end_sample)` speech segments.
pub fn speech_segments(vad: &mut dyn VoiceActivityDetector, pcm: &[f32]) -> Vec<(usize, usize)> {
    let n = vad.frame_len();
    let mut out = Vec::new();
    let mut start: Option<usize> = None;
    for (i, f) in pcm.chunks_exact(n).enumerate() {
        let s = vad.is_speech(f);
        match (s, start) {
            (true, None) => start = Some(i * n),
            (false, Some(st)) => {
                out.push((st, i * n));
                start = None;
            }
            _ => {}
        }
    }
    if let Some(st) = start {
        out.push((st, pcm.len() / n * n));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testsig::*;

    #[test]
    fn detects_tone_burst_in_silence() {
        let mut pcm = noise(16000, 0.0005, 1);
        pcm.extend(sine(16000.0, 800.0, 1.0, 0.3));
        pcm.extend(noise(16000, 0.0005, 2));
        let mut vad = EnergyVad::new(16000);
        let segs = speech_segments(&mut vad, &pcm);
        assert_eq!(segs.len(), 1);
        let (s, e) = segs[0];
        assert!((15000..=17000).contains(&s));
        assert!((32000..=32000 + 16000 / 2 + 960).contains(&e));
    }

    #[test]
    fn silence_is_not_speech() {
        let mut vad = EnergyVad::new(16000);
        assert!(speech_segments(&mut vad, &noise(32000, 0.001, 3)).is_empty());
    }

    #[test]
    fn reset_clears_state() {
        let mut vad = EnergyVad::new(16000);
        let f = sine(16000.0, 500.0, 0.03, 0.3);
        assert!(vad.is_speech(&f));
        vad.reset();
        assert!(!vad.is_speech(&noise(480, 0.0001, 4)));
    }
}
