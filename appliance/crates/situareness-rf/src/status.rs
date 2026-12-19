//! RF subsystem health and status JSON for `/api/v1/rf/status`.

use crate::hardware::{DongleModel, SdrConfig};
use situareness_core::json::Json;

/// Snapshot of the RF ingestion & DSP pipeline exposed at `/api/v1/rf/status`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct RfStatus {
    pub dongle: DongleModel,
    pub profile_id: String,
    pub center_hz: u64,
    pub sample_rate_hz: u32,
    pub hardware_agc: bool,
    pub active_channels: usize,
    pub same_decoded_count: u64,
    pub same_suppressed_count: u64,
    pub tone_events_count: u64,
    pub ais_messages_count: u64,
    pub adsb_frames_count: u64,
    pub trunk_clear_count: u64,
    pub ecpa_discarded_count: u64,
}

impl RfStatus {
    /// Construct an initial status snapshot from a validated [`SdrConfig`].
    pub fn from_config(cfg: &SdrConfig, profile_id: impl Into<String>, active_channels: usize) -> Self {
        Self {
            dongle: cfg.dongle,
            profile_id: profile_id.into(),
            center_hz: cfg.center_hz,
            sample_rate_hz: cfg.sample_rate_hz,
            hardware_agc: cfg.hardware_agc,
            active_channels,
            same_decoded_count: 0,
            same_suppressed_count: 0,
            tone_events_count: 0,
            ais_messages_count: 0,
            adsb_frames_count: 0,
            trunk_clear_count: 0,
            ecpa_discarded_count: 0,
        }
    }

    /// Render the status snapshot as a JSON object string for `/api/v1/rf/status`.
    pub fn to_json(&self) -> String {
        Json::obj()
            .with("dongle", self.dongle.as_str())
            .with("tuner", self.dongle.tuner())
            .with("recommended_dongle", self.dongle.is_recommended())
            .with("profile_id", self.profile_id.as_str())
            .with("center_hz", self.center_hz as i64)
            .with("sample_rate_hz", i64::from(self.sample_rate_hz))
            .with("hardware_agc", self.hardware_agc)
            .with("active_channels", self.active_channels as i64)
            .with("same_decoded_count", self.same_decoded_count as i64)
            .with("same_suppressed_count", self.same_suppressed_count as i64)
            .with("tone_events_count", self.tone_events_count as i64)
            .with("ais_messages_count", self.ais_messages_count as i64)
            .with("adsb_frames_count", self.adsb_frames_count as i64)
            .with("trunk_clear_count", self.trunk_clear_count as i64)
            .with("ecpa_discarded_count", self.ecpa_discarded_count as i64)
            .render()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::hardware::{DEFAULT_SAMPLE_RATE_HZ, PROFILE_NWR_AIS};

    #[test]
    fn renders_rf_status_json() {
        let cfg = SdrConfig::new(
            DongleModel::NesdrSmartV5,
            PROFILE_NWR_AIS.center_hz,
            DEFAULT_SAMPLE_RATE_HZ,
            300,
        )
        .unwrap();
        let mut status = RfStatus::from_config(&cfg, PROFILE_NWR_AIS.id, 8);
        status.ecpa_discarded_count = 3;
        let json = status.to_json();
        assert!(json.contains("\"dongle\":\"nesdr_smart_v5\""));
        assert!(json.contains("\"hardware_agc\":false"));
        assert!(json.contains("\"center_hz\":162200000"));
        assert!(json.contains("\"ecpa_discarded_count\":3"));
    }
}
