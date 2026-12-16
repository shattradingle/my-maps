"use strict";
const canvas = document.getElementById("map");
const ctx = canvas.getContext("2d");
let state = null;
let filter = "all";
let data = { pins: [], spots: [], points: [] };

async function json(url, opts) {
  const res = await fetch(url, opts);
  const body = await res.json();
  if (!res.ok) throw new Error(body.error || res.statusText);
  return body;
}

function project(lat, lon, bbox) {
  const [west, south, east, north] = bbox;
  const x = ((lon - west) / Math.max(1e-9, east - west)) * canvas.width;
  const y = ((north - lat) / Math.max(1e-9, north - south)) * canvas.height;
  return [x, y];
}

function draw() {
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (!state) return;
  const bbox = state.bbox;
  ctx.fillStyle = "#08151d";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.strokeStyle = "#102a36";
  ctx.lineWidth = 1;
  for (let i = 1; i < 8; i++) {
    ctx.beginPath();
    ctx.moveTo((canvas.width * i) / 8, 0);
    ctx.lineTo((canvas.width * i) / 8, canvas.height);
    ctx.stroke();
    ctx.beginPath();
    ctx.moveTo(0, (canvas.height * i) / 8);
    ctx.lineTo(canvas.width, (canvas.height * i) / 8);
    ctx.stroke();
  }
  if (data.points.length) {
    ctx.strokeStyle = "rgba(198,255,61,0.55)";
    ctx.lineWidth = 2;
    ctx.beginPath();
    data.points.forEach((p, i) => {
      const [x, y] = project(p.lat, p.lon, bbox);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke();
  }
  for (const s of data.spots) {
    const [x, y] = project(s.lat, s.lon, bbox);
    ctx.save();
    ctx.translate(x, y);
    ctx.rotate(Math.PI / 4);
    ctx.fillStyle = "#ffb020";
    ctx.fillRect(-5, -5, 10, 10);
    ctx.restore();
  }
  for (const p of data.pins) {
    const [x, y] = project(p.lat, p.lon, bbox);
    ctx.beginPath();
    ctx.arc(x, y, 6, 0, Math.PI * 2);
    if (p.fresh) {
      ctx.fillStyle = "#c6ff3d";
      ctx.strokeStyle = "#c6ff3d";
    } else {
      ctx.fillStyle = "#51606a";
      ctx.strokeStyle = "#8a9aa5";
    }
    if (p.sure) {
      ctx.fill();
    } else {
      ctx.lineWidth = 2;
      ctx.stroke();
    }
  }
}

function renderLists() {
  const pinsEl = document.getElementById("pins");
  pinsEl.replaceChildren();
  for (const p of data.pins) {
    const li = document.createElement("li");
    const who = document.createElement("span");
    who.className = p.fresh ? "tag-fresh" : "tag-stale";
    who.textContent = `${p.person} @ ${p.place || "unknown"}`;
    li.append(who);
    pinsEl.append(li);
  }
  const spotsEl = document.getElementById("spots");
  spotsEl.replaceChildren();
  for (const s of data.spots) {
    const li = document.createElement("li");
    li.textContent = s.name || "(unnamed spot)";
    spotsEl.append(li);
  }
  const c = state.counts;
  document.getElementById("stats").textContent =
    `${c.pins} pins (${c.fresh_pins} fresh) · ${c.spots} spots · ${c.walk_points} walk points`;
}

async function load() {
  state = await json("/api/state");
  const qs = filter === "30" ? "?days=30" : filter === "sure" ? "?sure=1" : "";
  const [pinsBody, spotsBody, walksBody] = await Promise.all([
    json(`/api/pins${qs}`), json("/api/spots"), json("/api/walks"),
  ]);
  data = { pins: pinsBody.pins, spots: spotsBody.spots, points: walksBody.points };
  renderLists();
  draw();
  const fogImg = new Image();
  fogImg.onload = () => {
    draw();
    ctx.drawImage(fogImg, 0, 0, canvas.width, canvas.height);
  };
  fogImg.src = `/api/fog.png?bbox=${state.bbox.join(",")}&t=${Date.now()}`;
}

document.querySelectorAll("[data-filter]").forEach((btn) => {
  btn.addEventListener("click", () => {
    filter = btn.dataset.filter;
    document.querySelectorAll("[data-filter]").forEach((b) => b.classList.toggle("on", b === btn));
    load();
  });
});

document.getElementById("spot-form").addEventListener("submit", async (ev) => {
  ev.preventDefault();
  const form = new FormData(ev.target);
  const body = Object.fromEntries(["lat", "lon", "name", "note"].map((k) => [k, form.get(k) || ""]));
  body.lat = Number(body.lat);
  body.lon = Number(body.lon);
  await json("/api/spots", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  await load();
});

load().catch((err) => {
  document.getElementById("stats").textContent = `error: ${err.message}`;
});
