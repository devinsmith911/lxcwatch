import asyncio
import json
import logging
import re
import shlex
import time

import httpx

from .config import Config
from .db import DB
from . import history
from .guest import AGENT_DOWN, TIMED_OUT, TYPES, exec_cmd, guest_type, tool
from .probe import NODE_PROBE, parse_node, parse_probe, probe_script
from .registry import Registry, compose_components
from .release import debian_stable, release_info
from .ssh import SSH
from . import __version__
from .upstream import FRESH_SINCE, Upstream, build_components, error_text, package_components, parse_checks, version_tuple

# Notification and first-seen marks are kept this long (db.prune_marks).
MARKS_KEEP_DAYS = 365

log = logging.getLogger(__name__)

SNAPSHOT_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{0,39}$")
PER_NODE_PARALLEL = 4


def stored_self_update(db: DB) -> dict | None:
    """The newer lxcwatch release found by the last check, if it's still newer.

    After an upgrade the stored entry can name the version now running until
    the next check, so compare against the running version here.
    """
    found = db.get_json("self_update")
    mine, theirs = version_tuple(__version__), version_tuple((found or {}).get("version"))
    if not (mine and theirs and theirs > mine):
        return None
    return {**found, "current": __version__}


# After a job, how long to wait for a VM's guest agent to come back (it
# restarts when apt upgrades it, and a restarted VM takes a while to boot).
AGENT_WAIT = 180
AGENT_POLL = 5


def probe_error(kind: str, r) -> str:
    """Why a scan got no probe output, in words."""
    err = r.err.strip()
    if kind == "qemu" and r.rc == AGENT_DOWN:
        if "not running" in err or "No QEMU guest agent configured" in err or "not configured" in err:
            return ("the QEMU guest agent isn't available: install qemu-guest-agent in the VM and enable "
                    "Options → QEMU Guest Agent in Proxmox, then restart the VM")
        return f"the QEMU guest agent didn't answer: {err or 'no reply'}"
    if kind == "qemu" and r.rc == TIMED_OUT:
        return "the scan took too long in the VM"
    if kind == "qemu" and r.rc == 127:
        return "this VM has no sh (not Linux?), so it can't be scanned"
    return err or f"probe exited with {r.rc}"


class Cluster:
    def __init__(self, cfg: Config, ssh: SSH, db: DB, upstream: Upstream, active: dict | None = None):
        self.cfg, self.ssh, self.db, self.upstream = cfg, ssh, db, upstream
        self.registry = Registry(upstream)
        self.nodes: dict[str, str] = {}
        self.scan_lock = asyncio.Lock()
        self.scanning: set[int] = set()
        self.scan_progress: dict | None = None  # {"done", "total"} once a full scan knows its containers
        # Running jobs, shared with Jobs: vmid (or "node:<name>") -> job id.
        self.active: dict[int | str, str] = active if active is not None else {}
        self.last_error: str | None = None
        self.cluster_name: str | None = None
        self.node_info: list[dict] = []
        self.contact: dict = {"ok": None, "at": None, "error": None}
        self.node_scanning: set[str] = set()
        self._load_discovery()

    # The last discovery is kept in the database, so after a restart (an
    # upgrade, say) the dashboard shows the cluster and its nodes as last seen
    # instead of "connecting" until the next scan.
    def is_busy(self, key: int | str) -> bool:
        """Whether a job runs on this guest (vmid) or node ("node:<name>")."""
        return key in self.active

    def _load_discovery(self) -> None:
        saved = self.db.get_json("discovery", {})
        if not saved:
            return
        self.nodes = {k: v for k, v in (saved.get("nodes") or {}).items() if k not in self.cfg.ignore_nodes}
        self.node_info = [n for n in saved.get("node_info") or [] if n.get("name") not in self.cfg.ignore_nodes]
        self.cluster_name = saved.get("cluster_name")
        self.contact = saved.get("contact") or self.contact

    def _save_discovery(self) -> None:
        self.db.set_json("discovery", {"nodes": self.nodes, "node_info": self.node_info,
                                       "cluster_name": self.cluster_name, "contact": self.contact})

    def addr_override(self, node: str) -> str | None:
        return self.cfg.node_addresses.get(node)

    def addr(self, node: str) -> str:
        return self.cfg.node_addresses.get(node) or self.nodes.get(node) or node

    async def resolve(self, node: str) -> str:
        """Node address, discovering the cluster first if we haven't yet."""
        if node not in self.cfg.node_addresses and node not in self.nodes:
            try:
                await self.discover()
            except Exception as e:
                log.warning("discovery failed while resolving %s: %s", node, e)
        return self.addr(node)

    async def pvesh(self, path: str, host: str | None = None, timeout: float = 60):
        r = await self.ssh.run(host or self.cfg.pve_host, f"pvesh get {path} --output-format json", timeout=timeout)
        if not r.ok:
            raise RuntimeError(f"pvesh get {path} failed: {r.err.strip() or r.rc}")
        return json.loads(r.out)

    def forget_ignored(self) -> None:
        """Drop containers on ignored nodes now, rather than at the next scan."""
        self.db.forget_missing({ct["vmid"] for ct in self.db.containers() if ct["node"] not in self.cfg.ignore_nodes})

    async def discover(self) -> list[dict]:
        try:
            status = await self.pvesh("/cluster/status")
        except Exception as e:
            self.contact = {"ok": False, "at": time.time(), "error": str(e)}
            self._save_discovery()
            raise
        self.contact = {"ok": True, "at": time.time(), "error": None}
        nodes, info = {}, []
        self.cluster_name = None
        for entry in status:
            if entry.get("type") == "cluster":
                self.cluster_name = entry.get("name")
            elif entry.get("type") == "node" and entry["name"] not in self.cfg.ignore_nodes:
                nodes[entry["name"]] = entry.get("ip") or (self.cfg.pve_host if entry.get("local") else entry["name"])
                info.append({"name": entry["name"], "address": self.addr_override(entry["name"]) or nodes[entry["name"]],
                             "online": bool(entry.get("online", 1)), "local": bool(entry.get("local"))})
        self.nodes = nodes
        self.node_info = sorted(info, key=lambda n: n["name"])
        self._save_discovery()
        resources = await self.pvesh("/cluster/resources --type vm")
        cts = [r for r in resources if r.get("type") in TYPES and not r.get("template") and r.get("node") not in self.cfg.ignore_nodes]
        for ct in cts:
            # Proxmox reports uptime in seconds for running containers.
            uptime = ct.get("uptime") if ct.get("status") == "running" else None
            started_at = time.time() - uptime if uptime else None
            self.db.upsert_seen(int(ct["vmid"]), ct["node"], ct.get("name") or "", ct.get("status") or "", ct.get("tags") or "",
                                started_at, ct["type"])
        self.db.forget_missing({int(ct["vmid"]) for ct in cts})
        return cts

    async def scan_all(self, fresh: bool = False) -> None:
        """Scan everything; fresh=True (manual scans) refetches upstream data once."""
        token = FRESH_SINCE.set(time.time()) if fresh else None
        try:
            await self._scan_all()
            # Inside the fresh window, so Scan now also refetches lxcwatch's own release.
            await self.check_self_update()
        finally:
            if token:
                FRESH_SINCE.reset(token)

    async def check_self_update(self) -> None:
        """Record whether a newer lxcwatch release exists (for the header and notifications)."""
        latest = await self.upstream.lxcwatch_latest()
        mine, theirs = version_tuple(__version__), version_tuple((latest or {}).get("version"))
        newer = bool(mine and theirs and theirs > mine)
        self.db.set_json("self_update", {"current": __version__, **latest} if newer else None)

    async def _scan_all(self) -> None:
        async with self.scan_lock:
            started = time.time()
            try:
                cts = await self.discover()
            except Exception as e:
                self.last_error = f"discovery failed: {e}"
                log.exception("discovery failed")
                return
            self.last_error = None
            sems: dict[str, asyncio.Semaphore] = {}
            progress = self.scan_progress = {"done": 0, "total": len(cts)}

            async def one(ct: dict) -> None:
                sem = sems.setdefault(ct["node"], asyncio.Semaphore(PER_NODE_PARALLEL))
                async with sem:
                    try:
                        await self.scan_one(int(ct["vmid"]), rediscover=False)
                    finally:
                        progress["done"] += 1

            try:
                await asyncio.gather(self.scan_nodes(), *(one(ct) for ct in cts))
            finally:
                self.scan_progress = None
            self.db.set_json("last_scan", {"at": time.time(), "took": round(time.time() - started, 1), "count": len(cts)})
            self.db.prune_changes(time.time() - history.KEEP_DAYS * 86400)
            self.db.prune_marks(time.time() - MARKS_KEEP_DAYS * 86400)
            self.upstream.cache.sweep()

    async def scan_one(self, vmid: int, rediscover: bool = True, fresh: bool = False, after_job: bool = False) -> None:
        """Scan one guest. `after_job`: a job just ended, so a VM's guest agent
        may be restarting (apt upgraded it) or the VM rebooting; wait for the
        agent rather than report it missing."""
        token = FRESH_SINCE.set(time.time()) if fresh and FRESH_SINCE.get() is None else None
        try:
            await self._scan_one(vmid, rediscover, after_job)
        finally:
            if token:
                FRESH_SINCE.reset(token)

    async def _wait_for_agent(self, addr: str, vmid: int) -> bool:
        """Poll the VM's guest agent for up to AGENT_WAIT seconds; True once it answers."""
        deadline = time.monotonic() + AGENT_WAIT
        while time.monotonic() < deadline:
            await asyncio.sleep(AGENT_POLL)
            r = await self.ssh.run(addr, f"qm agent {vmid} ping", timeout=30)
            if r.ok:
                return True
        return False

    async def refresh_guest(self, vmid: int) -> bool:
        """Update one guest's status and uptime from Proxmox: much lighter than
        a full discover(). False if that didn't work (moved to another node, say)."""
        row = self.db.container(vmid)
        if not row:
            return False
        kind = guest_type(row)
        try:
            st = await self.pvesh(f"/nodes/{row['node']}/{kind}/{vmid}/status/current", timeout=30)
        except Exception as e:
            log.info("status of %s: %s", vmid, e)
            return False
        status = st.get("status") or row["status"]
        uptime = st.get("uptime") if status == "running" else None
        self.db.upsert_seen(vmid, row["node"], st.get("name") or row["name"], status, row["tags"] or "",
                            time.time() - uptime if uptime else None, kind)
        return True

    async def _scan_one(self, vmid: int, rediscover: bool, after_job: bool = False) -> None:
        if rediscover and not await self.refresh_guest(vmid):
            try:
                await self.discover()
            except Exception as e:
                self.db.save_scan(vmid, None, f"discovery failed: {e}")
                return
        row = self.db.container(vmid)
        if not row or vmid in self.scanning:
            return
        if row["status"] != "running":
            self.db.save_scan(vmid, None, None)
            return
        if self.is_busy(vmid):
            return
        self.scanning.add(vmid)
        try:
            kind = guest_type(row)
            script = probe_script(self.cfg.refresh_packages, kind)
            addr = await self.resolve(row["node"])
            cmd = exec_cmd(kind, vmid, script, timeout=280)
            r = await self.ssh.run(addr, cmd, timeout=300)
            if kind == "qemu" and after_job and r.rc == AGENT_DOWN and await self._wait_for_agent(addr, vmid):
                r = await self.ssh.run(addr, cmd, timeout=300)
            info = parse_probe(r.out)
            if not info["probe_ok"]:
                raise RuntimeError(probe_error(kind, r))
            await self._resolve(info)
            if kind == "qemu":
                info["release"] = None  # Debian release upgrades are for containers only, for now
            # These only reach the dashboard otherwise; the scan itself succeeded.
            for err in info["upstream_errors"]:
                log.warning("scan of %s: %s", vmid, err)
            # Start the clock for automatic updates' minimum release age.
            for comp in info["components"]:
                if comp["state"] == "outdated":
                    comp["first_seen"] = self.db.first_seen(f"{vmid}|{comp['name']}|{comp['target']}")
            changes = history.diff(row.get("info"), info)
            if changes:
                now = time.time()
                self.db.add_changes(vmid, changes, history.job_for(self.db.jobs(vmid, limit=3), now), now)
            self.db.save_scan(vmid, info, None)
        except Exception as e:
            log.warning("scan of %s failed: %s", vmid, e)
            self.db.save_scan(vmid, None, str(e))
        finally:
            self.scanning.discard(vmid)

    # The Proxmox nodes themselves

    def node_scans(self) -> dict[str, dict]:
        """Last scan per node: {name: {info, error, scanned_at}}."""
        return self.db.get_json("node_scans", {})

    async def scan_nodes(self) -> None:
        await asyncio.gather(*(self.scan_node(n["name"]) for n in self.node_info if n["online"]))

    async def scan_node(self, name: str) -> None:
        if name in self.node_scanning or self.is_busy(f"node:{name}") or name in self.cfg.ignore_nodes:
            return
        self.node_scanning.add(name)
        try:
            r = await self.ssh.run(await self.resolve(name), f"sh -c {shlex.quote(NODE_PROBE)}", timeout=120)
            info = parse_node(r.out)
            entry = {"info": info, "error": None} if info["probe_ok"] else {"info": None, "error": r.err.strip() or f"exited with {r.rc}"}
        except Exception as e:
            entry = {"info": None, "error": str(e)}
        finally:
            self.node_scanning.discard(name)
        if entry["error"]:
            log.warning("scan of node %s failed: %s", name, entry["error"])
        scans = self.node_scans()
        # Keep the last good result when a scan fails, with the error beside it.
        if entry["info"] is None and name in scans:
            entry["info"] = scans[name].get("info")
        scans = {n: s for n, s in scans.items() if n in self.nodes or n == name}
        scans[name] = {**entry, "scanned_at": time.time()}
        self.db.set_json("node_scans", scans)

    async def _resolve(self, info: dict) -> None:
        checks = []
        info["upstream_errors"] = []
        if not info["script"] and info.get("script_app"):
            checks = await self._resolve_embedded(info)
        elif info["script"]:
            try:
                text = await self.upstream.ct_script(info["script_base"], info["script"])
                if text is None:
                    info["upstream_errors"].append(f"ct/{info['script']}.sh not found upstream")
                else:
                    checks = parse_checks(text)
            except httpx.HTTPError as e:
                info["upstream_errors"].append(f"fetching ct/{info['script']}.sh: {error_text(e)}")
        results = await asyncio.gather(*(self.upstream.latest(c.forge, c.repo, c.tag_prefix) for c in checks),
                                       return_exceptions=True)
        latest: dict[tuple[str, str], str | None] = {}
        for c, result in zip(checks, results):
            if isinstance(result, httpx.HTTPError):
                info["upstream_errors"].append(f"{c.repo}: {error_text(result)}")
            elif isinstance(result, BaseException):
                raise result
            else:
                latest[(c.forge, c.repo)] = result
        info["components"] = build_components(checks, info["versions"], latest)
        for comp in info["components"]:
            if comp.get("target_tag") and comp.get("repo"):
                comp["published"] = self.upstream.published.get((comp["forge"], comp["repo"], comp["target_tag"]))
        # Apps run with docker compose. Before the apt fallback, which would
        # otherwise list docker-ce and friends as the container's apps.
        info["components"] += await compose_components(self.registry, info)
        info.pop("docker_containers", None)
        info.pop("docker_images", None)
        info["components"] += package_components(
            info.pop("app_packages", []), [info["script"], info["slug"], info.get("script_app")],
            info["packages"], info["components"], info.get("os_id"), info.get("os_codename"))
        info["release"] = release_info(info, await debian_stable(self.upstream.http, self.upstream.cache))
        info["script_state"] = await self.upstream.script_state(info["slug"]) if info["slug"] else None

    async def _resolve_embedded(self, info: dict) -> list:
        """/usr/bin/update is a full ct script: find it upstream by its APP name."""
        app = info["script_app"].strip().lower()
        candidates = list(dict.fromkeys([app.replace(" ", ""), app.replace(" ", "-")]))
        info["script_detected_from"] = "embedded"
        for name in candidates:
            try:
                text = await self.upstream.ct_script(None, name)
            except httpx.HTTPError as e:
                info["upstream_errors"].append(f"fetching ct/{name}.sh: {error_text(e)}")
                break
            if text is not None:
                info["script"] = info["slug"] = name
                return parse_checks(text)
        # No upstream match: use the release checks from the embedded copy.
        info["script"] = candidates[0]
        info["upstream_errors"].append(
            f"no upstream ct script named {' or '.join(candidates)}; using the copy in /usr/bin/update")
        return parse_checks("\n".join(info.get("embedded", [])))

    # snapshots

    async def snapshots(self, vmid: int) -> list[dict]:
        row = self.db.container(vmid)
        if not row:
            raise KeyError(vmid)
        snaps = await self.pvesh(f"/nodes/{row['node']}/{guest_type(row)}/{vmid}/snapshot", host=await self.resolve(row["node"]))
        return sorted((s for s in snaps if s.get("name") != "current"), key=lambda s: s.get("snaptime") or 0, reverse=True)

    async def delete_snapshot(self, vmid: int, name: str) -> None:
        if not SNAPSHOT_NAME_RE.match(name):
            raise ValueError("invalid snapshot name")
        row = self.db.container(vmid)
        if not row:
            raise KeyError(vmid)
        cli = tool(guest_type(row))
        r = await self.ssh.run(await self.resolve(row["node"]), f"{cli} delsnapshot {vmid} {name}", timeout=600)
        if not r.ok:
            raise RuntimeError(r.err.strip() or f"{cli} delsnapshot exited with {r.rc}")
