// UX-004: strict-CSP local tactical map. Canvas 2D + DOM APIs only: no external
// tiles/CDNs, no innerHTML, no eval. Basemap is a local grid fallback; the
// appliance-served PMTiles basemap is drawn only when tile data is supplied.
import { nearestCameras, polygonBounds, safeHttpUrl, relativeAge } from "./helpers.mjs";

export const PRIVACY_PILL_TEXT = "Local PMTiles Basemap · Outbound Capped z9, 3×3 Ring";
export const RADAR_FRAMES = 12;
export const RADAR_STALE_MS = 15 * 60 * 1000;
export const MAX_ZOOM = 9;
export const MIN_ZOOM = 3;

export const MAP_LAYERS = Object.freeze([
  { id: "mrms", label: "MRMS Radar", on: true },
  { id: "polygons", label: "NWS/IPAWS polygons", on: true },
  { id: "outages", label: "Kubra outages", on: false },
  { id: "cameras", label: "Cameras", on: true },
  { id: "goes", label: "GOES-19 IR", on: false },
  { id: "adsb", label: "ADS-B 1090", on: false },
  { id: "ais", label: "Marine AIS", on: false },
]);

// ---- pure projection helpers (testable in Node) ----------------------------

/** view: { lon, lat, zoom }. Equirectangular with cos(lat) correction; 2^zoom px/deg base 4. */
export function pixelsPerDegree(zoom) {
  return 4 * 2 ** zoom;
}

export function project(view, size, lon, lat) {
  const k = pixelsPerDegree(view.zoom);
  const cos = Math.cos((view.lat * Math.PI) / 180);
  return {
    x: size.width / 2 + (lon - view.lon) * k * cos,
    y: size.height / 2 - (lat - view.lat) * k,
  };
}

export function unproject(view, size, x, y) {
  const k = pixelsPerDegree(view.zoom);
  const cos = Math.cos((view.lat * Math.PI) / 180);
  return {
    lon: view.lon + (x - size.width / 2) / (k * cos),
    lat: view.lat - (y - size.height / 2) / k,
  };
}

export const clampZoom = (z) => Math.min(MAX_ZOOM, Math.max(MIN_ZOOM, z));

/** View that fits bounds into size with padding. */
export function fitView(bounds, size, pad = 40) {
  const lon = (bounds.minLon + bounds.maxLon) / 2;
  const lat = (bounds.minLat + bounds.maxLat) / 2;
  const cos = Math.cos((lat * Math.PI) / 180);
  const spanLon = Math.max(1e-4, (bounds.maxLon - bounds.minLon) * cos);
  const spanLat = Math.max(1e-4, bounds.maxLat - bounds.minLat);
  const k = Math.min((size.width - pad * 2) / spanLon, (size.height - pad * 2) / spanLat);
  return { lon, lat, zoom: clampZoom(Math.log2(Math.max(k, 1) / 4)) };
}

export function radarState(radar, now = Date.now()) {
  const frames = Array.isArray(radar?.frames) ? radar.frames.slice(-RADAR_FRAMES) : [];
  const observed = Date.parse(radar?.observed_at || "");
  const stale = !Number.isFinite(observed) || now - observed > RADAR_STALE_MS || frames.length === 0;
  return { frames, count: frames.length, stale };
}

const LEVEL_VAR = { 1: "--l1-bg", 2: "--l2-fg", 3: "--l3-fg" };

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

/**
 * createTacticalMap(root, options) → controller
 * data shape for setData: { polygons: [{id,title,level,rings}], places: [{id,name,lat,lon}],
 *   outages: [{lat,lon,customers}], aircraft: [{lat,lon,callsign}], vessels: [{lat,lon,name}],
 *   cameras: [{id,name,lat,lon,thumb_url,snapshot_at,stream_url,timelapse_url}],
 *   radar: {frames:[{bitmap?}], observed_at}, goes: {observed_at} }
 */
export function createTacticalMap(root, { onFocusPolygon } = {}) {
  const layers = Object.fromEntries(MAP_LAYERS.map((l) => [l.id, l.on]));
  let data = { polygons: [], places: [], outages: [], aircraft: [], vessels: [], cameras: [], radar: null, goes: null };
  let view = { lon: -74.0, lat: 40.72, zoom: 7 };
  let size = { width: 800, height: 420 };
  let frame = 0;
  let timer = null;
  let focusedId = null;
  let drag = null;

  root.replaceChildren();
  root.classList.add("tactical-map");

  const toolbar = el("div", "map-toolbar");
  const privacy = el("span", "privacy-pill", PRIVACY_PILL_TEXT);
  privacy.setAttribute("data-testid", "map-privacy-pill");
  const buttons = el("div", "map-buttons");
  const mk = (text, label, fn) => {
    const b = el("button", "icon-button map-button", text);
    b.type = "button";
    b.setAttribute("aria-label", label);
    b.addEventListener("click", fn);
    return b;
  };
  buttons.append(
    mk("+", "Zoom in", () => zoomBy(1)),
    mk("−", "Zoom out", () => zoomBy(-1)),
    mk("⌂", "Reset map view", () => reset()),
  );
  toolbar.append(privacy, buttons);

  const layerSet = el("fieldset", "map-layers");
  layerSet.append(el("legend", "sr-only", "Map layers"));
  const layerCounts = {};
  for (const layer of MAP_LAYERS) {
    const label = el("label", "map-layer");
    const box = document.createElement("input");
    box.type = "checkbox";
    box.checked = layer.on;
    box.dataset.layer = layer.id;
    box.addEventListener("change", () => setLayer(layer.id, box.checked));
    const count = el("span", "map-layer-count", "0");
    layerCounts[layer.id] = count;
    label.append(box, el("span", "", layer.label), count);
    layerSet.append(label);
  }

  const stage = el("div", "map-stage");
  const canvas = document.createElement("canvas");
  canvas.className = "map-canvas";
  canvas.tabIndex = 0;
  canvas.setAttribute("role", "img");
  canvas.setAttribute("aria-label", "Tactical map. Drag to pan, scroll or use plus and minus keys to zoom.");
  stage.append(canvas);
  const status = el("p", "map-status muted small");
  status.setAttribute("role", "status");
  const strip = el("div", "camera-strip");
  strip.setAttribute("aria-label", "Nearest cameras");

  const modal = document.createElement("dialog");
  modal.className = "camera-modal";
  modal.setAttribute("aria-label", "Camera timelapse or stream");
  const modalTitle = el("h3", "", "Camera");
  const modalBody = el("div", "camera-modal-body");
  const modalClose = el("button", "button button-quiet", "Close");
  modalClose.type = "button";
  modalClose.addEventListener("click", () => {
    modalBody.replaceChildren();
    modal.close();
  });
  modal.append(modalTitle, modalBody, modalClose);

  const colorProbe = el("span");
  colorProbe.style.display = "none";
  root.append(toolbar, layerSet, stage, status, strip, modal, colorProbe);
  const ctx = canvas.getContext("2d");

  function css(name, fallback) {
    colorProbe.style.color = "";
    colorProbe.style.color = `var(${name}, ${fallback})`;
    return getComputedStyle(colorProbe).color || fallback;
  }

  function resize() {
    const rect = stage.getBoundingClientRect();
    size = { width: Math.max(200, Math.round(rect.width || 800)), height: Math.max(200, Math.round(rect.height || 420)) };
    const dpr = globalThis.devicePixelRatio || 1;
    canvas.width = size.width * dpr;
    canvas.height = size.height * dpr;
    ctx?.setTransform(dpr, 0, 0, dpr, 0, 0);
    draw();
  }

  function drawGrid() {
    const bg = css("--map-bg", "#0B1117");
    const line = css("--map-grid", "#334155");
    const text = css("--text-secondary", "#94A3B8");
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, size.width, size.height);
    const tl = unproject(view, size, 0, 0);
    const br = unproject(view, size, size.width, size.height);
    const stepOptions = [0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1, 2, 5, 10];
    const ppd = pixelsPerDegree(view.zoom);
    const step = stepOptions.find((s) => s * ppd >= 70) || 10;
    ctx.strokeStyle = line;
    ctx.fillStyle = text;
    ctx.lineWidth = 1;
    ctx.font = "11px ui-monospace, monospace";
    ctx.globalAlpha = 0.55;
    for (let lon = Math.ceil(tl.lon / step) * step; lon <= br.lon; lon += step) {
      const { x } = project(view, size, lon, view.lat);
      ctx.beginPath();
      ctx.moveTo(Math.round(x) + 0.5, 0);
      ctx.lineTo(Math.round(x) + 0.5, size.height);
      ctx.stroke();
      ctx.fillText(`${lon.toFixed(2)}°`, x + 3, size.height - 6);
    }
    for (let lat = Math.ceil(br.lat / step) * step; lat <= tl.lat; lat += step) {
      const { y } = project(view, size, view.lon, lat);
      ctx.beginPath();
      ctx.moveTo(0, Math.round(y) + 0.5);
      ctx.lineTo(size.width, Math.round(y) + 0.5);
      ctx.stroke();
      ctx.fillText(`${lat.toFixed(2)}°`, 4, y - 3);
    }
    ctx.globalAlpha = 1;
    ctx.fillStyle = text;
    ctx.fillText("Offline grid basemap · no PMTiles loaded", 8, 16);
  }

  function drawPoints(items, color, shape) {
    ctx.fillStyle = color;
    for (const item of items) {
      if (!Number.isFinite(item?.lat) || !Number.isFinite(item?.lon)) continue;
      const { x, y } = project(view, size, item.lon, item.lat);
      if (x < -10 || y < -10 || x > size.width + 10 || y > size.height + 10) continue;
      ctx.beginPath();
      if (shape === "square") ctx.rect(x - 4, y - 4, 8, 8);
      else if (shape === "triangle") {
        ctx.moveTo(x, y - 6);
        ctx.lineTo(x + 5, y + 4);
        ctx.lineTo(x - 5, y + 4);
        ctx.closePath();
      } else ctx.arc(x, y, 4, 0, Math.PI * 2);
      ctx.fill();
    }
  }

  function draw() {
    if (!ctx) return;
    drawGrid();
    const rf = css("--rf-fg", "#38BDF8");
    const textPrimary = css("--text-primary", "#F1F5F9");
    if (layers.mrms) {
      const radar = radarState(data.radar);
      const bitmap = radar.frames[frame % Math.max(1, radar.count)]?.bitmap;
      if (bitmap && data.radar?.bounds) {
        const b = data.radar.bounds;
        const a = project(view, size, b.minLon, b.maxLat);
        const c = project(view, size, b.maxLon, b.minLat);
        ctx.globalAlpha = radar.stale ? 0.5 : 0.75;
        ctx.drawImage(bitmap, a.x, a.y, c.x - a.x, c.y - a.y);
        ctx.globalAlpha = 1;
      }
      ctx.fillStyle = rf;
      ctx.font = "12px ui-monospace, monospace";
      ctx.fillText(`MRMS z9 · frame ${radar.count ? (frame % radar.count) + 1 : 0}/${RADAR_FRAMES}`, 8, 34);
      if (radar.stale) {
        ctx.save();
        ctx.globalAlpha = 0.5;
        ctx.fillStyle = textPrimary;
        ctx.font = "700 72px system-ui, sans-serif";
        ctx.textAlign = "center";
        ctx.translate(size.width / 2, size.height / 2);
        ctx.rotate(-0.2);
        ctx.fillText("STALE", 0, 0);
        ctx.restore();
      }
    }
    if (layers.goes && data.goes) {
      ctx.fillStyle = rf;
      ctx.globalAlpha = 0.12;
      ctx.fillRect(0, 0, size.width, size.height);
      ctx.globalAlpha = 1;
    }
    if (layers.polygons) {
      for (const poly of data.polygons) {
        const color = css(LEVEL_VAR[poly.level] || "--l3-fg", "#34D399");
        for (const ring of poly.rings) {
          ctx.beginPath();
          ring.forEach(([lon, lat], i) => {
            const p = project(view, size, lon, lat);
            if (i === 0) ctx.moveTo(p.x, p.y);
            else ctx.lineTo(p.x, p.y);
          });
          ctx.closePath();
          ctx.globalAlpha = poly.id === focusedId ? 0.45 : 0.22;
          ctx.fillStyle = color;
          ctx.fill();
          ctx.globalAlpha = 1;
          ctx.lineWidth = poly.id === focusedId ? 3 : 1.5;
          ctx.strokeStyle = color;
          ctx.stroke();
        }
      }
    }
    if (layers.outages) drawPoints(data.outages, css("--l2-fg", "#FBBF24"), "square");
    if (layers.adsb) drawPoints(data.aircraft, rf, "triangle");
    if (layers.ais) drawPoints(data.vessels, css("--l3-fg", "#34D399"), "triangle");
    if (layers.cameras) drawPoints(data.cameras, textPrimary, "circle");
    ctx.font = "12px system-ui, sans-serif";
    ctx.fillStyle = textPrimary;
    for (const place of data.places) {
      if (!Number.isFinite(place?.lat) || !Number.isFinite(place?.lon)) continue;
      const { x, y } = project(view, size, place.lon, place.lat);
      ctx.fillRect(x - 3, y - 3, 6, 6);
      ctx.fillText(place.name, x + 8, y + 4);
    }
  }

  function updateCounts() {
    const radar = radarState(data.radar);
    layerCounts.mrms.textContent = `${radar.count}/${RADAR_FRAMES}${radar.stale ? " STALE" : ""}`;
    layerCounts.polygons.textContent = String(data.polygons.length);
    layerCounts.outages.textContent = String(data.outages.length);
    layerCounts.cameras.textContent = String(data.cameras.length);
    layerCounts.goes.textContent = data.goes ? "live" : "no data";
    layerCounts.adsb.textContent = String(data.aircraft.length);
    layerCounts.ais.textContent = String(data.vessels.length);
    status.textContent = `${data.polygons.length} warning polygon${data.polygons.length === 1 ? "" : "s"} · zoom ${view.zoom.toFixed(1)} · center ${view.lat.toFixed(3)}, ${view.lon.toFixed(3)}`;
  }

  function renderStrip() {
    const near = nearestCameras(data.cameras, { lat: view.lat, lon: view.lon }, 4);
    strip.replaceChildren();
    if (!near.length) {
      strip.append(el("p", "muted small", "No camera snapshots available. Pair a LAN appliance to see nearby cameras."));
      return;
    }
    for (const cam of near) {
      const card = el("figure", "camera-card");
      const thumb = safeHttpUrl(cam.thumb_url);
      if (thumb) {
        const img = document.createElement("img");
        img.alt = `Latest snapshot from ${cam.name || cam.id}`;
        img.loading = "lazy";
        img.src = thumb;
        card.append(img);
      } else card.append(el("div", "camera-placeholder", "No snapshot"));
      const cap = el("figcaption", "", "");
      cap.append(
        el("strong", "", cam.name || cam.id),
        el("span", "small", ` ${cam.distance_km.toFixed(1)} km · snapshot ${cam.snapshot_at ? relativeAge(cam.snapshot_at) : "age unknown"}`),
      );
      const open = el("button", "text-button", "Timelapse / stream");
      open.type = "button";
      open.addEventListener("click", () => openCamera(cam));
      card.append(cap, open);
      strip.append(card);
    }
  }

  function openCamera(cam) {
    modalTitle.textContent = cam.name || cam.id;
    modalBody.replaceChildren();
    const url = safeHttpUrl(cam.timelapse_url) || safeHttpUrl(cam.stream_url);
    if (!url) modalBody.append(el("p", "muted", "No timelapse or stream URL is available for this camera."));
    else if (/\.(mp4|webm|m3u8)(\?|$)/i.test(url)) {
      const video = document.createElement("video");
      video.controls = true;
      video.muted = true;
      video.src = url; // loaded only on demand
      modalBody.append(video);
    } else {
      const img = document.createElement("img");
      img.alt = `Live view from ${cam.name || cam.id}`;
      img.src = url;
      modalBody.append(img);
    }
    if (typeof modal.showModal === "function") modal.showModal();
    else modal.setAttribute("open", "");
  }

  function redraw() {
    draw();
    updateCounts();
  }

  function setLayer(id, on) {
    if (!(id in layers)) return;
    layers[id] = Boolean(on);
    const box = layerSet.querySelector(`[data-layer="${id}"]`);
    if (box) box.checked = layers[id];
    syncLoop();
    redraw();
  }

  function zoomBy(delta, anchor) {
    const next = clampZoom(view.zoom + delta);
    if (anchor) {
      const before = unproject(view, size, anchor.x, anchor.y);
      view = { ...view, zoom: next };
      const after = unproject(view, size, anchor.x, anchor.y);
      view = { ...view, lon: view.lon + before.lon - after.lon, lat: view.lat + before.lat - after.lat };
    } else view = { ...view, zoom: next };
    redraw();
    renderStrip();
  }

  function home() {
    const b = polygonBounds(data.polygons);
    if (b) return fitView(b, size);
    const p = data.places.find((x) => Number.isFinite(x.lat) && Number.isFinite(x.lon));
    return p ? { lon: p.lon, lat: p.lat, zoom: 7 } : { lon: -74.0, lat: 40.72, zoom: 7 };
  }

  function reset() {
    focusedId = null;
    view = home();
    redraw();
    renderStrip();
  }

  function focusPolygon(id) {
    const poly = data.polygons.find((p) => p.id === id);
    if (!poly) return false;
    const b = polygonBounds([poly]);
    focusedId = id;
    view = fitView(b, size);
    layers.polygons = true;
    const box = layerSet.querySelector('[data-layer="polygons"]');
    if (box) box.checked = true;
    redraw();
    renderStrip();
    onFocusPolygon?.(poly);
    return true;
  }

  function syncLoop() {
    const animate = layers.mrms && radarState(data.radar).count > 1 && !globalThis.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
    if (animate && !timer) {
      timer = setInterval(() => {
        frame = (frame + 1) % RADAR_FRAMES;
        draw();
      }, 700);
    } else if (!animate && timer) {
      clearInterval(timer);
      timer = null;
    }
  }

  function setData(next) {
    data = { ...data, ...next };
    for (const key of ["polygons", "places", "outages", "aircraft", "vessels", "cameras"])
      if (!Array.isArray(data[key])) data[key] = [];
    syncLoop();
    redraw();
    renderStrip();
  }

  canvas.addEventListener("pointerdown", (e) => {
    drag = { x: e.clientX, y: e.clientY, view: { ...view } };
    canvas.setPointerCapture?.(e.pointerId);
  });
  canvas.addEventListener("pointermove", (e) => {
    if (!drag) return;
    const k = pixelsPerDegree(view.zoom);
    const cos = Math.cos((drag.view.lat * Math.PI) / 180);
    view = {
      ...view,
      lon: drag.view.lon - (e.clientX - drag.x) / (k * cos),
      lat: drag.view.lat + (e.clientY - drag.y) / k,
    };
    redraw();
  });
  const endDrag = () => {
    if (drag) renderStrip();
    drag = null;
  };
  canvas.addEventListener("pointerup", endDrag);
  canvas.addEventListener("pointercancel", endDrag);
  canvas.addEventListener(
    "wheel",
    (e) => {
      e.preventDefault();
      const rect = canvas.getBoundingClientRect();
      zoomBy(e.deltaY < 0 ? 0.5 : -0.5, { x: e.clientX - rect.left, y: e.clientY - rect.top });
    },
    { passive: false },
  );
  canvas.addEventListener("keydown", (e) => {
    const step = 60 / pixelsPerDegree(view.zoom);
    const moves = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, step], ArrowDown: [0, -step] };
    if (e.key === "+" || e.key === "=") zoomBy(1);
    else if (e.key === "-" || e.key === "_") zoomBy(-1);
    else if (moves[e.key]) {
      view = { ...view, lon: view.lon + moves[e.key][0], lat: view.lat + moves[e.key][1] };
      redraw();
    } else return;
    e.preventDefault();
  });

  const observer = typeof ResizeObserver === "function" ? new ResizeObserver(() => resize()) : null;
  observer?.observe(stage);
  resize();
  updateCounts();
  renderStrip();

  return {
    setData,
    setLayer,
    layers: () => ({ ...layers }),
    zoomBy,
    reset,
    focusPolygon,
    redraw,
    view: () => ({ ...view, focused: focusedId }),
    destroy() {
      if (timer) clearInterval(timer);
      observer?.disconnect();
      root.replaceChildren();
    },
  };
}
