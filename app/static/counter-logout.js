// Voice counter logout (separate file for the strict CSP).
document.getElementById("logoutBtn")?.addEventListener("click", async () => {
  try {
    await fetch("/api/counter/logout", { method: "POST", credentials: "same-origin" });
  } catch (err) { /* go to login anyway */ }
  window.location.replace("/login");
});
