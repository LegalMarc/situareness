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

test("v2 triage strip, pinned LEVEL 1 banner, provenance pills, lag readout, CAP XML modal, and Zoom Polygon", async () => {
  const initialState = (await send({ type: "GET_STATE" })).state;
  const mocked = structuredClone(initialState);
  const now = Date.now();
  const iso = (deltaMs) => new Date(now - deltaMs).toISOString();

  mocked.events = [
    {
      id: "nws:tornado-nyc",
      source_id: "nws",
      source_name: "National Weather Service alerts",
      title: "Tornado Warning for New York County",
      summary: "Take shelter immediately.",
      url: "https://api.weather.gov/alerts/tornado-nyc",
      published_at: iso(25_000),
      collected_at: iso(5_000),
      status: "actual",
      category: "weather",
      severity: "Extreme",
      severity_level: 1,
      provenance_role: "originator",
      official: true,
      location_ids: ["nyc_sample"],
      awareness_lifecycle: "current",
      cap_xml: "<alert><identifier>NWS-TORNADO-1</identifier><event>Tornado Warning</event></alert>",
      freshness: {
        event_origin_at: iso(25_000),
        issued_at: iso(20_000),
        fetched_at: iso(5_000),
        http_age_seconds: 3,
        collection_duration_ms: 210,
      },
      geometry: {
        type: "Polygon",
        coordinates: [
          [
            [-74.02, 40.7],
            [-73.93, 40.7],
            [-73.93, 40.8],
            [-74.02, 40.7],
          ],
        ],
      },
    },
    {
      id: "osint:unverified-l1",
      source_id: "osint_feed",
      source_name: "OSINT Estimator",
      title: "Unverified OSINT report",
      summary: "Must not trigger primary L1 banner.",
      published_at: iso(40_000),
      collected_at: iso(10_000),
      status: "actual",
      category: "weather",
      severity_level: 1,
      provenance_role: "osint_estimate",
      official: false,
      location_ids: ["nyc_sample"],
    },
    {
      id: "rf:stt-1",
      source_id: "noaa_wr_rf",
      source_name: "NOAA Weather Radio STT",
      title: "Auto-transcribed weather broadcast",
      summary: "Verify audio before acting.",
      published_at: iso(60_000),
      collected_at: iso(15_000),
      status: "actual",
      category: "weather",
      severity_level: 3,
      provenance_role: "auto_stt",
      official: false,
      location_ids: ["washington_dc_sample"],
    },
    {
      id: "fema:ipaws-l2",
      source_id: "ipaws",
      source_name: "IPAWS Relay",
      title: "Regional grid precursor advisory",
      summary: "Elevated monitoring.",
      published_at: iso(90_000),
      collected_at: iso(20_000),
      status: "actual",
      category: "weather",
      severity_level: 2,
      provenance_role: "authorized_distributor",
      official: true,
      location_ids: ["washington_dc_sample"],
    },
  ];

  await page.addInitScript((stateValue) => {
    const original = chrome.runtime.sendMessage.bind(chrome.runtime);
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        if (message?.type === "GET_STATE") return { ok: true, state: stateValue };
        return original(message);
      },
    });
  }, mocked);
  await page.reload();

  // Standalone telemetry bar hides HA pill
  await expect(page.locator("#telemetry-mode")).toHaveText("STANDALONE");
  await expect(page.locator("#ha-pill")).toBeHidden();

  // Pinned LEVEL 1 banner shows ONLY primary originator L1, not osint_estimate
  const banner = page.locator("#l1-banner");
  await expect(banner).toBeVisible();
  await expect(banner).toContainText("LEVEL 1: IMMEDIATE PROTECTIVE ACTION");
  await expect(banner).toContainText("ORIGINATOR · Tornado Warning for New York County");
  await expect(banner).not.toContainText("Unverified OSINT report");

  // Triage strip counts
  await expect(page.locator('[data-level-count="1"]')).toHaveText("2");
  await expect(page.locator('[data-level-count="2"]')).toHaveText("1");
  await expect(page.locator('[data-level-count="3"]')).toHaveText("1");

  // Provenance pills & lag readout on cards
  const l1Card = page.locator(".event-card").filter({
    has: page.getByRole("heading", { name: "Tornado Warning for New York County" }),
  });
  await expect(l1Card.locator(".level-pill")).toHaveText("LEVEL 1: IMMEDIATE PROTECTIVE ACTION");
  await expect(l1Card.locator(".prov-pill")).toHaveText("ORIGINATOR");
  await expect(l1Card.locator(".lag-readout")).toContainText("Lag 20 s");
  await expect(page.locator(".prov-pill", { hasText: "OSINT_EST" })).toBeVisible();
  await expect(page.locator(".prov-pill", { hasText: "[AUTO STT · UNVERIFIED]" })).toBeVisible();
  await expect(page.locator(".prov-pill", { hasText: "AUTH_DIST" })).toBeVisible();

  // [View CAP XML] modal
  await l1Card.getByRole("button", { name: "[View CAP XML]" }).click();
  await expect(page.locator("#cap-dialog")).toBeVisible();
  await expect(page.locator("#cap-body")).toContainText("<identifier>NWS-TORNADO-1</identifier>");
  await page.locator("#close-cap").click();
  await expect(page.locator("#cap-dialog")).toBeHidden();

  // [Zoom Polygon] switches to Tactical Map and focuses polygon
  await l1Card.getByRole("button", { name: "[Zoom Polygon]" }).click();
  await expect(page.locator("#map-panel")).toBeVisible();
  await expect(page.locator('[data-testid="map-privacy-pill"]')).toHaveText(
    "Local PMTiles Basemap · Outbound Capped z9, 3×3 Ring",
  );
  for (const layer of ["mrms", "polygons", "outages", "cameras", "goes", "adsb", "ais"]) {
    await expect(page.locator(`input[data-layer="${layer}"]`)).toBeVisible();
  }
});

test("v2 inspector shows KPIs, PARSER_BROKEN banner, table filters, Probe All, and Dual-SDR RF/STT audio", async () => {
  const initialState = (await send({ type: "GET_STATE" })).state;
  const mockedState = structuredClone(initialState);
  mockedState.ha = { status: "shadow" };

  const mockedInspector = {
    ok: true,
    sources: [
      { id: "nws", name: "National Weather Service alerts", status: "ok", enabled: true, pull_lag_ms: 4200, last_success_at: new Date().toISOString() },
    ],
    part_b_sources: [
      {
        id: "fedwire",
        name: "Fedwire Status",
        status: "PARSER_BROKEN",
        quarantined: true,
        consecutive_canary_failures: 2,
        broken_selector: "serviceStatus / Fedwire",
        stale_snapshot: [{ id: "fw-1" }],
      },
      {
        id: "noaa_wr_rf",
        name: "NOAA Weather Radio STT",
        status: "ok",
        provenance_role: "auto_stt",
        push_lag_ms: 950,
        last_success_at: new Date().toISOString(),
      },
    ],
    coverage: [
      { id: "nws", provenance_role: "originator" },
      { id: "fedwire", provenance_role: "originator" },
      { id: "noaa_wr_rf", provenance_role: "auto_stt" },
    ],
    appliance: {
      enabled: true,
      paired: true,
      base_url: "http://situareness.local:8443",
      paired_at: new Date().toISOString(),
      last_health: {
        ram_used_pct: 38,
        cpu_temp_c: 49,
        uptime_s: 93_600,
        emmc_wear_pct: 8,
        rauc_slot: "A",
        rauc_status: "good",
        rf: {
          sdr: [
            { id: "sdr0", lock: true, drops: 0, ppm: 0.3, snr_db: 21 },
            { id: "sdr1", lock: true, drops: 1, ppm: -0.2, snr_db: 18 },
          ],
          clips: [
            {
              id: "clip-1",
              url: "http://situareness.local:8443/api/v1/rf/clips/clip-1.opus",
              transcript: "Test broadcast for New York City",
            },
          ],
        },
      },
    },
    map_layers: {
      cameras: [
        {
          id: "cam-nyc-1",
          name: "Midtown Traffic Cam",
          lat: 40.75,
          lon: -73.98,
          snapshot_at: new Date().toISOString(),
        },
      ],
    },
  };

  await page.addInitScript(({ stateValue, inspectorValue }) => {
    window.__probeCount = 0;
    const original = chrome.runtime.sendMessage.bind(chrome.runtime);
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        if (message?.type === "GET_STATE") return { ok: true, state: stateValue };
        if (message?.type === "GET_INSPECTOR_STATE") return inspectorValue;
        if (message?.type === "PROBE_SOURCES") {
          window.__probeCount += 1;
          return { ok: true, results: [], state: stateValue };
        }
        return original(message);
      },
    });
  }, { stateValue: mockedState, inspectorValue: mockedInspector });
  await page.reload();

  // Connected LAN appliance telemetry bar + HA pill
  await expect(page.locator("#telemetry-mode")).toHaveText("LAN APPLIANCE");
  await expect(page.locator("#telemetry-ram")).toHaveText("RAM 38%");
  await expect(page.locator("#telemetry-temp")).toHaveText("Temp 49°C");
  await expect(page.locator("#telemetry-uptime")).toHaveText("Uptime 1d 2h");
  await expect(page.locator("#sdr-pill")).toHaveText("SDR 2/2 LOCK");
  await expect(page.locator("#ha-pill")).toBeVisible();
  await expect(page.locator("#ha-pill")).toContainText("read-only");

  // Switch to Source Health Inspector
  await page.locator('[data-room-view="inspector"]').click();
  await expect(page.locator("#inspector-panel")).toBeVisible();

  // Crimson PARSER_BROKEN banner
  const brokenBanner = page.locator(".parser-broken-banner");
  await expect(brokenBanner).toBeVisible();
  await expect(brokenBanner).toContainText("PARSER_BROKEN · Fedwire Status");
  await expect(brokenBanner).toContainText("serviceStatus / Fedwire");
  await expect(brokenBanner).toContainText("Preserved STALE snapshot: 1 item");

  // 4 KPI cards
  await expect(page.locator(".kpi-card")).toHaveCount(4);
  await expect(page.locator(".kpi-grid")).toContainText("2/2 locked");
  await expect(page.locator(".kpi-grid")).toContainText("8% wear");

  // Source table filters
  await expect(page.locator(".source-table tbody tr")).toHaveCount(3);
  await page.locator('.source-filters [data-filter="errors"]').click();
  await expect(page.locator(".source-table tbody tr")).toHaveCount(1);
  await page.locator('.source-filters [data-filter="rf"]').click();
  await expect(page.locator(".source-table tbody tr")).toHaveCount(1);
  await page.locator('.source-filters [data-filter="plane2"]').click();
  await expect(page.locator(".source-table tbody tr")).toHaveCount(1);

  // Probe All wired to PROBE_SOURCES
  await page.locator("#probe-all-button").click();
  await expect.poll(() => page.evaluate(() => window.__probeCount)).toBe(1);

  // Dual-SDR RF/STT strip + HTML5 <audio> Opus player with [AUTO STT · UNVERIFIED]
  const rfStrip = page.locator(".rf-strip");
  await expect(rfStrip).toContainText("sdr0");
  await expect(rfStrip).toContainText("[AUTO STT · UNVERIFIED]");
  await expect(rfStrip.locator("audio source")).toHaveAttribute(
    "type",
    "audio/ogg; codecs=opus",
  );
});

test("v2 settings location-oriented setup invalidates stale associations and supports host permissions and appliance pairing", async () => {
  await page.addInitScript(() => {
    window.__recordedMessages = [];
    const original = chrome.runtime.sendMessage.bind(chrome.runtime);
    Object.defineProperty(chrome.runtime, "sendMessage", {
      configurable: true,
      value: async (message) => {
        if (
          message?.type === "REQUEST_HOST_PERMISSIONS" ||
          message?.type === "PAIR_APPLIANCE"
        ) {
          window.__recordedMessages.push(message);
          if (message.type === "REQUEST_HOST_PERMISSIONS")
            return { ok: true, granted: true, origins: message.origins };
          return {
            ok: true,
            appliance: {
              enabled: true,
              paired: true,
              base_url: message.base_url,
              paired_at: new Date().toISOString(),
            },
          };
        }
        return original(message);
      },
    });
  });
  await page.reload();

  await page.locator("#settings-button").click();
  const dialog = page.locator("#settings-dialog");
  await expect(dialog).toBeVisible();

  // Fill NWS zone, SAME, and evacuation zone for NYC, then change county FIPS
  const nycGroup = dialog.locator('[data-setup-place="nyc_sample"]');
  await nycGroup.locator('[data-ns="nws_zone"]').fill("NYZ072");
  await nycGroup.locator('[data-ns="same"]').fill("036061");
  await nycGroup.locator('[data-ns="evac_zone"]').fill("Zone 1");

  // Save and reopen so baseline has saved associations
  await page.locator("#save-settings").click();
  await expect(dialog).toBeHidden();
  await page.locator("#settings-button").click();
  await expect(dialog).toBeVisible();

  // Change Census county FIPS -> stale-association invalidation clears zone/SAME/evac
  await nycGroup.locator('[data-ns="census_county"]').fill("36047");
  await expect(nycGroup.locator('[data-ns="nws_zone"]')).toHaveValue("");
  await expect(nycGroup.locator('[data-ns="same"]')).toHaveValue("");
  await expect(nycGroup.locator('[data-ns="evac_zone"]')).toHaveValue("");
  await expect(nycGroup.locator('[data-stale-note="nyc_sample"]')).toContainText(
    "County changed: cleared",
  );

  // Companion-skill prompt generator
  await dialog.locator("#companion-prompt-button").click();
  await expect(dialog.locator("#companion-prompt")).toBeVisible();
  await expect(dialog.locator("#companion-prompt")).toHaveValue(
    /New York City, NY/,
  );

  // Dynamic optional_host_permissions request + LAN appliance pairing
  await dialog.locator("#appliance-url").fill("http://situareness.local:8443");
  await dialog.locator("#grant-permission-button").click();
  await expect(dialog.locator("#appliance-message")).toContainText(
    "Access granted for http://situareness.local/*",
  );

  await dialog.locator("#appliance-pin").fill("654321");
  await dialog.locator("#pair-button").click();
  await expect(dialog.locator("#appliance-message")).toContainText("Paired.");

  const recorded = await page.evaluate(() => window.__recordedMessages);
  expect(recorded).toEqual([
    {
      type: "REQUEST_HOST_PERMISSIONS",
      origins: ["http://situareness.local/*"],
    },
    {
      type: "PAIR_APPLIANCE",
      base_url: "http://situareness.local:8443",
      pin: "654321",
    },
  ]);
});
