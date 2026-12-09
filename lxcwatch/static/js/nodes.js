// The Proxmox nodes' own updates: the Nodes view (a card per node) and a panel
// per node. Nodes are only ever updated by hand, never
// by Update all or automatic updates, and lxcwatch never reboots them.
import { duration, html, narrow, pveLabel, jobBadge, plural, post, state, update } from "./core.js";
import { attempt, nodeOf, openJob, openNode, refresh, updateNode } from "./actions.js";
import { DIALOGS, Modal } from "./dialogs.js";
import { searchTerms, setSearch } from "./table.js";
import { DiskNote, Facts, Packages, diskFact, fmtStarted } from "./details.js";

const when = t => new Date(t * 1000).toLocaleString();
const needsAttention = n => n.online && (n.pkg_count > 0 || n.reboot_needed || n.job || n.error);

// What a node needs, in a few words, for the strip and the connection menu.
export function NodeBadges({ n }) {
  if (!n.online) return html`<span class="badge bad">offline</span>`;
  if (n.job) return html`<span class="badge warn">updating…</span>`;
  return html`${n.pkg_count > 0 && html`<span class="badge warn">${plural(n.pkg_count, "update")}</span>`}${n.pkg_security > 0 && html` <span class="badge bad">${n.pkg_security} security</span>`}${n.reboot_needed && html` <span class="badge info">reboot needed</span>`}${n.error && !n.pkg_count && html` <span class="badge bad">scan failed</span>`}`;
}

export const nodeNeeds = n => !n.online || needsAttention(n);

// The Nodes view: a card per node. The card opens the node's panel; its button
// starts an update or shows the one running.
export function NodeList() {
  // Only phones show the search box in this view.
  const ts = narrow() ? searchTerms() : [];
  const all = state.data?.nodes || [];
  const ns = all.filter(n => { const h = [n.name, n.pve, n.kernel, n.os].filter(Boolean).join(" ").toLowerCase(); return ts.every(t => h.includes(t)); });
  if (all.length && !ns.length) return html`<div class="nodegrid" id="nodelist"><div class="nodecard emptysearch" style="cursor:default">
    <span>No nodes match <b>“${state.q.trim()}”</b>.</span><span class="actions"><button type="button" onClick=${() => setSearch("")}>Clear search</button></span></div></div>`;
  return html`<div class="nodegrid" id="nodelist">${ns.map(n => html`<${NodeCard} key=${n.name} n=${n} />`)}</div>`;
}

function NodeCard({ n }) {
  const stop = f => e => { e.stopPropagation(); f(); };
  const tone = !n.online || n.error ? "bad" : n.pkg_security ? "bad" : n.pkg_count || n.reboot_needed ? "warn" : "ok";
  const fine = n.online && !n.job && !n.pkg_count && !n.reboot_needed && !n.error;
  return html`<article class="nodecard" data-node=${n.name} onClick=${() => openNode(n.name)}>
    <div class="nchead"><span class="dot ${tone}"></span><button type="button" class="namebtn">${n.name}</button>
      <span class="muted small">${[pveLabel(n), n.kernel && `kernel ${n.kernel}`].filter(Boolean).join(" · ")}</span></div>
    <div class="ncbadges">${fine ? html`<span class="badge ok">up to date</span>` : html`<${NodeBadges} n=${n} />`}</div>
    <${Facts} items=${[
      n.started_at && ["Uptime", duration(Date.now() / 1000 - n.started_at)],
      diskFact(n.disk),
    ]} />
    ${(n.job || n.pkg_count > 0) && html`<div class="ncact">${n.job
      ? html`<button onClick=${stop(() => openJob(n.job, null, "node", n.name))}>Live log</button>`
      : html`<button class="primary" disabled=${!n.online} onClick=${stop(() => updateNode(n.name))}>Update packages</button>`}</div>`}
  </article>`;
}

async function rescanNode(n) {
  n.scanning = true;
  update();
  await attempt(() => post(`/api/nodes/${encodeURIComponent(n.name)}/scan`));
  refresh();
}

export function NodeActions({ dr }) {
  const n = nodeOf(dr.name);
  if (!n) return null;
  const why = !n.online ? "The node is offline" : undefined;
  return html`<div class="dactions">
    ${n.job ? html`<button class="primary" onClick=${() => openJob(n.job, null, "node", n.name)}>Live log</button>`
      : html`<button class=${n.pkg_count ? "primary" : ""} disabled=${!n.online} title=${why} onClick=${() => updateNode(n.name)}>Update packages</button>`}
    <button disabled=${!n.online || n.scanning || !!n.job} onClick=${() => rescanNode(n)}>${n.scanning ? "Scanning…" : "Rescan"}</button>
  </div>`;
}

function NodeJobs({ dr, n }) {
  if (dr.jobsError) return html`<p class="err">${dr.jobsError}</p>`;
  if (!dr.jobs) return html`<p class="muted">Loading…</p>`;
  if (!dr.jobs.length) return html`<p class="muted">lxcwatch hasn't updated this node yet.</p>`;
  return html`<div class="list">${dr.jobs.map(x => html`<div class="jobrow" key=${x.id}><span>node update${x.changes?.packages ? html` <span class="muted small">· ${plural(x.changes.packages, "package")}</span>` : null}<span class="muted small jobwhen">${when(x.created_at)}</span></span>${" "}
    <span class="actions"><span class="badge ${jobBadge(x.status)}">${x.status}${x.rc != null && x.rc !== 0 ? ` (${x.rc})` : ""}</span><button onClick=${() => openJob(x.id, null, "node", n.name)}>Log</button></span></div>`)}</div>`;
}

export function NodeDetails({ dr }) {
  const n = nodeOf(dr.name);
  if (!n) return null;
  return html`
    ${!n.online && html`<p class="err">The node is offline.</p>`}
    <${Facts} items=${[
      n.started_at && ["Uptime", duration(Date.now() / 1000 - n.started_at)],
      n.started_at && ["Started", fmtStarted(n.started_at)],
      diskFact(n.disk),
      n.os && ["OS", n.os],
    ]} />
    <${DiskNote} d=${n.disk} />
    ${n.error && html`<p class="err small">The last scan failed: ${n.error}</p>`}
    ${n.reboot_needed && html`<p class="whatsnew small"><b>Reboot needed</b>${n.kernel_installed ? html` for kernel <code>${n.kernel_installed}</code>` : null}. lxcwatch never reboots nodes.</p>`}
    <h3>Pending packages (${n.pkg_count})</h3>
    ${n.packages.length ? html`<${Packages} dr=${dr} c=${n} />` : html`<p class="muted">No pending packages.</p>`}
    <p class="muted small">From the package lists Proxmox refreshes once a day. Updating runs <code>apt-get update</code> and <code>apt-get dist-upgrade</code> on the node, the way Proxmox recommends.</p>
    <h3>History</h3>
    <${NodeJobs} dr=${dr} n=${n} />`;
}

// Confirming a node update.
function NodeUpdate({ n }) {
  return html`<${Modal} id="nodedlg" onOk=${close => close(true)}>
    <h3 style="margin-top:0">Update packages on Proxmox node ${n.name}?</h3>
    <p>${n.pkg_count ? `${plural(n.pkg_count, "package")}${n.pkg_security ? ` (${n.pkg_security} security)` : ""} to update.` : "No pending packages were found at the last scan, but the package lists are refreshed first."}</p>
    <ul class="small muted">
      <li>Runs <code>apt-get update</code> and <code>apt-get dist-upgrade</code> on the node.</li>
      <li>Guests keep running. Nothing is rebooted, even when a new kernel is installed.</li>
      <li>lxcwatch holds off starting jobs for this node's guests until it's done.</li>
    </ul>
    <div class="actions" style="justify-content:flex-end">
      <button value="cancel">Cancel</button>
      <button value="ok" class="primary" id="nodego">Update ${n.name}</button>
    </div>
  <//>`;
}
DIALOGS.node = NodeUpdate;
