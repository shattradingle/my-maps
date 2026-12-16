// search — the pc's own place index plus the people already in memory.

(() => {
  function init() {
    let searchTimer = null;

    $("search").oninput = (e) => {
      clearTimeout(searchTimer);
      const q = e.target.value.trim();
      if (q.length < 2) {
        $("results").hidden = true;
        return;
      }
      searchTimer = setTimeout(async () => {
        const people = state.people
          .filter((p) => p.person.toLowerCase().includes(q.toLowerCase()))
          .slice(0, 6);
        let places = [];
        let searchError = "";
        try {
          const near = map.getCenter();
          const res = await api(`/v2/search?q=${encodeURIComponent(q)}&lat=${near.lat}&lon=${near.lng}&limit=8`);
          places = Array.isArray(res.results) ? res.results : [];
        } catch (err) {
          // the pc may be busy or the index down: say so, do not look empty
          searchError = err.message || "place search failed";
        }
        const rows = [
          ...people.map((p) => ({
            kind: "person", label: p.person, meta: `${p.count} pins`,
            lat: p.lat, lon: p.lon,
          })),
          ...places.map((p) => ({
            kind: "place", label: p.name,
            meta: p.distance_m != null ? `${p.distance_m} m` : p.kind,
            lat: p.lat, lon: p.lon,
          })),
        ];
        $("results").hidden = rows.length === 0 && !searchError;
        const notice = searchError
          ? `<li class="quiet"><span class="name">places: ${esc(searchError)}</span></li>`
          : "";
        $("results").innerHTML = notice + rows.map((r, i) => `
          <li data-i="${i}"><span class="name">${esc(r.label)}</span>
            <span class="meta">${esc(r.meta)}</span>
            <button class="mini" data-route="${i}" title="route here">→</button></li>`).join("");
        $("results").onclick = (ev) => {
          const routeBtn = ev.target.closest("[data-route]");
          const li = ev.target.closest("[data-i]");
          if (!li) return;
          const row = rows[Number(li.dataset.i)];
          if (routeBtn) {
            Router.start(row.lat, row.lon);
          } else {
            map.flyTo({ center: [row.lon, row.lat], zoom: 16, duration: 600 });
            if (row.kind === "person") {
              showPerson(row.label);
            } else if (state.places.some((p) => p.name === row.label)) {
              showPlace(row.label);
            } else {
              panel(`
                <div class="card"><h1>${esc(row.label)}</h1>
                  <div class="place">${esc(row.meta)}</div>
                  <div class="actions">
                    <button id="route">route here</button>
                    <button class="dim" id="spot">spot here</button>
                  </div></div>`);
              $("route").onclick = () => Router.start(row.lat, row.lon);
              $("spot").onclick = () => openSpotModal(row.lat, row.lon, row.label);
            }
          }
          $("results").hidden = true;
        };
      }, 160);
    };
  }

  window.Search = { init };
})();
