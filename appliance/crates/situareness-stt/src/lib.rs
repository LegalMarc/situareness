//! situareness-stt: audio conditioning, VAD, STT engine configs, clip ring and
//! provenance quarantine (`STT-001`..`STT-005`). Pure `std`, no external deps.
//!
//! Every transcript is immutably `ProvenanceAuthority::AutoStt` and can only be
//! turned into an `Alert<AutoStt, Level3>`.

pub mod clips;
pub mod conditioning;
pub mod engine;
pub mod quarantine;
pub mod vad;

/// Shared deterministic test-signal helpers.
#[cfg(test)]
pub(crate) mod testsig {
    pub fn sine(fs: f64, hz: f64, secs: f64, amp: f32) -> Vec<f32> {
        let n = (fs * secs) as usize;
        (0..n)
            .map(|i| amp * (2.0 * std::f64::consts::PI * hz * i as f64 / fs).sin() as f32)
            .collect()
    }
    /// Deterministic LCG noise in [-amp, amp].
    pub fn noise(n: usize, amp: f32, seed: u64) -> Vec<f32> {
        let mut s = seed;
        (0..n)
            .map(|_| {
                s = s
                    .wrapping_mul(6364136223846793005)
                    .wrapping_add(1442695040888963407);
                (((s >> 33) as f64 / (1u64 << 31) as f64) as f32 * 2.0 - 1.0) * amp
            })
            .collect()
    }
    pub fn rms(x: &[f32]) -> f64 {
        (x.iter().map(|v| (*v as f64).powi(2)).sum::<f64>() / x.len().max(1) as f64).sqrt()
    }
}
