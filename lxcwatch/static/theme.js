// Applies the stored theme and page width before the first paint, on the
// dashboard and the sign-in page. A file rather than an inline script, so the
// Content-Security-Policy can forbid inline scripts.
try {
  const t = JSON.parse(localStorage.getItem("lxcwatch.theme"));
  if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
  const w = JSON.parse(localStorage.getItem("lxcwatch.width"));
  if (w === "wide" || w === "full") document.documentElement.dataset.width = w;
} catch {}
