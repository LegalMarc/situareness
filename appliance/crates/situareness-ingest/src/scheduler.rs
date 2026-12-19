//! Part B source poller metadata and jittered poll scheduling.

use situareness_core::geo::{LatLon, DC_CAPITOL, NYC_CITY_HALL};
use situareness_core::SeverityTier;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SourceKind {
    Json,
    Xml,
    Rss,
    Html,
}

#[derive(Debug, Clone, PartialEq)]
pub struct SourceSpec {
    pub id: &'static str,
    pub name: &'static str,
    pub provenance_role: &'static str,
    pub tier: SeverityTier,
    pub kind: SourceKind,
    pub base_interval_secs: u64,
    /// Symmetric jitter as a percentage of the base interval.
    pub jitter_pct: u8,
    /// Requires a `PARSER_BROKEN` canary (HTML / schema-scraped).
    pub canary: bool,
    /// Needs a commercial/partner agreement; disabled until licensed.
    pub license_required: bool,
    pub top10: bool,
}

impl SourceSpec {
    pub fn enabled_by_default(&self) -> bool {
        !self.license_required
    }
}

const fn s(
    id: &'static str,
    name: &'static str,
    role: &'static str,
    tier: SeverityTier,
    kind: SourceKind,
    base: u64,
    license: bool,
) -> SourceSpec {
    SourceSpec {
        id,
        name,
        provenance_role: role,
        tier,
        kind,
        base_interval_secs: base,
        jitter_pct: 20,
        canary: matches!(kind, SourceKind::Html),
        license_required: license,
        top10: true,
    }
}

use SeverityTier::{Level2 as L2, Level3 as L3};
use SourceKind::{Json, Rss, Xml};

/// Top-10 quick-win MVP sources (plus licence-gated `SRC-38`, disabled by default).
pub fn top10_sources() -> Vec<SourceSpec> {
    vec![
        s("SRC-01", "ALERTCalifornia / ALERTWildfire", "originator", L2, Json, 120, false),
        s("SRC-04", "USGS HIVIS", "originator", L3, Json, 900, false),
        s("SRC-06", "State DOT 511 Cameras", "originator", L3, Json, 180, false),
        s("SRC-09", "CISA Emergency Directives & BODs", "originator", L2, Xml, 900, false),
        s("SRC-14", "Vendor PSIRTs", "originator", L2, Rss, 1200, false),
        s("SRC-16", "Cloudflare Radar", "secondary_aggregator", L2, Json, 180, false),
        s("SRC-20", "Hyperscaler Status", "originator", L2, Json, 90, false),
        s("SRC-23", "Trading Halts", "originator", L2, Rss, 120, false),
        s("SRC-29", "DHS NTAS Advisories", "originator", L2, Xml, 600, false),
        s("SRC-34", "ADS-B Emergency Squawks", "secondary_aggregator", L3, Json, 60, false),
        s("SRC-38", "PulsePoint Public Agency CAD", "authorized_distributor", L2, Json, 120, true),
    ]
}

#[derive(Debug, Clone, PartialEq)]
pub struct RegionDefault {
    pub name: &'static str,
    pub center: LatLon,
    pub radius_miles: f64,
}

/// NYC and DC default regions (25-mile radius).
pub fn default_regions() -> Vec<RegionDefault> {
    vec![
        RegionDefault { name: "New York City", center: NYC_CITY_HALL, radius_miles: 25.0 },
        RegionDefault { name: "Washington, DC", center: DC_CAPITOL, radius_miles: 25.0 },
    ]
}

/// Deterministic jitter: returns interval in ms within `base ± jitter_pct%`.
pub fn jittered_interval_ms(base_secs: u64, jitter_pct: u8, seed: u64) -> u64 {
    let base = base_secs * 1000;
    let spread = base * jitter_pct.min(100) as u64 / 100;
    let mut x = seed.wrapping_add(0x9E37_79B9_7F4A_7C15);
    x = (x ^ (x >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    x = (x ^ (x >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    x ^= x >> 31;
    base - spread + x % (2 * spread + 1)
}

const MAX_BACKOFF_SHIFT: u32 = 5;

#[derive(Debug, Clone)]
struct State {
    next_due_ms: u64,
    failures: u32,
    polls: u64,
}

/// Jittered poll scheduler with exponential backoff on failures.
#[derive(Debug)]
pub struct PollScheduler {
    specs: Vec<SourceSpec>,
    state: Vec<State>,
    seed: u64,
}

impl PollScheduler {
    /// Enabled sources only; first polls are spread by jitter from `start_ms`.
    pub fn new(specs: Vec<SourceSpec>, start_ms: u64, seed: u64) -> Self {
        let specs: Vec<_> = specs.into_iter().filter(|s| s.enabled_by_default()).collect();
        let state = specs
            .iter()
            .enumerate()
            .map(|(i, sp)| State {
                // stagger first poll within one jitter window to avoid a thundering herd
                next_due_ms: start_ms + jittered_interval_ms(sp.base_interval_secs, 100, seed ^ i as u64) / 4,
                failures: 0,
                polls: 0,
            })
            .collect();
        Self { specs, state, seed }
    }

    pub fn specs(&self) -> &[SourceSpec] {
        &self.specs
    }

    /// Source ids due at `now_ms`.
    pub fn due(&self, now_ms: u64) -> Vec<&'static str> {
        self.specs.iter().zip(&self.state).filter(|(_, st)| now_ms >= st.next_due_ms).map(|(sp, _)| sp.id).collect()
    }

    /// Record a poll outcome and schedule the next one.
    pub fn complete(&mut self, id: &str, now_ms: u64, ok: bool) -> Option<u64> {
        let i = self.specs.iter().position(|s| s.id == id)?;
        let (sp, st) = (&self.specs[i], &mut self.state[i]);
        st.polls += 1;
        st.failures = if ok { 0 } else { st.failures + 1 };
        let mut iv = jittered_interval_ms(sp.base_interval_secs, sp.jitter_pct, self.seed ^ (i as u64) << 32 ^ st.polls);
        if st.failures > 0 {
            iv = iv.saturating_mul(1u64 << st.failures.min(MAX_BACKOFF_SHIFT));
        }
        st.next_due_ms = now_ms + iv;
        Some(st.next_due_ms)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn top10_metadata() {
        let all = top10_sources();
        assert_eq!(all.iter().filter(|s| s.enabled_by_default()).count(), 10);
        assert!(!all.iter().find(|s| s.id == "SRC-38").unwrap().enabled_by_default());
        assert!(all.iter().all(|s| s.base_interval_secs >= 60));
        let r = default_regions();
        assert_eq!(r.len(), 2);
        assert!(r.iter().all(|x| x.radius_miles == 25.0));
    }

    #[test]
    fn jitter_bounds() {
        for seed in 0..1000 {
            let v = jittered_interval_ms(100, 20, seed);
            assert!((80_000..=120_000).contains(&v), "{v}");
        }
        assert_eq!(jittered_interval_ms(100, 0, 7), 100_000);
        let distinct: std::collections::HashSet<_> = (0..50).map(|s| jittered_interval_ms(100, 20, s)).collect();
        assert!(distinct.len() > 25);
    }

    #[test]
    fn scheduler_flow_and_backoff() {
        let mut p = PollScheduler::new(top10_sources(), 0, 42);
        assert_eq!(p.specs().len(), 10);
        assert!(p.due(0).len() < 10);
        let all = p.due(10_000_000);
        assert_eq!(all.len(), 10);
        let ok = p.complete("SRC-20", 1_000, true).unwrap();
        assert!((1_000 + 72_000..=1_000 + 108_000).contains(&ok));
        let bad = p.complete("SRC-20", 1_000, false).unwrap();
        assert!(bad >= 1_000 + 2 * 72_000);
        assert!(p.complete("SRC-38", 0, true).is_none());
        assert!(!p.due(1_000).contains(&"SRC-20"));
    }
}
