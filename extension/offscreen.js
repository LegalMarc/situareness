// Only parses bounded XML text supplied by the worker. Never inserts feed markup into the DOM.
function extractCoords(node) {
  const latRaw = node.querySelector("lat")?.textContent?.trim();
  const lonRaw = node.querySelector("long, lon")?.textContent?.trim();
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
  const georssPoint = node.querySelector("point")?.textContent?.trim();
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
  const links = [...entry.querySelectorAll("link")];
  const preferred =
    links.find((l) => (l.getAttribute("rel") || "alternate") === "alternate") ||
    links[0];
  return preferred?.getAttribute("href")?.trim() || null;
}

chrome.runtime.onMessage.addListener((message, sender, sendResponse) => {
  if (message?.type !== "PARSE_RSS_INTERNAL" || sender.id !== chrome.runtime.id)
    return;
  try {
    const doc = new DOMParser().parseFromString(
      message.text,
      "application/xml",
    );
    if (doc.querySelector("parsererror")) throw new Error("Invalid XML feed.");
    const text = (node, selector) =>
      node.querySelector(selector)?.textContent?.trim() || null;
    const rootName = doc.documentElement.localName;
    let nodes;
    let items;
    if (rootName === "rss" && doc.querySelector("channel")) {
      nodes = [...doc.querySelectorAll("channel > item")];
      const feedTitle = text(doc, "channel > title");
      items = nodes.map((node) => ({
        id: text(node, "guid") || text(node, "link"),
        url: text(node, "link"),
        title: text(node, "title"),
        summary: text(node, "description"),
        published_at: text(node, "pubDate"),
        updated_at: null,
        feed_title: feedTitle,
        geometry: extractCoords(node),
      }));
    } else if (rootName === "feed") {
      nodes = [...doc.querySelectorAll("feed > entry")];
      const feedTitle = text(doc, "feed > title");
      items = nodes.map((node) => ({
        id: text(node, "id") || atomLinkUrl(node),
        url: atomLinkUrl(node),
        title: text(node, "title"),
        summary: text(node, "summary") || text(node, "content"),
        published_at: text(node, "published") || text(node, "updated"),
        updated_at: text(node, "updated"),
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
    sendResponse({ ok: true, items: sorted, items_available: nodes.length });
  } catch {
    sendResponse({ ok: false, error: "Invalid feed response." });
  }
});
