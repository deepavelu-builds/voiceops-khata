// Khata records tab: read-only customers (with history) and stock.
// Rendered only with createElement / textContent (never innerHTML).
(() => {
  const tabOverview = document.getElementById("tabOverview");
  const tabRecords = document.getElementById("tabRecords");
  const recordsView = document.getElementById("recordsView");
  const customerList = document.getElementById("customerList");
  const stockList = document.getElementById("stockList");
  if (!tabOverview || !tabRecords || !recordsView) return;
  const overview = [document.querySelector("#appView > .kpis"), document.querySelector("#appView > .grid")];
  const open = new Set();
  let timer = null;

  const mk = (tag, cls, text) => {
    const e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text !== undefined && text !== null) e.textContent = String(text);
    return e;
  };
  const rupee = (n) => "₹" + Number(n || 0).toLocaleString("en-IN");
  const LANG = { ta: "Tamil", hi: "Hindi", en: "English" };

  function fmtTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (isNaN(d)) return "";
    const t = d.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", hour12: false });
    return d.toDateString() === new Date().toDateString()
      ? "Today " + t
      : d.toLocaleDateString("en-IN", { day: "numeric", month: "short" }) + " " + t;
  }

  function historyRow(h) {
    const label = String(h.label || "");
    const isPay = label === "Payment";
    const isUdhaar = label.endsWith("Udhaar") || label.endsWith("udhaar");
    const isWait = label === "Waiting approval";
    const counted = isPay || isUdhaar;
    const row = mk("div", "hist-row" + (counted || isWait ? "" : " dim"));
    row.appendChild(mk("span", "hist-time", fmtTime(h.time)));
    row.appendChild(mk("span", "hchip" + (isPay ? " payment" : isUdhaar ? " udhaar" : isWait ? " wait" : ""), label));
    row.appendChild(mk("span", "hist-items", h.items || ""));
    row.appendChild(mk("span", "hist-amt", (isPay ? "−" : isUdhaar ? "+" : "") + rupee(h.total)));
    return row;
  }

  function renderCustomers(list) {
    customerList.replaceChildren();
    for (const c of list || []) {
      const limit = Number(c.credit_limit || 0);
      const bal = Number(c.balance || 0);
      const pct = limit > 0 ? Math.min(100, Math.round((bal / limit) * 100)) : 0;
      const over = limit > 0 && bal > limit;
      const near = !over && pct >= 85;
      const isOpen = open.has(c.name);

      const wrap = mk("div", "cust");
      const head = mk("button", "cust-head");
      head.type = "button";
      head.setAttribute("aria-expanded", isOpen ? "true" : "false");
      head.appendChild(mk("span", "", isOpen ? "▾" : "▸"));
      head.appendChild(mk("span", "cust-name", c.name));
      head.appendChild(mk("span", "cust-lang", LANG[c.language] || c.language || ""));
      head.appendChild(mk("span", "cust-amt", `${rupee(bal)} / ${rupee(limit)}`));
      if (over) head.appendChild(mk("span", "flag flag-over", "Over limit"));
      else if (near) head.appendChild(mk("span", "flag flag-near", "Near limit"));
      head.addEventListener("click", () => {
        if (open.has(c.name)) open.delete(c.name); else open.add(c.name);
        renderCustomers(list);
      });
      wrap.appendChild(head);

      const bar = mk("div", "bar");
      const fill = mk("div", "bar-fill" + (over ? " over" : near ? " near" : ""));
      fill.style.width = pct + "%";
      bar.appendChild(fill);
      wrap.appendChild(bar);

      if (isOpen) {
        if (c.history && c.history.length) {
          const hist = mk("div", "hist");
          for (const h of c.history) hist.appendChild(historyRow(h));
          wrap.appendChild(hist);
        } else {
          wrap.appendChild(mk("p", "hist-empty", "No entries yet."));
        }
      }
      customerList.appendChild(wrap);
    }
  }

  function renderStock(list) {
    stockList.replaceChildren();
    for (const s of list || []) {
      const row = mk("div", "stock-row");
      const name = mk("span", "", s.name);
      const alias = [s.name_ta, ...(s.aliases || [])].filter(Boolean).slice(0, 3).join(" / ");
      if (alias) name.appendChild(mk("span", "stock-alias", alias));
      row.appendChild(name);
      row.appendChild(mk("span", "stock-price", `${rupee(s.price)} / ${s.unit || "unit"}`));
      const qty = mk("span", "stock-qty", `${s.stock ?? 0} ${s.unit || ""}`.trim());
      if (s.low) { qty.appendChild(document.createTextNode(" ")); qty.appendChild(mk("span", "flag flag-near", "Low")); }
      row.appendChild(qty);
      stockList.appendChild(row);
    }
  }

  async function load() {
    try {
      const res = await fetch("/api/owner/records", { cache: "no-store", credentials: "same-origin" });
      if (!res.ok) return; // not logged in: the main dashboard shows the PIN screen
      const data = await res.json();
      renderCustomers(data.customers);
      renderStock(data.stock);
    } catch (err) { /* keep the last view */ }
  }

  function show(records) {
    tabRecords.classList.toggle("active", records);
    tabOverview.classList.toggle("active", !records);
    tabRecords.setAttribute("aria-selected", records ? "true" : "false");
    tabOverview.setAttribute("aria-selected", records ? "false" : "true");
    recordsView.hidden = !records;
    for (const s of overview) if (s) s.hidden = records;
    if (timer) { clearInterval(timer); timer = null; }
    if (records) { load(); timer = setInterval(load, 5000); }
  }

  tabOverview.addEventListener("click", () => show(false));
  tabRecords.addEventListener("click", () => show(true));
})();
