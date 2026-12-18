//! Minimal geodesy helpers: haversine distance, bounding boxes, point-in-polygon.

/// WGS84 point (degrees).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LatLon {
    pub lat: f64,
    pub lon: f64,
}

impl LatLon {
    pub const fn new(lat: f64, lon: f64) -> Self {
        Self { lat, lon }
    }
}

/// Sample locations used across tests and docs.
pub const NYC_CITY_HALL: LatLon = LatLon::new(40.7128, -74.0060);
pub const DC_CAPITOL: LatLon = LatLon::new(38.8899, -77.0091);

const EARTH_RADIUS_MI: f64 = 3958.8;

/// Great-circle distance in statute miles.
pub fn haversine_miles(a: LatLon, b: LatLon) -> f64 {
    let (la1, la2) = (a.lat.to_radians(), b.lat.to_radians());
    let dlat = la2 - la1;
    let dlon = (b.lon - a.lon).to_radians();
    let h = (dlat / 2.0).sin().powi(2) + la1.cos() * la2.cos() * (dlon / 2.0).sin().powi(2);
    2.0 * EARTH_RADIUS_MI * h.sqrt().asin()
}

pub fn haversine_km(a: LatLon, b: LatLon) -> f64 {
    haversine_miles(a, b) * 1.609_344
}

/// Axis-aligned bounding box.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct BBox {
    pub min_lat: f64,
    pub min_lon: f64,
    pub max_lat: f64,
    pub max_lon: f64,
}

impl BBox {
    pub fn of(points: &[LatLon]) -> Option<Self> {
        let first = points.first()?;
        let mut b = BBox {
            min_lat: first.lat,
            min_lon: first.lon,
            max_lat: first.lat,
            max_lon: first.lon,
        };
        for p in points {
            b.min_lat = b.min_lat.min(p.lat);
            b.max_lat = b.max_lat.max(p.lat);
            b.min_lon = b.min_lon.min(p.lon);
            b.max_lon = b.max_lon.max(p.lon);
        }
        Some(b)
    }

    pub fn intersects(&self, o: &BBox) -> bool {
        self.min_lat <= o.max_lat
            && o.min_lat <= self.max_lat
            && self.min_lon <= o.max_lon
            && o.min_lon <= self.max_lon
    }

    pub fn contains(&self, p: LatLon) -> bool {
        p.lat >= self.min_lat && p.lat <= self.max_lat && p.lon >= self.min_lon && p.lon <= self.max_lon
    }
}

/// Ray-casting point-in-polygon (ring may be open or closed).
pub fn point_in_polygon(p: LatLon, ring: &[LatLon]) -> bool {
    let n = ring.len();
    if n < 3 {
        return false;
    }
    let mut inside = false;
    let mut j = n - 1;
    for i in 0..n {
        let (a, b) = (ring[i], ring[j]);
        if (a.lat > p.lat) != (b.lat > p.lat)
            && p.lon < (b.lon - a.lon) * (p.lat - a.lat) / (b.lat - a.lat) + a.lon
        {
            inside = !inside;
        }
        j = i;
    }
    inside
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn nyc_to_dc_distance() {
        let d = haversine_miles(NYC_CITY_HALL, DC_CAPITOL);
        assert!((200.0..210.0).contains(&d), "{d}");
    }

    #[test]
    fn polygon_contains() {
        let ring = [
            LatLon::new(40.6, -74.1),
            LatLon::new(40.6, -73.9),
            LatLon::new(40.8, -73.9),
            LatLon::new(40.8, -74.1),
        ];
        assert!(point_in_polygon(NYC_CITY_HALL, &ring));
        assert!(!point_in_polygon(DC_CAPITOL, &ring));
        let b = BBox::of(&ring).unwrap();
        assert!(b.contains(NYC_CITY_HALL));
    }
}
