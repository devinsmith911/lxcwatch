// Shared by everything: the view library, app state and small helpers.
import { html } from "/vendor/preact-htm.js";
export { html };
export { render, useEffect, useLayoutEffect, useRef, useState } from "/vendor/preact-htm.js";

export function stored(key, fallback) {
  try { const v = localStorage.getItem(`lxcwatch.${key}`); return v === null ? fallback : JSON.parse(v); } catch { return fallback; }
}
export function store(key, value) {
  try { localStorage.setItem(`lxcwatch.${key}`, JSON.stringify(value)); } catch {}
}

// Table columns, in display order: [key, label, shown by default]. The select
// box and the actions are always there.
export const COLUMNS = [
  ["container", "Guest", true],
  ["node", "Node", true],
  ["tags", "Tags", true],
  ["app", "App", true],
  ["packages", "Packages", true],
  ["auto", "Auto updates", true],
  ["uptime", "Uptime", false],
  ["scanned", "Scanned", true],
];
export const DEFAULT_COLUMNS = COLUMNS.filter(([, , on]) => on).map(([k]) => k);
export const SHOW_STEP = 20;
function storedColumns() {
  const v = stored("columns", null);
  return Array.isArray(v) ? v.filter(k => COLUMNS.some(([c]) => c === k)) : DEFAULT_COLUMNS;
}
// Column widths the user dragged, in pixels by column key (plus "actions", the
// least the actions column gets). Empty means the browser sizes the columns.
function storedWidths() {
  const v = stored("colWidths", null);
  return v && typeof v === "object" && !Array.isArray(v)
    ? Object.fromEntries(Object.entries(v).filter(([, w]) => Number.isFinite(w) && w > 0)) : {};
}

export const state = {
  data: null, error: null, filter: "all", q: "", selected: new Set(), drawer: null, dialog: null, shell: null,
  page: 1, pageSize: stored("pageSize", 10), hideStopped: stored("hideStopped", false), hideNonScript: stored("hideNonScript", false),
  columns: storedColumns(), colWidths: storedWidths(),
  sort: stored("sort", null),  // {key, dir} or null for the server's order
  bulkSnapshot: false, batchStopping: false, activityFilter: "all",
  view: stored("view", "guests") === "nodes" ? "nodes" : "guests",
  guestType: ["all", "lxc", "qemu"].includes(stored("guestType", "all")) ? stored("guestType", "all") : "all",
  pkgPop: null,  // the package popover: {vmid, pinned, below, above, left}
  toast: null,  // a message at the bottom of the page: {text, key}
  selecting: false,  // phones: cards show checkboxes, and a tap selects instead of opening Details
  showCount: SHOW_STEP,  // phones: how many cards to show before "Show more"
};

// Views read `state` directly; call update() after changing it.
let redraw = () => {};
export const onUpdate = fn => { redraw = fn; };
export const update = () => redraw();

// Phone width: the table becomes cards. The width is --narrow in app.css, next
// to the media queries that use it.
const NARROW = getComputedStyle(document.documentElement).getPropertyValue("--narrow").trim() || "760px";
const narrowQuery = matchMedia(`(max-width: ${NARROW})`);
export const narrow = () => narrowQuery.matches;
narrowQuery.addEventListener("change", () => { if (!narrow()) state.selecting = false; update(); });

function toLogin() {
  location.replace(`/login?next=${encodeURIComponent(location.pathname + location.search)}`);
}

// The error a failed request reports. FastAPI's validation errors (422) give
// `detail` as a list of {loc, msg}.
function errorText(body, r) {
  const d = body?.detail;
  if (Array.isArray(d)) return d.map(x => x?.msg ? `${(x.loc || []).filter(p => p !== "body").join(".")}: ${x.msg}`.replace(/^: /, "") : String(x)).join("; ");
  if (typeof d === "string" && d) return d;
  return typeof body === "string" && body.trim() ? body.trim().slice(0, 300) : r.statusText || `HTTP ${r.status}`;
}

export async function api(path, opts = {}) {
  const r = await fetch(path, { ...opts, headers: { "X-Requested-With": "lxcwatch", "Content-Type": "application/json", ...(opts.headers || {}) } });
  if (r.status === 401) { toLogin(); throw new Error("Signed out"); }
  const body = r.headers.get("content-type")?.includes("json") ? await r.json() : await r.text();
  if (!r.ok) throw new Error(errorText(body, r));
  return body;
}
export const post = (path, body) => api(path, { method: "POST", ...(body ? { body: JSON.stringify(body) } : {}) });

export function duration(s) {
  s = Math.max(0, Math.floor(s));
  const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : m ? `${m}m` : `${s}s`;
}

export function until(ts) {
  const s = ts - Date.now() / 1000;
  if (s < 90) return "any moment";
  if (s < 3600) return `in ${Math.round(s / 60)}m`;
  if (s < 86400) return `in ${Math.round(s / 3600)}h`;
  return `in ${Math.round(s / 86400)}d`;
}

export function ago(ts) {
  if (!ts) return "never";
  const s = Math.max(0, Date.now() / 1000 - ts);
  if (s < 90) return "just now";
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

export const fmtWhen = t => new Date(t * 1000).toLocaleString([], { weekday: "short", day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
export const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

export const KIND_LABEL = { app: "app update", os: "package update", release: "release upgrade", restart: "restart", rollback: "rollback", snapshot: "snapshot", node: "node update" };
export const STEP_BADGE = { pending: "", running: "warn", success: "ok", failed: "bad", skipped: "info" };
export const jobBadge = status => status === "success" ? "ok" : status === "failed" ? "bad" : "warn";

export const AUTO_POLICIES = [
  ["off", "Off", "Off", "Nothing is installed automatically."],
  ["security", "Security", "Security packages", "Only package updates from security repos."],
  ["packages", "Packages", "Packages", "All pending package updates."],
  ["app", "App + packages", "App and packages", "The app update, then all package updates."],
];
export const AUTO_NAME = Object.fromEntries(AUTO_POLICIES.map(([k, , long]) => [k, long]));

// LXCs and VMs in a list of guests.
export const guestCounts = cs => { const qemu = cs.filter(c => c.type === "qemu").length; return { all: cs.length, qemu, lxc: cs.length - qemu }; };

// Rules for reading a container record.
export const needsUpdate = c => c.outdated > 0 || c.pkg_count > 0;
export const isVM = c => c.type === "qemu";
// Apps run with docker compose; their services are components with source "compose".
export const hasCompose = c => c.compose?.length > 0;
// The app update has something to run: community-scripts `update` or docker compose.
export const canAppUpdate = c => !!c.script || hasCompose(c);
// Scanned fine, but there's no community-scripts `update` or compose app in it.
export const notScript = c => !!c.os && !canAppUpdate(c);
// A community-script (or not yet scanned) container whose app version we can't tell.
export const isUnknown = c => c.status === "running" && !notScript(c) && (!c.scanned_at || !c.os
  || (c.components.length > 0 && c.components.every(x => x.state === "unknown" || x.state === "untracked")));
export const rowState = c => c.status !== "running" ? "stopped" : c.pkg_security ? "security" : needsUpdate(c) ? "outdated" : isUnknown(c) || notScript(c) || c.pkg_stale ? "unknown" : "current";
// The server works out whether community-scripts retired the script.
export const retired = c => !!c.retired;
// "pve-manager/9.1.1/42db4a6c (running kernel: …)" → "Proxmox VE 9.1.1".
export const pveLabel = n => n.pve ? n.pve.split(" ")[0].replace("pve-manager/", "Proxmox VE ").replace(/\/[0-9a-f]+$/, "") : null;

export const diskLow = c => c.disk?.level === "low";
export const problem = c => diskLow(c) || c.error || c.failures?.some(f => !f.superseded) || c.upstream_errors.length || c.components.some(x => x.pending) || retired(c) || c.last_job?.status === "failed" || c.pkg_stale;
export const appPending = c => c.status === "running" && !diskLow(c) && canAppUpdate(c) && c.outdated > 0;
export const osPending = c => c.status === "running" && !diskLow(c) && c.pkgmgr && c.pkg_count > 0;
export const container = vmid => state.data.containers.find(c => c.vmid === vmid);

// How many leading characters of `to` it shares with `from`, backed up so a
// number isn't split: 2.41-12 → 2.41-12+deb13u1 gives 7.
export function sharedPrefix(from, to) {
  let n = 0;
  while (n < from.length && n < to.length && from[n] === to[n]) n++;
  while (n > 0 && /[0-9a-z]/i.test(to[n - 1]) && /[0-9a-z]/i.test(to[n] || "")) n--;
  return n;
}

// What kind of change a package update is, as the server worked it out: "new"
// (not installed yet), "patch" (a packaging or security fix) or "version".
export const pkgChange = p => p.change || (p.from ? "version" : "new");

// Sizes given in KB, the way df reports them.
export const fmtKB = kb => kb >= 1024 * 1024 * 10 ? `${Math.round(kb / 1024 / 1024)} GB` : kb >= 1024 * 1024 ? `${(kb / 1024 / 1024).toFixed(1)} GB` : `${Math.round(kb / 1024)} MB`;

// A badge when / is getting full (warn) or too full to update (low).
export const DiskBadge = ({ d }) => !d || d.level === "ok" ? null : d.level === "low"
  ? html`<span class="badge bad" title="Only ${fmtKB(d.free_kb)} free on ${d.mount || "/"}. Updates are refused until there's more room.">disk full · ${fmtKB(d.free_kb)} free</span>`
  : html`<span class="badge warn" title="${fmtKB(d.free_kb)} free of ${fmtKB(d.total_kb)} on ${d.mount || "/"}">disk ${d.used_pct}% full</span>`;

// Only http(s) links: some URLs come from inside guests (an apt package's
// homepage, say), and a javascript: one must never become a link.
export function safeUrl(url) {
  if (typeof url !== "string" || !url) return undefined;
  try { return ["http:", "https:"].includes(new URL(url, location.href).protocol) ? url : undefined; } catch { return undefined; }
}
// A link that opens in a new tab; plain text if the URL isn't safe.
export const Link = ({ href, class: cls, children, title }) => {
  const url = safeUrl(href);
  return url ? html`<a class=${cls} href=${url} target="_blank" rel="noopener" title=${title}>${children}</a>` : html`<span class=${cls} title=${title}>${children}</span>`;
};
// The same, marked as leaving lxcwatch (↗).
export const Ext = ({ class: cls = "ext", ...props }) => html`<${Link} class=${cls} ...${props} />`;

// Follows a drag from pointerdown (or touchstart) until it's released: move(ev)
// for each move, done(ev) at the end. Returns a function that ends it early.
export function trackPointer(el, { move, done }, kind = "pointer") {
  const [onMove, ...ends] = kind === "touch" ? ["touchmove", "touchend", "touchcancel"] : ["pointermove", "pointerup", "pointercancel"];
  const end = ev => {
    el.removeEventListener(onMove, move);
    for (const name of ends) el.removeEventListener(name, end);
    done?.(ev);
  };
  el.addEventListener(onMove, move, { passive: true });
  for (const name of ends) el.addEventListener(name, end);
  return end;
}

// A short message at the bottom of the page, in place of alert(): errors from
// buttons, and things that couldn't be done.
let toastKey = 0, toastTimer;
export function toast(text) {
  clearTimeout(toastTimer);
  state.toast = { text: String(text), key: ++toastKey };
  toastTimer = setTimeout(() => { state.toast = null; update(); }, 8000);
  update();
}
export function closeToast() {
  clearTimeout(toastTimer);
  state.toast = null;
  update();
}
export const Toast = () => state.toast && html`<div class="toast" role="alert" key=${state.toast.key}>
  <span>${state.toast.text}</span><button type="button" class="xbtn" aria-label="Dismiss" title="Dismiss" onClick=${closeToast}><${Icon}><path d="M6 6l12 12M18 6L6 18"/><//></button></div>`;
export const Icon = ({ children }) => html`<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${children}</svg>`;
