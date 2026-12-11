# Primary-source evidence

Checked November 16, 2026. These observations identify candidate issuing authorities and delivery routes. They do not establish a global latency ranking or future availability. An official page describing a channel is different from an anonymous fetch, a real installed-adapter test, and a successful household delivery.

## Weather warnings and faster transports

NWS recommends its API for CAP access. The current baseline consumes direct active alerts rather than a news republisher. API publication, caching, polling and network execution add delay. The separate NWWS Open Interface is an official Internet XMPP product stream requiring NWS-issued credentials and a suitable client. Evaluate its availability and observed timing before selecting it as an additional transport. No account has been enrolled here. [NWS CAP guidance](https://vlab.noaa.gov/web/nws-common-alerting-protocol), [API documentation](https://www.weather.gov/documentation/services-web-api), [NWWS description](https://www.weather.gov/nwws/Description), [NWWS requirements](https://www.weather.gov/nwws/SystemReq).

Public sample county codes were checked against the Census reference and NWS county-zone names. NYC includes Bronx, Kings, New York, Queens and Richmond counties: 36005, 36047, 36061, 36081 and 36085. DC uses 11001. These are regional awareness identifiers, not proof of household exposure. [Census county-code reference](https://www2.census.gov/geo/docs/reference/codes2020/national_county2020.txt), [NWS New York county-zone endpoint](https://api.weather.gov/zones/county/NYC061), [NWS DC county-zone endpoint](https://api.weather.gov/zones/county/DCC001).

## Earthquakes

USGS documents minute updates for its real-time GeoJSON summary feeds. The baseline selects the past-hour feed, avoiding a dependency on a later significance label. Event occurrence, later scientific revision and feed publication are distinct times. This feed is not ShakeAlert early warning. [GeoJSON formats and cadence](https://earthquake.usgs.gov/earthquakes/feed/v1.0/geojson.php), [past-hour JSON](https://earthquake.usgs.gov/earthquakes/feed/v1.0/summary/all_hour.geojson), [USGS information timing](https://www.usgs.gov/faqs/how-quickly-earthquake-information-posted-usgs-website-and-sent-out-earthquake-notification), [ShakeAlert](https://earthquake.usgs.gov/data/shakealert/).

## NYC and DC local authority channels

Notify NYC is the city's official emergency-information channel. Its [Official FAQ](https://a858-nycnotify.nyc.gov/Home/FAQ) links to an official Everbridge-hosted CAP RSS feed at `https://feeds.everbridge.net/feeds/453003085617722/rss/rss.xml`, which returned HTTP 200 valid XML (`<rss version="2.0"><channel><title>Notify NYC CAP RSS Feed</title>...`) on December 10, 2026. Wait for opt-in permission before enabling; routine transit, street-closure, or exercise notices remain in awareness context and never trigger household sound. [Official FAQ](https://a858-nycnotify.nyc.gov/Home/FAQ), [current public notifications](https://a858-nycnotify.nyc.gov/notifynyc/).

AlertDC's official page describes email, SMS and Everbridge app subscriptions and links to a public recent-alerts HTML page. Re-verified on December 10, 2026: no anonymous machine-readable AlertDC alert API or RSS feed was exposed (`dc.gov/rss` only indexes general agency news feeds), so AlertDC remains `manual_only` / `proposed`. [Official AlertDC guidance](https://hsema.dc.gov/page/alertdc-stay-informed-stay-safe), [recent alerts](https://hsema.dc.gov/alerts).

## National all-hazards coverage

FEMA's public archive explicitly has a 24-hour delay. It is useful for replay fixtures and historical evaluation, and is strictly rejected (`isArchivedIpawsUrl`) from live source configuration so it is never used as a live detector. Live IPAWS All-Hazards Information Feed access has an agreement/application path; do not assume an ordinary anonymous public API or an approved individual account. Verify current eligibility and alternatives directly with FEMA before implementing it. [FEMA archive metadata](https://gis.fema.gov/arcgis/rest/services/FEMA/IPAWS_Archive/FeatureServer), [FEMA feed access fact sheet](https://content.govdelivery.com/attachments/USDHSFEMA/2020/09/24/file_attachments/1554592/IPAWS%20All%20Hazards%20Information%20Feed.pdf), [2026 IPAWS interface guide](https://content.govdelivery.com/attachments/USDHSFEMA/2026/08/17/file_attachments/3748713/IPAWS-OPEN-v4-07-00_InterfaceDesignGuide_Final.pdf).

## Preparation and national-impact candidates

Verified opt-in public channels re-checked December 10, 2026 (HTTP 200 read-only fixtures captured in `tests/fixtures/sources/`):
- **NHC Atlantic RSS**: `https://www.nhc.noaa.gov/index-at.xml` (separates tropical advisories/watches/warnings from off-season informational notices). [NHC RSS documentation](https://www.nhc.noaa.gov/aboutrss.shtml), [NHC product descriptions](https://www.nhc.noaa.gov/aboutnhcprod.shtml).
- **SPC Watches RSS**: `https://www.spc.noaa.gov/products/spcwwrss.xml` (tornado/severe thunderstorm watches and empty-watch notices; preparation awareness only).
- **NWS Tsunami Warning Center Atom**: `https://www.tsunami.gov/events/xml/PAAQAtom.xml` (separates informational `Information` statements from Tsunami Warnings/Advisories/Watches).
- **NOAA SWPC Alerts JSON**: `https://services.swpc.noaa.gov/products/alerts.json` (routine space-weather summaries/alerts separated from `WARNING` / severe `G4`–`G5` events; terrestrial household consequence rules remain uncommissioned). [SWPC alerts documentation](https://www.spaceweather.gov/products/alerts-watches-and-warnings).

## How to maintain this evidence

For a new location or source, use the [companion skill](../../skills/situareness-sources/SKILL.md) and record official endorsement, jurisdiction, access status, endpoint format, validation time and unknowns. Recheck links and formats, and validate the local catalog before applying supported runtime configuration changes. Do not transform a source-discovery result into an alarm rule.
