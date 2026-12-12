// The toolbar above the table: type pills, view switch, stats, scan status, search and the filter sheet.
import { ago, appPending, COLUMNS, guestCounts, html, Icon, isUnknown, narrow, needsUpdate, osPending, post, problem, state, until, update, useLayoutEffect, useRef } from "./core.js";
import { attempt, openDialog, refresh } from "./actions.js";
import { DIALOGS, Modal, openUpdateAll } from "./dialogs.js";
import { nodeNeeds } from "./nodes.js";
import { activeSort, bothTypes, ofType, filtersOn, resetFilters, setFilter, setGuestType, setSearch, setSort, setView, SORTS, toggleSetting } from "./filters.js";
import { colLabel, ColumnPicker } from "./columns.js";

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

// A segmented control, only when the cluster has both containers and VMs.
function TypeFilter({ cs }) {
  const n = guestCounts(cs);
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
  const n = guestCounts(cs);
  const attn = ns.some(nodeNeeds);
  const seg = (key, on, label, count, click, extra) => html`<button key=${key} type="button" id=${`view-${key}`} class=${on ? "on" : undefined} aria-pressed=${String(on)}
    onClick=${click}>${label}<b>${count}</b>${extra}</button>`;
  return html`<div class="typeseg viewseg" role="group" aria-label="Show guests or Proxmox nodes">
    ${split ? GUEST_TYPES.map(([t, label]) => seg(t, guests && state.guestType === t, label, n[t], () => setGuestType(t)))
      : seg("guests", guests, "Guests", cs.filter(ofType).length, () => setView("guests"))}
    ${seg("nodes", !guests, "Nodes", ns.length, () => setView("nodes"), attn && html`<span class="attn" title="A node needs attention" aria-label="needs attention"></span>`)}
  </div>`;
}

export function Stats() {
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

// Changes apply as they're made; Done only closes the sheet.
function FilterSheet() {
  const s = activeSort(), cs = state.data?.containers || [];
  return html`<${Modal} id="filters" onOk=${close => close(true)}>
    <h3>Filter and sort</h3>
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
    <div class="actions end mt-l">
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

// On phones the scan line only shows while there's news: a scan running or an
// error. The rest of the time it's in the connection menu.
const scanNews = () => !!(state.error || state.data?.scan.running || state.data?.scan.error);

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

// Phones: Scan now as an icon beside Update all; it turns while a scan runs.
function RefreshButton() {
  const s = state.data?.scan, running = !!s?.running;
  const label = running ? (s.progress?.total ? `Scanning ${s.progress.done} of ${s.progress.total}` : "Scanning") : "Scan all guests now";
  return html`<button type="button" id="refreshbtn" class="only-mobile tbtn${running ? " spinning" : ""}" aria-label=${label} title=${label} disabled=${!state.data || running} onClick=${scanNow}>
    <${Icon}><path d="M21 12a9 9 0 1 1-2.64-6.36"/><path d="M21 4v5h-5"/><//></button>`;
}

const searching = () => narrow() && (state.searchOpen || !!state.q);

export const Toolbar = () => html`<div class=${`toolbar${searching() ? " searching" : ""}`}>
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
