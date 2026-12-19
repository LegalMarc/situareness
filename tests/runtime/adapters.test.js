import test from "node:test";
import assert from "node:assert/strict";
import {
  collectPartBSource,
  listPartBAdapters,
  parseSourcePayload,
} from "../../extension/lib/adapters.js";
import { partBSources } from "../../extension/lib/registry.js";

const FIXTURES = {
  "SRC-01": { cameras: [{ id: "ac-1", name: "NYC Ridge Cam", image_url: "https://cameras.alertcalifornia.org/1.jpg" }] },
  "SRC-02": '<a href="cam1.jpg">cam1.jpg</a>',
  "SRC-03": { cameras: [{ id: "faa-1", name: "JFK Approach", url: "https://weathercams.faa.gov/1.jpg" }] },
  "SRC-04": { features: [{ id: "hivis-1", properties: { name: "Potomac Gage Cam", image_url: "https://apps.usgs.gov/1.jpg" } }] },
  "SRC-05": "JPEG_BINARY_PLACEHOLDER",
  "SRC-06": { cameras: [{ id: "ny-511-1", name: "FDR Drive", http_status: 404 }] },
  "SRC-07": '<img src="volcano-1.jpg">',
  "SRC-08": { items: [{ id: "ec-1", title: "NY Harbor Cam" }] },
  "SRC-09": '<feed><entry><id>ed-1</id><title>CISA ED 26-01</title><updated>2026-12-19T00:00:00Z</updated></entry></feed>',
  "SRC-10": { vulnerabilities: [{ cve: { id: "CVE-2026-0001", descriptions: [{ lang: "en", value: "Critical RCE" }], metrics: { cvssMetricV31: [{ cvssData: { baseScore: 9.9 } }] }, published: "2026-12-19T00:00:00Z" } }] },
  "SRC-11": { data: [{ cve: "CVE-2026-0001", epss: 0.85, percentile: 0.99, date: "2026-12-19" }] },
  "SRC-12": { status: "yellow" },
  "SRC-13": { events: [{ id: "sh-1", title: "Shadowserver Report" }] },
  "SRC-14": '<rss><channel><item><guid>psirt-1</guid><title>Router OOB Patch</title><pubDate>Sat, 19 Dec 2026 00:00:00 GMT</pubDate></item></channel></rss>',
  "SRC-15": '<feed><entry><id>vu-1</id><title>VU#123456</title><updated>2026-12-19T00:00:00Z</updated></entry></feed>',
  "SRC-16": { result: { annotations: [{ id: "cf-1", description: "NY Outage", drop_pct: 45, startDate: "2026-12-19T00:00:00Z" }] } },
  "SRC-17": { data: [{ id: "ioda-1", entity: { name: "US-NY" }, drop_pct: 35, time: 1797638400 }] },
  "SRC-18": [{ type: "ris_message", id: "ris-1", data: { summary: "BGP withdraw" } }],
  "SRC-19": { events: [{ id: "te-1", title: "ThousandEyes Outage" }] },
  "SRC-20": { archive: [{ id: "aws-1", service_name: "us-east-1", summary: "Increased error rates", date: "1797638400" }] },
  "SRC-21": { incidents: [{ id: "dd-1", title: "Regional ISP Spike" }] },
  "SRC-22": { page: { name: "Stripe", updated_at: "2026-12-19T00:00:00Z" }, status: { indicator: "major", description: "Degraded" } },
  "SRC-23": '<rss><channel><item><guid>halt-1</guid><title>NYSE Rule 7.12 Level 1 Halt</title></item></channel></rss>',
  "SRC-24": '<rss><channel><item><guid>cme-1</guid><title>CME Trading Halt</title></item></channel></rss>',
  "SRC-25": '<div id="serviceStatus">Fedwire Funds Service: Disruption (45 minutes)</div>',
  "SRC-26": { data: [{ data: { CERT: "99999", INSTNAME: "Sample Bank", CITY: "New York", ST: "NY", FAILDATE: "2026-12-19" } }] },
  "SRC-27": { response: { data: [{ id: "eia-1", period: "2026-12-19", value: 120, units: "MMbbl" }] } },
  "SRC-28": { events: [{ id: "vix-1", title: "VIX > 40" }] },
  "SRC-29": '<feed><entry><id>ntas-1</id><title>NTAS Elevated Threat</title></entry></feed>',
  "SRC-30": '<rss><channel><item><guid>ta-1</guid><title>Travel Advisory Level 2</title></item></channel></rss>',
  "SRC-31": '<div class="marsec-level">MARSEC Level 2</div>',
  "SRC-32": { items: [{ id: "notam-1", number: "FDC 6/0001", location: "KJFK", text: "Airspace restriction" }] },
  "SRC-33": '<rss><channel><item><guid>iaea-1</guid><title>IAEA Update</title></item></channel></rss>',
  "SRC-34": { ac: [{ hex: "a12345", flight: "N123AB", squawk: "7700", lat: 40.71, lon: -74.0 }] },
  "SRC-35": [{ MessageType: "PositionReport", MetaData: { MMSI: 366000001 }, Message: { PositionReport: { Latitude: 40.68, Longitude: -74.04 } } }],
  "SRC-36": '<div class="defcon-level">DEFCON 3</div>',
  "SRC-37": [{ condition_id: "pm-1", question: "Tail risk spike", volume: 500000 }],
  "SRC-38": { incidents: [{ id: "pp-1", title: "Vegetation Fire", summary: "Manhattan" }] },
  "SRC-39": [{ incident_id: "cad-1", incident_type: "Vegetation Fire", address: "Washington, DC", latitude: 38.9, longitude: -77.03 }],
  "SRC-40": { items: [{ id: "om-1", title: "FDNY Dispatch Metadata" }] },
  "SRC-41": { alerts: [{ id: "wz-1", title: "Road Flooded", count: 5, distance_miles: 2.1 }] },
  "SRC-42": { results: [{ recall_number: "F-0001-2026", classification: "Class I", product_description: "Sample Food", reason_for_recall: "Listeria" }] },
  "SRC-43": [{ key_plot_id: "dc-ww-1", jurisdiction: "District of Columbia" }],
  "SRC-44": { items: [{ id: "gb-1", title: "Fuel Outage Cluster" }] },
  "SRC-45": { value: [{ Id: "who-1", Title: "PHEIC Notice", PublicationDate: "2026-12-19T00:00:00Z" }] },
  "SRC-46": { features: [{ id: "bw-1", attributes: { ADVISORY: "Boil Water Advisory", STATUS: "Active" } }] },
  "SRC-47": { events: [{ id: "blz-1", title: "Cloud-to-ground strike" }] },
  "SRC-48": "N0CALL>APRS,TCPIP*:!4042.76N/07400.36W_090/005g010t045",
  "SRC-49": [{ id: "sc-1", value: 32, unit: "cpm", latitude: 40.71, longitude: -74.0 }],
  "SRC-50": { data: { id: "emsc-1", properties: { unid: "20261219_0001", mag: 4.1, flynn_region: "New York Area", lat: 40.7, lon: -74.0 } } },
};

test("all 50 Part B sources SRC-01..SRC-50 have supported adapters and normalize fixtures", () => {
  const list = listPartBAdapters();
  assert.equal(list.length, 50);
  assert.ok(list.every((item) => item.supported), "Every SRC-01..SRC-50 parser must be supported");

  for (const source of partBSources()) {
    const events = parseSourcePayload(source.id, FIXTURES[source.id], { nowIso: "2026-12-19T04:52:00.000Z" });
    assert.ok(Array.isArray(events) && events.length >= 1, `${source.id} produced no events`);
    assert.equal(events[0].source_id, source.id);
    assert.equal(events[0].provenance_role, source.provenance_role);
    assert.ok([1, 2, 3].includes(events[0].severity_level));
  }

  // SRC-36 DEFCON osint_estimate is strictly barred from L1 and L2
  const defcon = parseSourcePayload("SRC-36", FIXTURES["SRC-36"]);
  assert.equal(defcon[0].severity_level, 3);
});

test("HTML-scraped parsers quarantine after 2 consecutive canary failures, preserve STALE snapshot, and bar zero-alerts comfort", async () => {
  const okRes = await collectPartBSource("SRC-25", null, {
    fetcher: async () => new Response(FIXTURES["SRC-25"], { status: 200 }),
  });
  assert.equal(okRes.source.status, "ok");
  assert.equal(okRes.source.quarantined, false);

  // 1st canary failure: warn, preserve snapshot
  const fail1 = await collectPartBSource("SRC-25", okRes.source, {
    fetcher: async () => new Response("<html><body>Moved</body></html>", { status: 200 }),
  });
  assert.equal(fail1.source.status, "canary_warn");
  assert.equal(fail1.source.consecutive_canary_failures, 1);
  assert.equal(fail1.source.quarantined, false);
  assert.equal(fail1.events[0].awareness_lifecycle, "stale");

  // 2nd consecutive canary failure: PARSER_BROKEN quarantine
  const fail2 = await collectPartBSource("SRC-25", fail1.source, {
    fetcher: async () => new Response("<html><body>Changed DOM</body></html>", { status: 200 }),
  });
  assert.equal(fail2.source.status, "PARSER_BROKEN");
  assert.equal(fail2.source.consecutive_canary_failures, 2);
  assert.equal(fail2.source.quarantined, true);
  assert.equal(fail2.source.broken_selector, "serviceStatus / Fedwire");
  assert.equal(fail2.source.bar_zero_alerts_comfort, true);
  assert.equal(fail2.source.ha_plane2_eligible, false);
  assert.equal(fail2.events[0].stale, true);

  // Recovery clears quarantine
  const recovered = await collectPartBSource("SRC-25", fail2.source, {
    fetcher: async () => new Response(FIXTURES["SRC-25"], { status: 200 }),
  });
  assert.equal(recovered.source.status, "ok");
  assert.equal(recovered.source.quarantined, false);
  assert.equal(recovered.source.consecutive_canary_failures, 0);
});

test("commercial/partner and API-key-required sources are gated without fetching or reporting 0 alerts", async () => {
  let fetched = false;
  const gatedLicense = await collectPartBSource("SRC-38", null, {
    fetcher: async () => {
      fetched = true;
      return new Response("{}");
    },
  });
  assert.equal(fetched, false);
  assert.equal(gatedLicense.gated, true);
  assert.equal(gatedLicense.gap, "license_required");
  assert.equal(gatedLicense.source.status, "gated");
  assert.equal(gatedLicense.events, null);

  const gatedKey = await collectPartBSource("SRC-16", null, {
    fetcher: async () => {
      fetched = true;
      return new Response("{}");
    },
  });
  assert.equal(fetched, false);
  assert.equal(gatedKey.gated, true);
  assert.equal(gatedKey.gap, "api_key_required");
});
