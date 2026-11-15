"use strict";
const $ = (id) => document.getElementById(id);
const escapeHtml = (value) => String(value ?? "").replace(/[&<>\"']/g, (ch) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
}[ch]));
const video = $("preview"), overlay = $("video-overlay");
let stream = null, cameras = [], correctingId = null;

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch { /* keep status text */ }
    throw new Error(msg);
  }
  return res.json();
}

// ---- health -----------------------------------------------------------
async function loadHealth() {
  const el = $("system-status");
  try {
    const h = await api("/api/health");
    const rec = h.recognition || {};
    el.textContent = `System OK · recognition: ${rec.backend || "unknown"}${rec.available ? "" : " (unavailable)"}`;
    el.className = "status-pill " + (rec.available ? "ok" : "warn");
  } catch {
    el.textContent = "Backend offline — is the server running?";
    el.className = "status-pill warn";
  }
}

// ---- cameras ----------------------------------------------------------
async function loadCameras() {
  cameras = await api("/api/cameras");
  const sel = $("gate-select");
  sel.innerHTML = cameras.map(c =>
    `<option value="${escapeHtml(c.id)}">${escapeHtml(c.id)} — ${escapeHtml(c.name)} (${escapeHtml(c.direction)})${c.enabled ? "" : " [disabled]"}</option>`
  ).join("");
  const tbody = $("camera-table").querySelector("tbody");
  tbody.innerHTML = cameras.map(c => `
    <tr>
      <td>${escapeHtml(c.id)}</td><td>${escapeHtml(c.name)}</td>
      <td><span class="badge ${escapeHtml(c.direction)}">${escapeHtml(c.direction)}</span></td>
      <td>${escapeHtml(c.source)}</td><td>${c.enabled ? "Yes" : "No"}</td>
      <td><button type="button" data-toggle="${escapeHtml(c.id)}">${c.enabled ? "Disable" : "Enable"}</button></td>
    </tr>`).join("");
  tbody.querySelectorAll("[data-toggle]").forEach(btn =>
    btn.addEventListener("click", async () => {
      const cam = cameras.find(c => c.id === btn.dataset.toggle);
      await api(`/api/cameras/${cam.id}`, {
        method: "PATCH", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !cam.enabled }),
      });
      loadCameras();
    }));
}

$("camera-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const f = new FormData(e.target);
  await api("/api/cameras", {
    method: "POST", headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      id: f.get("id"), name: f.get("name"), direction: f.get("direction"),
      source: f.get("source") || "default", enabled: true,
    }),
  });
  e.target.reset(); loadCameras();
});

// ---- webcam -----------------------------------------------------------
async function loadDevices() {
  const devices = await navigator.mediaDevices.enumerateDevices();
  const sel = $("camera-select");
  const vids = devices.filter(d => d.kind === "videoinput");
  sel.innerHTML = vids.length
    ? vids.map((d, i) => `<option value="${d.deviceId}">${d.label || "Camera " + (i + 1)}</option>`).join("")
    : `<option value="">Default camera</option>`;
}

$("btn-start").addEventListener("click", async () => {
  const err = $("camera-error"); err.hidden = true;
  try {
    const deviceId = $("camera-select").value;
    stream = await navigator.mediaDevices.getUserMedia({
      video: deviceId ? { deviceId: { exact: deviceId } } : true, audio: false,
    });
    video.srcObject = stream;
    overlay.style.display = "none";
    $("btn-start").disabled = true; $("btn-stop").disabled = false; $("btn-capture").disabled = false;
    loadDevices(); // labels become available after permission
  } catch (e) {
    err.textContent = `Camera error: ${e.name} — ${e.message}. Check browser permission and that the webcam is plugged in.`;
    err.hidden = false;
  }
});

$("btn-stop").addEventListener("click", () => {
  stream?.getTracks().forEach(t => t.stop()); stream = null;
  video.srcObject = null; overlay.style.display = "grid"; overlay.textContent = "Camera stopped";
  $("btn-start").disabled = false; $("btn-stop").disabled = true; $("btn-capture").disabled = true;
});

$("btn-capture").addEventListener("click", async () => {
  const cameraId = $("gate-select").value;
  const canvas = document.createElement("canvas");
  canvas.width = video.videoWidth || 640; canvas.height = video.videoHeight || 480;
  canvas.getContext("2d").drawImage(video, 0, 0);
  const blob = await new Promise(r => canvas.toBlob(r, "image/jpeg", 0.85));
  const form = new FormData();
  form.append("camera_id", cameraId); form.append("image", blob, "frame.jpg");
  try {
    const result = await api("/api/recognize", { method: "POST", body: form });
    showLatest(result);
    loadEvents();
  } catch (e) {
    $("camera-error").textContent = `Recognition failed: ${e.message}`;
    $("camera-error").hidden = false;
  }
});

function showLatest(r) {
  $("latest-empty").hidden = true; $("latest-card").hidden = false;
  const ev = r.event || {};
  $("latest-plate").textContent = r.plate || ev.plate || "—";
  const dir = $("latest-dir");
  dir.textContent = r.direction || ev.direction || "—";
  dir.className = "badge " + (r.direction || ev.direction || "");
  $("latest-conf").textContent = r.confidence != null ? (r.confidence * 100).toFixed(1) + "%" : "—";
  $("latest-cam").textContent = r.camera_id || ev.camera_id || "—";
  $("latest-time").textContent = ev.detected_local || "—";
  $("latest-state").textContent =
    r.reason === "logged" ? "Entry logged ✓" :
    r.reason === "needs_review" ? "Needs review — correct it below" :
    r.reason === "duplicate_suppressed" ? "Duplicate suppressed (already logged)" :
    r.reason === "no_plate_detected" ? "No plate detected" :
    "Invalid read — not logged";
}

// ---- events -----------------------------------------------------------
async function loadEvents() {
  const f = new FormData($("filter-form"));
  const q = new URLSearchParams();
  for (const [k, v] of f.entries()) {
    if (!v) continue;
    if (k === "from_time") q.set("from_iso", new Date(v).toISOString());
    else if (k === "to_time") q.set("to_iso", new Date(v).toISOString());
    else q.set(k, v);
  }
  const events = await api(`/api/events?${q}`);
  $("events-empty").hidden = events.length > 0;
  $("events-table").hidden = events.length === 0;
  $("events-table").querySelector("tbody").innerHTML = events.map(e => `
    <tr>
      <td><strong>${escapeHtml(e.plate)}</strong>${e.corrected ? " (corrected)" : ""}</td>
      <td><span class="badge ${escapeHtml(e.direction)}">${escapeHtml(e.direction)}</span></td>
      <td>${escapeHtml(e.camera_id)} — ${escapeHtml(e.camera_name)}</td>
      <td>${escapeHtml(e.detected_local)}</td>
      <td>${(e.confidence * 100).toFixed(1)}%</td>
      <td>${e.status === "needs_review" ? '<span class="badge review">needs review</span>' : "confirmed"}</td>
      <td><button type="button" data-correct="${e.id}">Correct</button></td>
    </tr>`).join("");
  $("events-table").querySelectorAll("[data-correct]").forEach(btn =>
    btn.addEventListener("click", () => {
      correctingId = btn.dataset.correct;
      $("correct-id").textContent = "#" + correctingId;
      $("correct-error").hidden = true;
      $("correct-dialog").showModal();
      $("correct-plate").focus();
    }));
  $("csv-link").href = `/api/events/export.csv?${q}`;
}

$("filter-form").addEventListener("submit", (e) => { e.preventDefault(); loadEvents(); });

$("correct-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api(`/api/events/${correctingId}/correct`, {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ plate: $("correct-plate").value }),
    });
    $("correct-dialog").close(); loadEvents();
  } catch (err) {
    $("correct-error").textContent = err.message; $("correct-error").hidden = false;
  }
});
$("correct-cancel").addEventListener("click", () => $("correct-dialog").close());

// ---- init -------------------------------------------------------------
loadHealth(); loadCameras(); loadEvents();
if (navigator.mediaDevices?.enumerateDevices) loadDevices();
