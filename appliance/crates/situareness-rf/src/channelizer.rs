//! Fixed-LO NCO+FIR channelizer (`RF-002`).
//!
//! Slices a 2.4 MS/s complex IQ stream into 8–16 baseband channels at
//! 24–48 kHz while rejecting channel plans within ±15 kHz of the DC spike.

use crate::hardware::IqSample;
use std::f64::consts::PI;
use std::fmt;

/// Minimum allowed number of channels in a plan.
pub const MIN_CHANNELS: usize = 8;
/// Maximum allowed number of channels in a plan.
pub const MAX_CHANNELS: usize = 16;
/// Minimum allowed baseband output sample rate (Hz).
pub const MIN_OUTPUT_RATE_HZ: u32 = 24_000;
/// Maximum allowed baseband output sample rate (Hz).
pub const MAX_OUTPUT_RATE_HZ: u32 = 48_000;
/// DC spike exclusion half-width (Hz): offsets with `|offset_hz| <= 15_000` are rejected.
pub const DC_EXCLUSION_HZ: i32 = 15_000;

/// Specification for a single baseband channel relative to the fixed LO center.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChannelSpec {
    pub id: String,
    pub offset_hz: i32,
}

impl ChannelSpec {
    pub fn new(id: impl Into<String>, offset_hz: i32) -> Self {
        Self {
            id: id.into(),
            offset_hz,
        }
    }
}

/// Errors returned when validating or constructing a [`ChannelizerPlan`].
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ChannelizerError {
    InvalidChannelCount(usize),
    InvalidOutputRate(u32),
    NonIntegerDecimation {
        input_rate_hz: u32,
        output_rate_hz: u32,
    },
    DcSpikeZone {
        id: String,
        offset_hz: i32,
    },
    OutOfBand {
        id: String,
        offset_hz: i32,
        max_offset_hz: i32,
    },
}

impl fmt::Display for ChannelizerError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidChannelCount(n) => {
                write!(f, "channel count {n} must be in {MIN_CHANNELS}..={MAX_CHANNELS}")
            }
            Self::InvalidOutputRate(r) => {
                write!(
                    f,
                    "output rate {r} Hz must be in {MIN_OUTPUT_RATE_HZ}..={MAX_OUTPUT_RATE_HZ}"
                )
            }
            Self::NonIntegerDecimation {
                input_rate_hz,
                output_rate_hz,
            } => write!(
                f,
                "input rate {input_rate_hz} Hz is not an integer multiple of {output_rate_hz} Hz"
            ),
            Self::DcSpikeZone { id, offset_hz } => write!(
                f,
                "channel '{id}' offset {offset_hz} Hz falls within +-{DC_EXCLUSION_HZ} Hz DC spike zone"
            ),
            Self::OutOfBand {
                id,
                offset_hz,
                max_offset_hz,
            } => write!(
                f,
                "channel '{id}' offset {offset_hz} Hz exceeds +-{max_offset_hz} Hz passband"
            ),
        }
    }
}

impl std::error::Error for ChannelizerError {}

/// Validated channelizer plan.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ChannelizerPlan {
    pub input_rate_hz: u32,
    pub output_rate_hz: u32,
    pub decimation: usize,
    pub channels: Vec<ChannelSpec>,
}

impl ChannelizerPlan {
    pub fn new(
        input_rate_hz: u32,
        output_rate_hz: u32,
        channels: Vec<ChannelSpec>,
    ) -> Result<Self, ChannelizerError> {
        if !(MIN_CHANNELS..=MAX_CHANNELS).contains(&channels.len()) {
            return Err(ChannelizerError::InvalidChannelCount(channels.len()));
        }
        if !(MIN_OUTPUT_RATE_HZ..=MAX_OUTPUT_RATE_HZ).contains(&output_rate_hz) {
            return Err(ChannelizerError::InvalidOutputRate(output_rate_hz));
        }
        if input_rate_hz == 0 || input_rate_hz % output_rate_hz != 0 {
            return Err(ChannelizerError::NonIntegerDecimation {
                input_rate_hz,
                output_rate_hz,
            });
        }
        let max_offset_hz = (input_rate_hz as i32 / 2) - (output_rate_hz as i32 / 2);
        for ch in &channels {
            if ch.offset_hz.abs() <= DC_EXCLUSION_HZ {
                return Err(ChannelizerError::DcSpikeZone {
                    id: ch.id.clone(),
                    offset_hz: ch.offset_hz,
                });
            }
            if ch.offset_hz.abs() > max_offset_hz {
                return Err(ChannelizerError::OutOfBand {
                    id: ch.id.clone(),
                    offset_hz: ch.offset_hz,
                    max_offset_hz,
                });
            }
        }
        Ok(Self {
            input_rate_hz,
            output_rate_hz,
            decimation: (input_rate_hz / output_rate_hz) as usize,
            channels,
        })
    }
}

#[derive(Debug, Clone)]
struct ChannelState {
    phase: f64,
    phase_step: f64,
    delay: Vec<IqSample>,
    delay_idx: usize,
}

/// Multi-channel fixed-LO NCO + Hamming-windowed sinc FIR decimator.
#[derive(Debug, Clone)]
pub struct Channelizer {
    plan: ChannelizerPlan,
    taps: Vec<f32>,
    channels: Vec<ChannelState>,
    sample_counter: usize,
}

impl Channelizer {
    /// Construct a streaming channelizer from a validated [`ChannelizerPlan`].
    pub fn new(plan: ChannelizerPlan) -> Self {
        let num_taps = 201;
        let taps = design_lowpass_fir(num_taps, plan.input_rate_hz, plan.output_rate_hz);
        let channels = plan
            .channels
            .iter()
            .map(|spec| ChannelState {
                phase: 0.0,
                phase_step: -2.0 * PI * f64::from(spec.offset_hz) / f64::from(plan.input_rate_hz),
                delay: vec![IqSample::ZERO; num_taps],
                delay_idx: 0,
            })
            .collect();
        Self {
            plan,
            taps,
            channels,
            sample_counter: 0,
        }
    }

    pub fn plan(&self) -> &ChannelizerPlan {
        &self.plan
    }

    /// Process an incoming 2.4 MS/s IQ slice and return one baseband `Vec<IqSample>` per channel.
    pub fn process(&mut self, input: &[IqSample]) -> Vec<Vec<IqSample>> {
        let est_out = input.len() / self.plan.decimation + 1;
        let mut outputs: Vec<Vec<IqSample>> = (0..self.channels.len())
            .map(|_| Vec::with_capacity(est_out))
            .collect();
        let num_taps = self.taps.len();

        for &sample in input {
            let emit = self.sample_counter.is_multiple_of(self.plan.decimation);
            self.sample_counter = self.sample_counter.wrapping_add(1);

            for (ch_idx, ch) in self.channels.iter_mut().enumerate() {
                let (sin_p, cos_p) = ch.phase.sin_cos();
                let c = cos_p as f32;
                let s = sin_p as f32;
                let mixed = IqSample {
                    i: sample.i * c - sample.q * s,
                    q: sample.i * s + sample.q * c,
                };
                ch.phase += ch.phase_step;
                if ch.phase > PI {
                    ch.phase -= 2.0 * PI;
                } else if ch.phase < -PI {
                    ch.phase += 2.0 * PI;
                }

                ch.delay[ch.delay_idx] = mixed;
                ch.delay_idx = (ch.delay_idx + 1) % num_taps;

                if emit {
                    let mut acc_i = 0.0_f32;
                    let mut acc_q = 0.0_f32;
                    let mut idx = ch.delay_idx;
                    for &tap in &self.taps {
                        let d = ch.delay[idx];
                        acc_i += d.i * tap;
                        acc_q += d.q * tap;
                        idx += 1;
                        if idx == num_taps {
                            idx = 0;
                        }
                    }
                    outputs[ch_idx].push(IqSample::new(acc_i, acc_q));
                }
            }
        }
        outputs
    }
}

fn design_lowpass_fir(num_taps: usize, input_rate_hz: u32, output_rate_hz: u32) -> Vec<f32> {
    let cutoff = 0.40 * f64::from(output_rate_hz) / f64::from(input_rate_hz);
    let mid = (num_taps - 1) as f64 / 2.0;
    let mut taps = Vec::with_capacity(num_taps);
    let mut sum = 0.0_f64;

    for n in 0..num_taps {
        let x = n as f64 - mid;
        let sinc = if x.abs() < 1e-9 {
            2.0 * cutoff
        } else {
            (2.0 * PI * cutoff * x).sin() / (PI * x)
        };
        let window = 0.54 - 0.46 * (2.0 * PI * n as f64 / (num_taps - 1) as f64).cos();
        let v = sinc * window;
        taps.push(v);
        sum += v;
    }

    taps.into_iter().map(|v| (v / sum) as f32).collect()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hardware::DEFAULT_SAMPLE_RATE_HZ;

    fn sample_channels() -> Vec<ChannelSpec> {
        vec![
            ChannelSpec::new("nwr_1", 200_000),
            ChannelSpec::new("nwr_2", 250_000),
            ChannelSpec::new("nwr_3", 300_000),
            ChannelSpec::new("nwr_4", 350_000),
            ChannelSpec::new("ais_a", -225_000),
            ChannelSpec::new("ais_b", -175_000),
            ChannelSpec::new("marine_16", -400_000),
            ChannelSpec::new("aux_1", 500_000),
        ]
    }

    #[test]
    fn rejects_dc_spike_and_invalid_counts() {
        let mut ch = sample_channels();
        ch[0] = ChannelSpec::new("dc_bad", 15_000);
        assert!(matches!(
            ChannelizerPlan::new(DEFAULT_SAMPLE_RATE_HZ, 48_000, ch),
            Err(ChannelizerError::DcSpikeZone { offset_hz: 15_000, .. })
        ));

        let mut ch_zero = sample_channels();
        ch_zero[2] = ChannelSpec::new("dc_zero", 0);
        assert!(matches!(
            ChannelizerPlan::new(DEFAULT_SAMPLE_RATE_HZ, 48_000, ch_zero),
            Err(ChannelizerError::DcSpikeZone { offset_hz: 0, .. })
        ));

        let too_few = sample_channels()[..7].to_vec();
        assert_eq!(
            ChannelizerPlan::new(DEFAULT_SAMPLE_RATE_HZ, 48_000, too_few),
            Err(ChannelizerError::InvalidChannelCount(7))
        );

        assert_eq!(
            ChannelizerPlan::new(DEFAULT_SAMPLE_RATE_HZ, 16_000, sample_channels()),
            Err(ChannelizerError::InvalidOutputRate(16_000))
        );
    }

    #[test]
    fn test_tone_lands_in_expected_channel() {
        let plan = ChannelizerPlan::new(DEFAULT_SAMPLE_RATE_HZ, 48_000, sample_channels())
            .expect("valid 8-channel plan");
        let mut chan = Channelizer::new(plan);

        // Inject a 250 kHz complex tone (channel index 1: "nwr_2") for 10 ms (24,000 samples).
        let n = 24_000;
        let tone_hz = 250_000.0_f64;
        let fs = f64::from(DEFAULT_SAMPLE_RATE_HZ);
        let iq: Vec<IqSample> = (0..n)
            .map(|k| {
                let phase = 2.0 * PI * tone_hz * (k as f64) / fs;
                let (s, c) = phase.sin_cos();
                IqSample::new(c as f32, s as f32)
            })
            .collect();

        let out = chan.process(&iq);
        assert_eq!(out.len(), 8);
        assert_eq!(out[1].len(), n / 50);

        let powers: Vec<f32> = out
            .iter()
            .map(|samples| {
                // Skip initial FIR transient (first 6 output samples).
                let steady = &samples[6..];
                steady.iter().map(|s| s.i * s.i + s.q * s.q).sum::<f32>() / steady.len() as f32
            })
            .collect();

        let target_power = powers[1];
        assert!(target_power > 0.8, "expected strong baseband tone, got {target_power}");
        for (idx, &p) in powers.iter().enumerate() {
            if idx != 1 {
                assert!(
                    p < target_power * 0.01,
                    "channel {idx} leaked too much power: {p} vs {target_power}"
                );
            }
        }
    }
}
