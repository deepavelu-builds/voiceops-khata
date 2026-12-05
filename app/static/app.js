// VoiceOps Khata - browser voice client.
// Streams mic audio (16 kHz PCM) to the server and plays Gemini's replies (24 kHz PCM).
// All text is rendered with textContent (never innerHTML) to prevent XSS.

const talkBtn = document.getElementById("talkBtn");
const statusEl = document.getElementById("status");
const transcriptEl = document.getElementById("transcript");

const TOOL_LABELS = {
  lookup_customer: "🔎 Customer",
  check_stock: "📦 Stock",
  prepare_entry: "📝 Draft",
  confirm_entry: "✅ Saved",
  cancel_entry: "❌ Cancelled",
  undo_last_entry: "↩️ Undo?",
  reverse_entry: "↩️ Undone",
};


let ws = null;
let micStream = null;
let micCtx = null;
let playCtx = null;
let nextPlayTime = 0;
let activeSources = [];
let bubbles = { user: null, model: null };
let running = false;
let lastError = "";

function setStatus(text) { statusEl.textContent = text; }

function scrollDown() { transcriptEl.scrollTop = transcriptEl.scrollHeight; }

function addText(role, text) {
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

function addToolEvent(msg) {
  let label = TOOL_LABELS[msg.name] || "⚙️ Tool";
  if (msg.name === "confirm_entry" && msg.status !== "committed") label = "⏳ Not saved";
  const div = document.createElement("div");
  div.className = "bubble tool";
  div.textContent = `${label} · ${String(msg.status)}${msg.summary ? " · " + String(msg.summary) : ""}`;
  transcriptEl.appendChild(div);
  bubbles = { user: null, model: null };
  scrollDown();
}

function playPcm(arrayBuffer) {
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
  source.onended = () => { activeSources = activeSources.filter((s) => s !== source); };
}

function stopPlayback() {
  activeSources.forEach((s) => { try { s.stop(); } catch (e) { /* already stopped */ } });
  activeSources = [];
  nextPlayTime = 0;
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
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(event.data);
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
      setStatus("listening... 🎙️");
      startMic().catch(() => { lastError = "microphone blocked ❌"; stop(); });
      break;
    case "user": addText("user", String(msg.text)); break;
    case "model": addText("model", String(msg.text)); break;
    case "tool": addToolEvent(msg); break;
    case "interrupted": stopPlayback(); bubbles.model = null; break;
    case "turn_complete": bubbles = { user: null, model: null }; break;
    case "error": lastError = String(msg.message); setStatus(lastError); break;
    default: break;
  }
}

function start() {
  running = true;
  lastError = "";
  talkBtn.textContent = "Stop";
  setStatus("connecting...");
  playCtx = new AudioContext({ sampleRate: 24000 });
  const proto = location.protocol === "https:" ? "wss" : "ws";
  ws = new WebSocket(`${proto}://${location.host}/ws/live`);
  ws.binaryType = "arraybuffer";
  ws.onmessage = handleMessage;
  ws.onclose = () => { if (running) stop(); };
}

function stop() {
  running = false;
  talkBtn.textContent = "Start talking";
  if (ws) { ws.onclose = null; ws.close(); ws = null; }
  if (micStream) { micStream.getTracks().forEach((t) => t.stop()); micStream = null; }
  if (micCtx) { micCtx.close(); micCtx = null; }
  stopPlayback();
  if (playCtx) { playCtx.close(); playCtx = null; }
  bubbles = { user: null, model: null };
  setStatus(lastError || "idle");
}

talkBtn.addEventListener("click", () => (running ? stop() : start()));
