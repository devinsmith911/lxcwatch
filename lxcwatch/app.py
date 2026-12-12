import asyncio
import contextlib
import hashlib
import json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request, WebSocket
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from pydantic import BaseModel

from . import __version__, auto, config, history, notify, shell
from .auth import ACCESS_HEADER, COOKIE, Auth
from .batch import BatchError, Batches
from .cluster import Cluster, stored_self_update
from .db import DB
from .guest import exec_cmd, guest_type
from .jobs import CLEAR_FAILURES, RESTART_MODES, JobError, JobNotFound, Jobs
from .probe import disk_state
from .release import container_checks, host_check, host_checks
from .ssh import SSH
from .upstream import FORGE_WEB, Upstream, compare_url, is_retired, pkg_change, releases_between

logging.basicConfig(level=os.environ.get("LXCWATCH_LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("lxcwatch")

STATIC = os.path.join(os.path.dirname(__file__), "static")

# The services, built by init() when lxcwatch starts (or by a test), not at
# import time, so importing this module doesn't need a configuration.
cfg: config.Config | None = None
db: DB | None = None
ssh: SSH | None = None
upstream: Upstream | None = None
auth: Auth | None = None
cluster: Cluster | None = None
jobs: Jobs | None = None
batches: Batches | None = None
autoupd: auto.AutoUpdater | None = None


def init(conf: config.Config | None = None) -> None:
    """Build the services from `conf` (default: the environment)."""
    global cfg, db, ssh, upstream, auth, cluster, jobs, batches, autoupd, last_attempt
    cfg = conf or config.load()
    db = DB(cfg.data_dir)
    ssh = SSH(cfg)
    upstream = Upstream(cfg)
    auth = Auth(cfg)
    cluster = Cluster(cfg, ssh, db, upstream)
    jobs = Jobs(cfg, ssh, db, cluster)
    batches = Batches(db, jobs)
    autoupd = auto.AutoUpdater(cfg, db, cluster, jobs, batches, upstream.http, summaries, lambda: full_scan(fresh=True))
    last_attempt = 0.0
    _summary_cache.clear()


async def full_scan(fresh: bool = False) -> None:
    await cluster.scan_all(fresh)
    await notify.send(cfg, db, upstream.http)


async def auto_loop() -> None:
    await asyncio.sleep(10)
    while True:
        try:
            await autoupd.tick()
        except Exception:
            log.exception("automatic update check failed")
        await asyncio.sleep(30)


# Scheduled scans run one interval after the last scan (scheduled, manual or
# a failed attempt), so restarting lxcwatch doesn't trigger a scan by itself.
STARTED_AT = time.time()
last_attempt = 0.0


def last_scan_at() -> float:
    return db.get_json("last_scan", {}).get("at", 0.0)


def next_scan_at() -> float | None:
    if cfg.scan_interval_minutes <= 0:
        return None
    base = max(last_scan_at(), last_attempt)
    if cfg.scan_on_startup == "never":
        base = max(base, STARTED_AT)
    return base + cfg.scan_interval_minutes * 60


async def scheduled_scan() -> None:
    global last_attempt
    last_attempt = time.time()
    try:
        await full_scan()
    except Exception:
        log.exception("scheduled scan failed")


async def scheduler() -> None:
    await asyncio.sleep(5)
    if cfg.scan_on_startup == "always" or (cfg.scan_on_startup == "overdue" and not last_scan_at()):
        await scheduled_scan()
    while True:
        due = next_scan_at()
        if due is None:
            return
        # Re-check every minute: a manual scan in the meantime moves the schedule.
        if time.time() >= due and not cluster.scan_lock.locked():
            await scheduled_scan()
        await asyncio.sleep(min(60, max(1, due - time.time())))


async def refresh_discovery() -> None:
    try:
        await cluster.discover()
    except Exception as e:
        log.warning("startup discovery failed: %s", e)


@contextlib.asynccontextmanager
async def lifespan(app: FastAPI):
    if cfg is None:
        init()
    cluster.forget_ignored()
    jobs.resume()
    # Refresh lxcwatch's own update notice now rather than at the next scan.
    jobs.spawn(cluster.check_self_update())
    # One quick look at the cluster (no guest scans), so nodes and the
    # connection status are current within seconds of a restart.
    jobs.spawn(refresh_discovery())
    task = asyncio.create_task(scheduler())
    auto_task = asyncio.create_task(auto_loop())
    yield
    task.cancel()
    auto_task.cancel()
    await upstream.close()


app = FastAPI(title="lxcwatch", lifespan=lifespan, docs_url=None, redoc_url=None)


OPEN_PATHS = {"/healthz", "/manifest.webmanifest", "/login", "/api/login"}


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    path = request.url.path
    # Every state-changing request needs this header: a cross-site form can't
    # add it, and fetch() can't without a CORS preflight we never allow.
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get("x-requested-with") != "lxcwatch":
        return JSONResponse({"detail": "missing X-Requested-With header"}, status_code=403)
    if path in OPEN_PATHS or path in PUBLIC_FILES:
        return await call_next(request)
    # Access goes first so the page can show it even alongside a password session.
    request.state.access_email = await auth.check_access(request.headers.get(ACCESS_HEADER))
    if request.state.access_email or auth.check_session(request.cookies.get(COOKIE)):
        return await call_next(request)
    # Basic auth for API clients, under the same lockout as the sign-in page.
    basic = auth.check_basic_limited(request.headers.get("authorization", ""), _client(request))
    if basic is None:
        return JSONResponse({"detail": "Too many failed attempts. Try again in a few minutes."}, status_code=429)
    if basic:
        return await call_next(request)
    if path.startswith("/api/"):
        return JSONResponse({"detail": "not signed in"}, status_code=401)
    target = path + (f"?{request.url.query}" if request.url.query else "")
    return RedirectResponse(f"/login?next={quote(target, safe='')}" if target != "/" else "/login", status_code=303)


HOST_RE = re.compile(r"^[A-Za-z0-9.\-\[\]:]{1,255}$")


def _csp(host: str | None) -> str:
    # 'self' covers same-origin WebSockets in current browsers; the explicit
    # ws(s):// sources are for older Safari, which doesn't count them.
    sockets = f" ws://{host} wss://{host}" if host and HOST_RE.match(host) else ""
    return ("default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
            f"connect-src 'self'{sockets}; font-src 'self'; object-src 'none'; base-uri 'none'; "
            "frame-ancestors 'none'; form-action 'self'")


# Added after auth_middleware, so it wraps it and covers its responses too.
@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    h = response.headers
    h.setdefault("X-Content-Type-Options", "nosniff")
    h.setdefault("Referrer-Policy", "same-origin")
    h.setdefault("X-Frame-Options", "DENY")
    h.setdefault("Content-Security-Policy", _csp(request.headers.get("host")))
    return response


@app.exception_handler(JobNotFound)
async def job_not_found(request: Request, e: JobNotFound):
    return JSONResponse({"detail": str(e)}, status_code=404)


@app.exception_handler(JobError)
async def job_error(request: Request, e: JobError):
    return JSONResponse({"detail": str(e)}, status_code=409)


def error_text(e: Exception, limit: int = 500) -> str:
    """An error for the browser: one line, not too long (SSH errors can be chatty)."""
    text = " ".join(str(e).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def container_or_404(vmid: int) -> dict:
    ct = db.container(vmid)
    if not ct:
        raise HTTPException(404, "container not found")
    return ct


class LoginRequest(BaseModel):
    username: str
    password: str


@app.get("/login")
async def login_page(request: Request):
    if auth.check_session(request.cookies.get(COOKIE)) or await auth.check_access(request.headers.get(ACCESS_HEADER)):
        return RedirectResponse("/", status_code=303)
    return FileResponse(os.path.join(STATIC, "login.html"), headers={"Cache-Control": "no-cache"})


def _secure_cookie(request: Request) -> bool:
    """HTTPS as the browser sees it. Behind a reverse proxy uvicorn only learns
    the scheme from proxies it trusts (FORWARDED_ALLOW_IPS), so an https public
    address counts too."""
    public = notify.load_settings(cfg, db).get("public_url") or ""
    return request.url.scheme == "https" or public.startswith("https://")


@app.post("/api/login")
async def login(req: LoginRequest, request: Request):
    client = _client(request)
    if auth.locked_out(client):
        raise HTTPException(429, "Too many failed attempts. Try again in a few minutes.")
    if not auth.check_credentials(req.username, req.password):
        auth.record_failure(client)
        log.warning("failed login for %r from %s", req.username, client)
        raise HTTPException(401, "Wrong username or password.")
    auth.reset(client)
    token, max_age = auth.issue()
    resp = JSONResponse({"ok": True})
    resp.set_cookie(COOKIE, token, max_age=max_age, httponly=True, samesite="strict",
                    secure=_secure_cookie(request), path="/")
    return resp


class LogoutRequest(BaseModel):
    everywhere: bool = False  # sign out every browser, not just this one


@app.post("/api/logout")
async def logout(req: LogoutRequest | None = None):
    if req and req.everywhere:
        auth.revoke_all()
        log.info("signed out every session")
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(COOKIE, path="/")
    return resp


@app.get("/healthz")
async def healthz():
    return {"ok": True}


# Icons are fetched by browsers and home-screen shortcuts without credentials,
# and the sign-in page needs its scripts before anyone is signed in.
PUBLIC_FILES = {
    "/favicon.ico": "image/x-icon",
    "/icon.svg": "image/svg+xml",
    "/icon-192.png": "image/png",
    "/icon-512.png": "image/png",
    "/apple-touch-icon.png": "image/png",
    "/theme.js": "text/javascript",
    "/login.js": "text/javascript",
}
MANIFEST = {
    "name": "lxcwatch",
    "short_name": "lxcwatch",
    "start_url": "/",
    "display": "standalone",
    "background_color": "#f3f5fb",
    "theme_color": "#4f46e5",
    "icons": [
        {"src": "/icon-192.png", "sizes": "192x192", "type": "image/png"},
        {"src": "/icon-512.png", "sizes": "512x512", "type": "image/png"},
        {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"},
    ],
}


@app.get("/manifest.webmanifest")
async def manifest():
    return JSONResponse(MANIFEST, media_type="application/manifest+json")


def _static_file(path: str, media_type: str, cache: str):
    async def handler():
        return FileResponse(os.path.join(STATIC, path.lstrip("/")), media_type=media_type, headers={"Cache-Control": cache})
    return handler


for _path, _type in PUBLIC_FILES.items():
    # Scripts change with an upgrade; icons hardly ever.
    _cache = "no-cache" if _type == "text/javascript" else "public, max-age=86400"
    app.add_api_route(_path, _static_file(_path, _type, _cache), methods=["GET"], include_in_schema=False)


# The dashboard's own files. They need a sign-in like the page itself, and
# no-cache so an upgrade never pairs a new page with old scripts.
APP_FILES = {
    f"/{folder}/{name}": {".css": "text/css", ".js": "text/javascript"}[os.path.splitext(name)[1]]
    for folder in ("css", "js", "vendor")
    for name in sorted(os.listdir(os.path.join(STATIC, folder)))
    if name.endswith((".css", ".js"))
}

for _path, _type in APP_FILES.items():
    app.add_api_route(_path, _static_file(_path, _type, "no-cache"), methods=["GET"], include_in_schema=False)


@app.get("/")
async def index():
    return FileResponse(os.path.join(STATIC, "index.html"), headers={"Cache-Control": "no-cache"})


# ---- What the dashboard gets per guest and node ----

@dataclass
class SummaryContext:
    """What _summary() needs beyond the guest's own row, loaded once per list."""
    policies: dict[int, dict] = field(default_factory=dict)
    last_run: dict = field(default_factory=dict)
    latest_jobs: dict[int, dict] = field(default_factory=dict)
    app_ok: dict[int, float] = field(default_factory=dict)  # last successful app job
    any_ok: dict[int, float] = field(default_factory=dict)  # last successful app or package job

    @classmethod
    def load(cls) -> "SummaryContext":
        return cls(db.auto_policies(), (autoupd.last_run() if autoupd else None) or {}, db.latest_jobs(),
                   db.last_successes(("app",)), db.last_successes())


def last_success_at(info: dict, vmid: int, ctx: SummaryContext) -> float:
    """Latest sign that a community-script run succeeded in this container."""
    times = [info.get("update_mtime") or 0, ctx.app_ok.get(vmid, 0.0)]
    times += [t for path, t in info.get("vertimes", {}).items() if not path.endswith(".pending")]
    return max(times)


def with_change(pkgs: list[dict]) -> list[dict]:
    """Pending packages, each with what kind of change it is (new, patch, version)."""
    return [{**p, "change": pkg_change(p)} for p in pkgs]


def pkg_fields(info: dict) -> dict:
    pkgs = info.get("packages", [])
    return {"packages": with_change(pkgs), "pkg_count": len(pkgs), "pkg_security": sum(1 for p in pkgs if p["security"]),
            "pkgmgr": info.get("pkgmgr"), "disk": disk_state(info, cfg.disk_min_free_mb)}


def _summary(ct: dict, ctx: SummaryContext | None = None) -> dict:
    ctx = ctx or SummaryContext.load()
    vmid = ct["vmid"]
    info = ct["info"] or {}
    pol = ctx.policies.get(vmid) or {}
    last_auto = next((s for s in ctx.last_run.get("steps", [])[::-1] if s["vmid"] == vmid), None) \
        or next(({"status": "skipped", "note": s["reason"]} for s in ctx.last_run.get("skipped", []) if s["vmid"] == vmid), None)
    ok_at = last_success_at(info, vmid, ctx) if info.get("failures") else 0
    # A failure followed by a successful run is history, not a problem.
    failures = [{**f, "superseded": bool(f.get("at") and ok_at > f["at"])} for f in info.get("failures", [])]
    comps = info.get("components", [])
    slug = info.get("slug")
    return {
        "vmid": vmid,
        "type": guest_type(ct),
        "node": ct["node"],
        "name": ct["name"],
        "status": ct["status"],
        "tags": [t for t in (ct["tags"] or "").replace(",", ";").split(";") if t],
        "os": info.get("os"),
        "script": info.get("script"),
        "script_url": f"{upstream.script_base(info.get('script_base'))}/ct/{quote(info['script'])}.sh" if info.get("script") else None,
        "script_page": f"{cfg.website_url}/scripts/{quote(slug)}" if slug else None,
        "script_state": info.get("script_state"),
        "retired": is_retired(info.get("script_state")),
        "components": comps,
        # Apps run with docker compose; their services are components with source "compose".
        "compose": [{"name": p["name"], "working_dir": p["working_dir"]} for p in info.get("compose_projects", [])],
        "docker": info.get("docker"),
        "outdated": sum(1 for c in comps if c["state"] == "outdated"),
        **pkg_fields(info),
        "held_upgrades": with_change(info.get("held_upgrades", [])),
        "lxcwatch_host": bool(info.get("lxcwatch_host")),
        "auto": {
            "policy": pol.get("policy", "off"),
            "rollback": bool(pol.get("rollback")),
            "paused": auto.is_paused(pol, ctx.any_ok.get(vmid, 0.0)),
            "paused_reason": pol.get("paused_reason"),
            "last": last_auto,
        },
        # Package lists that couldn't be refreshed: "up to date" may be stale.
        "pkg_stale": bool(info.get("pkg_refresh_failed") or info.get("pkg_refresh_errors")),
        "pkg_refresh_errors": info.get("pkg_refresh_errors", []),
        "pkg_warnings": info.get("pkg_warnings", []),
        "reboot_required": info.get("reboot_required", False),
        "stale_procs": info.get("stale_procs", []),
        "release": info.get("release"),
        "failures": failures,
        "restart_needed": bool(info.get("reboot_required") or info.get("stale_procs") or info.get("kernel_installed")),
        "kernel": info.get("kernel"),
        "kernel_installed": info.get("kernel_installed"),
        "upstream_errors": info.get("upstream_errors", []),
        "error": ct["error"],
        "scanned_at": ct["scanned_at"],
        "started_at": ct.get("started_at"),
        "scanning": vmid in cluster.scanning,
        "job": jobs.active.get(vmid),
        "last_job": ctx.latest_jobs.get(vmid),
    }


# summaries() runs on every dashboard poll (every 5 seconds per open page), so
# it's rebuilt only when something it depends on changed.
_summary_cache: dict = {}


def summaries() -> list[dict]:
    key = (db.version, tuple(sorted(cluster.scanning)), tuple(sorted(jobs.active.items(), key=lambda kv: str(kv[0]))))
    if _summary_cache.get("key") != key:
        ctx = SummaryContext.load()
        _summary_cache.update(key=key, rows=[_summary(ct, ctx) for ct in db.containers()])
    return _summary_cache["rows"]


def node_summaries() -> list[dict]:
    """The Proxmox nodes, with their own pending updates."""
    scans = cluster.node_scans()
    latest = db.latest_node_jobs()
    out = []
    for n in cluster.node_info:
        scan = scans.get(n["name"]) or {}
        info = scan.get("info") or {}
        out.append({
            "name": n["name"], "online": n["online"], "address": n["address"],
            "scanned_at": scan.get("scanned_at"), "error": scan.get("error"),
            "os": info.get("os"), "pve": info.get("pve"), "kernel": info.get("kernel"),
            "kernel_installed": info.get("kernel_installed"),
            "reboot_needed": bool(info.get("kernel_installed") or info.get("reboot_required")),
            # From the scan's own time, so it stays put between scans.
            "started_at": scan["scanned_at"] - info["uptime"] if info.get("uptime") and scan.get("scanned_at") else None,
            **pkg_fields(info),
            "scanning": n["name"] in cluster.node_scanning,
            "job": jobs.active.get(f"node:{n['name']}"),
            "last_job": latest.get(n["name"]),
        })
    return out


@app.get("/api/containers")
async def containers(request: Request):
    body = {
        "containers": summaries(),
        "auto": _auto_status(),
        "scan": {
            "running": cluster.scan_lock.locked(),
            "progress": cluster.scan_progress,
            "last": db.get_json("last_scan"),
            "error": cluster.last_error,
            "interval_minutes": cfg.scan_interval_minutes,
            "next_at": next_scan_at(),
        },
        "batch": batches.current,
        "update_order": auto.load_order(db),
        "nodes": node_summaries(),
        "self_update": stored_self_update(db),
        "version": __version__,
        "shell": cfg.shell,
        "access_email": request.state.access_email,
        "connection": {
            "host": cfg.pve_host,
            "user": cfg.ssh_user,
            "port": cfg.ssh_port,
            "cluster": cluster.cluster_name,
            "nodes": cluster.node_info,
            **cluster.contact,
        },
    }
    # Mostly nothing changes between polls: let the browser revalidate with
    # the ETag (304, no body) and the page skip redrawing.
    content = json.dumps(body, separators=(",", ":")).encode()
    etag = '"' + hashlib.sha1(content).hexdigest()[:20] + '"'
    headers = {"ETag": etag, "Cache-Control": "no-cache"}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=headers)
    return Response(content, media_type="application/json", headers=headers)


@app.post("/api/scan", status_code=202)
async def scan():
    if not cluster.scan_lock.locked():
        jobs.spawn(full_scan(fresh=True))  # manual: fetch fresh release data
    return {"started": True}


@app.post("/api/containers/{vmid}/scan")
async def scan_one(vmid: int):
    await cluster.scan_one(vmid, fresh=True)
    return _summary(container_or_404(vmid))


class UpdateRequest(BaseModel):
    vmids: list[int]
    kind: str  # app | os
    snapshot: bool = False
    restart: str = "auto"  # package updates only: auto | always | never


class BatchRequest(BaseModel):
    vmids: list[int]
    kinds: list[str]  # app and/or os
    snapshot: bool = False
    restart: str = "auto"
    stop_on_failure: bool = False
    only: dict[int, list[str]] | None = None  # per-container kinds


def _check_restart(restart: str) -> None:
    if restart not in RESTART_MODES:
        raise HTTPException(400, f"restart must be {', '.join(RESTART_MODES[:-1])} or {RESTART_MODES[-1]}")


def _auto_status() -> dict:
    s = auto.load_settings(db)
    return {"enabled": s["enabled"], "next_at": auto.next_window(time.time(), s), "running": autoupd.running,
            "last_run": autoupd.last_run(), "settings": s}


class SettingsRequest(BaseModel):
    auto: dict


@app.get("/api/settings")
async def get_settings():
    return {"auto": auto.load_settings(db), "server_time": time.time(), "timezone": time.strftime("%Z"),
            "utc_offset": time.strftime("%z"), "status": _auto_status()}


@app.put("/api/settings")
async def put_settings(req: SettingsRequest):
    try:
        s = auto.validate_settings(req.auto)
    except ValueError as e:
        raise HTTPException(400, str(e))
    db.set_json("auto_settings", s)
    return await get_settings()


class NotifyRequest(BaseModel):
    notify: dict


@app.get("/api/notify")
async def get_notify():
    return notify.public_settings(cfg, db)


@app.put("/api/notify")
async def put_notify(req: NotifyRequest):
    try:
        notify.save_settings(cfg, db, req.notify)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return notify.public_settings(cfg, db)


@app.post("/api/notify/test")
async def notify_test(req: NotifyRequest):
    try:
        return {"results": await notify.send_test(cfg, db, upstream.http, req.notify)}
    except ValueError as e:
        raise HTTPException(400, str(e))


class AutoPolicyRequest(BaseModel):
    vmids: list[int]
    policy: str
    rollback: bool | None = None  # None keeps each container's current setting


@app.post("/api/auto/policy")
async def set_auto_policy(req: AutoPolicyRequest):
    if req.policy not in auto.POLICIES:
        raise HTTPException(400, f"policy must be one of {', '.join(auto.POLICIES)}")
    known = {c["vmid"] for c in db.containers()}
    current = db.auto_policies()
    for vmid in req.vmids:
        if vmid not in known:
            raise HTTPException(404, f"CT {vmid} not found")
        rollback = req.rollback if req.rollback is not None else bool((current.get(vmid) or {}).get("rollback"))
        db.set_auto_policy(vmid, req.policy, rollback)
    return {"ok": True}


@app.post("/api/containers/{vmid}/auto/resume")
async def resume_auto(vmid: int):
    container_or_404(vmid)
    db.pause_auto(vmid, None)
    return {"ok": True}


@app.post("/api/batch")
async def start_batch(req: BatchRequest):
    _check_restart(req.restart)
    try:
        return batches.start(req.vmids, req.kinds, req.snapshot, req.restart, req.stop_on_failure, req.only)
    except BatchError as e:
        raise HTTPException(409, str(e))


class OrderRequest(BaseModel):
    vmids: list[int]


@app.post("/api/update-order")
async def save_update_order(req: OrderRequest):
    """The order Update all and automatic updates go through the guests."""
    db.set_json("update_order", list(dict.fromkeys(req.vmids))[:10000])
    return {"update_order": auto.load_order(db)}


@app.post("/api/batch/stop")
async def stop_batch():
    batches.stop()
    return batches.current


@app.post("/api/batch/dismiss")
async def dismiss_batch():
    batches.dismiss()
    return {"ok": True}


@app.post("/api/update")
async def update(req: UpdateRequest):
    if req.kind not in ("app", "os"):
        raise HTTPException(400, "kind must be app or os")
    _check_restart(req.restart)
    started, errors = {}, {}
    for vmid in req.vmids:
        try:
            started[vmid] = jobs.start(vmid, req.kind, req.snapshot, restart=req.restart)
        except JobError as e:
            errors[vmid] = str(e)
    return {"jobs": started, "errors": errors}


@app.get("/api/containers/{vmid}/snapshots")
async def snapshots(vmid: int):
    try:
        return await cluster.snapshots(vmid)
    except KeyError:
        raise HTTPException(404, "container not found")
    except Exception as e:
        raise HTTPException(502, error_text(e))


@app.post("/api/containers/{vmid}/clear-failures")
async def clear_failures(vmid: int):
    """Delete community-scripts failure flags in the container (logs are kept)."""
    ct = container_or_404(vmid)
    if ct["status"] != "running":
        raise HTTPException(409, "container is not running")
    if jobs.busy(vmid):
        raise HTTPException(409, "a job is running on this container")
    addr = await cluster.resolve(ct["node"])
    r = await ssh.run(addr, exec_cmd(guest_type(ct), vmid, CLEAR_FAILURES), timeout=60)
    if not r.ok:
        raise HTTPException(502, error_text(r.err) or f"exit {r.rc}")
    await cluster.scan_one(vmid)
    return _summary(container_or_404(vmid))


@app.get("/api/containers/{vmid}/release-check")
async def release_check(vmid: int):
    """Pre-checks for a Debian release upgrade: container state plus the host's support."""
    ct = container_or_404(vmid)
    info = ct["info"] or {}
    rel = info.get("release")
    if not rel:
        raise HTTPException(409, "no release upgrade available for this container")
    checks = container_checks(info, rel)
    try:
        addr = await cluster.resolve(ct["node"])
        r = await ssh.run(addr, host_check(vmid), timeout=30)
        checks += host_checks(r.out, rel["target"])
    except Exception as e:
        checks.append({"level": "warn", "text": f"Couldn't check the Proxmox host: {error_text(e)}"})
    if ct["status"] != "running":
        checks.append({"level": "block", "text": f"The container is {ct['status']}; start it first."})
    return {"release": rel, "checks": checks, "blocked": any(c["level"] == "block" for c in checks)}


class ReleaseRequest(BaseModel):
    snapshot: bool = True


# The job routes below let JobError through: the handlers above turn it into
# 409 (or 404 for an unknown guest or node).

@app.post("/api/containers/{vmid}/release-upgrade")
async def release_upgrade(vmid: int, req: ReleaseRequest):
    return {"job": jobs.start(vmid, "release", req.snapshot)}


@app.post("/api/containers/{vmid}/restart")
async def restart(vmid: int):
    return {"job": jobs.start(vmid, "restart", False)}


class SnapshotRequest(BaseModel):
    name: str
    description: str | None = None


@app.post("/api/containers/{vmid}/snapshots")
async def take_snapshot(vmid: int, req: SnapshotRequest):
    """A manual snapshot, any time; never removed by the automatic cleanup."""
    return {"job": jobs.start(vmid, "snapshot", False, target=req.name.strip(),
                              description=(req.description or "").strip() or None)}


@app.post("/api/containers/{vmid}/snapshots/{name}/rollback")
async def rollback(vmid: int, name: str):
    return {"job": jobs.start(vmid, "rollback", False, target=name)}


@app.delete("/api/containers/{vmid}/snapshots/{name}")
async def delete_snapshot(vmid: int, name: str):
    if jobs.busy(vmid):
        raise HTTPException(409, "a job is running on this container")
    try:
        await cluster.delete_snapshot(vmid, name)
    except KeyError:
        raise HTTPException(404, "container not found")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, error_text(e))
    return {"deleted": name}


REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


@app.get("/api/releases")
async def releases(forge: str, repo: str, installed: str | None = None, target: str | None = None):
    """Release notes between the installed and target versions."""
    if forge not in FORGE_WEB or not REPO_RE.match(repo):
        raise HTTPException(400, "bad forge or repo")
    try:
        rels = await upstream.releases(forge, repo)
    except Exception as e:
        raise HTTPException(502, f"could not fetch releases: {error_text(e)}")
    out = releases_between(rels, installed, target)
    out["compare_url"] = (
        compare_url(forge, repo, out["installed_tag"], out["target_tag"])
        if out.get("installed_tag") and out.get("target_tag") and out["installed_tag"] != out["target_tag"] else None
    )
    return out


@app.post("/api/nodes/{name}/update")
async def update_node(name: str):
    return {"job": jobs.start_node(name)}


@app.post("/api/nodes/{name}/scan")
async def scan_node(name: str):
    if name not in cluster.nodes:
        raise HTTPException(404, "node not found")
    await cluster.scan_node(name)
    return {"ok": True}


@app.get("/api/jobs")
async def job_list(vmid: int | None = None, limit: int = 50, node: str | None = None):
    rows = db.jobs(vmid, min(limit, 200), node=node)
    # What each job changed, from the version history.
    found = db.job_changes([j["id"] for j in rows])
    for j in rows:
        j["changes"] = history.summary(found.get(j["id"], []))
    return rows


@app.get("/api/containers/{vmid}/changes")
async def container_changes(vmid: int):
    return db.changes(vmid)


@app.get("/api/jobs/{job_id}")
async def job(job_id: str):
    jobs.flush(job_id)
    j = db.job(job_id)
    if not j:
        raise HTTPException(404, "job not found")
    return j


@app.get("/api/jobs/{job_id}/stream")
async def job_stream(job_id: str):
    if not db.job(job_id):
        raise HTTPException(404, "job not found")
    # Flush, subscribe and snapshot the log with no await in between, so no
    # line is missed or sent twice. A reconnecting browser gets the whole log
    # again and starts over (drawer.js clears it on open).
    jobs.flush(job_id)
    q = jobs.subscribe(job_id)
    backlog = db.job(job_id)

    def done_event() -> str:
        final = db.job(job_id)
        return f"event: done\ndata: {json.dumps({'status': final['status'], 'rc': final['rc']})}\n\n"

    async def events():
        try:
            for line in backlog["log"].splitlines():
                yield f"data: {json.dumps(line)}\n\n"
            if backlog["status"] not in ("queued", "running"):
                yield done_event()
                return
            while True:
                try:
                    line = await asyncio.wait_for(q.get(), 15)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                if line is None:
                    yield done_event()
                    return
                yield f"data: {json.dumps(line)}\n\n"
        finally:
            jobs.unsubscribe(job_id, q)

    return StreamingResponse(events(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


# ---- Shells ----
# The HTTP middleware doesn't see WebSockets, so this does its own checks.

@app.websocket("/api/containers/{vmid}/shell")
async def container_shell(ws: WebSocket, vmid: int, cols: int = 80, rows: int = 24):
    client = ws.client.host if ws.client else "unknown"
    email = await auth.check_access(ws.headers.get(ACCESS_HEADER))
    signed_in = email or auth.check_session(ws.cookies.get(COOKIE)) or auth.check_basic_limited(ws.headers.get("authorization", ""), client)
    if not (cfg.shell and signed_in and shell.same_origin(ws.headers.get("origin"), ws.headers.get("host"), cfg.public_url)):
        log.warning("refused a shell for CT %s from %s", vmid, client)
        await ws.close(code=1008)
        return
    await ws.accept()
    ct = db.container(vmid)
    error = ("container not found" if not ct
             else "The shell is only available for containers." if guest_type(ct) == "qemu"
             else f"CT {vmid} is {ct['status']}; start it first." if ct["status"] != "running" else None)
    if not error:
        try:
            addr = await cluster.resolve(ct["node"])
        except Exception as e:
            error = f"couldn't reach {ct['node']}: {error_text(e)}"
    if error:
        await ws.send_text(json.dumps({"error": error}))
        await ws.close()
        return
    who = f"{email} from {client}" if email else client
    log.info("shell opened in CT %s (%s) by %s", vmid, ct["name"], who)
    started = time.time()
    try:
        rc = await shell.bridge(ws, ssh.shell_argv(addr, f"pct enter {vmid}"), cols, rows)
    except Exception:
        log.exception("shell in CT %s failed", vmid)
        rc = "error"
    log.info("shell in CT %s closed after %ds (%s)", vmid, time.time() - started,
             "browser left" if rc is None else f"exit {rc}")
