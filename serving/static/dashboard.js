// FireGuard live dashboard: the browser captures camera frames, the server runs the model.
// One /predict request in flight at a time, so the frame rate follows the model's speed.
"use strict";

(() => {
  const KEY_STORAGE = "fireguard.apiKey"; // sessionStorage only: never localStorage or the URL
  const MAX_SIDE = 640; // frames are downscaled so the long side is at most this
  const JPEG_QUALITY = 0.8;
  const RETRY_MS = 1000; // pause after a failed request before the next frame
  const LOG_SIZE = 20;
  const FPS_WINDOW_MS = 2000;
  const CLASS_COLORS = { fire: "#ff453a", smoke: "#f5a524" };
  const OTHER_COLOR = "#58a6ff";

  const $ = (id) => document.getElementById(id);
  const el = {
    serverStatus: $("server-status"),
    stage: $("stage"),
    video: $("video"),
    still: $("still"),
    overlay: $("overlay"),
    stageMessage: $("stage-message"),
    toggle: $("toggle"),
    cameraField: $("camera-field"),
    camera: $("camera"),
    upload: $("upload"),
    error: $("error"),
    alert: $("alert"),
    alertTitle: $("alert-title"),
    alertDetail: $("alert-detail"),
    keyForm: $("key-form"),
    apiKey: $("api-key"),
    statMs: $("stat-ms"),
    statFps: $("stat-fps"),
    statModel: $("stat-model"),
    statThreshold: $("stat-threshold"),
    counts: $("counts"),
    log: $("log"),
  };

  const state = {
    stream: null,
    running: false,
    session: 0,
    source: null, // the element the last prediction was made on (video or still image)
    last: null, // last PredictResponse
    alertOn: null,
    doneAt: [], // completion times, for the achieved FPS
    stillUrl: null,
  };

  // ---------- API key ----------
  function readKey() {
    try {
      return sessionStorage.getItem(KEY_STORAGE) || "";
    } catch {
      return "";
    }
  }

  function saveKey(key) {
    try {
      if (key) sessionStorage.setItem(KEY_STORAGE, key);
      else sessionStorage.removeItem(KEY_STORAGE);
    } catch {
      // storage blocked: the key stays in the input field for this page only
    }
  }

  function authHeaders() {
    const key = el.apiKey.value.trim();
    return key ? { "X-API-Key": key } : {};
  }

  // ---------- messages ----------
  function showError(text) {
    el.error.textContent = text;
    el.error.hidden = !text;
  }

  function setServerStatus(text, kind) {
    el.serverStatus.textContent = text;
    el.serverStatus.className = "pill" + (kind ? " " + kind : "");
  }

  async function readyProblems() {
    try {
      const body = await (await fetch("/ready")).json();
      return body.problems || [];
    } catch {
      return ["server unreachable"];
    }
  }

  function httpError(status, message) {
    const error = new Error(message);
    error.status = status;
    return error;
  }

  // An Error (with .status) carrying a user-facing message for a failed API response.
  async function apiError(response) {
    if (response.status === 401) {
      setServerStatus("API key needed", "bad");
      return httpError(401, "Invalid API key: enter the X-API-Key value and press Save.");
    }
    if (response.status === 503) {
      setServerStatus("Model not ready", "bad");
      const problems = await readyProblems();
      return httpError(503, "Model not ready:\n" + problems.map((p) => "• " + p).join("\n"));
    }
    let detail = response.statusText;
    try {
      const body = await response.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      // not JSON: keep the status text
    }
    return httpError(response.status, `Request failed (${response.status}): ${detail}`);
  }

  // fetch, with network failures turned into a readable message.
  async function call(url, options) {
    try {
      return await fetch(url, options);
    } catch {
      setServerStatus("Server unreachable", "bad");
      throw httpError(0, "Cannot reach the FireGuard API.");
    }
  }

  // ---------- server info ----------
  // Registry versions are numbers ("v7"); a local export is "dev".
  const versionLabel = (version) => (/^\d+$/.test(version) ? `v${version}` : version);

  async function loadMetadata() {
    const response = await call("/metadata", { headers: authHeaders() });
    if (!response.ok) throw await apiError(response);
    const meta = await response.json();
    el.statModel.textContent = versionLabel(meta.model_version);
    el.statModel.title = meta.registered_model;
    el.statThreshold.textContent = meta.confidence_threshold.toFixed(2);
    setServerStatus("Model ready", "ok");
  }

  async function refreshServer() {
    showError("");
    try {
      await loadMetadata();
    } catch (error) {
      showError(error.message);
    }
  }

  // ---------- prediction ----------
  async function predict(blob, name) {
    const form = new FormData();
    form.append("file", blob, name);
    const response = await call("/predict", { method: "POST", headers: authHeaders(), body: form });
    if (!response.ok) throw await apiError(response);
    setServerStatus("Model ready", "ok");
    return response.json();
  }

  function scaledSize(width, height) {
    const scale = Math.min(1, MAX_SIDE / Math.max(width, height));
    return [Math.round(width * scale), Math.round(height * scale)];
  }

  const grab = document.createElement("canvas");

  function captureFrame() {
    const video = el.video;
    const [width, height] = scaledSize(video.videoWidth, video.videoHeight);
    grab.width = width;
    grab.height = height;
    grab.getContext("2d").drawImage(video, 0, 0, width, height);
    return new Promise((resolve, reject) =>
      grab.toBlob((blob) => (blob ? resolve(blob) : reject(new Error("could not encode frame"))), "image/jpeg", JPEG_QUALITY)
    );
  }

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  // `session` ends the loop when the camera is stopped or restarted (no second loop in flight).
  async function cameraLoop(session) {
    const live = () => state.running && state.session === session;
    while (live()) {
      if (el.video.readyState < 2 || !el.video.videoWidth) {
        await sleep(100);
        continue;
      }
      try {
        const result = await predict(await captureFrame(), "frame.jpg");
        if (!live()) break; // stopped while the request was in flight
        showError("");
        render(el.video, result);
      } catch (error) {
        showError(error.message);
        if (!live()) break;
        if (error.status === 401) {
          stopCamera();
          break;
        }
        await sleep(RETRY_MS);
      }
    }
  }

  // ---------- drawing ----------
  function colorFor(name) {
    return CLASS_COLORS[name] || OTHER_COLOR;
  }

  // Where an object-fit: contain media element is drawn inside the stage, in CSS pixels.
  function contentRect(media) {
    const boxW = el.stage.clientWidth;
    const boxH = el.stage.clientHeight;
    const natW = media.videoWidth || media.naturalWidth;
    const natH = media.videoHeight || media.naturalHeight;
    const scale = Math.min(boxW / natW, boxH / natH);
    const w = natW * scale;
    const h = natH * scale;
    return { x: (boxW - w) / 2, y: (boxH - h) / 2, w, h };
  }

  function drawBoxes() {
    const canvas = el.overlay;
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(el.stage.clientWidth * dpr);
    canvas.height = Math.round(el.stage.clientHeight * dpr);
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const result = state.last;
    if (!result || !state.source) return;

    const rect = contentRect(state.source);
    const sx = rect.w / result.image_width;
    const sy = rect.h / result.image_height;
    ctx.lineWidth = 3;
    ctx.font = "600 14px system-ui, sans-serif";
    ctx.textBaseline = "top";
    for (const det of result.detections) {
      const [x1, y1, x2, y2] = det.xyxy;
      const x = rect.x + x1 * sx;
      const y = rect.y + y1 * sy;
      const color = colorFor(det.class_name);
      ctx.strokeStyle = color;
      ctx.strokeRect(x, y, (x2 - x1) * sx, (y2 - y1) * sy);

      const label = `${det.class_name} ${det.confidence.toFixed(2)}`;
      const textW = ctx.measureText(label).width + 10;
      const labelY = y >= 20 ? y - 20 : y;
      ctx.fillStyle = color;
      ctx.fillRect(x - 1.5, labelY, textW, 20);
      ctx.fillStyle = "#0e1116";
      ctx.fillText(label, x + 4, labelY + 3);
    }
  }

  function render(source, result) {
    state.source = source;
    state.last = result;
    drawBoxes();
    updateStats(result);
    updateAlert(result);
  }

  // ---------- side panel ----------
  function updateStats(result) {
    el.statMs.textContent = `${result.inference_ms.toFixed(0)} ms`;
    el.statThreshold.textContent = result.threshold.toFixed(2);
    el.statModel.textContent = versionLabel(result.model_version); // the model version that answered

    const now = performance.now();
    state.doneAt.push(now);
    while (state.doneAt.length && now - state.doneAt[0] > FPS_WINDOW_MS) state.doneAt.shift();
    if (state.running && state.doneAt.length > 1) {
      const span = (now - state.doneAt[0]) / 1000;
      el.statFps.textContent = `${((state.doneAt.length - 1) / span).toFixed(1)} FPS`;
    }

    const counts = new Map();
    for (const det of result.detections) counts.set(det.class_name, (counts.get(det.class_name) || 0) + 1);
    el.counts.replaceChildren(
      ...(counts.size ? [...counts] : [["none", 0]]).map(([name, count]) => {
        const item = document.createElement("li");
        if (count) {
          const swatch = document.createElement("span");
          swatch.className = "swatch";
          swatch.style.background = colorFor(name);
          item.append(swatch, `${name}: ${count}`);
        } else {
          item.textContent = "No detections";
        }
        return item;
      })
    );
  }

  function summary(result) {
    const best = new Map();
    for (const det of result.detections) {
      if (det.confidence >= result.threshold) best.set(det.class_name, Math.max(best.get(det.class_name) || 0, det.confidence));
    }
    return [...best].map(([name, conf]) => `${name} ${conf.toFixed(2)}`).join(", ");
  }

  function updateAlert(result) {
    const on = Boolean(result.alert);
    const detail = on ? summary(result) : "No fire or smoke above the threshold";
    if (on !== state.alertOn) {
      el.alert.className = "alert " + (on ? "active" : "clear");
      el.alertTitle.textContent = on ? "ALERT: FIRE / SMOKE" : "ALL CLEAR";
      if (on) addLog(detail);
      state.alertOn = on;
    }
    if (el.alertDetail.textContent !== detail) el.alertDetail.textContent = detail;
  }

  function addLog(text) {
    el.log.querySelector(".empty")?.remove();
    const item = document.createElement("li");
    const time = document.createElement("time");
    const now = new Date();
    time.dateTime = now.toISOString();
    time.textContent = now.toLocaleTimeString();
    item.append(time, text);
    el.log.prepend(item);
    while (el.log.children.length > LOG_SIZE) el.log.lastElementChild.remove();
  }

  function resetAlert() {
    state.alertOn = null;
    el.alert.className = "alert idle";
    el.alertTitle.textContent = "IDLE";
    el.alertDetail.textContent = "Not analysing";
    el.statFps.textContent = "–";
  }

  // ---------- camera ----------
  async function listCameras() {
    const devices = (await navigator.mediaDevices.enumerateDevices()).filter((d) => d.kind === "videoinput");
    const current = state.stream?.getVideoTracks()[0]?.getSettings().deviceId;
    el.camera.replaceChildren(
      ...devices.map((device, index) => {
        const option = new Option(device.label || `Camera ${index + 1}`, device.deviceId);
        option.selected = device.deviceId === current;
        return option;
      })
    );
    el.cameraField.hidden = devices.length < 2;
  }

  async function startCamera() {
    showError("");
    if (!window.isSecureContext || !navigator.mediaDevices?.getUserMedia) {
      showError(
        "The camera needs a secure context: open this page on http://localhost (or *.localhost) or over HTTPS. " +
          "You can still upload an image."
      );
      return;
    }
    const deviceId = el.camera.value;
    try {
      state.stream = await navigator.mediaDevices.getUserMedia({
        video: deviceId ? { deviceId: { exact: deviceId } } : true,
        audio: false,
      });
    } catch (error) {
      const reason = error.name === "NotAllowedError" ? "permission denied" : error.name === "NotFoundError" ? "no camera found" : error.message;
      showError(`Could not open the camera: ${reason}.`);
      return;
    }
    clearStill();
    el.video.srcObject = state.stream;
    el.video.hidden = false;
    el.stageMessage.hidden = true;
    state.running = true;
    state.doneAt = [];
    state.last = null;
    el.toggle.textContent = "Stop camera";
    el.toggle.classList.add("running");
    el.toggle.setAttribute("aria-pressed", "true");
    listCameras().catch(() => {});
    cameraLoop(++state.session);
  }

  function stopCamera() {
    state.running = false;
    state.stream?.getTracks().forEach((track) => track.stop());
    state.stream = null;
    el.video.srcObject = null;
    el.toggle.textContent = "Start camera";
    el.toggle.classList.remove("running");
    el.toggle.setAttribute("aria-pressed", "false");
    if (state.source === el.video) {
      state.last = null;
      drawBoxes();
      el.stageMessage.hidden = false;
      resetAlert();
    }
  }

  // ---------- upload fallback ----------
  function clearStill() {
    if (state.stillUrl) URL.revokeObjectURL(state.stillUrl);
    state.stillUrl = null;
    el.still.hidden = true;
    el.still.removeAttribute("src");
  }

  async function predictFile(file) {
    if (state.running) stopCamera();
    showError("");
    clearStill();
    state.stillUrl = URL.createObjectURL(file);
    el.still.src = state.stillUrl;
    el.still.hidden = false;
    el.video.hidden = true;
    el.stageMessage.hidden = true;
    state.last = null;
    drawBoxes();
    try {
      await el.still.decode();
      render(el.still, await predict(file, file.name));
    } catch (error) {
      showError(error.message || "Could not read the image.");
    }
  }

  // ---------- wiring ----------
  el.apiKey.value = readKey();
  el.keyForm.addEventListener("submit", (event) => {
    event.preventDefault();
    saveKey(el.apiKey.value.trim());
    refreshServer();
  });
  el.toggle.addEventListener("click", () => (state.running ? stopCamera() : startCamera()));
  el.toggle.setAttribute("aria-pressed", "false");
  el.camera.addEventListener("change", () => {
    if (state.running) {
      stopCamera();
      startCamera();
    }
  });
  el.upload.addEventListener("change", () => {
    const file = el.upload.files[0];
    if (file) predictFile(file);
    el.upload.value = ""; // the same file can be chosen again
  });
  new ResizeObserver(drawBoxes).observe(el.stage);
  navigator.mediaDevices?.addEventListener?.("devicechange", () => listCameras().catch(() => {}));

  refreshServer();
})();
