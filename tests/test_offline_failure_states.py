"""Failure-mode coverage for browser offline, outdated and provider-error states.

Backend: when routing/transit providers fail, /f/route reports 502 while
/f/state still returns the room's meetup and backup spots.
Frontend: app.js keeps meetup/backup pins visible, shows an unmistakable
offline/outdated freshness banner, and keeps external maps handoff links on
provider/offline route failures.  Runs the real app.js in a Node VM; no
network or live DB is touched.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
from friends_v4_support import call, joined

from my_maps import friends_db as store
from my_maps import places, transit

APP_JS = Path(__file__).resolve().parent.parent / "web_friends" / "app.js"


def test_route_provider_errors_keep_room_meetup_and_backup(friends_live, friends_room, friends_con, monkeypatch):
    _room, code = friends_room
    host_id, _ = store.join_room(friends_con, code, "Host", "👋", "#38BDF8")
    store.create_spot(
        friends_con,
        host_id,
        "Soho Square Meetup",
        lat=51.5152,
        lon=-0.1322,
        category="meetup",
        note="7pm by the hut",
    )
    store.create_spot(
        friends_con,
        host_id,
        "Backup Cafe",
        lat=51.5100,
        lon=-0.1300,
        category="backup",
        note="If it rains",
    )
    token = joined(friends_live, code, "Guest")

    def transit_fail(*_args, **_kwargs):
        return {"ok": False, "error": "TfL provider down"}

    monkeypatch.setattr(transit, "journeys", transit_fail)
    status, body = call(
        friends_live,
        "GET",
        "/f/route?from_lat=51.5&from_lon=-0.1&to_lat=51.5152&to_lon=-0.1322&mode=transit",
        token=token,
    )
    assert status == 502
    assert body["ok"] is False
    assert "provider" in body["error"].lower() or body["error"]

    def route_fail(*_args, **_kwargs):
        return {"ok": False, "error": "router provider down", "retryable": True}

    monkeypatch.setattr(places, "route", route_fail)
    status, body = call(
        friends_live,
        "GET",
        "/f/route?from_lat=51.5&from_lon=-0.1&to_lat=51.5152&to_lon=-0.1322&mode=foot",
        token=token,
    )
    assert status == 502
    assert body["ok"] is False
    assert body["error"]

    # The room read path still works and preserves both fallback pins.
    status, state = call(friends_live, "GET", "/f/state", token=token)
    assert status == 200
    by_category = {spot["category"]: spot for spot in state["spots"]}
    assert by_category["meetup"]["name"] == "Soho Square Meetup"
    assert by_category["backup"]["name"] == "Backup Cafe"


@pytest.mark.skipif(shutil.which("node") is None, reason="node not installed")
@pytest.mark.parametrize("scenario", ["provider_error", "offline", "outdated"])
def test_browser_failure_states_keep_fallback_pins_and_external_handoff(scenario):
    harness = r"""
const fs = require("fs");
const vm = require("vm");
const src = fs.readFileSync(process.argv[1], "utf8");
const scenario = process.argv[2];

const NOW_START = 1797360000000;
let now = NOW_START;
const intervals = [];
const fetchCalls = [];
const createdMarkers = [];
let stateFetches = 0;

function statePayload() {
  return {
    room: { id: "room-1", name: "Outing Fixture A" },
    me_id: "m1",
    members: [
      {
        id: "m1",
        name: "Alex",
        emoji: "👋",
        color: "#38BDF8",
        lat: 51.5072,
        lon: -0.1276,
        updated_at: NOW_START / 1000,
        ghost_mode: false,
      },
    ],
    spots: [
      {
        id: "s-meetup",
        name: "Soho Square Meetup",
        lat: 51.5152,
        lon: -0.1322,
        category: "meetup",
        note: "7pm by the hut",
        creator_name: "Alex",
        like_count: 0,
        liked: false,
      },
      {
        id: "s-backup",
        name: "Backup Cafe",
        lat: 51.51,
        lon: -0.13,
        category: "backup",
        note: "If it rains",
        creator_name: "Alex",
        like_count: 0,
        liked: false,
      },
    ],
    bumps: [],
    geofences: [],
    linkups: [],
    recent_linkups: [],
    linkup_stats: { total_linkups: 0, total_minutes: 0, active_count: 0 },
  };
}

function textResponse(status, data) {
  const text = JSON.stringify(data);
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => data,
    text: async () => text,
  };
}

async function fetchImpl(url) {
  fetchCalls.push(url);
  if (url === "/f/style.json") {
    return textResponse(200, { version: 8, sources: {}, layers: [] });
  }
  if (url === "/f/state") {
    stateFetches += 1;
    if (scenario === "offline") {
      throw new TypeError("Failed to fetch");
    }
    if (scenario === "outdated" && stateFetches > 1) {
      return new Promise(() => {});
    }
    return textResponse(200, statePayload());
  }
  if (url.startsWith("/f/route")) {
    return textResponse(502, { ok: false, error: "no route" });
  }
  return textResponse(404, { ok: false, error: "not found" });
}

async function settle(n = 12) {
  for (let i = 0; i < n; i += 1) await new Promise((r) => setImmediate(r));
}

function makeHarness() {
  const els = new Map();

  function makeClassList(classes) {
    return {
      add: (...c) => c.forEach((x) => classes.add(x)),
      remove: (...c) => c.forEach((x) => classes.delete(x)),
      contains: (c) => classes.has(c),
      toggle: (c, f) => (f === undefined ? (classes.has(c) ? classes.delete(c) : classes.add(c)) : (f ? classes.add(c) : classes.delete(c))),
    };
  }

  function makeNode(attrs) {
    const node = {
      attrs: attrs || {},
      dataset: {},
      textContent: "",
      onclick: null,
      getAttribute(name) {
        return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
      },
    };
    return node;
  }

  function makeEl(id) {
    const classes = new Set(id === "join-screen" || id === "hud" || id === "freshness-banner" ? ["hidden"] : []);
    const classList = makeClassList(classes);
    const children = {};
    const el = {
      id,
      value: "",
      textContent: "",
      title: "",
      style: {},
      dataset: {},
      onclick: null,
      attrs: {},
      classList,
      get className() {
        return [...classes].join(" ");
      },
      set className(value) {
        classes.clear();
        String(value).split(/\s+/).filter(Boolean).forEach((c) => classes.add(c));
      },
      setAttribute(name, value) {
        this.attrs[name] = String(value);
      },
      getAttribute(name) {
        return Object.prototype.hasOwnProperty.call(this.attrs, name) ? this.attrs[name] : null;
      },
      addEventListener() {},
      focus() {},
      closest() {
        return null;
      },
      querySelector(sel) {
        if (!children[sel]) {
          children[sel] = { textContent: "", style: {}, classList: makeClassList(new Set()) };
        }
        return children[sel];
      },
      querySelectorAll() {
        return [];
      },
    };

    if (id === "sheet-body") {
      let html = "";
      let parsed = [];
      Object.defineProperty(el, "innerHTML", {
        get() {
          return html;
        },
        set(value) {
          html = String(value);
          parsed = [];
          const tagRe = /<(button|a|div|span)\b([^>]*)>/gi;
          let m;
          while ((m = tagRe.exec(html))) {
            const attrs = {};
            const attrRe = /([\w-]+)="([^"]*)"/g;
            let a;
            while ((a = attrRe.exec(m[2]))) {
              attrs[a[1]] = a[2].replace(/&amp;/g, "&");
            }
            parsed.push(makeNode(attrs));
          }
        },
      });
      el.querySelectorAll = (sel) => {
        const conds = [...sel.matchAll(/\[([\w-]+)(?:="([^"]*)")?\]/g)];
        if (!conds.length) return [];
        return parsed
          .filter((node) => conds.every(([, name, val]) =>
            Object.prototype.hasOwnProperty.call(node.attrs, name) &&
            (val === undefined || node.attrs[name] === val)))
          .map((node) => {
            if (!node.wrapper) {
              node.wrapper = {
                dataset: node.dataset,
                getAttribute: (name) => (Object.prototype.hasOwnProperty.call(node.attrs, name) ? node.attrs[name] : null),
                get textContent() { return node.textContent; },
                set textContent(v) { node.textContent = v; },
                get onclick() { return node.onclick; },
                set onclick(fn) { node.onclick = fn; },
                classList: makeClassList(new Set()),
              };
            }
            return node.wrapper;
          });
      };
      el._nodes = () => parsed;
      return el;
    }

    return el;
  }

  const doc = {
    visibilityState: "visible",
    getElementById(id) {
      if (!els.has(id)) els.set(id, makeEl(id));
      return els.get(id);
    },
    createElement() {
      return makeEl("created-" + Math.random().toString(36).slice(2));
    },
    addEventListener() {},
  };

  const nav = { userAgent: "Mozilla/5.0", onLine: scenario === "offline" ? false : true };
  const winHandlers = {};
  const windowObj = {
    location: { origin: "http://localhost:18845", search: "" },
    matchMedia: () => ({ matches: false }),
    navigator: nav,
    innerHeight: 844,
    addEventListener(event, fn) {
      (winHandlers[event] = winHandlers[event] || []).push(fn);
    },
  };

  function FakeMarker(opts) {
    this.el = opts.element;
    this.removed = false;
    createdMarkers.push(this);
  }
  FakeMarker.prototype.setLngLat = function setLngLat(lngLat) {
    this.lngLat = lngLat;
    return this;
  };
  FakeMarker.prototype.addTo = function addTo(map) {
    this.map = map;
    return this;
  };
  FakeMarker.prototype.remove = function remove() {
    this.removed = true;
    return this;
  };

  function FakeMap() {
    this.sources = {};
    this.handlers = {};
    this.removed = false;
  }
  FakeMap.prototype.on = function on(event, cb) {
    this.handlers[event] = cb;
    if (event === "load") cb();
    return this;
  };
  FakeMap.prototype.addSource = function addSource(id, source) {
    this.sources[id] = source;
  };
  FakeMap.prototype.getSource = function getSource(id) {
    if (!this.sources[id]) this.sources[id] = { setData() {} };
    return this.sources[id];
  };
  FakeMap.prototype.addLayer = function addLayer() {};
  FakeMap.prototype.remove = function remove() {
    this.removed = true;
  };
  FakeMap.prototype.queryRenderedFeatures = function queryRenderedFeatures() {
    return [];
  };

  const storeMap = new Map();
  storeMap.set(
    "maps_friends_session_v1",
    JSON.stringify({
      member_token: "tok1",
      member_id: "m1",
      room_id: "room-1",
      room_name: "Outing Fixture A",
      invite_code: "MEET-7788",
    })
  );
  if (scenario === "offline") {
    storeMap.set(
      "maps_friends_room_cache_v1",
      JSON.stringify({
        room_id: "room-1",
        saved_at: NOW_START - 120000,
        data: statePayload(),
      })
    );
  }

  const RealDate = Date;
  function FakeDate(...args) {
    return new RealDate(...args);
  }
  FakeDate.now = () => now;
  FakeDate.parse = RealDate.parse;
  FakeDate.UTC = RealDate.UTC;
  FakeDate.prototype = RealDate.prototype;

  const sandbox = {
    window: windowObj,
    location: windowObj.location,
    navigator: nav,
    document: doc,
    localStorage: {
      getItem: (k) => (storeMap.has(k) ? storeMap.get(k) : null),
      setItem: (k, v) => storeMap.set(k, String(v)),
      removeItem: (k) => storeMap.delete(k),
    },
    crypto: { randomUUID: () => "web-uuid" },
    URLSearchParams,
    Date: FakeDate,
    setTimeout: () => 1,
    clearTimeout: () => {},
    setInterval: (fn) => {
      intervals.push(fn);
      return intervals.length;
    },
    clearInterval: () => {},
    fetch: fetchImpl,
    console: { debug() {}, log() {}, warn() {}, error() {} },
    maplibregl: { Map: FakeMap, Marker: FakeMarker },
  };

  vm.runInNewContext(src, sandbox);
  return { sandbox, els, windowObj, winHandlers };
}

(async () => {
  const h = makeHarness();
  await settle();
  const banner = () => h.els.get("freshness-banner");
  const dot = () => h.els.get("room-dot");
  const sheet = () => h.els.get("sheet-body");
  const out = {
    scenario,
    bannerText: banner() ? banner().textContent : "",
    bannerClass: banner() ? banner().className : "",
    bannerHidden: banner() ? banner().classList.contains("hidden") : null,
    dotClass: dot() ? dot().className : "",
    spotMarkers: createdMarkers
      .filter((m) => m.el && m.el.dataset && m.el.dataset.spotName)
      .map((m) => ({ name: m.el.dataset.spotName, category: m.el.dataset.category, cls: m.el.className, removed: m.removed })),
    fetchCalls: fetchCalls.slice(),
  };

  if (scenario === "provider_error") {
    const meetupMarker = createdMarkers.find((m) => m.el && m.el.dataset.spotName === "Soho Square Meetup");
    if (!meetupMarker || typeof meetupMarker.el.onclick !== "function") {
      out.error = "meetup marker missing";
      process.stdout.write(JSON.stringify(out));
      return;
    }
    meetupMarker.el.onclick({ stopPropagation() {} });
    const routeBtn = sheet().querySelectorAll("[data-sgo]").find((b) => b.getAttribute("data-sgo") === "s-meetup");
    if (!routeBtn || typeof routeBtn.onclick !== "function") {
      out.error = "route button missing";
      process.stdout.write(JSON.stringify(out));
      return;
    }
    routeBtn.onclick();
    await settle();
    out.sheetTitle = h.els.get("sheet-title").textContent;
    out.sheetSub = h.els.get("sheet-sub").textContent;
    out.sheetHtml = sheet().innerHTML;
    out.routeNodes = sheet()._nodes().map((n) => n.attrs).filter((a) => a["data-external-dir"] || a["data-fallback"] || a["data-route-failure"]);
    out.markersAfter = createdMarkers
      .filter((m) => m.el && m.el.dataset && m.el.dataset.spotName)
      .map((m) => ({ name: m.el.dataset.spotName, category: m.el.dataset.category, removed: m.removed }));
  }

  if (scenario === "offline") {
    const meetupMarker = createdMarkers.find((m) => m.el && m.el.dataset.spotName === "Soho Square Meetup");
    if (meetupMarker && typeof meetupMarker.el.onclick === "function") {
      meetupMarker.el.onclick({ stopPropagation() {} });
      const routeBtn = sheet().querySelectorAll("[data-sgo]").find((b) => b.getAttribute("data-sgo") === "s-meetup");
      if (routeBtn && typeof routeBtn.onclick === "function") {
        routeBtn.onclick();
        await settle();
      }
    }
    out.sheetTitle = h.els.get("sheet-title").textContent;
    out.sheetSub = h.els.get("sheet-sub").textContent;
    out.sheetHtml = sheet().innerHTML;
  }

  if (scenario === "outdated") {
    now += 30000;
    if (intervals.length && typeof intervals[0] === "function") {
      intervals[0]();
    }
    await settle(2);
    out.bannerTextAfterTick = banner().textContent;
    out.bannerClassAfterTick = banner().className;
    out.bannerHiddenAfterTick = banner().classList.contains("hidden");
    out.dotClassAfterTick = dot().className;
  }

  out.fetchCalls = fetchCalls.slice();
  process.stdout.write(JSON.stringify(out));
})().catch((err) => {
  process.stdout.write(JSON.stringify({ scenario, error: String(err && err.stack || err) }));
});
"""
    proc = subprocess.run(
        ["node", "-e", harness, str(APP_JS), scenario],
        capture_output=True,
        text=True,
        check=True,
        timeout=15,
    )
    out = json.loads(proc.stdout)
    assert "error" not in out, out

    assert len(out["spotMarkers"]) == 2
    assert {m["name"] for m in out["spotMarkers"]} == {"Soho Square Meetup", "Backup Cafe"}
    assert {m["category"] for m in out["spotMarkers"]} == {"meetup", "backup"}
    assert all(not m["removed"] for m in out["spotMarkers"])

    if scenario == "provider_error":
        assert "provider error" in out["sheetSub"].lower()
        html = out["sheetHtml"].lower()
        assert "directions provider error" in html
        assert "meetup pin" in html and "soho square meetup" in html
        assert "backup pin" in html and "backup cafe" in html
        assert "data-external-dir=\"meetup\"" in out["sheetHtml"]
        assert "data-external-dir=\"backup\"" in out["sheetHtml"]
        assert "maps.apple.com" in out["sheetHtml"] and "google.com/maps" in out["sheetHtml"]
        assert "/f/route?" in " ".join(out["fetchCalls"])
        assert all(not m["removed"] for m in out["markersAfter"])
    elif scenario == "offline":
        assert not out["bannerHidden"]
        assert "offline" in out["bannerText"].lower()
        assert "cached room data" in out["bannerText"].lower()
        assert "not live" in out["bannerText"].lower()
        assert "err" in out["bannerClass"]
        assert "offline" in out["dotClass"]
        assert not any("/f/route?" in c for c in out["fetchCalls"])
        assert "offline" in out["sheetSub"].lower()
        html = out["sheetHtml"].lower()
        assert "offline" in html and "meetup pin" in html and "backup pin" in html
        assert "maps.apple.com" in out["sheetHtml"] and "google.com/maps" in out["sheetHtml"]
    elif scenario == "outdated":
        assert out["bannerHidden"] is True
        assert out["bannerHiddenAfterTick"] is False
        assert "outdated" in out["bannerTextAfterTick"].lower()
        assert "not live" in out["bannerTextAfterTick"].lower()
        assert "warn" in out["bannerClassAfterTick"]
        assert "stale" in out["dotClassAfterTick"]
