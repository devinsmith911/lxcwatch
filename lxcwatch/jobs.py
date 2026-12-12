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
from dataclasses import dataclass

from .cluster import SNAPSHOT_NAME_RE, Cluster
from .config import Config
from .db import DB
from .guest import APT_OPTS, GX, guest_type, label, run_line, tool
from .probe import KERNEL_CHECK, NEWEST_KERNEL, STALE_PROCS, disk_state
from .release import job_command as release_job_command
from .ssh import SSH

log = logging.getLogger(__name__)

LOGDIR = "/var/log/lxcwatch"
MARK = "__LXCWATCH_EXIT__"
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|\x1b[()][A-Za-z0-9]|\x1b[=>78]")
KINDS = ("app", "os", "rollback", "restart", "release", "snapshot")
UPDATE_KINDS = ("app", "os", "release")  # the ones that change software (and can take a snapshot first)
# Automatic pre-update snapshots use this prefix and get pruned; manual ones don't.
AUTO_SNAPSHOT_PREFIX = "lxcwatch-"
MAX_DESCRIPTION = 200
RESTART_MODES = ("auto", "always", "never")
SNAPSHOT_FAILED = 90  # the job script's exit code for "snapshot failed, nothing was changed"
# Job log lines reach the database in batches: one commit per line would mean
# thousands of commits for a big upgrade.
FLUSH_DELAY = 0.5
FLUSH_LINES = 200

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
PACKAGE_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9+._-]*$")


def os_script(packages: list[str] | None = None) -> str:
    """Package update script: everything, or only `packages` (and what they need)."""
    names = " ".join(packages or [])
    apt = f"install --only-upgrade {names}" if packages else "dist-upgrade"
    return (
        "if command -v apt-get >/dev/null 2>&1; then "
        f"export DEBIAN_FRONTEND=noninteractive; apt-get update && apt-get -y {APT_OPTS} {apt}; "
        f"elif command -v apk >/dev/null 2>&1; then apk -U upgrade{' ' + names if packages else ''}; "
        "else echo 'no supported package manager'; exit 1; fi"
    )


OS_SCRIPT = os_script()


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


@dataclass
class JobSpec:
    """Everything a job script needs. `snapshot` is the automatic snapshot an
    update takes first; `target` is the snapshot to take or roll back to, or
    "<from>:<to>" for a release upgrade."""
    job_id: str
    vmid: int
    kind: str
    snapshot: str | None = None
    target: str | None = None
    guest: str = "lxc"
    token: bool = False  # pass the GitHub token to `update` (containers only)
    restart: str = "never"  # package updates: auto | always | never
    description: str | None = None
    packages: list[str] | None = None  # package updates: only these
    run_script: bool = True  # app updates: run community-scripts `update`
    compose: list[dict] | None = None  # app updates: these compose projects
    prune: bool = False  # app updates: remove dangling images afterwards

    @property
    def vm(self) -> bool:
        return self.guest == "qemu"

    @property
    def cli(self) -> str:
        return tool(self.guest)

    @property
    def what(self) -> str:
        return "VM" if self.vm else "container"

    def run(self, script: str) -> str:
        """A line running sh `script` in the guest, with live output."""
        return run_line(self.guest, self.vmid, self.job_id, script)


def _if_ok(*body: str) -> list[str]:
    return ["if [ $rc -eq 0 ]; then", *(f"  {line}" for line in body), "fi"]


def _app_lines(s: JobSpec) -> list[str]:
    q = shlex.quote
    if not s.run_script:
        lines = ["rc=0"]
    elif s.token and not s.vm:
        token_file = f"{LOGDIR}/{s.job_id}.token"
        lines = ["echo '[lxcwatch] running community-scripts update (with GitHub token)'",
                 f"pct exec {s.vmid} -- {APP_CMD_TOKEN} < {token_file}", "rc=$?", f"rm -f {token_file}"]
    else:  # VMs: `update` runs without the token (no stdin through the agent)
        cmd = s.run(APP_CMD) if s.vm else f"pct exec {s.vmid} -- {APP_CMD} </dev/null"
        lines = ["echo '[lxcwatch] running community-scripts update'", cmd, "rc=$?"]
    if s.run_script:
        lines += _if_ok(s.run(CLEAR_FAILURES))  # a successful update supersedes earlier failure flags
    if s.compose:
        names = ", ".join(p["name"] for p in s.compose)
        lines += _if_ok(f"echo {q(f'[lxcwatch] updating docker compose apps: {names}')}",
                        s.run(compose_script(s.compose, s.prune)), "rc=$?")
    return lines


def _os_lines(s: JobSpec) -> list[str]:
    q = shlex.quote
    n = len(s.packages or [])
    what = f"updating {n} package{'s' if n != 1 else ''}: {' '.join(s.packages)}" if s.packages else "updating packages"
    lines = [f"echo {q('[lxcwatch] ' + what)}", s.run(os_script(s.packages)), "rc=$?"]
    reboot = [f"echo '[lxcwatch] restarting {s.what}'", f"{s.cli} reboot {s.vmid}; rc=$?"]
    if s.restart == "always":
        lines += _if_ok(*reboot)
    elif s.restart == "auto":
        check = f'test -f /var/run/reboot-required && echo "(reboot-required)"; {STALE_PROCS}'
        if s.vm:
            check += f"; {KERNEL_CHECK}"
        probe = f"qga {s.vmid} 60 {q(check)}" if s.vm else f"pct exec {s.vmid} -- sh -c {q(check)} </dev/null"
        lines += _if_ok(
            f"stale=$({probe})",
            'if [ -n "$(echo $stale)" ]; then',
            '  echo "[lxcwatch] still running replaced code: $stale"',
            *(f"  {r}" for r in reboot),
            "else",
            "  echo '[lxcwatch] no restart needed'",
            "fi",
        )
    return lines


def _release_lines(s: JobSpec) -> list[str]:
    from_codename, to_codename = s.target.split(":")
    return [
        f"echo '[lxcwatch] Debian release upgrade {from_codename} -> {to_codename}'",
        f"{release_job_command(s.vmid, from_codename, to_codename)} </dev/null",
        "rc=$?",
        "if [ $rc -eq 0 ]; then",
        "  echo '[lxcwatch] restarting container on the new release'",
        f"  pct reboot {s.vmid}; rc=$?",
        "  [ $rc -eq 0 ] || echo '[lxcwatch] the upgrade succeeded but the restart failed; restart the container yourself'",
        "elif [ $rc -ne 3 ]; then  # 3: wrong starting release, nothing was changed",
        "  echo '[lxcwatch] the upgrade failed part-way; the container may be half-upgraded. Roll back to the snapshot if you took one.'",
        "fi",
    ]


def _restart_lines(s: JobSpec) -> list[str]:
    return [f"echo '[lxcwatch] restarting {s.what}'", f"{s.cli} reboot {s.vmid}", "rc=$?"]


def _snapshot_lines(s: JobSpec) -> list[str]:
    q = shlex.quote
    return [f"echo '[lxcwatch] creating snapshot {s.target}'",
            f"{s.cli} snapshot {s.vmid} {s.target} --description {q(s.description or 'manual snapshot (lxcwatch)')}",
            "rc=$?"]


def _rollback_lines(s: JobSpec) -> list[str]:
    cli, vmid = s.cli, s.vmid
    return [
        f"was_running=$({cli} status {vmid} | grep -q running && echo 1)",
        f"echo '[lxcwatch] rolling back to {s.target}'",
        f"{cli} rollback {vmid} {s.target}",
        "rc=$?",
        # VM snapshots without RAM leave the VM stopped after a rollback.
        f"if [ $rc -eq 0 ] && [ \"$was_running\" = 1 ] && ! {cli} status {vmid} | grep -q running; then",
        f"  echo '[lxcwatch] starting {s.what}'",
        f"  {cli} start {vmid}; rc=$?",
        "fi",
    ]


BUILDERS = {"app": _app_lines, "os": _os_lines, "release": _release_lines, "restart": _restart_lines,
            "snapshot": _snapshot_lines, "rollback": _rollback_lines}


def build_script(s: JobSpec) -> str:
    """The bash script a job runs on the node."""
    q = shlex.quote
    lines = ["#!/bin/bash", f"trap 'rm -f {LOGDIR}/{s.job_id}.token' EXIT"]
    if s.vm:
        lines.append(GX)
    lines.append(f"echo \"[lxcwatch] {s.kind} job {s.job_id} for {label(s.guest)} {s.vmid} started $(date -Is)\"")
    if s.snapshot:
        lines += [
            f"echo '[lxcwatch] creating snapshot {s.snapshot}'",
            f"if ! {s.cli} snapshot {s.vmid} {s.snapshot} --description {q(f'lxcwatch: before {s.kind} update')}; then",
            "  echo '[lxcwatch] snapshot failed, nothing was changed'",
            f"  echo '{MARK} {SNAPSHOT_FAILED}'",
            "  exit 0",
            "fi",
        ]
    lines += BUILDERS[s.kind](s)
    lines.append("echo \"[lxcwatch] finished $(date -Is) with exit code $rc\"")
    lines.append(f"echo \"{MARK} $rc\"")
    return "\n".join(lines) + "\n"


def node_script(job_id: str, vmid: int, kind: str, snapshot: str | None = None, target: str | None = None, **opts) -> str:
    """build_script() with the JobSpec fields as arguments."""
    return build_script(JobSpec(job_id, vmid, kind, snapshot=snapshot, target=target, **opts))


def node_update_script(job_id: str, node: str) -> str:
    """Package updates on a Proxmox node itself. Proxmox wants dist-upgrade
    (full-upgrade), never a plain upgrade. Nothing is rebooted: the log says
    when a new kernel needs one."""
    return "\n".join([
        "#!/bin/bash",
        f"echo \"[lxcwatch] node job {job_id} for {node} started $(date -Is)\"",
        "echo '[lxcwatch] updating packages on the Proxmox node'",
        "export DEBIAN_FRONTEND=noninteractive",
        f"apt-get update && apt-get -y {APT_OPTS} dist-upgrade",
        "rc=$?",
        NEWEST_KERNEL,
        'if [ $rc -eq 0 ] && [ -n "$kn" ] && [ "$kn" != "$kr" ]; then',
        '  echo "[lxcwatch] kernel $kn is installed; the node keeps running $kr until you reboot it"',
        "fi",
        "echo \"[lxcwatch] finished $(date -Is) with exit code $rc\"",
        f"echo \"{MARK} $rc\"",
    ]) + "\n"


class JobError(Exception):
    """A job can't start (or failed to): the message says why."""


class JobNotFound(JobError):
    """No such guest or node."""


def _job_id(name: str | int) -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{name}-{secrets.token_hex(2)}"


class Jobs:
    def __init__(self, cfg: Config, ssh: SSH, db: DB, cluster: Cluster):
        self.cfg, self.ssh, self.db, self.cluster = cfg, ssh, db, cluster
        self.sem = asyncio.Semaphore(max(1, cfg.job_concurrency))
        # vmid, or "node:<name>" for a node's own update -> job id. Shared with
        # Cluster, which skips scanning guests that have a job running.
        self.active: dict[int | str, str] = cluster.active
        self.subs: dict[str, set[asyncio.Queue]] = {}
        self.tasks: set[asyncio.Task] = set()
        # Set once a job has finished and its follow-up rescan is done.
        self.done: dict[str, asyncio.Event] = {}
        self._pending: dict[str, list[str]] = {}  # log lines not in the database yet
        self._flush_handle: asyncio.TimerHandle | None = None

    def busy(self, key: int | str) -> bool:
        return key in self.active

    def spawn(self, coro) -> None:
        """Run `coro` in the background, keeping a reference so it isn't collected."""
        task = asyncio.create_task(coro)
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    def _check(self, row: dict, kind: str, target: str | None, restart: str, description: str | None,
               packages: list[str] | None) -> None:
        """Raise JobError if this job can't run on this guest now."""
        vmid = row["vmid"]
        who = f"{label(guest_type(row))} {vmid}"
        if kind not in KINDS:
            raise JobError(f"unknown job kind {kind!r}")
        if restart not in RESTART_MODES:
            raise JobError(f"restart must be one of {', '.join(RESTART_MODES)}")
        if self.busy(vmid):
            raise JobError(f"{who} already has a job running")
        if self.busy(f"node:{row['node']}"):
            raise JobError(f"node {row['node']} is updating its own packages; try again when that's done")
        if kind in ("app", "os", "restart", "release") and row["status"] != "running":
            raise JobError(f"{who} is {row['status']}, start it first")
        # Updates need room to unpack. Restarts, snapshots and rollbacks don't, and help recover.
        disk = disk_state(row["info"] or {}, self.cfg.disk_min_free_mb) if kind in UPDATE_KINDS else None
        if disk and disk["level"] == "low":
            raise JobError(f"{who} has only {disk['free_kb'] // 1024} MB free on {disk['mount']}, below the "
                           f"{self.cfg.disk_min_free_mb} MB an update needs; free some space and rescan")
        if kind == "release" and guest_type(row) == "qemu":
            raise JobError("Debian release upgrades are only available for containers")
        if kind == "release" and not (row["info"] or {}).get("release"):
            raise JobError(f"{who} has no release upgrade available")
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

    def start(self, vmid: int, kind: str, snapshot: bool, target: str | None = None, restart: str = "never",
              description: str | None = None, packages: list[str] | None = None, auto: bool = False) -> str:
        row = self.db.container(vmid)
        if not row:
            raise JobNotFound(f"guest {vmid} not found")
        self._check(row, kind, target, restart, description, packages)
        info = row["info"] or {}
        run_script, compose = app_plan(info) if kind == "app" else (False, [])
        if kind == "app" and not (run_script or compose):
            raise JobError(f"{label(guest_type(row))} {vmid} has no community-scripts update command or docker compose apps")
        if kind == "release":
            target = f"{info['release']['from']}:{info['release']['to']}"
        job_id = _job_id(vmid)
        snap = f"{AUTO_SNAPSHOT_PREFIX}{job_id[:15]}" if snapshot and kind in UPDATE_KINDS else None
        guest = guest_type(row)
        spec = JobSpec(job_id, vmid, kind, snapshot=snap, target=target, guest=guest,
                       token=kind == "app" and run_script and guest == "lxc" and bool(self.cfg.github_token),
                       restart=restart if kind == "os" else "never", description=description, packages=packages,
                       run_script=run_script, compose=compose, prune=self.cfg.docker_prune)
        self.db.create_job(job_id, vmid, row["node"], kind, snap or target, auto=auto)
        self._launch(vmid, row["node"], job_id, build_script(spec), token=spec.token, snap=snap)
        return job_id

    def start_node(self, node: str) -> str:
        """Update the packages of a Proxmox node itself. Never automatic."""
        if node not in self.cluster.nodes:
            raise JobNotFound(f"node {node} not found")
        if not next((n["online"] for n in self.cluster.node_info if n["name"] == node), False):
            raise JobError(f"node {node} is offline")
        key = f"node:{node}"
        if self.busy(key):
            raise JobError(f"node {node} is already updating")
        # Upgrading pve-container or qemu-server under a running job could break it.
        guests = {c["vmid"]: c["node"] for c in self.db.containers()}
        if any(guests.get(v) == node for v in self.active if isinstance(v, int)):
            raise JobError(f"a guest on {node} has a job running; try again when it's done")
        job_id = _job_id(node)
        self.db.create_job(job_id, 0, node, "node", None)
        self._launch(key, node, job_id, node_update_script(job_id, node))
        return job_id

    def _launch(self, key: int | str, node: str, job_id: str, script: str, token: bool = False, snap: str | None = None) -> None:
        self.active[key] = job_id
        self.done[job_id] = asyncio.Event()
        self.spawn(self._run(job_id, key, node, script, token, snap))

    def resume(self) -> None:
        for job in self.db.unfinished_jobs():
            if job["status"] == "queued":
                self.db.update_job(job["id"], status="failed", finished_at=time.time())
                self.db.append_log(job["id"], "[lxcwatch] lxcwatch restarted before this job started\n")
                continue
            key = f"node:{job['node']}" if job["kind"] == "node" else job["vmid"]
            self.active[key] = job["id"]
            self.done[job["id"]] = asyncio.Event()
            seen = len(job["log"].splitlines())
            self.spawn(self._resume(job, key, seen))

    async def _resume(self, job: dict, key: int | str, seen: int) -> None:
        try:
            addr = await self.cluster.resolve(job["node"])
            r = await self.ssh.run(addr, f"test -f {LOGDIR}/{job['id']}.log", timeout=30)
            if not r.ok:
                raise JobError("job log is gone from the node (rebooted?), result unknown")
            # Fails fast if the job died while we were away; else we follow it.
            await self._exit_code_if_dead(addr, job["id"])
            rc = await self._follow(job["id"], addr, seen)
            # The snapshot column holds the update's automatic snapshot, or a target (release "<from>:<to>").
            snap = job["snapshot"] if job["kind"] in UPDATE_KINDS and (job["snapshot"] or "").startswith(AUTO_SNAPSHOT_PREFIX) else None
            await self._finish(job["id"], key, job["node"], snap, rc)
        except Exception as e:
            self._fail(job["id"], key, e)

    async def _run(self, job_id: str, key: int | str, node: str, script: str, token: bool, snap: str | None) -> None:
        try:
            async with self.sem:
                self.db.update_job(job_id, status="running")
                addr = await self.cluster.resolve(node)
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
            await self._finish(job_id, key, node, snap, rc)
        except Exception as e:
            self._fail(job_id, key, e)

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

    # the log: subscribers get each line at once, the database in batches

    def _emit(self, job_id: str, line: str) -> None:
        buf = self._pending.setdefault(job_id, [])
        buf.append(line + "\n")
        for q in self.subs.get(job_id, ()):
            q.put_nowait(line)
        if len(buf) >= FLUSH_LINES:
            self.flush(job_id)
        elif self._flush_handle is None:
            try:
                self._flush_handle = asyncio.get_running_loop().call_later(FLUSH_DELAY, self._flush_all)
            except RuntimeError:  # no event loop (tests): write now
                self.flush(job_id)

    def _flush_all(self) -> None:
        self._flush_handle = None
        for job_id in list(self._pending):
            self.flush(job_id)

    def flush(self, job_id: str) -> None:
        """Write a job's buffered log lines to the database now."""
        text = "".join(self._pending.pop(job_id, ()))
        if text:
            self.db.append_log(job_id, text)

    async def wait(self, job_id: str) -> dict:
        """Wait for a job to finish, follow-up rescan included; returns its final row."""
        event = self.done.get(job_id)
        if event:
            await event.wait()
        return self.db.job(job_id)

    async def wait_until_free(self, key: int | str) -> None:
        """Wait until no job runs on this guest (vmid) or node ("node:<name>")."""
        while job_id := self.active.get(key):
            if job_id in self.done:
                await self.wait(job_id)
            else:  # between finishing and leaving `active`
                await asyncio.sleep(1)

    def _close(self, job_id: str, key: int | str) -> None:
        self.flush(job_id)
        self.active.pop(key, None)
        for q in self.subs.get(job_id, ()):
            q.put_nowait(None)

    def _fail(self, job_id: str, key: int | str, error: Exception) -> None:
        log.warning("job %s failed: %s", job_id, error)
        self._emit(job_id, f"[lxcwatch] error: {error}")
        self.flush(job_id)
        self.db.update_job(job_id, status="failed", finished_at=time.time())
        self._close(job_id, key)
        self._settled(job_id)

    async def _finish(self, job_id: str, key: int | str, node: str, snap: str | None, rc: int) -> None:
        status = "success" if rc == 0 else "failed"
        try:
            addr = await self.cluster.resolve(node)
            await self.ssh.run(addr, f"rm -f {LOGDIR}/{job_id}.sh {LOGDIR}/{job_id}.log {LOGDIR}/{job_id}.token", timeout=30)
        except Exception as e:
            log.info("cleaning up job %s on %s: %s", job_id, node, e)
        if status == "success" and snap and self.cfg.keep_snapshots > 0:
            await self._prune(job_id, key)
        if status == "failed" and snap and rc != SNAPSHOT_FAILED:
            self._emit(job_id, f"[lxcwatch] update failed; snapshot {snap} is available to roll back to")
        self.flush(job_id)
        self.db.update_job(job_id, status=status, rc=rc, finished_at=time.time())
        self._close(job_id, key)
        try:
            if isinstance(key, str):  # node:<name>
                await self.cluster.scan_node(node)
            else:
                await self.cluster.scan_one(key, after_job=True)
        finally:
            self._settled(job_id)

    def _settled(self, job_id: str) -> None:
        """Job finished and its follow-up rescan is done; wake wait()ers."""
        event = self.done.pop(job_id, None)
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
