// VoiceOps Khata - browser voice client.
// Streams mic audio (16 kHz PCM) to the server and plays Gemini's replies (24 kHz PCM).
// Measures reply time = owner stops speaking -> first audio from Gemini.
// All text is rendered with textContent / createElement (never innerHTML) to prevent XSS.

const talkBtn = document.getElementById("talkBtn");
const statusEl = document.getElementById("status");
const latencyEl = document.getElementById("latency");
const latencyValue = document.getElementById("latencyValue");
const transcriptEl = document.getElementById("transcript");
const emptyHint = document.getElementById("emptyHint");
const connPill = document.getElementById("connPill");
const connText = document.getElementById("connText");
const statSaved = document.getElementById("statSaved");
const statPending = document.getElementById("statPending");
const statCorrections = document.getElementById("statCorrections");
const statReply = document.getElementById("statReply");

const IDLE_TEXT = "Tap the mic and speak in Tamil, Hindi or English";
const VOICE_RMS = 0.02; // mic loudness that counts as speech

let ws = null;
let micStream = null;
let micCtx = null;
let playCtx = null;
let nextPlayTime = 0;
let activeSources = [];
let bubbles = { user: null, model: null };
let running = false;
let lastError = "";
let lastVoiceAt = 0;
let awaitingReply = false;
const replyTimes = [];
const stats = { saved: 0, pending: 0, corrections: 0 };

function setStatus(text) { statusEl.textContent = text; }

function setMicState(state) {
  talkBtn.classList.remove("listening", "speaking", "connecting");
  if (state) talkBtn.classList.add(state);
  talkBtn.setAttribute("aria-label", running ? "Stop" : "Start talking");
}

function setConnected(on) {
  connPill.className = on ? "pill pill-on" : "pill pill-off";
  connText.textContent = on ? "Gemini Live · connected" : "Gemini Live · offline";
}

function scrollDown() { transcriptEl.scrollTop = transcriptEl.scrollHeight; }
function clearHint() { if (emptyHint && emptyHint.isConnected) emptyHint.remove(); }
function avg(list) { return list.reduce((a, b) => a + b, 0) / list.length; }
function fmtMs(ms) { return ms < 1000 ? `${Math.round(ms)} ms` : `${(ms / 1000).toFixed(2)} s`; }
function shortSummary(s) {
  const text = String(s || "");
  const cut = text.indexOf(". Total");
  return cut > 0 ? text.slice(0, cut) : text;
}

function addText(role, text) {
  clearHint();
  if (role === "model") bubbles.user = null;
  if (!bubbles[role]) {
    const div = document.createElement("div");
    div.className = `bubble ${role}`;
    const label = document.createElement("span");
    label.className = "label";
    label.textContent = role === "user" ? "You" : "Khata Saathi";
    const body = document.createElement("span");
    div.append(label, body);
    transcriptEl.appendChild(div);
    bubbles[role] = body;
  }
  bubbles[role].textContent += text;
  scrollDown();
}

function chipFor(msg) {
  const s = msg.status;
  const sum = shortSummary(msg.summary);
  switch (msg.name) {
    case "prepare_entry":
      if (s === "ok") return ["", `📝 Draft · ${sum}`];
      if (s === "pending_owner_approval") return ["warn", "⚠ Over credit limit · sent for owner approval"];
      return ["warn", "❓ Need more details"];
    case "confirm_entry":
      if (s === "committed") return ["ok", `✓ Saved · ${sum}`];
      if (s === "needs_clear_yes") return ["warn", "⏸ Waiting for a clear yes · not saved"];
      if (s === "pending_owner_approval") return ["warn", "⏳ Waiting for owner approval · not saved"];
      return ["bad", "✕ Not saved"];
    case "cancel_entry": return ["", "↺ Correction · old draft discarded"];
    case "undo_last_entry":
      return ["", s === "ok" ? `↩ Undo requested · ${shortSummary(sum.replace("Last saved entry: ", ""))}` : "↩ Nothing to undo"];
    case "reverse_entry":
      return s === "reversed" ? ["ok", "↩ Entry reversed · stock & balance restored"] : ["warn", "↩ Not reversed"];
    case "lookup_customer": return ["", "🔎 Checked customer"];
    case "check_stock": return ["", "📦 Checked stock"];
    default: return ["", `⚙ ${String(msg.name)}`];
  }
}

function addChip(kind, text, ms) {
  clearHint();
  const div = document.createElement("div");
  div.className = kind ? `chip ${kind}` : "chip";
  div.textContent = text;
  if (typeof ms === "number") {
    const span = document.createElement("span");
    span.className = "ms";
    span.textContent = `${ms} ms`;
    div.appendChild(span);
  }
  transcriptEl.appendChild(div);
  bubbles = { user: null, model: null };
  scrollDown();
}

function renderStats() {
  statSaved.textContent = stats.saved;
  statPending.textContent = stats.pending;
  statCorrections.textContent = stats.corrections;
  statReply.textContent = replyTimes.length ? fmtMs(avg(replyTimes)) : "–";
}

function handleTool(msg) {
  const [kind, text] = chipFor(msg);
  addChip(kind, text, Number.isFinite(msg.ms) ? msg.ms : undefined);
  if (msg.name === "confirm_entry" && msg.status === "committed") {
    stats.saved++;
    if (/^(Udhaar|Payment)/.test(String(msg.summary))) addChip("ok", "💬 WhatsApp receipt sent");
  }
  if (msg.name === "prepare_entry" && msg.status === "pending_owner_approval") stats.pending++;
  if (msg.name === "cancel_entry" && msg.status === "cancelled") stats.corrections++;
  renderStats();
}

function recordReply() {
  if (!awaitingReply || !lastVoiceAt) return;
  awaitingReply = false;
  const ms = performance.now() - lastVoiceAt;
  if (ms < 100 || ms > 30000) return;
  replyTimes.push(ms);
  if (replyTimes.length > 50) replyTimes.shift();
  latencyValue.textContent = fmtMs(ms);
  latencyEl.hidden = false;
  renderStats();
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify({ type: "metric", reply_ms: Math.round(ms) }));
  }
}

function playPcm(arrayBuffer) {
  recordReply();
  if (!playCtx) return;
  const usable = arrayBuffer.byteLength - (arrayBuffer.byteLength % 2);
  const int16 = new Int16Array(arrayBuffer, 0, usable / 2);
  const float32 = new Float32Array(int16.length);
  for (let i = 0; i < int16.length; i++) float32[i] = int16[i] / 32768;
  const buffer = playCtx.createBuffer(1, float32.length, 24000);
  buffer.copyToChannel(float32, 0);
  const source = playCtx.createBufferSource();
  source.buffer = buffer;
  source.connect(playCtx.destination);
  const now = playCtx.currentTime;
  if (nextPlayTime < now + 0.05) nextPlayTime = now + 0.05; // small jitter buffer
  source.start(nextPlayTime);
  nextPlayTime += buffer.duration;
  activeSources.push(source);
  setMicState("speaking");
  source.onended = () => {
    activeSources = activeSources.filter((s) => s !== source);
    if (!activeSources.length && running) setMicState("listening");
  };
}

function stopPlayback() {
  activeSources.forEach((s) => { try { s.stop(); } catch (e) { /* already stopped */ } });
  activeSources = [];
  nextPlayTime = 0;
  if (running) setMicState("listening");
}

async function startMic() {
  micStream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  micCtx = new AudioContext({ sampleRate: 16000 });
  await micCtx.audioWorklet.addModule("/static/mic-processor.js");
  const source = micCtx.createMediaStreamSource(micStream);
  const worklet = new AudioWorkletNode(micCtx, "mic-processor");
  worklet.port.onmessage = (event) => {
    const { audio, rms } = event.data;
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(audio);
    // Track when the owner last spoke (ignore while Khata Saathi is talking, to skip echo).
    if (rms > VOICE_RMS && !activeSources.length) {
      lastVoiceAt = performance.now();
      awaitingReply = true;
    }
  };
  source.connect(worklet);
  worklet.connect(micCtx.destination); // keeps the worklet running; it outputs silence
}

function handleMessage(event) {
  if (event.data instanceof ArrayBuffer) { playPcm(event.data); return; }
  let msg;
  try { msg = JSON.parse(event.data); } catch (e) { return; }
  switch (msg.type) {
    case "ready":
      setConnected(true);
      setMicState("listening");
      setStatus("Listening… speak in Tamil, Hindi or English");
      startMic().catch(() => { lastError = "Microphone blocked. Allow it in the browser and try again."; stop(); });
      break;
    case "user": addText("user", String(msg.text)); break;
    case "model": addText("model", String(msg.text)); break;
    case "tool": handleTool(msg); break;
    case "interrupted": stopPlayback(); bubbles.model = null; break;
    case "turn_complete": bubbles = { user: null, model: null }; break;
    case "error": lastError = String(msg.message); setStatus(lastError); break;
    default: break;
  }
}

function start() {
  running = true;
  lastError = "";
  setMicState("connecting");
  setStatus("Connecting to Gemini Live…");
  playCtx = new AudioContext({ sampleRate: 24000 });
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/live`);
  ws.binaryType = "arraybuffer";
  ws.onmessage = handleMessage;
  ws.onclose = () => {
    if (running) stop();
    fetch("/api/counter/session", { cache: "no-store", credentials: "same-origin" })
      .then((r) => { if (r.status === 401) window.location.replace("/login"); })
      .catch(() => {});
  };
}

function stop() {
  running = false;
  if (ws) { ws.onclose = null; ws.close(); ws = null; }
  if (micStream) { micStream.getTracks().forEach((t) => t.stop()); micStream = null; }
  if (micCtx) { micCtx.close(); micCtx = null; }
  stopPlayback();
  if (playCtx) { playCtx.close(); playCtx = null; }
  bubbles = { user: null, model: null };
  awaitingReply = false;
  setMicState(null);
  setConnected(false);
  setStatus(lastError || IDLE_TEXT);
}

talkBtn.addEventListener("click", () => (running ? stop() : start()));
