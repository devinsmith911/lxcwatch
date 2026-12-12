// Column choice, widths and resizing, and the sortable header.
import { COLUMNS, DEFAULT_COLUMNS, html, state, store, trackPointer, update } from "./core.js";
import { activeSort, cycleSort } from "./filters.js";

function setColumns(keys) {
  state.columns = COLUMNS.map(([k]) => k).filter(k => keys.includes(k));
  store("columns", state.columns);
  update();
}

// Which table columns to show, remembered in this browser.
export function ColumnPicker() {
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

export const colLabel = k => COLUMNS.find(([c]) => c === k)[1];

// Column widths. Until the first drag the browser sizes the columns. The first
// drag takes every column's current width, and from then on the table uses those
// fixed widths (desktop only): the actions column gets whatever is left, and the
// table scrolls sideways if the columns add up to more than the page.
const MIN_W = 56, SELECT_W = 40;
// For a column shown after the widths were fixed.
const DEFAULT_W = { container: 200, node: 90, tags: 130, app: 300, packages: 220, auto: 110, uptime: 90, scanned: 100 };
export const sized = () => Object.keys(state.colWidths).length > 0;
const colWidth = k => state.colWidths[k] || DEFAULT_W[k];
export const tableWidth = () => SELECT_W + state.columns.reduce((n, k) => n + colWidth(k), 0) + (state.colWidths.actions || 200);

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
  trackPointer(grip, {
    move: ev => setWidth(k, w0 + ev.clientX - x0),
    done: () => { document.body.classList.remove("resizing"); saveWidths(); },
  });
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

export function SortHeader({ k }) {
  const s = activeSort(), on = s?.key === k;
  return html`<th class="c-${k}" data-col=${k} style=${sized() ? `width:${colWidth(k)}px` : undefined} aria-sort=${on ? (s.dir === "asc" ? "ascending" : "descending") : undefined}>
    <button type="button" class="sorth${on ? " on" : ""}" onClick=${() => cycleSort(k)}>${colLabel(k)}<span class="sortarrow" aria-hidden="true">${on ? (s.dir === "asc" ? "↑" : "↓") : "↕"}</span></button>
    <span class="colgrip" role="separator" aria-orientation="vertical" tabindex="0" aria-label="Resize the ${colLabel(k)} column" title="Drag to resize"
      onPointerDown=${e => startResize(e, k)} onKeyDown=${e => resizeKey(e, k)}></span></th>`;
}
