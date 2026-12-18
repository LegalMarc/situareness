//! Zero-trust provenance roles and the Golden Rule (`TAX-002`, `STT-004`).
//!
//! The Golden Rule is enforced twice:
//!
//! 1. **Type system**: [`Alert<P, T>`] can only be constructed when the provenance
//!    marker `P` implements the eligibility trait for tier `T`. The eligibility traits
//!    are sealed, so downstream crates cannot grant `AutoStt` or `OsintEst` Level 1.
//! 2. **Runtime**: [`authorize`] applies the same rule to dynamically parsed data and
//!    returns a [`GoldenRuleViolation`] instead of silently downgrading.
//!
//! ```
//! use situareness_core::provenance::{Alert, Originator, AutoStt};
//! use situareness_core::provenance::tiers::{Level1, Level3};
//! let a = Alert::<Originator, Level1>::new("nws-1", "Tornado Warning, Kings County NY");
//! assert_eq!(a.tier().number(), 1);
//! let s = Alert::<AutoStt, Level3>::new("stt-1", "engine 10 responding");
//! assert!(s.display_text().starts_with("[AUTO STT · UNVERIFIED]"));
//! ```
//!
//! `AutoStt` can never be Level 1:
//! ```compile_fail
//! use situareness_core::provenance::{Alert, AutoStt};
//! use situareness_core::provenance::tiers::Level1;
//! let _ = Alert::<AutoStt, Level1>::new("x", "y");
//! ```
//!
//! `AutoStt` can never be Level 2:
//! ```compile_fail
//! use situareness_core::provenance::{Alert, AutoStt};
//! use situareness_core::provenance::tiers::Level2;
//! let _ = Alert::<AutoStt, Level2>::new("x", "y");
//! ```
//!
//! `OsintEst` can never be Level 1:
//! ```compile_fail
//! use situareness_core::provenance::{Alert, OsintEst};
//! use situareness_core::provenance::tiers::Level1;
//! let _ = Alert::<OsintEst, Level1>::new("x", "y");
//! ```
//!
//! Uncorroborated `Secondary` can never be Level 1:
//! ```compile_fail
//! use situareness_core::provenance::{Alert, Secondary};
//! use situareness_core::provenance::tiers::Level1;
//! let _ = Alert::<Secondary, Level1>::new("x", "y");
//! ```
//!
//! Only verbatim CAP / voted SAME roles are HA-relay eligible:
//! ```compile_fail
//! use situareness_core::provenance::{Alert, OsintEst, HaRelayEnvelope};
//! use situareness_core::provenance::tiers::Level3;
//! let a = Alert::<OsintEst, Level3>::new("x", "y");
//! let _ = HaRelayEnvelope::from_alert(&a, "<alert/>");
//! ```

use crate::tier::SeverityTier;
use std::fmt;
use std::marker::PhantomData;

/// Fixed prefix rendered for every automatic speech-to-text item.
pub const AUTO_STT_BADGE: &str = "[AUTO STT · UNVERIFIED]";

/// Runtime provenance role tagged on every ingested item.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ProvenanceAuthority {
    /// The issuing authority itself (e.g. NWS CAP, FDNY / DC FEMS official feed).
    Originator,
    /// Authorized redistribution (e.g. IPAWS, NWWS-OI, voted NOAA SAME).
    AuthDist,
    /// Aggregator such as Cloudflare Radar, IODA, ADS-B community feeds.
    Secondary,
    /// Estimates, prediction markets, private "DEFCON" style feeds.
    OsintEst,
    /// On-device automatic speech-to-text of radio audio.
    AutoStt,
}

impl ProvenanceAuthority {
    pub const ALL: [ProvenanceAuthority; 5] = [
        Self::Originator,
        Self::AuthDist,
        Self::Secondary,
        Self::OsintEst,
        Self::AutoStt,
    ];

    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Originator => "originator",
            Self::AuthDist => "authorized_distributor",
            Self::Secondary => "secondary_aggregator",
            Self::OsintEst => "osint_estimate",
            Self::AutoStt => "auto_stt",
        }
    }

    /// UI pill text.
    pub const fn pill(self) -> &'static str {
        match self {
            Self::Originator => "ORIGINATOR",
            Self::AuthDist => "AUTH_DIST",
            Self::Secondary => "SECONDARY",
            Self::OsintEst => "OSINT_EST",
            Self::AutoStt => AUTO_STT_BADGE,
        }
    }

    pub fn parse(s: &str) -> Option<Self> {
        Self::ALL.into_iter().find(|p| p.as_str() == s)
    }

    /// Highest (most severe) tier this role may ever reach.
    pub const fn ceiling(self, corroborated: bool) -> SeverityTier {
        match self {
            Self::Originator | Self::AuthDist => SeverityTier::Level1,
            Self::Secondary if corroborated => SeverityTier::Level1,
            Self::Secondary | Self::OsintEst => SeverityTier::Level2,
            Self::AutoStt => SeverityTier::Level3,
        }
    }

    /// Whether the role may ever travel over the Home Assistant relay plane.
    pub const fn ha_relay_eligible(self) -> bool {
        matches!(self, Self::Originator | Self::AuthDist)
    }
}

impl fmt::Display for ProvenanceAuthority {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.as_str())
    }
}

/// Returned when a requested tier exceeds the provenance ceiling.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct GoldenRuleViolation {
    pub provenance: ProvenanceAuthority,
    pub requested: SeverityTier,
    pub ceiling: SeverityTier,
}

impl fmt::Display for GoldenRuleViolation {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(
            f,
            "golden rule: {} may not reach {} (ceiling {})",
            self.provenance,
            self.requested.label(),
            self.ceiling.label()
        )
    }
}

impl std::error::Error for GoldenRuleViolation {}

/// Runtime Golden Rule check.
pub fn authorize(
    provenance: ProvenanceAuthority,
    corroborated: bool,
    requested: SeverityTier,
) -> Result<SeverityTier, GoldenRuleViolation> {
    let ceiling = provenance.ceiling(corroborated);
    if requested.is_more_severe_than(ceiling) {
        Err(GoldenRuleViolation {
            provenance,
            requested,
            ceiling,
        })
    } else {
        Ok(requested)
    }
}

mod sealed {
    pub trait Sealed {}
}

/// Type-level provenance marker.
pub trait Provenance: sealed::Sealed {
    const AUTHORITY: ProvenanceAuthority;
}

/// Type-level tier marker.
pub trait Tier: sealed::Sealed {
    const TIER: SeverityTier;
}

/// Tier marker types.
pub mod tiers {
    use super::{sealed, SeverityTier, Tier};
    #[derive(Debug, Clone, Copy)]
    pub struct Level1;
    #[derive(Debug, Clone, Copy)]
    pub struct Level2;
    #[derive(Debug, Clone, Copy)]
    pub struct Level3;
    impl sealed::Sealed for Level1 {}
    impl sealed::Sealed for Level2 {}
    impl sealed::Sealed for Level3 {}
    impl Tier for Level1 {
        const TIER: SeverityTier = SeverityTier::Level1;
    }
    impl Tier for Level2 {
        const TIER: SeverityTier = SeverityTier::Level2;
    }
    impl Tier for Level3 {
        const TIER: SeverityTier = SeverityTier::Level3;
    }
}

macro_rules! provenance_marker {
    ($name:ident, $auth:expr) => {
        #[derive(Debug, Clone, Copy)]
        pub struct $name;
        impl sealed::Sealed for $name {}
        impl Provenance for $name {
            const AUTHORITY: ProvenanceAuthority = $auth;
        }
    };
}

provenance_marker!(Originator, ProvenanceAuthority::Originator);
provenance_marker!(AuthDist, ProvenanceAuthority::AuthDist);
provenance_marker!(Secondary, ProvenanceAuthority::Secondary);
/// Secondary aggregator item independently corroborated by an Originator/AuthDist.
/// Only obtainable through [`CorroboratedSecondary::corroborate`].
#[derive(Debug, Clone, Copy)]
pub struct CorroboratedSecondary {
    _private: (),
}
impl sealed::Sealed for CorroboratedSecondary {}
impl Provenance for CorroboratedSecondary {
    const AUTHORITY: ProvenanceAuthority = ProvenanceAuthority::Secondary;
}
provenance_marker!(OsintEst, ProvenanceAuthority::OsintEst);
provenance_marker!(AutoStt, ProvenanceAuthority::AutoStt);

/// Proof token that a secondary item was corroborated by a primary-role alert.
impl CorroboratedSecondary {
    pub fn corroborate<P: PrimaryRole, T: Tier>(
        secondary: Alert<Secondary, T>,
        by: &Alert<P, T>,
    ) -> Alert<CorroboratedSecondary, T> {
        Alert {
            id: secondary.id,
            text: format!("{} (corroborated by {})", secondary.text, by.id),
            _p: PhantomData,
            _t: PhantomData,
        }
    }
}

/// Originator / AuthDist roles.
pub trait PrimaryRole: Provenance {}
impl PrimaryRole for Originator {}
impl PrimaryRole for AuthDist {}

/// Roles eligible for a given tier marker.
pub trait EligibleFor<T: Tier>: Provenance {}

impl EligibleFor<tiers::Level1> for Originator {}
impl EligibleFor<tiers::Level1> for AuthDist {}
impl EligibleFor<tiers::Level1> for CorroboratedSecondary {}

impl EligibleFor<tiers::Level2> for Originator {}
impl EligibleFor<tiers::Level2> for AuthDist {}
impl EligibleFor<tiers::Level2> for CorroboratedSecondary {}
impl EligibleFor<tiers::Level2> for Secondary {}
impl EligibleFor<tiers::Level2> for OsintEst {}

impl<P: Provenance> EligibleFor<tiers::Level3> for P {}

/// Roles allowed on the HA relay (`/api/v1/ha/envelopes`).
pub trait HaRelayEligible: PrimaryRole {}
impl HaRelayEligible for Originator {}
impl HaRelayEligible for AuthDist {}

/// A tier-checked alert. Construction proves the Golden Rule at compile time.
#[derive(Debug, Clone)]
pub struct Alert<P: Provenance, T: Tier> {
    id: String,
    text: String,
    _p: PhantomData<P>,
    _t: PhantomData<T>,
}

impl<P: EligibleFor<T>, T: Tier> Alert<P, T> {
    pub fn new(id: impl Into<String>, text: impl Into<String>) -> Self {
        Self {
            id: id.into(),
            text: text.into(),
            _p: PhantomData,
            _t: PhantomData,
        }
    }
}

impl<P: Provenance, T: Tier> Alert<P, T> {
    pub fn id(&self) -> &str {
        &self.id
    }
    pub fn tier(&self) -> SeverityTier {
        T::TIER
    }
    pub fn provenance(&self) -> ProvenanceAuthority {
        P::AUTHORITY
    }
    /// Rendered text; `AutoStt` is always prefixed with the immutable badge.
    pub fn display_text(&self) -> String {
        if P::AUTHORITY == ProvenanceAuthority::AutoStt {
            format!("{AUTO_STT_BADGE} {}", self.text)
        } else {
            self.text.clone()
        }
    }
    pub fn label(&self) -> String {
        T::TIER.label()
    }
}

/// Verbatim raw payload accepted by the HA relay plane.
#[derive(Debug, Clone)]
pub struct HaRelayEnvelope {
    pub id: String,
    pub provenance: ProvenanceAuthority,
    pub tier: SeverityTier,
    pub raw: String,
}

impl HaRelayEnvelope {
    pub fn from_alert<P: HaRelayEligible, T: Tier>(alert: &Alert<P, T>, raw: &str) -> Self {
        Self {
            id: alert.id.clone(),
            provenance: P::AUTHORITY,
            tier: T::TIER,
            raw: raw.to_string(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn runtime_golden_rule_matrix() {
        use ProvenanceAuthority::*;
        use SeverityTier::*;
        let ok = |p, c, t| authorize(p, c, t).is_ok();
        assert!(ok(Originator, false, Level1));
        assert!(ok(AuthDist, false, Level1));
        assert!(ok(Secondary, true, Level1));
        assert!(!ok(Secondary, false, Level1));
        assert!(ok(Secondary, false, Level2));
        assert!(!ok(OsintEst, false, Level1));
        assert!(!ok(OsintEst, true, Level1));
        assert!(ok(OsintEst, false, Level2));
        assert!(!ok(AutoStt, true, Level1));
        assert!(!ok(AutoStt, true, Level2));
        assert!(ok(AutoStt, true, Level3));
    }

    #[test]
    fn ha_relay_only_primary_roles() {
        for p in ProvenanceAuthority::ALL {
            assert_eq!(
                p.ha_relay_eligible(),
                matches!(
                    p,
                    ProvenanceAuthority::Originator | ProvenanceAuthority::AuthDist
                )
            );
            assert_eq!(ProvenanceAuthority::parse(p.as_str()), Some(p));
        }
    }

    #[test]
    fn corroboration_promotes_secondary() {
        let sec = Alert::<Secondary, tiers::Level2>::new("cf-1", "Cloudflare Radar outage");
        let orig = Alert::<Originator, tiers::Level2>::new("pepco-1", "utility outage");
        let c = CorroboratedSecondary::corroborate(sec, &orig);
        assert_eq!(c.provenance(), ProvenanceAuthority::Secondary);
        let l1 = Alert::<CorroboratedSecondary, tiers::Level1>::new("x", "y");
        assert_eq!(l1.tier(), SeverityTier::Level1);
        let env = HaRelayEnvelope::from_alert(&orig, "<alert/>");
        assert_eq!(env.provenance, ProvenanceAuthority::Originator);
    }

    #[test]
    fn auto_stt_badge_is_immutable() {
        let a = Alert::<AutoStt, tiers::Level3>::new("c1", "ladder 3 on scene");
        assert_eq!(a.display_text(), "[AUTO STT · UNVERIFIED] ladder 3 on scene");
        assert_eq!(ProvenanceAuthority::AutoStt.pill(), AUTO_STT_BADGE);
    }
}
