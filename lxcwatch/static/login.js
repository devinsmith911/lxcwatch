// The sign-in form. A file rather than an inline script, for the Content-Security-Policy.
const form = document.getElementById("form");
const error = document.getElementById("error");
const submit = document.getElementById("submit");
document.getElementById(document.getElementById("username").value ? "password" : "username").focus();

// Only follow relative paths back into lxcwatch, never off-site.
function nextUrl() {
  const next = new URLSearchParams(location.search).get("next") || "/";
  return next.startsWith("/") && !next.startsWith("//") ? next : "/";
}

form.addEventListener("submit", async ev => {
  ev.preventDefault();
  error.classList.remove("show");
  submit.disabled = true;
  submit.textContent = "Signing in…";
  try {
    const r = await fetch("/api/login", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Requested-With": "lxcwatch" },
      body: JSON.stringify({ username: form.username.value.trim(), password: form.password.value }),
    });
    if (r.ok) return location.replace(nextUrl());
    const body = await r.json().catch(() => ({}));
    error.textContent = body.detail || `Sign in failed (${r.status})`;
  } catch (e) {
    error.textContent = "Can't reach lxcwatch.";
  }
  error.classList.add("show");
  submit.disabled = false;
  submit.textContent = "Sign in";
  form.password.select();
});
