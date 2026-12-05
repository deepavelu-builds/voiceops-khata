// Owner dashboard: PIN login, KPIs, approval queue, live activity and simulated WhatsApp receipts.
// All data is rendered with textContent / createElement (never innerHTML).
const $ = (id) => document.getElementById(id);
const loginView = $("loginView");
const appView = $("appView");
const loginForm = $("loginForm");
const pinInput = $("pin");
const loginError = $("loginError");
const logoutBtn = $("logoutBtn");
const livePill = $("livePill");
const liveText = $("liveText");
let pollTimer = null;

const STATUS = {
  committed: ["Saved", "ok"],
  pending_approval: ["Waiting approval", "warn"],
  draft: ["Draft", ""],
  cancelled: ["Corrected", ""],
  rejected: ["Rejected", "bad"],
  reversed: ["Undone", ""],
};

function getCookie(name) {
  const match = document.cookie.split("; ").find((c) => c.startsWith(name + "="));
  return match ? decodeURIComponent(match.split("=").slice(1).join("=")) : "";
}

async function api(path, method = "GET", body = null) {
  const headers = { "Content-Type": "application/json" };
  if (method !== "GET") headers["X-CSRF-Token"] = getCookie("__Host-owner_csrf");
  const res = await fetch(path, {
    method, headers, credentials: "same-origin", body: body ? JSON.stringify(body) : null,
  });
  if (res.status === 401 && path !== "/api/owner/login") { showLogin(); throw new Error("Login required"); }
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(typeof data.detail === "string" ? data.detail : "Request failed");
  return data;
}

function el(tag, className, text) {
  const e = document.createElement(tag);
  if (className) e.className = className;
  if (text !== undefined && text !== null) e.textContent = String(text);
  return e;
}

const rupees = (n) => `₹${Number(n || 0).toLocaleString("en-IN")}`;
const timeOf = (iso) => (iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "");
const fmtMs = (ms) => (ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(2)} s`);

// "Udhaar for Ramesh: 2 kg Rice = Rs 120. Total Rs 120. ..." -> "2 kg Rice"
function itemsOf(summary) {
  const s = String(summary || "");
  const afterColon = s.includes(": ") ? s.split(": ").slice(1).join(": ") : s;
  return afterColon.split(". Total")[0].replace(/ = Rs \d+/g, "");
}

function renderKpis(k) {
  $("kpiUdhaar").textContent = rupees(k.udhaar_today);
  $("kpiEntries").textContent = `${k.entries_today || 0} entries saved`;
  $("kpiReceipts").textContent = k.receipts_today || 0;
  $("kpiPending").textContent = k.pending || 0;
  $("kpiPendingCard").classList.toggle("alert", (k.pending || 0) > 0);
  if (k.avg_reply_ms) {
    $("kpiReply").textContent = fmtMs(k.avg_reply_ms);
    $("kpiReplyTag").hidden = k.avg_reply_ms >= 1000;
    $("kpiReplySub").textContent = `average of last ${k.reply_samples} replies`;
  } else {
    $("kpiReply").textContent = "–";
    $("kpiReplyTag").hidden = true;
    $("kpiReplySub").textContent = "no replies measured yet";
  }
}

function renderPending(items) {
  const list = $("pendingList");
  list.replaceChildren();
  if (!items.length) { list.appendChild(el("p", "empty", "Nothing waiting. All clear ✅")); return; }
  for (const item of items) {
    const card = el("div", "pending");
    card.appendChild(el("p", "pending-title", `${item.customer_name || "Customer"} · ${itemsOf(item.summary)} · ${rupees(item.total)}`));
    const balance = String(item.summary || "").split("Balance due after: ")[1] || "";
    card.appendChild(el("p", "pending-sub",
      `Balance after ${balance.replace(/Rs /g, "₹").replace(/\.$/, "")} · requested ${timeOf(item.created_at)}`));
    const actions = el("div", "actions");
    const approve = el("button", "btn btn-primary", "Approve");
    const reject = el("button", "btn btn-danger", "Reject");
    approve.type = "button";
    reject.type = "button";
    approve.addEventListener("click", () => decide(item.id, "approve", card));
    reject.addEventListener("click", () => decide(item.id, "reject", card));
    actions.append(approve, reject);
    card.appendChild(actions);
    list.appendChild(card);
  }
}

function renderActivity(items) {
  const list = $("activityList");
  list.replaceChildren();
  if (!items.length) { list.appendChild(el("li", "empty", "No activity yet.")); return; }
  for (const a of items) {
    const [label, kind] = STATUS[a.status] || [String(a.status || ""), ""];
    const li = el("li");
    li.appendChild(el("span", "t-time", timeOf(a.time)));
    li.appendChild(el("span", kind ? `t-dot ${kind}` : "t-dot"));
    const text = el("span", "t-text");
    text.appendChild(el("strong", "", label));
    text.appendChild(document.createTextNode(
      `· ${a.customer_name || "Cash sale"} · ${itemsOf(a.summary)} · ${rupees(a.total)}`));
    li.appendChild(text);
    list.appendChild(li);
  }
}

function renderReceipts(items) {
  const chat = $("receiptList");
  chat.replaceChildren();
  if (!items.length) { chat.appendChild(el("p", "wa-empty", "Receipts will appear here when entries are saved.")); return; }
  for (const r of items) {
    const msg = el("div", "wa-msg");
    msg.appendChild(el("p", "wa-text", r.text || ""));
    msg.appendChild(el("p", "wa-meta", `To ${r.customer_name || ""} ${r.phone_masked || ""} · ${timeOf(r.created_at)} ✓✓`));
    chat.appendChild(msg);
  }
}

function setLive(ok) {
  livePill.hidden = false;
  livePill.className = ok ? "pill pill-on" : "pill pill-off";
  liveText.textContent = ok ? "Live" : "Reconnecting…";
}

async function refresh() {
  try {
    const data = await api("/api/owner/summary");
    renderKpis(data.kpis || {});
    renderPending(data.pending || []);
    renderActivity(data.activity || []);
    renderReceipts(data.receipts || []);
    setLive(true);
  } catch (e) {
    if (!appView.hidden) setLive(false);
  }
}

async function decide(id, action, card) {
  card.querySelectorAll("button").forEach((b) => { b.disabled = true; });
  try { await api(`/api/owner/approvals/${encodeURIComponent(id)}/${action}`, "POST"); }
  catch (e) { /* refresh shows the real state */ }
  refresh();
}

function startPolling() { stopPolling(); refresh(); pollTimer = setInterval(refresh, 2000); }
function stopPolling() { if (pollTimer) clearInterval(pollTimer); pollTimer = null; }

function showLogin() {
  stopPolling();
  appView.hidden = true;
  logoutBtn.hidden = true;
  livePill.hidden = true;
  loginView.hidden = false;
}

function showApp() {
  loginView.hidden = true;
  appView.hidden = false;
  logoutBtn.hidden = false;
  startPolling();
}

loginForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  loginError.textContent = "";
  try {
    await api("/api/owner/login", "POST", { pin: pinInput.value });
    pinInput.value = "";
    showApp();
  } catch (e) { loginError.textContent = e.message; }
});

logoutBtn.addEventListener("click", async () => {
  try { await api("/api/owner/logout", "POST"); } catch (e) { /* ignore */ }
  window.location.reload();
});

// On load: go straight to the dashboard if the session cookie is still valid.
api("/api/owner/summary").then(showApp).catch(showLogin);
