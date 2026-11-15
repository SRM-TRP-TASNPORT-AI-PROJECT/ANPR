"use strict";
const $ = (id) => document.getElementById(id);
const escapeHtml = (value) => String(value ?? "").replace(/[&<>\"']/g, (ch) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", "\"": "&quot;", "'": "&#39;",
}[ch]));
const video = $("preview"), overlay = $("video-overlay");
let stream = null, cameras = [], correctingId = null;
let liveScanTimer = null, scanBusy = false;
let selectedTestImage = null, testImageObjectUrl = null;
let selectedVideoFile = null, processedVideoUrl = null;

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  if (!res.ok) {
    let msg = res.statusText;
    try { msg = (await res.json()).detail || msg; } catch { /* keep status text */ }
    throw new Error(msg);
  }
  return res.json();
}

function setSystemStatus(message, kind = "warn") {
  const el = $("system-status");
  el.className = `status-pill ${kind}`;
  el.replaceChildren(Object.assign(document.createElement("span"), { className: "status-dot" }));
  const label = document.createElement("span");
  label.textContent = message;
  el.append(label);
}

// ---- theme and local clock --------------------------------------------
function initializeTheme() {
  const root = document.documentElement;
  let preferred = "dark";
  try { preferred = localStorage.getItem("anpr-theme") || "dark"; } catch { /* private browsing */ }
  root.dataset.theme = preferred === "light" ? "light" : "dark";
  updateThemeButton();
}
function updateThemeButton() {
  const isLight = document.documentElement.dataset.theme === "light";
  $("theme-toggle").setAttribute("aria-label", `Switch to ${isLight ? "dark" : "light"} theme`);
  $("theme-toggle").title = `Switch to ${isLight ? "dark" : "light"} theme`;
}
$("theme-toggle").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "light" ? "dark" : "light";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("anpr-theme", next); } catch { /* theme still works */ }
  updateThemeButton();
});
function updateClock() {
  $("local-clock").textContent = new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata", weekday: "short", day: "2-digit", month: "short",
    hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: true,
  }).format(new Date());
}

// ---- health ------------------------------------------------------------
async function loadHealth() {
  try {
    const h = await api("/api/health");
    const rec = h.recognition || {};
    setSystemStatus(
      `${rec.backend || "recognition"}${rec.available ? " ready" : " unavailable"}${rec.backend === "mock" ? " · demo mode" : ""}`,
      rec.available ? "ok" : "warn",
    );
  } catch {
    setSystemStatus("Backend offline · check service", "warn");
  }
}

// ---- cameras -----------------------------------------------------------
async function loadCameras() {
  try {
    cameras = await api("/api/cameras");
    const sel = $("gate-select");
    const previous = sel.value;
    sel.innerHTML = cameras.map(c =>
      `<option value="${escapeHtml(c.id)}" ${c.enabled ? "" : "disabled"}>${escapeHtml(c.id)} — ${escapeHtml(c.name)} · ${escapeHtml(c.direction)}${c.enabled ? "" : " · DISABLED"}</option>`
    ).join("");
    if (cameras.some(c => c.id === previous && c.enabled)) sel.value = previous;
    const tbody = $("camera-table").querySelector("tbody");
    tbody.innerHTML = cameras.map(c => `
      <tr>
        <td><strong>${escapeHtml(c.name)}</strong><span class="row-subtle">${escapeHtml(c.id)}</span></td>
        <td><span class="badge ${escapeHtml(c.direction)}">${escapeHtml(c.direction)}</span></td>
        <td>${escapeHtml(c.source || "default")}</td>
        <td><span class="status-text ${c.enabled ? "enabled" : ""}">${c.enabled ? "Enabled" : "Disabled"}</span></td>
        <td><button class="text-button" type="button" data-toggle="${escapeHtml(c.id)}">${c.enabled ? "Disable" : "Enable"}</button></td>
      </tr>`).join("");
    $("camera-count").textContent = `${cameras.length} configured`;
    tbody.querySelectorAll("[data-toggle]").forEach(btn =>
      btn.addEventListener("click", async () => {
        const cam = cameras.find(c => c.id === btn.dataset.toggle);
        if (!cam) return;
        btn.disabled = true;
        try {
          await api(`/api/cameras/${encodeURIComponent(cam.id)}`, {
            method: "PATCH", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ enabled: !cam.enabled }),
          });
          await loadCameras();
        } catch (err) {
          setSystemStatus(`Camera update failed · ${err.message}`, "warn");
          btn.disabled = false;
        }
      }));
  } catch (err) {
    setSystemStatus(`Camera list unavailable · ${err.message}`, "warn");
    $("camera-table").querySelector("tbody").innerHTML = `<tr><td colspan="5">Could not load camera configuration.</td></tr>`;
  }
}

$("camera-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const submit = e.submitter;
  if (submit) submit.disabled = true;
  const f = new FormData(e.target);
  try {
    await api("/api/cameras", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        id: f.get("id"), name: f.get("name"), direction: f.get("direction"),
        source: f.get("source") || "default", enabled: true,
      }),
    });
    e.target.reset();
    await loadCameras();
  } catch (err) {
    setSystemStatus(`Could not add camera · ${err.message}`, "warn");
  } finally {
    if (submit) submit.disabled = false;
  }
});

// ---- webcam ------------------------------------------------------------
async function loadDevices() {
  if (!navigator.mediaDevices?.enumerateDevices) {
    $("camera-select").innerHTML = `<option value="">Camera access requires HTTPS or localhost</option>`;
    return;
  }
  const devices = await navigator.mediaDevices.enumerateDevices();
  const vids = devices.filter(d => d.kind === "videoinput");
  const sel = $("camera-select");
  const selected = sel.value;
  sel.innerHTML = vids.length
    ? vids.map((d, i) => `<option value="${escapeHtml(d.deviceId)}">${escapeHtml(d.label || `Camera ${i + 1}`)}</option>`).join("")
    : `<option value="">No webcam detected</option>`;
  if (vids.some(d => d.deviceId === selected)) sel.value = selected;
}

function setCameraLive(live) {
  $("camera-state").className = `connection-label${live ? " online" : ""}`;
  $("camera-state").innerHTML = `<i></i> ${live ? "CAMERA CONNECTED" : "CAMERA OFFLINE"}`;
  $("video-wrap").classList.toggle("is-live", live);
  $("btn-start").disabled = live;
  $("btn-stop").disabled = !live;
  $("btn-capture").disabled = !live;
  $("btn-live-scan").disabled = !live;
  if (!live) stopLiveScan();
}

$("btn-start").addEventListener("click", async () => {
  const err = $("camera-error"); err.hidden = true;
  if (!navigator.mediaDevices?.getUserMedia) {
    err.textContent = "Camera access needs a secure HTTPS page (or localhost) and a supported browser.";
    err.hidden = false;
    return;
  }
  try {
    const deviceId = $("camera-select").value;
    stream = await navigator.mediaDevices.getUserMedia({
      video: deviceId ? { deviceId: { exact: deviceId }, width: { ideal: 1280 }, height: { ideal: 720 } } : { width: { ideal: 1280 }, height: { ideal: 720 } },
      audio: false,
    });
    video.srcObject = stream;
    overlay.style.display = "none";
    setCameraLive(true);
    await loadDevices(); // device names may be available after permission
  } catch (e) {
    stream?.getTracks().forEach(t => t.stop()); stream = null;
    err.textContent = `Camera could not start (${e.name || "error"}). Check browser and operating-system permissions, then select another device if needed.`;
    err.hidden = false;
    setCameraLive(false);
  }
});

$("camera-select").addEventListener("change", async () => {
  if (!stream) return;
  stream.getTracks().forEach(t => t.stop());
  stream = null;
  video.srcObject = null;
  overlay.style.display = "flex";
  overlay.querySelector("strong").textContent = "Switching camera…";
  try {
    stream = await navigator.mediaDevices.getUserMedia({
      video: { deviceId: { exact: $("camera-select").value }, width: { ideal: 1280 }, height: { ideal: 720 } },
      audio: false,
    });
    video.srcObject = stream;
    overlay.style.display = "none";
    setCameraLive(true);
  } catch (e) {
    overlay.querySelector("strong").textContent = "Preview is paused";
    overlay.querySelector("span:last-child").textContent = "Select a camera and start the preview";
    $("camera-error").textContent = `Could not switch camera (${e.name || "error"}).`;
    $("camera-error").hidden = false;
    setCameraLive(false);
  }
});

$("btn-stop").addEventListener("click", () => {
  stopLiveScan();
  stream?.getTracks().forEach(t => t.stop()); stream = null;
  video.srcObject = null;
  overlay.style.display = "flex";
  overlay.querySelector("strong").textContent = "Preview is paused";
  overlay.querySelector("span:last-child").textContent = "Connect a webcam to start a live preview";
  setCameraLive(false);
});

async function captureFrame({ quiet = false } = {}) {
  const cameraId = $("gate-select").value;
  if (!cameraId || !stream || video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) {
    if (!quiet) {
      $("camera-error").textContent = "The selected camera is not ready yet. Wait for the preview, then capture again.";
      $("camera-error").hidden = false;
    }
    return;
  }
  if (scanBusy) return;
  scanBusy = true;
  const button = $("btn-capture"), original = button.innerHTML;
  if (!quiet) {
    button.disabled = true;
    button.innerHTML = "<span class=\"spinner\" aria-hidden=\"true\"></span>Reading frame…";
  }
  try {
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth || 640; canvas.height = video.videoHeight || 480;
    canvas.getContext("2d").drawImage(video, 0, 0);
    const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.88));
    if (!blob) throw new Error("Could not create a JPEG frame from the camera.");
    const form = new FormData();
    form.append("camera_id", cameraId); form.append("image", blob, "capture.jpg");
    const result = await api("/api/recognize", { method: "POST", body: form });
    showLatest(result);
    await loadEvents();
  } catch (e) {
    $("camera-error").textContent = `Recognition request failed: ${e.message}. The event was not reported as logged.`;
    $("camera-error").hidden = false;
    setSystemStatus("Recognition request failed", "warn");
    if (liveScanTimer) stopLiveScan();
  } finally {
    scanBusy = false;
    button.innerHTML = original;
    button.disabled = !stream;
  }
}

$("btn-capture").addEventListener("click", () => captureFrame());

function stopLiveScan() {
  if (liveScanTimer) window.clearInterval(liveScanTimer);
  liveScanTimer = null;
  const button = $("btn-live-scan");
  if (button) {
    button.textContent = "Start live scan";
    button.classList.remove("is-scanning");
    button.setAttribute("aria-pressed", "false");
  }
}

$("btn-live-scan").addEventListener("click", () => {
  if (liveScanTimer) return stopLiveScan();
  if (!stream) return;
  $("camera-error").hidden = true;
  const button = $("btn-live-scan");
  button.textContent = "Stop live scan";
  button.classList.add("is-scanning");
  button.setAttribute("aria-pressed", "true");
  captureFrame({ quiet: true });
  liveScanTimer = window.setInterval(() => captureFrame({ quiet: true }), 1500);
});

$("test-image-input").addEventListener("change", (event) => {
  const file = event.target.files?.[0];
  if (!file) return;
  if ((file.type && !file.type.startsWith("image/")) || file.size > 15 * 1024 * 1024) {
    $("camera-error").textContent = file.size > 15 * 1024 * 1024
      ? "Please choose an image smaller than 15 MB."
      : "Please choose a valid image file.";
    $("camera-error").hidden = false;
    event.target.value = "";
    return;
  }
  if (testImageObjectUrl) URL.revokeObjectURL(testImageObjectUrl);
  selectedTestImage = file;
  testImageObjectUrl = URL.createObjectURL(file);
  $("test-image-thumb").src = testImageObjectUrl;
  $("test-image-filename").textContent = file.name || "Selected image";
  $("test-image-name").textContent = "Photo ready to test";
  $("test-image-preview").hidden = false;
  $("btn-read-image").disabled = false;
  $("camera-error").hidden = true;
});

function clearTestImage() {
  if (testImageObjectUrl) URL.revokeObjectURL(testImageObjectUrl);
  testImageObjectUrl = null;
  selectedTestImage = null;
  $("test-image-input").value = "";
  $("test-image-thumb").removeAttribute("src");
  $("test-image-preview").hidden = true;
  $("test-image-name").textContent = "No photo selected";
  $("btn-read-image").disabled = true;
}

$("btn-clear-image").addEventListener("click", clearTestImage);

$("btn-read-image").addEventListener("click", async () => {
  if (!selectedTestImage) return;
  if (liveScanTimer) stopLiveScan();
  if (scanBusy) {
    $("camera-error").textContent = "A recognition request is still running. Wait for it to finish, then try the photo again.";
    $("camera-error").hidden = false;
    return;
  }
  const cameraId = $("gate-select").value;
  if (!cameraId) {
    $("camera-error").textContent = "Choose a gate camera before reading the photo.";
    $("camera-error").hidden = false;
    return;
  }
  scanBusy = true;
  const button = $("btn-read-image");
  button.disabled = true;
  button.innerHTML = "<span class=\"spinner\" aria-hidden=\"true\"></span>Reading photo…";
  $("camera-error").hidden = true;
  try {
    const form = new FormData();
    form.append("camera_id", cameraId);
    form.append("image", selectedTestImage, selectedTestImage.name || "phone-test-image.jpg");
    const result = await api("/api/recognize", { method: "POST", body: form });
    showLatest(result);
    await loadEvents();
  } catch (e) {
    $("camera-error").textContent = `Photo recognition failed: ${e.message}. The event was not reported as logged.`;
    $("camera-error").hidden = false;
    setSystemStatus("Photo recognition failed", "warn");
  } finally {
    scanBusy = false;
    button.textContent = "Read photo";
    button.disabled = !selectedTestImage;
  }
});

$("test-video-input").addEventListener("change", (event) => {
  const file = event.target.files?.[0];
  if (!file) return;
  const suffix = file.name.toLowerCase().slice(file.name.lastIndexOf("."));
  const allowed = [".mp4", ".mov", ".avi", ".mkv", ".webm"];
  if ((!file.type.startsWith("video/") && !allowed.includes(suffix)) || file.size > 200 * 1024 * 1024) {
    $("camera-error").textContent = file.size > 200 * 1024 * 1024
      ? "Please choose a video smaller than 200 MB."
      : "Choose an MP4, MOV, AVI, MKV, or WebM video.";
    $("camera-error").hidden = false;
    event.target.value = "";
    return;
  }
  selectedVideoFile = file;
  $("test-video-name").textContent = file.name;
  $("btn-process-video").disabled = false;
  $("camera-error").hidden = true;
  $("video-output-wrap").hidden = true;
  $("processed-video").pause();
  $("processed-video").removeAttribute("src");
  $("processed-video").load();
  if (processedVideoUrl) URL.revokeObjectURL(processedVideoUrl);
  processedVideoUrl = null;
});

$("btn-process-video").addEventListener("click", async () => {
  if (!selectedVideoFile) return;
  if (liveScanTimer) stopLiveScan();
  if (scanBusy) {
    $("camera-error").textContent = "A recognition request is still running. Wait for it to finish, then try the video again.";
    $("camera-error").hidden = false;
    return;
  }
  const cameraId = $("gate-select").value;
  if (!cameraId) {
    $("camera-error").textContent = "Choose a gate camera before processing the video.";
    $("camera-error").hidden = false;
    return;
  }
  scanBusy = true;
  const button = $("btn-process-video");
  button.disabled = true;
  button.innerHTML = "<span class=\"spinner\" aria-hidden=\"true\"></span>Processing video…";
  $("camera-error").hidden = true;
  try {
    const form = new FormData();
    form.append("camera_id", cameraId);
    form.append("video", selectedVideoFile, selectedVideoFile.name);
    const response = await fetch("/api/process-video", { method: "POST", body: form });
    if (!response.ok) {
      let message = response.statusText;
      try { message = (await response.json()).detail || message; } catch { /* keep status text */ }
      throw new Error(message);
    }
    const output = await response.blob();
    if (!output.size) throw new Error("The server returned an empty output video.");
    if (processedVideoUrl) URL.revokeObjectURL(processedVideoUrl);
    processedVideoUrl = URL.createObjectURL(output);
    $("processed-video").src = processedVideoUrl;
    $("download-video-output").href = processedVideoUrl;
    $("video-output-wrap").hidden = false;
    $("processed-video").load();
    const frames = response.headers.get("X-ANPR-Frames");
    const backend = response.headers.get("X-ANPR-Backend");
    await loadEvents();
    $("test-video-name").textContent = frames ? `Output ready · ${frames} frames` : "Output video ready";
    if (backend === "mock") {
      $("camera-error").textContent = "DEMO ONLY: this output is watermarked; mock recognition is not real plate detection and may show a sample plate.";
      $("camera-error").hidden = false;
      setSystemStatus("Demo video ready · mock recognition", "warn");
    } else {
      setSystemStatus("Video processing complete", "ok");
    }
  } catch (e) {
    $("camera-error").textContent = `Video processing failed: ${e.message}`;
    $("camera-error").hidden = false;
    setSystemStatus("Video processing failed", "warn");
  } finally {
    scanBusy = false;
    button.textContent = "Process video";
    button.disabled = !selectedVideoFile;
  }
});

function showLatest(r) {
  $("latest-empty").hidden = true; $("latest-card").hidden = false;
  const ev = r.event || {};
  $("latest-plate").textContent = r.plate || ev.plate || r.plate_raw || "—";
  const dir = $("latest-dir");
  dir.textContent = r.direction || ev.direction || "—";
  dir.className = `badge ${r.direction || ev.direction || ""}`;
  $("latest-conf").textContent = r.confidence != null ? `${(r.confidence * 100).toFixed(1)}%` : ev.confidence != null ? `${(ev.confidence * 100).toFixed(1)}%` : "—";
  $("latest-cam").textContent = r.camera_id || ev.camera_id || "—";
  $("latest-time").textContent = ev.detected_local || "Just now";
  const status = $("latest-state");
  const messages = {
    logged: ["Entry logged successfully", "state-success"],
    needs_review: ["Read saved · needs manual review", "state-review"],
    duplicate_suppressed: ["Duplicate suppressed · already recorded", ""],
    no_plate_detected: ["No plate detected · nothing logged", "state-error"],
    invalid_plate_text: ["Unclear plate text · nothing logged", "state-error"],
  };
  const [message, cls] = messages[r.reason] || [r.logged ? "Event logged" : "No event logged", r.logged ? "state-success" : "state-error"];
  status.textContent = message;
  status.className = `event-state ${cls}`;
}

// ---- event filters and history ----------------------------------------
function queryFromFilters() {
  const f = new FormData($("filter-form"));
  const q = new URLSearchParams();
  for (const [k, v] of f.entries()) {
    if (!v) continue;
    if (k === "from_time") q.set("from_iso", new Date(v).toISOString());
    else if (k === "to_time") q.set("to_iso", new Date(v).toISOString());
    else q.set(k, v);
  }
  return q;
}

async function loadEvents() {
  const q = queryFromFilters();
  const table = $("events-table"), empty = $("events-empty"), message = $("events-message");
  try {
    const events = await api(`/api/events?${q}`);
    message.hidden = true;
    empty.hidden = events.length > 0;
    table.hidden = events.length === 0;
    table.querySelector("tbody").innerHTML = events.map(e => `
      <tr>
        <td><strong>${escapeHtml(e.plate)}</strong>${e.corrected ? '<span class="row-subtle">MANUALLY CORRECTED</span>' : ''}${e.status === "needs_review" ? '<span class="row-subtle">OCR: ' + escapeHtml(e.plate_raw) + '</span>' : ''}</td>
        <td><span class="badge ${escapeHtml(e.direction)}">${escapeHtml(e.direction)}</span></td>
        <td>${escapeHtml(e.camera_name)}<span class="row-subtle">${escapeHtml(e.camera_id)}</span></td>
        <td>${escapeHtml(e.detected_local)}</td>
        <td>${e.confidence != null ? `${(e.confidence * 100).toFixed(1)}%` : "—"}</td>
        <td><span class="badge ${e.status === "needs_review" ? "review" : "confirmed"}">${e.status === "needs_review" ? "Review" : "Confirmed"}</span></td>
        <td><button class="text-button" type="button" data-correct="${Number(e.id)}">${e.status === "needs_review" ? "Review / correct" : "Correct"}</button></td>
      </tr>`).join("");
    table.querySelectorAll("[data-correct]").forEach(btn =>
      btn.addEventListener("click", () => {
        const event = events.find(item => String(item.id) === btn.dataset.correct);
        correctingId = btn.dataset.correct;
        $("correct-id").textContent = `#${correctingId}`;
        $("correct-plate").value = event?.plate || "";
        $("correct-error").hidden = true;
        $("correct-dialog").showModal();
        $("correct-plate").focus();
      }));
    $("csv-link").href = `/api/events/export.csv?${q}`;
    $("stat-total").textContent = events.length;
    $("stat-in").textContent = events.filter(e => e.direction === "IN").length;
    $("stat-out").textContent = events.filter(e => e.direction === "OUT").length;
    $("events-count").textContent = `${events.length} event${events.length === 1 ? "" : "s"} shown · maximum 200`;
  } catch (e) {
    table.hidden = true; empty.hidden = true; message.hidden = false;
    message.textContent = `History could not be loaded: ${e.message}`;
    $("events-count").textContent = "History unavailable";
    $("stat-total").textContent = "—"; $("stat-in").textContent = "—"; $("stat-out").textContent = "—";
  }
}
$("filter-form").addEventListener("submit", (e) => { e.preventDefault(); loadEvents(); });
$("refresh-events").addEventListener("click", loadEvents);

$("correct-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const save = e.submitter;
  if (save) save.disabled = true;
  try {
    await api(`/api/events/${encodeURIComponent(correctingId)}/correct`, {
      method: "PATCH", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ plate: $("correct-plate").value }),
    });
    $("correct-dialog").close();
    await loadEvents();
  } catch (err) {
    $("correct-error").textContent = err.message;
    $("correct-error").hidden = false;
  } finally {
    if (save) save.disabled = false;
  }
});
$("correct-cancel").addEventListener("click", () => $("correct-dialog").close());
$("correct-dialog").addEventListener("click", (e) => {
  if (e.target === $("correct-dialog")) $("correct-dialog").close();
});
$("correct-plate").addEventListener("input", (e) => {
  const start = e.target.selectionStart;
  const upper = e.target.value.toUpperCase();
  if (e.target.value !== upper) {
    e.target.value = upper;
    e.target.setSelectionRange(start, start);
  }
});

// ---- init --------------------------------------------------------------
initializeTheme();
updateClock();
setInterval(updateClock, 1000);
loadHealth(); loadCameras(); loadEvents();
if (navigator.mediaDevices?.enumerateDevices) loadDevices();
