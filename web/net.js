// net — the only file that knows how this page talks to the box.
//
// One fetch wrapper (deadline + one retry), the token banner for a dead key, the
// header pill fed by /v2/health, and a quiet line for decoration that fails.
// Everything else calls api() and forgets about transport.

(() => {
  const TIMEOUT_MS = 12000;
  const HEALTH_EVERY_MS = 30000;
  const QUIET_EVERY_MS = 30000;

  const conn = { online: navigator.onLine, health: null, seen: 0 };
  let quietAt = 0;
  let pollTimer = null;
  const reconnectHandlers = [];

  class ApiError extends Error {
    constructor(message, { status = 0, code = "", retryable = false, body = null } = {}) {
      super(message);
      this.name = "ApiError";
      this.status = status;
      this.code = code;
      this.retryable = retryable;
      this.body = body;
    }
  }

  // the server speaks {error, error_code, retryable}: keep the code, never the
  // bare status, or the UI can only say "something went wrong"
  async function errorOf(res) {
    let body = null;
    try {
      body = await res.json();
    } catch {
      body = null; // a proxy or a crash page answers in html
    }
    if (body && typeof body === "object" && !Array.isArray(body)) {
      return new ApiError(body.error || `http ${res.status}`, {
        status: res.status,
        code: body.error_code || "",
        retryable: Boolean(body.retryable),
        body,
      });
    }
    return new ApiError(`http ${res.status} ${res.statusText}`.trim(), {
      status: res.status,
      retryable: res.status >= 500 || res.status === 429,
    });
  }

  async function api(path, opts = {}) {
    let failure = null;
    for (let attempt = 0; attempt < 2; attempt += 1) {
      const ctrl = new AbortController();
      const timer = setTimeout(() => ctrl.abort(), TIMEOUT_MS);
      try {
        const res = await fetch(path, {
          credentials: "same-origin", ...opts, signal: ctrl.signal,
        });
        if (res.status === 401 || res.status === 403) {
          needToken();
          throw await errorOf(res);
        }
        if (!res.ok) throw await errorOf(res);
        return await res.json();
      } catch (err) {
        failure = err;
        // an abort or a dropped socket is worth one more go; a 400 is not
        const transient = err instanceof ApiError
          ? err.retryable
          : err.name === "AbortError" || err instanceof TypeError;
        if (!transient) throw err;
      } finally {
        clearTimeout(timer);
      }
    }
    degraded();
    throw failure;
  }

  function bannerEl() {
    return document.getElementById("banner");
  }

  function hideBanner() {
    const el = bannerEl();
    if (!el) return;
    el.hidden = true;
    el.textContent = "";
  }

  function showBanner(text, retry) {
    const el = bannerEl();
    if (!el) return;
    el.textContent = "";
    const span = document.createElement("span");
    span.textContent = text;
    el.append(span);
    if (retry) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = "retry";
      btn.onclick = () => {
        hideBanner();
        retry();
      };
      el.append(btn);
    }
    el.hidden = false;
  }

  function needToken() {
    const el = bannerEl();
    if (!el || !el.hidden) return; // already asking: do not fight itself
    el.textContent = "";
    const label = document.createElement("span");
    label.textContent = "token missing or expired";
    const form = document.createElement("form");
    // constant markup only: the token goes into a URL, never into this html
    form.innerHTML = '<input id="token-input" placeholder="paste token"'
      + ' autocomplete="off" spellcheck="false"><button type="submit">reconnect</button>';
    form.onsubmit = (ev) => {
      ev.preventDefault();
      const tok = form.querySelector("#token-input").value.trim();
      if (tok) window.location.replace(`/?k=${encodeURIComponent(tok)}`);
    };
    const reopen = document.createElement("button");
    reopen.type = "button";
    reopen.className = "dim";
    reopen.textContent = "reload";
    reopen.onclick = () => window.location.reload();
    el.append(label, form, reopen);
    el.hidden = false;
  }

  function degraded() {
    conn.health = null;
    paint();
  }

  function paint() {
    const el = document.getElementById("conn");
    if (!el) return;
    const up = conn.health;
    const tiles = up ? (up.tiles_ready ? "live" : "down") : "unknown";
    const router = up ? (up.router_ready ? "live" : "down") : "unknown";
    let cls = "conn ok";
    let text = "connected";
    if (!conn.online) {
      cls = "conn off";
      text = "offline";
    } else if (!up || !up.db_ok) {
      cls = "conn bad";
      text = "degraded";
    } else if (!up.tiles_ready || !up.router_ready) {
      cls = "conn bad";
      text = "degraded";
    }
    el.className = cls;
    el.textContent = text;
    el.title = `tiles ${tiles} · router ${router} · tap to reconnect`;
    el.dataset.tiles = tiles;
    el.dataset.router = router;
  }

  async function check() {
    conn.online = navigator.onLine;
    try {
      conn.health = await api("/v2/health");
      conn.seen = Date.now();
    } catch {
      conn.health = null;
    }
    paint();
    return conn.health;
  }

  function quiet(text) {
    const now = Date.now();
    if (now - quietAt < QUIET_EVERY_MS) return;
    quietAt = now;
    showBanner(text);
    setTimeout(() => {
      if (Date.now() - quietAt >= QUIET_EVERY_MS) hideBanner();
    }, 5000);
  }

  async function reconnect() {
    hideBanner();
    const health = await check();
    if (health) reconnectHandlers.forEach((fn) => fn(health));
    return health;
  }

  function onReconnect(fn) {
    reconnectHandlers.push(fn);
  }

  function start() {
    const el = document.getElementById("conn");
    if (el) el.onclick = () => reconnect().then(() => window.location.reload());
    window.addEventListener("offline", () => {
      conn.online = false;
      conn.health = null;
      paint();
    });
    window.addEventListener("online", () => {
      conn.online = true;
      reconnect().then((h) => {
        if (!h) quiet("still no connection to the map server");
      });
    });
    paint();
    check();
    clearInterval(pollTimer);
    pollTimer = setInterval(check, HEALTH_EVERY_MS);
  }

  window.ApiError = ApiError;
  window.api = api;
  window.Net = {
    start, check, reconnect, onReconnect, quiet, needToken,
    notice: showBanner, hideBanner, paint, state: conn,
  };
})();
