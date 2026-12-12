// Sorting, searching and filtering the guest list.
import { guestCounts, isUnknown, isVM, narrow, needsUpdate, notScript, problem, SHOW_STEP, state, store, update } from "./core.js";

// How each column sorts: the value to compare, and which way the first click
// goes. null means "nothing to show" and always sorts last, in either direction.
const AUTO_RANK = { security: 1, packages: 2, app: 3 };
const lower = s => s ? s.toLowerCase() : null;
export const SORTS = {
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
export const activeSort = () => state.sort && SORTS[state.sort.key] && (narrow() || state.columns.includes(state.sort.key)) ? state.sort : null;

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

export function setSort(sort) {
  state.sort = sort;
  store("sort", sort);
  state.page = 1;
  update();
}

// Header clicks: first direction, then the other, then back to the usual order.
export function cycleSort(key) {
  const first = SORTS[key][1], cur = activeSort();
  if (cur?.key !== key) setSort({ key, dir: first });
  else if (cur.dir === first) setSort({ key, dir: first === "asc" ? "desc" : "asc" });
  else setSort(null);
}

// Everything a search can match: each word typed has to appear somewhere.
// Kept per record; a poll that changes anything brings new records.
const hays = new WeakMap();
function haystack(c) {
  let h = hays.get(c);
  if (h === undefined) {
    h = [c.vmid, c.name, c.node, ...c.tags, c.script, c.os, isVM(c) ? "vm" : "ct lxc",
      ...c.components.map(x => x.name), ...(c.compose || []).map(p => p.name)].filter(Boolean).join(" ").toLowerCase();
    hays.set(c, h);
  }
  return h;
}
export const searchTerms = () => state.q.toLowerCase().split(/\s+/).filter(Boolean);
export const matches = (c, ts) => { const h = haystack(c); return ts.every(t => h.includes(t)); };

// Only while the LXC/VM switch is shown: a remembered "VMs" mustn't empty a cluster without VMs.
export const bothTypes = () => { const n = guestCounts(state.data?.containers || []); return n.qemu > 0 && n.lxc > 0; };
export const ofType = c => state.guestType === "all" || !bothTypes() || (c.type || "lxc") === state.guestType;

// The filters other than the search box, so an empty result can say what's hiding matches.
export const narrowed = () => state.filter !== "all" || state.hideStopped || state.hideNonScript || (bothTypes() && state.guestType !== "all");

// The filtered, sorted rows. Every render asks, so the last answer is kept
// until the data or a setting it depends on changes.
let shown = { key: null, rows: [] };
export function visible() {
  const cs = state.data.containers, s = activeSort();
  const key = [state.q, state.filter, state.hideStopped, state.hideNonScript, state.guestType, s?.key, s?.dir].join("\0");
  if (shown.cs === cs && shown.key === key) return shown.rows;
  const ts = searchTerms();
  const rows = sorted(state.data.containers.filter(c => {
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
  shown = { cs, key, rows };
  return rows;
}

// The rows on the current page, keeping the page number in range. Phones have
// no pages: the first showCount rows, and a "Show more" button.
export function pageOf(rows) {
  if (narrow()) return { start: 0, pages: 1, shown: rows.slice(0, state.showCount) };
  const size = Number(state.pageSize) || rows.length || 1;
  const pages = Math.max(1, Math.ceil(rows.length / size));
  state.page = Math.min(Math.max(1, state.page), pages);
  const start = (state.page - 1) * size;
  return { start, pages, shown: rows.slice(start, start + size) };
}

export function setFilter(f) {
  state.filter = state.filter === f ? "all" : f;
  state.page = 1;
  update();
}

// A new view starts at the top, so the toolbar (search, filters, Update all)
// isn't left scrolled away under the header.
export function setView(v) {
  state.view = v;
  store("view", v);
  update();
  scrollTo({ top: 0 });
}

export function setGuestType(t) {
  setView("guests");
  state.guestType = t;
  store("guestType", t);
  state.page = 1;
  update();
}

export function toggleSetting(key) {
  return e => { state[key] = e.target.checked; store(key, state[key]); state.page = 1; update(); };
}

// ---- Phones: filters and sorting in a sheet, so the list starts higher ----
export const filtersOn = () => state.hideStopped || state.hideNonScript || !!activeSort() || (bothTypes() && state.guestType !== "all");

export function resetFilters() {
  state.hideStopped = state.hideNonScript = false;
  store("hideStopped", false);
  store("hideNonScript", false);
  setGuestType("all");
  setSort(null);
}

export function setSearch(q) {
  state.q = q;
  state.page = 1;
  state.showCount = SHOW_STEP;
  update();
}

export function clearNarrowing() {
  state.filter = "all";
  state.hideStopped = state.hideNonScript = false;
  store("hideStopped", false);
  store("hideNonScript", false);
  setGuestType("all");
}
