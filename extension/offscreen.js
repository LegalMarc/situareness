// Only parses bounded XML text supplied by the worker. Never inserts feed markup into the DOM.
function elementsByLocalName(node, names) {
  const candidates = names.map((name) => name.toLowerCase());
  const all = [...node.getElementsByTagName("*")];
  const matches = [];
  for (const candidate of candidates) {
    for (const el of all) {
      const local = (el.localName || "").toLowerCase();
      const tag = (el.tagName || "").toLowerCase();
      if (local === candidate || tag === candidate) matches.push(el);
    }
  }
  return matches;
}

function directChildrenByLocalName(parent, names) {
  if (!parent) return [];
  const candidates = new Set(names.map((name) => name.toLowerCase()));
  return [...parent.children].filter((el) => {
    const local = (el.localName || "").toLowerCase();
    const tag = (el.tagName || "").toLowerCase();
    return candidates.has(local) || candidates.has(tag);
  });
}

function textByLocalName(node, names) {
  for (const el of elementsByLocalName(node, names)) {
    const value = el.textContent?.trim();
    if (value) return value;
  }
  return null;
}

function directChildText(parent, names) {
  for (const el of directChildrenByLocalName(parent, names)) {
    const value = el.textContent?.trim();
    if (value) return value;
  }
  return null;
}

function extractCoords(node) {
  const latRaw = textByLocalName(node, ["lat", "geo:lat"]);
  const lonRaw = textByLocalName(node, ["long", "lon", "geo:long", "geo:lon"]);
  if (latRaw && lonRaw) {
    const lat = Number(latRaw);
    const lon = Number(lonRaw);
    if (
      Number.isFinite(lat) &&
      Number.isFinite(lon) &&
      lat >= -90 &&
      lat <= 90 &&
      lon >= -180 &&
      lon <= 180
    ) {
      return { type: "Point", coordinates: [lon, lat] };
    }
  }
  const georssPoint = textByLocalName(node, ["point", "georss:point"]);
  if (georssPoint) {
    const parts = georssPoint.split(/\s+/);
    if (parts.length >= 2) {
      const lat = Number(parts[0]);
      const lon = Number(parts[1]);
      if (
        Number.isFinite(lat) &&
        Number.isFinite(lon) &&
        lat >= -90 &&
        lat <= 90 &&
        lon >= -180 &&
        lon <= 180
      ) {
        return { type: "Point", coordinates: [lon, lat] };
      }
    }
  }
  return null;
}

function atomLinkUrl(entry) {
  const links = elementsByLocalName(entry, ["link"]);
  const preferred =
    links.find((l) => (l.getAttribute("rel") || "alternate") === "alternate") ||
    links[0];
  return preferred?.getAttribute("href")?.trim() || null;
}

function parseCapFields(node) {
  return {
    expires_at: textByLocalName(node, ["expires", "cap:expires"]),
    cap_status: textByLocalName(node, ["status", "cap:status"]),
    cap_msg_type: textByLocalName(node, ["msgType", "cap:msgType"]),
  };
}

function parseFeedXml(xmlText) {
  const doc = new DOMParser().parseFromString(xmlText, "application/xml");
  if (
    doc.querySelector("parsererror") ||
    doc.getElementsByTagName("parsererror").length > 0
  ) {
    throw new Error("Invalid XML feed.");
  }
  const root = doc.documentElement;
  const rootName = (root?.localName || "").toLowerCase();
  let nodes;
  let items;
  if (rootName === "rss") {
    const channel = directChildrenByLocalName(root, ["channel"])[0];
    if (!channel) throw new Error("Unsupported XML feed root.");
    nodes = directChildrenByLocalName(channel, ["item"]);
    const feedTitle = directChildText(channel, ["title"]);
    items = nodes.map((node) => ({
      id: textByLocalName(node, ["guid", "link"]),
      url: textByLocalName(node, ["link"]),
      title: textByLocalName(node, ["title"]),
      summary: textByLocalName(node, ["description"]),
      published_at: textByLocalName(node, ["pubDate"]),
      updated_at: null,
      ...parseCapFields(node),
      feed_title: feedTitle,
      geometry: extractCoords(node),
    }));
  } else if (rootName === "feed") {
    nodes = directChildrenByLocalName(root, ["entry"]);
    const feedTitle = directChildText(root, ["title"]);
    items = nodes.map((node) => ({
      id: textByLocalName(node, ["id"]) || atomLinkUrl(node),
      url: atomLinkUrl(node),
      title: textByLocalName(node, ["title"]),
      summary: textByLocalName(node, ["summary", "content"]),
      published_at: textByLocalName(node, ["published", "updated"]),
      updated_at: textByLocalName(node, ["updated"]),
      ...parseCapFields(node),
      feed_title: feedTitle,
      geometry: extractCoords(node),
    }));
  } else {
    throw new Error("Unsupported XML feed root.");
  }
  const sorted = items
    .sort(
      (a, b) =>
        (Date.parse(b.published_at || b.updated_at) || 0) -
        (Date.parse(a.published_at || a.updated_at) || 0),
    )
    .slice(0, 200);
  return { ok: true, items: sorted, items_available: nodes.length };
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type !== "PARSE_RSS_INTERNAL" || sender.id !== chrome.runtime.id)
    return;
  try {
    sendResponse(parseFeedXml(message.text));
  } catch {
    sendResponse({ ok: false, error: "Invalid feed response." });
  }
});
