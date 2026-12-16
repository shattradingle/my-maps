(() => {
  "use strict";

  const VIBE_TAGS = ["banger", "cheap", "late-night", "quiet", "good coffee", "date spot"];

  function el(tag, cls, text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }

  function safeHref(url) {
    if (!url || typeof url !== "string") return "";
    return /^https?:\/\//i.test(url.trim()) ? url.trim() : "";
  }

  function openLightbox(url, caption) {
    const existing = document.getElementById("photo-lightbox");
    if (existing) existing.remove();
    const wrap = el("div", "lightbox");
    wrap.id = "photo-lightbox";
    const close = el("button", "lightbox-close", "✕");
    close.type = "button";
    close.setAttribute("aria-label", "Close photo");
    const img = document.createElement("img");
    img.src = url;
    img.alt = caption || "Photo";
    img.className = "lightbox-img";
    const cap = el("div", "lightbox-cap", caption || "");
    wrap.append(close, img, cap);
    const dismiss = () => wrap.remove();
    close.onclick = dismiss;
    wrap.onclick = (e) => { if (e.target === wrap) dismiss(); };
    document.body.appendChild(wrap);
  }

  function renderGallery(photos) {
    const row = el("div", "photo-strip");
    photos.forEach((p) => {
      const url = safeHref(p.url);
      if (!url) return;
      const card = el("button", "photo-tile");
      card.type = "button";
      const img = document.createElement("img");
      img.src = url;
      img.alt = p.caption || "Place photo";
      img.loading = "lazy";
      img.onerror = () => card.remove();
      const src = el("span", "photo-src", p.source || "");
      card.append(img, src);
      card.onclick = () => openLightbox(safeHref(p.full_url) || url, p.caption || p.source || "");
      row.appendChild(card);
    });
    return row.childElementCount ? row : null;
  }

  function renderStreetView(detail, place) {
    const shots = Array.isArray(detail.street_view) ? detail.street_view : [];
    const box = el("div", "sv-card");
    const head = el("div", "row-between");
    const left = el("div", "sv-title", "Street View");
    const right = el("div", "sv-links");
    const gsv = safeHref(detail.gsv_url) ||
      `https://www.google.com/maps/@?api=1&map_action=pano&viewpoint=${place.lat},${place.lon}`;

    if (shots.length) {
      let activeIdx = 0;
      const stage = el("div", "sv-stage");
      const img = document.createElement("img");
      img.className = "sv-img";
      img.alt = "Street-level view";
      const badge = el("span", "sv-badge");
      const expand = el("button", "sv-expand", "Full view");
      expand.type = "button";

      const showShot = (idx) => {
        activeIdx = idx;
        const s = shots[idx];
        img.src = safeHref(s.image_url) || safeHref(s.thumb_url);
        const bits = [];
        if (s.heading != null) bits.push(`${Math.round(s.heading)}°`);
        if (s.distance_m != null) bits.push(`${s.distance_m}m away`);
        if (s.captured_at) bits.push(s.captured_at);
        badge.textContent = bits.join(" · ") || "Street level";
        thumbs.querySelectorAll("button").forEach((b, i) => b.classList.toggle("active", i === idx));
      };

      expand.onclick = () => {
        const s = shots[activeIdx];
        openLightbox(safeHref(s.hd_url) || safeHref(s.image_url), `Street View · ${place.name || ""}`);
      };
      img.onclick = expand.onclick;

      const panoHref = safeHref(shots[0].viewer_url);
      if (panoHref) {
        const a360 = el("a", "link-btn route", "360°");
        a360.href = panoHref;
        a360.target = "_blank";
        a360.rel = "noopener noreferrer";
        right.appendChild(a360);
      }
      const aGsv = el("a", "link-btn", "Google SV");
      aGsv.href = gsv;
      aGsv.target = "_blank";
      aGsv.rel = "noopener noreferrer";
      right.appendChild(aGsv);

      stage.append(img, badge, expand);
      head.append(left, right);
      box.append(head, stage);

      const thumbs = el("div", "sv-thumbs");
      if (shots.length > 1) {
        shots.forEach((s, i) => {
          const tb = el("button", "sv-thumb");
          tb.type = "button";
          const ti = document.createElement("img");
          ti.src = safeHref(s.thumb_url) || safeHref(s.image_url);
          ti.alt = `Angle ${i + 1}`;
          tb.appendChild(ti);
          tb.onclick = () => showShot(i);
          thumbs.appendChild(tb);
        });
        box.appendChild(thumbs);
      }
      showShot(0);
    } else {
      const aGsv = el("a", "btn small", "Open Street View");
      aGsv.href = gsv;
      aGsv.target = "_blank";
      aGsv.rel = "noopener noreferrer";
      head.append(left, el("span", "muted", "External 360°"));
      box.append(head, aGsv);
    }
    return box;
  }

  function renderReviews(detail, place, ctx, onUpdated) {
    const wrap = el("div", "card rev-card");
    const head = el("div", "row-between");
    const title = detail.rating_count
      ? `Reviews · ★ ${detail.rating_avg} (${detail.rating_count})`
      : "Room reviews";
    head.append(el("strong", "", title));
    const toggle = el("button", "link-btn", "+ Add review");
    toggle.type = "button";
    head.appendChild(toggle);
    wrap.appendChild(head);

    const form = el("div", "rev-form hidden");
    let chosenStars = 5;
    const chosenTags = new Set();
    const starRow = el("div", "star-row");
    const starBtns = [1, 2, 3, 4, 5].map((n) => {
      const b = el("button", "star-btn active", "★");
      b.type = "button";
      b.setAttribute("aria-label", `${n} stars`);
      b.onclick = () => {
        chosenStars = n;
        starBtns.forEach((sb, idx) => sb.classList.toggle("active", idx < n));
      };
      starRow.appendChild(b);
      return b;
    });

    const tagRow = el("div", "pill-row");
    VIBE_TAGS.forEach((t) => {
      const chip = el("button", "chip", t);
      chip.type = "button";
      chip.onclick = () => {
        if (chosenTags.has(t)) chosenTags.delete(t);
        else if (chosenTags.size < 4) chosenTags.add(t);
        chip.classList.toggle("active", chosenTags.has(t));
      };
      tagRow.appendChild(chip);
    });

    const input = document.createElement("input");
    input.className = "input";
    input.type = "text";
    input.maxLength = 240;
    input.placeholder = "Quick verdict…";

    const submit = el("button", "btn primary small", "Post review");
    submit.type = "button";
    submit.onclick = async () => {
      submit.disabled = true;
      try {
        const res = await ctx.api("/f/place-review", {
          method: "POST",
          body: {
            lat: place.lat,
            lon: place.lon,
            name: place.name || "",
            rating: chosenStars,
            text: input.value.trim(),
            tags: Array.from(chosenTags),
          },
        });
        ctx.notice("Review posted");
        onUpdated(res);
      } catch (err) {
        ctx.notice(err.message, true);
        submit.disabled = false;
      }
    };

    form.append(starRow, tagRow, input, submit);
    wrap.appendChild(form);
    toggle.onclick = () => form.classList.toggle("hidden");

    const list = el("div", "rev-list");
    const reviews = Array.isArray(detail.reviews) ? detail.reviews : [];
    if (!reviews.length) {
      list.appendChild(el("div", "muted rev-empty", "No reviews yet — be first."));
    } else {
      reviews.forEach((r) => {
        const item = el("div", "rev-item");
        const top = el("div", "row-between");
        top.append(
          el("strong", "", r.author || "Friend"),
          el("span", "rev-stars", "★".repeat(Math.max(1, Math.min(5, r.rating || 5)))),
        );
        item.appendChild(top);
        if (r.text) item.appendChild(el("div", "rev-text", r.text));
        if (Array.isArray(r.tags) && r.tags.length) {
          const tr = el("div", "pill-row");
          r.tags.forEach((tg) => tr.appendChild(el("span", "badge", tg)));
          item.appendChild(tr);
        }
        list.appendChild(item);
      });
    }
    wrap.appendChild(list);
    return wrap;
  }

  async function open(place, ctx) {
    const title = place.name || "Dropped pin";
    const subParts = [place.kind, place.distance_m != null ? ctx.fmtDist(place.distance_m) : ""].filter(Boolean);
    const gen = ctx.openSheet(title, subParts.join(" · ") || `${place.lat.toFixed(4)}, ${place.lon.toFixed(4)}`, "");
    ctx.focusPlace(place);

    const body = document.getElementById("sheet-body");
    body.textContent = "";

    // Skeleton shimmer while place-detail loads in parallel
    const skeleton = el("div", "photo-skeleton");
    body.appendChild(skeleton);

    // Instant travel action bar (never waits on network)
    const modeRow = el("div", "pill-row");
    [["transit", "Tube"], ["foot", "Walk"], ["bike", "Bike"], ["car", "Drive"]].forEach(([m, lbl]) => {
      const b = el("button", "chip active", lbl);
      b.type = "button";
      b.onclick = () => ctx.routeTo(title, place.lat, place.lon, m);
      modeRow.appendChild(b);
    });
    body.appendChild(modeRow);

    const quickRow = el("div", "action-row");
    const saveBtn = el("button", "btn small", "Save spot");
    saveBtn.type = "button";
    saveBtn.onclick = async () => {
      saveBtn.disabled = true;
      try {
        await ctx.api("/f/spots", {
          method: "POST",
          body: { name: title, lat: place.lat, lon: place.lon, category: place.kind || "spot", note: place.detail || "" },
        });
        ctx.notice(`Saved ${title}`);
        ctx.refreshState();
      } catch (err) {
        ctx.notice(err.message, true);
        saveBtn.disabled = false;
      }
    };
    const checkinBtn = el("button", "btn small", "Check in");
    checkinBtn.type = "button";
    checkinBtn.onclick = () => ctx.checkIn(title, place.lat, place.lon);
    const shareBtn = el("button", "btn small", "Share");
    shareBtn.type = "button";
    shareBtn.onclick = () => ctx.copyOrShare(
      `https://www.google.com/maps/search/?api=1&query=${place.lat},${place.lon}`,
      title,
      "Copied place link",
    );
    quickRow.append(saveBtn, checkinBtn, shareBtn);
    body.appendChild(quickRow);

    const detailSlot = el("div", "place-detail-slot");
    body.appendChild(detailSlot);

    const renderDetail = (detail) => {
      if (gen !== ctx.getSheetGen()) return;
      skeleton.remove();
      detailSlot.textContent = "";
      body.querySelectorAll(".photo-strip").forEach((n) => n.remove());

      const gallery = Array.isArray(detail.photos) && detail.photos.length ? renderGallery(detail.photos) : null;
      if (gallery) body.insertBefore(gallery, modeRow);

      // Live open/closed + hygiene + rating pill bar
      const metaRow = el("div", "pill-row");
      if (detail.status_label) {
        const cls = detail.open_now === true ? "status-pill open" : detail.open_now === false ? "status-pill closed" : "status-pill";
        metaRow.appendChild(el("span", cls, detail.status_label));
      }
      if (detail.rating_count) {
        metaRow.appendChild(el("span", "status-pill rating", `★ ${detail.rating_avg} (${detail.rating_count})`));
      }
      if (detail.hygiene_rating != null) {
        metaRow.appendChild(el("span", "status-pill", `FSA ${detail.hygiene_rating}/5`));
      }
      if (metaRow.childElementCount) detailSlot.appendChild(metaRow);

      // Website + Phone + Wikipedia action chips
      const links = el("div", "action-row");
      const webUrl = safeHref(detail.website);
      if (webUrl) {
        const a = el("a", "btn primary small", "Website");
        a.href = webUrl;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        links.appendChild(a);
      }
      if (detail.phone) {
        const a = el("a", "btn small", "Call");
        a.href = `tel:${detail.phone.replace(/[^+\d]/g, "")}`;
        links.appendChild(a);
      }
      const wikiUrl = safeHref(detail.wiki_url);
      if (wikiUrl) {
        const a = el("a", "btn small", "Wiki");
        a.href = wikiUrl;
        a.target = "_blank";
        a.rel = "noopener noreferrer";
        links.appendChild(a);
      }
      if (links.childElementCount) detailSlot.appendChild(links);

      if (detail.summary) {
        const about = el("div", "card");
        about.appendChild(el("div", "place-summary", detail.summary));
        if (detail.today_hours) {
          about.appendChild(el("div", "place-hours-line", `Today: ${detail.today_hours}`));
        }
        if (detail.address) {
          about.appendChild(el("div", "list-row-sub", detail.address));
        }
        if (Array.isArray(detail.highlights) && detail.highlights.length) {
          const hr = el("div", "pill-row");
          hr.style.marginTop = "8px";
          detail.highlights.forEach((h) => hr.appendChild(el("span", "badge", h)));
          about.appendChild(hr);
        }
        detailSlot.appendChild(about);
      } else if (detail.address || detail.today_hours || (detail.highlights && detail.highlights.length)) {
        const about = el("div", "card");
        if (detail.today_hours) about.appendChild(el("div", "place-hours-line", `Today: ${detail.today_hours}`));
        if (detail.address) about.appendChild(el("div", "list-row-sub", detail.address));
        if (Array.isArray(detail.highlights) && detail.highlights.length) {
          const hr = el("div", "pill-row");
          hr.style.marginTop = "6px";
          detail.highlights.forEach((h) => hr.appendChild(el("span", "badge", h)));
          about.appendChild(hr);
        }
        detailSlot.appendChild(about);
      }

      detailSlot.appendChild(renderStreetView(detail, place));
      detailSlot.appendChild(renderReviews(detail, place, ctx, (updated) => {
        renderDetail({ ...detail, ...updated });
      }));
    };

    try {
      const qs = new URLSearchParams({
        lat: String(place.lat),
        lon: String(place.lon),
        name: place.name || "",
        hours: place.hours || "",
      });
      const detail = await ctx.api(`/f/place-detail?${qs.toString()}`);
      renderDetail(detail);
    } catch (err) {
      if (gen !== ctx.getSheetGen()) return;
      skeleton.remove();
      detailSlot.appendChild(el("div", "error-text", err.message || "Could not load place info"));
    }
  }

  window.MapsPlaceSheet = { open, openLightbox };
})();
