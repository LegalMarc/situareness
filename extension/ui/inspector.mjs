// UX-005: Source Health, Multi-Stage Latency, RF Signal & Parser-Drift Inspector.
// DOM APIs + textContent only (no innerHTML).
import {
  SOURCE_FILTERS,
  filterSourceRows,
  formatDuration,
  inspectorKpis,
  parserBrokenBanners,
  provenancePill,
  relativeAge,
  safeHttpUrl,
  sourceRows,
} from "./helpers.mjs";

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

const lagText = (ms) => (ms === null || ms === undefined ? "—" : formatDuration(ms));

/**
 * createInspector(root, { onProbe }) → { render({ inspector, rf, probing, error }), setFilter, filter }
 * rf (optional, from a paired appliance): { sdr:[{id,lock,drops,ppm,snr_db}], clips:[{id,url,transcript,at}] }
 */
export function createInspector(root, { onProbe } = {}) {
  let filter = "all";
  let last = { inspector: null, rf: null, probing: false, error: null };
  root.replaceChildren();
  root.classList.add("inspector");

  const header = el("div", "inspector-header");
  const title = el("h2", "", "Source health & RF inspector");
  const probe = el("button", "button button-primary", "↻ Probe All");
  probe.type = "button";
  probe.id = "probe-all-button";
  probe.addEventListener("click", () => onProbe?.());
  header.append(title, probe);

  const banners = el("div", "parser-banners");
  banners.setAttribute("aria-live", "polite");
  const kpis = el("div", "kpi-grid");
  const filters = el("div", "source-filters");
  filters.setAttribute("role", "group");
  filters.setAttribute("aria-label", "Source table filter");
  const filterButtons = new Map();
  for (const [key, label] of SOURCE_FILTERS) {
    const b = el("button", "view-tab", label);
    b.type = "button";
    b.dataset.filter = key;
    b.addEventListener("click", () => setFilter(key));
    filterButtons.set(key, b);
    filters.append(b);
  }
  const tableWrap = el("div", "table-wrap");
  const table = el("table", "source-table");
  const caption = el("caption", "sr-only", "Source health");
  const thead = el("thead");
  const headRow = el("tr");
  for (const h of ["Source", "Role", "Status", "Latency (stacked)", "Last success", "Details"]) {
    const th = el("th", "", h);
    th.scope = "col";
    headRow.append(th);
  }
  thead.append(headRow);
  const tbody = el("tbody");
  table.append(caption, thead, tbody);
  tableWrap.append(table);
  const rfStrip = el("section", "rf-strip");
  rfStrip.setAttribute("aria-label", "Dual-SDR RF and STT diagnostics");
  root.append(header, banners, kpis, filters, tableWrap, rfStrip);

  function kpi(label, value, sub, tone = "") {
    const card = el("div", `kpi-card ${tone}`);
    card.append(el("span", "eyebrow", label), el("strong", "kpi-value", value), el("span", "muted small", sub));
    return card;
  }

  function latencyBar(row) {
    const wrap = el("div", "latency-bar");
    wrap.setAttribute("role", "img");
    const parts = [
      ["push", row.push_lag_ms, "Push lag"],
      ["pull", row.pull_lag_ms, "Pull lag"],
      ["fetch", row.fetch_ms, "Fetch"],
    ].filter(([, ms]) => Number.isFinite(ms) && ms > 0);
    const total = parts.reduce((n, [, ms]) => n + ms, 0);
    if (!total) {
      wrap.append(el("span", "muted small", "—"));
      wrap.setAttribute("aria-label", "No latency data");
      return wrap;
    }
    for (const [key, ms, name] of parts) {
      const seg = el("span", `latency-seg latency-${key}`);
      seg.style.flexGrow = String(ms);
      seg.title = `${name}: ${formatDuration(ms)}`;
      wrap.append(seg);
    }
    wrap.setAttribute("aria-label", parts.map(([, ms, name]) => `${name} ${formatDuration(ms)}`).join(", "));
    return wrap;
  }

  function renderRf(rf) {
    rfStrip.replaceChildren(el("h3", "", "Dual-SDR RF & STT diagnostics"));
    const sdrs = Array.isArray(rf?.sdr) ? rf.sdr : [];
    if (!sdrs.length) {
      rfStrip.append(el("p", "muted small", "No SDR telemetry. Pair a LAN appliance to see lock, drops and PPM; the browser-only room never receives RF."));
    } else {
      const list = el("ul", "sdr-list");
      for (const s of sdrs) {
        const locked = s.lock === true || s.locked === true;
        const li = el("li", `sdr-card ${locked ? "locked" : "unlocked"}`);
        li.append(
          el("strong", "", s.id || "SDR"),
          el("span", "pill", locked ? "LOCK" : "NO LOCK"),
          el("span", "small", `drops ${Number.isFinite(s.drops) ? s.drops : "—"} · ${Number.isFinite(s.ppm) ? `${s.ppm} PPM` : "PPM —"}${Number.isFinite(s.snr_db) ? ` · ${s.snr_db} dB SNR` : ""}`),
        );
        list.append(li);
      }
      rfStrip.append(list);
    }
    const clips = Array.isArray(rf?.clips) ? rf.clips : [];
    for (const clip of clips.slice(0, 3)) {
      const card = el("div", "clip-card");
      card.append(el("span", "prov-pill prov-stt", provenancePill("auto_stt").text));
      if (clip.transcript) card.append(el("p", "clip-transcript", clip.transcript));
      const url = safeHttpUrl(clip.url);
      if (url) {
        const audio = document.createElement("audio");
        audio.controls = true;
        audio.preload = "none";
        audio.setAttribute("aria-label", `Verify audio clip ${clip.id || ""}`);
        const source = document.createElement("source");
        source.src = url;
        source.type = "audio/ogg; codecs=opus";
        audio.append(source);
        card.append(audio);
      } else card.append(el("p", "muted small", "Opus clip unavailable."));
      rfStrip.append(card);
    }
  }

  function render(next = {}) {
    last = { ...last, ...next };
    const { inspector, rf, probing, error } = last;
    probe.disabled = Boolean(probing);
    probe.textContent = probing ? "Probing…" : "↻ Probe All";
    for (const [key, b] of filterButtons) b.setAttribute("aria-pressed", String(key === filter));

    banners.replaceChildren();
    if (error) {
      const e = el("p", "form-error", error);
      e.setAttribute("role", "alert");
      banners.append(e);
    }
    for (const b of parserBrokenBanners(inspector)) {
      const banner = el("div", "parser-broken-banner");
      banner.setAttribute("role", "alert");
      banner.append(
        el("strong", "", `PARSER_BROKEN · ${b.name}`),
        el(
          "span",
          "",
          ` Two consecutive canary failures. Broken selector: ${b.selector}. Preserved STALE snapshot: ${b.stale_snapshot_count} item${b.stale_snapshot_count === 1 ? "" : "s"}. Alerts are not treated as all-clear.`,
        ),
      );
      banners.append(banner);
    }

    const k = inspectorKpis(inspector, rf);
    kpis.replaceChildren(
      kpi("SOURCES", `${k.sources.active} active`, `${k.sources.broken} broken · ${k.sources.total} registered`, k.sources.broken ? "bad" : ""),
      kpi("LAG", `push ${lagText(k.lag.push_ms)}`, `pull ${lagText(k.lag.pull_ms)}`),
      kpi(
        "DUAL SDR",
        k.sdr.count ? `${k.sdr.locked}/${k.sdr.count} locked` : "No SDR",
        k.sdr.count ? `${k.sdr.drops} drops · PPM ${k.sdr.ppm.map((p) => (p === null ? "—" : p)).join(" / ")}` : "Standalone mode",
        k.sdr.count && k.sdr.locked < k.sdr.count ? "bad" : "",
      ),
      kpi(
        "eMMC / RAUC",
        k.storage.emmc_wear_pct === null ? "—" : `${k.storage.emmc_wear_pct}% wear`,
        k.storage.rauc_slot ? `slot ${k.storage.rauc_slot}${k.storage.rauc_status ? ` · ${k.storage.rauc_status}` : ""}` : "Appliance not paired",
      ),
    );

    const rows = filterSourceRows(sourceRows(inspector), filter);
    tbody.replaceChildren();
    if (!rows.length) {
      const tr = el("tr");
      const td = el("td", "muted", "No sources match this filter.");
      td.colSpan = 6;
      tr.append(td);
      tbody.append(tr);
    }
    for (const row of rows) {
      const tr = el("tr", row.broken ? "row-broken" : "");
      tr.dataset.sourceId = row.id;
      const nameCell = el("th", "", row.name);
      nameCell.scope = "row";
      const role = provenancePill(row.role);
      const status = el("span", `status-chip ${row.broken ? "parser-broken" : row.error ? "error" : "ok"}`, row.status);
      const details = row.broken
        ? `selector ${row.broken_selector || "unknown"} · ${row.stale_snapshot_count} stale`
        : row.gap
          ? `gated: ${row.gap}`
          : row.last_error || (row.plane2 ? "Plane 2 eligible" : "");
      const cells = [el("td"), el("td"), el("td"), el("td"), el("td", "", row.last_success_at ? relativeAge(row.last_success_at) : "never"), el("td", "small", details)];
      cells[0].append(el("span", "", ""));
      cells[1].append(el("span", `prov-pill ${role.className}`, role.text));
      cells[2].append(status);
      cells[3].append(latencyBar(row));
      tr.append(nameCell, ...cells.slice(1));
      tbody.append(tr);
    }
    renderRf(rf);
  }

  function setFilter(key) {
    if (!filterButtons.has(key)) return;
    filter = key;
    render();
  }

  render();
  return { render, setFilter, filter: () => filter };
}
