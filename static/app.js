// TorqueTalk mechanic app: streams mic audio to the server, plays the agent's voice,
// shows the current step and job card, and opens the camera hands-free when the agent asks.
const $ = (id) => document.getElementById(id);
const state = { ws: null, recCtx: null, playCtx: null, player: null, stream: null, micOn: true, hasMic: false, live: false, ready: false, pendingTexts: [], lastRole: null, lastBubble: null, job: null, mode: null, camTimer: null };

function setStatus(text, cls = "") { const s = $("status"); s.textContent = text; s.className = "pill " + cls; }
function b64FromBuf(buf) { let s = ""; const b = new Uint8Array(buf); for (let i = 0; i < b.length; i += 0x8000) s += String.fromCharCode.apply(null, b.subarray(i, i + 0x8000)); return btoa(s); }
function bufFromB64(b64) { const s = atob(b64); const b = new Uint8Array(s.length); for (let i = 0; i < s.length; i++) b[i] = s.charCodeAt(i); return b.buffer; }
function send(obj) { if (state.ws && state.ws.readyState === 1) state.ws.send(JSON.stringify(obj)); }

// Resample Int16 PCM from the context rate to 16 kHz when the browser ignores our requested rate.
function to16k(i16, rate) {
  if (rate === 16000) return i16;
  const ratio = rate / 16000, out = new Int16Array(Math.floor(i16.length / ratio));
  for (let i = 0; i < out.length; i++) out[i] = i16[Math.floor(i * ratio)];
  return out;
}

async function startAudio() {
  state.playCtx = new AudioContext({ sampleRate: 24000 });
  await state.playCtx.audioWorklet.addModule("/static/worklets.js");
  state.player = new AudioWorkletNode(state.playCtx, "pcm-player");
  state.player.port.onmessage = (e) => agentState(e.data === "playing" ? "🔊 TorqueTalk is speaking… (you can interrupt)" : (state.hasMic ? "🎧 Listening…" : "💬 Text mode (no mic)"));
  state.player.connect(state.playCtx.destination);
  state.hasMic = false;
  try {
    state.stream = await navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true, channelCount: 1 } });
    try { state.recCtx = new AudioContext({ sampleRate: 16000 }); } catch { state.recCtx = new AudioContext(); }
    await state.recCtx.audioWorklet.addModule("/static/worklets.js");
    const src = state.recCtx.createMediaStreamSource(state.stream);
    const rec = new AudioWorkletNode(state.recCtx, "pcm-recorder");
    rec.port.onmessage = (e) => {
      if (!state.micOn || !state.live) return;
      const pcm = to16k(new Int16Array(e.data), state.recCtx.sampleRate);
      send({ type: "audio", data: b64FromBuf(pcm.buffer) });
    };
    src.connect(rec);
    state.hasMic = true;
  } catch (e) {
    state.micOn = false;
    addTranscript("agent", "ℹ Mic unavailable (" + e.message + "). You can still type below and hear TorqueTalk.", true);
    state.lastRole = null;
  }
}

function stopAudio() {
  state.stream && state.stream.getTracks().forEach((t) => t.stop());
  state.recCtx && state.recCtx.close();
  state.playCtx && state.playCtx.close();
  state.stream = state.recCtx = state.playCtx = state.player = null;
}

function agentState(text, tools) {
  const el = $("agentState");
  el.textContent = text || "";
}
function toolChip(name) {
  const labels = { set_vehicle: "Vehicle saved", lookup_repair: "Looking up procedure", show_step: "Step on screen", request_photo: "Opening camera", log_finding: "Finding logged", check_parts_stock: "Checking stock", request_senior_approval: "Asking senior", notify_customer: "Customer notified", complete_job: "Job completed" };
  const el = $("agentState");
  const c = document.createElement("span"); c.className = "tool"; c.textContent = "⚙ " + (labels[name] || name);
  el.appendChild(c);
  setTimeout(() => c.remove(), 6000);
}

function addTranscript(role, text, isNotice = false) {
  if (!isNotice && $("tryChips")) $("tryChips").hidden = true;
  const box = $("transcript");
  if (state.lastRole === role && state.lastBubble) {
    state.lastBubble.querySelector(".t").textContent += text;
  } else {
    const d = document.createElement("div"); d.className = "msg " + role;
    d.innerHTML = `<span class="who">${role === "user" ? "Mechanic" : "TorqueTalk"}</span><span class="t"></span>`;
    d.querySelector(".t").textContent = text;
    box.appendChild(d); state.lastBubble = d; state.lastRole = role;
    while (box.children.length > 30) box.firstChild.remove();
  }
  box.scrollTop = box.scrollHeight;
}

function renderStep(s) {
  $("stepCard").classList.add("active");
  if ($("stepHint")) $("stepHint").hidden = true;
  $("stepNo").textContent = s.total ? `Step ${s.n} of ${s.total}` : `Step ${s.n}`;
  $("stepTitle").textContent = s.title;
  $("stepTool").textContent = s.tool || "–";
  $("stepCheck").textContent = s.check || "–";
}

function esc(t) { return String(t ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c])); }

function renderJob(job) {
  state.job = job;
  $("jobId").textContent = "#" + job.id;
  const st = $("jobStatus"); st.textContent = job.status; st.className = "badge " + job.status;
  if (job.vehicle) {
    const v = job.vehicle;
    $("vehicle").classList.add("set");
    $("vehicleText").textContent = [v.make, v.model, v.year, v.fuel, v.transmission].filter(Boolean).join(" · ");
  }
  const sec = (title, inner) => inner ? `<div class="jobsec"><h4>${title}</h4>${inner}</div>` : "";
  const list = (arr, f) => arr && arr.length ? `<ul>${arr.map(f).join("")}</ul>` : "";
  const appr = job.approvals && job.approvals.length ? job.approvals.map((a) => `
    <div class="appr"><span>${esc(a.item)}<br><small class="st-${a.status}">${a.status}${a.by ? " by " + esc(a.by) : ""}</small></span>
    ${a.status === "pending" ? `<button data-appr="${a.id}">Approve</button>` : ""}</div>`).join("") : "";
  $("jobBody").innerHTML =
    sec("Procedure", job.procedure ? esc(job.procedure) : "") +
    sec("Steps done", list(job.steps_done, (s) => `<li>${s.n}. ${esc(s.title)} <small class="log">${s.at}</small></li>`)) +
    sec("Findings", list(job.findings, (f) => `<li class="sev-${f.severity}">${esc(f.text)}</li>`)) +
    sec("Approvals (senior)", appr) +
    sec("Customer updates", list(job.messages, (m) => `<li>${esc(m.text)}</li>`)) +
    sec("Activity log", list(job.log.slice(-8), (l) => `<li class="log">${esc(l)}</li>`));
  document.querySelectorAll("[data-appr]").forEach((b) => b.onclick = () => send({ type: "approve", approval_id: b.dataset.appr, approved: true }));
}

// ---- camera: hands-free capture with countdown ----
async function openCamera(prompt) {
  $("camPrompt").textContent = prompt || "Point the phone at the part";
  $("camera").hidden = false;
  try {
    const cam = await navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment", width: { ideal: 1280 } } });
    $("camVideo").srcObject = cam;
  } catch (e) { $("camPrompt").textContent = "Camera not available: " + e.message; return; }
  let n = 3; $("countdown").textContent = n;
  clearInterval(state.camTimer);
  state.camTimer = setInterval(() => { n -= 1; if (n <= 0) { clearInterval(state.camTimer); capture(); } else $("countdown").textContent = n; }, 1000);
}
function closeCamera() {
  clearInterval(state.camTimer);
  const v = $("camVideo"); v.srcObject && v.srcObject.getTracks().forEach((t) => t.stop()); v.srcObject = null;
  $("camera").hidden = true; $("countdown").textContent = "";
}
function capture() {
  const v = $("camVideo"), c = $("canvas");
  if (!v.videoWidth) { closeCamera(); return; }
  const w = 768, h = Math.round(v.videoHeight * (w / v.videoWidth));
  c.width = w; c.height = h; c.getContext("2d").drawImage(v, 0, 0, w, h);
  const data = c.toDataURL("image/jpeg", 0.8).split(",")[1];
  $("camera").classList.add("flash");
  setTimeout(() => $("camera").classList.remove("flash"), 400);
  send({ type: "image", data });
  addTranscript("user", "📷 Photo sent");
  state.lastRole = null;
  setTimeout(closeCamera, 300);
}

// ---- connection ----
function flushPendingTexts() {
  if (!state.ready || !state.pendingTexts.length) return;
  while (state.pendingTexts.length) {
    const t = state.pendingTexts.shift();
    send({ type: "text", text: t });
    if (state.mode !== "demo") { addTranscript("user", t); state.lastRole = null; }
  }
}

function onMessage(ev) {
  const m = JSON.parse(ev.data);
  switch (m.type) {
    case "hello":
      state.mode = m.mode; renderJob(m.job);
      setStatus(m.mode === "demo" ? "Demo mode (no Gemini key)" : "Connecting…", m.mode === "demo" ? "demo" : "");
      if (m.mode === "demo") { state.ready = true; flushPendingTexts(); }
      break;
    case "status":
      if (m.status === "connected") { setStatus("Live · Gemini", "live"); state.ready = true; flushPendingTexts(); }
      else { setStatus("Reconnecting…"); state.ready = false; }
      break;
    case "audio": state.player && state.player.port.postMessage(bufFromB64(m.data), []); break;
    case "interrupted": state.player && state.player.port.postMessage("clear"); state.lastRole = null; break;
    case "transcript": addTranscript(m.role, m.text); break;
    case "turn_complete": state.lastRole = null; break;
    case "tool": toolChip(m.name); break;
    case "step": renderStep(m.step); break;
    case "jobcard": renderJob(m.job); break;
    case "camera": openCamera(m.prompt); break;
    case "completed": if ($("stepHint")) $("stepHint").hidden = true; $("stepNo").textContent = "Job complete"; $("stepTitle").textContent = m.saved_to_library ? "Saved to the repair library ★" : "Job card closed"; break;
    case "error": setStatus("Error"); addTranscript("agent", "⚠ " + m.message); state.lastRole = null; break;
  }
}

async function start() {
  if (state.ws) return;
  $("startBtn").disabled = true;
  state.micOn = true;
  state.ready = false;
  try { await startAudio(); } catch (e) { addTranscript("agent", "ℹ Audio disabled (" + e.message + "). Continuing in text mode.", true); state.lastRole = null; state.hasMic = false; state.micOn = false; }
  const proto = location.protocol === "https:" ? "wss" : "ws";
  state.ws = new WebSocket(`${proto}://${location.host}/ws`);
  state.ws.onmessage = onMessage;
  state.ws.onopen = () => { state.live = true; agentState(state.hasMic ? "🎧 Listening…" : "💬 Text mode (no mic)"); };
  state.ws.onclose = () => { state.live = false; state.ready = false; state.ws = null; state.pendingTexts = []; setStatus("Offline"); stopAudio(); resetButtons(); };
  $("startBtn").textContent = "■ Stop"; $("startBtn").classList.add("stop"); $("startBtn").disabled = false;
}
function stop() { state.ws && state.ws.close(); }
function resetButtons() {
  $("startBtn").textContent = "▶ Start"; $("startBtn").classList.remove("stop"); $("startBtn").disabled = false;
  agentState("");
}

function submitText() {
  const t = $("typeInput").value.trim();
  if (!t) return;
  $("typeInput").value = "";
  if (state.live && state.ready) {
    send({ type: "text", text: t });
    if (state.mode !== "demo") { addTranscript("user", t); state.lastRole = null; }
  } else {
    state.pendingTexts.push(t);
    if (!state.ws) start();
  }
}

$("startBtn").onclick = () => (state.live ? stop() : start());
$("snapBtn").onclick = () => { clearInterval(state.camTimer); capture(); };
$("camCancel").onclick = closeCamera;
$("typeForm").onsubmit = (e) => {
  e.preventDefault();
  submitText();
};
document.querySelectorAll(".try-chip").forEach((chip) => {
  chip.onclick = () => {
    $("typeInput").value = chip.dataset.prompt || chip.textContent;
    submitText();
  };
});

// ---- welcome / help modal ----
function openIntro() {
  $("introModal").hidden = false;
  $("introStart").focus();
}
function closeIntro() {
  $("introModal").hidden = true;
  try { localStorage.setItem("tt_seen_intro", "1"); } catch {}
}
$("helpBtn").onclick = openIntro;
$("introStart").onclick = closeIntro;
$("introClose").onclick = closeIntro;
$("introModal").onclick = (e) => { if (e.target === $("introModal")) closeIntro(); };
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !$("introModal").hidden) closeIntro();
});
try {
  if (!localStorage.getItem("tt_seen_intro")) openIntro();
} catch {
  openIntro();
}
