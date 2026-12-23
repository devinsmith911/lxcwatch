"""Work out what `update` would install, from the community-scripts ct script.

Each ct/<app>.sh declares its release checks like

    check_for_gh_release "paperless" "paperless-ngx/paperless-ngx"
    check_for_gh_release "Immich" "immich-app/immich" "${RELEASE}" "reason"

The first argument names the version file (~/.<app>, lowercased, spaces
removed), the second the upstream repo, and an optional third pins a version.
We read those, resolve simple variable assignments for pins, and ask the
forge for its latest release.
"""

import asyncio
import logging
import re
import shlex
import time
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

import httpx

from .cache import FRESH_SINCE, TTLCache
from .config import Config

log = logging.getLogger(__name__)

__all__ = ["FRESH_SINCE"]  # re-exported: cluster.py sets it for manual scans


def version_tuple(version: str | None) -> tuple[int, ...] | None:
    """(1, 2, 3) for "1.2.3" or "1.2.3+dev4.gabc"; None if it isn't X.Y.Z."""
    core = (version or "").split("+", 1)[0].lstrip("vV")
    parts = core.split(".")
    if len(parts) != 3 or not all(p.isdigit() for p in parts):
        return None
    return tuple(int(p) for p in parts)


_LABEL_RANK = {"dev": 1, "alpha": 2, "beta": 3, "preview": 4, "pre": 4, "rc": 5}


def _version_key(version: str) -> list[int]:
    """community-scripts' _forge_vkey: the numeric core padded to six parts,
    a rank for a pre-release label (none ranks highest), the digits after it,
    and a trailing letter revision (1.2.3a)."""
    v = re.sub(r"^[^0-9]*", "", version)
    rev = re.search(r"[0-9]([a-z])$", v.lower())
    m = re.match(r"^([0-9]+(?:\.[0-9]+)*)(.*)$", v)
    base, rest = (m.group(1), m.group(2)) if m else ("", v)
    core = [int(d) for d in re.findall(r"[0-9]+", base)]
    rest = rest.lower()
    label = re.match(r"^[-._+]?(dev|alpha|beta|preview|pre|rc)(?=[-._0-9]|$)", rest)
    key = core + [0] * (6 - len(core)) + [_LABEL_RANK[label.group(1)] if label else 9]
    key += [int(d) for d in re.findall(r"[0-9]+", rest)]
    if rev:
        key.append(ord(rev.group(1)) - 96)
    return key


def is_current(installed: str | None, target: str | None) -> bool:
    """Whether `update` would find nothing to do: the installed version is the
    target or ahead of it (community-scripts' _forge_is_current). A forge's
    "latest" can be an older line's patch, published after the newer release
    (Forgejo 15.0.14 LTS after 17.0.4); the script doesn't downgrade to it."""
    if not installed or not target:
        return False
    if installed == target:
        return True
    shape = re.compile(r"[0-9]+[._-][0-9]+")
    if bool(shape.search(installed)) != bool(shape.search(target)):
        return False
    return _version_key(installed) > _version_key(target)


def safe_url(url: str | None) -> str | None:
    """`url` if it's a plain http(s) link, else None. Guests report some of
    the links the dashboard shows (an apt package's Homepage, for one), and a
    javascript: or data: URL there must never become a link."""
    if not url or not isinstance(url, str) or any(c.isspace() or c in "\"'<>`" for c in url):
        return None
    parts = urlsplit(url)
    return url if parts.scheme in ("http", "https") and parts.hostname else None


def is_retired(script_state: dict | None) -> bool:
    """community-scripts reports a removed script as state "deleted", or found: false with a message."""
    s = script_state or {}
    return s.get("state") == "deleted" or (s.get("found") is False and bool(s.get("message")))


def _pkg_core(version: str) -> str:
    """The part of a package version that changes with a new upstream release:
    no epoch (1:), packaging revision (-2, -r3) or stable/rebuild suffix (+deb13u1, +b1)."""
    v = re.sub(r"^\d+:", "", version)
    v = re.sub(r"-[^-]*$", "", v)
    return re.sub(r"[+~](deb\d+u\d+|b\d+)$", "", v)


def pkg_change(p: dict) -> str:
    """What kind of change a pending package update is: "new" (not installed
    yet), "patch" (same upstream version: a packaging or security fix) or "version"."""
    if not p.get("from"):
        return "new"
    return "patch" if _pkg_core(p["from"]) == _pkg_core(p.get("to") or "") else "version"


CHECK_RE = re.compile(r"\bcheck_for_(gh|codeberg|gl)_release\b(.*)")
ASSIGN_RE = re.compile(r"""^\s*(?:export\s+|local\s+|readonly\s+)?([A-Za-z_][A-Za-z0-9_]*)=("[^"$`]*"|'[^']*'|[^\s;#"'$`]+)\s*(?:#.*)?$""")
VAR_RE = re.compile(r"^\$\{?([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}?$")
FORGES = {"gh": "github", "codeberg": "codeberg", "gl": "gitlab"}
DEAD_BASES = ("git.community-scripts.org", "tteck/Proxmox")
# Where a guest's /usr/bin/update may point lxcwatch for its ct script, besides
# LXCWATCH_SCRIPTS_BASE. The guest picks the URL, so it's held to these.
SCRIPT_HOSTS = ("raw.githubusercontent.com",)
SCRIPT_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
RETRY_DELAY = 2.0  # seconds before retrying a failed ct script fetch


@dataclass
class Check:
    forge: str
    app: str
    repo: str
    pin: str | None
    tag_prefix: str | None

    @property
    def key(self) -> str:
        return self.app.lower().replace(" ", "")


def strip_v(version: str | None) -> str | None:
    if version and len(version) > 1 and version[0] in "vV" and version[1].isdigit():
        return version[1:]
    return version


def _assignments(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in text.splitlines():
        m = ASSIGN_RE.match(line)
        if m:
            value = m.group(2)
            if value[:1] in "\"'":
                value = value[1:-1]
            out.setdefault(m.group(1), value)
    return out


def _resolve(arg: str, env: dict[str, str]) -> str | None:
    """Expand a lone $VAR / ${VAR} / ${VAR:-default}; None if we can't."""
    if "$" not in arg:
        return arg
    m = VAR_RE.match(arg)
    if not m:
        return None
    if m.group(1) in env:
        return env[m.group(1)]
    return m.group(2)


def parse_checks(script: str) -> list[Check]:
    env = _assignments(script)
    checks: list[Check] = []
    seen: set[tuple[str, str]] = set()
    for line in script.splitlines():
        if line.lstrip().startswith("#"):
            continue
        m = CHECK_RE.search(line)
        if not m or m.group(2)[:1] not in (" ", "\t"):
            continue
        rest = re.split(r";|&&|\|\||\bthen\b", m.group(2), maxsplit=1)[0]
        try:
            args = shlex.split(rest)
        except ValueError:
            continue
        if len(args) < 2:
            continue
        app, repo = _resolve(args[0], env), _resolve(args[1], env)
        if not app or not repo or "/" not in repo:
            continue
        pin = _resolve(args[2], env) if len(args) > 2 and args[2] else None
        prefix = _resolve(args[4], env) if len(args) > 4 and args[4] else None
        if (app, repo) in seen:
            continue
        seen.add((app, repo))
        checks.append(Check(FORGES[m.group(1)], app, repo, pin or None, prefix or None))
    return checks


FORGE_WEB = {"github": "https://github.com", "codeberg": "https://codeberg.org", "gitlab": "https://gitlab.com"}


def repo_links(forge: str, repo: str, tag: str | None) -> dict:
    """Browser links for a repo, its releases and (if known) one release."""
    base = f"{FORGE_WEB[forge]}/{repo}"
    releases = f"{base}/-/releases" if forge == "gitlab" else f"{base}/releases"
    release = None
    if tag:
        release = f"{releases}/{quote(tag, safe='')}" if forge == "gitlab" else f"{releases}/tag/{quote(tag, safe='')}"
    return {"repo_url": base, "releases_url": releases, "release_url": release}


def compare_url(forge: str, repo: str, old_tag: str, new_tag: str) -> str | None:
    if forge == "gitlab":
        return f"{FORGE_WEB[forge]}/{repo}/-/compare/{quote(old_tag, safe='')}...{quote(new_tag, safe='')}"
    return f"{FORGE_WEB[forge]}/{repo}/compare/{quote(old_tag, safe='')}...{quote(new_tag, safe='')}"


def releases_between(releases: list[dict], installed: str | None, target: str | None) -> dict:
    """Releases newer than `installed` up to and including `target` (newest first)."""
    tags = [strip_v(r["tag"]) for r in releases]
    start = tags.index(strip_v(target)) if target and strip_v(target) in tags else 0
    end = tags.index(strip_v(installed)) if installed and strip_v(installed) in tags else None
    if end is not None and end < start:
        return {"releases": [], "complete": True, "installed_tag": releases[end]["tag"]}
    picked = releases[start:end] if end is not None else releases[start:]
    return {
        "releases": picked,
        # False when the installed version is older than everything we fetched.
        "complete": end is not None,
        "installed_tag": releases[end]["tag"] if end is not None else None,
        "target_tag": releases[start]["tag"] if releases else None,
    }


def looks_like_version(value: str | None) -> bool:
    """A single token with a digit in it; rules out marker files like ~/.hushlogin.

    Image references, URLs and paths aren't versions either (Immich's script
    records its base image, ghcr.io/...@sha256:..., in /root/.immich_base_image).
    """
    return (bool(value) and len(value) <= 64 and not any(c.isspace() for c in value)
            and any(c.isdigit() for c in value) and not any(c in value for c in "/@"))


def build_components(checks: list[Check], versions: dict[str, str], latest: dict[tuple[str, str], str | None]) -> list[dict]:
    """Join release checks with the version files found in the container."""
    versions = {p: v for p, v in versions.items()
                if looks_like_version(v) and not p.rsplit("/", 1)[-1].startswith(".install-")}
    by_key = {path.rsplit("/", 1)[-1].lstrip("."): v for path, v in versions.items() if path.startswith("/root/.")}
    used: set[str] = set()
    components = []
    for i, c in enumerate(checks):
        installed = strip_v(by_key.get(c.key))
        upstream_tag = latest.get((c.forge, c.repo))
        upstream = strip_v(upstream_tag)
        if c.tag_prefix and upstream and upstream.startswith(c.tag_prefix):
            upstream = strip_v(upstream[len(c.tag_prefix):])
        target = strip_v(c.pin) or upstream
        missing = c.key not in by_key and c.key + ".pending" not in by_key
        # No version file: skip optional extras (Immich's VectorChord) this
        # container never installed, but keep the script's main app (its first
        # check). That one is missing after e.g. a Jellyseerr -> Seerr
        # migration, until the first update records ~/.seerr.
        if missing and i > 0:
            continue
        used.update({c.key, c.key + ".pending"})
        if not installed or not target:
            state = "unknown"
        elif installed == target or (not c.pin and is_current(installed, target)):
            # A pin is installed even when it's older (the script holds back).
            state = "current"
        else:
            state = "outdated"
        target_tag = c.pin or upstream_tag
        components.append({
            "name": c.app,
            "repo": c.repo,
            "forge": c.forge,
            "installed": installed,
            "target": target,
            "target_tag": target_tag,
            "upstream": upstream,
            "pinned": bool(c.pin),
            "pending": (c.key + ".pending") in by_key,
            "version_file": f"/root/.{c.key}",
            "missing_version": missing,
            "state": state,
            **repo_links(c.forge, c.repo, target_tag),
            "upstream_url": repo_links(c.forge, c.repo, upstream_tag)["release_url"] if c.pin and upstream_tag else None,
        })
    # Version files with no matching check: still worth showing.
    for path, raw in sorted(versions.items()):
        name = path.rsplit("/", 1)[-1].lstrip(".")
        if name in used or name.endswith(".pending"):
            continue
        if path.startswith("/opt/"):
            name = name.removesuffix("_version.txt")
        components.append({
            "name": name, "repo": None, "forge": None, "installed": strip_v(raw),
            "target": None, "upstream": None, "pinned": False, "pending": False, "state": "untracked",
        })
    return components


FORGE_URL_RE = re.compile(r"^https?://(?:www\.)?(github\.com|gitlab\.com|codeberg\.org)/([\w.-]+/[\w.-]+?)(?:\.git)?/?$")
FORGE_HOSTS = {"github.com": "github", "gitlab.com": "gitlab", "codeberg.org": "codeberg"}
# Packages whose Homepage field is a website rather than their source repo.
PACKAGE_REPOS = {
    "jellyfin": "jellyfin/jellyfin", "jellyfin-server": "jellyfin/jellyfin", "jellyfin-web": "jellyfin/jellyfin-web",
    "grafana": "grafana/grafana", "grafana-enterprise": "grafana/grafana", "influxdb2": "influxdata/influxdb",
    "caddy": "caddyserver/caddy", "nodejs": "nodejs/node", "syncthing": "syncthing/syncthing",
}
NOT_AN_APP_RE = re.compile(r"^lib|-(common|data|doc|dev|dbg)$")
# Container engines, runtimes and databases that apps run on rather than apps
# themselves. They stay pending packages; they only count as the app when a
# script is named exactly after them (ct/postgresql.sh).
INFRA_RE = re.compile(r"^(docker-|docker\.io$|containerd|runc$|nvidia-container|libnvidia-container|podman|"
                      r"nodejs$|yarn$|postgresql|pgdg-|mysql-|mariadb-|mongodb-|redis|valkey|"
                      r"intel-|level-zero|intel-opencl)")
DISTROS = {"debian": ("Debian", "https://packages.debian.org"), "ubuntu": ("Ubuntu", "https://packages.ubuntu.com")}


def deb_upstream_version(version: str | None) -> str | None:
    """The upstream part of a Debian version: "1:2.7.12-1~deb13" -> "2.7.12"."""
    if not version:
        return version
    v = version.split(":", 1)[1] if re.match(r"^\d+:", version) else version
    if "-" in v:
        v = v.rsplit("-", 1)[0]
    return re.split(r"[+~]", v, maxsplit=1)[0] or version


def package_components(pkgs: list[dict], names: list[str | None], pending: list[dict],
                       components: list[dict], os_id: str | None = None, codename: str | None = None) -> list[dict]:
    """Components for apps installed with apt, from the probe's package candidates.

    The app's own package is the one named after it (exact name, then
    <name>-server, then the shortest name starting with it). Containers with
    no other app versions fall back to what they installed from vendor repos.
    """
    pkgs = list({p["name"]: p for p in pkgs}.values())
    taken = {c["name"].lower().replace(" ", "") for c in components}
    names = [n.lower().replace(" ", "") for n in names if n and len(n) >= 3]

    def rank(p: dict) -> tuple | None:
        for n in names:
            if p["name"] == n:
                return (0, 0)
            if p["name"] == f"{n}-server":
                return (1, 0)
        if any(p["name"].startswith(n) for n in names) and not INFRA_RE.search(p["name"]):
            return (2, p["origin"] is None, len(p["name"]))
        return None

    related = sorted((rank(p), p["name"], p) for p in pkgs if rank(p) and p["name"] not in taken)
    if related:
        picked = [related[0][2]]
    elif not components:
        picked = [p for p in sorted(pkgs, key=lambda p: p["name"])
                  if p["origin"] and not NOT_AN_APP_RE.search(p["name"]) and not INFRA_RE.search(p["name"])][:5]
    else:
        picked = []
    upgrades = {p["name"]: p["to"] for p in pending}
    distro, packages_site = DISTROS.get(os_id or "", (None, None))
    out = []
    for p in picked:
        forge = repo = None
        m = FORGE_URL_RE.match(p.get("homepage") or "")
        if m:
            forge, repo = FORGE_HOSTS[m.group(1)], m.group(2)
        elif p["name"] in PACKAGE_REPOS:
            forge, repo = "github", PACKAGE_REPOS[p["name"]]
        target = upgrades.get(p["name"], p["version"])
        links = repo_links(forge, repo, None) if repo else {"repo_url": None, "releases_url": None, "release_url": None}
        out.append({
            "name": p["name"], "source": "apt", "origin": p["origin"] or distro,
            "repo": repo, "forge": forge, "installed": p["version"], "target": target, "target_tag": None,
            "upstream": None, "pinned": False, "pending": False,
            "state": "outdated" if p["name"] in upgrades else "current",
            # Debian versions carry epochs and revisions; release tags don't.
            "notes_installed": deb_upstream_version(p["version"]), "notes_target": deb_upstream_version(target),
            "homepage": safe_url(p.get("homepage")),
            "package_url": f"{packages_site}/{codename}/{p['name']}" if packages_site and codename and not p["origin"] else None,
            **links,
        })
    return out


class RateLimited(httpx.HTTPError):
    pass


def error_text(e: httpx.HTTPError) -> str:
    """Readable text for a failed fetch. Timeouts often carry no message at all."""
    if isinstance(e, httpx.HTTPStatusError):
        return f"HTTP {e.response.status_code} {e.response.reason_phrase}".rstrip()
    if isinstance(e, RateLimited):
        return str(e)
    if isinstance(e, httpx.TimeoutException):
        return f"timed out ({type(e).__name__})"
    return f"{type(e).__name__}{f': {e}' if str(e) else ''}"


def _check(r: httpx.Response) -> None:
    """raise_for_status, with a useful message for GitHub's rate limit."""
    if r.status_code in (403, 429) and r.headers.get("x-ratelimit-remaining") == "0":
        reset = r.headers.get("x-ratelimit-reset")
        when = time.strftime("%H:%M", time.localtime(int(reset))) if reset and reset.isdigit() else "later"
        raise RateLimited(f"GitHub API rate limit reached (resets {when}); set LXCWATCH_GITHUB_TOKEN to raise it")
    r.raise_for_status()


def stable_releases(releases: list[dict], tag_prefix: str | None = None):
    """Published, non-prerelease releases (newest first, as the forges list
    them), optionally only those whose tag starts with `tag_prefix`."""
    for rel in releases:
        if rel.get("draft") or rel.get("prerelease") or rel.get("upcoming_release"):
            continue
        if tag_prefix and not (rel.get("tag_name") or "").startswith(tag_prefix):
            continue
        yield rel


SCRIPT_TTL = 6 * 3600
RELEASE_TTL = 3 * 3600


class Upstream:
    """Cached access to ct scripts, forge releases and script status."""

    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.http = httpx.AsyncClient(timeout=20, follow_redirects=True, headers={"User-Agent": "lxcwatch"})
        self.cache = TTLCache()
        # (forge, repo, tag) -> publish date (ISO), noted whenever we read a release.
        self.published: dict[tuple[str, str, str], str] = {}

    async def close(self) -> None:
        await self.http.aclose()

    def _allowed_base(self, base: str) -> bool:
        own = self.cfg.scripts_base.rstrip("/")
        if base == own or base.startswith(own + "/"):
            return True
        u = urlsplit(base)
        return (u.scheme == "https" and u.hostname in SCRIPT_HOSTS and not u.username and not u.password
                and u.port is None and not u.query and not u.fragment and safe_url(base) is not None)

    def script_base(self, base: str | None) -> str:
        """Where to fetch ct scripts from: the base the guest's /usr/bin/update
        names, if it's an allowed one, else LXCWATCH_SCRIPTS_BASE."""
        base = (base or "").rstrip("/")
        if not base or any(dead in base for dead in DEAD_BASES) or not self._allowed_base(base):
            return self.cfg.scripts_base.rstrip("/")
        return base

    async def ct_script(self, base: str | None, name: str) -> str | None:
        if not SCRIPT_NAME_RE.match(name or ""):
            return None
        url = f"{self.script_base(base)}/ct/{name}.sh"
        key = ("script", url)
        hit, value = self.cache.get(key, SCRIPT_TTL)
        if hit:
            return value

        # raw.githubusercontent.com fails now and then. Without the script a
        # container has no release checks, and its app shows as untracked until
        # the next scan, so retry once and then fall back to the last good copy.
        async def fetch():
            for attempt in range(2):
                try:
                    r = await self.http.get(url)
                    if r.status_code == 404:
                        return self.cache.put(key, None)
                    r.raise_for_status()
                    return self.cache.put(key, r.text)
                except httpx.HTTPError as e:
                    if attempt == 0:
                        await asyncio.sleep(RETRY_DELAY)
                        continue
                    stale = self.cache.peek(key)
                    if stale and stale[1] is not None:
                        log.warning("fetching %s failed (%s); using the copy from %s", url, error_text(e),
                                    time.strftime("%H:%M", time.localtime(stale[0])))
                        return stale[1]
                    raise

        return await self.cache.once(key, fetch)

    async def latest(self, forge: str, repo: str, tag_prefix: str | None = None) -> str | None:
        key = ("release", forge, repo, tag_prefix)
        hit, value = self.cache.get(key, RELEASE_TTL)
        if hit:
            return value

        async def fetch():
            base, headers = self._api(forge, repo)
            if forge != "gitlab" and not tag_prefix:
                r = await self.http.get(f"{base}/releases/latest", headers=headers)
                if r.status_code == 200:
                    rel = r.json()
                    tag = rel.get("tag_name")
                    if tag:
                        if rel.get("published_at"):
                            self.published[(forge, repo, tag)] = rel["published_at"]
                        return self.cache.put(key, tag)
                elif r.status_code != 404:
                    _check(r)
            r = await self.http.get(f"{base}/releases", params={"per_page": 50}, headers=headers)
            _check(r)
            rel = next(stable_releases(r.json(), tag_prefix), None)
            tag = (rel.get("tag_name") or "") if rel else None
            when = rel and (rel.get("published_at") or rel.get("released_at"))
            if tag is not None and when:
                self.published[(forge, repo, tag)] = when
            return self.cache.put(key, tag)

        return await self.cache.once(key, fetch)

    def _api(self, forge: str, repo: str) -> tuple[str, dict]:
        if forge == "github":
            headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
            if self.cfg.github_token:
                headers["Authorization"] = f"Bearer {self.cfg.github_token}"
            return f"https://api.github.com/repos/{repo}", headers
        if forge == "codeberg":
            return f"https://codeberg.org/api/v1/repos/{repo}", {}
        return f"https://gitlab.com/api/v4/projects/{repo.replace('/', '%2F')}", {}

    async def releases(self, forge: str, repo: str) -> list[dict]:
        """Recent stable releases, newest first, normalised across forges."""
        key = ("releases", forge, repo)
        hit, value = self.cache.get(key, RELEASE_TTL)
        if hit:
            return value

        async def fetch():
            base, headers = self._api(forge, repo)
            r = await self.http.get(f"{base}/releases", params={"per_page": 50}, headers=headers)
            _check(r)
            out = []
            for rel in stable_releases(r.json()):
                tag = rel.get("tag_name") or ""
                if forge == "gitlab":
                    url = (rel.get("_links") or {}).get("self")
                    published, body = rel.get("released_at"), rel.get("description") or ""
                else:
                    url = rel.get("html_url")
                    published, body = rel.get("published_at") or rel.get("created_at"), rel.get("body") or ""
                out.append({"tag": tag, "name": rel.get("name") or tag,
                            "url": safe_url(url) or repo_links(forge, repo, tag)["release_url"], "published": published,
                            "notes": body[:6000], "notes_truncated": len(body) > 6000})
            return self.cache.put(key, out)

        return await self.cache.once(key, fetch)

    async def lxcwatch_latest(self) -> dict | None:
        """lxcwatch's own latest release: {"version", "url"} (cached 6 hours)."""
        if not self.cfg.releases_url:
            return None
        key = ("lxcwatch",)
        hit, value = self.cache.get(key, SCRIPT_TTL)
        if hit:
            return value

        async def fetch():
            try:
                r = await self.http.get(self.cfg.releases_url, timeout=10)
                r.raise_for_status()
                data = r.json()
            except (httpx.HTTPError, ValueError):
                return None  # try again next scan rather than caching a failure
            return self.cache.put(key, {"version": (data.get("tag_name") or "").lstrip("vV"), "url": safe_url(data.get("html_url"))})

        return await self.cache.once(key, fetch)

    async def script_state(self, slug: str) -> dict | None:
        """Whether community-scripts still maintains this script (e.g. 'deleted')."""
        key = ("state", slug)
        hit, value = self.cache.get(key, SCRIPT_TTL)
        if hit:
            return value

        async def fetch():
            try:
                r = await self.http.get(f"{self.cfg.website_url}/api/update-info", params={"slug": slug}, timeout=8)
                value = r.json() if r.status_code == 200 else None
            except (httpx.HTTPError, ValueError):
                value = None
            return self.cache.put(key, value)

        return await self.cache.once(key, fetch)
