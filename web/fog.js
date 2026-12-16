// fog of war — one image per viewport, asked for after the map settles.
//
// Split out so the map setup reads as one thing. The png is fetched here rather
// than handed to the source as a url: an image source that fails to load throws
// an unhandled map error, and fog is decoration that must not do that.

(() => {
  // a 1x1 transparent png keeps the source valid while the real image is in flight
  const BLANK = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJ"
    + "AAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==";
  let enabled = false;
  let timer = null;
  let lastHref = null;
  const map = () => window.map;

  function bounds() {
    const b = map().getBounds();
    const pad = 0.01;
    return {
      w: b.getWest() - pad, s: b.getSouth() - pad,
      e: b.getEast() + pad, n: b.getNorth() + pad,
    };
  }

  function coordinates(b) {
    return [[b.w, b.n], [b.e, b.n], [b.e, b.s], [b.w, b.s]];
  }

  function url(b) {
    const bbox = [b.w, b.s, b.e, b.n].map((v) => v.toFixed(5)).join(",");
    return `/api/fog.png?bbox=${bbox}&size=512`;
  }

  function swap(source, href, b) {
    source.updateImage({ url: href, coordinates: coordinates(b) });
    if (lastHref) URL.revokeObjectURL(lastHref);
    lastHref = href;
  }

  async function refresh() {
    if (!enabled) return;
    const source = map()?.getSource("fog");
    if (!source || !source.updateImage) return;
    const b = bounds();
    try {
      const res = await fetch(url(b), { credentials: "same-origin" });
      if (!res.ok) {
        // 401/403 means the token died; 503 means pillow is missing on the box
        window.Net?.quiet(`fog unavailable (${res.status})`);
        return;
      }
      const blob = await res.blob();
      if (!enabled) return; // toggled off while the png was in flight
      swap(source, URL.createObjectURL(blob), b);
    } catch {
      window.Net?.quiet("fog unavailable");
    }
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(refresh, 350);
  }

  function set(on) {
    enabled = Boolean(on);
    if (!map()?.isStyleLoaded()) return;
    if (!enabled) {
      if (map().getLayer("fog-layer")) {
        map().setLayoutProperty("fog-layer", "visibility", "none");
      }
      return;
    }
    if (!map().getSource("fog")) {
      const b = bounds();
      map().addSource("fog", {
        type: "image", url: BLANK, coordinates: coordinates(b),
      });
      map().addLayer({
        id: "fog-layer", type: "raster", source: "fog",
        paint: { "raster-opacity": 0.94 },
      }, "pin-cluster");
    } else {
      map().setLayoutProperty("fog-layer", "visibility", "visible");
    }
    refresh();
  }

  window.Fog = { set, schedule, refresh };
})();
