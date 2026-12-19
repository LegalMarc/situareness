//! Privacy-preserving statutory camera selection and poll cadence (`APP-004`).

use situareness_core::geo::{haversine_miles, point_in_polygon, LatLon};
use situareness_core::SeverityTier;
use situareness_store::camera_ring::validate_camera_url;

pub const RADIUS_MILES: f64 = 25.0;
pub const MIN_NEAREST: usize = 5;
pub const MAX_NEAREST: usize = 10;

#[derive(Debug, Clone, PartialEq)]
pub struct Camera {
    pub id: String,
    pub source: String,
    pub location: LatLon,
    pub snapshot_url: String,
}

/// NWS warning polygon (exterior ring).
#[derive(Debug, Clone, PartialEq)]
pub struct WarningPolygon {
    pub id: String,
    pub ring: Vec<LatLon>,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Selected {
    pub camera: Camera,
    pub distance_miles: f64,
    /// Id of the first NWS warning polygon containing this camera, if any.
    pub warning_id: Option<String>,
}

#[derive(Debug, Clone, PartialEq, Default)]
pub struct Selection {
    pub cameras: Vec<Selected>,
    /// Cameras dropped because their URL failed validation (residential/unsafe).
    pub rejected: Vec<String>,
    /// True when fewer than [`MIN_NEAREST`] eligible cameras were found.
    pub shortfall: bool,
}

/// Select the nearest [`MAX_NEAREST`] valid cameras within 25 mi of `origin`, plus any valid
/// camera within 25 mi that falls inside an NWS warning polygon. Sorted by distance.
pub fn select_cameras(origin: LatLon, cameras: &[Camera], warnings: &[WarningPolygon]) -> Selection {
    let mut sel = Selection::default();
    let mut eligible = Vec::new();
    for c in cameras {
        if validate_camera_url(&c.snapshot_url).is_err() {
            sel.rejected.push(c.id.clone());
            continue;
        }
        let d = haversine_miles(origin, c.location);
        if d <= RADIUS_MILES {
            let w = warnings.iter().find(|w| point_in_polygon(c.location, &w.ring)).map(|w| w.id.clone());
            eligible.push(Selected { camera: c.clone(), distance_miles: d, warning_id: w });
        }
    }
    eligible.sort_by(|a, b| a.distance_miles.total_cmp(&b.distance_miles).then_with(|| a.camera.id.cmp(&b.camera.id)));
    sel.shortfall = eligible.len() < MIN_NEAREST;
    for (i, s) in eligible.into_iter().enumerate() {
        if i < MAX_NEAREST || s.warning_id.is_some() {
            sel.cameras.push(s);
        }
    }
    sel
}

/// Inclusive poll-interval range in seconds for a severity tier.
pub fn cadence_range_secs(tier: SeverityTier) -> (u64, u64) {
    match tier {
        SeverityTier::Level1 | SeverityTier::Level2 => (10, 15),
        SeverityTier::Level3 => (60, 180),
    }
}

/// Deterministic interval in ms chosen within the tier's range using `seed`.
pub fn interval_ms(tier: SeverityTier, seed: u64) -> u64 {
    let (lo, hi) = cadence_range_secs(tier);
    let span = (hi - lo) * 1000 + 1;
    let mut x = seed ^ 0x9E37_79B9_7F4A_7C15;
    x ^= x << 13;
    x ^= x >> 7;
    x ^= x << 17;
    lo * 1000 + x % span
}

/// Per-camera cadence scheduler.
#[derive(Debug, Default)]
pub struct CadenceScheduler {
    /// camera id -> (last polled ms, next due ms)
    state: std::collections::HashMap<String, (u64, u64)>,
}

impl CadenceScheduler {
    pub fn new() -> Self {
        Self::default()
    }

    /// Cameras due at `now_ms` for `tier`; marks them polled and schedules the next poll.
    /// If the tier escalates (L1/L2), a pending L3 schedule is pulled in to the fast cadence.
    pub fn due(&mut self, now_ms: u64, tier: SeverityTier, camera_ids: &[String]) -> Vec<String> {
        let (lo, hi) = cadence_range_secs(tier);
        let mut out = Vec::new();
        for (i, id) in camera_ids.iter().enumerate() {
            let due = match self.state.get(id) {
                None => 0,
                Some(&(last, next)) if tier != SeverityTier::Level3 => next.min(last + hi * 1000),
                Some(&(_, next)) => next,
            };
            let _ = lo;
            if now_ms >= due {
                out.push(id.clone());
                let seed = now_ms.wrapping_add(i as u64).wrapping_mul(31).wrapping_add(id.len() as u64);
                self.state.insert(id.clone(), (now_ms, now_ms + interval_ms(tier, seed)));
            }
        }
        out
    }

    pub fn forget(&mut self, id: &str) {
        self.state.remove(id);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use situareness_core::geo::NYC_CITY_HALL;

    fn cam(id: &str, lat: f64, lon: f64, url: &str) -> Camera {
        Camera { id: id.into(), source: "DOT".into(), location: LatLon::new(lat, lon), snapshot_url: url.into() }
    }
    const OK: &str = "https://webcams.nyctmc.org/api/cameras/nyc-1/image";

    #[test]
    fn nearest_ten_within_25mi_and_rejects_unsafe() {
        let mut cs: Vec<Camera> = (0..15).map(|i| cam(&format!("c{i:02}"), 40.7128 + 0.005 * i as f64, -74.006, OK)).collect();
        cs.push(cam("res", 40.7129, -74.0061, "http://192.168.1.20/snap.jpg"));
        cs.push(cam("rtsp", 40.7129, -74.0061, "rtsp://cam.example.gov/x"));
        cs.push(cam("far-dc", 38.8899, -77.0091, OK));
        let s = select_cameras(NYC_CITY_HALL, &cs, &[]);
        assert_eq!(s.cameras.len(), 10);
        assert_eq!(s.cameras[0].camera.id, "c00");
        assert!(s.cameras.windows(2).all(|w| w[0].distance_miles <= w[1].distance_miles));
        assert_eq!(s.rejected, vec!["res".to_string(), "rtsp".to_string()]);
        assert!(!s.shortfall);
        assert!(s.cameras.iter().all(|c| c.camera.id != "far-dc"));
    }

    #[test]
    fn warning_polygon_adds_beyond_cap_and_shortfall() {
        let cs: Vec<Camera> = (0..12).map(|i| cam(&format!("c{i:02}"), 40.7128 + 0.01 * i as f64, -74.006, OK)).collect();
        let far = cs[11].location;
        let poly = WarningPolygon {
            id: "NWS-TEST-1".into(),
            ring: vec![
                LatLon::new(far.lat - 0.001, far.lon - 0.001),
                LatLon::new(far.lat - 0.001, far.lon + 0.001),
                LatLon::new(far.lat + 0.001, far.lon + 0.001),
                LatLon::new(far.lat + 0.001, far.lon - 0.001),
            ],
        };
        let s = select_cameras(NYC_CITY_HALL, &cs, &[poly]);
        assert_eq!(s.cameras.len(), 11);
        assert_eq!(s.cameras.last().unwrap().warning_id.as_deref(), Some("NWS-TEST-1"));
        let few = select_cameras(NYC_CITY_HALL, &cs[..3], &[]);
        assert!(few.shortfall);
    }

    #[test]
    fn cadence_ranges() {
        assert_eq!(cadence_range_secs(SeverityTier::Level3), (60, 180));
        assert_eq!(cadence_range_secs(SeverityTier::Level1), (10, 15));
        assert_eq!(cadence_range_secs(SeverityTier::Level2), (10, 15));
        for seed in 0..500 {
            let l3 = interval_ms(SeverityTier::Level3, seed);
            assert!((60_000..=180_000).contains(&l3));
            let l1 = interval_ms(SeverityTier::Level1, seed);
            assert!((10_000..=15_000).contains(&l1));
        }
    }

    #[test]
    fn scheduler_respects_interval() {
        let mut s = CadenceScheduler::new();
        let ids = vec!["a".to_string(), "b".to_string()];
        assert_eq!(s.due(1_000_000, SeverityTier::Level3, &ids).len(), 2);
        assert!(s.due(1_030_000, SeverityTier::Level3, &ids).is_empty());
        assert_eq!(s.due(1_000_000 + 180_001, SeverityTier::Level3, &ids).len(), 2);
        // escalation to L1 pulls polling in to <= 15 s.
        assert_eq!(s.due(1_180_001 + 15_001, SeverityTier::Level1, &ids).len(), 2);
    }
}
