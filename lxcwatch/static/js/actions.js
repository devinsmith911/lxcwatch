// What the buttons do: loading data, opening the drawer and dialogs, starting jobs.
import { api, container, post, pveLabel, state, store, toast, update } from "./core.js";

// The server version this page's scripts came with. Home-screen apps (iOS
// especially) keep a page alive for days, so after an upgrade the page would
// keep running the old scripts against the new server: reload instead, once
// nothing is open that a reload would interrupt.
let loadedVersion = null;
function reloadIfUpgraded(v) {
  if (!v) return;
  if (loadedVersion === null) loadedVersion = v;
  else if (v !== loadedVersion && !state.drawer && !document.querySelector("dialog[open], .shellpanel")) location.reload();
}

// ---- Loading the dashboard ----
// The server sends an ETag; the browser revalidates with it, and when nothing
// changed the page keeps the data it has (same objects, so per-guest caches
// like the search text stay valid) and only redraws for the relative times.
let etag = null;

async function load() {
  try {
    const r = await fetch("/api/containers", { headers: { "X-Requested-With": "lxcwatch" } });
    if (r.status === 401) { location.replace(`/login?next=${encodeURIComponent(location.pathname + location.search)}`); return false; }
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    const tag = r.headers.get("etag");
    const changed = !tag || tag !== etag || !state.data;
    if (changed) {
      state.data = await r.json();
      etag = tag;
    }
    state.error = null;
    reloadIfUpgraded(state.data.version);
    if (changed) {
      const ids = new Set(state.data.containers.map(c => c.vmid));
      for (const id of state.selected) if (!ids.has(id)) state.selected.delete(id);
      if (state.drawer?.type === "ct" && !ids.has(state.drawer.vmid)) closeDrawer();
      if (state.drawer?.type === "activity") loadActivity();
      if (state.drawer?.type === "node" && !nodeOf(state.drawer.name)) closeDrawer();
    }
    return true;
  } catch (e) {
    state.error = e.message === "Failed to fetch" ? "Can't reach lxcwatch" : e.message;
    return false;
  } finally {
    update();
  }
}

// One request at a time: a refresh asked for while one runs follows it, so a
// button's refresh always sees what the button did.
let chain = Promise.resolve(true);
export const refresh = () => (chain = chain.then(load, load));

// Every 5 seconds while the page is visible; slower after failures (up to a
// minute); at once when the page comes back into view.
const POLL = 5000, POLL_MAX = 60000;
let pollTimer = null, failures = 0;
function schedule(ms) {
  clearTimeout(pollTimer);
  pollTimer = setTimeout(poll, ms);
}
async function poll() {
  if (document.hidden) return;  // visibilitychange starts it again
  failures = (await refresh()) ? 0 : failures + 1;
  schedule(failures ? Math.min(POLL_MAX, POLL * 2 ** failures) : POLL);
}
export function startPolling() {
  document.addEventListener("visibilitychange", () => { if (!document.hidden) schedule(0); });
  poll();
}

// Runs an API call for a button, reporting a failure rather than throwing.
export const attempt = fn => fn().catch(e => toast(e.message));

// ---- The back button closes what's open ----
// Each open layer (the drawer, a dialog, the shell) adds one history entry, whose
// state is how many layers were open. Going back closes layers down to that
// number. Closing one from the page takes its entry back off.
const layers = [], closers = {};
export function layerOpened(name, close) {
  closers[name] = close;
  if (layers.includes(name)) return;
  layers.push(name);
  history.pushState({ lxcwatchLayers: layers.length }, "");
}
export function layerClosed(name) {
  const i = layers.lastIndexOf(name);
  if (i < 0) return;
  layers.splice(i, 1);
  history.back();
}
addEventListener("popstate", e => {
  const keep = e.state?.lxcwatchLayers || 0;
  while (layers.length > keep) closers[layers.pop()]?.();
});

// ---- Dialogs: main.js renders state.dialog; the promise resolves when it closes ----
let dialogKey = 0;
// A yes/no question in a dialog, in place of confirm(). Resolves true or false.
export const ask = (text, { ok = "OK", danger = false, title } = {}) => openDialog("ask", { text, ok, danger, title }).then(Boolean);
export const openDialog = (type, props = {}) => new Promise(resolve => {
  state.dialog = { type, props, key: ++dialogKey, resolve };
  layerOpened("dialog", () => document.querySelector("dialog[open]")?.close());
  update();
});
export function dialogClosed(value) {
  const d = state.dialog;
  state.dialog = null;
  layerClosed("dialog");
  update();
  d?.resolve(value);
}

// ---- The side drawer ----
let drawerKey = 0;
function openDrawer(drawer) {
  state.drawer?.stop?.();
  state.drawer = { ...drawer, key: ++drawerKey };
  layerOpened("drawer", closeDrawer);
  update();
  return state.drawer;
}
export function closeDrawer() {
  state.drawer?.stop?.();
  state.drawer = null;
  layerClosed("drawer");
  update();
}

export async function openDetails(vmid) {
  const c = container(vmid);
  if (!c) return closeDrawer();
  const dr = openDrawer({ type: "ct", vmid, snaps: null, jobs: null, notes: {},
    title: `${c.vmid} · ${c.name}`, sub: `${c.type === "qemu" ? "VM · " : ""}${c.node}${c.script ? ` · ct/${c.script}.sh` : ""}` });
  const [snaps, jobs, changes] = await Promise.allSettled([api(`/api/containers/${vmid}/snapshots`), api(`/api/jobs?vmid=${vmid}`),
    api(`/api/containers/${vmid}/changes`)]);
  if (state.drawer !== dr) return;  // closed, or something else opened meanwhile
  dr.snaps = snaps;
  dr.jobs = jobs;
  dr.changes = changes;
  update();
}

export function openActivity() {
  openDrawer({ type: "activity", filter: state.activityFilter, jobs: null, title: "Activity", sub: "Recent jobs across all containers" });
  loadActivity();
}

async function loadActivity() {
  const dr = state.drawer;
  let jobs = null, error = null;
  try { jobs = await api("/api/jobs?limit=200"); } catch (e) { error = e.message; }
  if (state.drawer !== dr) return;
  if (jobs) dr.jobs = jobs;
  dr.error = error;
  update();
}

export function openJob(id, vmid, from = "ct", node = null) {
  const c = vmid && state.data && container(vmid);
  openDrawer({ type: "job", id, vmid, node, from, title: `Job log${c ? ` · ${c.vmid} ${c.name}` : node ? ` · ${node}` : ""}`, sub: id });
}

// ---- A Proxmox node's own updates ----
export const nodeOf = name => state.data?.nodes?.find(n => n.name === name);

export async function openNode(name) {
  const n = nodeOf(name);
  if (!n) return closeDrawer();
  const dr = openDrawer({ type: "node", name, jobs: null, title: name,
    sub: `Proxmox node${n.pve ? ` · ${pveLabel(n)}` : ""}${n.kernel ? ` · kernel ${n.kernel}` : ""}` });
  let jobs = null, error = null;
  try { jobs = await api(`/api/jobs?node=${encodeURIComponent(name)}`); } catch (e) { error = e.message; }
  if (state.drawer !== dr) return;
  dr.jobs = jobs;
  dr.jobsError = error;
  update();
}

export async function updateNode(name) {
  const n = nodeOf(name);
  if (!n || !(await openDialog("node", { n }))) return;
  try {
    const r = await post(`/api/nodes/${encodeURIComponent(name)}/update`);
    openJob(r.job, null, "node", name);
    refresh();
  } catch (e) { toast(e.message); }
}

// ---- Updates ----
export async function startUpdate(kind, vmids) {
  const cs = state.data.containers.filter(c => vmids.includes(c.vmid));
  const ok = await openDialog("confirm", { kind, cs });
  if (!ok) return;
  try {
    if (kind === "os") store("restart", ok.restart);
    const r = await post("/api/update", { vmids, kind, snapshot: ok.snapshot, restart: ok.restart });
    const errs = Object.entries(r.errors);
    if (errs.length) toast(errs.map(([id, e]) => `${id}: ${e}`).join(" · "));
    const started = Object.entries(r.jobs);
    if (started.length === 1) openJob(started[0][1], Number(started[0][0]));
    state.selected.clear();
    state.selecting = false;
    await refresh();
  } catch (e) { toast(e.message); }
}

// Starts a job from the details panel and shows its log.
export async function runJob(path, vmid) {
  try {
    const r = await post(path);
    openJob(r.job, vmid);
    refresh();
  } catch (e) { toast(e.message); }
}

export async function setAutoPolicy(vmids, policy, rollback) {
  await post("/api/auto/policy", { vmids, policy, rollback });
  await refresh();
}
