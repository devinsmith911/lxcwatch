"""Version history: what changed in a guest, found by comparing two scans.

Each scan is compared with the one before it, so changes made outside
lxcwatch (someone ran `update` or apt in the console) are recorded too. A
change found right after a job is credited to that job.

Packages are inferred from the pending list: a pending update that is gone in
the next scan was installed (from -> to), and one whose installed version moved
on was upgraded to that version. Removing a package by hand looks the same as
upgrading it; that's rare enough to accept.
"""

KEEP_DAYS = 365
# How long after a job ends its changes may show up (the follow-up rescan,
# or the next one if that failed).
JOB_WINDOW = 15 * 60
JOB_KINDS = ("app", "os", "release", "rollback")


def _component_key(c: dict) -> tuple:
    if c.get("source") == "compose":
        return ("compose", c.get("project"), c.get("service"))
    return (c.get("source") or "script", c.get("name"))


def _component_name(c: dict) -> str:
    if c.get("source") == "compose":
        return f"{c.get('project')}/{c.get('service')}"
    return c.get("name") or "?"


def diff(old: dict | None, new: dict) -> list[dict]:
    """Changes from scan `old` to scan `new`: [{kind, name, old, new}].

    kind is app, compose, package or release. Nothing for a first scan.
    """
    if not old or not new:
        return []
    out: list[dict] = []
    if old.get("os") and new.get("os") and old["os"] != new["os"]:
        out.append({"kind": "release", "name": "os", "old": old["os"], "new": new["os"]})
    before = {_component_key(c): c for c in old.get("components", [])}
    for c in new.get("components", []):
        prev = before.get(_component_key(c))
        if prev and prev.get("installed") and c.get("installed") and prev["installed"] != c["installed"]:
            out.append({"kind": "compose" if c.get("source") == "compose" else "app",
                        "name": _component_name(c), "old": prev["installed"], "new": c["installed"]})
    # Packages only when both scans could read them.
    if old.get("pkgmgr") and old.get("pkgmgr") == new.get("pkgmgr"):
        pending = {p["name"]: p for p in new.get("packages", [])}
        for p in old.get("packages", []):
            now = pending.get(p["name"])
            if now is None:
                out.append({"kind": "package", "name": p["name"], "old": p.get("from"), "new": p["to"]})
            elif now.get("from") and now["from"] != p.get("from"):
                out.append({"kind": "package", "name": p["name"], "old": p.get("from"), "new": now["from"]})
    return out


def job_for(jobs: list[dict], now: float) -> str | None:
    """The job these changes came from: the latest one that ended moments ago."""
    for j in jobs:
        if j["kind"] in JOB_KINDS and j.get("finished_at") and now - j["finished_at"] <= JOB_WINDOW:
            return j["id"]
    return None


def summary(changes: list[dict]) -> dict:
    """For a job row: the app and release changes in full, packages as a count."""
    return {"items": [c for c in changes if c["kind"] != "package"],
            "packages": sum(1 for c in changes if c["kind"] == "package")}
