# Observational freshness measurement report

Sample window: `2026-12-10T22:45:02.177Z` to `2026-12-10T22:45:03.073Z` (1 bounded anonymous read-only poll per bundled source via `node tools/measure-freshness.mjs`).

## Observed source measurements

| Source ID | State summary | Collection duration | HTTP status | HTTP `Age` (s) | HTTP `Cache-Control` | Items | Issuance / timing note |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `nws` | Healthy | 480 ms | 200 | n/a | `public, max-age=5, s-maxage=5` | 1 | Measured from CAP sent to first_seen_at when present and non-skewed |
| `usgs` | Healthy | 131 ms | 200 | 51 | `public, max-age=60` | 10 | Unknown (scientific origin/update timestamps preserved; never substituted for issuance time) |
| `bbc_world` | Healthy | 229 ms | 200 | n/a | `public, max-age=4` | 36 | Secondary RSS pubDate; not an official warning issuance benchmark |
| `bbc_us_canada` | Healthy | 47 ms | 200 | n/a | `public, max-age=1` | 24 | Secondary RSS pubDate; not an official warning issuance benchmark |

## Methodology and limitations

- This report records empirical transport and HTTP cache observations for a single read-only sample window and makes **no claim** of earliest-source superiority across hazards.
- For NWS alerts, `issuance_to_first_seen_ms` is computed only when `issued_at` (`properties.sent`) is valid and does not indicate future clock skew.
- For USGS earthquakes, `event_origin_at` and `source_updated_at` are stored separately; `issued_at` remains `null` and `timestamp_flags.issuance_delay_unknown` remains `true` because earthquake occurrence time is not publication delay.
- `HTTP Date` clock-skew detection compares the response `Date` header against the local collection clock (flagging differences over 60 seconds).
