// map studio — the desktop side of the same map.
//
// It reads the same endpoints the phone does, but it has room: a rail of people and
// places, the map in the middle, and a panel that shows whatever you clicked.

const state = {
  pins: [],
  people: [],
  places: [],
  spots: [],
  heat: [],
  notes: {},
  walks: null,
  layers: { pins: true, heat: false, spots: true, walks: true, fog: false },
  selection: null,
  days: null,
  sure: false,
};

const $ = (id) => document.getElementById(id);
const fmt = (n) => Number(n).toLocaleString();
const esc = (s) => String(s ?? "").replace(/[&<>"']/g,
  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const empty = () => ({ type: "FeatureCollection", features: [] });
const point = (lon, lat, props) => ({
  type: "Feature", geometry: { type: "Point", coordinates: [lon, lat] }, properties: props,
});


function toast(message) {
  const el = $("toast");
  el.textContent = message;
  el.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => { el.hidden = true; }, 1800);
}

// api() lives in net.js: deadline, retry and the token banner in one place.

const map = new maplibregl.Map({
  container: "map",
  style: "/style.json",
  center: [-0.074, 51.5888],
  zoom: 13.2,
  attributionControl: false,
  maxBounds: [[-0.6, 51.2], [0.4, 51.8]],
  transformRequest: (url) => ({ url: url.startsWith("/") ? location.origin + url : url }),
});

window.map = map; // handy from the console
map.on("load", () => {
  map.addSource("pins", {
    type: "geojson", data: empty(), cluster: true, clusterRadius: 42, clusterMaxZoom: 16,
    clusterProperties: { fresh_any: ["max", ["case", ["get", "fresh"], 1, 0]] },
  });
  map.addSource("heat", { type: "geojson", data: empty() });
  map.addSource("spots", { type: "geojson", data: empty() });
  map.addSource("walks", { type: "geojson", data: empty() });
  map.addSource("trail", { type: "geojson", data: empty() });
  map.addSource("selected", { type: "geojson", data: empty() });

  const never = ["==", ["get", "person"], "\u0000"];
  map.addLayer({
    id: "heat-layer", type: "heatmap", source: "heat", layout: { visibility: "none" },
    paint: {
      "heatmap-weight": ["get", "count"],
      "heatmap-intensity": 0.9,
      "heatmap-radius": ["interpolate", ["linear"], ["zoom"], 9, 18, 13, 38, 17, 70],
      "heatmap-opacity": 0.55,
      "heatmap-color": ["interpolate", ["linear"], ["heatmap-density"],
        0, "rgba(0,0,0,0)", 0.25, "#12324A", 0.55, "#C6FF3D", 0.85, "#FFB020", 1, "#FFB020"],
    },
  });
  map.addLayer({
    id: "walks-line", type: "line", source: "walks",
    paint: { "line-color": "#C6FF3D", "line-opacity": 0.5, "line-width": 1.6 },
  });
  map.addLayer({
    id: "trail-line", type: "line", source: "trail",
    paint: {
      "line-color": "#C6FF3D", "line-opacity": 0.5, "line-width": 1.4,
      "line-dasharray": [2, 2],
    },
  });
  map.addLayer({
    id: "pin-cluster", type: "circle", source: "pins", filter: ["has", "point_count"],
    paint: {
      "circle-color": ["case", ["==", ["get", "fresh_any"], 1],
        "rgba(198,255,61,0.18)", "rgba(198,255,61,0.06)"],
      "circle-stroke-color": ["case", ["==", ["get", "fresh_any"], 1],
        "#C6FF3D", "rgba(198,255,61,0.45)"],
      "circle-stroke-width": 1,
      "circle-radius": ["interpolate", ["linear"], ["get", "point_count"], 2, 12, 40, 24],
    },
  });
  map.addLayer({
    id: "pin-cluster-count", type: "symbol", source: "pins", filter: ["has", "point_count"],
    layout: {
      "text-field": ["get", "point_count_abbreviated"],
      "text-font": ["NotoSansRegular"], "text-size": 10,
    },
    paint: { "text-color": "#C6FF3D" },
  });
  map.addLayer({
    id: "pin-dot", type: "circle", source: "pins", filter: ["!", ["has", "point_count"]],
    paint: {
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 10, 3, 14, 5, 17, 8],
      "circle-color": ["case", ["get", "fresh"], "#C6FF3D", "#6E7681"],
      "circle-opacity": 0.95,
      "circle-stroke-width": ["case", ["get", "sure"], 1.2, 0],
      "circle-stroke-color": "#FFFFFF",
    },
  });
  map.addLayer({
    id: "pin-dim", type: "circle", source: "pins", filter: never,
    paint: {
      "circle-radius": ["interpolate", ["linear"], ["zoom"], 10, 4, 17, 9],
      "circle-color": "rgba(0,0,0,0.62)",
    },
  });
  map.addLayer({
    id: "pin-focus", type: "circle", source: "pins", filter: never,
    paint: {
      "circle-radius": 9, "circle-color": "rgba(198,255,61,0.15)",
      "circle-stroke-color": "#C6FF3D", "circle-stroke-width": 2,
    },
  });
  map.addLayer({
    id: "spots-dot", type: "circle", source: "spots",
    paint: {
      "circle-radius": 5, "circle-color": "#FFFFFF",
      "circle-stroke-color": "#000", "circle-stroke-width": 1.5,
    },
  });
  map.addLayer({
    id: "selected-halo", type: "circle", source: "selected",
    paint: {
      "circle-radius": 13, "circle-color": "rgba(0,0,0,0)",
      "circle-stroke-color": "#FFFFFF", "circle-stroke-width": 2,
      "circle-stroke-opacity": 0.9,
    },
  });

  map.on("click", "pin-dot", (e) => showPin(e.features[0].properties));
  map.on("click", "spots-dot", (e) => showSpot(e.features[0].properties));
  map.on("click", "pin-cluster", async (e) => {
    const feature = e.features[0];
    const zoom = await map.getSource("pins").getClusterExpansionZoom(
      feature.properties.cluster_id,
    );
    map.easeTo({ center: e.lngLat, zoom: zoom + 0.01, duration: 500 });
  });
  map.on("click", (e) => {
    const hit = map.queryRenderedFeatures(e.point, {
      layers: ["pin-dot", "spots-dot", "pin-cluster"],
    });
    if (hit.length) return;
    clearFocus();
    map.getSource("selected").setData(empty());
    panel('<p class="hint">click a pin, a person or a place. right-click the map to drop a spot.</p>');
  });
  ["pin-dot", "pin-cluster", "spots-dot"].forEach((layer) => {
    map.on("mouseenter", layer, () => { map.getCanvas().style.cursor = "pointer"; });
    map.on("mouseleave", layer, () => { map.getCanvas().style.cursor = ""; });
  });
  map.on("contextmenu", (e) => openSpotModal(e.lngLat.lat, e.lngLat.lng, ""));
  let tileWarnAt = 0;
  map.on("error", (e) => {
    // maplibre fires this per failed tile: one warn per gap, never a stream
    const now = Date.now();
    if (now - tileWarnAt < 15000) return;
    tileWarnAt = now;
    const why = e?.error?.message || "map source failed";
    toast(`map: ${why}`);
    Net.paint();
  });
  map.on("moveend", () => Fog.schedule());

  Router.attach();
  Search.init();
  Net.onReconnect(() => {
    // tiles that errored while the box was away are only asked for again once
    // the map is nudged; data may have moved on in the gap too
    if (map.isStyleLoaded()) map.triggerRepaint();
    loadAll();
  });
  Net.start();
  loadAll();
});

function pinQuery() {
  const q = new URLSearchParams();
  if (state.days !== null) q.set("days", String(state.days));
  if (state.sure) q.set("sure", "1");
  return q.toString();
}

function placeList(pins) {
  const acc = new Map();
  pins.forEach((p) => {
    if (!p.place) return;
    const entry = acc.get(p.place) || {
      name: p.place, count: 0, lat: 0, lon: 0, people: new Set(),
    };
    entry.count += 1;
    entry.lat += p.lat;
    entry.lon += p.lon;
    entry.people.add(p.person);
    acc.set(p.place, entry);
  });
  return [...acc.values()].map((e) => ({
    ...e, lat: e.lat / e.count, lon: e.lon / e.count, people: e.people.size,
  })).sort((a, b) => b.count - a.count);
}

function applyPins(data) {
  state.pins = data.pins;
  state.heat = data.heat;
  state.people = data.people;
  state.places = placeList(data.pins);
}

async function loadAll() {
  const sections = {
    pins: api(`/api/pins?${pinQuery()}`),
    spots: api("/api/spots"),
    notes: api("/api/people-notes"),
    walks: api("/api/walks"),
    state: api("/api/state"),
  };
  const names = Object.keys(sections);
  const settled = await Promise.allSettled(Object.values(sections));
  const got = {};
  const failed = [];
  settled.forEach((r, i) => {
    if (r.status === "fulfilled") got[names[i]] = r.value;
    else failed.push(names[i]);
  });

  try {
    if (got.pins) applyPins(got.pins);
    if (got.spots) state.spots = got.spots.spots;
    if (got.notes) state.notes = got.notes.notes;
    if (got.walks) state.walks = got.walks.geojson;
    paintMap();
    paintLists();
    if (got.state) {
      $("foot").textContent = `${fmt(got.state.pins)} pins · `
        + `${fmt(got.state.people)} people · ${fmt(got.state.spots)} spots · `
        + `${got.state.tiles_ready ? "tiles live" : "tiles down"}`;
    }
  } finally {
    // one dead layer must never leave the page looking empty without a reason
    if (failed.length) Net.notice(`${failed.join(", ")} failed to load`, loadAll);
  }
}

async function reloadPins() {
  try {
    applyPins(await api(`/api/pins?${pinQuery()}`));
    paintMap();
    paintLists();
  } catch (err) {
    Net.notice(`pins failed to load: ${err.message}`, reloadPins);
  }
}

function paintMap() {
  map.getSource("pins")?.setData({
    type: "FeatureCollection",
    features: state.pins.map((p) => point(p.lon, p.lat, p)),
  });
  map.getSource("heat")?.setData({
    type: "FeatureCollection",
    features: state.heat.map((c) => point(c.lon, c.lat, { count: c.count })),
  });
  map.getSource("spots")?.setData({
    type: "FeatureCollection",
    features: state.spots.map((s) => point(Number(s.lon), Number(s.lat), s)),
  });
  if (state.walks) map.getSource("walks")?.setData(state.walks);
}

function paintLists() {
  $("people-count").textContent = state.people.length;
  $("people").innerHTML = state.people.slice(0, 80).map((p) => `
    <li data-person="${esc(p.person)}">
      <span class="name">${esc(p.person)}</span>
      <span class="meta">${p.count}</span>
    </li>`).join("");

  $("places-count").textContent = state.places.length;
  $("places").innerHTML = state.places.slice(0, 80).map((place) => `
    <li data-place="${esc(place.name)}">
      <span class="name">${esc(place.name)}</span>
      <span class="meta">${place.count}</span>
    </li>`).join("");
  $("spots-count").textContent = state.spots.length;
  $("spots").innerHTML = state.spots.map((s) => `
    <li data-spot="${esc(s.id)}" class="${s.visited ? "visited" : ""}">
      <span class="name">${s.visited ? "✓ " : ""}${esc(s.name || "spot")}</span>
      <span class="meta">${esc(s.source || "")}</span>
    </li>`).join("");
}

$("filters").onclick = async (e) => {
  const btn = e.target.closest("button");
  if (!btn) return;
  if (btn.dataset.sure) {
    state.sure = !state.sure;
    btn.classList.toggle("on", state.sure);
  } else {
    const raw = btn.dataset.days;
    state.days = raw === "all" ? null : Number(raw);
    $("filters").querySelectorAll("[data-days]")
      .forEach((b) => b.classList.toggle("on", b === btn));
    $("window-label").textContent = raw === "all" ? "all time" : `last ${raw} days`;
  }
  await reloadPins();
};

const layerGroups = {
  pins: ["pin-dot", "pin-cluster", "pin-cluster-count", "pin-dim", "pin-focus"],
  heat: ["heat-layer"],
  spots: ["spots-dot"],
  walks: ["walks-line"],
};

document.querySelectorAll("[data-layer]").forEach((btn) => {
  btn.onclick = () => {
    const name = btn.dataset.layer;
    const on = !state.layers[name];
    state.layers[name] = on;
    btn.classList.toggle("on", on);
    if (name === "fog") return Fog.set(on);
    (layerGroups[name] || []).forEach((id) => {
      if (map.getLayer(id)) map.setLayoutProperty(id, "visibility", on ? "visible" : "none");
    });
  };
});

function listClick(id, key, show) {
  $(id).onclick = (e) => {
    const li = e.target.closest(`[data-${key}]`);
    if (li) show(li.dataset[key]);
  };
}
listClick("people", "person", (handle) => showPerson(handle));
listClick("places", "place", (place) => showPlace(place));
