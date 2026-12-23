# Changelog

## 3.5.1 (2026-12-23)

### Fixed
- An app no longer shows an update to an older version when its project marks an older release line's patch as latest. For example, Forgejo 15.0.14 (LTS) came out after 17.0.4, so 17.0.4 showed as outdated. As with the update script, only newer releases count as updates (a pinned version still does).

## 3.5.0 (2026-12-12)

### Added
- **Sign out everywhere** in the menu ends every session, in every browser, for when a device is lost or a session might have leaked.
- Questions and messages use lxcwatch's own dialogs and a short notice at the bottom of the page, instead of the browser's pop-ups. Confirmations name the guest correctly as CT or VM.

### Changed
- The dashboard is lighter on the server and the network: polls that find nothing new get an empty "not modified" reply, polling backs off while lxcwatch is unreachable and pauses while the tab is hidden, and searching, filtering and sorting large lists is faster.
- Rescanning a single guest no longer asks Proxmox about the whole cluster, and upstream release checks for different apps run in parallel. Concurrent checks of the same release share one request.
- Job logs arrive in batches, so long apt runs no longer slow the page down, and Update all moves on to the next guest as soon as the previous job ends.
- Old scan history (over a year) and the records of removed containers are cleaned up.

### Security
- Failed HTTP basic auth attempts count towards the sign-in lockout, like the sign-in page.
- Stricter browser protections: a Content Security Policy, and the page can no longer be framed by another site. The session cookie is also marked secure when `LXCWATCH_PUBLIC_URL` is `https://`.
- Links taken from release notes, package metadata and registries only open if they're plain `http(s)` links.
- A container can no longer point lxcwatch at an arbitrary address: community-scripts names and update URLs read from inside a guest must look like real community-scripts on GitHub, and registry token addresses must use HTTPS (or the registry's own host).
- Error messages shown in the dashboard are shortened, so a misbehaving guest can't flood it.

### Fixed
- A job log that reconnected (for example after the laptop slept) showed the lines it already had twice.
- After lxcwatch restarted mid-job, a Debian release upgrade it picked up again could be recorded as having taken a snapshot that didn't exist.
- Package update notes ("new", "patch" or "new version") are worked out by the server, so the table, details and notifications always agree.

## 3.4.1 (2026-12-10)

### Fixed
- On phones, the connection menu (the status dot in the header) could open half off the left edge of the screen. The header's menus now span the screen width, and each node in the connection menu shows its badges on a second line.

## 3.4.0 (2026-12-09)

### Changed
- Search matches more: app and script names, the OS and docker compose projects as well as names, IDs, nodes and tags. Several words narrow it down (for example `pve1 debian`). It has a clear button, Escape clears it, and `/` jumps to it. When the status pills or filters hide every match, the list says so and offers to show the matches in all guests.
- On phones, search is an icon that opens into the whole toolbar row, Scan now is a refresh icon beside it (turning while a scan runs), and the Guests | Nodes switch sits below them. The lxcwatch name is back in the header.
- Rounded corners are consistent across buttons, inputs, tables, cards and dialogs.
- A cleaner guest table on wide screens: a card with a light header row, plain column names, rows centred vertically with more room, softer dividers, and names that no longer wrap under their badges.
- The details panel shows the OS as a tile next to Uptime, Started and Disk, as nodes do. When the last job restarted the guest, the tile reads Restarted, with "after the package update" (or app update) underneath.
- The Nodes view keeps the toolbar: search filters the nodes, and Scan now and Update all stay where they are. Switching between Guests and Nodes starts at the top of the page, so the toolbar is never left scrolled away under the header.
- After a restart or upgrade, the dashboard shows the cluster, its nodes and the connection status as last seen, instead of "connecting" and an empty Nodes view until the next scan. lxcwatch also checks the cluster right after starting, so they are current within seconds.
- The dashboard reloads itself after lxcwatch is upgraded, so a page left open, or added to the home screen on a phone, no longer keeps running the old version.

## 3.3.0 (2026-12-09)

### Added
- Proxmox node updates. lxcwatch now checks each node's own packages, using the package lists Proxmox already refreshes every day, and notices when a newer kernel is installed than the one running. A new Nodes option next to All / LXCs / VMs (Guests | Nodes on phones) switches the main view to a card per node, with a dot on it when a node needs attention. Nodes also appear in the connection menu. Open a node to see its pending packages and run Update packages, which runs `apt-get dist-upgrade` as Proxmox recommends. Node updates are always manual: they're never part of Update all or automatic updates, and lxcwatch never reboots a node. It tells you when a reboot is needed, and you choose when to do it. Container updates on that node wait while the node updates itself.
- A disk space check before updates. lxcwatch now records how full each guest's root filesystem is (for systems with a read-only root, such as Home Assistant OS, the data partition instead). A disk over 90% full gets a warning badge. Updates are blocked when less than 500 MB is free, because a full disk can break an update halfway through. Change that limit with `LXCWATCH_DISK_MIN_FREE_MB`. Update all shows full guests greyed out, and Update all and automatic updates skip them.
- Version history for each container. The details panel's job list is now a History timeline that also shows what changed between scans: app and compose versions, Debian or Ubuntu release upgrades, and the packages that were updated. Changes are linked to the job that made them, including changes made outside lxcwatch. The Activity list shows a one-line summary of what each job changed. History is kept for a year.
- Choose the order of Update all. Drag the handles in the list, or use the arrow keys on a handle, to update containers in the order you choose (for example a database before the apps that use it). The order is saved, and automatic updates use it too. Reset order goes back to ordering by ID.
- Notifications for a guest running out of disk space (sent once, until it recovers), for node package updates, and for a new kernel waiting for a node reboot.

## 3.2.0 (2026-12-08)

### Changed
- Click or tap anywhere on a container's row to open its details. The separate Details button is gone, and each row now has at most one update button: Update app when there's an app update (the app update installs package updates too), otherwise Update packages. Rows are shorter as a result, and long errors are cut to two lines in the table (one on phones). The full text is in the details.
- The details panel now has one highlighted button: the action that's most likely needed. Restart, Rescan and Shell are under a More (⋯) menu, except that Restart stays next to the updates when it's the only thing left to do. While a job runs, a Live log button replaces the update buttons. Long lists of pending packages show the first few, with security updates first, and a Show all button.
- The Activity button shows how many jobs are running.
- Update all only appears when there's something to update or an update run is in progress.
- On phones, the list starts much higher on the screen. The search box, a Filter button and Update all share one row. The Filter button opens a sheet with the LXC/VM switch, Hide stopped, Hide non-scripts and sorting. The scan status and Scan now moved into the connection menu (the status dot in the header). The scan line still appears above the list while a scan runs or when it fails.
- On phones, container cards are simpler: the name and node, the app version, then the package badges with a single update button. Tags, uptime and scan times are left to the details, and automatic updates only show when they're paused.
- On phones, select containers with the Select button next to Filter, or press and hold a card. The checkboxes only show while selecting, and the selection bar runs along the bottom of the screen with a Done button.
- On phones, the list shows 20 cards at a time with a Show more button, instead of pages.
- On phones, the details panel's buttons sit at the bottom of the screen within reach of your thumb, and swiping the panel to the right closes it. Dialogs open as sheets from the bottom, and buttons are bigger and easier to tap.

### Fixed
- The back button or gesture now closes the details panel, a dialog or the shell, instead of leaving lxcwatch.
- iPhones no longer zoom in when you tap the search box or another field, including on the sign-in page.
- Installed as an app on a phone with a notch, the header and the bottom bars no longer sit under the notch or the home indicator.

## 3.1.0 (2026-12-08)

### Changed
- Pending packages in a container's details are now a table: the installed version, the version that replaces it (with the changed part highlighted), what kind of change it is (a patch to the same version, a new version, or a newly installed package) and which repository it comes from, such as `stable-security`. Security updates are listed first. Containers with more than 20 pending packages get a filter box.
- Held packages (`apt-mark hold`) that have a newer version are now listed below the pending packages, so you can see what updates will leave alone.

### Fixed
- On Alpine containers, pending packages showed the installed version as part of the package name. The name and installed version are now shown separately.

## 3.0.3 (2026-12-07)

### Fixed
- After an update or restart in a VM, the dashboard no longer says the QEMU guest agent isn't available while the agent is still restarting or the VM is still booting. lxcwatch now waits up to 3 minutes for the agent to answer before scanning the VM again.

## 3.0.2 (2026-12-06)

### Fixed
- A package update in a VM that upgraded `qemu-guest-agent` could be stopped partway through, leaving the package half-configured and the job showing as running forever, even after restarting the VM. Updates in VMs with systemd now run outside the guest agent, so restarting it doesn't stop them. If an update in a VM does stop without finishing, for example because the VM restarted, the job now ends as failed instead of waiting.

## 3.0.1 (2026-11-27)

### Fixed
- On phones, tapping a container no longer leaves a patchy highlight on its card, and a selected card is tinted evenly. The node and VM badges stay visible on selected rows.

## 3.0.0 (2026-11-27)

### Added
- **Virtual machines.** lxcwatch now lists the cluster's VMs next to its containers, marked **VM**. It reaches them through the QEMU guest agent, so each VM needs `qemu-guest-agent` installed and **Options → QEMU Guest Agent** enabled; a VM without it says so. Linux VMs get the same as containers: pending packages, apps run with docker compose, package updates with live logs, snapshots, rollback, restarts, Update all and automatic updates. A newly installed kernel that the VM isn't running yet shows as **restart needed**, and "restart only if needed" after package updates covers it. Debian release upgrades and the shell are still for containers only.
- A switch at the start of the filters shows **All**, **LXCs** or **VMs**. It combines with the status filters, and their counts follow it. It only appears when the cluster has both.
- **Apps run with docker compose.** In containers and VMs running Docker, lxcwatch finds each compose project and checks every service's image against its registry (Docker Hub, GitHub, lscr.io, Quay and other public registries), so a newer image under the same tag shows as an app update. Versions come from Docker Hub's tags or the image's version label where it has one, and images whose labels name their GitHub repository link to its release notes.
- **Update app** pulls the new images and recreates those containers (`docker compose pull` and `up -d` in the project's folder), then checks that they come back up and are healthy. Only projects with a newer image are touched, and in a community-scripts container that only has outdated images, `update` isn't run. Update all, notifications and the **App and packages** automatic update policy include compose apps, with the usual snapshot and release wait.
- `LXCWATCH_DOCKER_PRUNE=true` removes unused (dangling) images after updating compose apps. It's off by default.
- The **N pending** badge in the Packages column lists the pending packages: hover it, or tap it on a phone. Security updates come first, and each version shows what changed. **Update packages** and **Details** are right there.

### Changed
- Notifications say "N updates available" rather than "N LXC updates available", and mark VMs with "(VM)".
- Packages that apps run on, such as Docker (`docker-ce`, `containerd.io`), the NVIDIA container toolkit, Node.js and PostgreSQL, no longer show as a container's app, so their updates count as package updates rather than app updates. A script named after one of them, such as PostgreSQL's, still shows it as the app.
- The first column of the table is headed **Guest**, as it now holds VMs too.

### Fixed
- Files in `/root` holding an image reference, URL or path no longer show as an untracked app version (Immich's `immich_base_image`).

## 2.6.2 (2026-11-25)

### Added
- The settings menu links to lxcwatch's GitHub repository, next to **Release notes**.

## 2.6.1 (2026-11-25)

### Added
- **Page width** in the settings menu lets the dashboard use more of a large screen: **Standard** (up to 1400 pixels, as before), **Wide** (up to 2200) or **Full** (the whole window). The choice is remembered in your browser.

## 2.6.0 (2026-11-25)

### Added
- Columns in the container table can be resized: drag the edge of a column heading, or focus it and use the arrow keys. Widths are remembered in your browser. If the columns add up to more than the page is wide, the table scrolls sideways. **Columns → Reset widths** puts them back to automatic sizing.

## 2.5.0 (2026-11-15)

### Added
- **Shell** in a container's details opens a root terminal in the browser, for fixing an install by hand or running a one-off command. It runs `pct enter` on the container's node over lxcwatch's SSH connection. Set `LXCWATCH_SHELL=false` to turn it off. Behind a reverse proxy, WebSockets need to be allowed through.

## 2.4.6 (2026-11-11)

### Changed
- The boxes above the container table are now one row of filter pills, which leaves more room for the table. A new **Updates** pill shows every container with an app or package update pending. **App**, **Packages**, **Security**, **Problems** and **Unknown** work as before. Hover over **All** to see how many containers are running and stopped.

## 2.4.5 (2026-11-11)

### Added
- While a scan runs, the dashboard shows how far it has got, as `Scanning 7 of 23…` with a progress bar next to **Scan now**.

## 2.4.4 (2026-11-08)

### Fixed
- Errors under an app name and in the log now always say what went wrong, such as `timed out (ReadTimeout)` or `HTTP 502 Bad Gateway`. Timeouts used to leave the message blank, as in `fetching ct/sabnzbd.sh:`.

## 2.4.3 (2026-11-08)

### Changed
- Errors looking up an app's script or latest release are now written to lxcwatch's log (`journalctl -u lxcwatch`) as well as shown under the app name, one line per container, for example `scan of 105: fetching ct/sabnzbd.sh: …`. They used to only appear on the dashboard.

## 2.4.2 (2026-11-08)

### Fixed
- Apps could show as **untracked** after a scan, for example `sabnzbd-org untracked`, with a red `fetching ct/….sh` error under the app name and no update status until the next scan. This happened when downloading the app's community-scripts script failed, which GitHub does now and then. lxcwatch now retries once and otherwise uses the copy it fetched last time.

## 2.4.1 (2026-11-07)

### Added
- Click a column heading to sort the container table by it. Click again to reverse the order, and a third time to go back to the usual order. On a phone, use the **Sort** menu in the toolbar instead. Your choice is remembered in this browser. Containers with nothing to show in that column (no tags, no package manager, stopped for Uptime) always go last.

## 2.4.0 (2026-11-07)

### Added
- **Columns** in the toolbar chooses which columns the container table shows: Container, Node, Tags, App, Packages, Auto updates, Uptime and Scanned. Your choice is remembered in this browser, and **Reset to default** brings back the usual set.
- A new **Uptime** column shows how long each running container has been up. It's off by default.
- Notifications can be set up from the dashboard, under **Notifications** in the menu, instead of with environment variables: ntfy, Pushover, Slack and webhook addresses, which package updates to report, and lxcwatch's own address for links. **Send a test** checks each channel and shows what went wrong. Tokens you save aren't shown again. Anything set with an environment variable still works and appears read-only.
- Slack notifications, through an incoming webhook. Set it under **Notifications** or with `LXCWATCH_SLACK_WEBHOOK_URL`.

### Fixed
- A notification address that redirects (for example `http://` to `https://`) is now reported as failing. lxcwatch used to follow the redirect, which turned the message into an empty GET request and counted it as sent.

### Changed
- The menu's **Settings** is now **Automatic updates**, since that's all it holds now that notifications have their own dialog. Buttons that open a dialog no longer end in "…".
- Node, tags and automatic updates now have their own columns instead of sitting under the container name. The Auto updates column names the policy (Security, Packages or App + packages) rather than just saying "auto".

## 2.3.3 (2026-11-04)

### Added
- `LXCWATCH_IGNORE_NODES` leaves nodes and their containers out of lxcwatch, for example `LXCWATCH_IGNORE_NODES=pve3`. lxcwatch won't connect to those nodes, and it forgets their containers' scan results and automatic update settings, so turn automatic updates back on if you stop ignoring a node.

## 2.3.2 (2026-11-03)

### Fixed
- Behind a reverse proxy such as Zoraxy, dashboard requests could occasionally fail with an error like HTTP 521 even though lxcwatch was running. lxcwatch now keeps idle connections open for 75 seconds instead of 5, so the proxy no longer reuses one just as it closes. If you added `--timeout-keep-alive` yourself with a systemd override, you can remove it.

## 2.3.1 (2026-11-03)

### Changed
- **Sign out** is hidden while you're signed in through Cloudflare Access. It used to end your Access session, which signed you out of every Access application rather than just lxcwatch.

## 2.3.0 (2026-11-03)

### Changed
- The dashboard was rebuilt on a small UI library. It looks and works the same, but the page now updates only what changed instead of redrawing, so refreshes no longer disturb what you're doing.
- Keyboard focus stays where it is during refreshes and returns to your button when you close the side panel.
- The **Update all** dialog keeps its list current while it's open.
- A failed refresh now stays visible until a refresh succeeds.

### Fixed
- After a failed release upgrade pre-check, the dialog's button no longer shows text left over from an earlier check.

## 2.2.0 (2026-11-03)

### Added
- Sign in through Cloudflare Access, off until you turn it on. Enable it and set your team name, the application's audience tag and the allowed email addresses, and those people go straight to the dashboard without the sign-in page. A badge in the header shows when you're signed in this way, and the menu shows the email. **Sign out** also ends the Access session. The README's **Things to know** section has the settings.

## 2.1.0 (2026-11-03)

### Changed
- lxcwatch now lives on GitHub, and the update check and **Release notes** link point there. Installs from before this version need to switch to the new apt repository to keep getting upgrades; the README's **Upgrading and removing** section has the commands.

## 2.0.1 (2026-11-03)

### Changed
- The menu at the top right now opens from a settings cog instead of three dots, and has a cleaner layout with properly spaced items.

## 2.0.0 (2026-10-30)

### Added
- Automatic updates, off until you turn them on. Choose a maintenance window, the days it runs and how long new app releases wait (3 days by default) in the new **Settings** screen. Then choose per container what gets installed: security packages, all packages, or the app and packages. Updates run one container at a time with a snapshot first. A failure pauses that container's automatic updates and can roll back to the snapshot if you opt in. You get a summary notification after each run.

## 1.3.1 (2026-10-30)

### Fixed
- "Scan now" also checks for a new lxcwatch release straight away. Before, the "update available" badge could take up to 6 hours to appear.

## 1.3.0 (2026-10-30)

### Fixed
- Package sources that fail to refresh (for example a vendor repo whose signing key changed) are now reported. The container shows "lists stale" and appears under Problems, and Details names each failing source and why. Before, it looked up to date.
- After upgrading lxcwatch, the header no longer keeps offering the version you just installed.

## 1.2.0 (2026-10-29)

### Added
- Apps installed with apt (Jellyfin, Plex, Grafana, cloudflared and others from a vendor repo, or a distro package named after the app) now show their installed version, any pending upgrade, and links to the project. Where the source repo is known, "What's new" shows the release notes in between.

### Changed
- "Hide unknown" is now "Hide non-scripts", which hides only containers that weren't installed with community-scripts. Community-script containers whose version can't be determined have their own "Unknown version" box instead.
- A tidier details panel: an ✕ close button that stays put on phones, and the action buttons laid out in a grid there.

## 1.1.1 (2026-10-27)

### Changed
- Visual tweaks: a tidier top bar, and clicking outside the side panel closes it.

## 1.1.0 (2026-10-26)

### Added
- **lxcwatch tells you when it has an update.** A badge in the header (e.g. **1.1.0 available**) links to the release notes, and ntfy, Pushover or the webhook get one notification per new version, whatever `LXCWATCH_NOTIFY_PACKAGES` is set to. Turn it off with `LXCWATCH_UPDATE_CHECK=false`.
- **Activity:** the new **Activity** button lists recent jobs across all containers: when, which container, what kind, the result and how long it took. Filter by running, succeeded or failed, and open any job's log.
- **Manual snapshots:** **Take snapshot…** in a container's Details panel snapshots it at any time, running or stopped, whether or not updates are pending. Choose a name (prefilled as `manual-<date>-<time>`) and an optional description. Manual snapshots are never removed by the automatic cleanup after updates.

### Changed
- **Scan now** and **Rescan** fetch fresh release information and scripts instead of using cached data up to 3 hours old, so a release that just came out shows up right away. Scheduled scans still use the cache to stay within GitHub's rate limit.

## 1.0.0 (2026-10-23)

First stable release. It's the same code as 0.1.36; from here, version numbers follow the usual major.minor.patch meaning.

## 0.1.36 (2026-10-23)

### Added
- **Pushover notifications:** set `LXCWATCH_PUSHOVER_TOKEN` (an application token) and `LXCWATCH_PUSHOVER_USER` (your user key). You get the same notifications as ntfy, each announced once, cut to Pushover's 1024-character limit when there are many.

## 0.1.35 (2026-10-23)

### Changed
- Each version now appears under the repository's **Releases** in the self-hosted git server, with its changelog notes and the `.deb` attached for download.

## 0.1.34 (2026-10-23)

### Changed
- Releases are now cut from version tags instead of every push to `main`, so new versions arrive only when deliberately released. lxcwatch itself is unchanged.

## 0.1.33 (2026-10-23)

### Added
- **Details shows how long the container has been running**, and when it last started, e.g. "Running for 3d 4h · started 20 Oct, 16:05". If the last job (update, restart, release upgrade or rollback) restarted the container, it says so. The start time comes from Proxmox's uptime and refreshes with each scan.

## 0.1.32 (2026-10-23)

### Changed
- The scan info next to **Scan now** shows only the last and next scan time. The container count and scan duration were dropped; on mobile they were always cut off.

## 0.1.30 (2026-10-23)

### Changed
- **Tidier header:** the logo and version are on the left; the connection badge, theme button and **Sign out** are on the right.
- **Scan now** moved next to **Update all…**, with the last and next scan time beside it.
- **The stat boxes are the filters now:** click Containers, App updates, Package updates, Security or Problems to filter the table, and click again to show everything. The separate filter buttons are gone, and Hide stopped / Hide unknown are small chips.
- **Stat counts are per container:** App updates and Security count containers, so each number matches what the filter shows.
- **Update buttons only appear when needed:** the table shows **Update app** and **Update packages** only when there's something to update. **Details** still has both for a manual run.
- **Mobile:**
  - the stat boxes are one compact row that scrolls sideways;
  - table rows are compact cards (name, node and scan time, then app, then packages, then actions), so about five fit on screen;
  - the connection badge shortens to the node count.

### Fixed
- On mobile, the selected stat box's outline was cut off at the top. Selecting a box that's scrolled out of view now scrolls it into view.

## 0.1.26 (2026-10-23)

### Changed
- The install instructions now install `curl` first, since minimal containers often don't have it. They also explain how to rebuild `/opt/lxcwatch/venv` (`dpkg-reconfigure lxcwatch`) if it goes missing.

## 0.1.24 (2026-10-22)

No changes to lxcwatch itself (CI only).

## 0.1.23 (2026-10-22)

First release as a Debian package (`apt install lxcwatch` from the package registry). Installing it over a `deploy/install.sh` install takes over the existing config, SSH key and database. This version includes everything below.

### Tracking
- Finds every LXC in the Proxmox cluster over SSH, with nothing installed in the containers.
- Recognises community-script containers from `/usr/bin/update` in its current, older and full-script-copy forms. It reads installed app versions from `/root/.<app>` and works out the version `update` would install, including pinned versions such as Immich's.
- Shows pending package updates (apt and apk), flagging security updates.
- Shows **restart needed** when services still run libraries or binaries an update replaced.
- Flags Debian containers behind the current stable release (e.g. **Debian 13 available**).
- Links each available update to its release notes. **What's new** lists every release between the installed and target versions.
- Reports community-script failures, retired scripts (such as Jellyseerr and Overseerr, now Seerr) and apps whose version is unknown.

### Updating
- **Update app** runs the community-script `update` unattended. If `LXCWATCH_GITHUB_TOKEN` is set, it passes the token along so updates don't hit GitHub's rate limit.
- **Update packages** runs `apt-get dist-upgrade` / `apk upgrade`. It can restart the container afterwards: only if needed, always or never.
- **Update all** updates apps, packages or both, one container at a time.
- **Upgrade to Debian N** does a release upgrade with pre-checks (disk space, held packages, third-party repos, Proxmox host support, nesting).
- Optional snapshot before each update, with one-click rollback and automatic cleanup of old snapshots.
- Updates run on the Proxmox node, so restarting lxcwatch never interrupts one. Live logs stream in the browser.

### Dashboard
- Light, dark and system themes; pagination; filtering by name, ID, node or tag.
- Sign-in page with 30-day sessions. HTTP basic auth still works for API clients.
- Scheduled scans follow the last scan across restarts (`LXCWATCH_SCAN_ON_STARTUP`).
- ntfy and webhook notifications for new updates, with release links.
