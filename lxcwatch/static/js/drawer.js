// The side drawer and what it can show: job logs and recent activity. details.js has the third.
import { Icon, KIND_LABEL, duration, html, jobBadge, state, trackPointer, update, useEffect, useRef, useState } from "./core.js";
import { closeDrawer, openActivity, openDetails, openJob, openNode, refresh } from "./actions.js";
import { Details, DetailsActions } from "./details.js";
import { NodeActions, NodeDetails } from "./nodes.js";

// ---- Job log: streamed straight into the <pre>, since logs can be long ----
// Lines arriving together are added once per frame. A reconnect replays the
// log from the start, so each (re)connection starts with an empty <pre>.
function JobLog({ dr }) {
  const [status, setStatus] = useState({ text: "connecting…", cls: "warn" });
  const pre = useRef();
  useEffect(() => {
    const es = new EventSource(`/api/jobs/${encodeURIComponent(dr.id)}/stream`);
    let lines = [], frame = 0;
    const flush = () => {
      frame = 0;
      const el = pre.current;
      if (!el || !lines.length) return;
      const stick = el.scrollTop + el.clientHeight >= el.scrollHeight - 20;
      el.append(lines.join("\n") + "\n");
      lines = [];
      if (stick) el.scrollTop = el.scrollHeight;
    };
    const stop = () => { es.close(); cancelAnimationFrame(frame); };
    dr.stop = stop;
    es.onopen = () => {
      lines = [];
      pre.current?.replaceChildren();
      setStatus(s => ({ ...s, text: "running" }));
    };
    es.onmessage = ev => {
      lines.push(JSON.parse(ev.data));
      if (!frame) frame = requestAnimationFrame(flush);
    };
    es.addEventListener("done", ev => {
      const r = JSON.parse(ev.data);
      flush();
      setStatus({ text: r.status + (r.rc != null && r.rc !== 0 ? ` (exit ${r.rc})` : ""), cls: r.status === "success" ? "ok" : "bad" });
      stop();
      refresh();
    });
    es.onerror = () => { if (es.readyState === EventSource.CLOSED) setStatus(s => ({ ...s, text: "disconnected" })); };
    return stop;
  }, []);
  return html`<div class="actions mb"><span id="jstatus" class="badge ${status.cls}">${status.text}</span>
      ${dr.from === "activity" ? html`<button onClick=${openActivity}>Back to activity</button>`
        : dr.node ? html`<button onClick=${() => openNode(dr.node)}>Back to node</button>`
        : dr.vmid ? html`<button onClick=${() => openDetails(dr.vmid)}>Back to guest</button>` : null}</div>
    <pre class="log" id="jlog" ref=${pre}></pre>`;
}

// ---- Activity: recent jobs across all containers ----
const JOB_FILTERS = { all: "All", running: "Running", success: "Succeeded", failed: "Failed" };
const isActive = j => ["queued", "running"].includes(j.status);
const jobMatches = (j, f) => f === "all" || (f === "running" ? isActive(j) : j.status === f);

function setJobFilter(dr, f) {
  dr.filter = state.activityFilter = f;
  update();
}

// What a job changed, in a line: app and release versions in full, packages as a count.
function changed(ch) {
  if (!ch) return "";
  const parts = ch.items.map(x => x.kind === "release" ? `${x.old} → ${x.new}` : `${x.name} ${x.old ?? "(new)"} → ${x.new}`);
  if (ch.packages) parts.push(`${ch.packages} package${ch.packages === 1 ? "" : "s"}`);
  return parts.join(" · ");
}

function JobRow({ j, name }) {
  const ended = j.finished_at || (isActive(j) ? Date.now() / 1000 : null);
  const node = j.kind === "node", what = changed(j.changes);
  return html`<div class="row">
    <span class="when">${new Date(j.created_at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}</span>
    <span class="what">${node ? html`<button type="button" class="linkbtn" onClick=${() => openNode(j.node)}>${j.node}</button>` : html`<button type="button" class="linkbtn" onClick=${() => openDetails(j.vmid)}>${j.vmid} · ${name || "(removed)"}</button>`}${" "}
      <span class="meta">· ${node ? "Proxmox node update" : KIND_LABEL[j.kind] || j.kind}${j.auto ? " (automatic)" : ""}${ended ? ` · ${duration(ended - j.created_at)}` : ""}</span>
      ${what && html`<div class="meta changed">${what}</div>`}</span>
    <span class="actions"><span class="badge ${jobBadge(j.status)}">${j.status}${j.rc != null && j.rc !== 0 ? ` (${j.rc})` : ""}</span><button onClick=${() => openJob(j.id, node ? null : j.vmid, "activity", node ? j.node : null)}>Log</button></span>
  </div>`;
}

function Activity({ dr }) {
  const names = Object.fromEntries((state.data?.containers || []).map(c => [c.vmid, c.name]));
  const all = dr.jobs || [];
  const rows = all.filter(j => jobMatches(j, dr.filter));
  return html`<div class="actions mb">${Object.entries(JOB_FILTERS).map(([f, label]) => html`
      <label class="toggle chip" key=${f}><input type="radio" name="jobfilter" checked=${dr.filter === f} onChange=${() => setJobFilter(dr, f)} /> ${label} <span class="muted">${all.filter(j => jobMatches(j, f)).length}</span></label>`)}</div>
    ${dr.error ? html`<p class="err">${dr.error}</p>` : !dr.jobs ? html`<p class="muted">Loading…</p>`
      : rows.length ? html`<div class="list activity">${rows.map(j => html`<${JobRow} key=${j.id} j=${j} name=${names[j.vmid]} />`)}</div><p class="muted small">Showing the latest ${all.length} jobs.</p>`
      : html`<p class="muted">No ${dr.filter === "all" ? "" : JOB_FILTERS[dr.filter].toLowerCase() + " "}jobs yet.</p>`}`;
}

const VIEWS = { ct: Details, node: NodeDetails, activity: Activity, job: JobLog };
const FOOTS = { ct: DetailsActions, node: NodeActions };

// Touch: drag the panel to the right to close it. Not from inside a log, the
// terminal or a field, which scroll or select on their own.
function swipeStart(e) {
  if (e.touches.length !== 1 || e.target.closest("pre, .term, input, select, textarea")) return;
  const panel = e.currentTarget, t0 = e.touches[0], x0 = t0.clientX, y0 = t0.clientY;
  let dx = 0, dragging = null;
  trackPointer(panel, {
    move: ev => {
      const t = ev.touches[0];
      dx = Math.max(0, t.clientX - x0);
      if (dragging === null && Math.abs(t.clientX - x0) + Math.abs(t.clientY - y0) > 10) dragging = t.clientX - x0 > Math.abs(t.clientY - y0) * 1.5;
      if (!dragging) return;
      panel.style.transition = "none";
      panel.style.transform = `translateX(${dx}px)`;
    },
    done: () => {
      panel.style.transition = panel.style.transform = "";
      if (dragging && dx > Math.min(120, panel.offsetWidth / 3)) closeDrawer();
    },
  }, "touch");
}

export function Drawer() {
  // Once closed, keep showing the last content while the drawer slides away.
  const last = useRef({});
  const dr = state.drawer;
  if (dr) {
    const View = VIEWS[dr.type];
    last.current = { title: dr.title, sub: dr.sub, body: html`<${View} key=${dr.key} dr=${dr} />`,
      foot: FOOTS[dr.type] ? html`<${FOOTS[dr.type]} key=${dr.key} dr=${dr} />` : null };
  }
  const { title, sub, body, foot } = last.current;
  return html`<div class="scrim${dr ? " show" : ""}" id="scrim" title="Close" onClick=${closeDrawer}></div>
    <aside class="drawer${dr ? " open" : ""}" id="drawer" onTouchStart=${swipeStart}>
      <header>
        <div><h1 id="dtitle">${title}</h1><div class="muted small" id="dsub">${sub}</div></div>
        <button id="dclose" class="xbtn" aria-label="Close" title="Close (Esc)" onClick=${closeDrawer}><${Icon}><path d="M6 6l12 12M18 6L6 18"/><//></button>
      </header>
      ${foot && html`<div class="dfoot" id="dfoot">${foot}</div>`}
      <div class="body" id="dbody">${body}</div>
    </aside>`;
}
