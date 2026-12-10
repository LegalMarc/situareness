import assert from "node:assert/strict";
import { writeFile, readFile } from "node:fs/promises";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { collectSource } from "../extension/lib/collector.js";
import { describeSourceState } from "../extension/lib/freshness.js";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const defaults = JSON.parse(
  await readFile(path.join(root, "extension/defaults/config.json"), "utf8"),
);

async function parseRssQuick(xml) {
  const items = [];
  const matches = xml.matchAll(/<item\b[\s\S]*?<\/item>/gi);
  for (const [block] of matches) {
    const tag = (name) => {
      const m = block.match(new RegExp(`<${name}[^>]*>([\\s\\S]*?)<\\/${name}>`, "i"));
      return m ? m[1].replace(/<!\[CDATA\[([\s\S]*?)\]\]>/g, "$1").trim() : null;
    };
    const link = tag("link") || tag("guid");
    const title = tag("title");
    if (link || title) {
      items.push({
        id: tag("guid") || link,
        title: title || "Untitled",
        summary: tag("description"),
        url: link,
        published_at: tag("pubDate"),
        updated_at: null,
      });
    }
  }
  return { items: items.slice(0, 200), items_available: items.length };
}

const startedAt = new Date().toISOString();
const measurements = [];

for (const source of defaults.sources) {
  const result = await collectSource(source, null, {
    parseRss: parseRssQuick,
    locations: defaults.locations,
  });
  assert.equal(result.source.status, "ok", `${source.id} fetch failed: ${result.source.last_error}`);
  const stateSummary = describeSourceState(result.source);
  const delays = (result.events || [])
    .map((ev) => ev.issuance_to_first_seen_ms)
    .filter((v) => typeof v === "number" && Number.isFinite(v));
  const skewCount = (result.events || []).filter(
    (ev) => ev.timestamp_flags?.clock_skew,
  ).length;
  const unparseableCount = (result.events || []).filter(
    (ev) => ev.timestamp_flags?.unparseable_source_time,
  ).length;
  measurements.push({
    id: source.id,
    kind: source.kind,
    status: result.source.status,
    state_label: stateSummary.label,
    collection_duration_ms: result.source.collection_duration_ms,
    http_meta: result.source.http_meta,
    event_count: result.source.event_count,
    items_available: result.source.items_available,
    truncated: result.source.truncated,
    measured_nws_delay_samples: source.kind === "nws" ? delays.length : 0,
    min_issuance_to_first_seen_ms: delays.length ? Math.min(...delays) : null,
    median_issuance_to_first_seen_ms: delays.length
      ? delays.sort((a, b) => a - b)[Math.floor(delays.length / 2)]
      : null,
    issuance_delay_note:
      source.kind === "usgs"
        ? "Unknown (scientific origin/update timestamps preserved; never substituted for issuance time)"
        : source.kind === "nws"
          ? "Measured from CAP sent to first_seen_at when present and non-skewed"
          : "Secondary RSS pubDate; not an official warning issuance benchmark",
    clock_skew_events: skewCount,
    unparseable_events: unparseableCount,
  });
}

const finishedAt = new Date().toISOString();
const output = {
  started_at: startedAt,
  finished_at: finishedAt,
  sample_count_per_source: 1,
  limitations: [
    "Single bounded read-only sample window; not an earliest-source ranking.",
    "HTTP Age/Date/Cache-Control reflect edge CDN responses at collection time.",
    "USGS origin and revision times reflect scientific analysis rather than publication delay.",
  ],
  measurements,
};

console.log(JSON.stringify(output, null, 2));

if (process.argv.includes("--write-doc")) {
  const rows = measurements
    .map(
      (m) =>
        `| \`${m.id}\` | ${m.state_label} | ${m.collection_duration_ms ?? "n/a"} ms | ${m.http_meta?.status ?? "n/a"} | ${m.http_meta?.age_seconds ?? "n/a"} | \`${m.http_meta?.cache_control ?? "none"}\` | ${m.event_count} | ${m.issuance_delay_note} |`,
    )
    .join("\n");
  const md = `# Observational freshness measurement report

Sample window: \`${startedAt}\` to \`${finishedAt}\` (1 bounded anonymous read-only poll per bundled source via \`node tools/measure-freshness.mjs\`).

## Observed source measurements

| Source ID | State summary | Collection duration | HTTP status | HTTP \`Age\` (s) | HTTP \`Cache-Control\` | Items | Issuance / timing note |
| --- | --- | --- | --- | --- | --- | --- | --- |
${rows}

## Methodology and limitations

- This report records empirical transport and HTTP cache observations for a single read-only sample window and makes **no claim** of earliest-source superiority across hazards.
- For NWS alerts, \`issuance_to_first_seen_ms\` is computed only when \`issued_at\` (\`properties.sent\`) is valid and does not indicate future clock skew.
- For USGS earthquakes, \`event_origin_at\` and \`source_updated_at\` are stored separately; \`issued_at\` remains \`null\` and \`timestamp_flags.issuance_delay_unknown\` remains \`true\` because earthquake occurrence time is not publication delay.
- \`HTTP Date\` clock-skew detection compares the response \`Date\` header against the local collection clock (flagging differences over 60 seconds).
`;
  await writeFile(path.join(root, "docs/reports/FRESHNESS.md"), md, "utf8");
}
