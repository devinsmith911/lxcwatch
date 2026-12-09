// The main view: filter pills, toolbar, batch progress, the container table and paging.
import { AUTO_NAME, AUTO_POLICIES, COLUMNS, DEFAULT_COLUMNS, DiskBadge, Ext, Icon, diskLow, KIND_LABEL, SHOW_STEP, STEP_BADGE, ago, appPending, canAppUpdate, duration, html, isUnknown, isVM, narrow, needsUpdate, notScript, osPending, post, problem, retired, rowState, sharedPrefix, state, store, until, update, useLayoutEffect, useRef } from "./core.js";
import { attempt, openDetails, openDialog, openJob, refresh, setAutoPolicy, startUpdate } from "./actions.js";
import { DIALOGS, Modal, openUpdateAll } from "./dialogs.js";
import { NodeList, nodeNeeds } from "./nodes.js";

// How each column sorts: the value to compare, and which way the first click
// goes. null means "nothing to show" and always sorts last, in either direction.
const AUTO_RANK = { security: 1, packages: 2, app: 3 };
const lower = s => s ? s.toLowerCase() : null;
const SORTS = {
  container: [c => c.vmid, "asc"],
  node: [c => lower(c.node), "asc"],
  tags: [c => lower(c.tags.join(" ")), "asc"],
  app: [c => lower(c.components[0]?.name || c.script), "asc"],
  // Security updates count for more than other pending packages.
  packages: [c => c.pkgmgr ? c.pkg_security * 1e6 + c.pkg_count : null, "desc"],
  auto: [c => AUTO_RANK[c.auto?.policy] ?? null, "desc"],
  uptime: [c => c.status === "running" && c.started_at ? -c.started_at : null, "desc"],
  // Oldest first: never scanned counts as the oldest of all.
  scanned: [c => c.scanned_at || 0, "asc"],
};

// The sort in effect: none if its column is hidden (phones have no columns).
const activeSort = () => state.sort && SORTS[state.sort.key] && (narrow() || state.columns.includes(state.sort.key)) ? state.sort : null;

function sorted(rows) {
  const s = activeSort();
  if (!s) return rows;
  const value = SORTS[s.key][0], sign = s.dir === "desc" ? -1 : 1;
  return rows.map(c => [value(c), c]).sort(([a, x], [b, y]) => {
    if (a === null || b === null) return a === b ? x.vmid - y.vmid : a === null ? 1 : -1;
    const d = typeof a === "string" ? a.localeCompare(b, undefined, { numeric: true }) : a - b;
    return d ? d * sign : x.vmid - y.vmid;
  }).map(([, c]) => c);
}

function setSort(sort) {
  state.sort = sort;
  store("sort", sort);
  state.page = 1;
  update();
}

// Header clicks: first direction, then the other, then back to the usual order.
function cycleSort(key) {
  const first = SORTS[key][1], cur = activeSort();
  if (cur?.key !== key) setSort({ key, dir: first });
  else if (cur.dir === first) setSort({ key, dir: first === "asc" ? "desc" : "asc" });
  else setSort(null);
}

// Everything a search can match: each word typed has to appear somewhere.
const haystack = c => [c.vmid, c.name, c.node, ...c.tags, c.script, c.os, isVM(c) ? "vm" : "ct lxc",
  ...c.components.map(x => x.name), ...(c.compose || []).map(p => p.name)].filter(Boolean).join(" ").toLowerCase();
const terms = () => state.q.toLowerCase().split(/\s+/).filter(Boolean);
const matches = (c, ts) => { const h = haystack(c); return ts.every(t => h.includes(t)); };

// The filters other than the search box, so an empty result can say what's hiding matches.
const narrowed = () => state.filter !== "all" || state.hideStopped || state.hideNonScript || (bothTypes() && state.guestType !== "all");

function visible() {
  const ts = terms();
  return sorted(state.data.containers.filter(c => {
    if (!ofType(c)) return false;
    if (state.hideStopped && c.status !== "running") return false;
    if (state.hideNonScript && notScript(c)) return false;
    if (state.filter === "unknown" && !isUnknown(c)) return false;
    if (state.filter === "updates" && !needsUpdate(c)) return false;
    if (state.filter === "app" && !c.outdated) return false;
    if (state.filter === "packages" && !c.pkg_count) return false;
    if (state.filter === "security" && !c.pkg_security) return false;
    if (state.filter === "problems" && !problem(c)) return false;
    if (ts.length && !matches(c, ts)) return false;
    return true;
  }));
}

// The rows on the current page, keeping the page number in range. Phones have
// no pages: the first showCount rows, and a "Show more" button.
function pageOf(rows) {
  if (narrow()) return { start: 0, pages: 1, shown: rows.slice(0, state.showCount) };
  const size = Number(state.pageSize) || rows.length || 1;
  const pages = Math.max(1, Math.ceil(rows.length / size));
  state.page = Math.min(Math.max(1, state.page), pages);
  const start = (state.page - 1) * size;
  return { start, pages, shown: rows.slice(start, start + size) };
}

function setFilter(f) {
  state.filter = state.filter === f ? "all" : f;
  state.page = 1;
  update();
}

// One pill per filter: [filter, label, colour].
const PILLS = [
  ["all", "All", "--accent"],
  ["updates", "Updates", "--warn"],
  ["app", "App", "--warn"],
  ["packages", "Packages", "--info"],
  ["security", "Security", "--bad"],
  ["problems", "Problems", "--bad"],
  ["unknown", "Unknown", "--idle"],
];

// Which kind of guest to show; combines with the status pills.
const GUEST_TYPES = [["all", "All"], ["lxc", "LXCs"], ["qemu", "VMs"]];
// Only while the switch is shown: a remembered "VMs" mustn't empty a cluster without VMs.
const bothTypes = () => { const cs = state.data?.containers || []; return cs.some(isVM) && cs.some(c => !isVM(c)); };
const ofType = c => state.guestType === "all" || !bothTypes() || (c.type || "lxc") === state.guestType;

// A new view starts at the top, so the toolbar (search, filters, Update all)
// isn't left scrolled away under the header.
function setView(v) {
  state.view = v;
  store("view", v);
  update();
  scrollTo({ top: 0 });
}

function setGuestType(t) {
  setView("guests");
  state.guestType = t;
  store("guestType", t);
  state.page = 1;
  update();
}

// A segmented control, only when the cluster has both containers and VMs.
function TypeFilter({ cs }) {
  const n = { all: cs.length, qemu: cs.filter(isVM).length };
  n.lxc = n.all - n.qemu;
  if (!n.qemu || !n.lxc) return null;
  return html`<div class="typeseg" role="group" aria-label="Show containers or VMs">${GUEST_TYPES.map(([t, label]) => html`
    <button key=${t} type="button" class=${state.guestType === t ? "on" : undefined} aria-pressed=${String(state.guestType === t)}
      onClick=${() => setGuestType(t)}>${label}<b>${n[t]}</b></button>`)}</div>`;
}

// Guests or the Proxmox nodes themselves. On a wide screen the guest side is
// split into All / LXCs / VMs when there are both; phones get just Guests |
// Nodes (the LXC/VM choice is in the filter sheet). A dot on Nodes means one
// needs something: updates, a reboot, or it's offline.
export function ViewSwitch({ compact }) {
  const cs = state.data?.containers, ns = state.data?.nodes;
  if (!cs || !ns?.length) return null;
  const guests = state.view === "guests", split = !compact && bothTypes();
  const n = { all: cs.length, qemu: cs.filter(isVM).length };
  n.lxc = n.all - n.qemu;
  const attn = ns.some(nodeNeeds);
  const seg = (key, on, label, count, click, extra) => html`<button key=${key} type="button" id=${`view-${key}`} class=${on ? "on" : undefined} aria-pressed=${String(on)}
    onClick=${click}>${label}<b>${count}</b>${extra}</button>`;
  return html`<div class="typeseg viewseg" role="group" aria-label="Show guests or Proxmox nodes">
    ${split ? GUEST_TYPES.map(([t, label]) => seg(t, guests && state.guestType === t, label, n[t], () => setGuestType(t)))
      : seg("guests", guests, "Guests", cs.filter(ofType).length, () => setView("guests"))}
    ${seg("nodes", !guests, "Nodes", ns.length, () => setView("nodes"), attn && html`<span class="attn" title="A node needs attention" aria-label="needs attention"></span>`)}
  </div>`;
}

function Stats() {
  const strip = useRef();
  // On mobile the pills scroll sideways: bring the selected one into view
  // (scrollLeft only, so the page itself doesn't jump).
  useLayoutEffect(() => {
    const el = strip.current, active = el.querySelector(".pill.active");
    if (active && (active.offsetLeft < el.scrollLeft || active.offsetLeft + active.offsetWidth > el.scrollLeft + el.clientWidth)) {
      el.scrollTo({ left: active.offsetLeft - 12, behavior: "smooth" });
    }
  }, [state.filter]);
  const all = state.data?.containers;
  if (!all) return html`<div class="pills" id="stats" ref=${strip}></div>`;
  // The status counts follow the LXC/VM choice.
  const cs = all.filter(ofType);
  const running = cs.filter(c => c.status === "running").length;
  const n = { all: cs.length, updates: cs.filter(needsUpdate).length, app: cs.filter(c => c.outdated).length,
    packages: cs.filter(c => c.pkg_count).length, security: cs.filter(c => c.pkg_security).length,
    problems: cs.filter(problem).length, unknown: cs.filter(isUnknown).length };
  // Each pill filters the table; clicking the active one shows everything again.
  // Phones keep the LXC/VM switch in the filter sheet, and drop "All" (tapping
  // the active pill clears it).
  const types = html`<span class="hide-mobile typewrap"><${ViewSwitch} /><span class="pillsep" aria-hidden="true"></span></span>`;
  return html`<div class="pills" id="stats" ref=${strip}>${types}<div class="pillgroup" role="group" aria-label="Filter by status">${PILLS.map(([f, label, color]) => {
    const live = n[f] || f === "all";
    return html`<button key=${f} class="pill${live ? "" : " zero"}${state.filter === f ? " active" : ""}${f === "all" ? " hide-mobile" : ""}" aria-pressed=${String(state.filter === f)}
      title=${f === "all" ? `${running} running · ${cs.length - running} stopped` : undefined}
      style="--c: var(${live ? color : "--idle"})" onClick=${() => setFilter(f)}>${label}<b>${n[f]}</b></button>`;
  })}</div></div>`;
}

export function ScanInfo({ id = "scaninfo" }) {
  const s = state.data?.scan;
  let info = "Loading…";
  if (state.error) info = html`<span class="err">${state.error}</span>`;
  else if (s) {
    const next = s.next_at ? ` · next ${until(s.next_at)}` : s.interval_minutes > 0 ? "" : " · scheduled scans off";
    const scanning = s.progress?.total ? `Scanning ${s.progress.done} of ${s.progress.total}…` : "Scanning…";
    info = html`${s.running ? scanning : `${s.last ? `Last scan ${ago(s.last.at)}` : "Not scanned yet"}${next}`}${s.error && html` · <span class="badge bad">${s.error}</span>`}`;
  }
  return html`<span class="scaninfo" id=${id}>${info}</span>`;
}

function ScanProgress() {
  const s = state.data?.scan, p = s?.running && s.progress;
  if (!p?.total) return null;
  return html`<div class="bar scanprogress" id="scanprogress" role="progressbar" aria-label="Scan progress" aria-valuemin="0" aria-valuemax=${p.total} aria-valuenow=${p.done}>
    <div style="width:${Math.round(p.done / p.total * 100)}%"></div></div>`;
}

export async function scanNow() {
  await attempt(() => post("/api/scan"));
  refresh();
}

function toggleSetting(key) {
  return e => { state[key] = e.target.checked; store(key, state[key]); state.page = 1; update(); };
}

function setColumns(keys) {
  state.columns = COLUMNS.map(([k]) => k).filter(k => keys.includes(k));
  store("columns", state.columns);
  update();
}

// Which table columns to show, remembered in this browser.
function ColumnPicker() {
  const on = state.columns;
  const custom = on.join() !== DEFAULT_COLUMNS.join();
  return html`<details class="colpick" id="columns">
    <summary class="toggle chip${custom ? " custom" : ""}" title="Choose which columns to show">Columns</summary>
    <div class="pop">
      ${COLUMNS.map(([k, label]) => html`<label key=${k} class="check"><input type="checkbox" checked=${on.includes(k)}
        onChange=${e => setColumns(e.target.checked ? [...on, k] : on.filter(x => x !== k))} /> ${label}</label>`)}
      <hr />
      <button disabled=${!custom} onClick=${() => setColumns(DEFAULT_COLUMNS)}>Reset to default</button>
      <button id="resetwidths" disabled=${!sized()} title="Let the browser size the columns again" onClick=${resetWidths}>Reset widths</button>
    </div>
  </details>`;
}

const colLabel = k => COLUMNS.find(([c]) => c === k)[1];

// ---- Phones: filters and sorting in a sheet, so the list starts higher ----
const filtersOn = () => state.hideStopped || state.hideNonScript || !!activeSort() || (bothTypes() && state.guestType !== "all");

function resetFilters() {
  state.hideStopped = state.hideNonScript = false;
  store("hideStopped", false);
  store("hideNonScript", false);
  setGuestType("all");
  setSort(null);
}

// Changes apply as they're made; Done only closes the sheet.
function FilterSheet() {
  const s = activeSort(), cs = state.data?.containers || [];
  return html`<${Modal} id="filters" onOk=${close => close(true)}>
    <h3 style="margin-top:0">Filter and sort</h3>
    ${bothTypes() && html`<h4>Show</h4><${TypeFilter} cs=${cs} />`}
    <h4>Hide</h4>
    <div class="sheetopts">
      <label class="check"><input type="checkbox" id="hidestopped-m" checked=${state.hideStopped} onChange=${toggleSetting("hideStopped")} /> Stopped guests</label>
      <label class="check"><input type="checkbox" id="hidenonscript-m" checked=${state.hideNonScript} onChange=${toggleSetting("hideNonScript")} />
        <span>Non-scripts <span class="muted small">(no community-scripts update and no docker compose apps)</span></span></label>
    </div>
    <h4>Sort by</h4>
    <div class="sortrow">
      <select id="sortsel" aria-label="Sort by" onChange=${e => setSort(e.target.value ? { key: e.target.value, dir: SORTS[e.target.value][1] } : null)}>
        <option value="" selected=${!s}>Default order</option>
        ${COLUMNS.map(([k]) => html`<option key=${k} value=${k} selected=${s?.key === k}>${colLabel(k)}</option>`)}
      </select>
      ${s && html`<span class="seg"><button type="button" class=${s.dir === "asc" ? "on" : ""} aria-pressed=${String(s.dir === "asc")} onClick=${() => setSort({ ...s, dir: "asc" })}>↑ Ascending</button><button type="button" class=${s.dir === "desc" ? "on" : ""} aria-pressed=${String(s.dir === "desc")} onClick=${() => setSort({ ...s, dir: "desc" })}>↓ Descending</button></span>`}
    </div>
    <div class="actions" style="justify-content:flex-end;margin-top:18px">
      <button type="button" disabled=${!filtersOn()} onClick=${resetFilters}>Reset</button>
      <button value="ok" class="primary">Done</button>
    </div>
  <//>`;
}
DIALOGS.filters = FilterSheet;

function toggleSelecting() {
  state.selecting = !state.selecting;
  if (!state.selecting) state.selected.clear();
  update();
}

// Update all only when there's something to update (or a run to watch).
const anyPending = () => !!state.data && (state.data.batch?.status === "running" || state.data.containers.some(c => appPending(c) || osPending(c)));

// Column widths. Until the first drag the browser sizes the columns. The first
// drag takes every column's current width, and from then on the table uses those
// fixed widths (desktop only): the actions column gets whatever is left, and the
// table scrolls sideways if the columns add up to more than the page.
const MIN_W = 56, SELECT_W = 40;
// For a column shown after the widths were fixed.
const DEFAULT_W = { container: 200, node: 90, tags: 130, app: 300, packages: 220, auto: 110, uptime: 90, scanned: 100 };
const sized = () => Object.keys(state.colWidths).length > 0;
const colWidth = k => state.colWidths[k] || DEFAULT_W[k];
const tableWidth = () => SELECT_W + state.columns.reduce((n, k) => n + colWidth(k), 0) + (state.colWidths.actions || 200);

function saveWidths() {
  store("colWidths", state.colWidths);
}

function resetWidths() {
  state.colWidths = {};
  saveWidths();
  update();
}

// Keep each column where it is when the first drag switches to fixed widths.
function fixWidths(table) {
  if (sized()) return;
  for (const th of table.querySelectorAll("th[data-col]")) state.colWidths[th.dataset.col] = Math.round(th.getBoundingClientRect().width);
}

function setWidth(k, w) {
  state.colWidths[k] = Math.max(MIN_W, Math.round(w));
  update();
}

function startResize(e, k) {
  if (e.button !== 0) return;
  e.preventDefault();
  const grip = e.currentTarget, x0 = e.clientX;
  fixWidths(grip.closest("table"));
  const w0 = colWidth(k);
  grip.setPointerCapture(e.pointerId);
  document.body.classList.add("resizing");
  const move = ev => setWidth(k, w0 + ev.clientX - x0);
  const done = () => {
    grip.removeEventListener("pointermove", move);
    grip.removeEventListener("pointerup", done);
    grip.removeEventListener("pointercancel", done);
    document.body.classList.remove("resizing");
    saveWidths();
  };
  grip.addEventListener("pointermove", move);
  grip.addEventListener("pointerup", done);
  grip.addEventListener("pointercancel", done);
}

// The arrow keys resize too, for keyboard users.
function resizeKey(e, k) {
  const step = e.key === "ArrowRight" ? 16 : e.key === "ArrowLeft" ? -16 : 0;
  if (!step) return;
  e.preventDefault();
  fixWidths(e.currentTarget.closest("table"));
  setWidth(k, colWidth(k) + step);
  saveWidths();
}

function SortHeader({ k }) {
  const s = activeSort(), on = s?.key === k;
  return html`<th class="c-${k}" data-col=${k} style=${sized() ? `width:${colWidth(k)}px` : undefined} aria-sort=${on ? (s.dir === "asc" ? "ascending" : "descending") : undefined}>
    <button type="button" class="sorth${on ? " on" : ""}" onClick=${() => cycleSort(k)}>${colLabel(k)}<span class="sortarrow" aria-hidden="true">${on ? (s.dir === "asc" ? "↑" : "↓") : "↕"}</span></button>
    <span class="colgrip" role="separator" aria-orientation="vertical" tabindex="0" aria-label="Resize the ${colLabel(k)} column" title="Drag to resize"
      onPointerDown=${e => startResize(e, k)} onKeyDown=${e => resizeKey(e, k)}></span></th>`;
}

// On phones the scan line only shows while there's news: a scan running or an
// error. The rest of the time it's in the connection menu.
const scanNews = () => !!(state.error || state.data?.scan.running || state.data?.scan.error);

export const searchTerms = () => state.q.toLowerCase().split(/\s+/).filter(Boolean);

export function setSearch(q) {
  state.q = q;
  state.page = 1;
  state.showCount = SHOW_STEP;
  update();
}

// Name, ID, node, tag, app, OS or compose project; several words narrow it down.
// "/" jumps here from anywhere on the page, Escape clears it. On phones it's an
// icon until tapped, then takes the whole toolbar row; Cancel (or leaving it
// empty) folds it away again.
function openSearch() {
  state.searchOpen = true;
  update();
  requestAnimationFrame(() => document.querySelector("#q")?.focus());
}

function closeSearch() {
  state.searchOpen = false;
  setSearch("");
}

function SearchBox() {
  const phone = narrow();
  if (phone && !state.searchOpen && !state.q) {
    return html`<button type="button" id="searchbtn" class="tbtn" aria-label="Search guests" title="Search guests" onClick=${openSearch}>
      <${Icon}><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/><//></button>`;
  }
  const key = e => {
    if (e.key !== "Escape") return;
    e.stopPropagation();
    if (phone) closeSearch();
    else if (state.q) setSearch("");
  };
  const blur = () => { if (phone && !state.q) { state.searchOpen = false; update(); } };
  return html`<div class="search${state.q ? " has" : ""}">
    <span class="sicon"><${Icon}><circle cx="11" cy="11" r="7"/><path d="m20 20-3.5-3.5"/><//></span>
    <input type="text" id="q" inputmode="search" enterkeyhint="search" autocomplete="off" spellcheck="false"
      placeholder=${state.view === "nodes" ? (phone ? "Node name, version, kernel" : "Search node name, version, kernel") : phone ? "Name, ID, node, tag, app" : "Search name, ID, node, tag, app"} aria-label="Search guests by name, ID, node, tag, app or OS"
      value=${state.q} onInput=${e => setSearch(e.target.value)} onKeyDown=${key} onBlur=${blur} />
    ${state.q ? html`<button type="button" class="sclear" aria-label="Clear search" title="Clear search" onMouseDown=${e => e.preventDefault()} onClick=${() => { setSearch(""); document.querySelector("#q")?.focus(); }}>
      <${Icon}><path d="M18 6 6 18M6 6l12 12"/><//></button>` : html`<kbd class="skey hide-mobile" title="Press / to search">/</kbd>`}
  </div>
  ${phone && html`<button type="button" id="searchcancel" class="linkbtn" onMouseDown=${e => e.preventDefault()} onClick=${closeSearch}>Cancel</button>`}`;
}

function clearNarrowing() {
  state.filter = "all";
  state.hideStopped = state.hideNonScript = false;
  store("hideStopped", false);
  store("hideNonScript", false);
  setGuestType("all");
}

// What to say when nothing is listed, and a way out.
function Empty() {
  const ts = terms();
  if (!ts.length) return html`<span class="muted">Nothing here.</span>`;
  const elsewhere = narrowed() ? state.data.containers.filter(c => matches(c, ts)).length : 0;
  return html`<div class="emptysearch"><span>No guests match <b>“${state.q.trim()}”</b>${elsewhere ? " with the current filters" : ""}.</span>
    <span class="actions">${elsewhere > 0 && html`<button type="button" id="searchall" class="primary" onClick=${clearNarrowing}>Show ${elsewhere} match${elsewhere === 1 ? "" : "es"} in all guests</button>`}
    <button type="button" id="searchclear" onClick=${() => setSearch("")}>Clear search</button></span></div>`;
}

// Phones: Scan now as an icon beside Update all; it turns while a scan runs.
function RefreshButton() {
  const s = state.data?.scan, running = !!s?.running;
  const label = running ? (s.progress?.total ? `Scanning ${s.progress.done} of ${s.progress.total}` : "Scanning") : "Scan all guests now";
  return html`<button type="button" id="refreshbtn" class="only-mobile tbtn${running ? " spinning" : ""}" aria-label=${label} title=${label} disabled=${!state.data || running} onClick=${scanNow}>
    <${Icon}><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 4v5h-5"/><//></button>`;
}

const searching = () => narrow() && (state.searchOpen || !!state.q);

const Toolbar = () => html`<div class=${`toolbar${searching() ? " searching" : ""}`}>
  <${SearchBox} />
  ${state.view !== "nodes" && html`<label class="toggle chip hide-mobile"><input type="checkbox" id="hidestopped" checked=${state.hideStopped} onChange=${toggleSetting("hideStopped")} /> Hide stopped</label>`}
  ${state.view !== "nodes" && html`<label class="toggle chip hide-mobile" title="Containers with no community-scripts update command and no docker compose apps"><input type="checkbox" id="hidenonscript" checked=${state.hideNonScript} onChange=${toggleSetting("hideNonScript")} /> Hide non-scripts</label>`}
  ${state.view !== "nodes" && html`<span class="hide-mobile"><${ColumnPicker} /></span>`}
  <button type="button" id="filterbtn" disabled=${state.view === "nodes"} class="only-mobile tbtn${filtersOn() ? " on" : ""}" aria-label=${filtersOn() ? "Filter and sort (some are on)" : "Filter and sort"} title="Filter and sort"
    onClick=${() => openDialog("filters")}><${Icon}><path d="M4 6h16M7 12h10M10 18h4"/><//>${filtersOn() && html`<span class="ondot" aria-hidden="true"></span>`}</button>
  <button type="button" id="selectbtn" disabled=${state.view === "nodes"} class="only-mobile tbtn${state.selecting ? " on" : ""}" aria-pressed=${String(state.selecting)} aria-label="Select guests" title="Select guests"
    onClick=${toggleSelecting}><${Icon}><rect x="3" y="3" width="18" height="18" rx="3"/><path d="m8 12 3 3 5-6"/><//></button>
  <span class="spacer"></span>
  <div class="scanbar${scanNews() ? " news" : ""}">
    <${ScanInfo} />
    <${ScanProgress} />
    <button id="scanbtn" class="hide-mobile" disabled=${!!state.data?.scan.running} onClick=${scanNow}>Scan now</button>
  </div>
  <${RefreshButton} />
  ${anyPending() && html`<button id="updateall" class="primary" onClick=${openUpdateAll}>Update all</button>`}
</div>`;

async function stopBatch() {
  state.batchStopping = true;
  update();
  await attempt(() => post("/api/batch/stop"));
}

async function dismissBatch() {
  await post("/api/batch/dismiss").catch(() => {});
  refresh();
}

const STEP_ICON = { pending: "○", running: "◐", success: "✓", failed: "✗", skipped: "–" };
const stepKind = s => s.kind === "app" ? "app" : "packages";

function Batch() {
  const b = state.data?.batch;
  if (!b) return html`<div id="batchbox"></div>`;
  if (b.status !== "running") state.batchStopping = false;
  const count = st => b.steps.filter(s => s.status === st).length;
  const done = b.steps.filter(s => !["pending", "running"].includes(s.status)).length;
  const cur = b.steps.find(s => s.status === "running");
  const title = b.status === "running"
    ? `${b.auto ? "Automatic updates" : "Updating all"} · ${done} of ${b.steps.length} done${cur ? ` · now ${cur.vmid} ${cur.name} (${cur.kind === "app" ? "app" : "packages"})` : ""}`
    : `${b.auto ? "Automatic updates" : "Update all"} ${b.status === "done" ? "finished" : b.status === "stopped" ? "stopped" : "failed"} · ${count("success")} succeeded${count("failed") ? `, ${count("failed")} failed` : ""}${count("skipped") ? `, ${count("skipped")} skipped` : ""}`;
  return html`<div id="batchbox"><div class="batch">
    <div class="head"><b>${title}</b>${" "}
      ${b.status === "running"
        ? html`<button id="batchstop" disabled=${!!state.batchStopping} onClick=${stopBatch}>${state.batchStopping ? "Stopping after current…" : "Stop"}</button>`
        : html`<button id="batchdismiss" onClick=${dismissBatch}>Dismiss</button>`}</div>
    <div class="bar"><div style="width:${Math.round(done / b.steps.length * 100)}%"></div></div>
    <div class="steps">${b.steps.map(s => html`<span key=${`${s.vmid}-${s.kind}`} class="badge ${STEP_BADGE[s.status]}" data-job=${s.job || undefined}
      title=${s.job ? "Show log" : s.note || undefined} onClick=${s.job ? () => openJob(s.job, s.vmid) : undefined}>${STEP_ICON[s.status]} ${s.vmid} ${s.name} · ${stepKind(s)}${s.note && s.status !== "running" ? ` — ${s.note}` : ""}</span>`)}</div>
  </div></div>`;
}

// Apps installed with apt: a small tag naming where the package came from.
const AptTag = ({ x }) => x.source === "apt" && html` <span class="badge" title="Installed with apt${x.origin ? ` from ${x.origin}` : ""}">apt</span>`;

function Component({ x }) {
  const name = html`${x.name}<${AptTag} x=${x} />`;
  if (x.state === "outdated") {
    return html`<div class="comp" title=${x.repo}>${name} ${x.installed} <span class="arrow">→ ${x.release_url
      ? html`<a href=${x.release_url} target="_blank" rel="noopener" title="Release notes for ${x.target_tag}">${x.target}</a>` : x.target}</span>${x.pinned && html` <span class="badge">pinned</span>`}${x.release_url && html` <${Ext} class="small ext" href=${x.release_url}>notes<//>`}</div>`;
  }
  if (x.state === "current") {
    const behind = x.pinned && x.upstream && x.upstream !== x.target;
    return html`<div class="comp">${name} ${x.installed} <span class="badge ok">current</span>${behind && html` <span class="badge" title="community-scripts pins ${x.target}; upstream has ${x.upstream}">pinned</span>`}</div>`;
  }
  if (x.missing_version) {
    return html`<div class="comp" title="No ${x.version_file} yet; the next app update records it">${name} <span class="badge info">version unknown</span>${x.target && html` <span class="muted small">latest ${x.target}</span>`}</div>`;
  }
  return html`<div class="comp">${name} ${x.installed ?? "?"} <span class="badge info">${x.state === "untracked" ? "untracked" : "unknown"}</span></div>`;
}

// A docker compose app: one line per project, with its services in Details.
function ComposeProject({ name, xs }) {
  const tag = html` <span class="badge" title="Runs with docker compose">compose</span>`;
  const out = xs.filter(x => x.state === "outdated");
  if (out.length) {
    const what = out.length === 1 ? html`${out[0].service} ${out[0].installed} <span class="arrow">→ ${out[0].target}</span>`
      : html`<span class="arrow">${out.length} of ${xs.length} images to update</span>`;
    return html`<div class="comp wrap" title=${out.map(x => `${x.service}: ${x.installed} → ${x.target}`).join("\n")}>${name}${tag} ${what}</div>`;
  }
  const unknown = xs.filter(x => x.state === "unknown");
  if (unknown.length) {
    return html`<div class="comp" title=${unknown.map(x => `${x.service}: ${x.error || "couldn't check"}`).join("\n")}>${name}${tag} <span class="badge info">unknown</span></div>`;
  }
  if (xs.some(x => x.state === "current")) return html`<div class="comp">${name}${tag} <span class="badge ok">current</span></div>`;
  return html`<div class="comp" title="Its images were built locally, so there's no registry to check">${name}${tag} <span class="badge info">untracked</span></div>`;
}

function AppCell({ c }) {
  if (c.status !== "running" && !c.components.length) return html`<span class="muted dash">—</span>`;
  if (!canAppUpdate(c) && !c.components.length) return isVM(c) ? html`<span class="muted dash">—</span>` : html`<span class="badge info">not a community-script</span>`;
  const pending = c.components.some(x => x.pending), gone = retired(c);
  const own = c.components.filter(x => x.source !== "compose");
  const projects = (c.compose || []).map(p => [p.name, c.components.filter(x => x.source === "compose" && x.project === p.name)]).filter(([, xs]) => xs.length);
  return html`${own.map(x => html`<${Component} key=${x.name} x=${x} />`)}
    ${projects.map(([name, xs]) => html`<${ComposeProject} key=${`compose:${name}`} name=${name} xs=${xs} />`)}
    ${pending && html`<span class="badge bad">last update did not finish</span>`}
    ${gone && html`<span class="badge bad" title=${c.script_state.message || undefined}>script retired</span>`}
    ${!c.components.length && !pending && !gone && html`<span class="muted small">${c.script} · updates via packages</span>`}`;
}

function PackagesCell({ c }) {
  if (!c.pkgmgr) return c.disk?.level !== "ok" && c.disk ? html`<${DiskBadge} d=${c.disk} />` : html`<span class="muted dash">—</span>`;
  const extras = html`${c.pkg_stale && html` <span class="badge bad" title="Package lists couldn't be refreshed${c.pkg_refresh_errors?.length ? `: ${c.pkg_refresh_errors.map(e => e.repo).join(", ")}` : ""}. See Details.">lists stale</span>`}
    ${c.restart_needed && html` <span class="badge warn" title=${c.stale_procs.length ? `Still running replaced code: ${c.stale_procs.join(", ")}` : "The container asks for a reboot"}>restart needed</span>`}
    ${c.release && html` <span class="badge info" title="Release upgrade available, see Details">Debian ${c.release.target} available</span>`}
    ${c.disk && c.disk.level !== "ok" && html` <${DiskBadge} d=${c.disk} />`}`;
  if (!c.pkg_count) return html`${!c.pkg_stale && html`<span class="badge ok">up to date</span>`}${extras}`;
  const open = state.pkgPop?.vmid === c.vmid;
  return html`<button type="button" class="badge warn pkgbadge" aria-haspopup="dialog" aria-expanded=${open} title=${open ? undefined : "Show the packages"}
      onMouseEnter=${e => hoverable() && showPkgs(e, c.vmid, false)} onMouseLeave=${() => hidePkgs()} onClick=${e => showPkgs(e, c.vmid, true)}>${c.pkg_count} pending</button>${
    c.pkg_security > 0 && html` <span class="badge bad">${c.pkg_security} security</span>`}${extras}`;
}

// ---- Which packages: a popover on the "N pending" badge ----
// It lives outside the table (fixed position), so the table's sideways
// scrolling doesn't clip it. Hover shows it with a mouse; a click or tap pins it.
const PKG_LIMIT = 15;
const hoverable = () => matchMedia("(hover: hover)").matches;
let pkgTimer;

function showPkgs(e, vmid, pin) {
  clearTimeout(pkgTimer);
  const cur = state.pkgPop;
  if (pin && cur?.vmid === vmid && cur.pinned) return closePkgs();
  const r = e.currentTarget.getBoundingClientRect();
  state.pkgPop = { vmid, pinned: pin || (cur?.vmid === vmid && cur.pinned), below: r.bottom + 6, above: r.top - 6, left: r.left };
  update();
}
function hidePkgs() {
  clearTimeout(pkgTimer);
  pkgTimer = setTimeout(() => { if (state.pkgPop && !state.pkgPop.pinned) closePkgs(); }, 200);
}
export function closePkgs() {
  clearTimeout(pkgTimer);
  if (!state.pkgPop) return;
  state.pkgPop = null;
  update();
}

// The new version, with the part it shares with the old one muted:
// 2.41-12 → 2.41-12+deb13u1 shows as 2.41-12 (muted) +deb13u1.
function PkgVersion({ x }) {
  if (!x.from) return html`<span class="ver" title="New package, ${x.to}"><span class="badge">new</span> ${x.to}</span>`;
  const n = sharedPrefix(x.from, x.to);
  return html`<span class="ver" title="${x.from} → ${x.to}"><span class="same">${x.to.slice(0, n)}</span><b>${x.to.slice(n)}</b></span>`;
}

function PkgPop() {
  const p = state.pkgPop, ref = useRef();
  const c = p && state.data?.containers.find(x => x.vmid === p.vmid);
  useLayoutEffect(() => {
    const el = ref.current;
    if (!el) return;
    // Below the badge, or above it when there's more room there; kept on screen.
    const h = el.offsetHeight, w = el.offsetWidth;
    const top = p.below + h > innerHeight - 8 && p.above - h > 8 ? p.above - h : Math.max(8, Math.min(p.below, innerHeight - h - 8));
    el.style.top = `${top}px`;
    el.style.left = `${Math.max(8, Math.min(p.left, innerWidth - w - 8))}px`;
  });
  if (!c || !c.pkg_count) return null;
  const pkgs = [...c.packages].sort((a, b) => b.security - a.security);
  const shown = pkgs.slice(0, PKG_LIMIT), more = pkgs.length - shown.length;
  const canUpdate = c.status === "running" && !c.job && c.pkgmgr;
  return html`<div class="pkgpop" ref=${ref} role="dialog" aria-label="Package updates for ${c.vmid} ${c.name}"
      onMouseEnter=${() => clearTimeout(pkgTimer)} onMouseLeave=${() => hidePkgs()}>
    <div class="head"><b>${c.pkg_count} package update${c.pkg_count === 1 ? "" : "s"}</b>${c.pkg_security > 0 && html` <span class="badge bad">${c.pkg_security} security</span>`}</div>
    <ul>${shown.map(x => html`<li key=${x.name} class=${x.security ? "sec" : undefined}>
      <span class="name" title=${x.name}>${x.security ? "⚠ " : ""}${x.name}</span>
      <${PkgVersion} x=${x} /></li>`)}</ul>
    <div class="foot">${more > 0 && html`<span class="muted small">and ${more} more</span>`}<span class="spacer"></span>
      <button class="small" onClick=${() => { closePkgs(); openDetails(c.vmid); }}>Details</button>
      ${canUpdate && html`<button class="small primary" onClick=${() => { closePkgs(); startUpdate("os", [c.vmid]); }}>Update packages</button>`}</div>
  </div>`;
}

const AUTO_SHORT = Object.fromEntries(AUTO_POLICIES.map(([k, short]) => [k, short]));

function AutoCell({ c }) {
  if (!c.auto || c.auto.policy === "off") return null;
  // No column headings on mobile, so say what the badge is about there.
  const what = html`<span class="only-mobile">auto${" "}</span>`;
  if (c.auto.paused) return html`<span class="badge warn" title="Automatic updates paused: ${c.auto.paused_reason || ""}">${what}paused</span>`;
  const on = state.data.auto?.enabled;
  return html`<span class="badge${on ? "" : " muted"}" title="Automatic updates: ${AUTO_NAME[c.auto.policy]}${on ? "" : " (turned off under Automatic updates in the menu)"}">${what}${AUTO_SHORT[c.auto.policy]}</span>`;
}

// The cells, by column key. Every row has all of them: a column switched off
// on desktop is hidden with the class "off", since phone cards don't follow the
// column picker. Long errors are cut short here; Details has them in full.
const CELLS = {
  container: (c, rs, off) => html`<td class="c-container${off}"><div class="name"><span class="dot" title=${rs}></span><button type="button" class="namebtn">${c.vmid} · ${c.name}</button>${isVM(c) && html` <span class="badge vm" title="Virtual machine, reached through the QEMU guest agent">VM</span>`}${c.status !== "running" && html` <span class="badge">${c.status}</span>`}</div>
    ${c.os && html`<div class="small muted ctinfo">${c.os}</div>`}
    ${c.error && html`<div class="err small clamp" title=${c.error}>${c.error}</div>`}</td>`,
  node: (c, rs, off) => html`<td class="c-node${off}"><span class="badge node">${c.node}</span></td>`,
  tags: (c, rs, off) => html`<td class="c-tags${off}">${c.tags.length > 0 && html`<div class="tags">${c.tags.map(t => html`<span class="badge" key=${t}>${t}</span>`)}</div>`}</td>`,
  app: (c, rs, off) => html`<td class="c-app${off}"><${AppCell} c=${c} />${c.upstream_errors.length > 0 && html`<div class="err small clamp" title=${c.upstream_errors.join("; ")}>${c.upstream_errors.join("; ")}</div>`}</td>`,
  packages: (c, rs, off) => html`<td class="c-packages${off}"><${PackagesCell} c=${c} /></td>`,
  auto: (c, rs, off) => html`<td class="c-auto${off}${c.auto?.paused ? " paused" : ""}"><${AutoCell} c=${c} /></td>`,
  uptime: (c, rs, off) => html`<td class="c-uptime small muted${off}" title=${c.started_at ? "Running since " + new Date(c.started_at * 1000).toLocaleString() : undefined}>${c.status === "running" && c.started_at ? duration(Date.now() / 1000 - c.started_at) : html`<span class="dash">—</span>`}</td>`,
  scanned: (c, rs, off) => html`<td class="c-scanned small muted${off}${c.scanning ? " scanning" : ""}">${c.scanning ? "scanning…" : ago(c.scanned_at)}</td>`,
};

function toggleSelected(id, on) {
  on ? state.selected.add(id) : state.selected.delete(id);
  update();
}

// A tap on a row opens Details, or picks the row while selecting.
function openRow(c) {
  if (state.selecting) toggleSelected(c.vmid, !state.selected.has(c.vmid));
  else openDetails(c.vmid);
}

let pressTimer = null, pressed = false;
function rowClick(e, c) {
  if (pressed) { pressed = false; return; }
  if (e.target.closest(".c-select") && !e.target.closest("input")) return toggleSelected(c.vmid, !state.selected.has(c.vmid));
  // Buttons and links do their own thing; so does selecting text. The name
  // button is the row's own (for the keyboard), and its click lands here.
  if (e.target.closest("button:not(.namebtn), a, input, label, select") || String(getSelection() || "")) return;
  openRow(c);
}

// Phones: a long press starts selecting, with that row picked.
function pressStart(e, c) {
  if (e.pointerType !== "touch" || !narrow() || state.selecting || e.target.closest("button:not(.namebtn), a, input")) return;
  const x0 = e.clientX, y0 = e.clientY, row = e.currentTarget;
  const cancel = () => { clearTimeout(pressTimer); row.removeEventListener("pointermove", moved); row.removeEventListener("pointerup", cancel); row.removeEventListener("pointercancel", cancel); };
  const moved = ev => { if (Math.abs(ev.clientX - x0) + Math.abs(ev.clientY - y0) > 10) cancel(); };
  row.addEventListener("pointermove", moved);
  row.addEventListener("pointerup", cancel);
  row.addEventListener("pointercancel", cancel);
  pressTimer = setTimeout(() => {
    cancel();
    pressed = true;
    setTimeout(() => { pressed = false; }, 800);
    navigator.vibrate?.(10);
    state.selecting = true;
    toggleSelected(c.vmid, true);
  }, 500);
}

// One button per row: the app update if there is one (community-scripts
// `update` also updates packages), else the package update. Details has the rest.
function RowAction({ c }) {
  if (c.job) return html`<span class="badge warn">updating…</span>`;
  const failed = c.last_job?.status === "failed" && html`<span class="badge bad">last ${KIND_LABEL[c.last_job.kind] || c.last_job.kind} failed</span>`;
  // Too full to update: the disk badge says why there's no button.
  if (c.status !== "running" || diskLow(c)) return failed || null;
  const app = canAppUpdate(c) && (c.outdated || c.components.some(x => x.missing_version));
  const button = app ? html`<button class="primary" onClick=${() => startUpdate("app", [c.vmid])}>Update app</button>`
    : c.pkgmgr && c.pkg_count ? html`<button onClick=${() => startUpdate("os", [c.vmid])}>Update packages</button>` : null;
  return html`${failed}${button}`;
}

function Row({ c }) {
  const picked = state.selected.has(c.vmid), rs = rowState(c);
  return html`<tr class="r-${rs}${picked ? " selected" : ""}" onClick=${e => rowClick(e, c)} onPointerDown=${e => pressStart(e, c)}>
    <td class="c-select"><input type="checkbox" checked=${picked} aria-label="Select ${c.vmid}" onChange=${e => toggleSelected(c.vmid, e.target.checked)} /></td>
    ${COLUMNS.map(([k]) => CELLS[k](c, rs, state.columns.includes(k) ? "" : " off"))}
    <td class="c-actions"><div class="actions"><${RowAction} c=${c} /></div></td></tr>`;
}

function selectPage(on) {
  for (const c of pageOf(visible()).shown) on ? state.selected.add(c.vmid) : state.selected.delete(c.vmid);
  update();
}

function Table() {
  const shown = state.data ? pageOf(visible()).shown : [];
  const cls = [sized() && "sized", state.selecting && "selecting"].filter(Boolean).join(" ");
  return html`<div class="tablewrap"><table class=${cls || undefined} style=${sized() ? `--tw:${tableWidth()}px` : undefined}>
    <thead><tr>
      <th class="c-select"><input type="checkbox" id="selall" aria-label="Select all" checked=${shown.length > 0 && shown.every(c => state.selected.has(c.vmid))} onChange=${e => selectPage(e.target.checked)} /></th>
      ${state.columns.map(k => html`<${SortHeader} key=${k} k=${k} />`)}<th class="c-actions" data-col="actions"></th>
    </tr></thead>
    <tbody id="rows">${!state.data ? null : shown.length ? shown.map(c => html`<${Row} key=${c.vmid} c=${c} />`)
      : html`<tr class="empty"><td colspan=${state.columns.length + 2}><${Empty} /></td></tr>`}</tbody>
  </table></div>`;
}

function goPage(delta) {
  state.page += delta;
  update();
  scrollTo({ top: 0, behavior: "smooth" });
}

function Pager() {
  const d = state.data, rows = d ? visible() : [];
  const { start, shown, pages } = pageOf(rows);
  const total = d?.containers.length;
  const filtered = rows.length < total ? ` (${total - rows.length} filtered out)` : "";
  // An empty search already explains itself in the list.
  if (d && !rows.length && state.q.trim()) return null;
  if (narrow()) {
    const more = rows.length - shown.length;
    return html`<div class="pager">
      <span class="muted small" id="pageinfo">${!d ? "" : rows.length ? `${shown.length} of ${rows.length}${filtered}` : `0 of ${total} match`}</span>
      ${more > 0 && html`<button id="more" onClick=${() => { state.showCount += SHOW_STEP; update(); }}>Show ${Math.min(more, SHOW_STEP)} more</button>`}
    </div>`;
  }
  const info = !d ? "" : rows.length ? `Showing ${start + 1}–${start + shown.length} of ${rows.length}${filtered}` : `0 of ${total} containers match`;
  return html`<div class="pager">
    <span class="muted small" id="pageinfo">${info}</span>
    <div class="actions">
      <label class="muted small" for="pagesize">Per page</label>
      <select id="pagesize" onChange=${e => { state.pageSize = Number(e.target.value); store("pageSize", state.pageSize); state.page = 1; update(); }}>${[[10, "10"], [25, "25"], [50, "50"], [0, "All"]].map(([v, label]) => html`<option key=${v} value=${v} selected=${Number(state.pageSize) === v}>${label}</option>`)}</select>
      <button id="prev" disabled=${!!d && state.page <= 1} onClick=${() => goPage(-1)}>‹ Prev</button>
      <span class="small" id="pagenum">${d ? `Page ${state.page} of ${pages}` : ""}</span>
      <button id="next" disabled=${!!d && state.page >= pages} onClick=${() => goPage(1)}>Next ›</button>
    </div>
  </div>`;
}

function bulkUpdate(kind) {
  const ids = state.data.containers.filter(c => state.selected.has(c.vmid) && c.status === "running" && !c.job && (kind === "os" ? c.pkgmgr : canAppUpdate(c))).map(c => c.vmid);
  if (!ids.length) return alert("None of the selected containers can run that update.");
  startUpdate(kind, ids);
}

async function bulkAuto() {
  const ids = [...state.selected];
  if (!ids.length) return;
  const cs = state.data.containers.filter(c => state.selected.has(c.vmid));
  const r = await openDialog("auto", { count: ids.length, cs });
  if (r) await attempt(() => setAutoPolicy(ids, r.policy, r.rollback));
}

function clearSelection() {
  state.selected.clear();
  state.selecting = false;
  update();
}

// While selecting on a phone the bar stays up, even with nothing picked yet.
function Bulk() {
  const n = state.selected.size;
  return html`<div class="bulk${n > 0 || state.selecting ? " show" : ""}" id="bulk">
    <span id="bulkcount">${state.data ? `${n} selected` : ""}</span>
    <label class="check"><input type="checkbox" id="bulksnap" checked=${state.bulkSnapshot} onChange=${e => { state.bulkSnapshot = e.target.checked; update(); }} /> Snapshot first</label>
    <button id="bulkapp" class="primary" disabled=${!n} onClick=${() => bulkUpdate("app")}>Update apps</button>
    <button id="bulkos" disabled=${!n} onClick=${() => bulkUpdate("os")}>Update packages</button>
    <button id="bulkauto" disabled=${!n} onClick=${bulkAuto}>Automatic updates</button>
    <button id="bulkclear" onClick=${clearSelection}>${state.selecting ? "Done" : "Clear"}</button>
  </div>`;
}

// Phones put the toolbar (search, filters, Update all) first, then Guests | Nodes.
const Guests = () => narrow() ? html`
  <${Toolbar} />
  <div class="viewbar"><${ViewSwitch} compact /></div>
  <${Stats} />` : html`
  <${Stats} />
  <${Toolbar} />`;

// The Nodes view keeps the same toolbar (search filters the nodes), so the page
// doesn't jump when switching.
export const Dashboard = () => state.view === "nodes" ? html`<main>
  ${narrow() ? html`<${Toolbar} /><div class="viewbar"><${ViewSwitch} compact /></div>`
    : html`<div class="pills viewonly"><${ViewSwitch} /></div><${Toolbar} />`}
  <${NodeList} />
</main>` : html`<main>
  <${Guests} />
  <${Batch} />
  <${Table} />
  <${Pager} />
</main>
<${Bulk} />
<${PkgPop} />`;
