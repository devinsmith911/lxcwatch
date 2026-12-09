// The container details panel in the drawer.
import { AUTO_POLICIES, Ext, Icon, KIND_LABEL, diskLow, fmtKB, STEP_BADGE, api, canAppUpdate, isVM, duration, fmtWhen, html, jobBadge, pkgChange, post, retired, sharedPrefix, state, update } from "./core.js";
import { attempt, openDetails, openJob, refresh, runJob, setAutoPolicy, startUpdate } from "./actions.js";
import { openReleaseUpgrade, openSettings, openSnapshot } from "./dialogs.js";
import { openShell } from "./shell.js";

const BAD_BOX = "border-color:color-mix(in srgb, var(--bad) 35%, var(--border));background:color-mix(in srgb, var(--bad) 6%, var(--panel))";
const when = t => new Date(t * 1000).toLocaleString();

// A row of labelled facts at the top of a details panel.
export function Facts({ items }) {
  const shown = items.filter(Boolean);
  if (!shown.length) return null;
  return html`<dl class="facts">${shown.map(([k, v]) => html`<div key=${k}><dt>${k}</dt><dd>${v}</dd></div>`)}</dl>`;
}

export const fmtStarted = t => new Date(t * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" });

// When the container last started, and whether the last job did that.
function Uptime({ c }) {
  const os = c.os && ["OS", c.os];
  if (c.status !== "running") return html`<${Facts} items=${[["Status", c.status], diskFact(c.disk), os]} />`;
  if (!c.started_at) return html`<${Facts} items=${[diskFact(c.disk), os]} />`;
  const j = c.last_job;
  // A restart during (or just after) the job's run counts as caused by it.
  const byJob = j && c.started_at >= j.created_at - 5 && c.started_at <= (j.finished_at || Date.now() / 1000) + 120;
  return html`<${Facts} items=${[
    ["Uptime", duration(Date.now() / 1000 - c.started_at)],
    // When the last job restarted it, say so: "Restarted … after the package update".
    byJob ? ["Restarted", html`${fmtStarted(c.started_at)}<span class="factsub">${j.kind === "restart" ? "by lxcwatch" : `after the ${KIND_LABEL[j.kind] || j.kind}`}</span>`]
      : ["Started", fmtStarted(c.started_at)],
    diskFact(c.disk),
    os,
  ]} />`;
}

// Space on /, as a Facts tile, and what a full disk means for updates.
export function diskFact(d) {
  if (!d) return null;
  const tone = d.level === "low" ? "bad" : d.level === "warn" ? "warn" : "ok";
  return [d.mount && d.mount !== "/" ? `Disk (${d.mount})` : "Disk", html`<span class="diskfact" id="disk"><span>${fmtKB(d.free_kb)} free <span class="muted">of ${fmtKB(d.total_kb)}</span></span>
    <span class="diskbar" title=${`${d.used_pct}% used`}><span class=${tone} style=${`width:${Math.min(100, Math.max(0, d.used_pct))}%`}></span></span></span>`];
}

export function DiskNote({ d }) {
  if (d?.level !== "low") return null;
  return html`<p class="small err">Disk full: updates are blocked until there's more room. Free some space, then rescan.</p>`;
}

const notesKey = x => `${x.forge}|${x.repo}|${x.installed}|${x.target}`;

async function loadNotes(dr, x) {
  const key = notesKey(x);
  dr.notes[key] = "loading";
  update();
  try {
    const q = new URLSearchParams({ forge: x.forge, repo: x.repo, installed: x.notes_installed || x.installed, target: x.target_tag || x.notes_target || x.target });
    dr.notes[key] = await api(`/api/releases?${q}`);
  } catch (e) {
    dr.notes[key] = { error: e.message };
  }
  update();
}

function ReleaseNotes({ dr, x }) {
  const n = dr.notes[notesKey(x)];
  if (!n) return html`<button class="small" onClick=${() => loadNotes(dr, x)}>What's new since ${x.notes_installed || x.installed}?</button>`;
  if (n === "loading") return html`<div class="whatsnew muted small">Loading releases…</div>`;
  if (n.error) return html`<div class="whatsnew err small">${n.error}</div>`;
  return html`<div class="whatsnew">
    <div class="head small"><b>${n.releases.length} release${n.releases.length === 1 ? "" : "s"} to catch up on${n.complete ? "" : " (older ones not shown)"}</b>${" "}
      ${n.compare_url && html`<${Ext} href=${n.compare_url}>Compare ${n.installed_tag}…${n.target_tag}<//>`}</div>
    ${n.releases.length ? n.releases.map(r => html`<details class="rel" key=${r.tag}>
      <summary><span><b>${r.name}</b>${r.name !== r.tag && html` <span class="muted small">${r.tag}</span>`}</span>${" "}
        <span class="small"><span class="muted">${r.published ? new Date(r.published).toLocaleDateString() : ""}</span> <${Ext} href=${r.url}>open<//></span></summary>
      <pre>${r.notes || "No release notes."}${r.notes_truncated ? "\n…" : ""}</pre></details>`)
      : html`<p class="muted small">No matching releases found.</p>`}</div>`;
}

function Component({ dr, x }) {
  const compose = x.source === "compose";
  const links = [
    x.source === "apt" && html`<span class="muted small">apt package${x.origin ? ` from ${x.origin}` : ""}</span>`,
    compose && html`<span class="muted small"><code>${x.image}</code>${x.container_state && x.container_state !== "running" ? ` · ${x.container_state}` : ""}</span>`,
    x.release_url && html`<${Ext} href=${x.release_url}>Release ${x.target_tag}<//>`,
    x.repo && html`<${Ext} href=${x.releases_url}>All releases<//><${Ext} href=${x.repo_url}>${x.repo}<//>`,
    x.homepage && !(x.repo_url && x.homepage.startsWith(x.repo_url)) && html`<${Ext} href=${x.homepage}>Project site<//>`,
    x.package_url && html`<${Ext} href=${x.package_url}>${x.origin} package<//>`,
  ].filter(Boolean);
  const badge = x.state === "outdated" ? html`<span class="badge warn">update</span>` : x.state === "current" ? html`<span class="badge ok">${x.pinned && compose ? "pinned" : "current"}</span>`
    : html`<span class="badge info">${compose && x.state === "untracked" ? "built locally" : x.state}</span>`;
  const target = x.target ?? "?";
  const notes = x.state === "outdated" && x.repo && (!compose || x.target_tag);
  return html`<div class="comp-d"><div class="head"><span><b>${compose ? x.service : x.name}</b> ${badge}</span>${" "}
    <span class="small">installed ${x.installed ?? "?"} · target ${x.release_url ? html`<a href=${x.release_url} target="_blank" rel="noopener">${target}</a>` : target}${
      x.upstream && x.upstream !== x.target && html` · upstream ${x.upstream_url ? html`<a href=${x.upstream_url} target="_blank" rel="noopener">${x.upstream}</a>` : x.upstream}`}</span></div>
    ${links.length > 0 && html`<div class="links">${links}</div>`}
    ${compose && x.state === "unknown" && x.error && html`<div class="err small">${x.error}</div>`}
    ${notes && html`<${ReleaseNotes} dr=${dr} x=${x} />`}</div>`;
}

// ---- Pending packages: what's installed, what replaces it, and from where ----
const CHANGE = {
  new: ["new", "info", "Not installed yet: another update needs it."],
  patch: ["patch", "", "Same upstream version: a packaging, bug or security fix."],
  version: ["new version", "warn", "A newer upstream version."],
};
const PKG_FILTER_AT = 20, PKG_FIRST = 6;

// The new version, with the part it shares with the installed one muted.
function NewVersion({ p }) {
  const n = p.from ? sharedPrefix(p.from, p.to) : 0;
  return html`<span class="same">${p.to.slice(0, n)}</span><b>${p.to.slice(n)}</b>`;
}

function PkgTable({ rows, held }) {
  return html`<div class="pkgt" role="table">
    <div class="pkgr pkgh" role="row"><span role="columnheader">Package</span><span role="columnheader">Installed</span><span class="arrow"></span><span role="columnheader">Available</span><span role="columnheader">Change</span><span role="columnheader">Source</span></div>
    ${rows.map(p => {
      const [label, cls, why] = CHANGE[pkgChange(p)];
      return html`<div key=${p.name} class=${`pkgr${p.security ? " sec" : ""}`} role="row">
        <span class="n" role="cell">${p.name}${p.security && html` <span class="badge bad">security</span>`}${held && html` <span class="badge">held</span>`}</span>
        <span class="i" role="cell">${p.from || html`<span class="muted">—</span>`}</span>
        <span class="arrow" aria-hidden="true">→</span>
        <span class="a" role="cell"><${NewVersion} p=${p} /></span>
        <span class="k" role="cell"><span class=${`badge ${cls}`} title=${why}>${label}</span></span>
        <span class="s muted" role="cell">${p.source || ""}</span></div>`;
    })}</div>`;
}

export function Packages({ dr, c }) {
  const rank = p => (p.security ? 0 : 2) + (p.from ? 0 : 1);
  let rows = [...c.packages].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
  const q = (dr.pkgFilter || "").trim().toLowerCase();
  if (q) rows = rows.filter(p => p.name.toLowerCase().includes(q) || (p.source || "").toLowerCase().includes(q));
  // Long lists start short: security updates come first, so they're in view.
  const all = dr.pkgAll || q || rows.length <= PKG_FIRST + 2;
  const counts = ["version", "new"].map(k => [k, c.packages.filter(p => pkgChange(p) === k).length]).filter(([, n]) => n);
  return html`
    <div class="pkgsum small">
      ${c.pkg_security > 0 && html`<span class="badge bad">${c.pkg_security} security</span>`}
      ${counts.map(([k, n]) => html`<span class=${`badge ${CHANGE[k][1]}`} key=${k}>${n} ${CHANGE[k][0]}</span>`)}
      <span class="spacer"></span>
      ${all && c.packages.length > PKG_FILTER_AT && html`<input type="search" placeholder="Filter packages" aria-label="Filter packages" value=${dr.pkgFilter || ""}
        onInput=${e => { dr.pkgFilter = e.target.value; update(); }} />`}
    </div>
    ${rows.length ? html`<${PkgTable} rows=${all ? rows : rows.slice(0, PKG_FIRST)} />` : html`<p class="muted small">No packages match “${dr.pkgFilter}”.</p>`}
    ${!all && html`<button class="showall" onClick=${() => { dr.pkgAll = true; update(); }}>Show all ${rows.length} packages</button>`}`;
}

// Docker compose apps, one block per project.
function ComposeApps({ dr, c }) {
  return (c.compose || []).map(p => {
    const xs = c.components.filter(x => x.source === "compose" && x.project === p.name);
    return html`<div key=${p.name} class="compose"><div class="sectionhead small"><span><b>${p.name}</b> <span class="muted">docker compose · <code>${p.working_dir}</code></span></span></div>
      <div class="list">${xs.map(x => html`<${Component} key=${x.name} dr=${dr} x=${x} />`)}</div></div>`;
  });
}

function Stale({ c }) {
  const repos = c.pkg_refresh_errors || [];
  return html`<div class="whatsnew small" style=${BAD_BOX}>
    <b>${repos.length ? `${repos.length === 1 ? "A package source" : `${repos.length} package sources`} couldn't be refreshed` : "The package lists couldn't be refreshed"}</b>, so the container may have updates that aren't listed here.
    ${repos.length > 0 && html`<div class="list" style="margin-top:6px">${repos.map(r => html`<div key=${r.repo}><code>${r.repo}</code><span class="badge bad">${r.reason}</span></div>`)}</div>`}
    ${repos.some(r => r.reason === "signature check failed") && html`<div class="muted" style="margin-top:6px">A failed signature check usually means the repo's signing key changed or uses SHA1, which current Debian rejects. Download the vendor's current key over the keyring file the source's <code>signed-by</code> points to.</div>`}
    ${c.pkg_warnings?.length > 0 && html`<details style="margin-top:6px"><summary class="muted">apt output</summary><pre class="log" style="max-height:200px">${c.pkg_warnings.join("\n")}</pre></details>`}
  </div>`;
}

async function clearFailures(e, vmid) {
  const btn = e.currentTarget;
  if (!confirm(`Dismiss the failure flag in CT ${vmid}? The install log stays.`)) return;
  btn.disabled = true;
  try { await post(`/api/containers/${vmid}/clear-failures`); await refresh(); }
  catch (err) { alert(err.message); }
  btn.disabled = false;
}

function Failure({ c, f }) {
  return html`<div class="whatsnew small" style=${f.superseded ? "" : BAD_BOX}>
    <div class="head"><b>A community-script failed in this container${f.code != null ? ` (exit ${f.code})` : ""}${f.at ? `, ${when(f.at)}` : ""}</b>${" "}
      <button disabled=${!!c.job} onClick=${e => clearFailures(e, c.vmid)}>Dismiss</button></div>
    <div class="muted">${f.superseded && html`<span class="badge ok">resolved</span> A later run succeeded, so this is no longer flagged as a problem. `}Left behind as <code>/root/${f.file}</code>. A successful app update clears it too.</div>
    ${f.errinfo.length > 0 && html`<pre class="log" style="margin-top:8px;max-height:240px">${f.errinfo.join("\n")}</pre>`}
  </div>`;
}

function AutoPanel({ c }) {
  const a = c.auto || { policy: "off" }, g = state.data.auto || {};
  const setPolicy = k => attempt(() => setAutoPolicy([c.vmid], k, c.auto?.rollback || false));
  const setRollback = on => attempt(() => setAutoPolicy([c.vmid], c.auto.policy, on));
  const resume = () => attempt(() => post(`/api/containers/${c.vmid}/auto/resume`).then(refresh));
  let note = null;
  if (a.paused) {
    note = html`<div class="whatsnew small" style=${BAD_BOX}>
      <div class="head"><span><b>Paused</b>: ${a.paused_reason || "an automatic update failed"}. A successful manual update resumes it too.</span>${" "}
        <button onClick=${resume}>Resume</button></div></div>`;
  } else if (a.policy !== "off" && !g.enabled) {
    note = html`<p class="muted small">Automatic updates are turned off in <a href="#" onClick=${e => { e.preventDefault(); openSettings(); }}>Settings</a>, so nothing runs yet.</p>`;
  } else if (a.policy !== "off" && g.next_at) {
    note = html`<p class="muted small">Next window: ${fmtWhen(g.next_at)}${c.lxcwatch_host ? ". lxcwatch runs in this container: its own package and restarts are left to you." : ""}</p>`;
  }
  return html`<div class="autobox">
    <div class="seg wide" role="group" aria-label="Automatic updates">${AUTO_POLICIES.map(([k, short, , desc]) => html`<button key=${k} class=${a.policy === k ? "on" : ""} title=${desc} onClick=${() => setPolicy(k)}>${short}</button>`)}</div>
    ${a.policy !== "off"
      ? html`<label class="check small"><input type="checkbox" checked=${!!a.rollback} onChange=${e => setRollback(e.target.checked)} /> Roll back to the snapshot if an update fails</label>${note}`
      : html`<p class="muted small">${AUTO_POLICIES[0][3]}</p>`}
    ${a.last && html`<p class="small">Last automatic run: <span class="badge ${STEP_BADGE[a.last.status] || ""}">${a.last.status}</span>${a.last.note && html` <span class="muted">${a.last.note}</span>`}</p>`}
  </div>`;
}

function rollBack(vmid, name) {
  if (!confirm(`Roll CT ${vmid} back to ${name}? Everything changed since that snapshot is lost. The container is restarted if it was running.`)) return;
  runJob(`/api/containers/${vmid}/snapshots/${encodeURIComponent(name)}/rollback`, vmid);
}

async function deleteSnapshot(e, vmid, name) {
  const btn = e.currentTarget;
  if (!confirm(`Delete snapshot ${name} of CT ${vmid}?`)) return;
  btn.disabled = true;
  try { await api(`/api/containers/${vmid}/snapshots/${encodeURIComponent(name)}`, { method: "DELETE" }); openDetails(vmid); }
  catch (err) { alert(err.message); btn.disabled = false; }
}

function Snapshots({ dr, c }) {
  const s = dr.snaps;
  if (!s) return html`<p class="muted">Loading…</p>`;
  if (s.status === "rejected") return html`<p class="err">${s.reason.message}</p>`;
  if (!s.value.length) return html`<p class="muted">No snapshots.</p>`;
  return html`<div class="list">${s.value.map(x => html`<div key=${x.name}><span>${x.name} <span class="muted small">${x.snaptime ? when(x.snaptime) : ""} ${x.description || ""}</span></span>${" "}
    <span class="actions"><button disabled=${!!c.job} onClick=${() => rollBack(c.vmid, x.name)}>Roll back</button><button class="danger" disabled=${!!c.job} onClick=${e => deleteSnapshot(e, c.vmid, x.name)}>Delete</button></span></div>`)}</div>`;
}

// ---- History: jobs, and what each changed, plus changes made outside lxcwatch ----
const changeText = x => x.kind === "release" ? `${x.old} → ${x.new}` : `${x.name} ${x.old ?? "(new)"} → ${x.new}`;

function ChangeList({ xs }) {
  const pkgs = xs.filter(x => x.kind === "package"), main = xs.filter(x => x.kind !== "package");
  return html`${main.map((x, i) => html`<div key=${i} class="chg">${changeText(x)}</div>`)}
    ${pkgs.length > 0 && html`<details class="chgpkgs"><summary>${pkgs.length} package${pkgs.length === 1 ? "" : "s"}</summary>
      <div class="chgrows">${pkgs.map(x => html`<div key=${x.name}><span>${x.name}</span> <span class="muted">${x.old ?? "new"} →</span> ${x.new}</div>`)}</div></details>`}`;
}

// One timeline, newest first: each job with what it changed, and the changes a
// scan found with no job behind them (someone updated by hand).
function timeline(jobs, changes) {
  const byJob = {}, loose = {};
  for (const x of changes) {
    if (x.job) (byJob[x.job] ||= []).push(x);
    else (loose[x.at] ||= []).push(x);
  }
  const items = jobs.map(j => ({ at: j.created_at, job: j, xs: byJob[j.id] || [] }));
  for (const [at, xs] of Object.entries(loose)) items.push({ at: Number(at), job: null, xs });
  return items.sort((a, b) => b.at - a.at);
}

const HISTORY_FIRST = 8;

function History({ dr, c }) {
  const j = dr.jobs, ch = dr.changes;
  if (j?.status !== "fulfilled") return html`<p class="muted">Loading…</p>`;
  const items = timeline(j.value, ch?.status === "fulfilled" ? ch.value : []);
  if (!items.length) return html`<p class="muted">Nothing yet. Updates show here with the versions they changed.</p>`;
  const shown = dr.histAll ? items : items.slice(0, HISTORY_FIRST);
  return html`<div class="list history">${shown.map(({ at, job: x, xs }) => html`<div class="hrow" key=${x ? x.id : `scan-${at}`}>
      <div class="hhead"><span>${x ? KIND_LABEL[x.kind] || x.kind : html`<span title="A scan found these versions changed, with no lxcwatch job behind them">changed outside lxcwatch</span>`}${x?.auto && html` <span class="badge" title="Started by automatic updates">auto</span>`}<span class="muted small jobwhen">${when(at)}</span></span>${" "}
        ${x && html`<span class="actions"><span class="badge ${jobBadge(x.status)}">${x.status}${x.rc != null && x.rc !== 0 ? ` (${x.rc})` : ""}</span><button onClick=${() => openJob(x.id, c.vmid)}>Log</button></span>`}</div>
      ${xs.length > 0 && html`<div class="hchanges small"><${ChangeList} xs=${xs} /></div>`}
    </div>`)}</div>
    ${items.length > shown.length && html`<button class="showall" onClick=${() => { dr.histAll = true; update(); }}>Show all ${items.length}</button>`}`;
}

async function rescan(c) {
  c.scanning = true;
  update();
  await attempt(() => post(`/api/containers/${c.vmid}/scan`));
  refresh();
}

function restart(vmid) {
  const c = state.data.containers.find(x => x.vmid === vmid);
  if (!confirm(`Restart ${isVM(c) ? "VM" : "CT"} ${vmid}? Its services will be briefly unavailable.`)) return;
  runJob(`/api/containers/${vmid}/restart`, vmid);
}

// The buttons, pinned to the bottom of the panel on phones (drawer.js places
// them). Only the most useful one is primary: the app update, else the package
// update, else a restart when one is needed. An update restarts the container
// itself when needed, so Restart only joins them when it's the main action.
// While a job runs, its log replaces the update buttons. The rest is under More.
export function DetailsActions({ dr }) {
  const c = state.data.containers.find(x => x.vmid === dr.vmid);
  if (!c) return null;
  const running = c.status === "running", busy = !!c.job;
  const full = diskLow(c), fullWhy = full ? `Only ${fmtKB(c.disk.free_kb)} free on ${c.disk.mount || "/"}: free some space, then rescan` : undefined;
  const main = full ? null : c.outdated && canAppUpdate(c) ? "app" : c.pkg_count && c.pkgmgr ? "os" : c.restart_needed ? "restart" : null;
  const cls = k => main === k ? "primary" : "";
  const shell = state.data.shell && !isVM(c);
  const restartBtn = html`<button disabled=${!running || busy} class=${cls("restart")} onClick=${() => restart(c.vmid)}>Restart</button>`;
  const restartOut = main === "restart" && !busy;
  return html`<div class="dactions">
      ${busy ? html`<button class="primary" data-job=${c.job} onClick=${() => openJob(c.job, c.vmid)}>Live log</button>` : html`
        ${canAppUpdate(c) && html`<button disabled=${!running || full} title=${fullWhy} class=${cls("app")} onClick=${() => startUpdate("app", [c.vmid])}>Update app</button>`}
        ${c.pkgmgr && html`<button disabled=${!running || full} title=${fullWhy} class=${cls("os")} onClick=${() => startUpdate("os", [c.vmid])}>Update packages</button>`}
        ${restartOut && restartBtn}`}
      <details class="more" id="dmore">
        <summary class="morebtn" aria-label="More actions" title="More actions"><${Icon}><circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/><//><span class="hlabel">More</span></summary>
        <div class="pop" onClick=${e => { if (e.target.closest("button")) e.currentTarget.parentNode.open = false; }}>
          ${!restartOut && restartBtn}
          <button disabled=${c.scanning || !running} onClick=${() => rescan(c)}>${c.scanning ? "Scanning…" : "Rescan"}</button>
          ${shell && html`<button disabled=${!running} title=${running ? "Open a root shell in this container" : "Start the container first"} onClick=${() => openShell(c.vmid)}>Shell</button>`}
        </div>
      </details>
    </div>`;
}

export function Details({ dr }) {
  const c = state.data.containers.find(x => x.vmid === dr.vmid);
  if (!c) return null;
  const running = c.status === "running", busy = !!c.job;
  const missing = c.components.filter(x => x.missing_version);
  const own = c.components.filter(x => x.source !== "compose");
  return html`
    <${Uptime} c=${c} />
    <${DiskNote} d=${c.disk} />
    ${c.error && html`<p class="err">${c.error}</p>`}
    <h3>App versions</h3>
    ${c.script && html`<div class="links">
      ${c.script_page && html`<${Ext} href=${c.script_page}>community-scripts page<//>`}
      <${Ext} href=${c.script_url}>ct/${c.script}.sh<//></div>`}
    ${own.length ? html`<div class="list">${own.map(x => html`<${Component} key=${x.name} dr=${dr} x=${x} />`)}</div>` : !c.compose?.length && html`<p class="muted">No tracked app versions.</p>`}
    <${ComposeApps} dr=${dr} c=${c} />
    ${retired(c) && html`<div class="whatsnew small" style=${BAD_BOX}>
      <b>The ${c.script} script was retired by community-scripts.</b> ${c.script_state.message || ""}
      <div class="muted" style="margin-top:4px">If it was replaced by another script, its update may ask a question before switching over (Jellyseerr and Overseerr ask to migrate to Seerr). lxcwatch can't answer prompts, so run <code>update</code> once yourself in the container's console, then rescan.</div></div>`}
    ${missing.length > 0 && html`<p class="whatsnew small">${missing.map((x, i) => html`${i > 0 && " "}<b>${x.name}</b> has no version file (<code>${x.version_file}</code>) yet, so lxcwatch can't tell which version is installed. This is normal right after a script migration. The next app update installs the latest release and records it.`)}</p>`}
    ${(c.failures || []).map(f => html`<${Failure} key=${f.file} c=${c} f=${f} />`)}
    ${c.restart_needed && html`<p class="whatsnew small"><b>Restart needed.</b>${" "}
      ${c.kernel_installed && html`Kernel ${c.kernel_installed} is installed, but the VM is still running ${c.kernel}.${" "}`}
      ${c.stale_procs.length ? html`These are still running code that an update replaced: <code>${c.stale_procs.join(", ")}</code>` : !c.kernel_installed && `The ${isVM(c) ? "VM" : "container"} reports that it needs a reboot.`}</p>`}
    ${c.release && html`<h3>Release upgrade</h3><div class="whatsnew small"><div class="head">
      <span><b>Debian ${c.release.current} (${c.release.from}) → ${c.release.target} (${c.release.to})</b> is available${c.release.target < c.release.stable ? `, one step towards Debian ${c.release.stable}` : ""}.</span>${" "}
      <button class="primary" disabled=${!running || busy} onClick=${() => openReleaseUpgrade(c)}>Upgrade to Debian ${c.release.target}</button></div>
      <div class="muted" style="margin-top:4px">Runs pre-checks first. Switches the official Debian sources, upgrades every package and restarts the container.</div></div>`}
    <h3>Pending packages (${c.pkg_count})</h3>
    ${c.pkg_stale && html`<${Stale} c=${c} />`}
    ${c.packages.length ? html`<${Packages} dr=${dr} c=${c} />` : html`<p class="muted">No pending packages.</p>`}
    ${c.held_upgrades?.length > 0 && html`<p class="small muted" style="margin:12px 0 6px"><b>Held back (${c.held_upgrades.length}).</b> These have newer versions but are held with <code>apt-mark hold</code>, so updates leave them alone.</p>
      <${PkgTable} rows=${c.held_upgrades} held />`}
    <h3>Automatic updates</h3>
    <${AutoPanel} c=${c} />
    <div class="sectionhead"><h3>Snapshots</h3><button disabled=${busy} onClick=${() => openSnapshot(c)}>Take snapshot</button></div>
    <${Snapshots} dr=${dr} c=${c} />
    <h3>History</h3>
    <${History} dr=${dr} c=${c} />`;
}
