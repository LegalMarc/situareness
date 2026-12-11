import { test, expect, chromium } from "@playwright/test";
import { mkdir, mkdtemp, readFile, rm } from "node:fs/promises";
import path from "node:path";

const extension = path.resolve("extension");
const profileRoot = path.resolve("work/browser-profiles");
const maliciousTitle = "<img src=x onerror=alert(1)> World report";
const rss = `<?xml version="1.0"?><rss version="2.0"><channel><title>BBC fixture</title>
  <item><guid>bbc-fixture-1</guid><title>&lt;img src=x onerror=alert(1)&gt; World report</title><link>https://www.bbc.com/news/fixture</link><description>&lt;svg onload=alert(2)&gt;Observed details</description><pubDate>Sun, 15 Nov 2026 12:00:00 GMT</pubDate></item>
</channel></rss>`;
const nws = {
  features: [
    {
      id: "https://api.weather.gov/alerts/fixture",
      geometry: null,
      properties: {
        id: "https://api.weather.gov/alerts/fixture",
        headline: "Wind advisory for New York City",
        status: "Actual",
        sent: new Date().toISOString(),
        geocode: { SAME: ["136061"] },
      },
    },
  ],
};
const usgs = {
  features: [
    {
      id: "quake-fixture",
      geometry: { type: "Point", coordinates: [-73, 42, 5] },
      properties: {
        title: "Magnitude 4.1 earthquake",
        url: "https://earthquake.usgs.gov/earthquakes/eventpage/fixture",
        time: Date.now(),
      },
    },
  ],
};

let context;
let page;
let profile;
let control;

async function launch() {
  return chromium.launchPersistentContext(profile, {
    channel: "chromium",
    headless: true,
    args: [
      `--disable-extensions-except=${extension}`,
      `--load-extension=${extension}`,
      "--no-proxy-server",
      "--host-resolver-rules=MAP api.weather.gov ~NOTFOUND, MAP earthquake.usgs.gov ~NOTFOUND, MAP feeds.bbci.co.uk ~NOTFOUND",
    ],
  });
}

async function workerFor(targetContext = context) {
  return (
    targetContext.serviceWorkers()[0] ||
    targetContext.waitForEvent("serviceworker", { timeout: 15_000 })
  );
}

async function extensionId(targetContext = context) {
  const worker = await workerFor(targetContext);
  return new URL(worker.url()).host;
}

async function routeFixtures(targetContext = context) {
  await targetContext.route(
    /^https:\/\/(api\.weather\.gov|earthquake\.usgs\.gov|feeds\.bbci\.co\.uk)\//,
    async (route) => {
      const url = route.request().url();
      control.requests.push(url);
      if (control.failNws && url.includes("api.weather.gov"))
        return route.fulfill({ status: 503, body: "fixture unavailable" });
      if (control.failUsgs && url.includes("earthquake.usgs.gov"))
        return route.fulfill({ status: 503, body: "fixture unavailable" });
      if (url.includes("api.weather.gov"))
        return route.fulfill({
          status: 200,
          contentType: "application/geo+json",
          body: JSON.stringify(nws),
        });
      if (url.includes("earthquake.usgs.gov"))
        return route.fulfill({
          status: 200,
          contentType: "application/json",
          body: JSON.stringify(usgs),
        });
      const body = url.includes("us_and_canada")
        ? '<?xml version="1.0"?><rss version="2.0"><channel><title>Empty fixture</title></channel></rss>'
        : rss;
      return route.fulfill({
        status: 200,
        contentType: "application/rss+xml",
        body,
      });
    },
  );
}

async function send(message) {
  return page.evaluate(
    (request) => chrome.runtime.sendMessage(request),
    message,
  );
}

async function ensureConfigEditorVisible(dialog) {
  const editor = dialog.locator("#config-json");
  if (!(await editor.isVisible()))
    await dialog.getByText("Import or export browser settings").click();
  await expect(editor).toBeVisible();
}

async function openRoom(targetContext = context) {
  const id = await extensionId(targetContext);
  page = await targetContext.newPage();
  await page.goto(`chrome-extension://${id}/room.html`);
  await expect(
    page.getByRole("heading", { name: "World & national events" }),
  ).toBeVisible();
  const state = await send({ type: "GET_STATE" });
  expect(state.ok).toBe(true);
}

async function roomTabCount() {
  const id = await extensionId();
  return context.pages().filter((candidate) => {
    try {
      const url = new URL(candidate.url());
      return url.host === id && url.pathname === "/room.html";
    } catch {
      return false;
    }
  }).length;
}

test.beforeEach(async () => {
  test.setTimeout(90_000);
  await mkdir(profileRoot, { recursive: true });
  profile = await mkdtemp(path.join(profileRoot, "room-"));
  control = { failNws: false, failUsgs: false, requests: [] };
  context = await launch();
  await extensionId();
  await routeFixtures();
  await openRoom();
  await send({ type: "SET_PAUSED", paused: false });
  const refreshed = await send({ type: "REFRESH" });
  expect(refreshed.ok).toBe(true);
  await expect(
    page.getByRole("heading", { name: "Wind advisory for New York City" }),
  ).toBeVisible();
});

test.afterEach(async () => {
  await context?.close();
  if (profile) await rm(profile, { recursive: true, force: true });
});

test("shows read-only status, two sample places, source links, timestamps and safe feed text", async () => {
  await expect(
    page.getByRole("heading", { name: "Read-only · Shadow mode" }),
  ).toBeVisible();
  await expect(
    page.getByText(
      "Home Assistant is not connected. This room cannot activate household alerts.",
    ),
  ).toBeVisible();
  for (const place of ["New York City, NY", "Washington, DC"])
    await expect(
      page.getByRole("button", { name: new RegExp(place) }),
    ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Magnitude 4.1 earthquake" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: maliciousTitle }),
  ).toHaveCount(0);
  await expect(page.getByText("In latest results")).toBeVisible();
  await page.getByRole("button", { name: /All \(raw\)/ }).click();
  await expect(
    page.getByRole("heading", { name: maliciousTitle }),
  ).toBeVisible();
  await expect(page.locator(".event-body img, .event-body svg")).toHaveCount(0);
  await expect(page.locator(".event-time").first()).not.toContainText(
    "Time unknown",
  );
  await expect(
    page.getByRole("link", { name: "Open source ↗" }).first(),
  ).toHaveAttribute("href", /^https:\/\//);
  await expect(
    page.getByRole("link", {
      name: "Open third-party context (non-authoritative) ↗",
    }),
  ).toHaveAttribute("href", "https://www.worldmonitor.app/dashboard");
  await expect(
    page.getByRole("button", { name: "Pause collection" }),
  ).toBeVisible();
  await page.getByRole("link", { name: "Situareness Situation Room" }).click();
  await expect(page).toHaveURL(/#main$/);
  expect((await send({ type: "GET_STATE" })).ok).toBe(true);
  const existingRoomTabs = await roomTabCount();
  expect(existingRoomTabs).toBe(1);
  expect((await send({ type: "OPEN_ROOM" })).ok).toBe(true);
  await expect.poll(roomTabCount).toBe(existingRoomTabs);

  const queryVariant = new URL(page.url());
  queryVariant.searchParams.set("view", "compact");
  await page.goto(queryVariant.href);
  expect((await send({ type: "GET_STATE" })).ok).toBe(true);
  const pageCount = await roomTabCount();
  expect((await send({ type: "OPEN_ROOM" })).ok).toBe(true);
  await expect.poll(roomTabCount).toBe(pageCount);
});

test("filters by search, category and regional place and gives an explicit no-match state", async () => {
  await page
    .getByRole("searchbox", { name: "Search events" })
    .fill("earthquake");
  await expect(
    page.getByRole("heading", { name: "Magnitude 4.1 earthquake" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Wind advisory for New York City" }),
  ).toHaveCount(0);
  await page.getByRole("searchbox", { name: "Search events" }).fill("");
  await page.getByLabel("Filter by category").selectOption("weather");
  await expect(
    page.getByRole("heading", { name: "Wind advisory for New York City" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Magnitude 4.1 earthquake" }),
  ).toHaveCount(0);
  await page.getByLabel("Filter by category").selectOption("all");
  await page.getByRole("button", { name: /Washington, DC/ }).click();
  await expect(
    page.getByRole("heading", { name: "Wind advisory for New York City" }),
  ).toHaveCount(0);
  await expect(
    page.getByText("No matching alerts or M 4.0+ earthquakes"),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "Show all (raw)" }),
  ).toBeVisible();
  await page
    .getByRole("searchbox", { name: "Search events" })
    .fill("no matching story");
  await expect(
    page.getByText("No matching alerts or M 4.0+ earthquakes"),
  ).toBeVisible();
  await expect(page.locator("#feed-state")).toBeHidden();
});

test("pressing Enter in search applies the filter without navigating or clearing it", async () => {
  const navigationCount = await page.evaluate(
    () => performance.getEntriesByType("navigation").length,
  );
  const search = page.getByRole("searchbox", { name: "Search events" });
  await search.fill("earthquake");
  await search.press("Enter");
  await expect(
    page.getByRole("heading", { name: "Magnitude 4.1 earthquake" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Wind advisory for New York City" }),
  ).toHaveCount(0);
  expect(
    await page.evaluate(
      () => performance.getEntriesByType("navigation").length,
    ),
  ).toBe(navigationCount);
  await expect(search).toHaveValue("earthquake");
});

test("saves editable places and provider intervals while live actions stay disabled", async () => {
  await page.getByRole("button", { name: "Open settings" }).click();
  const dialog = page.getByRole("dialog", { name: "Settings" });
  await dialog
    .getByLabel("Place name for nyc_sample")
    .fill("New York City Test");
  await dialog.getByLabel("Watch New York City, NY").uncheck();
  await dialog
    .getByLabel("BBC News World collection interval")
    .selectOption("30");
  await dialog.getByRole("button", { name: "Save settings" }).click();
  await expect(
    page.getByRole("button", { name: "New York City Test" }),
  ).toBeVisible();
  const state = await send({ type: "GET_STATE" });
  expect(state.state.config.live_actions_enabled).toBe(false);
  expect(state.state.config.enrolled_iphones).toEqual([]);
  expect(state.state.config.locations[0].household_exposure).toBeNull();
  expect(state.state.config.locations[0].watch_enabled).toBe(false);
  expect(
    state.state.config.sources.find((source) => source.id === "bbc_world")
      .interval_minutes,
  ).toBe(30);

  await page.getByRole("button", { name: "Open settings" }).click();
  const exportDialog = page.getByRole("dialog");
  await ensureConfigEditorVisible(exportDialog);
  const downloadPromise = page.waitForEvent("download");
  await expect(
    exportDialog.getByText(
      /Exports include watched places and source preferences\. Treat the file as sensitive/,
    ),
  ).toBeVisible();
  await exportDialog.getByRole("button", { name: "Export settings" }).click();
  const download = await downloadPromise;
  expect(download.suggestedFilename()).toBe(
    "situareness-browser-settings.json",
  );
  const exportPath = await download.path();
  const exportedJson = await readFile(exportPath, "utf8");
  const exportedSettings = JSON.parse(exportedJson);
  expect(exportedSettings.live_actions_enabled).toBe(false);
  expect(exportedSettings.enrolled_iphones).toEqual([]);
  expect(
    exportedSettings.locations.every(
      (place) =>
        place.household_exposure === null &&
        place.google_speaker_targets.length === 0 &&
        place.horn_targets.length === 0 &&
        !Object.hasOwn(place, "latitude") &&
        !Object.hasOwn(place, "longitude"),
    ),
  ).toBe(true);
  await exportDialog.getByRole("button", { name: "Cancel" }).click();

  const jsonConfig = structuredClone(state.state.config);
  jsonConfig.locations[1].name = "Washington from JSON";
  jsonConfig.sources.find(
    (source) => source.id === "bbc_world",
  ).interval_minutes = 10;
  await page.getByRole("button", { name: "Open settings" }).click();
  const jsonDialog = page.getByRole("dialog");
  await ensureConfigEditorVisible(jsonDialog);
  await jsonDialog
    .locator("#config-json")
    .fill(JSON.stringify(jsonConfig, null, 2));
  await jsonDialog.getByRole("button", { name: "Save settings" }).click();
  let saved = await send({ type: "GET_STATE" });
  expect(saved.state.config.locations[1].name).toBe("Washington from JSON");
  expect(
    saved.state.config.sources.find((source) => source.id === "bbc_world")
      .interval_minutes,
  ).toBe(10);

  const imported = structuredClone(saved.state.config);
  imported.locations[1].name = "Washington from import";
  imported.locations[1].watch_enabled = false;
  imported.locations[1].household_exposure = {
    latitude: 40.7,
    longitude: -73.9,
  };
  await page.getByRole("button", { name: "Open settings" }).click();
  const importDialog = page.getByRole("dialog");
  await ensureConfigEditorVisible(importDialog);
  await importDialog.locator("#import-file").setInputFiles({
    name: "browser-settings.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(imported)),
  });
  await importDialog.getByRole("button", { name: "Save settings" }).click();
  saved = await send({ type: "GET_STATE" });
  expect(saved.state.config.locations[1]).toMatchObject({
    name: "Washington from import",
    watch_enabled: false,
    household_exposure: null,
  });
  expect(Object.hasOwn(saved.state.config.locations[1], "latitude")).toBe(
    false,
  );
});

test("shows cached data after source failure and surfaces stale/truncated source metadata", async () => {
  control.failNws = true;
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(page.getByText("Provider returned HTTP 503.")).toBeVisible();
  const failed = await send({ type: "GET_STATE" });
  expect(
    failed.state.sources.find((source) => source.id === "nws"),
  ).toMatchObject({
    status: "error",
    last_error: "Provider returned HTTP 503.",
  });
  expect(
    failed.state.events.some(
      (event) => event.title === "Wind advisory for New York City",
    ),
  ).toBe(true);

  const stored = structuredClone(failed.state);
  const old = new Date(Date.now() - 2 * 60 * 60_000).toISOString();
  stored.collector.paused = true;
  stored.collector.last_run_at = old;
  for (const source of stored.sources) {
    source.last_success_at = old;
    source.last_attempt_at = old;
  }
  const addedAt = new Date(Date.now() - 5 * 60_000).toISOString();
  stored.events.push(
    {
      id: "nws:not-latest",
      source_id: "nws",
      source_name: "National Weather Service alerts",
      title: "Not latest fixture",
      summary: null,
      url: null,
      published_at: addedAt,
      updated_at: null,
      collected_at: addedAt,
      expires_at: new Date(Date.now() + 60 * 60_000).toISOString(),
      status: "actual",
      category: "weather",
      severity: null,
      urgency: null,
      certainty: null,
      location_ids: [],
      geometry: null,
      instructions: null,
      official: true,
      awareness_lifecycle: "not_in_latest_fetch",
    },
    {
      id: "nws:expired",
      source_id: "nws",
      source_name: "National Weather Service alerts",
      title: "Expired fixture",
      summary: null,
      url: null,
      published_at: addedAt,
      updated_at: null,
      collected_at: addedAt,
      expires_at: new Date(Date.now() - 60_000).toISOString(),
      status: "actual",
      category: "weather",
      severity: null,
      urgency: null,
      certainty: null,
      location_ids: [],
      geometry: null,
      instructions: null,
      official: true,
      awareness_lifecycle: "current",
    },
  );
  const world = stored.sources.find((source) => source.id === "bbc_world");
  world.items_available = 245;
  world.truncated = true;
  world.event_count = 200;
  await workerFor().then((worker) =>
    worker.evaluate(
      async (value) =>
        chrome.storage.local.set({ situareness_state_v1: value }),
      stored,
    ),
  );
  await context.close();
  context = await launch();
  await routeFixtures();
  await openRoom();
  await expect(page.getByText(/overdue/)).toBeVisible();
  await expect(
    page.getByText("Limited to 200 recent items · 245 available"),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Wind advisory for New York City" }),
  ).toBeVisible();
  const notLatestCard = page
    .locator(".event-card")
    .filter({ has: page.getByRole("heading", { name: "Not latest fixture" }) });
  await expect(notLatestCard.getByText("Not in latest results")).toBeVisible();
  await expect(
    notLatestCard.getByText("Cached · source unavailable"),
  ).toBeVisible();
  await expect(page.getByText("Source expiry passed")).toBeVisible();
  const expiredCard = page
    .locator(".event-card")
    .filter({ has: page.getByRole("heading", { name: "Expired fixture" }) });
  await expect(expiredCard.locator(".presence-pill")).toHaveCount(1);
  await expect(expiredCard.locator(".presence-pill")).toHaveAttribute(
    "title",
    /does not establish that the hazard ended/,
  );
  await expect(
    expiredCard.getByText("Cached · source unavailable"),
  ).toHaveCount(0);
});

test("rejects invalid configuration imports and keeps the room usable at a phone viewport", async () => {
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(
    page.getByRole("heading", { name: "World & national events" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Open settings" }).click();
  const dialog = page.getByRole("dialog");
  await ensureConfigEditorVisible(dialog);
  await dialog.locator("#import-file").setInputFiles({
    name: "bad.json",
    mimeType: "application/json",
    buffer: Buffer.from('{"schema_version":2}'),
  });
  await expect(dialog.getByRole("alert")).toContainText("schema version 1");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await page.screenshot({
    path: "work/evidence/room-mobile.png",
    fullPage: false,
  });
});

test("settings close button and cancel close without saving edits", async () => {
  await page.getByRole("button", { name: "Open settings" }).click();
  let dialog = page.getByRole("dialog", { name: "Settings" });
  await dialog
    .getByLabel("Place name for nyc_sample")
    .fill("Unsaved close edit");
  await dialog.getByRole("button", { name: "Close settings" }).click();
  await expect(dialog).toBeHidden();
  expect(
    (await send({ type: "GET_STATE" })).state.config.locations[0].name,
  ).not.toBe("Unsaved close edit");

  await page.getByRole("button", { name: "Open settings" }).click();
  dialog = page.getByRole("dialog", { name: "Settings" });
  await dialog
    .getByLabel("Place name for nyc_sample")
    .fill("Unsaved cancel edit");
  await dialog.getByRole("button", { name: "Cancel" }).click();
  await expect(dialog).toBeHidden();
  expect(
    (await send({ type: "GET_STATE" })).state.config.locations[0].name,
  ).not.toBe("Unsaved cancel edit");

  await page.getByRole("button", { name: "Open settings" }).click();
  dialog = page.getByRole("dialog", { name: "Settings" });
  await dialog
    .getByLabel("Place name for nyc_sample")
    .fill("Unsaved escape edit");
  await page.keyboard.press("Escape");
  await expect(dialog).toBeHidden();
  expect(
    (await send({ type: "GET_STATE" })).state.config.locations[0].name,
  ).not.toBe("Unsaved escape edit");
});

test("refreshes an already open room from collector state without a page reload", async () => {
  const navigationCount = await page.evaluate(
    () => performance.getEntriesByType("navigation").length,
  );
  const current = await send({ type: "GET_STATE" });
  const changed = structuredClone(current.state.config);
  changed.locations[1].name = "Washington updated by collector";
  const response = await send({ type: "UPDATE_CONFIG", config: changed });
  expect(response.ok).toBe(true);
  await expect(
    page.getByRole("button", { name: "Washington updated by collector" }),
  ).toBeVisible({ timeout: 25_000 });
  expect(
    await page.evaluate(
      () => performance.getEntriesByType("navigation").length,
    ),
  ).toBe(navigationCount);
});

test("marks the collector disconnected, preserves cached events and disables stale controls", async () => {
  const weather = page.locator(".event-card").filter({
    has: page.getByRole("heading", { name: "Wind advisory for New York City" }),
  });
  await expect(weather.getByText("In latest results")).toBeVisible();
  await expect(weather.getByText("Collected Just now")).toBeVisible();
  await page.evaluate(() => {
    const initialTime = Date.now();
    Date.now = () => initialTime + 5 * 60_000;
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async () => {
        throw new Error("Simulated local collector outage.");
      },
    });
  });
  await expect(page.getByText("Collector disconnected")).toBeVisible({
    timeout: 20_000,
  });
  await expect(
    page.getByText(/Local collector unavailable\. Showing cached data/),
  ).toBeVisible();
  await expect(page.getByRole("button", { name: "Refresh" })).toBeDisabled();
  await expect(
    page.getByRole("button", { name: "Pause collection" }),
  ).toBeDisabled();
  await expect(
    page.getByRole("heading", { name: "Wind advisory for New York City" }),
  ).toBeVisible();
  await expect(weather.getByText("Cached · source unavailable")).toBeVisible();
  await expect(weather.getByText("Collected 5m ago")).toBeVisible();
  await expect(page.locator("#freshness-note")).toContainText("overdue");
  await page.getByRole("button", { name: "All places" }).click();
  await expect(page.getByText("Collector disconnected")).toBeVisible();
  await expect(page.getByText(/Local collector unavailable/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Refresh" })).toBeDisabled();
});

test("a failed manual refresh ages cached data and disables controls", async () => {
  const weather = page.locator(".event-card").filter({
    has: page.getByRole("heading", { name: "Wind advisory for New York City" }),
  });
  await page.evaluate(() => {
    const initialTime = Date.now();
    Date.now = () => initialTime + 5 * 60_000;
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async () => {
        throw new Error("Simulated local collector outage.");
      },
    });
  });
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(page.getByText("Collector disconnected")).toBeVisible();
  await expect(weather.getByText("Cached · source unavailable")).toBeVisible();
  await expect(weather.getByText("Collected 5m ago")).toBeVisible();
  await expect(page.locator("#freshness-note")).toContainText("overdue");
  await expect(page.getByRole("button", { name: "Refresh" })).toBeDisabled();
});

test("omitted providers use bundled defaults when restored through settings and import", async () => {
  const initial = (await send({ type: "GET_STATE" })).state.config;
  const missing = structuredClone(initial);
  missing.sources = missing.sources.filter(
    (source) => !["nws", "usgs"].includes(source.id),
  );
  expect((await send({ type: "UPDATE_CONFIG", config: missing })).ok).toBe(
    true,
  );
  await page.reload();
  await page.getByRole("button", { name: "Open settings" }).click();
  let dialog = page.getByRole("dialog");
  await expect(
    dialog.getByLabel("National Weather Service alerts collection interval"),
  ).toHaveValue("1");
  await expect(
    dialog.getByLabel("USGS earthquakes (post-event only) collection interval"),
  ).toHaveValue("1");
  await expect(dialog.locator('option[value="NaN"]')).toHaveCount(0);
  await dialog.getByLabel("Enable National Weather Service alerts").check();
  await dialog.getByLabel("Enable USGS earthquakes (post-event only)").check();
  await dialog.getByRole("button", { name: "Save settings" }).click();
  let saved = (await send({ type: "GET_STATE" })).state.config;
  expect(
    saved.sources.find((source) => source.id === "nws").interval_minutes,
  ).toBe(1);
  expect(
    saved.sources.find((source) => source.id === "usgs").interval_minutes,
  ).toBe(1);
  await page.getByRole("button", { name: "Open settings" }).click();
  dialog = page.getByRole("dialog");
  await ensureConfigEditorVisible(dialog);
  await dialog.locator("#import-file").setInputFiles({
    name: "missing.json",
    mimeType: "application/json",
    buffer: Buffer.from(JSON.stringify(missing)),
  });
  await expect(
    dialog.getByLabel("Enable National Weather Service alerts"),
  ).not.toBeChecked();
  await expect(
    dialog.getByLabel("Enable USGS earthquakes (post-event only)"),
  ).not.toBeChecked();
  await expect(
    dialog.getByLabel("National Weather Service alerts collection interval"),
  ).toHaveValue("1");
  await expect(
    dialog.getByLabel("USGS earthquakes (post-event only) collection interval"),
  ).toHaveValue("1");
  await dialog.getByLabel("Enable National Weather Service alerts").check();
  await dialog.getByLabel("Enable USGS earthquakes (post-event only)").check();
  await dialog.getByRole("button", { name: "Save settings" }).click();
  saved = (await send({ type: "GET_STATE" })).state.config;
  expect(
    saved.sources.find((source) => source.id === "nws").interval_minutes,
  ).toBe(1);
  expect(
    saved.sources.find((source) => source.id === "usgs").interval_minutes,
  ).toBe(1);
});

test("disabled failed sources are neutral and storage truncation is visible", async () => {
  const stored = structuredClone((await send({ type: "GET_STATE" })).state);
  stored.collector.paused = false;
  stored.collector.last_storage_loss_at = new Date().toISOString();
  const source = stored.sources.find((item) => item.id === "nws");
  Object.assign(source, {
    enabled: false,
    status: "error",
    last_error: "Old failure",
    last_success_at: "2020-01-01T00:00:00Z",
  });
  stored.config.sources.find((item) => item.id === "nws").enabled = false;
  await workerFor().then((worker) =>
    worker.evaluate(
      async (value) =>
        chrome.storage.local.set({ situareness_state_v1: value }),
      stored,
    ),
  );
  await context.close();
  context = await launch();
  await routeFixtures();
  await openRoom();
  await expect(
    page
      .locator(".source-row")
      .filter({ hasText: "National Weather Service alerts" }),
  ).toContainText("Disabled");
  await expect(
    page
      .locator(".source-row")
      .filter({ hasText: "National Weather Service alerts" })
      .locator(".source-status"),
  ).toHaveClass(/disabled/);
  await expect(page.getByText("Old failure")).toHaveCount(0);
  const weather = page.locator(".event-card").filter({
    has: page.getByRole("heading", { name: "Wind advisory for New York City" }),
  });
  await expect(weather.getByText("Cached · source unavailable")).toBeVisible();
  await expect(page.locator("#collector-dot")).not.toHaveClass(/error/);
  await expect(page.locator("#retention-note")).toContainText(
    "500-item storage limit omitted some items",
  );
  await expect(page.locator("#freshness-note")).not.toContainText("failed");
});

test("no enabled sources has a neutral status and useful empty state", async () => {
  const config = structuredClone(
    (await send({ type: "GET_STATE" })).state.config,
  );
  config.sources = [];
  expect((await send({ type: "UPDATE_CONFIG", config })).ok).toBe(true);
  await page.reload();
  await expect(page.locator("#collector-label")).toHaveText(
    "No sources enabled",
  );
  await expect(page.locator("#collector-dot")).toHaveClass(/neutral/);
  await expect(page.locator("#feed-state")).toContainText("No sources enabled");
  await expect(page.locator("#feed-state")).toContainText(
    "Enable a source in settings to collect events.",
  );
  await expect(page.locator("#feed-state .spinner")).toHaveCount(0);

  await page.getByRole("button", { name: "Pause collection" }).click();
  await expect(
    page.getByRole("button", { name: "Resume collection" }),
  ).toBeVisible();
  await expect(page.locator("#collector-label")).toHaveText(
    "No sources enabled",
  );
  await expect(page.locator("#collector-dot")).toHaveClass(/neutral/);
  await expect(page.locator("#feed-state")).toContainText("No sources enabled");
  await expect(page.locator("#feed-state")).toContainText(
    "Enable a source in settings to collect events.",
  );
});

test("a broken bundled defaults response produces an explicit startup error", async () => {
  await page.route("**/defaults/config.json", (route) =>
    route.fulfill({ status: 200, contentType: "application/json", body: "{}" }),
  );
  await page.reload();
  await expect(page.locator("#collector-label")).toHaveText(
    "Room could not start",
  );
  await expect(page.locator("#feed-state")).toContainText(
    "Bundled source defaults are invalid",
  );
  await expect(
    page.getByRole("button", { name: "Open settings" }),
  ).toBeDisabled();
});

test("bundled defaults failing public schema validation produce an explicit startup error", async () => {
  await page.route("**/defaults/config.json", (route) =>
    route.fulfill({
      status: 200,
      contentType: "application/json",
      body: JSON.stringify({
        schema_version: 2,
        sources: [
          { id: "nws", interval_minutes: 1 },
          { id: "usgs", interval_minutes: 1 },
          { id: "bbc_world", interval_minutes: 5 },
          { id: "bbc_us_canada", interval_minutes: 5 },
        ],
      }),
    }),
  );
  await page.reload();
  await expect(page.locator("#collector-label")).toHaveText(
    "Room could not start",
  );
  await expect(page.locator("#feed-state")).toContainText(
    "Bundled source defaults are invalid",
  );
  await expect(
    page.getByRole("button", { name: "Open settings" }),
  ).toBeDisabled();
});

test("a worker bundled configuration failure on GET_STATE shows an explicit startup error", async () => {
  await page.addInitScript(() => {
    const original = chrome.runtime.sendMessage.bind(chrome.runtime);
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        if (message?.type === "GET_STATE") {
          return {
            ok: false,
            error: "Bundled configuration is unavailable or invalid.",
          };
        }
        return original(message);
      },
    });
  });
  await page.reload();
  await expect(page.locator("#collector-label")).toHaveText(
    "Room could not start",
  );
  await expect(page.locator("#feed-state")).toContainText(
    "Unable to start room",
  );
  await expect(page.locator("#feed-state")).toContainText(
    "Bundled configuration is unavailable or invalid.",
  );
  await expect(page.locator("#collector-label")).not.toHaveText(
    "Collector disconnected",
  );
  await expect(page.locator("#notice")).not.toContainText(
    "Showing cached data",
  );
  await expect(page.locator("#notice")).toContainText(
    "Bundled configuration is unavailable or invalid.",
  );
  await expect(
    page.getByRole("button", { name: "Open settings" }),
  ).toBeDisabled();
});

test("cached USGS and BBC items display cached unavailable badge when their source fails or is disabled", async () => {
  const usgsCard = page.locator(".event-card").filter({
    has: page.getByRole("heading", { name: "Magnitude 4.1 earthquake" }),
  });
  const bbcCard = page.locator(".event-card").filter({
    has: page.getByRole("heading", { name: maliciousTitle }),
  });

  await expect(usgsCard.locator(".presence-pill")).toHaveCount(0);
  await expect(bbcCard).toHaveCount(0);

  await page.getByRole("button", { name: /All \(raw\)/ }).click();
  await expect(bbcCard).toHaveCount(1);
  await expect(bbcCard.locator(".presence-pill")).toHaveCount(0);

  control.failUsgs = true;
  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(usgsCard.getByText("Cached · source unavailable")).toBeVisible();
  await expect(usgsCard.locator(".presence-pill")).toHaveAttribute(
    "title",
    /Previously collected from this source; the source is disabled, failed, or overdue/,
  );
  await expect(bbcCard.locator(".presence-pill")).toHaveCount(0);

  const config = structuredClone(
    (await send({ type: "GET_STATE" })).state.config,
  );
  config.sources.find((source) => source.id === "bbc_world").enabled = false;
  expect((await send({ type: "UPDATE_CONFIG", config })).ok).toBe(true);
  await page.reload();
  await expect(usgsCard.getByText("Cached · source unavailable")).toBeVisible();
  await page.getByRole("button", { name: /All \(raw\)/ }).click();
  await expect(bbcCard.getByText("Cached · source unavailable")).toBeVisible();
});

test("unavailable NWS items with not_in_latest_fetch or missing lifecycle render cached badge while expired items do not", async () => {
  const initialState = (await send({ type: "GET_STATE" })).state;
  const baseState = structuredClone(initialState);
  const now = Date.now();
  const addedAt = new Date(now - 5 * 60_000).toISOString();
  const nwsSource = baseState.sources.find((source) => source.id === "nws");
  nwsSource.status = "error";
  nwsSource.last_error = "Simulated NWS outage";
  baseState.events = [
    {
      id: "nws:not-latest",
      source_id: "nws",
      source_name: "National Weather Service alerts",
      title: "NWS missing from latest poll",
      summary: null,
      url: null,
      published_at: addedAt,
      updated_at: null,
      collected_at: addedAt,
      expires_at: new Date(now + 60 * 60_000).toISOString(),
      status: "actual",
      category: "weather",
      severity: null,
      urgency: null,
      certainty: null,
      location_ids: [],
      geometry: null,
      instructions: null,
      official: true,
      awareness_lifecycle: "not_in_latest_fetch",
    },
    {
      id: "nws:missing-lifecycle",
      source_id: "nws",
      source_name: "National Weather Service alerts",
      title: "NWS missing lifecycle field",
      summary: null,
      url: null,
      published_at: addedAt,
      updated_at: null,
      collected_at: addedAt,
      expires_at: new Date(now + 60 * 60_000).toISOString(),
      status: "actual",
      category: "weather",
      severity: null,
      urgency: null,
      certainty: null,
      location_ids: [],
      geometry: null,
      instructions: null,
      official: true,
    },
    {
      id: "nws:expired",
      source_id: "nws",
      source_name: "National Weather Service alerts",
      title: "NWS expired alert",
      summary: null,
      url: null,
      published_at: addedAt,
      updated_at: null,
      collected_at: addedAt,
      expires_at: new Date(now - 60_000).toISOString(),
      status: "actual",
      category: "weather",
      severity: null,
      urgency: null,
      certainty: null,
      location_ids: [],
      geometry: null,
      instructions: null,
      official: true,
      awareness_lifecycle: "current",
    },
  ];
  await page.addInitScript((mockedState) => {
    const original = chrome.runtime.sendMessage.bind(chrome.runtime);
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        if (message?.type === "GET_STATE") {
          return { ok: true, state: mockedState };
        }
        return original(message);
      },
    });
  }, baseState);
  await page.reload();

  const notLatestCard = page.locator(".event-card").filter({
    has: page.getByRole("heading", { name: "NWS missing from latest poll" }),
  });
  await expect(notLatestCard.getByText("Not in latest results")).toBeVisible();
  await expect(
    notLatestCard.getByText("Cached · source unavailable"),
  ).toBeVisible();
  await expect(notLatestCard.locator(".presence-pill")).toHaveCount(2);

  const missingCard = page.locator(".event-card").filter({
    has: page.getByRole("heading", { name: "NWS missing lifecycle field" }),
  });
  await expect(
    missingCard.getByText("Cached · source unavailable"),
  ).toBeVisible();
  await expect(missingCard.locator(".presence-pill")).toHaveCount(1);

  const expiredCard = page.locator(".event-card").filter({
    has: page.getByRole("heading", { name: "NWS expired alert" }),
  });
  await expect(expiredCard.getByText("Source expiry passed")).toBeVisible();
  await expect(
    expiredCard.getByText("Cached · source unavailable"),
  ).toHaveCount(0);
  await expect(expiredCard.locator(".presence-pill")).toHaveCount(1);
});

test("a worker bundled configuration failure on REFRESH disables controls and shows startup failure state", async () => {
  await page.evaluate(() => {
    const original = chrome.runtime.sendMessage.bind(chrome.runtime);
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        if (message?.type === "REFRESH") {
          return {
            ok: false,
            error: "Bundled configuration is unavailable or invalid.",
          };
        }
        return original(message);
      },
    });
  });

  await page.getByRole("button", { name: "Refresh" }).click();
  await expect(page.locator("#collector-label")).toHaveText(
    "Room could not start",
  );
  await expect(page.locator("#notice")).toContainText(
    "Bundled configuration is unavailable or invalid.",
  );
  await expect(page.locator("#notice")).not.toContainText(
    "Showing cached data",
  );
  await expect(
    page.getByRole("button", { name: "Open settings" }),
  ).toBeDisabled();
  await expect(page.getByRole("button", { name: "Refresh" })).toBeDisabled();
  await expect(
    page.getByRole("button", { name: "Pause collection" }),
  ).toBeDisabled();
});

test("hiding the context link also hides its meta divider", async () => {
  const dashboardLink = page.locator("#dashboard-link");
  await expect(dashboardLink).toBeVisible();
  await expect(dashboardLink).toHaveAttribute("target", "_blank");
  await expect(dashboardLink).toHaveAttribute("rel", "noopener noreferrer");
  await expect(dashboardLink).toHaveAttribute(
    "href",
    "https://www.worldmonitor.app/dashboard",
  );

  await page.getByRole("button", { name: "Open settings" }).click();
  const dialog = page.getByRole("dialog", { name: "Settings" });
  await ensureConfigEditorVisible(dialog);
  const nextConfig = JSON.parse(
    await dialog.locator("#config-json").inputValue(),
  );
  nextConfig.room.context_dashboard = null;
  await dialog
    .locator("#config-json")
    .fill(JSON.stringify(nextConfig, null, 2));
  await dialog.getByRole("button", { name: "Save settings" }).click();
  await expect(dashboardLink).toBeHidden();
  await expect(page.locator("#dashboard-divider")).toBeHidden();
  expect(await dashboardLink.getAttribute("href")).toBeNull();

  await page.addInitScript(() => {
    const original = chrome.runtime.sendMessage.bind(chrome.runtime);
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        const result = await original(message);
        if (message?.type === "GET_STATE" && result?.ok && result.state?.config?.room) {
          result.state.config.room.context_dashboard = null;
        }
        return result;
      },
    });
  });
  await page.reload();
  await expect(dashboardLink).toBeHidden();
  await expect(page.locator("#dashboard-divider")).toBeHidden();
  expect(await dashboardLink.getAttribute("href")).toBeNull();
});

test("theme toggle switches light and dark modes, persists override, and preserves pinned override on OS scheme change", async () => {
  const meta = page.locator('meta[name="color-scheme"]');
  const toggle = page.locator("#theme-toggle");

  await page.emulateMedia({ colorScheme: "dark" });
  await page.evaluate(() => localStorage.removeItem("situareness-color-scheme"));
  await page.reload();

  await expect(meta).toHaveAttribute("content", "light dark");
  const darkColors = await page.evaluate(() => {
    const style = getComputedStyle(document.body);
    return { bg: style.backgroundColor, color: style.color };
  });

  await toggle.click();
  await expect(meta).toHaveAttribute("content", "light");
  expect(
    await page.evaluate(() => localStorage.getItem("situareness-color-scheme")),
  ).toBe("light");
  const lightColors = await page.evaluate(() => {
    const style = getComputedStyle(document.body);
    return { bg: style.backgroundColor, color: style.color };
  });
  expect(lightColors.bg).not.toBe(darkColors.bg);
  expect(lightColors.color).not.toBe(darkColors.color);

  await page.reload();
  await expect(meta).toHaveAttribute("content", "light");
  expect(
    await page.evaluate(() => localStorage.getItem("situareness-color-scheme")),
  ).toBe("light");

  // Changing OS scheme must NOT wipe the pinned override.
  await page.emulateMedia({ colorScheme: "light" });
  await expect(meta).toHaveAttribute("content", "light");
  expect(
    await page.evaluate(() => localStorage.getItem("situareness-color-scheme")),
  ).toBe("light");

  // Switching back to OS dark and toggling back to dark clears the override.
  await page.emulateMedia({ colorScheme: "dark" });
  await toggle.click();
  await expect(meta).toHaveAttribute("content", "light dark");
  expect(
    await page.evaluate(() => localStorage.getItem("situareness-color-scheme")),
  ).toBeNull();
});

test("low-noise views separate alerts from deduplicated context, keep raw view uncollapsed, and switch on News category", async () => {
  const initialState = (await send({ type: "GET_STATE" })).state;
  const mocked = structuredClone(initialState);
  const now = Date.now();
  mocked.events = [
    {
      id: "nws:alert-1",
      source_id: "nws",
      source_name: "National Weather Service alerts",
      title: "Wind advisory for New York City",
      summary: "Official wind advisory.",
      url: "https://api.weather.gov/alerts/fixture",
      published_at: new Date(now - 60_000).toISOString(),
      updated_at: null,
      collected_at: new Date(now - 60_000).toISOString(),
      expires_at: new Date(now + 3_600_000).toISOString(),
      status: "actual",
      category: "weather",
      location_ids: ["nyc_sample"],
      official: true,
      awareness_lifecycle: "current",
    },
    {
      id: "usgs:big",
      source_id: "usgs",
      source_name: "USGS earthquakes",
      title: "M 4.1 - Sample region",
      summary: "Sample region",
      url: "https://earthquake.usgs.gov/earthquakes/eventpage/big",
      published_at: new Date(now - 120_000).toISOString(),
      updated_at: null,
      collected_at: new Date(now - 120_000).toISOString(),
      status: "actual",
      category: "earthquake",
      magnitude: 4.1,
      location_ids: [],
      official: true,
    },
    {
      id: "usgs:minor",
      source_id: "usgs",
      source_name: "USGS earthquakes",
      title: "M 1.2 - Minor tremor",
      summary: "Minor tremor",
      url: "https://earthquake.usgs.gov/earthquakes/eventpage/minor",
      published_at: new Date(now - 180_000).toISOString(),
      updated_at: null,
      collected_at: new Date(now - 180_000).toISOString(),
      status: "actual",
      category: "earthquake",
      magnitude: 1.2,
      location_ids: [],
      official: true,
    },
    {
      id: "bbc_world:dup",
      source_id: "bbc_world",
      source_name: "BBC News World",
      title: "Cross-feed BBC story",
      summary: "World edition summary.",
      url: "https://www.bbc.com/news/shared-story",
      published_at: new Date(now - 90_000).toISOString(),
      updated_at: null,
      collected_at: new Date(now - 90_000).toISOString(),
      status: "actual",
      category: "news",
      location_ids: [],
      official: false,
    },
    {
      id: "bbc_us_canada:dup",
      source_id: "bbc_us_canada",
      source_name: "BBC News US & Canada",
      title: "Cross-feed BBC story",
      summary: "US & Canada edition summary.",
      url: "https://www.bbc.com/news/shared-story/",
      published_at: new Date(now - 150_000).toISOString(),
      updated_at: null,
      collected_at: new Date(now - 150_000).toISOString(),
      status: "actual",
      category: "news",
      location_ids: [],
      official: false,
    },
  ];
  await page.addInitScript((stateValue) => {
    const original = chrome.runtime.sendMessage.bind(chrome.runtime);
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        if (message?.type === "GET_STATE") {
          return { ok: true, state: stateValue };
        }
        return original(message);
      },
    });
  }, mocked);
  await page.reload();

  const alertsTab = page.locator('[data-view="alerts"]');
  const contextTab = page.locator('[data-view="context"]');
  const allTab = page.locator('[data-view="all"]');

  // Default view is Alerts & significant: NWS + M 4.1 only.
  await expect(alertsTab).toHaveAttribute("aria-pressed", "true");
  await expect(
    page.getByRole("heading", { name: "Wind advisory for New York City" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "M 4.1 - Sample region" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "M 1.2 - Minor tremor" }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("heading", { name: "Cross-feed BBC story" }),
  ).toHaveCount(0);

  // News & context view shows minor tremor + deduplicated BBC card.
  await contextTab.click();
  await expect(contextTab).toHaveAttribute("aria-pressed", "true");
  await expect(
    page.getByRole("heading", { name: "M 1.2 - Minor tremor" }),
  ).toBeVisible();
  const dedupCards = page.locator(".event-card").filter({
    has: page.getByRole("heading", { name: "Cross-feed BBC story" }),
  });
  await expect(dedupCards).toHaveCount(1);
  await expect(dedupCards.locator(".event-source")).toHaveText(
    "BBC News World · BBC News US & Canada",
  );

  // All (raw) view shows all 5 items uncollapsed.
  await allTab.click();
  await expect(allTab).toHaveAttribute("aria-pressed", "true");
  await expect(page.locator(".event-card")).toHaveCount(5);
  await expect(dedupCards).toHaveCount(2);

  // Selecting Category: News from Alerts & significant switches to News & context.
  await alertsTab.click();
  await expect(alertsTab).toHaveAttribute("aria-pressed", "true");
  await page.getByLabel("Filter by category").selectOption("news");
  await expect(contextTab).toHaveAttribute("aria-pressed", "true");
  await expect(dedupCards).toHaveCount(1);
});

test("theme toggle remains functional when localStorage.setItem throws QuotaExceededError", async () => {
  const meta = page.locator('meta[name="color-scheme"]');
  const toggle = page.locator("#theme-toggle");

  await page.emulateMedia({ colorScheme: "light" });
  await page.evaluate(() => localStorage.removeItem("situareness-color-scheme"));
  await page.reload();
  await expect(meta).toHaveAttribute("content", "light dark");

  await page.evaluate(() => {
    Storage.prototype.getItem = () => null;
    Storage.prototype.setItem = () => {
      throw new DOMException("Quota exceeded", "QuotaExceededError");
    };
  });

  await toggle.click();
  await expect(meta).toHaveAttribute("content", "dark");

  await toggle.click();
  await expect(meta).toHaveAttribute("content", "light dark");

  await toggle.click();
  await expect(meta).toHaveAttribute("content", "dark");
});

test("deduplicated BBC story prefers healthy source copy so cached badge is omitted when one feed is unavailable", async () => {
  const initialState = (await send({ type: "GET_STATE" })).state;
  const mocked = structuredClone(initialState);
  const now = Date.now();
  const sharedPublishedAt = new Date(now - 120_000).toISOString();
  const earlierCollectedAt = new Date(now - 90_000).toISOString();
  const newerCollectedAt = new Date(now - 30_000).toISOString();

  const worldSource = mocked.sources.find((source) => source.id === "bbc_world");
  worldSource.status = "error";
  worldSource.last_error = "Provider returned HTTP 503.";
  worldSource.last_success_at = earlierCollectedAt;

  const usCanadaSource = mocked.sources.find(
    (source) => source.id === "bbc_us_canada",
  );
  usCanadaSource.enabled = true;
  usCanadaSource.status = "ok";
  usCanadaSource.last_error = null;
  usCanadaSource.last_success_at = newerCollectedAt;

  mocked.events = [
    {
      id: "bbc_world:shared-health",
      source_id: "bbc_world",
      source_name: "BBC News World",
      title: "Shared story with partial feed outage",
      summary: "World feed copy.",
      url: "https://www.bbc.com/news/shared-health-story",
      published_at: sharedPublishedAt,
      updated_at: null,
      collected_at: earlierCollectedAt,
      status: "actual",
      category: "news",
      location_ids: [],
      official: false,
    },
    {
      id: "bbc_us_canada:shared-health",
      source_id: "bbc_us_canada",
      source_name: "BBC News US & Canada",
      title: "Shared story with partial feed outage",
      summary: "US & Canada feed copy.",
      url: "https://www.bbc.com/news/shared-health-story/",
      published_at: sharedPublishedAt,
      updated_at: null,
      collected_at: newerCollectedAt,
      status: "actual",
      category: "news",
      location_ids: [],
      official: false,
    },
  ];

  await page.addInitScript((stateValue) => {
    const original = chrome.runtime.sendMessage.bind(chrome.runtime);
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        if (message?.type === "GET_STATE") {
          return { ok: true, state: stateValue };
        }
        return original(message);
      },
    });
  }, mocked);
  await page.reload();

  const contextTab = page.locator('[data-view="context"]');
  await contextTab.click();
  await expect(contextTab).toHaveAttribute("aria-pressed", "true");

  const card = page.locator(".event-card").filter({
    has: page.getByRole("heading", {
      name: "Shared story with partial feed outage",
    }),
  });
  await expect(card).toHaveCount(1);
  await expect(card.locator(".event-source")).toHaveText(
    "BBC News US & Canada · BBC News World",
  );
  await expect(card.getByText("Cached · source unavailable")).toHaveCount(0);
});

test("S1/S2: displays proposed gaps, accessible settings tabs, locality preset switch, awareness filters, and permission denial feedback", async () => {
  await expect(page.locator("#gap-list")).toContainText("Notify NYC");
  await expect(page.locator("#gap-list")).toContainText("Unsupported · proposed");

  await page.getByRole("button", { name: "Open settings" }).click();
  const dialog = page.locator("#settings-dialog");
  await expect(dialog).toBeVisible();

  // Switch primary NYC preset to Chicago, keeping Washington, DC intact
  await dialog.locator("#locality-preset").selectOption("chicago_sample");
  await dialog.getByRole("button", { name: "Switch primary sample" }).click();
  await expect(dialog.locator("#location-editor")).toContainText("State: IL");
  await expect(dialog.locator("#location-editor")).toContainText("NWS Zones: ILZ103");
  await expect(dialog.locator("#location-editor")).toContainText("State: DC");

  // Navigate to Coverage & skill tab via keyboard ArrowRight
  const placesTab = dialog.getByRole("tab", { name: "Places & sources" });
  await placesTab.focus();
  await page.keyboard.press("ArrowRight");
  const coverageTab = dialog.getByRole("tab", { name: "Coverage & skill" });
  await expect(coverageTab).toHaveAttribute("aria-selected", "true");
  await expect(dialog.locator("#coverage-matrix")).toContainText("Chicago, IL (IL)");
  await expect(dialog.locator("#coverage-matrix")).toContainText("local_emergency: uncovered");
  await expect(dialog.locator("#skill-prompt-output")).toHaveValue(/Chicago, IL/);
  await expect(dialog.locator("#skill-prompt-output")).toHaveValue(/v0\.1\.0/);

  // Navigate to Filters & permissions tab and raise minimum magnitude to 6.0 + mock denied permission
  await page.keyboard.press("ArrowRight");
  const filtersTab = dialog.getByRole("tab", { name: "Filters & permissions" });
  await expect(filtersTab).toHaveAttribute("aria-selected", "true");
  await dialog.locator("#filter-usgs-min-mag").fill("6.0");

  await page.evaluate(() => {
    window.__origPermRequest = chrome.permissions?.request;
    if (!chrome.permissions) chrome.permissions = {};
    chrome.permissions.request = async () => false;
  });
  await dialog
    .locator('#permission-list [data-origin-url*="swpc.noaa.gov"]')
    .click();
  await expect(dialog.locator("#permission-feedback")).toContainText("denied");

  await dialog.getByRole("button", { name: "Save settings" }).click();
  await expect(dialog).not.toBeVisible();
  await expect(page.locator("#place-list")).toContainText("Chicago, IL");
  await expect(page.locator("#place-list")).toContainText("Washington, DC");
  await expect(page.locator("#gap-list")).not.toContainText("Notify NYC");
  await expect(page.locator("#gap-list")).toContainText("Alert DC");
  await expect(page.locator("#feed-subtitle")).toContainText("M 6.0+ earthquakes");
  // M 4.1 fixture earthquake should now be filtered into News & context rather than Alerts
  await expect(
    page.locator(".event-card", { hasText: "Magnitude 4.1 earthquake" }),
  ).toHaveCount(0);
  await page.locator('[data-view="all"]').click();
  await expect(
    page.locator(".event-card", { hasText: "Magnitude 4.1 earthquake" }),
  ).toHaveCount(1);
});

test("S4/S5: offscreen parser handles Atom feeds cleanly and optional adapters stay opt-in until permissioned and enabled", async () => {
  const [offscreenHtml, offscreenJs, tsunamiXml, nhcXml, spcXml] =
    await Promise.all([
      readFile(path.resolve("extension/offscreen.html"), "utf8"),
      readFile(path.resolve("extension/offscreen.js"), "utf8"),
      readFile(path.resolve("tests/fixtures/sources/tsunami-atom.xml"), "utf8"),
      readFile(path.resolve("tests/fixtures/sources/nhc-atlantic.xml"), "utf8"),
      readFile(path.resolve("tests/fixtures/sources/spc-watches.xml"), "utf8"),
    ]);

  const capRssSample = `<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0" xmlns:cap="urn:oasis:names:tc:emergency:cap:1.2" xmlns:georss="http://www.georss.org/georss">
      <channel>
        <title>Notify NYC CAP RSS Feed</title>
        <item>
          <guid>nyc-cap-1</guid>
          <title>Evacuation Warning: Manhattan</title>
          <link>https://a858-nycnotify.nyc.gov/notifynyc/1</link>
          <description>Exercise CAP RSS test item.</description>
          <pubDate>Thu, 10 Dec 2026 23:15:00 GMT</pubDate>
          <cap:expires>2026-12-11T01:00:00Z</cap:expires>
          <cap:status>Exercise</cap:status>
          <cap:msgType>Alert</cap:msgType>
          <georss:point>40.7128 -74.006</georss:point>
        </item>
      </channel>
    </rss>`;

  const parserPage = await context.newPage();
  await parserPage.route("https://offscreen-test.local/**", async (route) => {
    const url = route.request().url();
    if (url.endsWith("/offscreen.js")) {
      return route.fulfill({
        status: 200,
        contentType: "application/javascript",
        body: offscreenJs,
      });
    }
    return route.fulfill({
      status: 200,
      contentType: "text/html",
      body: offscreenHtml,
    });
  });
  await parserPage.addInitScript(() => {
    window.__offscreenListeners = [];
    window.chrome = {
      runtime: {
        id: "test-offscreen-id",
        onMessage: {
          addListener(fn) {
            window.__offscreenListeners.push(fn);
          },
        },
      },
    };
  });
  await parserPage.goto("https://offscreen-test.local/offscreen.html");
  const parseResults = await parserPage.evaluate(
    ({ tsunami, nhc, spc, capRss }) => {
      const invoke = (text, senderId = "test-offscreen-id") => {
        let response;
        let called = false;
        for (const listener of window.__offscreenListeners) {
          listener(
            { type: "PARSE_RSS_INTERNAL", text },
            { id: senderId },
            (res) => {
              called = true;
              response = res;
            },
          );
        }
        return { called, response };
      };
      return {
        listenerCount: window.__offscreenListeners.length,
        tsunami: invoke(tsunami),
        nhc: invoke(nhc),
        spc: invoke(spc),
        capRss: invoke(capRss),
        invalid: invoke("<rss><unclosed>"),
        untrusted: invoke(nhc, "wrong-extension-id"),
      };
    },
    { tsunami: tsunamiXml, nhc: nhcXml, spc: spcXml, capRss: capRssSample },
  );
  await parserPage.close();

  expect(parseResults.listenerCount).toBe(1);
  expect(parseResults.tsunami.response).toMatchObject({
    ok: true,
    items_available: 1,
  });
  expect(parseResults.tsunami.response.items[0]).toMatchObject({
    id: "urn:uuid:eba5f328-c9bf-4ef2-8eda-4e1dbb5e3051",
    url: "https://www.tsunami.gov/events/PAAQ/2026/12/08/tpqz38/1/WEAK53/WEAK53.txt",
    title: "60 miles SE of Buldir I., Alaska",
    published_at: "2026-12-08T22:21:59Z",
    updated_at: "2026-12-08T22:21:59Z",
    feed_title: "Tsunami Information Statement Number 1",
    geometry: { type: "Point", coordinates: [176.4, 51.5] },
  });
  expect(parseResults.tsunami.response.items[0].summary).toContain(
    "Category: Information",
  );

  expect(parseResults.nhc.response.ok).toBe(true);
  expect(parseResults.nhc.response.items[0]).toMatchObject({
    feed_title: "NHC Atlantic",
    title:
      "The Atlantic hurricane season runs from June 1st through November 30th.",
    published_at: "Thu, 10 Dec 2026 23:10:07 GMT",
    updated_at: null,
  });

  expect(parseResults.spc.response.ok).toBe(true);
  expect(parseResults.spc.response.items[0]).toMatchObject({
    feed_title: "SPC Tornado/Severe Thunderstorm Watches",
    title: "SPC - No watches are valid as of Mon Dec  7 07:02:01 UTC 2026",
    published_at: "Mon, 07 Dec 2026 07:01:05 +0000",
  });

  expect(parseResults.capRss.response.ok).toBe(true);
  expect(parseResults.capRss.response.items[0]).toMatchObject({
    id: "nyc-cap-1",
    title: "Evacuation Warning: Manhattan",
    expires_at: "2026-12-11T01:00:00Z",
    cap_status: "Exercise",
    cap_msg_type: "Alert",
    geometry: { type: "Point", coordinates: [-74.006, 40.7128] },
  });
  expect(parseResults.invalid.response).toEqual({
    ok: false,
    error: "Invalid feed response.",
  });
  expect(parseResults.untrusted.called).toBe(false);

  await expect(page.locator("#gap-list")).toContainText("Optional · disabled");
  await page.getByRole("button", { name: "Open settings" }).click();
  const dialog = page.locator("#settings-dialog");
  await expect(dialog).toBeVisible();
  await expect(
    dialog.locator('#source-editor [data-source-enabled="noaa_swpc_alerts"]'),
  ).not.toBeChecked();
  await expect(
    dialog.locator('#source-editor [data-source-enabled="notify_nyc"]'),
  ).not.toBeChecked();
  await dialog.getByRole("tab", { name: "Filters & permissions" }).click();
  await expect(dialog.locator("#permission-list")).toContainText(
    "https://feeds.everbridge.net/*",
  );

  await page.evaluate(() => {
    let granted = false;
    if (!chrome.permissions) chrome.permissions = {};
    chrome.permissions.contains = async () => granted;
    chrome.permissions.request = async () => {
      granted = true;
      return true;
    };
  });
  await dialog
    .locator('#permission-list [data-origin-url*="feeds.everbridge.net"]')
    .click();
  await expect(dialog.locator("#permission-feedback")).toContainText(
    /Granted optional access for https:\/\/feeds\.everbridge\.net\/\*/,
  );

  await dialog.getByRole("tab", { name: "Places & sources" }).click();
  await dialog
    .locator('#source-editor [data-source-enabled="notify_nyc"]')
    .check();
  await dialog.getByRole("button", { name: "Save settings" }).click();
  await expect(dialog).not.toBeVisible();

  const updatedState = (await send({ type: "GET_STATE" })).state;
  expect(
    updatedState.config.sources.find((s) => s.id === "notify_nyc")?.enabled,
  ).toBe(true);
  expect(
    updatedState.config.source_registry.entries.find(
      (e) => e.id === "notify_nyc",
    )?.location_ids,
  ).toEqual(["nyc_sample"]);
});

test("S6: HA health fieldset saves redacted local bridge, updates HA status pill on healthy/degraded, and keeps LIVE ACTIONS OFF", async () => {
  const token = "placeholder-room-ha-token-123456";
  await expect(page.locator("#ha-pill")).toHaveText("HA not connected");
  await expect(page.locator(".mode-pill")).toHaveText("LIVE ACTIONS OFF");

  await page.getByRole("button", { name: "Open settings" }).click();
  const dialog = page.locator("#settings-dialog");
  await dialog.getByRole("tab", { name: "Filters & permissions" }).click();

  const fieldset = dialog.locator("#ha-bridge-fieldset");
  await expect(fieldset).toBeVisible();
  await expect(fieldset).toContainText("Home Assistant health (read-only)");
  await expect(fieldset).toContainText("Credentials stay in this browser only");
  await expect(fieldset.locator("#ha-token")).toHaveAttribute(
    "type",
    "password",
  );
  await expect(fieldset.locator("#ha-token")).toHaveAttribute(
    "autocomplete",
    "off",
  );

  await page.evaluate(() => {
    if (!chrome.permissions) chrome.permissions = {};
    chrome.permissions.request = async ({ origins }) =>
      origins?.[0] === "https://ha.example.com/*";
    chrome.permissions.contains = async ({ origins }) =>
      origins?.[0] === "https://ha.example.com/*";
  });

  await fieldset.locator("#ha-enabled").check();
  await fieldset.locator("#ha-base-url").fill("https://ha.example.com");
  await fieldset
    .locator("#ha-entity-id")
    .fill("sensor.situareness_monitoring");
  await fieldset.locator("#ha-token").fill(token);

  await fieldset
    .getByRole("button", { name: "Grant HA host permission" })
    .click();
  await expect(fieldset.locator("#ha-bridge-feedback")).toContainText(
    "https://ha.example.com/*",
  );

  await fieldset.getByRole("button", { name: "Save HA bridge" }).click();
  await expect(fieldset.locator("#ha-bridge-summary")).toContainText(
    "Token: configured (local, redacted)",
  );
  await expect(fieldset.locator("#ha-token")).toHaveValue("");
  expect(await page.content()).not.toContain(token);
  const exported = await send({ type: "GET_STATE" });
  expect(JSON.stringify(exported.state)).not.toContain(token);

  await page.evaluate(() => {
    const original = chrome.runtime.sendMessage.bind(chrome.runtime);
    window.__mockHaHealth = {
      status: "healthy",
      configured: true,
      checked_at: new Date().toISOString(),
      ha_live: false,
      active_count: 2,
      degraded: false,
      degraded_reason: null,
      maintenance_status: "ok",
      last_success: new Date().toISOString(),
      expired_unsent: 0,
      acknowledged_count: 1,
      active_silences_count: 0,
      error: null,
    };
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        if (message?.type === "CHECK_HA_HEALTH") {
          const base = await original({ type: "GET_STATE" });
          base.state.ha = window.__mockHaHealth;
          return {
            ok: true,
            bridge: {
              enabled: true,
              base_url: "https://ha.example.com",
              entity_id: "sensor.situareness_monitoring",
              token_configured: true,
            },
            ha: window.__mockHaHealth,
            permission_granted: true,
            state: base.state,
          };
        }
        const res = await original(message);
        if (message?.type === "GET_STATE" && res?.ok) {
          res.state.ha = window.__mockHaHealth;
        }
        return res;
      },
    });
  });

  await fieldset.getByRole("button", { name: "Check HA health" }).click();
  await expect(page.locator("#ha-pill")).toHaveText("HA healthy");
  await expect(page.locator("#ha-status")).toContainText(
    "Home Assistant healthy",
  );
  await expect(page.locator(".mode-pill")).toHaveText("LIVE ACTIONS OFF");

  await page.evaluate(() => {
    window.__mockHaHealth = {
      status: "degraded",
      configured: true,
      checked_at: new Date().toISOString(),
      ha_live: false,
      active_count: 0,
      degraded: true,
      degraded_reason: "outbox_overflow",
      maintenance_status: "stale",
      last_success: new Date(Date.now() - 20 * 60_000).toISOString(),
      expired_unsent: 1,
      acknowledged_count: 0,
      active_silences_count: 0,
      error: null,
    };
  });

  await fieldset.getByRole("button", { name: "Check HA health" }).click();
  await expect(page.locator("#ha-pill")).toHaveText("HA degraded");
  await expect(page.locator("#ha-status")).toContainText(
    "Home Assistant degraded",
  );
  await expect(page.locator(".mode-pill")).toHaveText("LIVE ACTIONS OFF");

  await page.evaluate(async (haToken) => {
    const { fetchHaHealth } = await import(
      chrome.runtime.getURL("lib/ha-bridge.js")
    );
    window.__mockHaHealth = await fetchHaHealth(
      {
        enabled: true,
        base_url: "https://ha.example.com",
        entity_id: "sensor.situareness_monitoring",
        token: haToken,
      },
      {
        hasPermission: async () => true,
        fetchImpl: async () =>
          new Response(JSON.stringify({ state: "unavailable", attributes: {} }), {
            status: 200,
            headers: { "content-type": "application/json" },
          }),
      },
    );
  }, token);

  await fieldset.getByRole("button", { name: "Check HA health" }).click();
  await expect(page.locator("#ha-pill")).toHaveText("HA degraded");
  await expect(page.locator("#ha-status")).toContainText(
    "Home Assistant degraded",
  );
  await expect(page.locator("#ha-status")).toContainText("sensor_unavailable");
  await expect(page.locator(".mode-pill")).toHaveText("LIVE ACTIONS OFF");

  await dialog.getByRole("button", { name: "Close settings" }).click();
  await expect(page.locator("#ha-pill")).toHaveText("HA degraded");
  await expect(page.locator(".mode-pill")).toHaveText("LIVE ACTIONS OFF");

  await page.evaluate(() => {
    const prev = chrome.runtime.sendMessage.bind(chrome.runtime);
    window.__haBridgeInFlight = false;
    let release;
    const gate = new Promise((resolve) => {
      release = resolve;
    });
    window.__resolveHaBridge = release;
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        if (message?.type === "GET_HA_BRIDGE") {
          window.__haBridgeInFlight = true;
          await gate;
          const res = await prev(message);
          if (res?.ok) res.ha = window.__mockHaHealth;
          return res;
        }
        return prev(message);
      },
    });
  });

  await page.getByRole("button", { name: "Open settings" }).click();
  await dialog.getByRole("tab", { name: "Filters & permissions" }).click();
  await page.waitForFunction(() => window.__haBridgeInFlight === true);
  await fieldset.locator("#ha-base-url").fill("https://ha-draft.example.com");
  await page.evaluate(() => window.__resolveHaBridge());
  await expect(fieldset.locator("#ha-bridge-summary")).toContainText(
    "Host permission: not granted · Status: HA degraded",
  );
  await expect(fieldset.locator("#ha-base-url")).toHaveValue(
    "https://ha-draft.example.com",
  );
});
