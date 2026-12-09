"""Update and rollback jobs.

A job is a small bash script written to the Proxmox node and started with
setsid/nohup, logging to /var/log/lxcwatch/<id>.log. We follow that log over
SSH. Because the work runs detached on the node, restarting lxcwatch (or a
dropped SSH connection) never kills an update halfway through; on startup we
simply re-attach to whatever was still running.
"""

import asyncio
import logging
import re
import secrets
import shlex
import time

from .cluster import SNAPSHOT_NAME_RE, Cluster
from .config import Config
from .db import DB
from .guest import GX, label, run_line, tool
from .probe import KERNEL_CHECK, STALE_PROCS, disk_state
from .release import job_command as release_job_command
from .ssh import SSH

log = logging.getLogger(__name__)

LOGDIR = "/var/log/lxcwatch"
MARK = "__LXCWATCH_EXIT__"
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\x1b[=>78]")
KINDS = ("app", "os", "rollback", "restart", "release", "snapshot")
# Automatic pre-update snapshots use this prefix and get pruned; manual ones don't.
AUTO_SNAPSHOT_PREFIX = "lxcwatch-"
MAX_DESCRIPTION = 200
RESTART_MODES = ("auto", "always", "never")

# Community-scripts' `update` runs its silent path when PHS_SILENT=1 (and
# whenever there is no TTY), picking the default answer for every menu.
# TERM must be a real terminal type: the scripts call `clear`, which exits 1
# (killing the update) under TERM=dumb or with TERM unset.
APP_CMD = "env PHS_SILENT=1 TERM=xterm-256color update"
# With a GitHub token: read it from stdin inside the container, so it never
# appears in a command line (ps) or in the job script on the node.
APP_CMD_TOKEN = "sh -c " + shlex.quote(
    "IFS= read -r GITHUB_TOKEN; export GITHUB_TOKEN; exec " + APP_CMD + " </dev/null"
)
CLEAR_FAILURES = "rm -f /root/.install-*.failed"
OS_SCRIPT = (
    "if command -v apt-get >/dev/null 2>&1; then "
    "export DEBIAN_FRONTEND=noninteractive; apt-get update && "
    "apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold dist-upgrade; "
    "elif command -v apk >/dev/null 2>&1; then apk -U upgrade; "
    "else echo 'no supported package manager'; exit 1; fi"
)
OS_CMD = "sh -c " + shlex.quote(OS_SCRIPT)


PACKAGE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+._-]*$")


def os_script(packages: list[str] | None = None) -> str:
    """Package update script: everything, or only `packages` (and what they need)."""
    if not packages:
        return OS_SCRIPT
    names = " ".join(packages)
    return (
        "if command -v apt-get >/dev/null 2>&1; then "
        "export DEBIAN_FRONTEND=noninteractive; apt-get update && "
        "apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold install --only-upgrade " + names + "; "
        "elif command -v apk >/dev/null 2>&1; then apk -U upgrade " + names + "; "
        "else echo 'no supported package manager'; exit 1; fi"
    )


def os_cmd(packages: list[str] | None = None) -> str:
    return "sh -c " + shlex.quote(os_script(packages))


# Updates docker compose apps inside the container: pull each project's
# images, recreate the containers whose image changed, then check that they
# came up. Projects are given as `update_project <name> <dir> [-f <file>]...`
# lines after this preamble. A failing project doesn't stop the others.
COMPOSE_PREAMBLE = r"""
if docker compose version >/dev/null 2>&1; then dc() { docker compose "$@"; }
elif command -v docker-compose >/dev/null 2>&1; then dc() { docker-compose "$@"; }
else echo '[lxcwatch] docker compose is not installed'; exit 1; fi
ib=
if dc pull --help 2>/dev/null | grep -q -- --ignore-buildable; then ib=--ignore-buildable; fi
rc=0
check_project() {
  p=$1 i=0
  while :; do
    s=$(docker ps -a --filter "label=com.docker.compose.project=$p" --filter label=com.docker.compose.oneoff=False --format '{{.Names}}: {{.Status}}')
    case "$s" in
      *"health: starting"*|*Restarting*) if [ $i -lt 18 ]; then i=$((i+1)); sleep 5; continue; fi ;;
    esac
    break
  done
  bad=$(printf '%s\n' "$s" | grep -E 'Restarting|\(unhealthy\)|Exited \([1-9]')
  if [ -n "$bad" ]; then
    echo "[lxcwatch] $p: not healthy after the update:"
    printf '%s\n' "$bad" | sed 's/^/[lxcwatch]   /'
    return 1
  fi
  echo "[lxcwatch] $p: running"
}
update_project() {
  p=$1 d=$2
  shift 2
  echo "[lxcwatch] $p: pulling images"
  if ! cd "$d" 2>/dev/null; then echo "[lxcwatch] $p: its folder $d is gone"; rc=1; return; fi
  if ! dc -p "$p" "$@" pull $ib; then echo "[lxcwatch] $p: pull failed, nothing was restarted"; rc=1; return; fi
  echo "[lxcwatch] $p: recreating containers with new images"
  if ! dc -p "$p" "$@" up -d; then echo "[lxcwatch] $p: docker compose up failed"; rc=1; return; fi
  check_project "$p" || rc=1
}
"""


def compose_cmd(projects: list[dict], prune: bool = False) -> str:
    return "sh -c " + shlex.quote(compose_script(projects, prune))


def compose_script(projects: list[dict], prune: bool = False) -> str:
    """The script that updates `projects` ({name, working_dir, config_files})."""
    q = shlex.quote
    lines = [COMPOSE_PREAMBLE]
    for p in projects:
        files = " ".join(f"-f {q(f)}" for f in p.get("config_files") or [])
        lines.append(f"update_project {q(p['name'])} {q(p['working_dir'] or '/')} {files}".rstrip())
    if prune:
        lines.append("echo '[lxcwatch] removing unused images'; docker image prune -f")
    lines.append("exit $rc")
    return "\n".join(lines)


def app_plan(info: dict) -> tuple[bool, list[dict]]:
    """What an app update runs: (community-scripts `update`?, compose projects).

    Only the parts with something to update, so an image update doesn't also
    run `update`, and vice versa. With nothing outdated (a manual run), the
    script runs if there is one, otherwise every compose project is refreshed.
    """
    projects = info.get("compose_projects") or []
    stale = [p for p in projects if p.get("outdated")]
    script = bool(info.get("script"))
    own = [c for c in info.get("components", []) if c.get("source") != "compose"]
    script_due = script and any(c["state"] == "outdated" or c.get("missing_version") for c in own)
    if script_due or stale:
        return script_due, stale
    return script, [] if script else projects


def clean_line(raw: bytes) -> str:
    text = ANSI_RE.sub("", raw.decode(errors="replace"))
    parts = [p for p in text.split("\r") if p.strip()]
    return parts[-1].rstrip() if parts else ""


def node_script(job_id: str, vmid: int, kind: str, snapshot: str | None, target: str | None,
                token: bool = False, restart: str = "never", description: str | None = None,
                packages: list[str] | None = None, run_script: bool = True, compose: list[dict] | None = None,
                prune: bool = False, guest: str = "lxc") -> str:
    q = shlex.quote
    vm = guest == "qemu"
    cli, what_ct, lbl = tool(guest), "VM" if vm else "container", label(guest)
    token = token and not vm  # VMs: `update` runs without the token (no stdin through the agent)

    def run(script: str) -> str:
        return run_line(guest, vmid, job_id, script)

    token_file = f"{LOGDIR}/{job_id}.token"
    lines = [
        "#!/bin/bash",
        f"trap 'rm -f {token_file}' EXIT",
    ]
    if vm:
        lines.append(GX)
    lines.append(f"echo \"[lxcwatch] {kind} job {job_id} for {lbl} {vmid} started $(date -Is)\"")
    if snapshot:
        lines += [
            f"echo '[lxcwatch] creating snapshot {snapshot}'",
            f"if ! {cli} snapshot {vmid} {snapshot} --description {q(f'lxcwatch: before {kind} update')}; then",
            "  echo '[lxcwatch] snapshot failed, nothing was changed'",
            f"  echo '{MARK} 90'",
            "  exit 0",
            "fi",
        ]
    if kind == "app" and not run_script:
        lines += ["rc=0"]
    elif kind == "app" and token:
        lines += [
            "echo '[lxcwatch] running community-scripts update (with GitHub token)'",
            f"pct exec {vmid} -- {APP_CMD_TOKEN} < {token_file}",
            "rc=$?",
            f"rm -f {token_file}",
        ]
    elif kind == "app" and vm:
        lines += ["echo '[lxcwatch] running community-scripts update'", run(APP_CMD), "rc=$?"]
    elif kind == "app":
        lines += [f"echo '[lxcwatch] running community-scripts update'", f"pct exec {vmid} -- {APP_CMD} </dev/null", "rc=$?"]
    if kind == "app":
        if run_script:
            # A successful update supersedes failure flags from earlier runs.
            lines += [
                "if [ $rc -eq 0 ]; then",
                f"  {run(CLEAR_FAILURES)}",
                "fi",
            ]
        if compose:
            names = ", ".join(p["name"] for p in compose)
            lines += [
                "if [ $rc -eq 0 ]; then",
                f"  echo {q(f'[lxcwatch] updating docker compose apps: {names}')}",
                f"  {run(compose_script(compose, prune))}",
                "  rc=$?",
                "fi",
            ]
    elif kind == "os":
        what = f"updating {len(packages)} package{'s' if len(packages) != 1 else ''}: {' '.join(packages)}" if packages else "updating packages"
        lines += [f"echo {q('[lxcwatch] ' + what)}", run(os_script(packages)), "rc=$?"]
        if restart == "always":
            lines += [
                "if [ $rc -eq 0 ]; then",
                f"  echo '[lxcwatch] restarting {what_ct}'",
                f"  {cli} reboot {vmid}; rc=$?",
                "fi",
            ]
        elif restart == "auto":
            check = f'test -f /var/run/reboot-required && echo "(reboot-required)"; {STALE_PROCS}'
            if vm:
                check += f"; {KERNEL_CHECK}"
            probe = f"qga {vmid} 60 {q(check)}" if vm else f"pct exec {vmid} -- sh -c {q(check)} </dev/null"
            lines += [
                "if [ $rc -eq 0 ]; then",
                f"  stale=$({probe})",
                '  if [ -n "$(echo $stale)" ]; then',
                '    echo "[lxcwatch] still running replaced code: $stale"',
                f"    echo '[lxcwatch] restarting {what_ct}'",
                f"    {cli} reboot {vmid}; rc=$?",
                "  else",
                "    echo '[lxcwatch] no restart needed'",
                "  fi",
                "fi",
            ]
    elif kind == "release":
        from_codename, to_codename = target.split(":")
        lines += [
            f"echo '[lxcwatch] Debian release upgrade {from_codename} -> {to_codename}'",
            f"{release_job_command(vmid, from_codename, to_codename)} </dev/null",
            "rc=$?",
            "if [ $rc -eq 0 ]; then",
            "  echo '[lxcwatch] restarting container on the new release'",
            f"  pct reboot {vmid}; rc=$?",
            "  [ $rc -eq 0 ] || echo '[lxcwatch] the upgrade succeeded but the restart failed; restart the container yourself'",
            "elif [ $rc -ne 3 ]; then  # 3: wrong starting release, nothing was changed",
            f"  echo '[lxcwatch] the upgrade failed part-way; the container may be half-upgraded. Roll back to the snapshot if you took one.'",
            "fi",
        ]
    elif kind == "restart":
        lines += [f"echo '[lxcwatch] restarting {what_ct}'", f"{cli} reboot {vmid}", "rc=$?"]
    elif kind == "snapshot":
        lines += [
            f"echo '[lxcwatch] creating snapshot {target}'",
            f"{cli} snapshot {vmid} {target} --description {q(description or 'manual snapshot (lxcwatch)')}",
            "rc=$?",
        ]
    elif kind == "rollback":
        lines += [
            f"was_running=$({cli} status {vmid} | grep -q running && echo 1)",
            f"echo '[lxcwatch] rolling back to {target}'",
            f"{cli} rollback {vmid} {target}",
            "rc=$?",
            # VM snapshots without RAM leave the VM stopped after a rollback.
            f"if [ $rc -eq 0 ] && [ \"$was_running\" = 1 ] && ! {cli} status {vmid} | grep -q running; then",
            f"  echo '[lxcwatch] starting {what_ct}'",
            f"  {cli} start {vmid}; rc=$?",
            "fi",
        ]
    lines.append(f"echo \"[lxcwatch] finished $(date -Is) with exit code $rc\"")
    lines.append(f"echo \"{MARK} $rc\"")
    return "\n".join(lines) + "\n"


def node_update_script(job_id: str, node: str) -> str:
    """Package updates on a Proxmox node itself. Proxmox wants dist-upgrade
    (full-upgrade), never a plain upgrade. Nothing is rebooted: the log says
    when a new kernel needs one."""
    return "\n".join([
        "#!/bin/bash",
        f"echo \"[lxcwatch] node job {job_id} for {node} started $(date -Is)\"",
        "echo '[lxcwatch] updating packages on the Proxmox node'",
        "export DEBIAN_FRONTEND=noninteractive",
        "apt-get update && apt-get -y -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold dist-upgrade",
        "rc=$?",
        "kr=$(uname -r); kn=$(ls /lib/modules 2>/dev/null | sort -V | tail -n 1)",
        'if [ $rc -eq 0 ] && [ -n "$kn" ] && [ "$kn" != "$kr" ]; then',
        '  echo "[lxcwatch] kernel $kn is installed; the node keeps running $kr until you reboot it"',
        "fi",
        "echo \"[lxcwatch] finished $(date -Is) with exit code $rc\"",
        f"echo \"{MARK} $rc\"",
    ]) + "\n"


class JobError(Exception):
    pass


class Jobs:
    def __init__(self, cfg: Config, ssh: SSH, db: DB, cluster: Cluster):
        self.cfg, self.ssh, self.db, self.cluster = cfg, ssh, db, cluster
        self.sem = asyncio.Semaphore(max(1, cfg.job_concurrency))
        self.active: dict[int | str, str] = {}  # vmid, or "node:<name>" for a node's own update
        self.subs: dict[str, set[asyncio.Queue]] = {}
        self.tasks: set[asyncio.Task] = set()
        self.done: dict[str, asyncio.Event] = {}
        cluster.is_busy = self.busy

    def busy(self, vmid: int | str) -> bool:
        return vmid in self.active

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def start(self, vmid: int, kind: str, snapshot: bool, target: str | None = None, restart: str = "never",
              description: str | None = None, packages: list[str] | None = None, auto: bool = False) -> str:
        if kind not in KINDS:
            raise JobError(f"unknown job kind {kind!r}")
        if restart not in RESTART_MODES:
            raise JobError(f"restart must be one of {', '.join(RESTART_MODES)}")
        row = self.db.container(vmid)
        if not row:
            raise JobError(f"CT {vmid} not found")
        who = f"{label(row.get('type') or 'lxc')} {vmid}"
        if self.busy(vmid):
            raise JobError(f"{who} already has a job running")
        if self.busy(f"node:{row['node']}"):
            raise JobError(f"node {row['node']} is updating its own packages; try again when that's done")
        if kind in ("app", "os", "restart", "release") and row["status"] != "running":
            raise JobError(f"{who} is {row['status']}, start it first")
        # Updates need room to unpack. Restarts, snapshots and rollbacks don't, and help recover.
        disk = disk_state(row["info"] or {}, self.cfg.disk_min_free_mb) if kind in ("app", "os", "release") else None
        if disk and disk["level"] == "low":
            raise JobError(f"{who} has only {disk['free_kb'] // 1024} MB free on {disk['mount']}, below the "
                           f"{self.cfg.disk_min_free_mb} MB an update needs; free some space and rescan")
        run_script, compose = app_plan(row["info"] or {}) if kind == "app" else (False, [])
        if kind == "app" and not (run_script or compose):
            raise JobError(f"{who} has no community-scripts update command or docker compose apps")
        guest = row.get("type") or "lxc"
        if kind == "release" and guest == "qemu":
            raise JobError("Debian release upgrades are only available for containers")
        if kind == "release":
            rel = (row["info"] or {}).get("release")
            if not rel:
                raise JobError(f"{who} has no release upgrade available")
            target = f"{rel['from']}:{rel['to']}"
        if kind == "snapshot":
            if not (target and SNAPSHOT_NAME_RE.match(target)):
                raise JobError("snapshot names start with a letter and use only letters, digits, - and _ (max 40)")
            if target.startswith(AUTO_SNAPSHOT_PREFIX):
                raise JobError(f"names starting with {AUTO_SNAPSHOT_PREFIX} are for automatic snapshots, which get cleaned up")
            if description and len(description) > MAX_DESCRIPTION:
                raise JobError(f"description is longer than {MAX_DESCRIPTION} characters")
        if kind == "rollback" and not (target and SNAPSHOT_NAME_RE.match(target)):
            raise JobError("rollback needs a valid snapshot name")
        if packages is not None and (kind != "os" or not packages or not all(PACKAGE_NAME_RE.match(p) for p in packages)):
            raise JobError("a package list needs a package update and valid package names")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        job_id = f"{stamp}-{vmid}-{secrets.token_hex(2)}"
        snap = f"{AUTO_SNAPSHOT_PREFIX}{stamp}" if snapshot and kind in ("app", "os", "release") else None
        self.db.create_job(job_id, vmid, row["node"], kind, snap or target, auto=auto)
        self.active[vmid] = job_id
        self._spawn(self._run(job_id, vmid, row["node"], kind, snap, target, restart if kind == "os" else "never", description, packages,
                              run_script, compose, guest))
        return job_id

    def start_node(self, node: str) -> str:
        """Update the packages of a Proxmox node itself. Never automatic."""
        if node not in self.cluster.nodes:
            raise JobError(f"node {node} not found")
        if not next((n["online"] for n in self.cluster.node_info if n["name"] == node), False):
            raise JobError(f"node {node} is offline")
        key = f"node:{node}"
        if self.busy(key):
            raise JobError(f"node {node} is already updating")
        # Upgrading pve-container or qemu-server under a running job could break it.
        guests = {c["vmid"]: c["node"] for c in self.db.containers()}
        if any(guests.get(v) == node for v in self.active if isinstance(v, int)):
            raise JobError(f"a guest on {node} has a job running; try again when it's done")
        stamp = time.strftime("%Y%m%d-%H%M%S")
        job_id = f"{stamp}-{node}-{secrets.token_hex(2)}"
        self.db.create_job(job_id, 0, node, "node", None)
        self.active[key] = job_id
        self._spawn(self._run(job_id, key, node, "node", None, None, "never"))
        return job_id

    def resume(self) -> None:
        for job in self.db.unfinished_jobs():
            if job["status"] == "queued":
                self.db.update_job(job["id"], status="failed", finished_at=time.time())
                self.db.append_log(job["id"], "[lxcwatch] lxcwatch restarted before this job started\n")
                continue
            if job["kind"] == "node":
                job["vmid"] = f"node:{job['node']}"
            self.active[job["vmid"]] = job["id"]
            seen = len(job["log"].splitlines())
            self._spawn(self._resume(job, seen))

    async def _resume(self, job: dict, seen: int) -> None:
        try:
            addr = await self.cluster.resolve(job["node"])
            r = await self.ssh.run(addr, f"test -f {LOGDIR}/{job['id']}.log", timeout=30)
            if not r.ok:
                raise JobError("job log is gone from the node (rebooted?), result unknown")
            # Fails fast if the job died while we were away; else we follow it.
            await self._exit_code_if_dead(addr, job["id"])
            rc = await self._follow(job["id"], addr, seen)
            await self._finish(job["id"], job["vmid"], job["node"], job["kind"], job["snapshot"] if job["kind"] != "rollback" else None, rc)
        except Exception as e:
            self._fail(job["id"], job["vmid"], e)

    async def _run(self, job_id: str, vmid: int, node: str, kind: str, snap: str | None, target: str | None, restart: str,
                   description: str | None = None, packages: list[str] | None = None,
                   run_script: bool = False, compose: list[dict] | None = None, guest: str = "lxc") -> None:
        try:
            async with self.sem:
                self.db.update_job(job_id, status="running")
                addr = await self.cluster.resolve(node)
                token = kind == "app" and run_script and guest == "lxc" and bool(self.cfg.github_token)
                script = node_update_script(job_id, node) if kind == "node" else node_script(
                    job_id, vmid, kind, snap, target, token=token, restart=restart, description=description,
                    packages=packages, run_script=run_script, compose=compose, prune=self.cfg.docker_prune, guest=guest)
                base = f"{LOGDIR}/{job_id}"
                prep = f"mkdir -p {LOGDIR} && chmod 700 {LOGDIR}"
                if token:
                    # Root-only file; the job script deletes it as soon as the update exits.
                    r = await self.ssh.run(addr, f"{prep} && (umask 077 && cat > {base}.token)", input=self.cfg.github_token + "\n", timeout=30)
                    if not r.ok:
                        raise JobError(f"could not prepare job on {node}: {r.err.strip() or r.rc}")
                r = await self.ssh.run(
                    addr,
                    # Braces matter: a trailing & would background the whole
                    # chain, and background jobs read stdin from /dev/null.
                    f"{prep} && cat > {base}.sh && {{ nohup setsid bash {base}.sh > {base}.log 2>&1 < /dev/null & }}",
                    input=script,
                    timeout=30,
                )
                if not r.ok:
                    await self.ssh.run(addr, f"rm -f {base}.token", timeout=30)
                    raise JobError(f"could not start job on {node}: {r.err.strip() or r.rc}")
                rc = await self._follow(job_id, addr, 0)
            await self._finish(job_id, vmid, node, kind, snap, rc)
        except Exception as e:
            self._fail(job_id, vmid, e)

    async def _follow(self, job_id: str, addr: str, seen: int) -> int:
        """Tail the node-side log until the exit marker shows up."""
        path = f"{LOGDIR}/{job_id}.log"
        failures = 0
        while True:
            buf = b""
            gen = self.ssh.stream(addr, f"tail -n +{seen + 1} -F {path} 2>/dev/null")
            timed_out = False
            try:
                while True:
                    try:
                        chunk = await asyncio.wait_for(gen.__anext__(), 600)
                    except StopAsyncIteration:
                        break
                    except asyncio.TimeoutError:
                        timed_out = True
                        break
                    failures = 0
                    buf += chunk
                    *lines, buf = buf.split(b"\n")
                    for raw in lines:
                        seen += 1
                        line = clean_line(raw)
                        if line.startswith(MARK):
                            return int(line.split()[1])
                        self._emit(job_id, line)
            finally:
                await gen.aclose()
            if timed_out:
                # Quiet for 10 minutes: fine if the job is still working.
                rc = await self._exit_code_if_dead(addr, job_id)
                if rc is None:
                    continue
                return rc
            failures += 1
            if failures > 20:
                raise JobError("lost the connection to the job log")
            await asyncio.sleep(min(30, 2 ** failures))

    async def _exit_code_if_dead(self, addr: str, job_id: str) -> int | None:
        """None while the job's process is alive; its exit code once it is gone."""
        # [/] keeps pgrep from matching the shell that runs it.
        alive = await self.ssh.run(addr, f"pgrep -f '[/]{LOGDIR[1:]}/{job_id}.sh' >/dev/null", timeout=30)
        if alive.ok:
            return None
        last = await self.ssh.run(addr, f"grep -a '^{MARK}' {LOGDIR}/{job_id}.log", timeout=30)
        if last.ok and last.out.split():
            return int(last.out.split()[-1])
        raise JobError("job process exited without reporting a result")

    def _emit(self, job_id: str, line: str) -> None:
        self.db.append_log(job_id, line + "\n")
        for q in self.subs.get(job_id, ()):
            q.put_nowait(line)

    async def wait(self, job_id: str) -> dict:
        """Wait for a job to finish; returns its final row."""
        event = self.done.setdefault(job_id, asyncio.Event())
        job = self.db.job(job_id)
        if job and job["status"] in ("queued", "running"):
            await event.wait()
        self.done.pop(job_id, None)
        return self.db.job(job_id)

    def _close(self, job_id: str, vmid: int) -> None:
        self.active.pop(vmid, None)
        for q in self.subs.get(job_id, ()):
            q.put_nowait(None)

    def _fail(self, job_id: str, vmid: int, error: Exception) -> None:
        log.warning("job %s failed: %s", job_id, error)
        self._emit(job_id, f"[lxcwatch] error: {error}")
        self.db.update_job(job_id, status="failed", finished_at=time.time())
        self._close(job_id, vmid)
        self._settled(job_id)

    async def _finish(self, job_id: str, vmid: int, node: str, kind: str, snap: str | None, rc: int) -> None:
        status = "success" if rc == 0 else "failed"
        addr = self.cluster.addr(node)
        try:
            await self.ssh.run(addr, f"rm -f {LOGDIR}/{job_id}.sh {LOGDIR}/{job_id}.log {LOGDIR}/{job_id}.token", timeout=30)
        except Exception:
            pass
        if status == "success" and snap and self.cfg.keep_snapshots > 0:
            await self._prune(job_id, vmid)
        if status == "failed" and snap and rc != 90:
            self._emit(job_id, f"[lxcwatch] update failed; snapshot {snap} is available to roll back to")
        self.db.update_job(job_id, status=status, rc=rc, finished_at=time.time())
        self._close(job_id, vmid)
        try:
            if kind == "node":
                await self.cluster.scan_node(node)
            else:
                await self.cluster.scan_one(vmid, after_job=True)
        finally:
            self._settled(job_id)

    def _settled(self, job_id: str) -> None:
        """Job finished and its follow-up rescan is done; wake wait()ers."""
        event = self.done.get(job_id)
        if event:
            event.set()

    async def _prune(self, job_id: str, vmid: int) -> None:
        try:
            ours = [s for s in await self.cluster.snapshots(vmid) if s["name"].startswith(AUTO_SNAPSHOT_PREFIX)]
            for s in ours[self.cfg.keep_snapshots:]:
                self._emit(job_id, f"[lxcwatch] removing old snapshot {s['name']}")
                await self.cluster.delete_snapshot(vmid, s["name"])
        except Exception as e:
            self._emit(job_id, f"[lxcwatch] snapshot cleanup failed: {e}")

    # live log subscriptions

    def subscribe(self, job_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.subs.setdefault(job_id, set()).add(q)
        return q

    def unsubscribe(self, job_id: str, q: asyncio.Queue) -> None:
        subs = self.subs.get(job_id)
        if subs:
            subs.discard(q)
            if not subs:
                del self.subs[job_id]
