//! Unified three-tier severity taxonomy (`TAX-001`).
//!
//! Numeric levels follow FEMA NIMS descending numbering (`LEVEL 1` highest) and are
//! never rendered without their mandatory explicit action label.

use std::fmt;

/// Severity tier. `Level1` is the most severe.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum SeverityTier {
    Level1,
    Level2,
    Level3,
}

impl SeverityTier {
    pub const ALL: [SeverityTier; 3] = [Self::Level1, Self::Level2, Self::Level3];

    /// Numeric level (1 = highest).
    pub const fn number(self) -> u8 {
        match self {
            Self::Level1 => 1,
            Self::Level2 => 2,
            Self::Level3 => 3,
        }
    }

    /// Mandatory explicit action string.
    pub const fn action(self) -> &'static str {
        match self {
            Self::Level1 => "IMMEDIATE PROTECTIVE ACTION",
            Self::Level2 => "ELEVATED PRECURSOR / SYSTEMIC",
            Self::Level3 => "PASSIVE LIVE MONITORING",
        }
    }

    /// Full label, e.g. `LEVEL 1: IMMEDIATE PROTECTIVE ACTION`. This is the only
    /// rendering offered; there is intentionally no bare-number `Display`.
    pub fn label(self) -> String {
        format!("LEVEL {}: {}", self.number(), self.action())
    }

    /// Machine identifier used in JSON payloads.
    pub const fn as_str(self) -> &'static str {
        match self {
            Self::Level1 => "level_1",
            Self::Level2 => "level_2",
            Self::Level3 => "level_3",
        }
    }

    pub fn parse(s: &str) -> Option<Self> {
        match s {
            "level_1" | "LEVEL 1" | "L1" => Some(Self::Level1),
            "level_2" | "LEVEL 2" | "L2" => Some(Self::Level2),
            "level_3" | "LEVEL 3" | "L3" => Some(Self::Level3),
            _ => None,
        }
    }

    /// True when `self` is strictly more severe than `other`.
    pub const fn is_more_severe_than(self, other: SeverityTier) -> bool {
        self.number() < other.number()
    }
}

impl fmt::Display for SeverityTier {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(f, "LEVEL {}: {}", self.number(), self.action())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn labels_always_carry_action_text() {
        for tier in SeverityTier::ALL {
            let label = tier.label();
            assert!(label.contains(tier.action()));
            assert_eq!(label, tier.to_string());
            assert_eq!(SeverityTier::parse(tier.as_str()), Some(tier));
        }
        assert_eq!(
            SeverityTier::Level1.label(),
            "LEVEL 1: IMMEDIATE PROTECTIVE ACTION"
        );
    }

    #[test]
    fn ordering_is_descending_numbering() {
        assert!(SeverityTier::Level1.is_more_severe_than(SeverityTier::Level2));
        assert!(!SeverityTier::Level3.is_more_severe_than(SeverityTier::Level2));
    }
}
