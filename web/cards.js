// cards — what the panel shows for a pin, a person, a place or a spot.
//
// Loaded before studio.js: every function here runs after the map exists, so it
// can use the map, the state and the small helpers declared there.

let spotAt = null;

function panel(html) {
  $("panel-body").innerHTML = html;
}

function ageOf(postedAt) {
  const days = Math.floor((Date.now() - Date.parse(postedAt)) / 86400000);
  if (!Number.isFinite(days)) return "—";
  if (days <= 0) return "now";
  if (days < 7) return `${days}d`;
  if (days < 60) return `${Math.floor(days / 7)}w`;
  return `${Math.floor(days / 30)}mo`;
}

function setSelected(lon, lat) {
  map.getSource("selected").setData(
    Number.isFinite(lon) && Number.isFinite(lat)
      ? { type: "FeatureCollection", features: [point(lon, lat, {})] }
      : empty(),
  );
}

function focusPerson(handle) {
  const mine = state.pins
    .filter((p) => p.person === handle)
    .sort((a, b) => String(a.posted_at).localeCompare(String(b.posted_at)));
  map.setFilter("pin-dim", ["all", ["!", ["has", "point_count"]],
    ["!=", ["get", "person"], handle]]);
  map.setFilter("pin-focus", ["all", ["!", ["has", "point_count"]],
    ["==", ["get", "person"], handle]]);
  map.getSource("trail").setData(mine.length > 1 ? {
    type: "FeatureCollection",
    features: [{
      type: "Feature", properties: {},
      geometry: { type: "LineString", coordinates: mine.map((p) => [p.lon, p.lat]) },
    }],
  } : empty());
  setSelected(NaN, NaN);
  return mine;
}

function clearFocus() {
  map.setFilter("pin-dim", ["==", ["get", "person"], "\u0000"]);
  map.setFilter("pin-focus", ["==", ["get", "person"], "\u0000"]);
  map.getSource("trail").setData(empty());
}

function fitToPins(pins) {
  if (!pins.length) return;
  const first = [pins[0].lon, pins[0].lat];
  const bounds = pins.reduce(
    (box, p) => box.extend([p.lon, p.lat]),
    new maplibregl.LngLatBounds(first, first),
  );
  map.fitBounds(bounds, { padding: 90, maxZoom: 15, duration: 600 });
}

function openLightbox(src) {
  $("lightbox").querySelector("img").src = src;
  $("lightbox").hidden = false;
}

async function saveNote(person, note, status) {
  try {
    const saved = await api("/api/people-notes", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ person, note, status }),
    });
    state.notes[saved.person] = saved;
    toast("saved");
  } catch {
    toast("could not save the note");
  }
}

async function visitSpot(id) {
  try {
    const marked = await api(`/api/spots/${encodeURIComponent(id)}/visited`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: "{}",
    });
    const index = state.spots.findIndex((s) => String(s.id) === String(marked.id));
    if (index >= 0) state.spots[index] = marked;
    paintMap();
    paintLists();
    showSpot(marked);
    toast("marked visited");
  } catch {
    toast("could not mark that spot");
  }
}

async function deleteSpot(id) {
  try {
    const res = await fetch(`/api/spots/${encodeURIComponent(id)}`, { method: "DELETE" });
    if (!res.ok) throw new Error(String(res.status));
    state.spots = state.spots.filter((s) => String(s.id) !== String(id));
    paintMap();
    paintLists();
    panel('<p class="hint">spot deleted</p>');
    toast("spot deleted");
  } catch {
    toast("could not delete that spot");
  }
}

function openSpotModal(lat, lon, name = "") {
  spotAt = { lat: Number(lat), lon: Number(lon) };
  $("spot-name").value = name;
  $("spot-note").value = "";
  $("modal").hidden = false;
  $("spot-name").focus();
}

function showPin(p) {
  const note = state.notes[p.person] || {};
  const status = note.status || "seen";
  state.selection = { kind: "pin", id: p.id };
  clearFocus();
  setSelected(p.lon, p.lat);
  panel(`
    <div class="card">
      <h1>${esc(p.person)}</h1>
      ${p.place ? `<div class="place">${esc(p.place)}</div>` : ""}
      <div class="age">${ageOf(p.posted_at)}</div>
      <div class="row"><span>${esc(p.how || "unknown")}</span><span>${Math.round((p.confidence || 0) * 100)}%</span></div>
      ${p.thumb ? `<img class="thumb" src="${esc(p.thumb)}" alt="">` : ""}
      ${p.tagged?.length ? `<div class="pills">${p.tagged.map((t) => `<span class="pill">${esc(t)}</span>`).join("")}</div>` : ""}
      ${p.caption ? `<p class="cap">${esc(p.caption)}</p>` : ""}
      ${p.url ? `<div class="links"><a href="${esc(p.url)}" target="_blank" rel="noreferrer">instagram</a></div>` : ""}
      <hr>
      <label class="field">status
        <select id="status">${["seen", "met", "avoid"].map((s) => `<option ${s === status ? "selected" : ""}>${s}</option>`).join("")}</select>
      </label>
      <textarea id="note" placeholder="what i know about them">${esc(note.note || "")}</textarea>
      <div class="actions">
        <button id="save-note">save</button>
        <button class="dim" id="open-person">their trail</button>
        <button class="dim" id="route">route here</button>
        <button class="dim" id="spot">spot here</button>
      </div>
    </div>`);
  $("save-note").onclick = () => saveNote(p.person, $("note").value, $("status").value);
  $("open-person").onclick = () => showPerson(p.person);
  $("route").onclick = () => Router.start(p.lat, p.lon);
  $("spot").onclick = () => openSpotModal(p.lat, p.lon, p.person);
  const thumb = document.querySelector("#panel-body .thumb");
  if (thumb) thumb.onclick = () => openLightbox(thumb.src);
  map.flyTo({ center: [p.lon, p.lat], zoom: Math.max(map.getZoom(), 15.5), duration: 500 });
}

function showPerson(handle) {
  const mine = focusPerson(handle);
  const hours = new Array(24).fill(0);
  mine.forEach((p) => { const h = new Date(p.posted_at).getHours(); if (h >= 0) hours[h]++; });
  const peak = Math.max(...hours, 1);
  const places = [...new Set(mine.map((p) => p.place).filter(Boolean))];
  const note = state.notes[handle] || {};
  panel(`
    <div class="card">
      <h1>${esc(handle)}</h1>
      <div class="place">${esc(places.slice(0, 3).join("  ·  "))}</div>
      <div class="age">${mine.filter((p) => p.fresh).length}</div>
      <div class="row"><span>fresh of ${mine.length}</span><span>${places.length} places</span></div>
      <div class="bars">${hours.map((n) => `<i style="height:${Math.max(2, (n / peak) * 34)}px;opacity:${n ? 0.85 : 0.12}"></i>`).join("")}</div>
      <div class="row"><span>00</span><span>12</span><span>23</span></div>
      <hr>
      <textarea id="note" placeholder="what i know about them">${esc(note.note || "")}</textarea>
      <div class="actions"><button id="save-note">save</button></div>
      <hr>
      <ul class="trail">
        ${mine.slice().reverse().map((p) => `<li data-pin="${esc(p.id)}"><span>${esc(p.place || `${p.lat.toFixed(4)}, ${p.lon.toFixed(4)}`)}</span><span>${esc((p.posted_at || "").slice(0, 10))}</span></li>`).join("")}
      </ul>
    </div>`);
  $("save-note").onclick = () => saveNote(handle, $("note").value,
    state.notes[handle]?.status || "seen");
  $("panel-body").querySelectorAll("[data-pin]").forEach((li) => {
    li.onclick = () => {
      const pin = state.pins.find((p) => String(p.id) === li.dataset.pin);
      if (pin) showPin(pin);
    };
  });
  fitToPins(mine);
}

function showPlace(name) {
  const mine = state.pins.filter((p) => p.place === name);
  const people = [...new Set(mine.map((p) => p.person))];
  clearFocus();
  setSelected(NaN, NaN);
  const here = state.places.find((p) => p.name === name) || {};
  panel(`
    <div class="card">
      <h1>${esc(name)}</h1>
      <div class="place">${mine.length} pins · ${people.length} people</div>
      <div class="pills">${people.map((p) => `<span class="pill person" data-person="${esc(p)}">${esc(p)}</span>`).join("")}</div>
      <hr>
      <ul class="trail">
        ${mine.map((p) => `<li data-pin="${esc(p.id)}"><span>${esc(p.person)}</span><span>${esc((p.posted_at || "").slice(0, 10))}</span></li>`).join("")}
      </ul>
      <div class="actions">
        ${here.lat != null ? '<button id="route">route here</button><button class="dim" id="spot">spot here</button>' : ""}
      </div>
    </div>`);
  $("panel-body").querySelectorAll("[data-pin]").forEach((li) => {
    li.onclick = () => {
      const pin = state.pins.find((p) => String(p.id) === li.dataset.pin);
      if (pin) showPin(pin);
    };
  });
  $("panel-body").querySelectorAll("[data-person]").forEach((el) => {
    el.onclick = () => showPerson(el.dataset.person);
  });
  if (here.lat != null) {
    $("route").onclick = () => Router.start(here.lat, here.lon);
    $("spot").onclick = () => openSpotModal(here.lat, here.lon, name);
  }
  fitToPins(mine);
}

function showSpot(s) {
  state.selection = { kind: "spot", id: s.id };
  clearFocus();
  setSelected(Number(s.lon), Number(s.lat));
  panel(`
    <div class="card">
      <h1>${esc(s.name || "spot")}</h1>
      <div class="place">${Number(s.lat).toFixed(5)}, ${Number(s.lon).toFixed(5)}</div>
      ${s.note ? `<p class="cap">${esc(s.note)}</p>` : ""}
      <div class="row"><span>${esc((s.created || "").slice(0, 10))}</span><span>${esc(s.source || "")}</span></div>
      <div class="row"><span>${s.visited ? `visited ${esc(String(s.visited).slice(0, 10))}` : "not visited"}</span></div>
      <div class="actions">
        <button id="visit">${s.visited ? "visited" : "mark visited"}</button>
        <button class="dim" id="route">route here</button>
        <button class="dim" id="del">delete</button>
      </div>
    </div>`);
  $("visit").onclick = () => visitSpot(s.id);
  $("route").onclick = () => Router.start(Number(s.lat), Number(s.lon));
  $("del").onclick = () => deleteSpot(s.id);
  map.flyTo({ center: [Number(s.lon), Number(s.lat)], zoom: 17, duration: 500 });
}

$("spots").onclick = (e) => {
  const li = e.target.closest("[data-spot]");
  if (!li) return;
  const spot = state.spots.find((s) => String(s.id) === String(li.dataset.spot));
  if (spot) showSpot(spot);
};

$("spot-cancel").onclick = () => { $("modal").hidden = true; };
$("lightbox").onclick = () => { $("lightbox").hidden = true; };

$("spot-form").onsubmit = async (e) => {
  e.preventDefault();
  if (!spotAt) return;
  const body = {
    lat: spotAt.lat, lon: spotAt.lon,
    name: $("spot-name").value.trim() || "spot",
    note: $("spot-note").value.trim(),
  };
  try {
    const made = await api("/api/spots", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    state.spots.unshift(made);
    $("modal").hidden = true;
    paintMap();
    paintLists();
    toast("spot saved");
  } catch {
    toast("could not save the spot");
  }
};
