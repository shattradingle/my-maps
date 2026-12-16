// routing — a line from the middle of the map to wherever you asked for.
//
// Kept out of studio.js so the card code there stays about pins and people. The
// router here is local (GraphHopper on this box), so a route works without a key.

(() => {
  const $ = (id) => document.getElementById(id);
  const empty = () => ({ type: "FeatureCollection", features: [] });
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
    (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

  let mode = "foot";
  let last = null; // where the last route was asked to end

  const map = () => window.map;
  const source = (id) => map()?.getSource(id);

  function panel(html) {
    $("panel-body").innerHTML = html;
  }

  function attach() {
    const m = map();
    if (!m || m.getSource("route")) return;
    m.addSource("route", { type: "geojson", data: empty() });
    m.addSource("route-ends", { type: "geojson", data: empty() });
    const before = m.getLayer("pin-cluster") ? "pin-cluster" : undefined;
    m.addLayer({
      id: "route-glow", type: "line", source: "route", layout: { visibility: "visible" },
      paint: { "line-color": "#C6FF3D", "line-width": 13, "line-blur": 9, "line-opacity": 0.32 },
    }, before);
    m.addLayer({
      id: "route-line", type: "line", source: "route",
      layout: { "line-cap": "round", "line-join": "round" },
      paint: { "line-color": "#C6FF3D", "line-width": 3, "line-opacity": 0.95 },
    }, before);
    m.addLayer({
      id: "route-ends", type: "circle", source: "route-ends",
      paint: {
        "circle-radius": 6, "circle-color": "#C6FF3D",
        "circle-stroke-color": "#000000", "circle-stroke-width": 2,
      },
    }, before);
  }

  function setRoute(line, start, end) {
    source("route")?.setData({
      type: "FeatureCollection",
      features: line.length > 1 ? [{
        type: "Feature", properties: {},
        geometry: { type: "LineString", coordinates: line },
      }] : [],
    });
    source("route-ends")?.setData({
      type: "FeatureCollection",
      features: [start, end].filter(Boolean).map((c) => ({
        type: "Feature", properties: {},
        geometry: { type: "Point", coordinates: c },
      })),
    });
  }

  function clear() {
    last = null;
    setRoute([], null, null);
    panel('<p class="hint">route cleared</p>');
  }

  const km = (m) => (m < 1000 ? `${Math.round(m)} m` : `${(m / 1000).toFixed(1)} km`);
  const eta = (s) => {
    const mins = Math.max(1, Math.round(s / 60));
    return mins < 60 ? `${mins} min` : `${Math.floor(mins / 60)} h ${mins % 60} m`;
  };

  function render(data) {
    const steps = (data.steps || []).map((s) => `
      <li><span>${esc(s.text || s.street || "continue")}</span>
          <span>${km(s.distance_m || 0)}</span></li>`).join("") ||
      '<li class="quiet"><span>no turn-by-turn detail</span></li>';
    panel(`
      <div class="card route-card">
        <h1>${esc(km(data.distance_m))}</h1>
        <div class="place">${esc(eta(data.seconds))} · ${esc(data.mode || mode)}</div>
        <div class="toggles compact" id="route-modes">
          ${["foot", "bike", "car"].map((m) => `
            <button data-mode="${m}" class="${m === mode ? "on" : ""}">${m}</button>`).join("")}
        </div>
        <hr>
        <ul class="steps">${steps}</ul>
        <div class="actions">
          <button id="route-clear" class="dim">clear route</button>
        </div>
      </div>`);
    $("route-clear").onclick = clear;
    $("route-modes").onclick = (e) => {
      const b = e.target.closest("[data-mode]");
      if (!b || b.dataset.mode === mode) return;
      mode = b.dataset.mode;
      if (last) start(last.lat, last.lon);
    };
  }

  function routeError(error, code, retry) {
    panel(`<div class="card route-card">
      <h1>no route</h1>
      <p class="cap">${esc(error)}</p>
      ${code ? `<div class="place">${esc(code)}</div>` : ""}
      <div class="actions">
        <button id="route-retry">retry</button>
        <button id="route-clear" class="dim">clear</button>
      </div></div>`);
    $("route-retry").onclick = retry;
    $("route-clear").onclick = clear;
  }

  async function start(lat, lon) {
    last = { lat: Number(lat), lon: Number(lon) };
    const center = map().getCenter();
    const q = new URLSearchParams({
      from_lat: center.lat, from_lon: center.lng,
      to_lat: last.lat, to_lon: last.lon, mode,
    });
    const retry = () => start(last.lat, last.lon);
    let data;
    try {
      const res = await fetch(`/v2/route?${q}`, { credentials: "same-origin" });
      data = await res.json();
      if (!res.ok && data?.ok !== false) {
        // a crash page has no json reason in it: say the status instead
        setRoute([], null, null);
        return routeError(`router answered ${res.status}`, "", retry);
      }
    } catch {
      setRoute([], null, null);
      return routeError("the router did not answer", "NETWORK", retry);
    }
    if (!data.ok) {
      setRoute([], null, null);
      return routeError(data.error || "router refused the request",
        data.error_code || "", retry);
    }
    // the API speaks [lat, lon]; a GeoJSON line speaks [lon, lat]
    const line = (data.line || []).map(([lat, lon]) => [lon, lat]);
    setRoute(line, line[0], line[line.length - 1]);
    if (line.length > 1) {
      const bounds = line.reduce((b, c) => b.extend(c),
        new maplibregl.LngLatBounds(line[0], line[0]));
      map().fitBounds(bounds, { padding: 90, maxZoom: 16, duration: 600 });
    }
    render(data);
  }

  window.Router = { attach, start, clear };
})();
