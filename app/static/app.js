// Checks the backend health endpoint and shows the result safely (textContent, never innerHTML).
const statusEl = document.getElementById("status");
fetch("/health")
  .then((res) => res.json())
  .then((data) => { statusEl.textContent = data.status === "ok" ? "online ✅" : "error"; })
  .catch(() => { statusEl.textContent = "offline ❌"; });
