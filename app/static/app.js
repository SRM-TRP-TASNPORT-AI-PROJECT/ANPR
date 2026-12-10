/* SRM TRP ANPR console — vanilla JS, no build step, works fully offline. */
"use strict";

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const S = { status: null, sync: null, recent: [], review: 0, cam: null, stats: null, feedSrc: "", settings: null, dirty: false };

async function api(path, opts = {}) {
  const init = { ...opts };
  if (opts.json !== undefined) { init.method = init.method || "POST"; init.headers = { "Content-Type": "application/json" }; init.body = JSON.stringify(opts.json); }
  const res = await fetch(path, init);
  if (!res.ok) {
    let msg = res.statusText;
    try { const j = await res.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch (_) {}
    throw new Error(msg);
  }
  return opts.raw ? res : res.headers.get("content-type")?.includes("json") ? res.json() : res.text();
}

function toast(msg, kind = "") {
  const el = document.createElement("div");
  el.className = "toast " + kind; el.textContent = msg;
  $("#toasts").append(el);
  setTimeout(() => el.remove(), kind === "bad" ? 7000 : 3800);
}
const fail = (e) => toast(e.message || String(e), "bad");

/* ---------- plate component ---------- */
function plateParts(p) {
  let m = /^([A-Z]{2})([0-9]{1,2})([A-Z]{1,3})([0-9]{4})$/.exec(p || "");
  if (m) return m.slice(1);
  m = /^([0-9]{2})(BH)([0-9]{4})([A-Z]{1,2})$/.exec(p || "");
  return m ? m.slice(1) : p ? [p] : [];
}
function plate(p, { size = "md", review = false } = {}) {
  const parts = plateParts(p);
  const body = parts.length ? parts.map((x) => `<span>${esc(x)}</span>`).join("") : "<span>— — —</span>";
  return `<span class="plate ${size} ${review ? "review" : ""} ${parts.length ? "" : "empty"} ${parts.length === 1 ? "flat" : ""}" role="img" aria-label="${parts.length ? "Plate " + esc(p) : "No plate read"}"><span class="ind" aria-hidden="true">IND</span><span class="no">${body}</span></span>`;
}
const dirTag = (d) => `<span class="dir ${d}">${d}</span>`;
const pct = (v) => Math.round((v || 0) * 100) + "%";
function statusTag(e) {
  if (e.status === "needs_review") return '<span class="tag needs_review">Check it</span>';
  return e.corrected ? '<span class="tag fixed">Fixed by you</span>' : '<span class="tag confirmed">Confirmed</span>';
}

/* ---------- shell: theme, clock, pills, routing ---------- */
$("#theme-toggle").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("anpr-theme", next); } catch (_) {}
});
function tickClock() {
  const d = new Date();
  $("#clock").textContent = d.toLocaleDateString([], { day: "2-digit", month: "short" }) + "  " + d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}
tickClock(); setInterval(tickClock, 15000);

function setPill(el, cls, text, title) {
  el.className = "pill " + cls; el.lastElementChild.textContent = text;
  el.firstElementChild.className = cls === "ok" ? "pulse" : ""; if (title) el.title = title;
}
function renderPills() {
  const st = S.status; if (!st) return;
  const live = st.cameras.filter((c) => c.state === "live");
  const fps = live.length ? live[0].fps : 0;
  const e = $("#pill-engine");
  if (st.engine === "running" && live.length) setPill(e, "ok", `Watching · ${fps.toFixed(1)} fps`);
  else if (st.engine === "running") setPill(e, "warn", "Camera not connected");
  else if (st.engine === "paused") setPill(e, "warn", "Paused");
  else if (st.engine === "no_model") setPill(e, "bad", "Detector model needed");
  else if (st.engine === "error") setPill(e, "bad", "Engine error", st.message);
  else setPill(e, "warn", "Not running");
  const s = S.sync || st.sync, p = $("#pill-sync");
  if (!s || !s.enabled) setPill(p, "", "Cloud off");
  else if (!s.configured) setPill(p, "warn", "Cloud: add keys");
  else if (s.state === "syncing") setPill(p, "warn", "Syncing…");
  else if (s.state === "offline") setPill(p, "warn", `Offline · ${s.pending} waiting`, s.last_error);
  else if (s.state === "error") setPill(p, "bad", "Sync error", s.last_error);
  else setPill(p, "ok", s.pending ? `Syncing · ${s.pending} waiting` : "Cloud synced");
}
$("#pill-sync").style.cursor = "pointer";
$("#pill-sync").addEventListener("click", () => { location.hash = "#settings"; setTimeout(() => $("#sec-cloud")?.scrollIntoView(), 80); });

const PAGES = { live: ["Live gate", renderLive], log: ["Vehicle log", renderLog], review: ["Review reads", renderReview], insights: ["Insights", renderInsights], settings: ["Settings", renderSettings] };
function route() {
  const key = (location.hash.slice(1) || "live").split("?")[0];
  const name = PAGES[key] ? key : "live";
  $$(".page").forEach((p) => (p.hidden = p.id !== "page-" + name));
  $$(".rail a").forEach((a) => (a.dataset.page === name ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  $("#page-title").textContent = PAGES[name][0]; document.title = PAGES[name][0] + " — SRM TRP ANPR";
  PAGES[name][1]();
}
window.addEventListener("hashchange", route);

/* ---------- websocket ---------- */
let offlineTimer;
function connect() {
  const ws = new WebSocket((location.protocol === "https:" ? "wss://" : "ws://") + location.host + "/ws");
  ws.onopen = () => { clearTimeout(offlineTimer); $("#offline-banner").hidden = true; };
  ws.onclose = () => { offlineTimer = setTimeout(() => ($("#offline-banner").hidden = false), 2500); setTimeout(connect, 2000); };
  ws.onmessage = (m) => {
    const msg = JSON.parse(m.data);
    if (msg.type === "hello" || msg.type === "status") { S.status = msg.status; if (msg.sync) S.sync = msg.sync; onStatus(); }
    else if (msg.type === "sync") { S.sync = msg.sync; renderPills(); }
    else if (msg.type === "event") onEvent(msg.event);
    else if (msg.type === "event_updated") onEventUpdated(msg.event);
    else if (msg.type === "event_removed") { S.recent = S.recent.filter((e) => e.id !== msg.id); refreshReviewCount(); renderStack(); }
  };
}
function onStatus() {
  renderPills();
  if (!S.cam || !S.status.cameras.find((c) => c.id === S.cam)) S.cam = (S.status.cameras.find((c) => c.state === "live") || S.status.cameras[0] || {}).id || null;
  if (!$("#page-live").hidden) updateFeed();
}
function onEvent(ev) {
  S.recent = [ev, ...S.recent.filter((e) => e.id !== ev.id)].slice(0, 15);
  if (ev.status === "needs_review") { S.review += 1; renderBadge(); }
  if ($("#page-live").dataset.ready) { renderLatest(ev, true); renderStack(); if (ev.status === "confirmed") showLockBanner(ev); loadCounters(); }
  if (!$("#page-review").hidden) renderReview();
  if (!$("#page-log").hidden && L.rows) loadLog(true);
}
function onEventUpdated(ev) {
  S.recent = S.recent.map((e) => (e.id === ev.id ? ev : e)); refreshReviewCount();
  if ($("#page-live").dataset.ready) { renderStack(); }
}
function renderBadge() { const b = $("#review-badge"); b.hidden = S.review <= 0; b.textContent = S.review > 99 ? "99+" : S.review; }
async function refreshReviewCount() { try { const r = await api("/api/review?limit=1"); S.review = r.pending >= 1 ? (await api("/api/review?limit=500")).pending : 0; renderBadge(); } catch (_) {} }

/* ================= LIVE ================= */
function renderLive() {
  const page = $("#page-live");
  if (!page.dataset.ready) {
    page.dataset.ready = "1";
    page.innerHTML = `
      <div class="seg cam-tabs" id="cam-tabs" hidden></div>
      <div class="live">
        <div>
          <div class="feed" id="feed"><img id="feed-img" alt="Live view from the gate camera" hidden>
            <div class="chip" id="feed-chip"></div><div class="idle" id="feed-idle"></div><div class="lock-banner" id="lock-banner" aria-live="polite"></div></div>
          <div class="counters" id="counters"></div>
        </div>
        <aside class="panel"><div class="latest" id="latest"></div><header><h2>Recent reads</h2></header><ul class="stack" id="stack"></ul></aside>
      </div>`;
    $("#feed-img").addEventListener("error", () => { S.feedSrc = ""; setTimeout(updateFeed, 1500); });
    api("/api/events?limit=15").then((rows) => { S.recent = rows; renderLatest(rows[0]); renderStack(); });
    renderLatest(null);
  }
  updateFeed(); loadCounters(); refreshReviewCount();
}
function selectedCam() { return S.status?.cameras.find((c) => c.id === S.cam) || null; }
function updateFeed() {
  const st = S.status; if (!st) return;
  const tabs = $("#cam-tabs"), cams = st.cameras.filter((c) => c.enabled && c.source !== "default" && c.source);
  tabs.hidden = cams.length < 2;
  if (cams.length >= 2) {
    tabs.innerHTML = cams.map((c) => `<button type="button" data-cam="${esc(c.id)}" aria-pressed="${c.id === S.cam}">${esc(c.name)} · ${c.direction}</button>`).join("");
    $$("button", tabs).forEach((b) => (b.onclick = () => { S.cam = b.dataset.cam; S.feedSrc = ""; updateFeed(); }));
  }
  const cam = selectedCam(), img = $("#feed-img"), idle = $("#feed-idle"), chip = $("#feed-chip");
  const showIdle = (html) => { img.hidden = true; img.removeAttribute("src"); S.feedSrc = ""; idle.innerHTML = html; idle.hidden = false; chip.innerHTML = ""; };
  if (st.engine === "no_model" || !cam || cam.source === "default" || !cam.source) return showIdle(setupGuide(st, cam));
  if (st.engine === "paused") return showIdle(`<strong>Detection is paused</strong><span>Vehicles are not being read.</span><div><button class="btn primary" id="resume-btn">Resume detection</button></div>`), ($("#resume-btn").onclick = () => api("/api/engine/resume", { method: "POST" }).catch(fail));
  if (st.engine === "error") return showIdle(`<strong>The engine could not start</strong><span>${esc(st.message)}</span><div><a class="btn" href="#settings">Open settings</a></div>`);
  if (cam.state === "offline") return showIdle(`<strong>Can't reach the camera</strong><span>${esc(cam.error || "Check that the camera is on and on the same Wi-Fi.")}</span><span class="small">Trying again automatically…</span><div><a class="btn" href="#settings">Check camera address</a></div>`);
  if (cam.state !== "live") return showIdle(`<strong>Connecting to ${esc(cam.name)}…</strong>`);
  idle.hidden = true; img.hidden = false;
  const src = `/api/stream/${encodeURIComponent(cam.id)}.mjpg`;
  if (S.feedSrc !== src) { S.feedSrc = src; img.src = src + "?t=" + Date.now(); }
  chip.innerHTML = `<span class="dir-${cam.direction.toLowerCase()}">${esc(cam.name)} · ${cam.direction}</span><span>${cam.fps.toFixed(1)} fps</span>`;
}
function setupGuide(st, cam) {
  const model = st.engine !== "no_model", hasCam = !!(cam && cam.source && cam.source !== "default");
  const step = (done, title, body) => `<div class="step ${done ? "done" : ""}"><span class="tick">${done ? '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="4"><use href="#i-check"/></svg>' : ""}</span><div><strong>${title}</strong><div class="small muted">${body}</div></div></div>`;
  return `<strong>Let's get the gate camera working</strong><div class="setup">
    ${step(model, "Detector model", model ? "Installed." : 'Upload the plate detector (.onnx) once. <a href="#settings" id="go-model">Open model settings</a>')}
    ${step(hasCam, "Camera", hasCam ? "Connected." : `On your phone, open an IP camera app (for example <em>IP Webcam</em>) and tap Start server. Type the address it shows:
      <form class="phone-form" id="phone-form"><input type="text" id="phone-ip" placeholder="192.168.1.25:8080" aria-label="Phone camera address" required><button class="btn primary" type="submit">Connect</button></form>
      <span class="small">Using a USB webcam? Type <kbd>0</kbd> in Settings › Cameras.</span>`)}
  </div>`;
}
document.addEventListener("submit", async (e) => {
  if (e.target.id !== "phone-form") return;
  e.preventDefault();
  let v = $("#phone-ip").value.trim();
  if (!/^(https?|rtsp):\/\//i.test(v)) v = `http://${v}${v.includes(":") ? "" : ":8080"}/video`;
  const id = S.status.cameras[0]?.id || "CAM-01";
  try { await api(`/api/cameras/${id}`, { method: "PATCH", json: { source: v, enabled: true } }); await api("/api/engine/restart", { method: "POST" }); toast("Connecting to your phone camera…"); }
  catch (err) { fail(err); }
});
document.addEventListener("click", (e) => { if (e.target.id === "go-model") setTimeout(() => $("#sec-model")?.scrollIntoView(), 80); });

function renderLatest(ev, stamp = false) {
  const el = $("#latest"); if (!el) return;
  if (!ev) { el.innerHTML = `<div class="empty"><strong>Waiting for a vehicle</strong><span>The plate appears here the moment the app is sure of it.</span></div>`; return; }
  el.classList.remove("stamp"); void el.offsetWidth; if (stamp) el.classList.add("stamp");
  el.innerHTML = `${plate(ev.plate, { size: "xl", review: ev.status === "needs_review" })}
    <div class="meta">${dirTag(ev.direction)}<span>${esc(ev.time_short)}</span><span class="muted">${esc(ev.camera_name || ev.camera_id)}</span></div>
    <div class="meta">${statusTag(ev)}<span class="muted small">${pct(ev.confidence)} sure</span></div>
    ${ev.status === "needs_review" ? '<a class="btn" href="#review">Check this read</a>' : ""}`;
}
function renderStack() {
  const ul = $("#stack"); if (!ul) return;
  if (!S.recent.length) { ul.innerHTML = `<li style="cursor:default"><span class="muted">No vehicles yet today.</span></li>`; return; }
  ul.innerHTML = S.recent.map((e) => `<li data-id="${e.id}">${plate(e.plate, { size: "sm", review: e.status === "needs_review" })}${dirTag(e.direction)}<span class="t">${esc(e.time_short)}<br>${e.status === "needs_review" ? "check it" : pct(e.confidence)}</span></li>`).join("");
  $$("li[data-id]", ul).forEach((li) => (li.onclick = () => openDetail(S.recent.find((e) => e.id == li.dataset.id))));
}
let bannerTimer;
function showLockBanner(ev) {
  const b = $("#lock-banner"); if (!b) return;
  b.innerHTML = `${plate(ev.plate, { size: "md" })}${dirTag(ev.direction)}<strong>Locked</strong><span class="muted">${esc(ev.camera_name)}</span>`;
  b.classList.remove("show"); void b.offsetWidth; b.classList.add("show");
  clearTimeout(bannerTimer); bannerTimer = setTimeout(() => b.classList.remove("show"), 6000);
}
async function loadCounters() {
  try {
    const s = (S.stats = await api("/api/stats?days=1"));
    $("#counters").innerHTML = `<div><span class="big in num">${s.today.in}</span><span class="muted">came in today</span></div>
      <div><span class="big out num">${s.today.out}</span><span class="muted">went out today</span></div>
      <a href="#review"><span class="big num">${s.quality.review_pending}</span><span class="muted">waiting for a look</span></a>`;
  } catch (_) {}
}

/* ================= LOG ================= */
const L = { f: { q: "", dir: "", status: "", from: "", to: "" }, rows: null, offset: 0, more: false };
function renderLog() {
  const page = $("#page-log");
  if (!page.dataset.ready) {
    page.dataset.ready = "1";
    page.innerHTML = `<form class="filters" id="log-filters">
        <label class="field"><span>Plate number</span><input type="search" name="q" placeholder="e.g. TN09" autocomplete="off"></label>
        <div class="field"><span>Direction</span><div class="seg" id="seg-dir"><button type="button" data-v="" aria-pressed="true">All</button><button type="button" data-v="IN" aria-pressed="false">In</button><button type="button" data-v="OUT" aria-pressed="false">Out</button></div></div>
        <label class="field"><span>Status</span><select name="status"><option value="">All</option><option value="confirmed">Confirmed</option><option value="needs_review">Needs a look</option></select></label>
        <label class="field"><span>From</span><input type="date" name="from"></label>
        <label class="field"><span>To</span><input type="date" name="to"></label>
        <div style="margin-left:auto;display:flex;gap:8px"><a class="btn" id="exp-csv" href="#"><svg><use href="#i-download"/></svg>CSV</a><a class="btn" id="exp-xlsx" href="#"><svg><use href="#i-download"/></svg>Excel</a></div>
      </form>
      <div class="panel"><div class="tablewrap"><table><thead><tr><th>Crop</th><th>Plate</th><th>Direction</th><th>Camera</th><th>Time</th><th>Sure</th><th>Status</th></tr></thead><tbody id="log-body"></tbody></table></div>
      <div id="log-empty" class="empty" hidden><strong>No vehicles match</strong><span>Clear a filter, or wait for the next vehicle.</span></div>
      <div class="pad" style="text-align:center" id="log-more-wrap" hidden><button class="btn" id="log-more" type="button">Show more</button></div></div>`;
    const form = $("#log-filters");
    const apply = () => { const d = new FormData(form); L.f.q = d.get("q").trim(); L.f.status = d.get("status"); L.f.from = d.get("from"); L.f.to = d.get("to"); loadLog(true); };
    form.addEventListener("input", debounce(apply, 250));
    form.addEventListener("submit", (e) => e.preventDefault());
    $$("#seg-dir button").forEach((b) => (b.onclick = () => { $$("#seg-dir button").forEach((x) => x.setAttribute("aria-pressed", x === b)); L.f.dir = b.dataset.v; loadLog(true); }));
    $("#log-more").onclick = () => loadLog(false);
  }
  loadLog(true);
}
function logQuery() {
  const p = new URLSearchParams();
  if (L.f.q) p.set("plate", L.f.q.toUpperCase().replace(/[^A-Z0-9]/g, ""));
  if (L.f.dir) p.set("direction", L.f.dir);
  if (L.f.status) p.set("status", L.f.status);
  if (L.f.from) p.set("from_iso", new Date(L.f.from + "T00:00:00").toISOString());
  if (L.f.to) p.set("to_iso", new Date(L.f.to + "T23:59:59").toISOString());
  return p;
}
async function loadLog(reset) {
  if (reset) { L.offset = 0; L.rows = []; }
  const q = logQuery();
  $("#exp-csv").href = "/api/events/export.csv?" + q; $("#exp-xlsx").href = "/api/events/export.xlsx?" + q;
  q.set("limit", 50); q.set("offset", L.offset);
  try {
    const rows = await api("/api/events?" + q);
    L.rows = reset ? rows : L.rows.concat(rows); L.offset = L.rows.length; L.more = rows.length === 50;
  } catch (e) { return fail(e); }
  $("#log-body").innerHTML = L.rows.map((e) => `<tr data-id="${e.id}"><td>${e.crop_url ? `<img class="thumb" loading="lazy" src="${e.crop_url}" alt="">` : '<span class="thumb none">no image</span>'}</td>
    <td>${plate(e.plate, { size: "md", review: e.status === "needs_review" })}</td><td>${dirTag(e.direction)}</td><td>${esc(e.camera_name || e.camera_id)}</td>
    <td class="num">${esc(e.date_short)} ${esc(e.time_short)}</td><td><span class="conf"><span class="track"><i style="width:${pct(e.confidence)}"></i></span>${pct(e.confidence)}</span></td><td>${statusTag(e)}</td></tr>`).join("");
  $$("#log-body tr").forEach((tr) => (tr.onclick = () => openDetail(L.rows.find((e) => e.id == tr.dataset.id))));
  $("#log-empty").hidden = L.rows.length > 0; $("#log-more-wrap").hidden = !L.more;
}
function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

/* detail dialog (shared by Live + Log) */
function openDetail(ev) {
  if (!ev) return;
  const d = $("#detail");
  d.innerHTML = `<div class="dhead"><h2 id="detail-title">Read #${ev.id}</h2><button class="iconbtn" id="d-close" aria-label="Close" type="button">✕</button></div>
    <div class="dbody">
      <div style="display:flex;gap:16px;align-items:center;flex-wrap:wrap">${plate(ev.plate, { size: "lg", review: ev.status === "needs_review" })}${dirTag(ev.direction)}${statusTag(ev)}</div>
      ${ev.crop_url ? `<div class="crop-stage"><img src="${ev.crop_url}" alt="Plate crop"></div>` : ""}
      ${ev.frame_url ? `<details><summary>See the full camera frame</summary><img src="${ev.frame_url}" alt="Full frame" style="width:100%;border-radius:8px;margin-top:8px"></details>` : ""}
      <dl class="kv"><dt>When</dt><dd>${esc(ev.detected_local)}</dd><dt>Camera</dt><dd>${esc(ev.camera_name || ev.camera_id)}</dd><dt>Machine read</dt><dd>${esc(ev.plate_raw || "—")}</dd><dt>Confidence</dt><dd>${pct(ev.confidence)} · seen in ${ev.frames_seen || 1} frame(s)</dd></dl>
      <form id="d-fix" class="fixrow"><label class="field" style="flex:1"><span>Wrong? Type the correct plate</span><input type="text" id="d-plate" value="${esc(ev.plate)}" maxlength="12" autocomplete="off" style="text-transform:uppercase;font:700 1.3rem var(--display);letter-spacing:.1em"></label><button class="btn primary" type="submit" style="align-self:end">Save correction</button></form>
    </div>`;
  d.showModal();
  $("#d-close").onclick = () => d.close();
  $("#d-fix").onsubmit = async (e) => {
    e.preventDefault();
    try { const u = await api(`/api/events/${ev.id}/correct`, { method: "PATCH", json: { plate: $("#d-plate").value } }); toast("Saved " + u.plate, "good"); d.close(); onEventUpdated(u); if (L.rows) loadLog(true); refreshReviewCount(); }
    catch (err) { fail(err); }
  };
}

/* ================= REVIEW ================= */
const R = { items: [], i: 0, dataset: null };
async function renderReview() {
  const page = $("#page-review");
  try { const r = await api("/api/review?limit=200"); R.items = r.items; R.dataset = r.dataset; S.review = r.pending; renderBadge(); } catch (e) { return fail(e); }
  R.i = Math.min(R.i, Math.max(0, R.items.length - 1));
  const it = R.items[R.i];
  const training = `<div class="panel training"><div><h2>Make the app smarter</h2><p class="muted small" style="max-width:46ch">Every read you confirm or fix becomes training data. Export it, retrain in Google Colab, then install the new model in Settings.</p></div>
    <div class="stat"><span class="big num">${R.dataset.verified}</span><span class="muted small">verified reads</span></div><div class="stat"><span class="big num">${R.dataset.new_since_last_export}</span><span class="muted small">new since last export</span></div>
    <div style="margin-left:auto;display:flex;gap:8px;flex-wrap:wrap"><button class="btn" id="how-retrain" type="button">How to retrain</button><button class="btn primary" id="export-ds" type="button" ${R.dataset.verified ? "" : "disabled"}><svg><use href="#i-download"/></svg>Export training data</button></div></div>`;
  if (!it) {
    page.innerHTML = `<div class="panel alldone"><svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="10"/><path d="m7.5 12.5 3 3 6-7"/></svg><h2>Nothing needs a look</h2><p class="muted">Uncertain reads will queue up here with their crops.</p></div>${training}`;
  } else {
    const guess = it.plate || (it.plate_raw || "").toUpperCase().replace(/[^A-Z0-9]/g, "");
    page.innerHTML = `<div class="review"><div class="panel focus">
        <div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap"><h2 style="flex:1">${R.items.length} left to check</h2>${dirTag(it.direction)}<span class="muted">${esc(it.detected_local)} · ${esc(it.camera_name)}</span></div>
        <div class="crop-stage">${it.crop_url ? `<img src="${it.crop_url}" alt="Plate crop to check">` : '<span class="muted">No image saved for this read</span>'}</div>
        <p class="muted small">The app read <strong>${esc(it.plate_raw || "nothing")}</strong> (${pct(it.confidence)} sure). Check it against the picture.</p>
        <div class="fixrow"><input type="text" id="rv-plate" value="${esc(guess)}" maxlength="12" autocomplete="off" spellcheck="false" aria-label="Plate number" data-orig="${esc(guess)}"></div>
        <div class="actions"><button class="btn good" id="rv-ok" type="button">Looks right <kbd>Enter</kbd></button><button class="btn" id="rv-skip" type="button">Skip <kbd>Esc</kbd></button><button class="btn danger" id="rv-no" type="button">Not a plate <kbd>Alt</kbd>+<kbd>X</kbd></button>
          ${it.frame_url ? '<a class="btn quiet" id="rv-frame" href="' + it.frame_url + '" target="_blank" rel="noopener">Full frame</a>' : ""}</div></div>
      <aside class="panel"><header><h2>Queue</h2></header><ul class="queue" id="rv-queue">${R.items.map((x, n) => `<li data-n="${n}" aria-current="${n === R.i}">${x.crop_url ? `<img src="${x.crop_url}" alt="">` : ""}<span class="num">${esc(x.plate || x.plate_raw || "unreadable")}</span><span class="muted small" style="margin-left:auto">${esc(x.time_short)}</span></li>`).join("")}</ul></aside></div>${training}`;
    const input = $("#rv-plate"); input.focus(); input.select();
    input.addEventListener("input", () => input.classList.toggle("edited", input.value.toUpperCase().replace(/[^A-Z0-9]/g, "") !== input.dataset.orig));
    $("#rv-ok").onclick = () => reviewDone(it, "ok"); $("#rv-skip").onclick = () => { R.i = (R.i + 1) % R.items.length; renderReview(); }; $("#rv-no").onclick = () => reviewDone(it, "no");
    $$("#rv-queue li").forEach((li) => (li.onclick = () => { R.i = +li.dataset.n; renderReview(); }));
  }
  $("#export-ds")?.addEventListener("click", exportDataset);
  $("#how-retrain")?.addEventListener("click", showRetrainHelp);
}
async function reviewDone(it, action) {
  const input = $("#rv-plate"); const typed = input.value.toUpperCase().replace(/[^A-Z0-9]/g, "");
  try {
    if (action === "no") { await api(`/api/events/${it.id}/reject`, { method: "POST" }); toast("Marked as not a plate"); }
    else if (typed !== (it.plate || "")) { const u = await api(`/api/events/${it.id}/correct`, { method: "PATCH", json: { plate: typed } }); toast("Saved " + u.plate, "good"); }
    else { const u = await api(`/api/events/${it.id}/confirm`, { method: "POST" }); toast("Confirmed " + u.plate, "good"); }
  } catch (e) { return fail(e); }
  renderReview();
}
document.addEventListener("keydown", (e) => {
  if ($("#page-review").hidden || !$("#rv-plate") || $("#detail").open) return;
  if (e.key === "Enter" && document.activeElement?.id !== "rv-no") { e.preventDefault(); $("#rv-ok").click(); }
  else if (e.key === "Escape") { e.preventDefault(); $("#rv-skip").click(); }
  else if (e.altKey && e.key.toLowerCase() === "x") { e.preventDefault(); $("#rv-no").click(); }
});
async function exportDataset() {
  try {
    const res = await api("/api/dataset/export", { method: "POST", raw: true });
    const blob = await res.blob(), a = document.createElement("a");
    a.href = URL.createObjectURL(blob); a.download = (res.headers.get("content-disposition") || "").split("filename=")[1] || "anpr-training.zip"; a.click();
    toast("Exported: " + (res.headers.get("x-dataset-summary") || "done"), "good"); renderReview();
  } catch (e) { fail(e); }
}
function showRetrainHelp() {
  const d = $("#detail");
  d.innerHTML = `<div class="dhead"><h2 id="detail-title">Retrain in four steps</h2><button class="iconbtn" id="d-close" type="button" aria-label="Close">✕</button></div><div class="dbody"><ol style="margin:0;padding-left:20px;display:grid;gap:10px">
    <li><strong>Export</strong> the training data here (the .zip holds plate crops, full frames and YOLO labels).</li>
    <li><strong>Upload</strong> the <code>detector</code> folder to Roboflow (free tier) to add augmentations, or put the zip in Google Drive.</li>
    <li><strong>Train</strong> with the notebook <code>notebooks/retrain_colab.ipynb</code> on Colab's free GPU. It ends with a new <code>.onnx</code> file.</li>
    <li><strong>Install</strong> the file in Settings › Detector model. No reinstall needed; the old model is kept as a backup.</li></ol></div>`;
  d.showModal(); $("#d-close").onclick = () => d.close();
}

/* ================= INSIGHTS ================= */
async function renderInsights() {
  const page = $("#page-insights");
  let s; try { s = await api("/api/stats?days=7"); } catch (e) { return fail(e); }
  const q = s.quality, hrs = s.hourly.IN.map((v, h) => ({ h, IN: v, OUT: s.hourly.OUT[h] }));
  const peak = s.today.peak_hour == null ? "—" : `${String(s.today.peak_hour).padStart(2, "0")}:00`;
  page.innerHTML = `<div class="tiles"><div class="tile"><span class="big num">${s.today.total}</span><span class="muted">vehicles today</span></div>
      <div class="tile"><span class="big num" style="color:var(--in)">${s.today.in}</span><span class="muted">in</span></div>
      <div class="tile"><span class="big num" style="color:var(--out)">${s.today.out}</span><span class="muted">out</span></div>
      <div class="tile"><span class="big num">${peak}</span><span class="muted">busiest hour</span></div></div>
    <div class="cols"><div class="panel"><header><h2>Vehicles by hour, today</h2><div class="legend"><span><i style="background:var(--in)"></i>In</span><span><i style="background:var(--out)"></i>Out</span></div><button class="btn quiet" data-table="hourly" type="button">Table</button></header><div class="chartbox" id="chart-hourly"></div></div>
      <div class="panel"><header><h2>Last 7 days</h2><div class="legend"><span><i style="background:var(--in)"></i>In</span><span><i style="background:var(--out)"></i>Out</span></div><button class="btn quiet" data-table="daily" type="button">Table</button></header><div class="chartbox" id="chart-daily"></div></div></div>
    <div class="cols" style="margin-top:20px"><div class="panel"><header><h2>Most frequent visitors</h2></header>${s.top_plates.length ? `<ul class="rank">${s.top_plates.map((p) => `<li>${plate(p.plate, { size: "md" })}<span class="num">${p.visits} visits</span></li>`).join("")}</ul>` : '<div class="empty"><span>No visits yet this week.</span></div>'}</div>
      <div class="panel"><header><h2>How accurate is it?</h2></header><div class="pad" style="display:grid;gap:14px">
        <div><span class="big num" style="font-size:2.2rem">${q.auto_rate == null ? "—" : pct(q.auto_rate)}</span> <span class="muted">of reads needed no human help</span></div>
        <dl class="kv"><dt>Fixed by you</dt><dd>${q.corrected} of ${q.confirmed} confirmed${q.correction_rate != null ? " (" + pct(q.correction_rate) + ")" : ""}</dd><dt>Waiting for a look</dt><dd>${q.review_pending}</dd><dt>Verified for training</dt><dd>${s.dataset.verified}</dd></dl>
        <p class="small muted">${q.correction_rate != null && q.correction_rate > 0.1 ? "You are correcting more than 1 in 10 reads. Export training data from Review and retrain." : "Accuracy comes from your own gate, camera and lighting, so these figures are the honest ones."}</p></div></div></div>`;
  drawBars($("#chart-hourly"), hrs.map((x) => ({ label: String(x.h).padStart(2, "0"), tip: `${String(x.h).padStart(2, "0")}:00`, IN: x.IN, OUT: x.OUT })), 3);
  drawBars($("#chart-daily"), s.daily.map((d) => ({ label: new Date(d.date + "T00:00").toLocaleDateString([], { weekday: "short" }), tip: new Date(d.date + "T00:00").toLocaleDateString([], { weekday: "long", day: "numeric", month: "short" }), IN: d.IN, OUT: d.OUT })), 1);
  $$("[data-table]", page).forEach((b) => (b.onclick = () => {
    const box = $("#chart-" + b.dataset.table), rows = b.dataset.table === "hourly" ? hrs.map((x) => [`${String(x.h).padStart(2, "0")}:00`, x.IN, x.OUT]) : s.daily.map((d) => [d.date, d.IN, d.OUT]);
    if (box.dataset.mode === "table") { box.dataset.mode = ""; renderInsights(); return; }
    box.dataset.mode = "table"; b.textContent = "Chart";
    box.innerHTML = `<table><thead><tr><th>${b.dataset.table === "hourly" ? "Hour" : "Day"}</th><th>In</th><th>Out</th></tr></thead><tbody>${rows.map((r) => `<tr style="cursor:default"><td>${r[0]}</td><td class="num">${r[1]}</td><td class="num">${r[2]}</td></tr>`).join("")}</tbody></table>`;
  }));
}
function drawBars(box, data, labelEvery) {
  const W = 560, H = 210, padL = 28, padB = 24, padT = 8, n = data.length, max = Math.max(4, ...data.map((d) => d.IN + d.OUT));
  const niceMax = Math.ceil(max / 4) * 4, bw = (W - padL) / n, bar = Math.max(4, bw - 6), y = (v) => padT + (H - padT - padB) * (1 - v / niceMax);
  let svg = `<svg viewBox="0 0 ${W} ${H}" role="img" aria-label="Bar chart of vehicles, in and out"><g class="bar-axis">`;
  for (let t = 0; t <= 4; t++) { const v = (niceMax / 4) * t; svg += `<line x1="${padL}" x2="${W}" y1="${y(v)}" y2="${y(v)}" stroke="var(--line)" stroke-width="1"/><text x="${padL - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`; }
  data.forEach((d, i) => {
    const x = padL + i * bw + (bw - bar) / 2, hIn = y(0) - y(d.IN), hOut = y(0) - y(d.OUT);
    svg += `<g class="bar" data-i="${i}" tabindex="0"><rect x="${padL + i * bw}" y="${padT}" width="${bw}" height="${H - padT - padB}" fill="transparent"/>`;
    if (d.IN) svg += `<rect x="${x}" y="${y(d.IN)}" width="${bar}" height="${hIn}" rx="3" fill="var(--in)" stroke="var(--panel)" stroke-width="2"/>`;
    if (d.OUT) svg += `<rect x="${x}" y="${y(d.IN + d.OUT)}" width="${bar}" height="${hOut}" rx="3" fill="var(--out)" stroke="var(--panel)" stroke-width="2"/>`;
    if (i % labelEvery === 0) svg += `<text x="${x + bar / 2}" y="${H - 6}" text-anchor="middle">${esc(d.label)}</text>`;
    svg += "</g>";
  });
  box.innerHTML = svg + "</g></svg>";
  const tip = $("#tip");
  $$(".bar", box).forEach((g) => {
    const d = data[+g.dataset.i], show = (ev) => { tip.style.display = "block"; tip.innerHTML = `<strong>${esc(d.tip)}</strong><br>In ${d.IN} · Out ${d.OUT}`; const r = (ev.target.closest(".bar") || g).getBoundingClientRect(); tip.style.left = Math.min(innerWidth - 150, r.left + r.width / 2 - 40) + "px"; tip.style.top = Math.max(8, r.top - 54) + "px"; };
    g.addEventListener("mouseenter", show); g.addEventListener("focus", show);
    g.addEventListener("mouseleave", () => (tip.style.display = "none")); g.addEventListener("blur", () => (tip.style.display = "none"));
  });
}

/* ================= SETTINGS ================= */
const ST = { orig: null, cfg: null, cams: [], camsOrig: [], newCams: [] };
async function renderSettings() {
  let s; try { s = await api("/api/settings"); } catch (e) { return fail(e); }
  S.settings = s; ST.orig = JSON.parse(JSON.stringify(s.config)); ST.cfg = JSON.parse(JSON.stringify(s.config));
  ST.cams = JSON.parse(JSON.stringify(s.cameras)); ST.camsOrig = JSON.parse(JSON.stringify(s.cameras)); ST.newCams = [];
  const c = ST.cfg;
  const range = (path, label, hint, min, max, step, fmt = (v) => v) => `<label class="field"><span>${label}</span><div class="range"><input type="range" data-path="${path}" min="${min}" max="${max}" step="${step}" value="${get(c, path)}"><output>${fmt(get(c, path))}</output></div><small>${hint}</small></label>`;
  $("#page-settings").innerHTML = `<div class="settings"><nav class="subnav" aria-label="Settings sections">${[["cameras", "Cameras"], ["detect", "Accuracy & speed"], ["dupes", "Duplicates"], ["storage", "Storage"], ["cloud", "Cloud sync"], ["model", "Detector model"], ["app", "This app"]].map(([k, t]) => `<a href="#settings" data-go="sec-${k}">${t}</a>`).join("")}</nav>
    <div class="sections">
      <section class="panel" id="sec-cameras"><header><h2>Cameras</h2><button class="btn" id="add-cam" type="button">Add camera</button></header><div class="pad" id="cam-list"></div></section>
      <section class="panel" id="sec-detect"><header><h2>Accuracy and speed</h2><div class="seg" id="presets"><button type="button" data-p="slow" aria-pressed="false">Slow laptop</button><button type="button" data-p="balanced" aria-pressed="false">Balanced</button><button type="button" data-p="accurate" aria-pressed="false">Accurate</button></div></header>
        <div class="pad grid2">${range("engine.det_conf", "Plate finder sensitivity", "Lower finds more plates but may see false ones.", 0.1, 0.9, 0.05)}
        ${range("engine.auto_conf", "Accept automatically above", "Reads this sure are logged with no review.", 0.5, 0.99, 0.01, (v) => Math.round(v * 100) + "%")}
        ${range("engine.review_conf", "Send to review above", "Less sure than this and the read is dropped.", 0.2, 0.9, 0.01, (v) => Math.round(v * 100) + "%")}
        ${range("engine.detect_every", "Check every Nth frame", "Raise to 2 or 3 on a slow laptop.", 1, 6, 1)}
        ${range("engine.max_fps", "Frames per second limit", "Lower uses less CPU.", 2, 20, 1)}
        ${range("engine.threads", "CPU threads", "More threads is faster on a stronger laptop.", 1, 8, 1)}</div></section>
      <section class="panel" id="sec-dupes"><header><h2>Number lock and duplicates</h2></header><div class="pad grid2">
        ${range("engine.lock_frames", "Frames that must agree", "A plate is logged only when this many reads match.", 1, 8, 1)}
        ${range("engine.cooldown_sec", "Ignore the same plate for", "Stops a parked or slow vehicle being logged twice.", 0, 600, 10, (v) => v + " s")}</div></section>
      <section class="panel" id="sec-storage"><header><h2>Storage</h2></header><div class="pad grid2">
        <label class="field"><span>Save full camera frames</span><select data-path="storage.save_frames"><option value="review">Only for reads that need a look</option><option value="none">Never (plate crops only)</option><option value="all">For every read (uses more disk)</option></select><small>Frames let you train a better plate finder.</small></label>
        ${range("storage.retention_days", "Keep records for", "Older records are deleted from this PC (after they reach the cloud, if sync is on).", 7, 730, 1, (v) => v + " days")}</div></section>
      <section class="panel" id="sec-cloud"><header><h2>Cloud sync</h2><span class="pill" id="cloud-pill"><i></i><span></span></span></header><div class="pad" style="display:grid;gap:16px">
        <label class="switch"><input type="checkbox" data-path="cloud.enabled"><span><strong>Copy confirmed reads to the cloud</strong><br><span class="muted small">Uses your free Supabase project. The gate keeps working offline and catches up later.</span></span></label>
        <div class="grid2"><label class="field"><span>Project URL</span><input type="text" data-path="cloud.supabase_url" placeholder="https://abcd1234.supabase.co" autocomplete="off"></label>
        <label class="field"><span>Service key</span><input type="password" data-path="cloud.service_key" placeholder="${c.cloud.has_service_key ? "Saved. Type to replace." : "Paste the service_role key"}" autocomplete="new-password"><small>Stays on this PC. Never use it in the web dashboard.</small></label>
        <label class="field"><span>Gate name</span><input type="text" data-path="cloud.device_name"></label>
        <label class="field"><span>Storage bucket</span><input type="text" data-path="cloud.bucket"></label></div>
        <label class="switch"><input type="checkbox" data-path="cloud.sync_crops"><span>Also upload plate crop images</span></label>
        <div class="actions"><button class="btn" id="cloud-test" type="button">Test connection</button><button class="btn" id="cloud-now" type="button">Sync now</button><span class="small muted" id="cloud-msg" role="status"></span></div></div></section>
      <section class="panel" id="sec-model"><header><h2>Detector model</h2></header><div class="pad" style="display:grid;gap:14px">
        <dl class="kv" id="model-info"></dl>
        <div class="actions"><input type="file" id="model-file" accept=".onnx" aria-label="Choose a .onnx model file"><button class="btn primary" id="model-up" type="button">Install model</button></div>
        <p class="small muted">Trained a better model in Colab? Install the exported .onnx here. The current one is kept as a backup and detection restarts by itself.</p></div></section>
      <section class="panel" id="sec-app"><header><h2>This app</h2></header><div class="pad" style="display:grid;gap:16px">
        <label class="switch"><input type="checkbox" id="autostart" ${s.autostart.enabled ? "checked" : ""} ${s.autostart.supported ? "" : "disabled"}><span><strong>Start with Windows</strong><br><span class="muted small">${s.autostart.supported ? "Runs quietly in the tray after you sign in." : "Available in the installed Windows app."}</span></span></label>
        <dl class="kv"><dt>Version</dt><dd>${esc(s.version)}</dd><dt>Data folder</dt><dd>${esc(s.data_dir)}</dd><dt>Licences</dt><dd><a href="/licenses">Open-source licences and source code</a></dd></dl>
        <div><button class="btn" id="show-log" type="button">Show recent log</button><pre class="log" id="log-pre" hidden></pre></div></div></section>
    </div></div>`;
  fillSettings();
}
function get(o, path) { return path.split(".").reduce((a, k) => (a == null ? a : a[k]), o); }
function set(o, path, v) { const k = path.split("."); const last = k.pop(); k.reduce((a, x) => a[x], o)[last] = v; }
const PRESETS = { slow: { "engine.detect_every": 3, "engine.max_fps": 6, "engine.threads": 2, "engine.ocr_every": 2 }, balanced: { "engine.detect_every": 1, "engine.max_fps": 10, "engine.threads": 2, "engine.ocr_every": 1 }, accurate: { "engine.detect_every": 1, "engine.max_fps": 14, "engine.threads": 4, "engine.ocr_every": 1 } };
function fillSettings() {
  const root = $("#page-settings");
  $$("[data-path]", root).forEach((el) => {
    const path = el.dataset.path, v = get(ST.cfg, path);
    if (el.type === "checkbox") el.checked = !!v; else if (!(el.type === "password")) el.value = v;
    el.addEventListener("input", () => {
      const val = el.type === "checkbox" ? el.checked : el.type === "range" || el.type === "number" ? +el.value : el.value;
      set(ST.cfg, path, val); const out = el.parentElement.querySelector("output"); if (out) out.textContent = fmtOut(path, val);
      markDirty();
    });
    if (el.type === "range") el.parentElement.querySelector("output").textContent = fmtOut(path, v);
  });
  $$(".subnav a", root).forEach((a) => (a.onclick = (e) => { e.preventDefault(); $("#" + a.dataset.go).scrollIntoView({ behavior: "smooth" }); }));
  $$("#presets button").forEach((b) => (b.onclick = () => { Object.entries(PRESETS[b.dataset.p]).forEach(([p, v]) => set(ST.cfg, p, v)); $$("#presets button").forEach((x) => x.setAttribute("aria-pressed", x === b)); $$("[data-path]", root).forEach((el) => { if (PRESETS[b.dataset.p][el.dataset.path] !== undefined) { el.value = PRESETS[b.dataset.p][el.dataset.path]; const o = el.parentElement.querySelector("output"); if (o) o.textContent = fmtOut(el.dataset.path, +el.value); } }); markDirty(); }));
  renderCams(); renderModel(); renderCloudStatus();
  $("#add-cam").onclick = () => { const n = ST.cams.length + 1; ST.cams.push({ id: "CAM-" + String(n).padStart(2, "0"), name: n === 1 ? "Gate Entry" : "Gate Exit", direction: n % 2 ? "IN" : "OUT", source: "", enabled: true, _new: true }); renderCams(); markDirty(); };
  $("#autostart").onchange = async (e) => { try { await api("/api/system/autostart", { json: { enabled: e.target.checked } }); toast(e.target.checked ? "Will start with Windows" : "Won't start with Windows"); } catch (err) { e.target.checked = !e.target.checked; fail(err); } };
  $("#show-log").onclick = async () => { const pre = $("#log-pre"); pre.hidden = false; pre.textContent = (await api("/api/logs/tail?lines=250")) || "The log is empty."; pre.scrollTop = pre.scrollHeight; };
  $("#cloud-test").onclick = async () => {
    const msg = $("#cloud-msg"); msg.textContent = "Testing…";
    try { const r = await api("/api/sync/test", { json: { supabase_url: ST.cfg.cloud.supabase_url, service_key: ST.cfg.cloud.service_key } }); msg.textContent = r.message; msg.style.color = r.ok ? "var(--green)" : "var(--red)"; } catch (e) { fail(e); }
  };
  $("#cloud-now").onclick = async () => { try { S.sync = await api("/api/sync/now", { method: "POST" }); renderCloudStatus(); toast("Sync started"); } catch (e) { fail(e); } };
  $("#model-up").onclick = async () => {
    const f = $("#model-file").files[0]; if (!f) return toast("Choose a .onnx file first", "bad");
    const fd = new FormData(); fd.append("file", f); $("#model-up").disabled = true; $("#model-up").textContent = "Checking model…";
    try { const r = await api("/api/model", { method: "POST", body: fd }); toast("Model installed. Detection is restarting.", "good"); S.settings.model = r.model; renderModel(); }
    catch (e) { fail(e); } finally { $("#model-up").disabled = false; $("#model-up").textContent = "Install model"; }
  };
}
function fmtOut(path, v) { if (/auto_conf|review_conf/.test(path)) return Math.round(v * 100) + "%"; if (/cooldown/.test(path)) return v + " s"; if (/retention/.test(path)) return v + " days"; return v; }
function renderModel() {
  const m = S.settings.model;
  $("#model-info").innerHTML = m.installed ? `<dt>Installed</dt><dd>${esc(m.name)} · ${m.size_mb} MB</dd><dt>Source</dt><dd>${esc(m.source)}</dd><dt>Updated</dt><dd>${esc(new Date(m.modified).toLocaleString())}</dd>` : `<dt>Installed</dt><dd><strong style="color:var(--red)">No model yet.</strong> Install a plate detector to start reading plates.</dd>`;
}
function renderCloudStatus() {
  const el = $("#cloud-pill"); if (!el) return; const s = S.sync || S.status?.sync; if (!s) return;
  const txt = !s.enabled ? "Off" : !s.configured ? "Add URL and key" : `${s.pending} waiting · ${s.synced} uploaded${s.failed ? " · " + s.failed + " failed" : ""}`;
  setPill(el, !s.enabled ? "" : s.state === "error" ? "bad" : s.state === "offline" ? "warn" : "ok", txt, s.last_error);
}
function renderCams() {
  $("#cam-list").innerHTML = ST.cams.length ? ST.cams.map((c, i) => `<div class="camrow" data-i="${i}">
    <label class="field"><span>Name</span><input type="text" data-k="name" value="${esc(c.name)}"></label>
    <label class="field"><span>Camera address</span><input type="text" data-k="source" value="${esc(c.source === "default" ? "" : c.source)}" placeholder="0 for webcam, or http://192.168.1.25:8080/video" spellcheck="false"></label>
    <label class="field"><span>Direction</span><select data-k="direction"><option value="IN" ${c.direction === "IN" ? "selected" : ""}>In</option><option value="OUT" ${c.direction === "OUT" ? "selected" : ""}>Out</option></select></label>
    <div style="display:flex;gap:12px;align-items:center"><label class="switch"><input type="checkbox" data-k="enabled" ${c.enabled ? "checked" : ""}><span>On</span></label></div></div>`).join("") + `<p class="small muted" style="margin-top:8px">Phone camera: install an IP camera app, tap Start server, then type its address, for example <code>http://192.168.1.25:8080/video</code>. A video file path works for testing.</p>` : '<div class="empty"><strong>No cameras</strong><span>Add one to start.</span></div>';
  $$(".camrow").forEach((row) => $$("[data-k]", row).forEach((el) => el.addEventListener("input", () => { const c = ST.cams[+row.dataset.i]; c[el.dataset.k] = el.type === "checkbox" ? el.checked : el.value; markDirty(); })));
}
function markDirty() { S.dirty = true; $("#savebar").classList.add("show"); }
$("#save-discard").onclick = () => { S.dirty = false; $("#savebar").classList.remove("show"); renderSettings(); };
$("#save-apply").onclick = async () => {
  const btn = $("#save-apply"); btn.disabled = true;
  try {
    let camChanged = false;
    for (const c of ST.cams) {
      const o = ST.camsOrig.find((x) => x.id === c.id), body = { name: c.name, direction: c.direction, source: c.source.trim() || "default", enabled: c.enabled };
      if (c._new && !o) { await api("/api/cameras", { json: { id: c.id, ...body } }); camChanged = true; }
      else if (o && (o.name !== c.name || o.direction !== c.direction || o.source !== (c.source || "default") || o.enabled !== c.enabled)) { await api(`/api/cameras/${c.id}`, { method: "PATCH", json: body }); camChanged = true; }
    }
    const patch = {};
    for (const sec of Object.keys(ST.cfg)) for (const k of Object.keys(ST.cfg[sec])) {
      if (k.startsWith("has_")) continue;
      if (JSON.stringify(ST.cfg[sec][k]) !== JSON.stringify(ST.orig[sec][k])) (patch[sec] = patch[sec] || {})[k] = ST.cfg[sec][k];
    }
    if (Object.keys(patch).length) await api("/api/settings", { method: "PUT", json: patch });
    if (camChanged && !patch.engine && !patch.storage) await api("/api/engine/restart", { method: "POST" });
    S.dirty = false; $("#savebar").classList.remove("show"); toast("Saved. Detection is restarting.", "good"); renderSettings();
  } catch (e) { fail(e); } finally { btn.disabled = false; }
};

/* ---------- boot ---------- */
(async function boot() {
  connect();
  try { S.status = await api("/api/status"); S.sync = S.status.sync; onStatus(); } catch (_) {}
  route();
})();
