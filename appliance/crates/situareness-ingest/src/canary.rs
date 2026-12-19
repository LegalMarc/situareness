//! `PARSER_BROKEN` canary quarantine for HTML/schema-scraped sources.
//!
//! Two consecutive parse failures quarantine the source. The last good snapshot is kept
//! and labelled `STALE`; the broken selector is named; a "0 alerts" all-clear is barred and
//! nothing from the source may be forwarded to Plane 2 (Home Assistant).

pub const FAILURES_TO_QUARANTINE: u32 = 2;
pub const PARSER_BROKEN: &str = "PARSER_BROKEN";
pub const STALE: &str = "STALE";

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CanaryState {
    Healthy,
    /// One failure so far (not yet quarantined).
    Degraded { selector: String },
    ParserBroken { selector: String, since_ms: u64 },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CanaryError {
    /// Source is quarantined; "0 alerts" would be false comfort.
    ZeroAlertsBarred { selector: String },
    Plane2Barred { selector: String },
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum CanaryView<'a, T> {
    Live(&'a T),
    Stale { snapshot: Option<&'a T>, snapshot_ms: Option<u64>, failed_selector: &'a str, label: &'static str },
}

#[derive(Debug, Clone)]
pub struct CanaryTracker<T> {
    pub source_id: String,
    state: CanaryState,
    consecutive_failures: u32,
    snapshot: Option<(u64, T)>,
}

impl<T> CanaryTracker<T> {
    pub fn new(source_id: impl Into<String>) -> Self {
        Self { source_id: source_id.into(), state: CanaryState::Healthy, consecutive_failures: 0, snapshot: None }
    }

    pub fn state(&self) -> &CanaryState {
        &self.state
    }
    pub fn consecutive_failures(&self) -> u32 {
        self.consecutive_failures
    }
    pub fn is_quarantined(&self) -> bool {
        matches!(self.state, CanaryState::ParserBroken { .. })
    }

    /// A successful parse: store snapshot and clear any failure state.
    pub fn record_success(&mut self, now_ms: u64, snapshot: T) {
        self.snapshot = Some((now_ms, snapshot));
        self.consecutive_failures = 0;
        self.state = CanaryState::Healthy;
    }

    /// A parse failure naming the selector/field that broke. Returns the new state.
    pub fn record_failure(&mut self, now_ms: u64, failed_selector: &str) -> &CanaryState {
        self.consecutive_failures += 1;
        let already = match &self.state {
            CanaryState::ParserBroken { since_ms, .. } => Some(*since_ms),
            _ => None,
        };
        self.state = if self.consecutive_failures >= FAILURES_TO_QUARANTINE {
            CanaryState::ParserBroken { selector: failed_selector.to_string(), since_ms: already.unwrap_or(now_ms) }
        } else {
            CanaryState::Degraded { selector: failed_selector.to_string() }
        };
        &self.state
    }

    /// What may be shown. While quarantined the preserved snapshot is `STALE`.
    pub fn view(&self) -> CanaryView<'_, T> {
        match (&self.state, &self.snapshot) {
            (CanaryState::ParserBroken { selector, .. }, snap) => CanaryView::Stale {
                snapshot: snap.as_ref().map(|s| &s.1),
                snapshot_ms: snap.as_ref().map(|s| s.0),
                failed_selector: selector,
                label: STALE,
            },
            (_, Some((_, s))) => CanaryView::Live(s),
            (_, None) => CanaryView::Stale { snapshot: None, snapshot_ms: None, failed_selector: "", label: STALE },
        }
    }

    /// Whether the UI may say "0 alerts" for this source.
    pub fn zero_alerts_allowed(&self) -> Result<(), CanaryError> {
        match &self.state {
            CanaryState::ParserBroken { selector, .. } => Err(CanaryError::ZeroAlertsBarred { selector: selector.clone() }),
            _ if self.snapshot.is_none() => Err(CanaryError::ZeroAlertsBarred { selector: String::new() }),
            _ => Ok(()),
        }
    }

    /// Whether data from this source may be forwarded to Plane 2 (HA).
    pub fn plane2_forwarding_allowed(&self) -> Result<(), CanaryError> {
        match &self.state {
            CanaryState::ParserBroken { selector, .. } => Err(CanaryError::Plane2Barred { selector: selector.clone() }),
            _ => Ok(()),
        }
    }

    /// Loud operator banner when quarantined.
    pub fn banner(&self) -> Option<String> {
        match &self.state {
            CanaryState::ParserBroken { selector, .. } => {
                Some(format!("{PARSER_BROKEN}: {} selector `{selector}` failed; showing {STALE} data", self.source_id))
            }
            _ => None,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn two_consecutive_failures_quarantine() {
        let mut c = CanaryTracker::new("SRC-XX");
        c.record_success(100, vec!["alert-a".to_string()]);
        assert!(c.zero_alerts_allowed().is_ok());
        c.record_failure(200, "div.alerts > li");
        assert!(matches!(c.state(), CanaryState::Degraded { .. }));
        assert!(c.plane2_forwarding_allowed().is_ok());
        c.record_failure(300, "div.alerts > li");
        assert_eq!(c.state(), &CanaryState::ParserBroken { selector: "div.alerts > li".into(), since_ms: 300 });
        match c.view() {
            CanaryView::Stale { snapshot, snapshot_ms, failed_selector, label } => {
                assert_eq!(snapshot.unwrap(), &vec!["alert-a".to_string()]);
                assert_eq!(snapshot_ms, Some(100));
                assert_eq!(failed_selector, "div.alerts > li");
                assert_eq!(label, "STALE");
            }
            _ => panic!("expected stale"),
        }
        assert!(matches!(c.zero_alerts_allowed(), Err(CanaryError::ZeroAlertsBarred { .. })));
        assert!(matches!(c.plane2_forwarding_allowed(), Err(CanaryError::Plane2Barred { .. })));
        assert!(c.banner().unwrap().contains("PARSER_BROKEN"));
        // since_ms is sticky across further failures
        c.record_failure(400, "x");
        assert_eq!(c.state(), &CanaryState::ParserBroken { selector: "x".into(), since_ms: 300 });
    }

    #[test]
    fn non_consecutive_failures_do_not_quarantine_and_recovery_clears() {
        let mut c = CanaryTracker::new("SRC-XX");
        c.record_success(1, 1u32);
        c.record_failure(2, "a");
        c.record_success(3, 2u32);
        c.record_failure(4, "a");
        assert!(!c.is_quarantined());
        c.record_failure(5, "a");
        assert!(c.is_quarantined());
        c.record_success(6, 3u32);
        assert!(!c.is_quarantined());
        assert_eq!(c.view(), CanaryView::Live(&3));
        assert!(c.banner().is_none());
    }

    #[test]
    fn no_snapshot_never_claims_zero_alerts() {
        let c: CanaryTracker<u8> = CanaryTracker::new("SRC-XX");
        assert!(c.zero_alerts_allowed().is_err());
    }
}
