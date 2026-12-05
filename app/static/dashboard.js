// Owner dashboard: PIN login, approval queue and simulated WhatsApp receipts.
// All data is rendered with textContent / createElement (never innerHTML).
const loginView = document.getElementById("loginView");
const appView = document.getElementById("appView");
const loginForm = document.getElementById("loginForm");
const pinInput = document.getElementById("pin");
const loginError = document.getElementById("loginError");
const pendingList = document.getElementById("pendingList");
const receiptList = document.getElementById("receiptList");
const logoutBtn = document.getElementById("logoutBtn");
let pollTimer = null;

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
  if (text !== undefined) e.textContent = text;
  return e;
}

function timeOf(iso) {
  return iso ? new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "";
}

function renderPending(items) {
  pendingList.replaceChildren();
  if (!items.length) { pendingList.appendChild(el("p", "empty", "Nothing waiting. ✅")); return; }
  for (const item of items) {
    const card = el("div", "pending");
    card.appendChild(el("p", "summary", String(item.summary || "")));
    card.appendChild(el("p", "meta", `Requested at ${timeOf(item.created_at)}`));
    const actions = el("div", "actions");
    const approve = el("button", "approve", "✅ Approve");
    const reject = el("button", "reject", "❌ Reject");
    approve.type = "button";
    reject.type = "button";
    approve.addEventListener("click", () => decide(item.id, "approve", card));
    reject.addEventListener("click", () => decide(item.id, "reject", card));
    actions.append(approve, reject);
    card.appendChild(actions);
    pendingList.appendChild(card);
  }
}

function renderReceipts(items) {
  receiptList.replaceChildren();
  if (!items.length) { receiptList.appendChild(el("p", "empty", "No receipts yet.")); return; }
  for (const r of items) {
    const msg = el("div", "wa-msg");
    msg.appendChild(el("p", "wa-to", `To: ${r.customer_name || ""} (${r.phone_masked || ""})`));
    msg.appendChild(el("p", "wa-text", String(r.text || "")));
    msg.appendChild(el("p", "wa-time", `${timeOf(r.created_at)} ✓✓`));
    receiptList.appendChild(msg);
  }
}

async function refresh() {
  try {
    const data = await api("/api/owner/summary");
    renderPending(data.pending || []);
    renderReceipts(data.receipts || []);
  } catch (e) { /* the login screen is shown on 401; ignore brief network errors */ }
}

async function decide(id, action, card) {
  card.querySelectorAll("button").forEach((b) => { b.disabled = true; });
  try { await api(`/api/owner/approvals/${encodeURIComponent(id)}/${action}`, "POST"); }
  catch (e) { /* refresh shows the real state */ }
  refresh();
}

function startPolling() { stopPolling(); refresh(); pollTimer = setInterval(refresh, 2000); }
function stopPolling() { if (pollTimer) clearInterval(pollTimer); pollTimer = null; }
function showLogin() { stopPolling(); appView.hidden = true; logoutBtn.hidden = true; loginView.hidden = false; }
function showApp() { loginView.hidden = true; appView.hidden = false; logoutBtn.hidden = false; startPolling(); }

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
