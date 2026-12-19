//! SDR hardware topology, USB source trait, tuning profiles, and indoor antenna guidance (`RF-001`, `RF-007`).

use std::fmt;

/// Kernel DVB drivers that claim RTL2832U dongles and must be blacklisted.
pub const KERNEL_BLACKLIST: [&str; 2] = ["dvb_usb_rtl28xxu", "rtl2832"];

/// Default RTL-SDR IQ sample rate (2.4 MS/s).
pub const DEFAULT_SAMPLE_RATE_HZ: u32 = 2_400_000;

/// ITU-R P.2109-2 indoor reception guidance: building entry loss increases sharply
/// through metallized/low-E glass and reinforced concrete; place antennas near an
/// exterior non-metallized window facing the target transmitter when possible.
pub const ITU_R_P2109_2_GUIDANCE: &str =
    "ITU-R P.2109-2: Expect 10-25 dB building entry loss indoors (higher behind low-E/metallized glass or concrete). Mount the antenna near an exterior non-metallized window.";

/// 1090 MHz ADS-B SAW bandpass filter guidance.
pub const SAW_FILTER_1090_GUIDANCE: &str =
    "1090 MHz ADS-B: Use a 1090 MHz SAW bandpass filter ahead of the SDR to reject out-of-band cellular/broadcast overload.";

/// 88-108 MHz FM broadcast notch filter guidance for R860 tuners.
pub const FM_NOTCH_R860_GUIDANCE: &str =
    "R860 FM Notch: Use an 88-108 MHz FM broadcast band-stop filter with R860 tuners (e.g., NESDR SMArt v5) in urban RF environments.";

/// Supported RTL-SDR dongle models.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum DongleModel {
    /// Recommended OEM pairing: R860 tuner, +-0.5 PPM TCXO.
    NesdrSmartV5,
    /// User-owned RTL-SDR Blog V3.
    RtlSdrBlogV3,
    /// User-owned RTL-SDR Blog V4.
    RtlSdrBlogV4,
    /// User-owned RTL-SDR Blog V4L.
    RtlSdrBlogV4L,
}

impl DongleModel {
    pub const ALL: [DongleModel; 4] = [
        Self::NesdrSmartV5,
        Self::RtlSdrBlogV3,
        Self::RtlSdrBlogV4,
        Self::RtlSdrBlogV4L,
    ];

    /// Whether this dongle is the recommended OEM pairing.
    pub const fn is_recommended(self) -> bool {
        matches!(self, Self::NesdrSmartV5)
    }

    pub const fn as_str(self) -> &'static str {
        match self {
            Self::NesdrSmartV5 => "nesdr_smart_v5",
            Self::RtlSdrBlogV3 => "rtl_sdr_blog_v3",
            Self::RtlSdrBlogV4 => "rtl_sdr_blog_v4",
            Self::RtlSdrBlogV4L => "rtl_sdr_blog_v4l",
        }
    }

    pub const fn tuner(self) -> &'static str {
        match self {
            Self::NesdrSmartV5 => "R860",
            Self::RtlSdrBlogV3 => "R820T2",
            Self::RtlSdrBlogV4 | Self::RtlSdrBlogV4L => "R828D",
        }
    }

    pub const fn tcxo_ppm(self) -> f32 {
        match self {
            Self::NesdrSmartV5 => 0.5,
            Self::RtlSdrBlogV3 | Self::RtlSdrBlogV4 | Self::RtlSdrBlogV4L => 1.0,
        }
    }

    /// R860 front-ends benefit from an 88-108 MHz FM notch filter in urban areas.
    pub const fn needs_fm_notch(self) -> bool {
        matches!(self, Self::NesdrSmartV5)
    }
}

/// Check whether a Linux kernel module name is in [`KERNEL_BLACKLIST`].
pub fn is_kernel_module_blacklisted(module: &str) -> bool {
    let trimmed = module.trim();
    KERNEL_BLACKLIST.contains(&trimmed)
}

/// Render `/etc/modprobe.d/situareness-rtlsdr.conf` blacklist lines.
pub fn modprobe_blacklist_conf() -> String {
    let mut out = String::from("# Blacklist DVB drivers for pure-Rust USB SDR access\n");
    for module in KERNEL_BLACKLIST {
        out.push_str("blacklist ");
        out.push_str(module);
        out.push('\n');
    }
    out
}

/// Errors returned by SDR configuration and streaming.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum HardwareError {
    /// Hardware AGC must remain disabled (`hardware_agc == false`).
    HardwareAgcForbidden,
    /// Sample rate is zero or unsupported.
    InvalidSampleRate(u32),
    /// Center frequency is zero or out of range.
    InvalidFrequency(u64),
    /// Underlying USB or driver I/O error.
    Io(String),
}

impl fmt::Display for HardwareError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::HardwareAgcForbidden => {
                write!(f, "hardware_agc must be false for deterministic RF reception")
            }
            Self::InvalidSampleRate(r) => write!(f, "invalid SDR sample rate: {r} Hz"),
            Self::InvalidFrequency(hz) => write!(f, "invalid SDR center frequency: {hz} Hz"),
            Self::Io(msg) => write!(f, "SDR I/O error: {msg}"),
        }
    }
}

impl std::error::Error for HardwareError {}

/// Validated SDR configuration enforcing `hardware_agc: false`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct SdrConfig {
    pub dongle: DongleModel,
    pub center_hz: u64,
    pub sample_rate_hz: u32,
    pub gain_tenths_db: i32,
    /// Invariant: must always be `false`.
    pub hardware_agc: bool,
}

impl SdrConfig {
    /// Create a new configuration with `hardware_agc` disabled.
    pub fn new(
        dongle: DongleModel,
        center_hz: u64,
        sample_rate_hz: u32,
        gain_tenths_db: i32,
    ) -> Result<Self, HardwareError> {
        let cfg = Self {
            dongle,
            center_hz,
            sample_rate_hz,
            gain_tenths_db,
            hardware_agc: false,
        };
        cfg.validate()?;
        Ok(cfg)
    }

    /// Validate all configuration invariants, including `hardware_agc == false`.
    pub fn validate(&self) -> Result<(), HardwareError> {
        if self.hardware_agc {
            return Err(HardwareError::HardwareAgcForbidden);
        }
        if self.sample_rate_hz == 0 {
            return Err(HardwareError::InvalidSampleRate(self.sample_rate_hz));
        }
        if self.center_hz == 0 {
            return Err(HardwareError::InvalidFrequency(self.center_hz));
        }
        Ok(())
    }
}

/// Complex baseband IQ sample normalized to `[-1.0, 1.0]`.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct IqSample {
    pub i: f32,
    pub q: f32,
}

impl IqSample {
    pub const ZERO: Self = Self { i: 0.0, q: 0.0 };

    pub const fn new(i: f32, q: f32) -> Self {
        Self { i, q }
    }

    /// Convert raw unsigned 8-bit RTL-SDR IQ bytes into normalized `[-1.0, 1.0]` floats.
    #[inline]
    pub fn from_u8_iq(i: u8, q: u8) -> Self {
        Self {
            i: (f32::from(i) - 127.5) / 127.5,
            q: (f32::from(q) - 127.5) / 127.5,
        }
    }
}

/// Pure-Rust USB SDR source trait (implemented by `nusb`/`desperado` backends or test mocks).
pub trait SdrSource {
    fn model(&self) -> DongleModel;
    fn center_hz(&self) -> u64;
    fn sample_rate_hz(&self) -> u32;
    fn hardware_agc(&self) -> bool;
    fn read_iq(&mut self, buf: &mut [IqSample]) -> Result<usize, HardwareError>;
}

/// Fixed-LO tuning profile for single- or dual-dongle deployments.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct TuningProfile {
    pub id: &'static str,
    pub label: &'static str,
    pub center_hz: u64,
    pub band_min_hz: u64,
    pub band_max_hz: u64,
    pub sample_rate_hz: u32,
    pub single_dongle_compatible: bool,
}

/// Single-dongle fixed-LO profile covering NWR (162.400–162.550 MHz) and Marine AIS (161.975/162.025 MHz).
pub const PROFILE_NWR_AIS: TuningProfile = TuningProfile {
    id: "nwr_ais_162_200",
    label: "NWR + Marine AIS (162.200 MHz)",
    center_hz: 162_200_000,
    band_min_hz: 161_000_000,
    band_max_hz: 163_400_000,
    sample_rate_hz: DEFAULT_SAMPLE_RATE_HZ,
    single_dongle_compatible: true,
};

/// NYC FDNY UHF dispatch profile centered at 482.700 MHz.
pub const PROFILE_NYC_FDNY_UHF: TuningProfile = TuningProfile {
    id: "nyc_fdny_uhf_482_700",
    label: "NYC FDNY UHF (482.700 MHz)",
    center_hz: 482_700_000,
    band_min_hz: 481_500_000,
    band_max_hz: 483_900_000,
    sample_rate_hz: DEFAULT_SAMPLE_RATE_HZ,
    single_dongle_compatible: false,
};

/// Washington, DC 769-860 MHz P25 public-safety profile.
pub const PROFILE_DC_P25: TuningProfile = TuningProfile {
    id: "dc_p25_769_860",
    label: "DC P25 Trunked (769-860 MHz)",
    center_hz: 771_000_000,
    band_min_hz: 769_000_000,
    band_max_hz: 860_000_000,
    sample_rate_hz: DEFAULT_SAMPLE_RATE_HZ,
    single_dongle_compatible: false,
};

/// 1090 MHz ADS-B profile (pair with 1090 MHz SAW filter).
pub const PROFILE_ADSB_1090: TuningProfile = TuningProfile {
    id: "adsb_1090",
    label: "ADS-B (1090 MHz)",
    center_hz: 1_090_000_000,
    band_min_hz: 1_089_000_000,
    band_max_hz: 1_091_000_000,
    sample_rate_hz: DEFAULT_SAMPLE_RATE_HZ,
    single_dongle_compatible: false,
};

/// All built-in regional and aviation/maritime tuning profiles.
pub const TUNING_PROFILES: [TuningProfile; 4] = [
    PROFILE_NWR_AIS,
    PROFILE_NYC_FDNY_UHF,
    PROFILE_DC_P25,
    PROFILE_ADSB_1090,
];

#[cfg(test)]
mod tests {
    use super::*;

    struct MockSource {
        cfg: SdrConfig,
    }

    impl SdrSource for MockSource {
        fn model(&self) -> DongleModel {
            self.cfg.dongle
        }
        fn center_hz(&self) -> u64 {
            self.cfg.center_hz
        }
        fn sample_rate_hz(&self) -> u32 {
            self.cfg.sample_rate_hz
        }
        fn hardware_agc(&self) -> bool {
            self.cfg.hardware_agc
        }
        fn read_iq(&mut self, buf: &mut [IqSample]) -> Result<usize, HardwareError> {
            for s in buf.iter_mut() {
                *s = IqSample::ZERO;
            }
            Ok(buf.len())
        }
    }

    #[test]
    fn dongle_models_and_recommendations() {
        assert!(DongleModel::NesdrSmartV5.is_recommended());
        assert!(DongleModel::NesdrSmartV5.needs_fm_notch());
        assert_eq!(DongleModel::NesdrSmartV5.tuner(), "R860");
        assert!(!DongleModel::RtlSdrBlogV3.is_recommended());
        assert!(!DongleModel::RtlSdrBlogV4.is_recommended());
        assert!(!DongleModel::RtlSdrBlogV4L.is_recommended());
    }

    #[test]
    fn hardware_agc_must_be_false() {
        let mut cfg = SdrConfig::new(
            DongleModel::NesdrSmartV5,
            PROFILE_NWR_AIS.center_hz,
            DEFAULT_SAMPLE_RATE_HZ,
            320,
        )
        .expect("valid config");
        assert!(!cfg.hardware_agc);

        cfg.hardware_agc = true;
        assert_eq!(cfg.validate(), Err(HardwareError::HardwareAgcForbidden));
    }

    #[test]
    fn kernel_blacklist_contains_dvb_drivers() {
        assert!(is_kernel_module_blacklisted("dvb_usb_rtl28xxu"));
        assert!(is_kernel_module_blacklisted("rtl2832"));
        assert!(!is_kernel_module_blacklisted("usbcore"));
        let conf = modprobe_blacklist_conf();
        assert!(conf.contains("blacklist dvb_usb_rtl28xxu"));
        assert!(conf.contains("blacklist rtl2832"));
    }

    #[test]
    fn tuning_profiles_and_guidance_constants() {
        assert_eq!(PROFILE_NYC_FDNY_UHF.center_hz, 482_700_000);
        assert_eq!(PROFILE_NWR_AIS.center_hz, 162_200_000);
        assert!(PROFILE_NWR_AIS.single_dongle_compatible);
        assert_eq!(PROFILE_DC_P25.band_min_hz, 769_000_000);
        assert_eq!(PROFILE_DC_P25.band_max_hz, 860_000_000);
        assert_eq!(PROFILE_ADSB_1090.center_hz, 1_090_000_000);
        assert!(ITU_R_P2109_2_GUIDANCE.contains("ITU-R P.2109-2"));
        assert!(SAW_FILTER_1090_GUIDANCE.contains("SAW"));
        assert!(FM_NOTCH_R860_GUIDANCE.contains("R860"));
    }

    #[test]
    fn sdr_source_trait_and_iq_conversion() {
        let cfg = SdrConfig::new(
            DongleModel::RtlSdrBlogV4,
            PROFILE_NYC_FDNY_UHF.center_hz,
            DEFAULT_SAMPLE_RATE_HZ,
            280,
        )
        .unwrap();
        let mut src = MockSource { cfg };
        assert!(!src.hardware_agc());
        let mut buf = [IqSample::ZERO; 4];
        assert_eq!(src.read_iq(&mut buf).unwrap(), 4);
        let s = IqSample::from_u8_iq(255, 0);
        assert!((s.i - 1.0).abs() < 1e-4);
        assert!((s.q + 1.0).abs() < 1e-4);
    }
}
