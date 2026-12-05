const form = document.getElementById("loginForm");
const user = document.getElementById("username");
const pass = document.getElementById("password");
const btn = document.getElementById("loginBtn");
const msg = document.getElementById("loginMsg");

form.addEventListener("submit", async (event) => {
  event.preventDefault();
  msg.textContent = "";
  btn.disabled = true;
  try {
    const res = await fetch("/api/counter/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "same-origin",
      body: JSON.stringify({ username: user.value, password: pass.value }),
    });
    if (res.ok) {
      window.location.replace("/");
      return;
    }
    if (res.status === 429) msg.textContent = "Too many attempts. Please wait a few minutes.";
    else if (res.status === 503) msg.textContent = "Sign-in is not available right now.";
    else msg.textContent = "Wrong username or password.";
  } catch (err) {
    msg.textContent = "Network error. Please try again.";
  } finally {
    btn.disabled = false;
    pass.value = "";
    pass.focus();
  }
});
