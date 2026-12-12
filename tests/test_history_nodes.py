"""Version history, disk space, update order and the Proxmox nodes' own updates."""

import json
import subprocess
import time
from types import SimpleNamespace

import pytest

from lxcwatch import auto, history
from lxcwatch.db import DB
from lxcwatch.jobs import JobError, Jobs, node_update_script
from lxcwatch.probe import NODE_PROBE, disk_state, parse_node, parse_probe


def scan(os="Debian GNU/Linux 12 (bookworm)", comps=(), pkgs=(), pkgmgr="apt"):
    return {"os": os, "components": list(comps), "packages": list(pkgs), "pkgmgr": pkgmgr}


def pkg(name, frm, to):
    return {"name": name, "from": frm, "to": to, "security": False}


def test_history_diff():
    old = scan(comps=[{"name": "paperless", "installed": "3.2.1"},
                      {"source": "compose", "project": "web", "service": "app", "name": "app", "installed": "1.0"}],
               pkgs=[pkg("libc6", "2.36-9", "2.36-9+deb12u1"), pkg("curl", "7.88-1", "7.88-2"), pkg("newdep", None, "1.0"),
                     pkg("openssl", "3.0.1", "3.0.3")])
    new = scan(os="Debian GNU/Linux 13 (trixie)",
               comps=[{"name": "paperless", "installed": "3.3.3"},
                      {"source": "compose", "project": "web", "service": "app", "name": "app", "installed": "1.1"}],
               # curl is still pending, unchanged; openssl moved on to 3.0.2 and has another update.
               pkgs=[pkg("curl", "7.88-1", "7.88-2"), pkg("openssl", "3.0.2", "3.0.3")])
    got = history.diff(old, new)
    assert {"kind": "release", "name": "os", "old": "Debian GNU/Linux 12 (bookworm)", "new": "Debian GNU/Linux 13 (trixie)"} in got
    assert {"kind": "app", "name": "paperless", "old": "3.2.1", "new": "3.3.3"} in got
    assert {"kind": "compose", "name": "web/app", "old": "1.0", "new": "1.1"} in got
    pk = {c["name"]: (c["old"], c["new"]) for c in got if c["kind"] == "package"}
    assert pk == {"libc6": ("2.36-9", "2.36-9+deb12u1"), "newdep": (None, "1.0"), "openssl": ("3.0.1", "3.0.2")}


def test_history_needs_two_good_scans():
    assert history.diff(None, scan()) == []
    # No package manager in the new scan (it couldn't read them): no package changes.
    assert history.diff(scan(pkgs=[pkg("a", "1", "2")]), scan(pkgmgr=None)) == []


def test_history_job_window_and_db(tmp_path):
    now = time.time()
    jobs = [{"id": "running", "kind": "app", "finished_at": None},
            {"id": "recent", "kind": "os", "finished_at": now - 60},
            {"id": "old", "kind": "os", "finished_at": now - 3600}]
    assert history.job_for(jobs, now) == "recent"
    assert history.job_for(jobs[2:], now) is None
    assert history.job_for([{"id": "s", "kind": "snapshot", "finished_at": now}], now) is None
    db = DB(str(tmp_path))
    db.add_changes(5, [{"kind": "app", "name": "x", "old": "1", "new": "2"}, {"kind": "package", "name": "p", "old": "1", "new": "2"}], "j1", now)
    db.add_changes(5, [{"kind": "package", "name": "q", "old": "1", "new": "2"}], None, now - 400 * 86400)
    assert [c["name"] for c in db.changes(5)] == ["x", "p", "q"]
    assert history.summary(db.job_changes(["j1"])["j1"]) == {"items": [{"kind": "app", "name": "x", "old": "1", "new": "2"}], "packages": 1}
    db.prune_changes(now - history.KEEP_DAYS * 86400)
    assert [c["name"] for c in db.changes(5)] == ["x", "p"]


def test_disk_state():
    info = parse_probe("disk=10000000 4000000\nprobe_ok=1\n")
    assert disk_state(info, 500) == {"total_kb": 10000000, "free_kb": 4000000, "used_pct": 60, "level": "ok", "mount": "/"}
    assert disk_state({"disk_total_kb": 10000000, "disk_free_kb": 900000}, 500)["level"] == "warn"  # 91% full
    assert disk_state({"disk_total_kb": 100000000, "disk_free_kb": 800000}, 500)["level"] == "warn"  # under 1 GB
    assert disk_state({"disk_total_kb": 10000000, "disk_free_kb": 400000}, 500)["level"] == "low"
    assert disk_state({"disk_free_kb": 400000}, 500) is None  # no total, no verdict


def ct(vmid, **kw):
    base = {"vmid": vmid, "name": f"ct{vmid}", "status": "running", "job": None, "script": "app", "components": [],
            "packages": [pkg("curl", "1", "2")], "failures": [], "script_state": None, "pkg_stale": False, "lxcwatch_host": False}
    return {**base, **kw}


def test_plan_follows_update_order_and_skips_full_disks():
    s = auto.validate_settings({**auto.DEFAULTS, "enabled": True})
    cts = [ct(101), ct(102), ct(103), ct(104, disk={"level": "low", "free_kb": 100 * 1024})]
    pol = {v: {"policy": "packages"} for v in (101, 102, 103, 104)}
    steps, skipped = auto.plan(cts, pol, s, time.time(), {}, order=[103, 101])
    assert [st["vmid"] for st in steps] == [103, 101, 102]
    assert skipped == [{"vmid": 104, "name": "ct104", "reason": "only 100 MB free on /"}]


def test_load_order(tmp_path):
    db = DB(str(tmp_path))
    assert auto.load_order(db) == []
    db.set("update_order", json.dumps([3, "x", 1]))
    assert auto.load_order(db) == [3, 1]
    db.set("update_order", "not json")
    assert auto.load_order(db) == []


NODE_OUT = """os=Debian GNU/Linux 13 (trixie)
pve=pve-manager/9.1.1/42db4a6c (running kernel: 6.17.2-1-pve)
kernel=6.17.2-1-pve
kernel_installed=6.17.4-1-pve
uptime=86400
disk=30000000 12000000
pkgmgr=apt
pkg:proxmox-kernel-6.17 6.17.2-1 6.17.4-1 0 Proxmox:9/trixie
probe_ok=1
"""


def test_parse_node():
    n = parse_node(NODE_OUT)
    assert n["pve"].startswith("pve-manager/9.1.1") and n["kernel_installed"] == "6.17.4-1-pve" and n["uptime"] == 86400
    assert n["packages"] == [{"name": "proxmox-kernel-6.17", "from": "6.17.2-1", "to": "6.17.4-1", "security": False, "source": "Proxmox"}]
    assert n["probe_ok"] and n["disk_free_kb"] == 12000000


def test_node_scripts_are_valid_shell(tmp_path):
    for name, text in (("probe.sh", NODE_PROBE), ("job.sh", node_update_script("j1", "pve1"))):
        f = tmp_path / name
        f.write_text(text)
        assert subprocess.run(["bash", "-n", str(f)]).returncode == 0
    job = node_update_script("j1", "pve1")
    assert "dist-upgrade" in job and "reboot" not in job.replace("until you reboot it", "")


def jobs_for(tmp_path, nodes=("pve1", "pve2")):
    db = DB(str(tmp_path))
    db.upsert_seen(101, "pve1", "a", "running", "")
    db.save_scan(101, {"pkgmgr": "apt", "disk_total_kb": 10_000_000, "disk_free_kb": 100_000}, None)
    db.upsert_seen(102, "pve2", "b", "running", "")
    db.save_scan(102, {"pkgmgr": "apt"}, None)
    cluster = SimpleNamespace(nodes={n: n for n in nodes}, node_info=[{"name": n, "online": True} for n in nodes])
    cfg = SimpleNamespace(job_concurrency=1, disk_min_free_mb=500, github_token=None, docker_prune=False)
    j = Jobs.__new__(Jobs)
    j.cfg, j.db, j.cluster, j.active, j.tasks, j.done = cfg, db, cluster, {}, set(), {}
    j.spawn = lambda coro: coro.close()
    return j


def test_jobs_refuse_full_disk_and_node_conflicts(tmp_path):
    j = jobs_for(tmp_path)
    with pytest.raises(JobError, match="only 97 MB free"):
        j.start(101, "os", False)
    j.start(101, "restart", False)  # a restart is still allowed
    # A guest job on pve1 blocks pve1's own update, not pve2's.
    with pytest.raises(JobError, match="a guest on pve1"):
        j.start_node("pve1")
    j.start_node("pve2")
    with pytest.raises(JobError, match="already updating"):
        j.start_node("pve2")
    # And while pve2 updates itself, its guests wait.
    with pytest.raises(JobError, match="node pve2 is updating"):
        j.start(102, "os", False)
    with pytest.raises(JobError, match="not found"):
        j.start_node("pve9")


def test_disk_line_names_its_mount():
    from lxcwatch.probe import parse_probe
    info = parse_probe("probe_ok=1\ndisk=2005460 1500000 /var\n")
    assert (info["disk_total_kb"], info["disk_free_kb"], info["disk_mount"]) == (2005460, 1500000, "/var")
    assert disk_state(info, 500)["mount"] == "/var"
    old = parse_probe("probe_ok=1\ndisk=2005460 1500000\n")  # before the mount was reported
    assert disk_state(old, 500)["mount"] == "/"


def test_discovery_survives_a_restart(tmp_path):
    import asyncio
    from lxcwatch.cluster import Cluster

    status = [{"type": "cluster", "name": "homelab"},
              {"type": "node", "name": "pve1", "ip": "10.0.0.1", "online": 1, "local": 1},
              {"type": "node", "name": "pve2", "ip": "10.0.0.2", "online": 1}]
    cfg = SimpleNamespace(ignore_nodes=set(), node_addresses={}, pve_host="10.0.0.1")
    db = DB(str(tmp_path))
    c = Cluster(cfg, None, db, None)

    async def pvesh(path, host=None, timeout=60):
        return status if path == "/cluster/status" else []
    c.pvesh = pvesh
    asyncio.run(c.discover())

    again = Cluster(cfg, None, db, None)  # a restart: nothing discovered yet
    assert again.cluster_name == "homelab"
    assert [n["name"] for n in again.node_info] == ["pve1", "pve2"]
    assert again.addr("pve2") == "10.0.0.2"
    assert again.contact["ok"] is True

    cfg.ignore_nodes = {"pve2"}  # ignoring a node applies to the saved copy too
    assert [n["name"] for n in Cluster(cfg, None, db, None).node_info] == ["pve1"]
