// What the buttons do: loading data, opening the drawer and dialogs, starting jobs.
import { api, container, post, pveLabel, state, store, update } from "./core.js";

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

export async function refresh() {
  try {
    state.data = await api("/api/containers");
    state.error = null;
    reloadIfUpgraded(state.data.version);
    const ids = new Set(state.data.containers.map(c => c.vmid));
    for (const id of state.selected) if (!ids.has(id)) state.selected.delete(id);
    if (state.drawer?.type === "ct" && !ids.has(state.drawer.vmid)) closeDrawer();
    if (state.drawer?.type === "activity") loadActivity();
    if (state.drawer?.type === "node" && !nodeOf(state.drawer.name)) closeDrawer();
  } catch (e) {
    state.error = e.message;
  }
  update();
}

// Runs an API call for a button, reporting a failure rather than throwing.
export const attempt = fn => fn().catch(e => alert(e.message));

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
  try { dr.jobs = await api("/api/jobs?limit=200"); dr.error = null; }
  catch (e) { dr.error = e.message; }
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
  try { dr.jobs = await api(`/api/jobs?node=${encodeURIComponent(name)}`); }
  catch (e) { dr.jobsError = e.message; }
  update();
}

export async function updateNode(name) {
  const n = nodeOf(name);
  if (!n || !(await openDialog("node", { n }))) return;
  try {
    const r = await post(`/api/nodes/${encodeURIComponent(name)}/update`);
    openJob(r.job, null, "node", name);
    refresh();
  } catch (e) { alert(e.message); }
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
    if (errs.length) alert(errs.map(([id, e]) => `${id}: ${e}`).join("\n"));
    const started = Object.entries(r.jobs);
    if (started.length === 1) openJob(started[0][1], Number(started[0][0]));
    state.selected.clear();
    state.selecting = false;
    await refresh();
  } catch (e) { alert(e.message); }
}

// Starts a job from the details panel and shows its log.
export async function runJob(path, vmid) {
  try {
    const r = await post(path);
    openJob(r.job, vmid);
    refresh();
  } catch (e) { alert(e.message); }
}

export async function setAutoPolicy(vmids, policy, rollback) {
  await post("/api/auto/policy", { vmids, policy, rollback });
  await refresh();
}
