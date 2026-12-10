// pdfodactyl review page. Talks only to the local server that served it.
"use strict";

const S = {
  data: null,     // server state
  cur: 0,         // current document index
  local: {},      // per document: { enabled: {id: bool}, manual: [], remember: {}, dirty, open: {} }
  selected: null, // selected manual box id
  busy: false,
};

const $ = (sel, el = document) => el.querySelector(sel);
const h = (tag, attrs = {}, ...kids) => {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className = v;
    else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "style") el.setAttribute("style", v);
    else if (v === true) el.setAttribute(k, "");
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat()) {
    if (kid === null || kid === undefined || kid === false) continue;
    el.append(kid.nodeType ? kid : document.createTextNode(String(kid)));
  }
  return el;
};

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Pdfodactyl": "1" },
    body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  const data = await res.json().catch(() => ({ error: res.statusText }));
  if (!res.ok || data.error) throw new Error(data.error || res.statusText);
  return data;
}

function toast(msg, ms = 3000) {
  const t = $("#toast");
  t.textContent = msg;
  t.hidden = false;
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => (t.hidden = true), ms);
}

// ---------------------------------------------------------------- state

function initLocal(doc, force = false) {
  if (S.local[doc.id] && !force) return;
  const enabled = {};
  for (const c of doc.candidates || []) enabled[c.id] = c.enabled;
  S.local[doc.id] = {
    enabled,
    manual: [],
    remember: { enabled: true, name: doc.supplier ? doc.supplier.name : "" },
    outName: doc.outName,
    dirty: false,
    open: { you: true, person: true, manual: true },
  };
}

function loadState(state) {
  S.data = state;
  for (const doc of state.docs) {
    const L = S.local[doc.id];
    // documents you haven't touched pick up re-analysis (e.g. a supplier you just saved)
    initLocal(doc, !L || (!L.dirty && !doc.done));
  }
}

const doc = () => S.data.docs[S.cur];
const L = () => S.local[doc().id];

function contains(outer, inner) {
  const t = 1.5;
  return inner[0] >= outer[0] - t && inner[1] >= outer[1] - t && inner[2] <= outer[2] + t && inner[3] <= outer[3] + t;
}

// Which enabled layout area, if any, already covers a detailed finding?
function coveredBy(d) {
  const loc = S.local[d.id];
  const layout = (d.candidates || []).filter((c) => c.category === "layout" && loc.enabled[c.id]);
  const out = {};
  for (const c of d.candidates || []) {
    if (c.category === "layout") continue;
    const parent = layout.find((p) => p.page === c.page && c.rects.every((r) => p.rects.some((pr) => contains(pr, r))));
    if (parent) out[c.id] = parent.id;
  }
  return out;
}

// ---------------------------------------------------------------- rendering

function render() {
  renderTabs();
  renderSide();
  renderPages();
}

function renderTabs() {
  const nav = $("#tabs");
  nav.replaceChildren();
  if (S.data.docs.length < 2) return;
  S.data.docs.forEach((d, i) => {
    nav.append(
      h("button", { class: "tab" + (i === S.cur ? " active" : ""), title: d.path, onclick: () => switchDoc(i) },
        d.done ? h("span", { class: "tick" }, "✓") : null, d.name)
    );
  });
}

function switchDoc(i) {
  S.cur = i;
  S.selected = null;
  render();
  $("#pages").scrollTop = 0;
}

function renderSide() {
  const d = doc();
  const outer = $("#side");
  const sameDoc = outer.dataset.doc === String(d.id);
  const prevScroll = sameDoc ? outer.querySelector(".side-scroll")?.scrollTop || 0 : 0;
  outer.dataset.doc = String(d.id);
  const side = h("div", { class: "side-scroll" });
  outer.replaceChildren(side);
  side.append(
    h("div", {},
      h("h1", {}, d.name),
      h("div", { class: "sub" }, d.pages ? `${d.pages.length} page${d.pages.length === 1 ? "" : "s"}` : "")
    )
  );
  if (d.error) {
    side.append(h("div", { class: "card error" }, h("h2", {}, "Can't read this file"), d.error));
    return;
  }
  if (S.data.profile.empty) {
    side.append(h("div", { class: "card note" },
      h("h2", {}, "No profile yet"),
      "Your own details are only found through general patterns. Run ",
      h("code", {}, "pdfodactyl init"), " and add your names, addresses and phone numbers."));
  }
  for (const w of d.warnings || []) side.append(h("div", { class: "card note" }, w));

  side.append(supplierCard(d));
  side.append(summaryLine(d));
  side.append(categoryLists(d));
  side.append(h("div", { class: "hint" }, "Click a box to switch it off or on. Drag on a page to add your own box."));
  if (d.report) side.append(resultCard(d));
  outer.append(goButton(d));
  side.scrollTop = prevScroll;
}

function supplierCard(d) {
  const loc = L();
  const s = d.supplier || { known: false, name: "" };
  const card = h("div", { class: "card" });
  if (s.known) {
    card.append(
      h("h2", {}, "Known supplier"),
      h("div", {}, h("b", {}, s.name), " · areas from last time are already marked"),
      h("label", { class: "check" },
        h("input", { type: "checkbox", checked: loc.remember.enabled, onchange: (e) => { loc.remember.enabled = e.target.checked; loc.dirty = true; } }),
        h("span", {}, "Update the supplier file with my changes"))
    );
    loc.remember.name = s.name;
  } else {
    card.append(
      h("h2", {}, "New supplier"),
      h("label", { class: "check" },
        h("input", { type: "checkbox", checked: loc.remember.enabled, onchange: (e) => { loc.remember.enabled = e.target.checked; loc.dirty = true; renderSide(); } }),
        h("span", {}, "Remember this supplier, so the next document opens with these areas marked")),
      loc.remember.enabled
        ? h("div", { class: "field" },
            h("span", { class: "sub" }, "Name"),
            h("input", { type: "text", value: loc.remember.name || "", placeholder: "Supplier name",
              oninput: (e) => { loc.remember.name = e.target.value; loc.dirty = true; } }))
        : null
    );
  }
  return card;
}

function summaryLine(d) {
  const loc = L();
  const cov = coveredBy(d);
  const on = (d.candidates || []).filter((c) => loc.enabled[c.id] && !cov[c.id]);
  const pages = new Set(on.map((c) => c.page));
  loc.manual.forEach((m) => (m.allPages ? d.pages.forEach((_, i) => pages.add(i)) : pages.add(m.page)));
  const n = on.length + loc.manual.length;
  return h("div", { class: "summary" },
    h("b", {}, n), ` area${n === 1 ? "" : "s"} will be blacked out on `, h("b", {}, pages.size), ` page${pages.size === 1 ? "" : "s"}.`);
}

function categoryLists(d) {
  const loc = L();
  const cov = coveredBy(d);
  const wrap = h("div", { style: "display:flex;flex-direction:column;gap:8px" });
  const cats = Object.keys(S.data.categories);
  for (const cat of cats) {
    const items = (d.candidates || []).filter((c) => c.category === cat);
    if (!items.length) continue;
    const onCount = items.filter((c) => loc.enabled[c.id]).length;
    const box = h("div", { class: "cat" + (loc.open[cat] ? " open" : ""), "data-cat": cat });
    const all = h("input", {
      type: "checkbox", title: "All on / off",
      onclick: (e) => e.stopPropagation(),
      onchange: (e) => { items.forEach((c) => (loc.enabled[c.id] = e.target.checked)); loc.dirty = true; render(); },
    });
    all.checked = onCount === items.length;
    all.indeterminate = onCount > 0 && onCount < items.length;
    box.append(
      h("div", { class: "cat-head", onclick: () => { loc.open[cat] = !loc.open[cat]; renderSide(); } },
        h("span", { class: "chev" }, "›"),
        h("span", { class: "swatch" }),
        h("span", { class: "cat-title" }, S.data.categories[cat]),
        h("span", { class: "count" }, `${onCount}/${items.length}`),
        all)
    );
    const list = h("div", { class: "items" });
    for (const c of items) {
      const cb = h("input", { type: "checkbox", checked: loc.enabled[c.id],
        onclick: (e) => e.stopPropagation(),
        onchange: (e) => { loc.enabled[c.id] = e.target.checked; loc.dirty = true; render(); } });
      list.append(
        h("div", { class: `item ${cat}` + (cov[c.id] ? " covered" : ""), title: c.text, onclick: () => focusBox(c.id, c.page) },
          cb,
          h("div", { class: "what" }, h("div", { class: "txt" }, c.text || c.label), h("div", { class: "lbl" }, c.label)),
          h("span", { class: "pg" }, `p.${c.page + 1}`))
      );
    }
    box.append(list);
    wrap.append(box);
  }
  if (loc.manual.length) {
    const box = h("div", { class: "cat open", "data-cat": "manual" },
      h("div", { class: "cat-head" }, h("span", { class: "swatch" }), h("span", { class: "cat-title" }, "Added by you"),
        h("span", { class: "count" }, loc.manual.length)));
    const list = h("div", { class: "items" });
    for (const m of loc.manual) {
      list.append(
        h("div", { class: "item manual", onclick: () => { S.selected = m.id; renderPages(); focusBox(m.id, m.page); } },
          h("span", {}, ""),
          h("div", { class: "what" }, h("div", { class: "txt" }, m.allPages ? "On every page" : `Page ${m.page + 1}`),
            h("div", { class: "lbl" }, "Your box")),
          h("button", { class: "del", title: "Remove", onclick: (e) => { e.stopPropagation(); removeManual(m.id); } }, "✕"))
      );
    }
    box.append(list);
    wrap.append(box);
  }
  return wrap;
}

function resultCard(d) {
  const r = d.report;
  const card = h("div", { class: "card result" }, h("h2", {}, r.ok ? "Saved and checked" : "Saved, but a check failed"));
  card.append(h("div", { class: "detail" }, r.output));
  for (const c of r.checks) {
    card.append(h("div", { class: "row" },
      h("span", { class: c.ok ? "ok" : "bad" }, c.ok ? "✓" : "✕"),
      h("span", {}, c.name, c.detail ? h("div", { class: "detail" }, c.detail) : null)));
  }
  for (const w of r.warnings) card.append(h("div", { class: "row warn" }, h("span", {}, "!"), h("span", {}, w)));
  if (d.supplierFile) card.append(h("div", { class: "detail", style: "margin-top:6px" }, "Supplier saved: ", d.supplierFile));
  const next = S.data.docs.findIndex((x, i) => i !== S.cur && !x.done && !x.error);
  card.append(h("div", { class: "actions" },
    h("button", { class: "ghost", onclick: () => api("/api/open", { doc: d.id }) }, "Open"),
    h("button", { class: "ghost", onclick: () => api("/api/reveal", { doc: d.id }) }, "Show in Finder"),
    next >= 0 ? h("button", { class: "ghost", onclick: () => switchDoc(next) }, "Next document →") : null));
  return card;
}

function goButton(d) {
  const loc = L();
  const btn = h("button", { class: "primary", disabled: S.busy, onclick: () => applyDoc() },
    S.busy ? "Working…" : d.done ? "Schwärzen again" : "Schwärzen");
  const name = h("input", {
    type: "text", value: loc.outName || d.outName, spellcheck: "false", "aria-label": "File name of the blacked-out copy",
    oninput: (e) => { loc.outName = e.target.value; loc.dirty = true; },
  });
  const removed = d.nameRemoved || [];
  return h("div", { class: "go" },
    h("label", { class: "outname" }, h("span", { class: "sub" }, "Save as"), name),
    removed.length
      ? h("div", { class: "removed" }, "Left out of the file name: ", removed.map((r) => `„${r}“`).join(", "))
      : null,
    btn);
}

function pct(v, total) { return `${(v / total) * 100}%`; }

function renderPages() {
  const d = doc();
  const main = $("#pages");
  const keepScroll = main.dataset.doc === String(d.id) ? main.scrollTop : 0;
  main.replaceChildren();
  main.dataset.doc = String(d.id);
  if (!d.pages) { main.append(h("div", { class: "empty" }, "Nothing to show.")); return; }
  const loc = L();
  const cov = coveredBy(d);
  d.pages.forEach((p, pi) => {
    const overlay = h("div", { class: "overlay", "data-page": pi });
    const cands = (d.candidates || []).filter((c) => c.page === pi)
      .sort((a, b) => (a.category === "layout" ? 0 : 1) - (b.category === "layout" ? 0 : 1));
    for (const c of cands) {
      for (const r of c.rects) {
        const on = loc.enabled[c.id];
        const el = h("div", {
          class: `box ${c.category} ${on ? "on" : "off"}` + (cov[c.id] ? " covered" : ""),
          "data-id": c.id,
          title: `${c.label}${c.text ? ": " + c.text : ""}\n(click to switch ${on ? "off" : "on"})`,
          style: `left:${pct(r[0], p.w)};top:${pct(r[1], p.h)};width:${pct(r[2] - r[0], p.w)};height:${pct(r[3] - r[1], p.h)}`,
        });
        el.addEventListener("mousedown", (e) => e.stopPropagation());
        el.addEventListener("click", () => { loc.enabled[c.id] = !loc.enabled[c.id]; loc.dirty = true; render(); });
        overlay.append(el);
      }
    }
    for (const m of loc.manual) {
      if (!m.allPages && m.page !== pi) continue;
      const r = m.rect;
      const el = h("div", {
        class: "box manual on" + (S.selected === m.id ? " selected" : "") + (m.allPages && m.page !== pi ? " ghost-copy" : ""),
        "data-id": m.id,
        title: "Your box (click for options)",
        style: `left:${pct(r[0], p.w)};top:${pct(r[1], p.h)};width:${pct(r[2] - r[0], p.w)};height:${pct(r[3] - r[1], p.h)}`,
      });
      el.addEventListener("mousedown", (e) => e.stopPropagation());
      el.addEventListener("click", () => { S.selected = S.selected === m.id ? null : m.id; renderPages(); });
      overlay.append(el);
      if (S.selected === m.id && m.page === pi) overlay.append(manualTools(m, p));
    }
    overlay.addEventListener("mousedown", (e) => startDraw(e, overlay, pi, p));
    main.append(
      h("div", { class: "page-wrap" },
        h("div", { class: "page-label" }, `Page ${pi + 1}`),
        h("div", { class: "page", style: `aspect-ratio:${p.w}/${p.h}` },
          h("img", { src: `/api/page?doc=${d.id}&page=${pi}`, loading: pi < 2 ? "eager" : "lazy", alt: `Page ${pi + 1}`, draggable: "false" }),
          overlay))
    );
  });
  main.scrollTop = keepScroll;
}

function manualTools(m, p) {
  const loc = L();
  const r = m.rect;
  const tools = h("div", { class: "tools", style: `left:${pct(r[0], p.w)};top:${pct(r[1], p.h)}` },
    h("label", {}, h("input", { type: "checkbox", checked: m.allPages,
      onchange: (e) => { m.allPages = e.target.checked; loc.dirty = true; render(); } }), "Every page"),
    h("button", { onclick: () => removeManual(m.id) }, "Remove"));
  tools.addEventListener("mousedown", (e) => e.stopPropagation());
  return tools;
}

function removeManual(id) {
  const loc = L();
  loc.manual = loc.manual.filter((m) => m.id !== id);
  S.selected = null;
  loc.dirty = true;
  render();
}

function focusBox(id, page) {
  const el = document.querySelector(`.overlay[data-page="${page}"] .box[data-id="${id}"]`);
  if (!el) return;
  el.scrollIntoView({ behavior: "smooth", block: "center" });
  el.classList.remove("flash");
  void el.offsetWidth;
  el.classList.add("flash");
}

// ---------------------------------------------------------------- drawing boxes

function startDraw(e, overlay, pi, p) {
  if (e.button !== 0) return;
  e.preventDefault();
  const b = overlay.getBoundingClientRect();
  const toPt = (ev) => [
    Math.max(0, Math.min(p.w, ((ev.clientX - b.left) / b.width) * p.w)),
    Math.max(0, Math.min(p.h, ((ev.clientY - b.top) / b.height) * p.h)),
  ];
  const [x0, y0] = toPt(e);
  const ghost = h("div", { class: "drawing" });
  overlay.append(ghost);
  let rect = [x0, y0, x0, y0];
  const move = (ev) => {
    const [x, y] = toPt(ev);
    rect = [Math.min(x0, x), Math.min(y0, y), Math.max(x0, x), Math.max(y0, y)];
    Object.assign(ghost.style, {
      left: pct(rect[0], p.w), top: pct(rect[1], p.h), width: pct(rect[2] - rect[0], p.w), height: pct(rect[3] - rect[1], p.h),
    });
  };
  const up = () => {
    window.removeEventListener("mousemove", move);
    window.removeEventListener("mouseup", up);
    ghost.remove();
    if (rect[2] - rect[0] < 3 || rect[3] - rect[1] < 3) {
      if (S.selected) { S.selected = null; renderPages(); }
      return;
    }
    const loc = L();
    const id = "m" + Date.now();
    loc.manual.push({ id, page: pi, rect, allPages: false });
    loc.dirty = true;
    S.selected = id;
    render();
  };
  window.addEventListener("mousemove", move);
  window.addEventListener("mouseup", up);
}

// ---------------------------------------------------------------- applying

async function applyDoc() {
  const d = doc();
  const loc = L();
  if (!d.supplier.known && loc.remember.enabled && !(loc.remember.name || "").trim()) {
    toast("Give the supplier a name, or untick “Remember this supplier”.");
    return;
  }
  S.busy = true;
  renderSide();
  try {
    const res = await api("/api/apply", {
      doc: d.id,
      enabled: loc.enabled,
      manual: loc.manual.map((m) => ({ page: m.page, rect: m.rect, allPages: m.allPages })),
      remember: loc.remember,
      outName: loc.outName,
    });
    loc.dirty = false;
    loadState(res.state);
    const r = res.doc.report;
    toast(r.ok ? `Saved ${res.doc.outName}` : "Saved, but a check failed. See the result in the sidebar.", 4000);
  } catch (err) {
    toast("Error: " + err.message, 6000);
  } finally {
    S.busy = false;
    render();
    const sc = $("#side .side-scroll");
    if (sc) sc.scrollTop = sc.scrollHeight;
  }
}

// ---------------------------------------------------------------- start

$("#preview").addEventListener("change", (e) => document.body.classList.toggle("preview", e.target.checked));
$("#finish").addEventListener("click", async () => {
  const open = S.data.docs.filter((d) => !d.done && !d.error).length;
  if (open && !confirm(`${open} document${open === 1 ? " has" : "s have"} not been blacked out yet. Finish anyway?`)) return;
  try { await api("/api/quit", {}); } catch (_) { /* server already gone */ }
  document.body.replaceChildren(h("div", { class: "empty" }, h("h1", {}, "Done."), h("p", {}, "You can close this tab.")));
});
document.addEventListener("keydown", (e) => {
  if ((e.key === "Delete" || e.key === "Backspace") && S.selected && !/INPUT|TEXTAREA/.test(document.activeElement.tagName)) {
    removeManual(S.selected);
  }
});

// Tell the server when this tab goes away, so the command (or right-click action) ends.
// A reload reports this too; the server waits a few seconds for the page to return.
window.addEventListener("pagehide", () => {
  if (S.data) navigator.sendBeacon("/api/closed", new Blob([JSON.stringify({ token: S.data.token })], { type: "text/plain" }));
});
setInterval(() => fetch("/api/ping").catch(() => {}), 60000);

api("/api/state").then((state) => { loadState(state); render(); }).catch((err) => {
  document.body.replaceChildren(h("div", { class: "empty" }, "Could not load: " + err.message));
});
