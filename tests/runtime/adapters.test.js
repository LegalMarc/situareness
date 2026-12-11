import test from "node:test";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { validateConfig } from "../../extension/lib/config.js";
import { collectSource, markExpired, retainEvents } from "../../extension/lib/collector.js";
import {
  normalizeOfficialFeed,
  normalizeSwpc,
} from "../../extension/lib/normalize.js";
import { isBundledOriginUrl } from "../../extension/lib/permissions.js";
import {
  BUNDLED_REGISTRY_DEFAULTS,
  isArchivedIpawsUrl,
  PUBLIC_LOCALITIES,
  validateRegistryEntry,
} from "../../extension/lib/registry.js";
import { isSignificantAlert } from "../../extension/ui/helpers.mjs";

const fixturesDir = new URL("../fixtures/sources/", import.meta.url);
const readFixture = (name) => readFile(new URL(name, fixturesDir), "utf8");

function parseRssItemsTest(xml) {
  const isFeed = /<feed\b/i.test(xml);
  const tag = (block, name) => {
    const m = block.match(new RegExp(`<${name}[^>]*>([\\s\\S]*?)<\\/${name}>`, "i"));
    return m ? m[1].replace(/<!\[CDATA\[([\s\\S]*?)\]\]>/g, "$1").replace(/<[^>]+>/g, " ").trim() : null;
  };
  if (isFeed) {
    const feedTitle = tag(xml, "title");
    const items = [...xml.matchAll(/<entry\b[\s\S]*?<\/entry>/gi)].map(([block]) => {
      const linkMatch = block.match(/<link[^>]*rel=["']alternate["'][^>]*href=["']([^"']+)["']|<link[^>]*href=["']([^"']+)["']/i);
      const lat = tag(block, "geo:lat");
      const lon = tag(block, "geo:long");
      return {
        id: tag(block, "id"),
        url: linkMatch?.[1] || linkMatch?.[2] || null,
        title: tag(block, "title"),
        summary: tag(block, "summary"),
        published_at: tag(block, "published") || tag(block, "updated"),
        updated_at: tag(block, "updated"),
        feed_title: feedTitle,
        geometry:
          lat && lon
            ? { type: "Point", coordinates: [Number(lon), Number(lat)] }
            : null,
      };
    });
    return { items, items_available: items.length };
  }
  const feedTitle = tag(xml, "title");
  const items = [...xml.matchAll(/<item\b[\s\S]*?<\/item>/gi)].map(([block]) => ({
    id: tag(block, "guid") || tag(block, "link"),
    url: tag(block, "link"),
    title: tag(block, "title"),
    summary: tag(block, "description"),
    published_at: tag(block, "pubDate"),
    updated_at: null,
    feed_title: feedTitle,
    geometry: null,
  }));
  return { items, items_available: items.length };
}

const byId = (id) => BUNDLED_REGISTRY_DEFAULTS.entries.find((e) => e.id === id);

test("S4/S5: SWPC alerts parse UTC timestamps, suppress routine/exercise alerts, and elevate G4+ warnings", async () => {
  const swpcJson = JSON.parse(await readFixture("swpc-alerts.json"));
  const now = "2026-12-10T23:20:00.000Z";
  const src = {
    id: "noaa_swpc_alerts",
    name: "NOAA space weather alerts",
    kind: "swpc",
    url: "https://services.swpc.noaa.gov/products/alerts.json",
  };
  const liveEvents = normalizeSwpc(src, swpcJson, now);
  assert.ok(liveEvents.length >= 1);
  assert.equal(liveEvents[0].category, "space_weather");
  assert.equal(liveEvents[0].official, true);
  assert.equal(isSignificantAlert(liveEvents[0]), false);

  const synthetic = normalizeSwpc(
    src,
    [
      {
        product_id: "WATA",
        issue_datetime: "2026-12-10 23:15:00.000",
        message:
          "Space Weather Message Code: WARK08\nSerial Number: 900\nWARNING: Geomagnetic K-index of 8 (G4 Severe)\n",
      },
      {
        product_id: "WATA",
        issue_datetime: "2026-12-10 23:16:00.000",
        message:
          "Space Weather Message Code: WARK08\nSerial Number: 901\nTEST EXERCISE WARNING: Geomagnetic G5\n",
      },
    ],
    now,
  );
  assert.equal(synthetic[0].severity, "G4");
  assert.equal(synthetic[0].product_class, "warning");
  assert.equal(isSignificantAlert(synthetic[0]), true);
  assert.equal(synthetic[1].status, "exercise");
  assert.equal(isSignificantAlert(synthetic[1]), false);
});

test("S4/S5: NHC, SPC, Tsunami Atom, and Notify NYC adapters distinguish routine, exercise, expired, and active warnings", async () => {
  const now = "2026-12-10T23:20:00.000Z";
  const locations = [
    PUBLIC_LOCALITIES.nyc_sample,
    PUBLIC_LOCALITIES.chicago_sample,
  ];

  // NHC off-season informational notice stays out of Alerts & significant
  const nhcParsed = parseRssItemsTest(await readFixture("nhc-atlantic.xml"));
  const [nhcInfo] = normalizeOfficialFeed(
    { id: "nhc_atlantic", name: "NHC", kind: "nhc" },
    nhcParsed.items,
    now,
    locations,
  );
  assert.equal(nhcInfo.product_class, "routine");
  assert.equal(isSignificantAlert(nhcInfo), false);

  // SPC "No watches are valid" stays routine; active Tornado Watch elevates
  const spcParsed = parseRssItemsTest(await readFixture("spc-watches.xml"));
  const [spcNone] = normalizeOfficialFeed(
    { id: "spc_watches", name: "SPC", kind: "spc" },
    spcParsed.items,
    now,
    locations,
  );
  assert.equal(spcNone.product_class, "routine");
  assert.equal(isSignificantAlert(spcNone), false);

  const [spcWatch] = normalizeOfficialFeed(
    { id: "spc_watches", name: "SPC", kind: "spc" },
    [
      {
        id: "https://www.spc.noaa.gov/products/watch/ww0100.html",
        title: "Tornado Watch 100",
        summary: "Particular danger situation Tornado Watch",
        published_at: "2026-12-10T23:00:00Z",
      },
    ],
    now,
    locations,
  );
  assert.equal(spcWatch.product_class, "watch");
  assert.equal(isSignificantAlert(spcWatch), true);

  // Tsunami Atom fixture preserves geo coords and treats Information statement as non-warning
  const tsuParsed = parseRssItemsTest(await readFixture("tsunami-atom.xml"));
  const [tsuInfo] = normalizeOfficialFeed(
    { id: "tsunami_ntwc", name: "NTWC", kind: "tsunami" },
    tsuParsed.items,
    now,
    locations,
  );
  assert.equal(tsuInfo.category, "tsunami");
  assert.equal(tsuInfo.geometry.type, "Point");
  assert.equal(tsuInfo.product_class, "statement");
  assert.equal(isSignificantAlert(tsuInfo), false);

  const [tsuWarn] = normalizeOfficialFeed(
    { id: "tsunami_ntwc", name: "NTWC", kind: "tsunami" },
    [
      {
        id: "urn:uuid:tsu-warn-1",
        title: "Tsunami Warning Number 1",
        summary: "Tsunami Warning issued for coastal areas.",
        published_at: "2026-12-10T23:10:00Z",
      },
    ],
    now,
    locations,
  );
  assert.equal(tsuWarn.product_class, "warning");
  assert.equal(isSignificantAlert(tsuWarn), true);

  // Notify NYC real empty fixture + positive/negative local emergency cases
  const nycEmpty = parseRssItemsTest(await readFixture("notify-nyc-rss.xml"));
  assert.equal(nycEmpty.items.length, 0);

  const nycSource = {
    id: "notify_nyc",
    name: "Notify NYC CAP RSS feed",
    kind: "local_rss",
    url: "https://feeds.everbridge.net/feeds/453003085617722/rss/rss.xml",
  };
  const nycRes = await collectSource(nycSource, null, {
    now: () => new Date(now),
    locations,
    parseRss: async (xml) => parseRssItemsTest(xml),
    fetcher: async () =>
      new Response(await readFixture("notify-nyc-rss.xml"), { status: 200 }),
  });
  assert.equal(nycRes.source.status, "ok");
  assert.equal(nycRes.events.length, 0);

  const nycCases = normalizeOfficialFeed(
    nycSource,
    [
      {
        id: "nyc-routine",
        title: "Subway Service Disruption: Manhattan",
        summary: "Subway delays near midtown.",
        published_at: "2026-12-10T23:10:00Z",
      },
      {
        id: "nyc-exercise",
        title: "NYC Emergency Management Drill Exercise",
        summary: "Planned civil exercise only.",
        published_at: "2026-12-10T23:11:00Z",
      },
      {
        id: "nyc-expired",
        title: "Civil Emergency Shelter Order",
        summary: "Shelter order in lower Manhattan.",
        published_at: "2026-12-10T20:00:00Z",
        expires_at: "2026-12-10T22:00:00Z",
      },
      {
        id: "nyc-active",
        title: "Civil Emergency Shelter-in-Place Warning",
        summary: "Stay indoors immediately due to hazardous release.",
        published_at: "2026-12-10T23:15:00Z",
        expires_at: "2026-12-11T01:00:00Z",
      },
    ],
    now,
    locations,
  );
  // Matches NYC only (never Chicago)
  assert.deepEqual(nycCases[3].location_ids, ["nyc_sample"]);
  assert.equal(isSignificantAlert(nycCases[0], { now: Date.parse(now) }), false);
  assert.equal(isSignificantAlert(nycCases[1], { now: Date.parse(now) }), false);
  assert.equal(isSignificantAlert(nycCases[2], { now: Date.parse(now) }), false);
  assert.equal(isSignificantAlert(nycCases[3], { now: Date.parse(now) }), true);
});

test("S4/S5 regression: NHC/SPC outlooks, Notify NYC routine vs protective advisories, borough/FIPS scoping, and collector lifecycle", () => {
  const now = "2026-12-10T23:20:00.000Z";
  const poll2 = "2026-12-10T23:30:00.000Z";

  // (a) NHC Outlook with boilerplate "no watches or warnings are in effect" is outlook / awarenessOnly
  const nhcSrc = { id: "nhc_atlantic", name: "NHC", kind: "nhc" };
  const [nhcOutlook] = normalizeOfficialFeed(
    nhcSrc,
    [
      {
        id: "nhc-two-1",
        title: "Atlantic Tropical Weather Outlook",
        summary:
          "Tropical Weather Outlook: A broad area of low pressure may form. There are no watches or warnings are in effect.",
        published_at: "2026-12-10T23:00:00Z",
        feed_title: "NHC Atlantic",
      },
    ],
    now,
  );
  assert.equal(nhcOutlook.product_class, "outlook");
  assert.equal(nhcOutlook.awareness_only, true);
  assert.equal(isSignificantAlert(nhcOutlook), false);

  const [spcOutlook] = normalizeOfficialFeed(
    { id: "spc_watches", name: "SPC", kind: "spc" },
    [
      {
        id: "spc-outlook-1",
        title: "Day 1 Convective Outlook",
        summary:
          "A Tornado Watch could be required later, though no watches or warnings are in effect.",
        published_at: "2026-12-10T23:00:00Z",
      },
    ],
    now,
  );
  assert.equal(spcOutlook.product_class, "outlook");
  assert.equal(spcOutlook.awareness_only, true);
  assert.equal(isSignificantAlert(spcOutlook), false);

  // (b) Notify NYC routine advisories stay awareness-only while Evacuation/Shelter-in-Place warnings elevate
  const nycSource = {
    id: "notify_nyc",
    name: "Notify NYC CAP RSS feed",
    kind: "local_rss",
  };
  const locations = [PUBLIC_LOCALITIES.nyc_sample];
  const nycAdvisories = normalizeOfficialFeed(
    nycSource,
    [
      {
        id: "nyc-travel",
        title: "Travel Advisory: Heavy Rain",
        summary: "Expect slick roads across the five boroughs.",
        published_at: "2026-12-10T23:10:00Z",
      },
      {
        id: "nyc-missing",
        title: "Missing Child Advisory: Queens",
        summary: "Missing child reported in Queens.",
        published_at: "2026-12-10T23:11:00Z",
      },
      {
        id: "nyc-evac",
        title: "Evacuation Warning: Manhattan",
        summary: "Evacuate Zone A in Lower Manhattan immediately.",
        published_at: "2026-12-10T23:12:00Z",
      },
      {
        id: "nyc-shelter",
        title: "Shelter-in-Place Warning",
        summary: "Shelter in place due to hazardous chemical incident.",
        published_at: "2026-12-10T23:13:00Z",
      },
      {
        id: "nyc-cap-exercise",
        title: "Evacuation Warning: Brooklyn",
        summary: "CAP status overrides text.",
        published_at: "2026-12-10T23:14:00Z",
        cap_status: "Exercise",
      },
      {
        id: "nyc-cap-cancel",
        title: "Evacuation Warning: Bronx",
        summary: "CAP msgType cancel.",
        published_at: "2026-12-10T23:15:00Z",
        cap_status: "Actual",
        cap_msg_type: "Cancel",
      },
    ],
    now,
    locations,
  );
  assert.equal(nycAdvisories[0].product_class, "routine");
  assert.equal(nycAdvisories[0].awareness_only, true);
  assert.equal(isSignificantAlert(nycAdvisories[0]), false);

  assert.equal(nycAdvisories[1].product_class, "routine");
  assert.equal(nycAdvisories[1].awareness_only, true);
  assert.equal(isSignificantAlert(nycAdvisories[1]), false);

  assert.equal(nycAdvisories[2].product_class, "warning");
  assert.equal(nycAdvisories[2].awareness_only, false);
  assert.equal(isSignificantAlert(nycAdvisories[2]), true);

  assert.equal(nycAdvisories[3].product_class, "warning");
  assert.equal(nycAdvisories[3].awareness_only, false);
  assert.equal(isSignificantAlert(nycAdvisories[3]), true);

  assert.equal(nycAdvisories[4].status, "exercise");
  assert.equal(isSignificantAlert(nycAdvisories[4]), false);
  assert.equal(nycAdvisories[5].status, "cancelled");
  assert.equal(isSignificantAlert(nycAdvisories[5]), false);

  // (c) Unrelated borough ("Staten Island") when watching only Manhattan FIPS 36061 yields location_ids: []
  const manhattanOnly = [
    {
      ...structuredClone(PUBLIC_LOCALITIES.nyc_sample),
      awareness_area: {
        state: "NY",
        county_fips: ["36061"],
        same_codes: ["036061"],
        nws_zones: ["NYZ072"],
      },
    },
  ];
  const [statenIslandEv, manhattanEv, citywideEv] = normalizeOfficialFeed(
    nycSource,
    [
      {
        id: "si-1",
        title: "Evacuation Warning: Staten Island",
        summary: "Evacuation order for coastal Staten Island.",
        published_at: "2026-12-10T23:15:00Z",
      },
      {
        id: "mn-1",
        title: "Evacuation Warning: Manhattan",
        summary: "Evacuation order for Manhattan.",
        published_at: "2026-12-10T23:15:00Z",
      },
      {
        id: "all-1",
        title: "Shelter-in-Place Warning",
        summary: "Citywide protective notice.",
        published_at: "2026-12-10T23:15:00Z",
      },
    ],
    now,
    manhattanOnly,
  );
  assert.deepEqual(statenIslandEv.location_ids, []);
  assert.deepEqual(manhattanEv.location_ids, ["nyc_sample"]);
  assert.deepEqual(citywideEv.location_ids, ["nyc_sample"]);

  // (d) Editing nyc_sample in place to Chicago removes notify_nyc match
  const editedToChicago = [
    {
      ...structuredClone(PUBLIC_LOCALITIES.nyc_sample),
      name: "Chicago, IL",
      awareness_area: structuredClone(PUBLIC_LOCALITIES.chicago_sample.awareness_area),
    },
  ];
  const [noMatchChicago] = normalizeOfficialFeed(
    nycSource,
    [
      {
        id: "chi-edit-1",
        title: "Evacuation Warning: Manhattan",
        summary: "Manhattan emergency.",
        published_at: "2026-12-10T23:15:00Z",
      },
    ],
    now,
    editedToChicago,
  );
  assert.deepEqual(noMatchChicago.location_ids, []);

  // (e) collector.retainEvents keeps issuance_delay_unknown: true and issuance_to_first_seen_ms: null on poll 2 for NHC/SPC
  assert.equal(nhcOutlook.issuance_to_first_seen_ms, null);
  assert.equal(nhcOutlook.timestamp_flags.issuance_delay_unknown, true);
  assert.equal(nhcOutlook.awareness_lifecycle, undefined);
  const [nhcRepoll] = normalizeOfficialFeed(
    nhcSrc,
    [
      {
        id: "nhc-two-1",
        title: "Atlantic Tropical Weather Outlook",
        summary: "There are no watches or warnings are in effect.",
        published_at: "2026-12-10T23:00:00Z",
        feed_title: "NHC Atlantic",
      },
    ],
    poll2,
  );
  const nhcRetained = retainEvents(
    [nhcOutlook],
    [{ source: nhcSrc, source_kind: "nhc", events: [nhcRepoll] }],
    new Date(poll2),
  );
  assert.equal(nhcRetained.events[0].issuance_to_first_seen_ms, null);
  assert.equal(nhcRetained.events[0].timestamp_flags.issuance_delay_unknown, true);

  // local_rss tracks awareness_lifecycle ("current" -> "not_in_latest_fetch" -> "expired")
  const [nycActive] = normalizeOfficialFeed(
    nycSource,
    [
      {
        id: "nyc-life-1",
        title: "Evacuation Warning: Manhattan",
        summary: "Evacuate.",
        published_at: "2026-12-10T23:15:00Z",
        expires_at: "2026-12-10T23:45:00Z",
      },
    ],
    now,
    locations,
  );
  assert.equal(nycActive.awareness_lifecycle, "current");
  const nycAbsent = retainEvents(
    [nycActive],
    [{ source: nycSource, source_kind: "local_rss", events: [] }],
    new Date(poll2),
  );
  assert.equal(nycAbsent.events[0].awareness_lifecycle, "not_in_latest_fetch");
  const nycExpired = markExpired(
    nycAbsent.events,
    new Date("2026-12-10T23:50:00.000Z"),
  );
  assert.equal(nycExpired[0].awareness_lifecycle, "expired");
});

test("S4/S5: IPAWS delayed archive is rejected live, AlertDC stays manual_only, and new adapters require optional MV3 permissions", () => {
  assert.equal(
    isArchivedIpawsUrl(
      "https://gis.fema.gov/arcgis/rest/services/FEMA/IPAWS_Archive/FeatureServer",
    ),
    true,
  );
  assert.throws(
    () =>
      validateRegistryEntry({
        ...byId("noaa_swpc_alerts"),
        endpoint_url:
          "https://gis.fema.gov/arcgis/rest/services/FEMA/IPAWS_Archive/FeatureServer",
      }),
    /IPAWS Archive/,
  );

  const cfg = {
    schema_version: 1,
    live_actions_enabled: false,
    room: { browser: "Chrome", closing_room_stops_monitoring: false },
    alarm_policy: { required_gates: [] },
    enrolled_iphones: [],
    locations: [],
    sources: [
      {
        id: "ipaws_bad",
        name: "Bad Archive",
        kind: "nws",
        url: "https://gis.fema.gov/arcgis/rest/services/FEMA/IPAWS_Archive/FeatureServer",
        enabled: true,
        interval_minutes: 5,
      },
    ],
  };
  assert.throws(() => validateConfig(cfg), /IPAWS Archive/);

  const alertDc = byId("alert_dc");
  assert.equal(alertDc.runtime_support, "proposed");
  assert.equal(alertDc.access_status, "manual_only");
  assert.equal(alertDc.enabled, false);

  assert.equal(isBundledOriginUrl("https://api.weather.gov/alerts/active"), true);
  assert.equal(
    isBundledOriginUrl("https://services.swpc.noaa.gov/products/alerts.json"),
    false,
  );
  assert.equal(
    isBundledOriginUrl("https://feeds.everbridge.net/feeds/453003085617722/rss/rss.xml"),
    false,
  );
});
