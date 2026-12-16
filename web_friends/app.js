(() => {
  "use strict";

  const STORAGE_KEY = "maps_friends_session_v1";
  const ROOM_CACHE_KEY = "maps_friends_room_cache_v1";
  const DEVICE_KEY = "maps_friends_device_id";
  const STATE_STALE_MS = 15000;
  const EMOJIS = ["👋", "🔥", "🐉", "👾", "🛹", "🌙"];
  const COLORS = ["#C6FF3D", "#38BDF8", "#F472B6", "#FB923C", "#A78BFA", "#34D399"];
  const LONDON_CENTER = [-0.1276, 51.5072];
  const LONDON_BOUNDS = [[-0.55, 51.25], [0.36, 51.73]];

  const $ = (id) => document.getElementById(id);
  let memDeviceId = null;

  const state = {
    session: loadSession(),
    room: null,
    geofences: [],
    map: null,
    mapReady: false,
    mapGen: 0,
    stateSeq: 0,
    sheetGen: 0,
    searchSeq: 0,
    markers: new Map(),
    spotMarkers: new Map(),
    fix: null,
    lastPingAt: 0,
    lastPingFix: null,
    watchId: null,
    pollTimer: null,
    bumpsPrimed: false,
    seenBumpId: null,
    activeRoute: null,
    noticeTimer: null,
    selectedColor: COLORS[0],
    lastStateAt: 0,
    stateError: "",
    offline: false,
    stateFromCache: false,
  };

  function esc(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function normCode(str) {
    return String(str || "").replace(/[^A-Za-z0-9]/g, "").toUpperCase();
  }

  function clampEmoji(str) {
    const clean = Array.from(String(str || "").trim()).slice(0, 4).join("");
    return clean || "👋";
  }

  function loadSession() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      return parsed && parsed.member_token ? parsed : null;
    } catch {
      return null;
    }
  }

  function saveSession(session) {
    state.session = session;
    try {
      if (session) {
        localStorage.setItem(STORAGE_KEY, JSON.stringify(session));
      } else {
        localStorage.removeItem(STORAGE_KEY);
      }
    } catch {
      // Private Browsing fallback: session stays in memory for this tab
    }
  }

  function cacheRoomState(data) {
    if (!state.session || !data || !data.room) return;
    try {
      localStorage.setItem(ROOM_CACHE_KEY, JSON.stringify({
        room_id: data.room.id,
        saved_at: Date.now(),
        data,
      }));
    } catch {
      // Private Browsing fallback: room stays cached in memory only
    }
  }

  function loadRoomCache(roomId) {
    if (!roomId) return null;
    try {
      const raw = localStorage.getItem(ROOM_CACHE_KEY);
      if (!raw) return null;
      const parsed = JSON.parse(raw);
      if (!parsed || !parsed.data || !parsed.data.room) return null;
      const cachedRoomId = parsed.data.room.id || parsed.room_id;
      if (cachedRoomId !== roomId) return null;
      if (!Number.isFinite(parsed.saved_at)) return null;
      return parsed;
    } catch {
      return null;
    }
  }

  function clearRoomCache() {
    try { localStorage.removeItem(ROOM_CACHE_KEY); } catch { /* ignore */ }
  }

  function hydrateRoomFromCache() {
    const sess = state.session;
    const cached = loadRoomCache(sess && sess.room_id);
    if (!cached) return false;
    const data = cached.data;
    data.me = (data.members || []).find((m) => m.id === data.me_id) || null;
    state.room = data;
    state.lastStateAt = cached.saved_at;
    state.stateFromCache = true;
    state.stateError = "";
    return true;
  }

  function deviceId() {
    if (memDeviceId) return memDeviceId;
    try {
      const saved = localStorage.getItem(DEVICE_KEY);
      if (saved) {
        memDeviceId = saved;
        return saved;
      }
    } catch (err) {
      console.debug("storage read unavailable", err);
    }
    const id = (crypto && crypto.randomUUID)
      ? crypto.randomUUID()
      : "web-" + Math.random().toString(36).slice(2) + Date.now().toString(36);
    memDeviceId = id;
    try { localStorage.setItem(DEVICE_KEY, id); } catch (err) { console.debug("storage write unavailable", err); }
    return id;
  }

  function toFix(pos) {
    const c = pos && pos.coords;
    if (!c || !Number.isFinite(c.latitude) || !Number.isFinite(c.longitude)) return null;
    const acc = Number.isFinite(c.accuracy) && c.accuracy >= 0 ? c.accuracy : null;
    const spd = Number.isFinite(c.speed) && c.speed >= 0 ? c.speed : null;
    const hdg = Number.isFinite(c.heading) && c.heading >= 0 && c.heading <= 360 ? c.heading : null;
    return {
      lat: c.latitude,
      lon: c.longitude,
      accuracy_m: acc,
      speed_mps: spd,
      heading: hdg,
    };
  }

  async function api(path, opts = {}) {
    const headers = Object.assign({ "Content-Type": "application/json" }, opts.headers || {});
    if (state.session && state.session.member_token) {
      headers["X-Friend-Token"] = state.session.member_token;
    }
    const resp = await fetch(path, {
      method: opts.method || "GET",
      headers,
      body: opts.body ? JSON.stringify(opts.body) : undefined,
    });
    const text = await resp.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch { data = { error: text }; }
    if (resp.status === 401 && state.session) {
      leaveLocal("Session expired — rejoin the room");
      throw new Error("Session expired");
    }
    if (!resp.ok) {
      throw new Error(data.error || `HTTP ${resp.status}`);
    }
    return data;
  }

  function notice(msg, isError = false) {
    const el = $("notice-banner");
    el.textContent = msg;
    el.className = `notice-banner ${isError ? "err" : "ok"}`;
    clearTimeout(state.noticeTimer);
    state.noticeTimer = setTimeout(() => el.classList.add("hidden"), 3200);
  }

  function haversineM(lat1, lon1, lat2, lon2) {
    const R = 6371000;
    const toRad = (d) => d * Math.PI / 180;
    const dLat = toRad(lat2 - lat1);
    const dLon = toRad(lon2 - lon1);
    const a = Math.sin(dLat / 2) ** 2 +
      Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) ** 2;
    return 2 * R * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a));
  }

  function fmtDist(m) {
    if (m == null || !isFinite(m)) return "";
    return m < 1000 ? `${Math.round(m)} m` : `${(m / 1000).toFixed(1)} km`;
  }

  function fmtAgo(epochSec) {
    if (!epochSec) return "";
    const diff = Math.max(0, Math.floor(Date.now() / 1000) - epochSec);
    if (diff < 60) return "now";
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return `${Math.floor(diff / 86400)}d ago`;
  }

  function fmtSpeed(mps) {
    if (mps == null || mps < 0.7) return "";
    return `${Math.round(mps * 2.23694)} mph`;
  }

  function fmtClock(iso) {
    if (!iso) return "";
    const m = String(iso).match(/(\d{2}:\d{2})/);
    return m ? m[1] : "";
  }

  function localDateKey() {
    const d = new Date();
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, "0");
    const day = String(d.getDate()).padStart(2, "0");
    return `${y}-${m}-${day}`;
  }

  function tripEtaMin(trip) {
    if (!trip) return null;
    if (typeof trip.eta_minutes === "number") return Math.max(0, Math.round(trip.eta_minutes));
    if (typeof trip.eta_ts === "number") {
      return Math.max(0, Math.round((trip.eta_ts - Date.now() / 1000) / 60));
    }
    return null;
  }

  function validColor(c) {
    return /^#[0-9A-Fa-f]{6}$/.test(c || "") ? c : "#C6FF3D";
  }

  // ---- Map --------------------------------------------------------------

  async function initMap() {
    if (state.map) return;
    const gen = ++state.mapGen;
    let style;
    try {
      const resp = await fetch("/f/style.json");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      style = await resp.json();
      const origin = window.location.origin;
      if (style && style.glyphs && style.glyphs.startsWith("/")) {
        style.glyphs = origin + style.glyphs;
      }
      if (style && style.sources) {
        Object.values(style.sources).forEach((src) => {
          if (src && Array.isArray(src.tiles)) {
            src.tiles = src.tiles.map((u) => (u.startsWith("/") ? origin + u : u));
          }
        });
      }
    } catch {
      style = { version: 8, sources: {}, layers: [] };
    }
    if (gen !== state.mapGen || !state.session || state.map) return;
    state.map = new maplibregl.Map({
      container: "map",
      style,
      center: LONDON_CENTER,
      zoom: 12,
      maxBounds: LONDON_BOUNDS,
      attributionControl: false,
      transformRequest: (url) => {
        if (state.session && state.session.member_token && url.includes("/f/tiles/")) {
          const sep = url.includes("?") ? "&" : "?";
          return { url: `${url}${sep}t=${encodeURIComponent(state.session.member_token)}` };
        }
        return { url };
      },
    });
    state.map.on("load", () => {
      if (gen !== state.mapGen || !state.map) return;
      state.mapReady = true;
      state.map.addSource("active-route", {
        type: "geojson",
        data: { type: "FeatureCollection", features: [] },
      });
      state.map.addLayer({
        id: "active-route-casing",
        type: "line",
        source: "active-route",
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#07080A", "line-width": 8, "line-opacity": 0.75 },
      });
      state.map.addLayer({
        id: "active-route-line",
        type: "line",
        source: "active-route",
        layout: { "line-cap": "round", "line-join": "round" },
        paint: { "line-color": "#38BDF8", "line-width": 4.5 },
      });
      if (state.activeRoute) {
        paintRouteSource(state.activeRoute.coords);
      }
      renderMapOverlays();
      state.map.on("click", async (ev) => {
        if (!state.session) return;
        const clickGen = state.sheetGen;
        const { lat, lng } = ev.lngLat;
        const feats = state.map.queryRenderedFeatures(ev.point) || [];
        const named = feats.find((f) => f && f.properties && (f.properties.name || f.properties["name:en"]));
        if (named) {
          const p = named.properties;
          openPlace({
            name: String(p["name:en"] || p.name || ""),
            kind: String(p.subclass || p.class || named.sourceLayer || ""),
            lat,
            lon: lng,
          });
          return;
        }
        try {
          const rev = await api(`/f/reverse?lat=${lat.toFixed(6)}&lon=${lng.toFixed(6)}`);
          if (clickGen !== state.sheetGen) return;
          openPlace({
            name: rev.name || rev.street || rev.area || "Dropped pin",
            kind: rev.area || rev.postcode || "London",
            detail: [rev.street, rev.area, rev.postcode].filter(Boolean).join(" · "),
            lat,
            lon: lng,
          });
        } catch (err) {
          console.debug("reverse failed", err);
        }
      });
    });
  }

  function paintRouteSource(coordsLatLon) {
    if (!state.mapReady || !state.map || !state.map.getSource("active-route")) return;
    const features = coordsLatLon && coordsLatLon.length >= 2 ? [{
      type: "Feature",
      geometry: {
        type: "LineString",
        coordinates: coordsLatLon.map(([lat, lon]) => [lon, lat]),
      },
    }] : [];
    state.map.getSource("active-route").setData({ type: "FeatureCollection", features });
  }

  function flyTo(lat, lon, zoom = 15) {
    if (!state.map || lat == null || lon == null) return;
    state.map.flyTo({ center: [lon, lat], zoom, speed: 1.5 });
  }

  function fitPoints(pts) {
    if (!state.map || !pts.length) return;
    if (pts.length === 1) {
      flyTo(pts[0][0], pts[0][1], 15);
      return;
    }
    const bounds = new maplibregl.LngLatBounds();
    pts.forEach(([lat, lon]) => bounds.extend([lon, lat]));
    state.map.fitBounds(bounds, { padding: { top: 130, bottom: 130, left: 48, right: 48 }, maxZoom: 15.5 });
  }

  function setRouteLine(coordsLatLon, label) {
    state.activeRoute = coordsLatLon && coordsLatLon.length >= 2 ? { coords: coordsLatLon, label } : null;
    paintRouteSource(state.activeRoute ? state.activeRoute.coords : null);
    const pill = $("route-pill");
    if (state.activeRoute) {
      pill.innerHTML = `<span>${esc(label)}</span><button type="button" class="x-btn" id="route-clear">✕</button>`;
      pill.classList.remove("hidden");
      $("route-clear").onclick = () => setRouteLine(null, "");
      fitPoints(state.activeRoute.coords);
    } else {
      pill.classList.add("hidden");
    }
  }

  function renderMapOverlays() {
    if (!state.map || !state.room) return;
    const me = state.room.me;
    const members = state.room.members || [];
    const keepIds = new Set();

    members.forEach((m) => {
      if (m.lat == null || m.lon == null || m.ghost_mode) return;
      keepIds.add(m.id);
      const isMe = !!(me && m.id === me.id);
      const color = validColor(m.color);
      const eta = tripEtaMin(m.trip);
      const tagText = m.trip && m.trip.dest_name
        ? `${m.name} → ${m.trip.dest_name}${eta != null ? ` ${eta}m` : ""}`
        : m.name;

      let entry = state.markers.get(m.id);
      if (!entry) {
        const el = document.createElement("div");
        el.className = "map-marker";
        el.innerHTML = `<div class="map-marker-dot"></div><div class="map-marker-tag"></div>`;
        el.onclick = (e) => { e.stopPropagation(); (isMe ? openRoomSheet() : openMemberSheet(m.id)); };
        const marker = new maplibregl.Marker({ element: el, anchor: "bottom" })
          .setLngLat([m.lon, m.lat])
          .addTo(state.map);
        entry = { marker, el };
        state.markers.set(m.id, entry);
      } else {
        entry.marker.setLngLat([m.lon, m.lat]);
        entry.el.onclick = (e) => { e.stopPropagation(); (isMe ? openRoomSheet() : openMemberSheet(m.id)); };
      }
      const dot = entry.el.querySelector(".map-marker-dot");
      dot.textContent = m.emoji || "👋";
      dot.style.borderColor = color;
      entry.el.querySelector(".map-marker-tag").textContent = tagText;
    });

    for (const [id, entry] of state.markers.entries()) {
      if (!keepIds.has(id)) {
        entry.marker.remove();
        state.markers.delete(id);
      }
    }

    const spots = state.room.spots || [];
    const keepSpots = new Set();
    spots.forEach((s) => {
      keepSpots.add(s.id);
      let entry = state.spotMarkers.get(s.id);
      if (!entry) {
        const el = document.createElement("div");
        el.onclick = (e) => { e.stopPropagation(); openSpotsSheet(s.id); };
        const marker = new maplibregl.Marker({ element: el })
          .setLngLat([s.lon, s.lat])
          .addTo(state.map);
        entry = { marker, el };
        state.spotMarkers.set(s.id, entry);
      } else {
        entry.marker.setLngLat([s.lon, s.lat]);
      }
      const rawCat = String(s.category || "spot").toLowerCase();
      const cat = rawCat === "meetup" || rawCat === "backup" ? rawCat : "spot";
      const role = cat === "meetup" ? "Meetup" : cat === "backup" ? "Backup" : "Spot";
      entry.el.className = `spot-marker ${cat}`;
      entry.el.title = `${role}: ${s.name}`;
      entry.el.dataset.category = cat;
      entry.el.dataset.spotName = s.name;
      if (entry.el.setAttribute) entry.el.setAttribute("aria-label", `${role}: ${s.name}`);
      entry.el.innerHTML = cat === "spot" ? "" : `<span class="spot-tag">${role}</span>`;
    });
    for (const [id, entry] of state.spotMarkers.entries()) {
      if (!keepSpots.has(id)) {
        entry.marker.remove();
        state.spotMarkers.delete(id);
      }
    }
  }

  // ---- GPS + Polling ----------------------------------------------------

  function startGps() {
    if (!("geolocation" in navigator) || state.watchId != null) return;
    state.watchId = navigator.geolocation.watchPosition(
      (pos) => {
        const fix = toFix(pos);
        if (!fix) return;
        const first = !state.fix;
        state.fix = fix;
        if (first) flyTo(fix.lat, fix.lon, 14);
        maybePing(first);
      },
      (err) => {
        if (err && err.code === 1) {
          stopGps();
          notice("Allow Location in Safari settings to share your dot", true);
        }
      },
      { enableHighAccuracy: true, maximumAge: 10000, timeout: 15000 }
    );
  }

  function stopGps() {
    if (state.watchId != null && "geolocation" in navigator) {
      navigator.geolocation.clearWatch(state.watchId);
      state.watchId = null;
    }
  }

  function requestFreshFix(andFly = false) {
    if (!("geolocation" in navigator)) return;
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        const fix = toFix(pos);
        if (!fix) return;
        state.fix = fix;
        if (andFly) flyTo(fix.lat, fix.lon, 16);
        maybePing(true);
        startGps();
      },
      (err) => {
        if (andFly && err && err.code === 1) {
          notice("Allow Location in Safari settings", true);
        }
      },
      { enableHighAccuracy: true, maximumAge: 5000, timeout: 12000 }
    );
  }

  async function maybePing(force = false) {
    if (!state.session || !state.fix) return;
    if (state.room && state.room.me && state.room.me.ghost_mode) return;
    const now = Date.now();
    const moved = state.lastPingFix
      ? haversineM(state.lastPingFix.lat, state.lastPingFix.lon, state.fix.lat, state.fix.lon)
      : 9999;
    if (!force && now - state.lastPingAt < 12000 && moved < 20) return;
    const sentFix = { ...state.fix };
    try {
      await api("/f/ping", { method: "POST", body: sentFix });
      state.lastPingAt = Date.now();
      state.lastPingFix = sentFix;
    } catch {
      // retry on next tick
    }
  }

  function ageLabel(ms) {
    if (ms == null || !Number.isFinite(ms)) return "unknown time";
    const sec = Math.max(0, Math.round(ms / 1000));
    if (sec < 5) return "just now";
    if (sec < 60) return `${sec}s ago`;
    const min = Math.floor(sec / 60);
    if (min < 60) return `${min}m ago`;
    return `${Math.floor(min / 60)}h ago`;
  }

  function isOfflineNow() {
    return Boolean(state.offline) || (typeof navigator !== "undefined" && navigator.onLine === false);
  }

  function freshnessInfo() {
    if (!state.session) return null;
    const ageMs = state.lastStateAt ? Math.max(0, Date.now() - state.lastStateAt) : null;
    const offline = isOfflineNow();
    const failed = Boolean(state.stateError);
    if (offline || failed) {
      const label = offline ? "Offline" : "Connection issue";
      if (!state.room) return { kind: "offline", text: `${label} — no cached room data yet.` };
      return {
        kind: "offline",
        text: `${label} — showing cached room data from ${ageLabel(ageMs)} (not live). Meetup + backup pins stay available.`,
      };
    }
    if (state.room && ageMs != null && ageMs >= STATE_STALE_MS) {
      return {
        kind: "outdated",
        text: `Outdated — room data last updated ${ageLabel(ageMs)} (not live). Reconnecting…`,
      };
    }
    return { kind: "live", text: "" };
  }

  function renderFreshness() {
    const banner = $("freshness-banner");
    const dot = $("room-dot");
    const info = freshnessInfo();
    const mode = info ? info.kind : "live";
    if (dot) dot.className = `dot ${mode === "live" ? "live" : mode === "outdated" ? "stale" : "offline"}`;
    if (!banner) return;
    if (!info || mode === "live") {
      banner.classList.add("hidden");
      banner.textContent = "";
      return;
    }
    banner.textContent = info.text;
    banner.className = `freshness-banner ${mode === "outdated" ? "warn" : "err"}`;
    banner.classList.remove("hidden");
  }

  async function refreshState() {
    if (!state.session) return;
    const seq = ++state.stateSeq;
    try {
      const data = await api("/f/state");
      if (seq !== state.stateSeq || !state.session) return;
      data.me = (data.members || []).find((m) => m.id === data.me_id) || null;
      state.room = data;
      state.lastStateAt = Date.now();
      state.stateError = "";
      state.offline = false;
      state.stateFromCache = false;
      cacheRoomState(data);
      renderHud();
      renderMapOverlays();
      checkIncomingBump();
      renderFreshness();
    } catch (err) {
      if (seq !== state.stateSeq || !state.session) return;
      const msg = (err && err.message) || "Offline";
      state.stateError = msg;
      if ((typeof navigator !== "undefined" && navigator.onLine === false) ||
          /failed to fetch|network|offline|load failed|timed? ?out/i.test(msg)) {
        state.offline = true;
      }
      if (state.room) {
        renderHud();
        renderMapOverlays();
      }
      renderFreshness();
      notice(msg, true);
    }
  }

  function startPolling() {
    stopPolling();
    refreshState();
    renderFreshness();
    state.pollTimer = setInterval(() => {
      renderFreshness();
      if (document.visibilityState === "visible") {
        refreshState();
        maybePing(false);
      }
    }, 5000);
  }

  function stopPolling() {
    if (state.pollTimer) {
      clearInterval(state.pollTimer);
      state.pollTimer = null;
    }
  }

  function checkIncomingBump() {
    const me = state.room && state.room.me;
    const bumps = (state.room && state.room.bumps) || [];
    if (!me) return;
    const mine = bumps.filter((b) => b.to_id === me.id);
    if (!state.bumpsPrimed) {
      state.bumpsPrimed = true;
      state.seenBumpId = mine.length ? mine[0].id : null;
      return;
    }
    if (!mine.length) return;
    const newest = mine[0];
    if (newest.id === state.seenBumpId) return;
    state.seenBumpId = newest.id;
    const banner = $("bump-banner");
    banner.innerHTML = `
      <span style="font-size:20px">${esc(newest.emoji || "👋")}</span>
      <span style="flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
        <strong>${esc(newest.from_name || "Friend")}</strong> ${esc(newest.text || "bumped you")}
      </span>
      <button type="button" id="bump-reply">Back</button>
      ${newest.lat != null ? '<button type="button" id="bump-show" style="color:var(--route)">Show</button>' : ""}
      <button type="button" class="x-btn" id="bump-dismiss">✕</button>
    `;
    banner.classList.remove("hidden");
    $("bump-reply").onclick = async () => {
      banner.classList.add("hidden");
      await sendBump(newest.from_id, newest.emoji || "👋");
    };
    if ($("bump-show")) {
      $("bump-show").onclick = () => {
        banner.classList.add("hidden");
        flyTo(newest.lat, newest.lon, 16);
      };
    }
    $("bump-dismiss").onclick = () => banner.classList.add("hidden");
  }

  // ---- HUD rendering ----------------------------------------------------

  function renderHud() {
    const room = state.room;
    const sess = state.session;
    if (!sess) return;
    $("room-name").textContent = (room && room.room && room.room.name) || sess.room_name || "Room";
    const members = (room && room.members) || [];
    const me = room && room.me;
    const liveCount = members.filter((m) => m.lat != null && !m.ghost_mode).length;
    $("room-count").textContent = String(liveCount);

    const ghostBtn = $("btn-ghost");
    const isGhost = !!(me && me.ghost_mode);
    ghostBtn.textContent = isGhost ? "Ghost on" : "Ghost";
    ghostBtn.className = isGhost ? "chip danger active" : "chip";

    const strip = $("member-strip");
    const ordered = [...members].sort((a, b) => {
      if (me && a.id === me.id) return -1;
      if (me && b.id === me.id) return 1;
      return (b.updated_at || 0) - (a.updated_at || 0);
    });
    strip.innerHTML = ordered.map((m) => {
      const isMe = me && m.id === me.id;
      const color = validColor(m.color);
      const dist = (!isMe && me && me.lat != null && m.lat != null)
        ? fmtDist(haversineM(me.lat, me.lon, m.lat, m.lon))
        : "";
      const eta = tripEtaMin(m.trip);
      const trip = m.trip && m.trip.dest_name
        ? `→ ${m.trip.dest_name}${eta != null ? ` · ${eta}m` : ""}`
        : "";
      const subParts = [
        m.ghost_mode ? "ghost mode" : "",
        m.status_text || "",
        m.place_name || "",
        dist,
        fmtSpeed(m.speed_mps),
        m.battery_pct != null ? `${m.battery_pct}%${m.charging ? "⚡" : ""}` : "",
      ].filter(Boolean);
      const sub = trip || subParts.join(" · ") || (m.lat != null ? fmtAgo(m.updated_at) : "no fix yet");
      return `
        <div class="member-card" data-mid="${esc(m.id)}">
          <div class="avatar" style="border-color:${color};background:${color}22">${esc(m.emoji || "👋")}</div>
          <div class="member-meta">
            <div class="member-name">${esc(m.name)}${isMe ? " (you)" : ""}</div>
            <div class="member-sub ${trip ? "trip" : ""}">${esc(sub)}</div>
          </div>
          ${isMe ? "" : `<button class="wave-btn" type="button" data-wave="${esc(m.id)}">👋</button>`}
        </div>
      `;
    }).join("");

    strip.querySelectorAll(".member-card").forEach((card) => {
      card.onclick = (e) => {
        if (e.target.closest("[data-wave]")) return;
        const id = card.getAttribute("data-mid");
        if (me && id === me.id) {
          if (me.lat != null) flyTo(me.lat, me.lon, 15.5);
          else if (state.fix) flyTo(state.fix.lat, state.fix.lon, 15.5);
          else openRoomSheet();
        } else {
          openMemberSheet(id);
        }
      };
    });
    strip.querySelectorAll("[data-wave]").forEach((btn) => {
      btn.onclick = (e) => {
        e.stopPropagation();
        sendBump(btn.getAttribute("data-wave"), "👋");
      };
    });
  }

  // ---- Sheet helper + iOS keyboard viewport sync ------------------------

  function openSheet(title, sub, html) {
    const gen = ++state.sheetGen;
    $("sheet-title").textContent = title;
    $("sheet-sub").textContent = sub || "";
    $("sheet-body").innerHTML = html;
    $("sheet-backdrop").classList.remove("hidden");
    $("sheet").classList.remove("hidden");
    syncSheetKeyboard();
    return gen;
  }

  function closeSheet() {
    state.sheetGen++;
    $("sheet-backdrop").classList.add("hidden");
    $("sheet").classList.add("hidden");
    $("sheet").style.bottom = "0px";
    $("sheet").style.maxHeight = "";
  }

  function syncSheetKeyboard() {
    const sheet = $("sheet");
    if (!sheet || sheet.classList.contains("hidden") || !window.visualViewport) return;
    const vv = window.visualViewport;
    const kb = Math.max(0, window.innerHeight - vv.height - vv.offsetTop);
    sheet.style.bottom = `${Math.round(kb)}px`;
    sheet.style.maxHeight = `${Math.max(220, Math.round(vv.height * 0.85))}px`;
  }

  if (window.visualViewport) {
    window.visualViewport.addEventListener("resize", syncSheetKeyboard);
    window.visualViewport.addEventListener("scroll", syncSheetKeyboard);
  }

  // ---- Actions ----------------------------------------------------------

  async function sendBump(toId, emoji, text = "") {
    try {
      const body = { to_id: toId, emoji };
      if (text) body.text = text;
      if (state.fix && !(state.room && state.room.me && state.room.me.ghost_mode)) {
        body.lat = state.fix.lat;
        body.lon = state.fix.lon;
      }
      await api("/f/bump", { method: "POST", body });
      const target = ((state.room && state.room.members) || []).find((m) => m.id === toId);
      notice(`Sent ${emoji} to ${(target && target.name) || "them"}`);
      refreshState();
    } catch (err) {
      notice(err.message, true);
    }
  }

  async function checkIn(placeName, lat, lon) {
    try {
      await api("/f/checkin", { method: "POST", body: { place_name: placeName || "Here", lat, lon } });
      notice(`Checked in at ${placeName || "here"}`);
      refreshState();
    } catch (err) {
      notice(err.message, true);
    }
  }

  async function shareTrip(destName, toLat, toLon, mode, etaMinutes) {
    try {
      await api("/f/trip", {
        method: "POST",
        body: {
          dest_name: destName,
          dest_lat: toLat,
          dest_lon: toLon,
          mode,
          eta_minutes: Math.max(1, Math.round(etaMinutes || 15)),
        },
      });
      notice(`Sharing ETA to ${destName}`);
      refreshState();
    } catch (err) {
      notice(err.message, true);
    }
  }

  function appleDirectionsUrl(lat, lon, mode = "transit") {
    const flag = mode === "foot" || mode === "bike" ? "w" : mode === "car" ? "d" : "r";
    return `https://maps.apple.com/?daddr=${encodeURIComponent(`${lat},${lon}`)}&dirflg=${flag}`;
  }

  function googleDirectionsUrl(lat, lon, mode = "transit") {
    const travel = { transit: "transit", foot: "walking", bike: "bicycling", car: "driving" }[mode] || "transit";
    return `https://www.google.com/maps/dir/?api=1&destination=${encodeURIComponent(`${lat},${lon}`)}&travelmode=${travel}`;
  }

  function externalDirectionLinks(role, lat, lon, mode = "transit") {
    if (lat == null || lon == null) return "";
    const nlat = Number(lat);
    const nlon = Number(lon);
    if (!Number.isFinite(nlat) || !Number.isFinite(nlon)) return "";
    const apple = appleDirectionsUrl(nlat, nlon, mode);
    const google = googleDirectionsUrl(nlat, nlon, mode);
    return `
      <a class="btn small external-dir" data-external-dir="${esc(role)}" data-provider="apple" href="${esc(apple)}" target="_blank" rel="noopener noreferrer">Apple Maps ↗</a>
      <a class="btn small external-dir" data-external-dir="${esc(role)}" data-provider="google" href="${esc(google)}" target="_blank" rel="noopener noreferrer">Google Maps ↗</a>`;
  }

  function fallbackSpots(destName, toLat, toLon) {
    const spots = (state.room && state.room.spots) || [];
    const sameCoords = (s) => (
      toLat != null && toLon != null &&
      Math.abs(Number(s.lat) - Number(toLat)) < 1e-6 &&
      Math.abs(Number(s.lon) - Number(toLon)) < 1e-6
    );
    const destSpot = spots.find((s) => s.name === destName || sameCoords(s)) || null;
    const meetup = spots.find((s) => s.category === "meetup") || destSpot ||
      (destName != null && toLat != null && toLon != null
        ? { id: "dest", name: destName, lat: toLat, lon: toLon, category: "meetup", note: "" }
        : null);
    const backup = spots.find((s) => s.category === "backup") ||
      spots.find((s) => meetup && s.id !== meetup.id && (!destSpot || s.id !== destSpot.id)) || null;
    return { meetup, backup };
  }

  function fallbackSpotsHtml(destName, toLat, toLon, mode, heading) {
    const { meetup, backup } = fallbackSpots(destName, toLat, toLon);
    const renderSpot = (spot, role) => {
      if (!spot) return "";
      const label = role === "meetup" ? "Meetup pin" : "Backup pin";
      return `
        <div class="card fallback-spot" data-fallback="${role}">
          <div class="row-between">
            <strong>${label}: ${esc(spot.name)}</strong>
            <span class="badge">${label}</span>
          </div>
          ${spot.note ? `<div class="muted" style="margin-top:4px">${esc(spot.note)}</div>` : ""}
          <div class="action-row external-row" style="margin-top:8px">
            ${externalDirectionLinks(role, spot.lat, spot.lon, mode)}
          </div>
        </div>`;
    };
    const cards = renderSpot(meetup, "meetup") + renderSpot(backup, "backup");
    if (!cards) return "";
    return `
      <div class="fallback-spots" data-fallback-spots>
        <div class="field-label">${esc(heading || "Meetup and backup pins")}</div>
        ${cards}
      </div>`;
  }

  function renderRouteFailure(destName, toLat, toLon, mode, err) {
    const offline = isOfflineNow();
    const detail = (err && err.message) || "no route";
    const fallback = fallbackSpotsHtml(destName, toLat, toLon, mode, "Meetup and backup pins");
    const card = offline
      ? `<strong>Offline — cached data only</strong><div class="muted" style="margin-top:4px">Live routing is unavailable without a connection. Meetup + backup pins stay visible and external maps still open.</div>`
      : `<strong>Directions provider error</strong><div class="muted" style="margin-top:4px">${esc(detail)}. Meetup + backup pins stay visible; use external maps below.</div>`;
    const body = `
      ${routeModeRow(mode)}
      <div class="card route-failure ${offline ? "offline" : "provider-error"}" role="alert" data-route-failure>
        ${card}
      </div>
      ${fallback}
      <div class="card muted" data-route-fallback-note>Fallback pins stay on the map. Try again when the connection or provider is back.</div>
    `;
    openSheet(`To ${destName}`, offline ? "Offline" : "Provider error", body);
    bindRouteModes(destName, toLat, toLon);
  }

  function routeModeRow(mode) {
    const modes = [
      ["transit", "Tube"],
      ["foot", "Walk"],
      ["bike", "Bike"],
      ["car", "Drive"],
    ];
    return `<div class="pill-row">${modes.map(([k, lbl]) =>
      `<button class="chip ${mode === k ? "active" : ""}" data-rmode="${k}" type="button">${lbl}</button>`
    ).join("")}</div>`;
  }

  function bindRouteModes(destName, toLat, toLon) {
    $("sheet-body").querySelectorAll("[data-rmode]").forEach((b) => {
      b.onclick = () => routeTo(destName, toLat, toLon, b.getAttribute("data-rmode"));
    });
  }

  async function routeTo(destName, toLat, toLon, mode = "transit") {
    if (isOfflineNow()) {
      renderRouteFailure(destName, toLat, toLon, mode, new Error("Offline"));
      return;
    }
    const me = state.room && state.room.me;
    const fromLat = (state.fix && state.fix.lat) ?? (me && me.lat) ?? LONDON_CENTER[1];
    const fromLon = (state.fix && state.fix.lon) ?? (me && me.lon) ?? LONDON_CENTER[0];
    const gen = openSheet(
      `To ${destName}`,
      "Routing…",
      `${routeModeRow(mode)}<div class="muted">Finding ${esc(mode)} route…</div>`
    );
    bindRouteModes(destName, toLat, toLon);
    try {
      const q = new URLSearchParams({
        from_lat: String(fromLat),
        from_lon: String(fromLon),
        to_lat: String(toLat),
        to_lon: String(toLon),
        mode,
      });
      const data = await api(`/f/route?${q.toString()}`);
      if (gen !== state.sheetGen) return;
      if (!data || data.ok === false) throw new Error((data && data.error) || "Route unavailable");
      renderRouteSheet(destName, toLat, toLon, mode, data);
    } catch (err) {
      if (gen !== state.sheetGen) return;
      renderRouteFailure(destName, toLat, toLon, mode, err);
    }
  }

  function renderRouteSheet(destName, toLat, toLon, mode, data) {
    let bodyHtml = routeModeRow(mode);
    let etaMin = null;
    if (mode === "transit") {
      const journeys = data.journeys || [];
      if (!journeys.length) {
        bodyHtml += `<div class="card route-failure provider-error" role="alert" data-route-failure><strong>No transit journeys found</strong><div class="muted" style="margin-top:4px">The provider returned no routes. Meetup and backup pins remain available below.</div></div>`;
        bodyHtml += fallbackSpotsHtml(destName, toLat, toLon, mode, "Meetup and backup pins");
      } else {
        const first = journeys[0];
        etaMin = first.duration_min;
        const coords = [];
        (first.legs || []).forEach((leg) => (leg.coords || []).forEach((c) => coords.push(c)));
        if (coords.length >= 2) setRouteLine(coords, `${first.duration_min} min · ${destName}`);
        bodyHtml += journeys.slice(0, 3).map((j, idx) => {
          const fare = j.fare_pence ? ` · £${(j.fare_pence / 100).toFixed(2)}` : "";
          const legs = (j.legs || []).map((l) => {
            const bg = l.line_color || "#38BDF8";
            const label = l.line || l.line_name || l.mode || "walk";
            return `<span class="badge" style="background:${esc(bg)}28;color:${esc(bg)}">${esc(label)}</span>`;
          }).join(" ");
          return `
            <div class="card" data-jidx="${idx}" style="cursor:pointer">
              <div class="row-between">
                <strong>${j.duration_min} min</strong>
                <span class="muted">arrive ${esc(fmtClock(j.arrival_time))}${esc(fare)}</span>
              </div>
              <div style="margin-top:6px;display:flex;gap:5px;flex-wrap:wrap">${legs}</div>
            </div>
          `;
        }).join("");
      }
    } else {
      const coords = data.line || data.coords || [];
      etaMin = data.minutes != null ? Math.round(data.minutes) : null;
      const min = etaMin != null ? `${etaMin} min` : "";
      const dist = data.distance_m != null ? fmtDist(data.distance_m) : "";
      if (coords.length >= 2) setRouteLine(coords, `${min} ${dist} · ${destName}`.trim());
      bodyHtml += `
        <div class="card">
          <div class="row-between">
            <strong>${esc(min || "Route ready")}</strong>
            <span class="muted">${esc(dist)}</span>
          </div>
          <div style="margin-top:10px" class="action-row">
            <button class="btn primary small" id="route-map-btn" type="button">Show on map</button>
            <a class="btn small" style="display:flex;align-items:center;justify-content:center;text-decoration:none" href="https://maps.apple.com/?daddr=${toLat},${toLon}">Apple Maps</a>
          </div>
        </div>
      `;
    }

    if (etaMin != null) {
      bodyHtml += `<button class="btn small" id="share-trip-btn" type="button">Share live ETA (${etaMin}m) with room</button>`;
    }

    const { meetup, backup } = fallbackSpots(destName, toLat, toLon);
    const linkSpot = (meetup && meetup.name === destName) ? meetup : { name: destName, lat: toLat, lon: toLon };
    bodyHtml += `
      <div class="card" data-route-handoff>
        <div class="row-between">
          <strong>External directions</strong>
          <span class="muted">handoff</span>
        </div>
        <div class="action-row external-row" style="margin-top:8px">
          ${externalDirectionLinks("meetup", linkSpot.lat, linkSpot.lon, mode)}
          ${backup && backup.name !== destName ? externalDirectionLinks("backup", backup.lat, backup.lon, mode) : ""}
        </div>
      </div>`;

    openSheet(`To ${destName}`, mode === "transit" ? "TfL Transit" : mode, bodyHtml);
    bindRouteModes(destName, toLat, toLon);
    if ($("route-map-btn")) $("route-map-btn").onclick = closeSheet;
    if ($("share-trip-btn")) {
      $("share-trip-btn").onclick = () => {
        shareTrip(destName, toLat, toLon, mode, etaMin);
        closeSheet();
      };
    }
    $("sheet-body").querySelectorAll("[data-jidx]").forEach((card) => {
      card.onclick = () => {
        const j = (data.journeys || [])[Number(card.getAttribute("data-jidx"))];
        if (!j) return;
        const coords = [];
        (j.legs || []).forEach((leg) => (leg.coords || []).forEach((c) => coords.push(c)));
        if (coords.length >= 2) setRouteLine(coords, `${j.duration_min} min · ${destName}`);
        closeSheet();
      };
    });
  }

  // ---- Feature Sheets ---------------------------------------------------

  function openMemberSheet(memberId) {
    const members = (state.room && state.room.members) || [];
    const m = members.find((x) => x.id === memberId);
    if (!m) return;
    const me = state.room && state.room.me;
    const dist = (me && me.lat != null && m.lat != null)
      ? fmtDist(haversineM(me.lat, me.lon, m.lat, m.lon))
      : "";
    const sub = [m.place_name, dist, fmtAgo(m.updated_at)].filter(Boolean).join(" · ") || "No fix yet";
    const visible = m.lat != null && !m.ghost_mode;

    const stats = [
      m.battery_pct != null ? [`${m.battery_pct}%${m.charging ? " ⚡" : ""}`, "battery"] : null,
      fmtSpeed(m.speed_mps) ? [fmtSpeed(m.speed_mps), "speed"] : null,
      m.motion ? [m.motion, "motion"] : null,
    ].filter(Boolean);

    const eta = tripEtaMin(m.trip);
    const html = `
      ${stats.length ? `<div class="card stat-grid">${stats.map(([v, l]) =>
        `<div><div class="stat-val">${esc(v)}</div><div class="stat-lbl">${esc(l)}</div></div>`
      ).join("")}</div>` : ""}
      ${m.trip && m.trip.dest_name ? `<div class="card" style="color:var(--route)">Heading to <strong>${esc(m.trip.dest_name)}</strong>${eta != null ? ` · ${eta} min` : ""}</div>` : ""}
      ${m.status_text ? `<div class="card">“${esc(m.status_text)}”</div>` : ""}
      <div class="action-row">
        <button class="btn primary" id="m-route" type="button" ${visible ? "" : "disabled"}>Route here</button>
        <button class="btn" id="m-show" type="button" ${visible ? "" : "disabled"}>Show</button>
      </div>
      <div class="pill-row">
        ${["👋", "🔥", "👀", "📍"].map((em) => `<button class="chip" data-mbump="${em}" type="button" ${m.ghost_mode ? "disabled" : ""}>${em} Bump</button>`).join("")}
      </div>
      <div class="action-row">
        <button class="btn small" id="m-checkin" type="button" ${visible ? "" : "disabled"}>Check in with them</button>
        <button class="btn small" id="m-day" type="button">Day timeline</button>
      </div>
      <div id="m-timeline"></div>
    `;
    const gen = openSheet(`${m.emoji || "👋"} ${m.name}`, sub, html);

    $("m-route").onclick = () => routeTo(m.name, m.lat, m.lon, "transit");
    $("m-show").onclick = () => { flyTo(m.lat, m.lon, 16); closeSheet(); };
    $("m-checkin").onclick = () => { checkIn(`With ${m.name}`, m.lat, m.lon); closeSheet(); };
    $("sheet-body").querySelectorAll("[data-mbump]").forEach((b) => {
      b.onclick = () => sendBump(m.id, b.getAttribute("data-mbump"));
    });
    $("m-day").onclick = async () => {
      const box = $("m-timeline");
      box.innerHTML = `<div class="muted">Loading timeline…</div>`;
      try {
        const day = localDateKey();
        const tl = await api(`/f/timeline?member_id=${encodeURIComponent(m.id)}&date=${day}`);
        if (gen !== state.sheetGen) return;
        const stops = tl.stops || [];
        if (!stops.length) {
          box.innerHTML = `<div class="card muted">Nothing recorded today.</div>`;
        } else {
          box.innerHTML = `<div class="card">${stops.map((s) => {
            const mins = Math.max(1, Math.round((s.dwell_s ?? s.duration_s ?? 0) / 60));
            return `<div style="padding:4px 0;font-size:13px">${esc(s.place_name || "Stop")} · <span class="muted">${mins}m</span></div>`;
          }).join("")}</div>`;
        }
      } catch (err) {
        if (gen === state.sheetGen) {
          box.innerHTML = `<div class="error-text">${esc(err.message)}</div>`;
        }
      }
    };
  }

  function openSearchSheet() {
    const html = `
      <input id="s-input" class="input" type="search" placeholder="Search London places…" autocomplete="off">
      <div class="pill-row">
        ${[["coffee", "Coffee"], ["food", "Food"], ["station", "Tube"], ["pub", "Pubs"], ["park", "Park"], ["shop", "Shops"]].map(([k, l]) =>
          `<button class="chip" data-skind="${k}" type="button">${l}</button>`
        ).join("")}
      </div>
      <div id="s-results" style="display:flex;flex-direction:column;gap:8px"></div>
    `;
    const gen = openSheet("Search London", "Places & directions", html);

    let timer = null;
    async function run(q, kind = "") {
      const out = $("s-results");
      if (!out) return;
      if (!q && !kind) { out.innerHTML = ""; return; }
      const reqSeq = ++state.searchSeq;
      out.innerHTML = `<div class="muted">Searching…</div>`;
      try {
        const c = state.map ? state.map.getCenter() : { lat: LONDON_CENTER[1], lng: LONDON_CENTER[0] };
        const p = new URLSearchParams({ lat: String(c.lat), lon: String(c.lng) });
        if (q) p.set("q", q);
        if (kind) p.set("kind", kind);
        const res = await api(`/f/search?${p.toString()}`);
        if (gen !== state.sheetGen || reqSeq !== state.searchSeq) return;
        const rows = res.places || res.results || [];
        if (!rows.length) {
          out.innerHTML = `<div class="muted">No places found.</div>`;
          return;
        }
        out.innerHTML = rows.slice(0, 12).map((r, i) => `
          <div class="list-row" data-sidx="${i}">
            <div class="list-row-main">
              <div class="list-row-title">${esc(r.name)}</div>
              <div class="list-row-sub">${esc([r.kind, r.detail, fmtDist(r.distance_m)].filter(Boolean).join(" · "))}</div>
            </div>
            <button class="link-btn route" data-sroute="${i}" type="button">Route</button>
          </div>
        `).join("");
        out.querySelectorAll("[data-sidx]").forEach((row) => {
          row.onclick = (e) => {
            const r = rows[Number(row.getAttribute("data-sidx"))];
            if (e.target.closest("[data-sroute]")) {
              routeTo(r.name, r.lat, r.lon, "transit");
            } else {
              openPlace(r);
            }
          };
        });
      } catch (err) {
        if (gen === state.sheetGen && reqSeq === state.searchSeq) {
          out.innerHTML = `<div class="error-text">${esc(err.message)}</div>`;
        }
      }
    }

    const inp = $("s-input");
    inp.oninput = () => {
      clearTimeout(timer);
      timer = setTimeout(() => run(inp.value.trim(), ""), 220);
    };
    $("sheet-body").querySelectorAll("[data-skind]").forEach((b) => {
      b.onclick = () => {
        inp.value = "";
        run("", b.getAttribute("data-skind"));
      };
    });
    // synchronous focus inside user click gesture so iOS Safari opens keyboard
    inp.focus();
  }

  function openSpotsSheet(highlightId = null) {
    const spots = (state.room && state.room.spots) || [];
    const me = state.room && state.room.me;
    const rowsHtml = spots.length
      ? spots.map((s) => `
          <div class="card" style="${s.id === highlightId ? "border-color:var(--spot)" : ""}">
            <div class="row-between">
              <div>
                <div class="list-row-title" style="color:var(--spot)">${s.category === "meetup" || s.category === "backup" ? `${s.category === "meetup" ? "Meetup" : "Backup"} · ` : ""}${esc(s.name)}</div>
                <div class="list-row-sub">${esc([s.category, s.creator_name, s.note].filter(Boolean).join(" · "))}</div>
              </div>
              <button class="link-btn" data-like="${esc(s.id)}" type="button">${s.liked ? "♥" : "♡"} ${s.like_count || 0}</button>
            </div>
            <div style="margin-top:8px;display:flex;gap:8px;flex-wrap:wrap">
              <button class="link-btn route" data-sfly="${esc(s.id)}" type="button">Show</button>
              <button class="link-btn route" data-sgo="${esc(s.id)}" type="button">Route</button>
              ${externalDirectionLinks(s.category === "backup" ? "backup" : "spot", s.lat, s.lon, "transit")}
              ${me && s.member_id === me.id ? `<button class="link-btn danger" data-sdel="${esc(s.id)}" type="button">Delete</button>` : ""}
            </div>
          </div>
        `).join("")
      : `<div class="muted">No shared spots yet.</div>`;

    const html = `
      ${rowsHtml}
      <div class="card">
        <label class="field-label" style="margin-top:0">DROP SPOT AT MAP CENTRE</label>
        <input id="spot-name" class="input" placeholder="Name this spot">
        <input id="spot-note" class="input" style="margin-top:8px" placeholder="Note (optional)">
        <button id="spot-add" class="btn primary" style="margin-top:10px" type="button">Drop spot</button>
      </div>
    `;
    openSheet("Shared spots", `${spots.length} saved`, html);

    $("sheet-body").querySelectorAll("[data-like]").forEach((b) => {
      b.onclick = async () => {
        try {
          await api(`/f/spots/${b.getAttribute("data-like")}/like`, { method: "POST" });
          await refreshState();
          openSpotsSheet(highlightId);
        } catch (err) {
          notice(err.message, true);
        }
      };
    });
    $("sheet-body").querySelectorAll("[data-sfly]").forEach((b) => {
      b.onclick = () => {
        const s = spots.find((x) => x.id === b.getAttribute("data-sfly"));
        if (s) { flyTo(s.lat, s.lon, 16); closeSheet(); }
      };
    });
    $("sheet-body").querySelectorAll("[data-sgo]").forEach((b) => {
      b.onclick = () => {
        const s = spots.find((x) => x.id === b.getAttribute("data-sgo"));
        if (s) routeTo(s.name, s.lat, s.lon, "transit");
      };
    });
    $("sheet-body").querySelectorAll("[data-sdel]").forEach((b) => {
      b.onclick = async () => {
        if (!b.dataset.armed) {
          b.dataset.armed = "1";
          b.textContent = "Sure?";
          return;
        }
        try {
          await api(`/f/spots/${b.getAttribute("data-sdel")}`, { method: "DELETE" });
          await refreshState();
          openSpotsSheet();
        } catch (err) {
          notice(err.message, true);
        }
      };
    });
    $("spot-add").onclick = async () => {
      const btn = $("spot-add");
      const name = $("spot-name").value.trim();
      if (!name || btn.disabled) return;
      btn.disabled = true;
      btn.textContent = "Dropping…";
      try {
        const c = state.map ? state.map.getCenter() : { lat: LONDON_CENTER[1], lng: LONDON_CENTER[0] };
        await api("/f/spots", {
          method: "POST",
          body: { name, note: $("spot-note").value.trim(), lat: c.lat, lon: c.lng, category: "spot" },
        });
        notice(`Dropped ${name}`);
        await refreshState();
        openSpotsSheet();
      } catch (err) {
        notice(err.message, true);
        btn.disabled = false;
        btn.textContent = "Drop spot";
      }
    };
  }

  function openHalfwaySheet(mode = "transit") {
    const members = ((state.room && state.room.members) || []).filter((m) => m.lat != null && !m.ghost_mode);
    const html = `
      <div class="pill-row">
        ${[["transit", "Transit"], ["foot", "Walk"], ["bike", "Bike"], ["car", "Drive"]].map(([k, l]) =>
          `<button class="chip ${mode === k ? "active" : ""}" data-hmode="${k}" type="button">${l}</button>`
        ).join("")}
      </div>
      <button id="h-solve" class="btn primary" type="button" ${members.length >= 2 ? "" : "disabled"}>
        ${members.length >= 2 ? "Solve halfway" : "Need 2 live locations"}
      </button>
      <div id="h-out" class="muted">${members.length >= 2 ? `Solving for ${members.length} live members` : "Everyone needs a live location to solve."}</div>
    `;
    const gen = openSheet("Meet halfway", "Fair midpoint for the room", html);
    $("sheet-body").querySelectorAll("[data-hmode]").forEach((b) => {
      b.onclick = () => openHalfwaySheet(b.getAttribute("data-hmode"));
    });
    $("h-solve").onclick = async () => {
      const btn = $("h-solve");
      const out = $("h-out");
      btn.disabled = true;
      out.innerHTML = `<div class="muted">Calculating…</div>`;
      try {
        const res = await api(`/f/meet-halfway?mode=${encodeURIComponent(mode)}`);
        if (gen !== state.sheetGen) return;
        const cands = res.candidates || [];
        if (!cands.length) {
          out.innerHTML = `<div class="card muted">${esc(res.reason || "No meeting point found.")}</div>`;
          return;
        }
        out.innerHTML = cands.slice(0, 3).map((c, i) => `
          <div class="card">
            <div class="row-between">
              <strong>${i + 1}. ${esc(c.name)}</strong>
              <span class="badge">${Math.round(c.max_min)}m max</span>
            </div>
            <div class="muted" style="font-size:12px;margin-top:4px">
              ${(c.legs || []).map((l) => `${esc(l.emoji || "")} ${esc(l.name)}: ${l.minutes != null ? Math.round(l.minutes) + "m" : "—"}`).join(" · ")}
            </div>
            <div style="margin-top:8px;display:flex;gap:8px">
              <button class="link-btn route" data-hfly="${i}" type="button">Show on map</button>
              <button class="link-btn" data-hroute="${i}" type="button">Route there</button>
            </div>
          </div>
        `).join("");
        out.querySelectorAll("[data-hfly]").forEach((b) => {
          b.onclick = () => {
            const c = cands[Number(b.getAttribute("data-hfly"))];
            flyTo(c.lat, c.lon, 15.5);
            closeSheet();
          };
        });
        out.querySelectorAll("[data-hroute]").forEach((b) => {
          b.onclick = () => {
            const c = cands[Number(b.getAttribute("data-hroute"))];
            routeTo(c.name, c.lat, c.lon, mode);
          };
        });
      } catch (err) {
        if (gen === state.sheetGen) {
          out.innerHTML = `<div class="error-text">${esc(err.message)}</div>`;
        }
      } finally {
        if (gen === state.sheetGen && $("h-solve")) $("h-solve").disabled = false;
      }
    };
  }

  async function openPlacesSheet() {
    const gen = openSheet("Places", "Saved circles & recent check-ins", `<div class="muted">Loading…</div>`);
    let fetchErr = "";
    try {
      const res = await api("/f/geofences");
      if (gen !== state.sheetGen) return;
      state.geofences = res.geofences || [];
    } catch (err) {
      if (gen !== state.sheetGen) return;
      fetchErr = err.message || "Could not refresh places";
      state.geofences = (state.room && state.room.geofences) || state.geofences || [];
    }
    const me = state.room && state.room.me;
    const fix = state.fix || (me && me.lat != null ? me : null);
    const checkins = ((state.room && state.room.checkins) || []).slice(0, 6);
    const listHtml = state.geofences.length
      ? state.geofences.map((g) => `
          <div class="card row-between">
            <div>
              <div class="list-row-title">${esc(g.name)}</div>
              <div class="list-row-sub">${Math.round(g.radius_m)} m</div>
            </div>
            <div>
              <button class="link-btn spot" data-gci="${esc(g.id)}" type="button">Check in</button>
              ${me && g.created_by === me.id ? `<button class="link-btn danger" data-gdel="${esc(g.id)}" type="button">Delete</button>` : ""}
            </div>
          </div>
        `).join("")
      : `<div class="muted">No saved circles yet.</div>`;

    const checkinsHtml = checkins.length
      ? `<div class="card"><div class="stat-lbl" style="margin-bottom:6px">RECENT CHECK-INS</div>${checkins.map((c) =>
          `<div style="padding:4px 0;font-size:13px">${esc(c.member_emoji || "📍")} <strong>${esc(c.member_name || "Friend")}</strong> at ${esc(c.place_name)} <span class="muted">· ${esc(fmtAgo(c.ts))}</span></div>`
        ).join("")}</div>`
      : "";

    const html = `
      ${fetchErr ? `<div class="error-text">${esc(fetchErr)}</div>` : ""}
      ${listHtml}
      <div class="card">
        <label class="field-label" style="margin-top:0">SAVE CIRCLE AT YOUR LOCATION</label>
        <input id="geo-name" class="input" value="Home" placeholder="Place name">
        <button id="geo-add" class="btn primary" style="margin-top:10px" type="button" ${fix ? "" : "disabled"}>
          ${fix ? "Save circle here (150 m)" : "Waiting for GPS fix…"}
        </button>
      </div>
      ${checkinsHtml}
    `;
    openSheet("Places", "Saved circles & recent check-ins", html);

    $("sheet-body").querySelectorAll("[data-gci]").forEach((b) => {
      b.onclick = () => {
        const g = state.geofences.find((x) => x.id === b.getAttribute("data-gci"));
        if (g) { checkIn(g.name, g.lat, g.lon); closeSheet(); }
      };
    });
    $("sheet-body").querySelectorAll("[data-gdel]").forEach((b) => {
      b.onclick = async () => {
        if (!b.dataset.armed) { b.dataset.armed = "1"; b.textContent = "Sure?"; return; }
        try {
          await api(`/f/geofences/${b.getAttribute("data-gdel")}`, { method: "DELETE" });
          openPlacesSheet();
        } catch (err) {
          notice(err.message, true);
        }
      };
    });
    $("geo-add").onclick = async () => {
      const btn = $("geo-add");
      const name = $("geo-name").value.trim();
      if (!name || !fix || btn.disabled) return;
      btn.disabled = true;
      btn.textContent = "Saving…";
      try {
        await api("/f/geofences", {
          method: "POST",
          body: { name, kind: "other", lat: fix.lat, lon: fix.lon, radius_m: 150 },
        });
        notice(`Saved ${name}`);
        openPlacesSheet();
      } catch (err) {
        notice(err.message, true);
        btn.disabled = false;
        btn.textContent = "Save circle here (150 m)";
      }
    };
  }

  function openPlace(place) {
    if (!window.MapsPlaceSheet) {
      flyTo(place.lat, place.lon, 16);
      closeSheet();
      return;
    }
    window.MapsPlaceSheet.open(place, {
      api,
      notice,
      openSheet,
      fmtDist,
      routeTo,
      checkIn,
      copyOrShare,
      refreshState,
      getSheetGen: () => state.sheetGen,
      focusPlace: (p) => {
        flyTo(p.lat, p.lon, 16);
        if (state.placeMarker) state.placeMarker.remove();
        if (state.map) {
          const dot = document.createElement("div");
          dot.className = "place-pin-dot";
          state.placeMarker = new maplibregl.Marker({ element: dot, anchor: "center" })
            .setLngLat([p.lon, p.lat])
            .addTo(state.map);
        }
      },
    });
  }

  async function copyOrShare(url, title = "Join Maps room", copiedLabel = "Copied join link") {
    if (navigator.share) {
      try {
        await navigator.share({ title, url });
        return;
      } catch (err) {
        if (err && err.name === "AbortError") return;
        console.debug("share dismissed", err);
      }
    }
    try {
      await navigator.clipboard.writeText(url);
      notice(copiedLabel);
      return;
    } catch (err) {
      console.debug("clipboard fallback", err);
    }
    const ta = document.createElement("textarea");
    ta.value = url;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.appendChild(ta);
    ta.select();
    try {
      document.execCommand("copy");
      notice(copiedLabel);
    } catch {
      notice(url);
    } finally {
      ta.remove();
    }
  }

  function openRoomSheet() {
    const sess = state.session;
    const me = state.room && state.room.me;
    const code = (sess && sess.invite_code) || "";
    const shareUrl = `${location.origin}/?code=${encodeURIComponent(code)}`;
    const hasTrip = !!(me && me.trip && me.trip.dest_name);
    let pickColor = validColor(me && me.color);

    const html = `
      <div class="card">
        <div class="stat-lbl">INVITE CODE</div>
        <div class="row-between" style="margin-top:4px">
          <strong class="mono" style="font-size:18px">${esc(code || "—")}</strong>
          <button id="copy-link" class="btn small" type="button">Share / Copy link</button>
        </div>
      </div>
      ${hasTrip ? `<button id="stop-trip-btn" class="btn danger" type="button">Stop sharing ETA (${esc(me.trip.dest_name)})</button>` : ""}
      <div class="card">
        <label class="field-label" style="margin-top:0">YOUR STATUS</label>
        <div style="display:flex;gap:8px">
          <input id="status-in" class="input" value="${esc((me && me.status_text) || "")}" placeholder="on the bus">
          <button id="status-save" class="btn primary small" type="button">Set</button>
        </div>
      </div>
      <div class="card">
        <label class="field-label" style="margin-top:0">YOUR PROFILE</label>
        <div class="row-2">
          <div><input id="prof-name" class="input" value="${esc((me && me.name) || "")}" placeholder="Name"></div>
          <div class="emoji-col"><input id="prof-emoji" class="input center" value="${esc((me && me.emoji) || "👋")}" maxlength="16"></div>
        </div>
        <div class="swatch-row" id="prof-colors" style="margin:10px 0 12px">
          ${COLORS.map((hex) => `<button type="button" class="swatch ${hex.toLowerCase() === pickColor.toLowerCase() ? "active" : ""}" data-pcol="${hex}" style="background:${hex}"></button>`).join("")}
        </div>
        <button id="prof-save" class="btn small" type="button">Save profile</button>
      </div>
      <button id="leave-btn" class="btn danger" type="button">Leave room</button>
    `;
    openSheet((state.room && state.room.room && state.room.room.name) || "Room", "Share invite or update profile", html);

    $("copy-link").onclick = () => copyOrShare(shareUrl);
    if ($("stop-trip-btn")) {
      $("stop-trip-btn").onclick = async () => {
        try {
          await api("/f/trip", { method: "DELETE" });
          notice("Stopped sharing ETA");
          await refreshState();
          closeSheet();
        } catch (err) {
          notice(err.message, true);
        }
      };
    }
    $("status-save").onclick = async () => {
      try {
        const text = $("status-in").value.trim();
        await api("/f/profile", { method: "POST", body: { status_text: text } });
        notice(text ? "Status updated" : "Status cleared");
        await refreshState();
        closeSheet();
      } catch (err) {
        notice(err.message, true);
      }
    };
    $("prof-colors").querySelectorAll("[data-pcol]").forEach((b) => {
      b.onclick = () => {
        pickColor = b.getAttribute("data-pcol");
        $("prof-colors").querySelectorAll(".swatch").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
      };
    });
    $("prof-save").onclick = async () => {
      try {
        const name = $("prof-name").value.trim();
        const emoji = clampEmoji($("prof-emoji").value);
        if (!name) return;
        await api("/f/profile", { method: "POST", body: { name, emoji, color: pickColor } });
        notice("Profile saved");
        await refreshState();
        closeSheet();
      } catch (err) {
        notice(err.message, true);
      }
    };
    $("leave-btn").onclick = async () => {
      const btn = $("leave-btn");
      if (!btn.dataset.armed) {
        btn.dataset.armed = "1";
        btn.textContent = "Tap again to leave";
        return;
      }
      try { await api("/f/leave", { method: "POST", body: {} }); } catch (err) { console.debug("leave request failed", err); }
      leaveLocal("");
    };
  }

  // ---- Join / Leave lifecycle ------------------------------------------

  function leaveLocal(msg) {
    state.mapGen++;
    state.stateSeq++;
    stopPolling();
    stopGps();
    saveSession(null);
    clearRoomCache();
    state.room = null;
    state.lastStateAt = 0;
    state.stateError = "";
    state.offline = false;
    state.stateFromCache = false;
    state.bumpsPrimed = false;
    state.seenBumpId = null;
    setRouteLine(null, "");
    closeSheet();
    const freshness = $("freshness-banner");
    if (freshness) freshness.classList.add("hidden");
    for (const entry of state.markers.values()) entry.marker.remove();
    state.markers.clear();
    for (const entry of state.spotMarkers.values()) entry.marker.remove();
    state.spotMarkers.clear();
    if (state.placeMarker) {
      state.placeMarker.remove();
      state.placeMarker = null;
    }
    if (state.map) {
      state.map.remove();
      state.map = null;
      state.mapReady = false;
    }
    $("hud").classList.add("hidden");
    $("join-screen").classList.remove("hidden");
    if (msg) {
      $("join-error").textContent = msg;
      $("join-error").classList.remove("hidden");
    }
  }

  function enterRoom() {
    $("join-screen").classList.add("hidden");
    $("hud").classList.remove("hidden");
    if (hydrateRoomFromCache()) renderHud();
    renderFreshness();
    initMap();
    startGps();
    startPolling();
  }

  function setupJoinForm() {
    const params = new URLSearchParams(location.search);
    const urlCode = (params.get("code") || "").trim().toUpperCase();
    if (urlCode) $("join-code").value = urlCode;

    const isIos = /iPhone|iPad|iPod/i.test(navigator.userAgent || "");
    const standalone = !!(window.navigator.standalone ||
      (window.matchMedia && window.matchMedia("(display-mode: standalone)").matches));
    if (isIos && !standalone) {
      $("a2hs-hint").classList.remove("hidden");
    }

    const ep = $("emoji-picks");
    ep.innerHTML = EMOJIS.map((em) =>
      `<button type="button" class="emoji-pick ${em === "👋" ? "active" : ""}" data-em="${em}">${em}</button>`
    ).join("");
    ep.querySelectorAll(".emoji-pick").forEach((b) => {
      b.onclick = () => {
        $("join-emoji").value = b.getAttribute("data-em");
        ep.querySelectorAll(".emoji-pick").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
      };
    });

    const cp = $("color-picks");
    cp.innerHTML = COLORS.map((hex, idx) =>
      `<button type="button" class="swatch ${idx === 0 ? "active" : ""}" data-col="${hex}" style="background:${hex}"></button>`
    ).join("");
    cp.querySelectorAll(".swatch").forEach((b) => {
      b.onclick = () => {
        state.selectedColor = b.getAttribute("data-col");
        cp.querySelectorAll(".swatch").forEach((x) => x.classList.remove("active"));
        b.classList.add("active");
      };
    });

    $("join-btn").onclick = async () => {
      const code = $("join-code").value.trim().toUpperCase();
      const name = $("join-name").value.trim();
      const emoji = clampEmoji($("join-emoji").value);
      const errEl = $("join-error");
      errEl.classList.add("hidden");
      if (!code || !name) {
        errEl.textContent = "Invite code and name are required.";
        errEl.classList.remove("hidden");
        return;
      }
      const btn = $("join-btn");
      btn.disabled = true;
      btn.textContent = "Joining…";
      try {
        const res = await api("/f/join", {
          method: "POST",
          body: { invite_code: code, name, emoji, color: state.selectedColor, device_id: deviceId() },
        });
        saveSession({
          member_token: res.member_token,
          member_id: res.member_id,
          room_id: res.room_id,
          room_name: res.room_name,
          invite_code: code,
        });
        enterRoom();
      } catch (err) {
        errEl.textContent = err.message || "Could not join room";
        errEl.classList.remove("hidden");
      } finally {
        btn.disabled = false;
        btn.textContent = "Join room";
      }
    };
    return urlCode;
  }

  function bindHud() {
    $("sheet-close").onclick = closeSheet;
    $("sheet-backdrop").onclick = closeSheet;
    $("btn-search").onclick = openSearchSheet;
    $("btn-room").onclick = openRoomSheet;
    $("btn-spots").onclick = () => openSpotsSheet();
    $("btn-halfway").onclick = () => openHalfwaySheet();
    $("btn-places").onclick = () => openPlacesSheet();

    $("btn-ghost").onclick = async () => {
      const isGhost = !!(state.room && state.room.me && state.room.me.ghost_mode);
      try {
        await api("/f/profile", { method: "POST", body: { ghost_mode: !isGhost } });
        await refreshState();
        if (isGhost) {
          requestFreshFix(false);
          maybePing(true);
        }
        notice(!isGhost ? "Ghost mode on" : "Ghost mode off");
      } catch (err) {
        notice(err.message, true);
      }
    };

    $("btn-fit").onclick = () => {
      const pts = ((state.room && state.room.members) || [])
        .filter((m) => m.lat != null && !m.ghost_mode)
        .map((m) => [m.lat, m.lon]);
      if (!pts.length && state.fix) pts.push([state.fix.lat, state.fix.lon]);
      if (pts.length) fitPoints(pts);
      else notice("No live locations yet");
    };

    $("btn-locate").onclick = () => {
      if (state.fix) {
        flyTo(state.fix.lat, state.fix.lon, 16);
      }
      requestFreshFix(!state.fix);
    };

    $("btn-checkin").onclick = () => {
      const me = state.room && state.room.me;
      const lat = (state.fix && state.fix.lat) ?? (me && me.lat);
      const lon = (state.fix && state.fix.lon) ?? (me && me.lon);
      if (lat == null || lon == null) {
        notice("Waiting for GPS fix — tap Locate", true);
        return;
      }
      checkIn((me && me.place_name) || "Here", lat, lon);
    };

    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && state.session) {
        refreshState();
        requestFreshFix(false);
      }
    });

    if (window && typeof window.addEventListener === "function") {
      window.addEventListener("online", () => {
        state.offline = false;
        renderFreshness();
        if (state.session) refreshState();
      });
      window.addEventListener("offline", () => {
        state.offline = true;
        renderFreshness();
        if (state.room) {
          renderHud();
          renderMapOverlays();
        }
      });
    }
  }

  // ---- Boot -------------------------------------------------------------

  const bootInviteCode = setupJoinForm();
  bindHud();
  const hasDifferentInvite = Boolean(
    bootInviteCode &&
    state.session &&
    normCode(bootInviteCode) !== normCode(state.session.invite_code)
  );
  if (state.session && !hasDifferentInvite) {
    enterRoom();
  } else {
    $("join-screen").classList.remove("hidden");
  }
})();
