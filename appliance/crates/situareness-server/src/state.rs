//! Shared appliance state wiring all 5 sibling crates (`APP-001`, `HA-001`).

use std::io;
use std::path::PathBuf;
use std::sync::{Arc, Mutex};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

use situareness_core::geo::{LatLon, NYC_CITY_HALL};
use situareness_core::json::Json;
use situareness_core::provenance::HaRelayEnvelope;
use situareness_core::{authorize, GoldenRuleViolation, ProvenanceAuthority, SeverityTier, AUTO_STT_BADGE};
use situareness_ingest::cameras::{select_cameras, Camera, Selection, WarningPolygon};
use situareness_rf::hardware::{DongleModel, SdrConfig, DEFAULT_SAMPLE_RATE_HZ, PROFILE_NWR_AIS};
use situareness_rf::same::SameHeader;
use situareness_rf::status::RfStatus;
use situareness_store::{CameraRing, SplitStore};
use situareness_stt::clips::ClipRing;
use situareness_stt::quarantine::Transcript;

use crate::auth::AuthManager;
use crate::config::ServerConfig;

/// An awareness event served by `/api/v1/events` and `/api/v1/stream`.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct EventRecord {
    pub id: String,
    pub source: String,
    pub tier: SeverityTier,
    pub provenance: ProvenanceAuthority,
    pub text: String,
    pub observed_ms: u64,
    pub clip_url: Option<String>,
}

impl EventRecord {
    /// Construct an event after enforcing the provenance Golden Rule.
    pub fn new(
        id: impl Into<String>,
        source: impl Into<String>,
        provenance: ProvenanceAuthority,
        corroborated: bool,
        tier: SeverityTier,
        text: impl Into<String>,
        observed_ms: u64,
        clip_url: Option<String>,
    ) -> Result<Self, GoldenRuleViolation> {
        let approved = authorize(provenance, corroborated, tier)?;
        Ok(Self {
            id: id.into(),
            source: source.into(),
            tier: approved,
            provenance,
            text: text.into(),
            observed_ms,
            clip_url,
        })
    }

    /// Construct a quarantined Level 3 event from an automatic radio transcript.
    pub fn from_transcript(t: &Transcript, observed_ms: u64) -> Self {
        let alert = t.to_alert();
        Self {
            id: alert.id().to_string(),
            source: t.channel().to_string(),
            tier: alert.tier(),
            provenance: alert.provenance(),
            text: t.text().to_string(),
            observed_ms,
            clip_url: Some(t.clip_url()),
        }
    }

    /// Rendered text; unverified transcripts always carry the immutable prefix.
    pub fn display_text(&self) -> String {
        if self.provenance == ProvenanceAuthority::AutoStt {
            format!("{AUTO_STT_BADGE} {}", self.text)
        } else {
            self.text.clone()
        }
    }

    /// Render as a [`Json`] object.
    pub fn to_json_value(&self) -> Json {
        let mut obj = Json::obj()
            .with("id", self.id.as_str())
            .with("source", self.source.as_str())
            .with("tier", self.tier.as_str())
            .with("tier_number", u32::from(self.tier.number()))
            .with("tier_label", self.tier.label())
            .with("provenance", self.provenance.as_str())
            .with("provenance_pill", self.provenance.pill())
            .with("text", self.text.as_str())
            .with("display_text", self.display_text())
            .with("observed_ms", self.observed_ms);
        if let Some(ref url) = self.clip_url {
            obj = obj.with("clip_url", url.as_str());
        }
        obj
    }
}

/// Strictly verbatim payload kinds permitted on the Home Assistant relay plane.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum VerbatimKind {
    /// Verbatim CAP 1.2 XML (`<alert ...>...</alert>`).
    CapXml,
    /// Verbatim 3-burst bit-voted NOAA SAME `ZCZC-...-` header.
    SameVoted,
}

impl VerbatimKind {
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::CapXml => "cap_xml",
            Self::SameVoted => "same_voted",
        }
    }
}

/// Reasons a candidate payload is rejected from the Home Assistant relay plane.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HaRejectReason {
    IneligibleProvenance,
    GoldenRuleViolation,
    NotVerbatimCapXml,
    InvalidSameHeader,
}

/// Verified verbatim record eligible for the Home Assistant relay endpoint.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct VerifiedHaRecord {
    pub id: String,
    pub kind: VerbatimKind,
    pub provenance: ProvenanceAuthority,
    pub tier: SeverityTier,
    pub raw: String,
    pub observed_ms: u64,
}

impl VerifiedHaRecord {
    pub fn to_json_value(&self) -> Json {
        Json::obj()
            .with("id", self.id.as_str())
            .with("kind", self.kind.as_str())
            .with("provenance", self.provenance.as_str())
            .with("tier", self.tier.as_str())
            .with("tier_label", self.tier.label())
            .with("raw", self.raw.as_str())
            .with("observed_ms", self.observed_ms)
    }
}

/// Validate that a payload is strictly verbatim CAP XML or a valid 3-burst voted SAME header.
fn validate_verbatim_payload(kind: VerbatimKind, raw: &str) -> Result<(), HaRejectReason> {
    let trimmed = raw.trim();
    match kind {
        VerbatimKind::CapXml => {
            let starts_xml = trimmed.starts_with("<?xml") || trimmed.starts_with("<alert");
            if starts_xml && trimmed.contains("<alert") && trimmed.contains("</alert>") {
                Ok(())
            } else {
                Err(HaRejectReason::NotVerbatimCapXml)
            }
        }
        VerbatimKind::SameVoted => {
            SameHeader::parse(trimmed).map_err(|_| HaRejectReason::InvalidSameHeader)?;
            Ok(())
        }
    }
}

/// Shared mutable appliance state protected by a mutex.
pub struct AppState {
    pub config: ServerConfig,
    pub started_at: Instant,
    pub auth: AuthManager,
    pub store: Option<SplitStore>,
    pub events: Vec<EventRecord>,
    pub ha_records: Vec<VerifiedHaRecord>,
    pub origin: LatLon,
    pub cameras: Vec<Camera>,
    pub warnings: Vec<WarningPolygon>,
    pub camera_ring: CameraRing,
    pub rf_status: RfStatus,
    pub clip_ring: ClipRing,
}

pub type SharedState = Arc<Mutex<AppState>>;

impl AppState {
    /// Initialize state from [`ServerConfig`], opening `SplitStore` if `--data-dir` is set.
    pub fn from_config(config: ServerConfig) -> io::Result<Self> {
        let mut auth = AuthManager::new(config.pin.clone(), config.pairing_open);
        let store = match &config.data_dir {
            Some(dir) => {
                let s = SplitStore::open(dir)?;
                auth.load_from_store(&s.appliance_state);
                Some(s)
            }
            None => None,
        };
        let sdr_cfg = SdrConfig::new(
            DongleModel::NesdrSmartV5,
            PROFILE_NWR_AIS.center_hz,
            DEFAULT_SAMPLE_RATE_HZ,
            300,
        )
        .expect("default SDR config is valid");
        let rf_status = RfStatus::from_config(&sdr_cfg, PROFILE_NWR_AIS.id, 6);

        Ok(Self {
            config,
            started_at: Instant::now(),
            auth,
            store,
            events: Vec::new(),
            ha_records: Vec::new(),
            origin: NYC_CITY_HALL,
            cameras: Vec::new(),
            warnings: Vec::new(),
            camera_ring: CameraRing::new(),
            rf_status,
            clip_ring: ClipRing::default(),
        })
    }

    pub fn pmtiles_path(&self) -> Option<&PathBuf> {
        self.config.pmtiles.as_ref()
    }

    pub fn uptime_secs(&self) -> u64 {
        self.started_at.elapsed().as_secs()
    }

    /// Push a validated awareness event.
    pub fn push_event(&mut self, event: EventRecord) {
        self.events.push(event);
    }

    /// Admit a compile-time checked relay envelope after validating verbatim CAP XML or SAME framing.
    pub fn push_ha_envelope(
        &mut self,
        envelope: HaRelayEnvelope,
        kind: VerbatimKind,
        observed_ms: u64,
    ) -> Result<(), HaRejectReason> {
        if !envelope.provenance.ha_relay_eligible() {
            return Err(HaRejectReason::IneligibleProvenance);
        }
        validate_verbatim_payload(kind, &envelope.raw)?;
        self.ha_records.push(VerifiedHaRecord {
            id: envelope.id,
            kind,
            provenance: envelope.provenance,
            tier: envelope.tier,
            raw: envelope.raw,
            observed_ms,
        });
        Ok(())
    }

    /// Runtime admission gate for Home Assistant relay records.
    /// Structurally rejects non-primary provenance roles and non-verbatim/scraper payloads.
    pub fn try_admit_ha_record(
        &mut self,
        id: &str,
        provenance: ProvenanceAuthority,
        tier: SeverityTier,
        kind: VerbatimKind,
        raw: &str,
        observed_ms: u64,
    ) -> Result<(), HaRejectReason> {
        if !provenance.ha_relay_eligible() {
            return Err(HaRejectReason::IneligibleProvenance);
        }
        if authorize(provenance, false, tier).is_err() {
            return Err(HaRejectReason::GoldenRuleViolation);
        }
        validate_verbatim_payload(kind, raw)?;
        self.ha_records.push(VerifiedHaRecord {
            id: id.to_string(),
            kind,
            provenance,
            tier,
            raw: raw.to_string(),
            observed_ms,
        });
        Ok(())
    }

    /// Compute statutory camera selection (rejecting private IPs, local hosts, RTSP).
    pub fn selected_cameras(&self) -> Selection {
        select_cameras(self.origin, &self.cameras, &self.warnings)
    }
}

/// Current Unix timestamp in milliseconds.
pub fn now_unix_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// Best-effort appliance RAM stats (MiB) from `/proc/meminfo` on Linux.
pub fn read_ram_mb() -> (Option<u64>, Option<u64>) {
    let Ok(text) = std::fs::read_to_string("/proc/meminfo") else {
        return (None, None);
    };
    let mut total_kb = None;
    let mut avail_kb = None;
    for line in text.lines() {
        if let Some(rest) = line.strip_prefix("MemTotal:") {
            total_kb = rest.split_whitespace().next().and_then(|s| s.parse::<u64>().ok());
        } else if let Some(rest) = line.strip_prefix("MemAvailable:") {
            avail_kb = rest.split_whitespace().next().and_then(|s| s.parse::<u64>().ok());
        }
    }
    match (total_kb, avail_kb) {
        (Some(t), Some(a)) => (Some(t.saturating_sub(a) / 1024), Some(t / 1024)),
        (Some(t), None) => (None, Some(t / 1024)),
        _ => (None, None),
    }
}

/// Best-effort SoC temperature in Celsius from Linux thermal sysfs.
pub fn read_temp_c() -> Option<f64> {
    let raw = std::fs::read_to_string("/sys/class/thermal/thermal_zone0/temp").ok()?;
    let milli: f64 = raw.trim().parse().ok()?;
    Some((milli / 100.0).round() / 10.0)
}
