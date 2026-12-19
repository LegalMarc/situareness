//! Goertzel tone bank for NWR 1050 Hz WAT, 853+960 Hz EAS, and Quick-Call II / Type 99 two-tone paging (`RF-004`).

use std::f64::consts::PI;

/// Analysis window duration (100 ms).
pub const WINDOW_MS: u32 = 100;
/// Minimum required in-band energy ratio (`> 0.70`).
pub const MIN_IN_BAND_RATIO: f64 = 0.70;
/// NWR Weather Alert Tone frequency (Hz).
pub const NWR_WAT_HZ: f64 = 1050.0;
/// Broadcast EAS attention signal frequencies (Hz).
pub const EAS_TONE_A_HZ: f64 = 853.0;
pub const EAS_TONE_B_HZ: f64 = 960.0;

/// Two-tone sequential paging definition (Quick-Call II / Type 99).
#[derive(Debug, Clone, PartialEq)]
pub struct TwoTonePair {
    pub name: String,
    pub tone_a_hz: f64,
    pub tone_b_hz: f64,
}

impl TwoTonePair {
    pub fn new(name: impl Into<String>, tone_a_hz: f64, tone_b_hz: f64) -> Self {
        Self {
            name: name.into(),
            tone_a_hz,
            tone_b_hz,
        }
    }
}

/// Events emitted by [`ToneDetector`].
#[derive(Debug, Clone, PartialEq)]
pub enum ToneEvent {
    /// 1050 Hz NWR Weather Alert Tone sustained 8–10 seconds.
    NwrWat { duration_ms: u32, ratio: f64 },
    /// 853 + 960 Hz EAS attention signal sustained 8–25 seconds.
    EasAttention { duration_ms: u32, ratio: f64 },
    /// Quick-Call II / Type 99 two-tone sequential alert.
    TwoTonePage {
        name: String,
        tone_a_ms: u32,
        tone_b_ms: u32,
    },
}

/// Compute Goertzel two-sided bin energy `2/N * |X(f)|^2` for a real-valued window.
pub fn goertzel_energy(samples: &[f32], sample_rate_hz: u32, target_hz: f64) -> f64 {
    if samples.is_empty() || sample_rate_hz == 0 {
        return 0.0;
    }
    let n = samples.len() as f64;
    let omega = 2.0 * PI * target_hz / f64::from(sample_rate_hz);
    let coeff = 2.0 * omega.cos();
    let mut s_prev = 0.0_f64;
    let mut s_prev2 = 0.0_f64;

    for &x in samples {
        let s = f64::from(x) + coeff * s_prev - s_prev2;
        s_prev2 = s_prev;
        s_prev = s;
    }

    let power = s_prev * s_prev + s_prev2 * s_prev2 - coeff * s_prev * s_prev2;
    (2.0 / n) * power.max(0.0)
}

/// Compute the fraction of total window energy concentrated at `freqs_hz`.
pub fn in_band_energy_ratio(samples: &[f32], sample_rate_hz: u32, freqs_hz: &[f64]) -> f64 {
    let total_energy: f64 = samples.iter().map(|&x| f64::from(x) * f64::from(x)).sum();
    if total_energy <= 1e-12 {
        return 0.0;
    }
    let in_band: f64 = freqs_hz
        .iter()
        .map(|&f| goertzel_energy(samples, sample_rate_hz, f))
        .sum();
    (in_band / total_energy).min(1.0)
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum TwoToneStage {
    Idle,
    ToneA { idx: usize, windows: u32 },
    ToneB { idx: usize, a_windows: u32, b_windows: u32 },
}

/// Stateful 100 ms Goertzel tone-bank detector.
#[derive(Debug, Clone)]
pub struct ToneDetector {
    sample_rate_hz: u32,
    window_samples: usize,
    pairs: Vec<TwoTonePair>,
    wat_windows: u32,
    wat_ratio_sum: f64,
    eas_windows: u32,
    eas_ratio_sum: f64,
    two_tone_stage: TwoToneStage,
}

impl ToneDetector {
    pub fn new(sample_rate_hz: u32, pairs: Vec<TwoTonePair>) -> Self {
        let window_samples = ((sample_rate_hz as usize) * (WINDOW_MS as usize) / 1000).max(1);
        Self {
            sample_rate_hz,
            window_samples,
            pairs,
            wat_windows: 0,
            wat_ratio_sum: 0.0,
            eas_windows: 0,
            eas_ratio_sum: 0.0,
            two_tone_stage: TwoToneStage::Idle,
        }
    }

    pub fn window_samples(&self) -> usize {
        self.window_samples
    }

    /// Process an audio slice in 100 ms windows and return any completed [`ToneEvent`]s.
    pub fn process(&mut self, samples: &[f32]) -> Vec<ToneEvent> {
        let mut events = Vec::new();
        for chunk in samples.chunks_exact(self.window_samples) {
            self.process_window(chunk, &mut events);
        }
        events
    }

    /// Flush any sustained tone that reached its minimum duration at stream end.
    pub fn flush(&mut self) -> Vec<ToneEvent> {
        let mut events = Vec::new();
        self.finalize_wat(&mut events);
        self.finalize_eas(&mut events);
        self.finalize_two_tone(&mut events);
        events
    }

    fn process_window(&mut self, window: &[f32], events: &mut Vec<ToneEvent>) {
        // 1. 1050 Hz NWR WAT (8–10 s => 80..=100 windows).
        let wat_ratio = in_band_energy_ratio(window, self.sample_rate_hz, &[NWR_WAT_HZ]);
        if wat_ratio > MIN_IN_BAND_RATIO {
            self.wat_windows += 1;
            self.wat_ratio_sum += wat_ratio;
        } else {
            self.finalize_wat(events);
        }

        // 2. 853 + 960 Hz EAS Attention (8–25 s => 80..=250 windows).
        let eas_ratio =
            in_band_energy_ratio(window, self.sample_rate_hz, &[EAS_TONE_A_HZ, EAS_TONE_B_HZ]);
        if eas_ratio > MIN_IN_BAND_RATIO {
            self.eas_windows += 1;
            self.eas_ratio_sum += eas_ratio;
        } else {
            self.finalize_eas(events);
        }

        // 3. Quick-Call II / Type 99 two-tone sequential.
        self.step_two_tone(window, events);
    }

    fn finalize_wat(&mut self, events: &mut Vec<ToneEvent>) {
        if (80..=100).contains(&self.wat_windows) {
            events.push(ToneEvent::NwrWat {
                duration_ms: self.wat_windows * WINDOW_MS,
                ratio: self.wat_ratio_sum / f64::from(self.wat_windows),
            });
        }
        self.wat_windows = 0;
        self.wat_ratio_sum = 0.0;
    }

    fn finalize_eas(&mut self, events: &mut Vec<ToneEvent>) {
        if (80..=250).contains(&self.eas_windows) {
            events.push(ToneEvent::EasAttention {
                duration_ms: self.eas_windows * WINDOW_MS,
                ratio: self.eas_ratio_sum / f64::from(self.eas_windows),
            });
        }
        self.eas_windows = 0;
        self.eas_ratio_sum = 0.0;
    }

    fn step_two_tone(&mut self, window: &[f32], events: &mut Vec<ToneEvent>) {
        match self.two_tone_stage {
            TwoToneStage::Idle => {
                for (idx, pair) in self.pairs.iter().enumerate() {
                    if in_band_energy_ratio(window, self.sample_rate_hz, &[pair.tone_a_hz])
                        > MIN_IN_BAND_RATIO
                    {
                        self.two_tone_stage = TwoToneStage::ToneA { idx, windows: 1 };
                        return;
                    }
                }
            }
            TwoToneStage::ToneA { idx, windows } => {
                let pair = &self.pairs[idx];
                if in_band_energy_ratio(window, self.sample_rate_hz, &[pair.tone_a_hz])
                    > MIN_IN_BAND_RATIO
                {
                    self.two_tone_stage = TwoToneStage::ToneA {
                        idx,
                        windows: windows + 1,
                    };
                } else if windows >= 7
                    && in_band_energy_ratio(window, self.sample_rate_hz, &[pair.tone_b_hz])
                        > MIN_IN_BAND_RATIO
                {
                    self.two_tone_stage = TwoToneStage::ToneB {
                        idx,
                        a_windows: windows,
                        b_windows: 1,
                    };
                } else {
                    self.two_tone_stage = TwoToneStage::Idle;
                }
            }
            TwoToneStage::ToneB {
                idx,
                a_windows,
                b_windows,
            } => {
                let pair = &self.pairs[idx];
                if in_band_energy_ratio(window, self.sample_rate_hz, &[pair.tone_b_hz])
                    > MIN_IN_BAND_RATIO
                {
                    self.two_tone_stage = TwoToneStage::ToneB {
                        idx,
                        a_windows,
                        b_windows: b_windows + 1,
                    };
                } else {
                    self.finalize_two_tone(events);
                }
            }
        }
    }

    fn finalize_two_tone(&mut self, events: &mut Vec<ToneEvent>) {
        if let TwoToneStage::ToneB {
            idx,
            a_windows,
            b_windows,
        } = self.two_tone_stage
        {
            if a_windows >= 7 && b_windows >= 15 {
                events.push(ToneEvent::TwoTonePage {
                    name: self.pairs[idx].name.clone(),
                    tone_a_ms: a_windows * WINDOW_MS,
                    tone_b_ms: b_windows * WINDOW_MS,
                });
            }
        }
        self.two_tone_stage = TwoToneStage::Idle;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn synth_tone(freqs: &[f64], duration_ms: u32, sample_rate_hz: u32) -> Vec<f32> {
        let count = (sample_rate_hz as usize) * (duration_ms as usize) / 1000;
        let amp = 1.0 / freqs.len() as f64;
        (0..count)
            .map(|n| {
                let t = n as f64 / f64::from(sample_rate_hz);
                freqs
                    .iter()
                    .map(|&f| amp * (2.0 * PI * f * t).sin())
                    .sum::<f64>() as f32
            })
            .collect()
    }

    #[test]
    fn detects_1050_hz_nwr_wat_and_853_960_eas() {
        let fs = 24_000;
        let mut det = ToneDetector::new(fs, vec![]);

        let wat = synth_tone(&[1050.0], 8_500, fs);
        let mut ev = det.process(&wat);
        ev.extend(det.flush());
        assert!(matches!(
            ev.as_slice(),
            [ToneEvent::NwrWat { duration_ms: 8_500, ratio }] if *ratio > 0.70
        ));

        let eas = synth_tone(&[853.0, 960.0], 10_000, fs);
        let mut ev2 = det.process(&eas);
        ev2.extend(det.flush());
        assert!(matches!(
            ev2.as_slice(),
            [ToneEvent::EasAttention { duration_ms: 10_000, ratio }] if *ratio > 0.70
        ));
    }

    #[test]
    fn detects_quick_call_ii_two_tone_sequential() {
        let fs = 24_000;
        let mut det = ToneDetector::new(
            fs,
            vec![TwoTonePair::new("fdny_station_1", 569.1, 746.8)],
        );
        let mut audio = synth_tone(&[569.1], 1_000, fs);
        audio.extend(synth_tone(&[746.8], 3_000, fs));
        let mut ev = det.process(&audio);
        ev.extend(det.flush());
        assert_eq!(
            ev,
            vec![ToneEvent::TwoTonePage {
                name: "fdny_station_1".to_string(),
                tone_a_ms: 1_000,
                tone_b_ms: 3_000,
            }]
        );
    }
}
