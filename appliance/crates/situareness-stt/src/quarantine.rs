//! `STT-004` provenance quarantine: transcripts are immutably `AutoStt`,
//! capped at Level 3 and always carry the unverified badge and clip link.

use situareness_core::json::Json;
use situareness_core::provenance::tiers::Level3;
use situareness_core::provenance::{Alert, AutoStt};
use situareness_core::{ProvenanceAuthority, AUTO_STT_BADGE};

/// API path of the audio clip for a transcript.
pub fn clip_url(clip_id: u64) -> String {
    format!("/api/v1/rf/clips/{clip_id}.opus")
}

/// An automatic transcript. Fields are private: provenance cannot be changed.
#[derive(Debug, Clone, PartialEq)]
pub struct Transcript {
    clip_id: u64,
    channel: String,
    text: String,
    confidence: f32,
}

impl Transcript {
    pub fn new(clip_id: u64, channel: &str, text: &str, confidence: f32) -> Self {
        Self {
            clip_id,
            channel: channel.into(),
            text: text.trim().into(),
            confidence,
        }
    }
    pub fn clip_id(&self) -> u64 {
        self.clip_id
    }
    pub fn channel(&self) -> &str {
        &self.channel
    }
    pub fn text(&self) -> &str {
        &self.text
    }
    pub fn confidence(&self) -> f32 {
        self.confidence
    }
    /// Always [`ProvenanceAuthority::AutoStt`].
    pub fn provenance(&self) -> ProvenanceAuthority {
        ProvenanceAuthority::AutoStt
    }
    pub fn clip_url(&self) -> String {
        clip_url(self.clip_id)
    }
    /// Human rendering: badge, text, clip link.
    pub fn render(&self) -> String {
        format!("{AUTO_STT_BADGE} {} ({})", self.text, self.clip_url())
    }
    /// The only alert form available: `AutoStt` at Level 3.
    pub fn to_alert(&self) -> Alert<AutoStt, Level3> {
        Alert::<AutoStt, Level3>::new(format!("stt-{}", self.clip_id), self.text.clone())
    }
    pub fn to_json(&self) -> String {
        Json::obj()
            .with("id", format!("stt-{}", self.clip_id))
            .with("provenance", self.provenance().as_str())
            .with("pill", AUTO_STT_BADGE)
            .with("tier", 3u32)
            .with("channel", self.channel.as_str())
            .with("text", self.text.as_str())
            .with("confidence", self.confidence as f64)
            .with("display", self.render())
            .with("clip_url", self.clip_url())
            .render()
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use situareness_core::{authorize, SeverityTier};

    fn t() -> Transcript {
        Transcript::new(
            42,
            "fire-dispatch-sample",
            " Engine 10 responding to Liberty Street ",
            0.81,
        )
    }

    #[test]
    fn badge_and_clip_link() {
        let r = t().render();
        assert!(r.starts_with("[AUTO STT · UNVERIFIED] Engine 10 responding"));
        assert!(r.contains("/api/v1/rf/clips/42.opus"));
        assert_eq!(
            t().to_alert().display_text(),
            "[AUTO STT · UNVERIFIED] Engine 10 responding to Liberty Street"
        );
        assert_eq!(t().to_alert().id(), "stt-42");
    }

    #[test]
    fn golden_rule_rejects_level1_and_level2() {
        let p = t().provenance();
        assert_eq!(p, ProvenanceAuthority::AutoStt);
        assert!(authorize(p, false, SeverityTier::Level1).is_err());
        assert!(authorize(p, true, SeverityTier::Level1).is_err());
        assert!(authorize(p, false, SeverityTier::Level2).is_err());
        assert!(authorize(p, true, SeverityTier::Level2).is_err());
        assert!(authorize(p, false, SeverityTier::Level3).is_ok());
        assert!(!p.ha_relay_eligible());
        assert_eq!(t().to_alert().tier(), SeverityTier::Level3);
    }

    #[test]
    fn json_shape() {
        let j = t().to_json();
        assert!(j.contains("\"provenance\":\"auto_stt\""));
        assert!(j.contains("\"tier\":3"));
        assert!(j.contains("/api/v1/rf/clips/42.opus"));
        assert!(j.contains("AUTO STT"));
    }
}
