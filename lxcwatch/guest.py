"""Running commands in a guest: containers with pct, VMs with the QEMU guest agent.

Containers are easy: `pct exec <vmid> -- sh -c <script>` streams its output
and exits with the script's code. VMs go through the guest agent instead
(`qm guest exec`), which needs qemu-guest-agent running in the VM and the
Guest Agent option on. It doesn't stream: it waits for the command, then
prints JSON with the output and exit code. PVE ships Perl with a JSON module
on every node, so a Perl one-liner turns that back into plain output and an
exit code.

Updates take minutes and their log should be live, so jobs in VMs start the
script detached inside the VM, logging to a file there, and the node-side job
script prints that file's new lines every couple of seconds (`gx` below).
"""

import shlex

TYPES = ("lxc", "qemu")
# apt keeps a container's own config files when a package ships new ones.
APT_OPTS = "-o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold"


def guest_type(row: dict | None) -> str:
    """A guest record's type: lxc or qemu."""
    return (row or {}).get("type") or "lxc"

# The JSON `qm guest exec` prints: out-data, err-data, exitcode (missing if the
# command outlived --timeout, when only a pid comes back).
_UNPACK = ("perl -MJSON::PP -0777 -ne 'my $r = decode_json($_); print $r->{\"out-data\"} // \"\"; "
           "print STDERR $r->{\"err-data\"} // \"\"; exit(defined $r->{exitcode} ? $r->{exitcode} : 124)'")
# Exit codes of our own: the agent couldn't be reached, or the command ran too long.
AGENT_DOWN = 125
TIMED_OUT = 124


def agent_exec(vmid: int, script: str, timeout: int = 60) -> str:
    """Node command (POSIX sh) running `script` in VM `vmid` through the guest agent."""
    q = shlex.quote
    return (f"out=$(qm guest exec {vmid} --timeout {timeout} -- sh -c {q(script)} 2>&1) "
            f"|| {{ printf '%s\\n' \"$out\" >&2; exit {AGENT_DOWN}; }}; "
            f"printf '%s' \"$out\" | {_UNPACK}")


def exec_cmd(kind: str, vmid: int, script: str, timeout: int = 60) -> str:
    """Node command that runs sh `script` in the guest and exits with its code."""
    if kind == "qemu":
        return agent_exec(vmid, script, timeout)
    return f"pct exec {vmid} -- sh -c {shlex.quote(script)}"


def tool(kind: str) -> str:
    """The node CLI for this guest type (snapshot, rollback, reboot, status...)."""
    return "qm" if kind == "qemu" else "pct"


def label(kind: str) -> str:
    return "VM" if kind == "qemu" else "CT"


# Scripts run in the VM (POSIX sh, also busybox) by `gx` below.
#
# _GX_START <script> <log> <unit>: starts the script detached, writing its
# output and then `__GX_RC__ <rc>` to the log. Under systemd it runs as its own
# transient unit: started from the agent, it would sit in the agent's cgroup,
# and when apt upgrades qemu-guest-agent, systemd stops the agent by killing
# everything in that cgroup (setsid doesn't leave it). Elsewhere, setsid.
# systemd-run expands $VAR and $$ in its arguments, so the script and the
# runner go to files next to the log and only their paths are passed.
# The runner writes "<pid> <boot id>" to <log>.pid before it opens the log, so
# a poll that finds the log can tell whether the runner is still alive.
_GX_RUNNER = ('echo "$$ $(cat /proc/sys/kernel/random/boot_id 2>/dev/null)" > "$1.pid"; '
              '( sh "$1.cmd"; echo "__GX_RC__ $?" ) > "$1" 2>&1\n')
_GX_START = (
    'umask 077; rm -f "$2" "$2.pid"; '
    'printf "%s\\n" "$1" > "$2.cmd" && '
    f'printf "%s" {shlex.quote(_GX_RUNNER)} > "$2.run" || exit 1; '
    'if [ -d /run/systemd/system ] && command -v systemd-run >/dev/null 2>&1 '
    '&& systemd-run --quiet --collect --unit="$3" sh "$2.run" "$2" </dev/null >/dev/null 2>&1; then :; '
    'else setsid sh "$2.run" "$2" </dev/null >/dev/null 2>&1 & fi'
)
# _GX_POLL <log> <n>: prints how many complete lines the log has, then lines n
# onwards. If the runner is gone (killed, or the VM restarted: another boot id)
# without writing __GX_RC__, it ends with __GX_LOST__. A zombie counts as gone:
# kill -0 succeeds on one, and nothing reaps it where pid 1 isn't an init. Exit 3: no log yet.
_GX_POLL = (
    'f=$1; [ -f "$f" ] || exit 3; lost=; '
    'if [ -f "$f.pid" ] && ! grep -q "^__GX_RC__ " "$f"; then '
    'read -r p b < "$f.pid"; '
    'if [ "$b" != "$(cat /proc/sys/kernel/random/boot_id 2>/dev/null)" ] || ! kill -0 "$p" 2>/dev/null '
    '|| grep -q "^State:.*Z" "/proc/$p/status" 2>/dev/null; then lost=1; fi; fi; '
    't=$(wc -l < "$f" | tr -d " "); echo "$t"; [ "$t" -ge "$2" ] && sed -n "$2,${t}p" "$f"; '
    '[ -n "$lost" ] && echo __GX_LOST__; exit 0'
)

# Bash functions for job scripts on the node, for VMs. `gx <vmid> <job> <script>`
# runs the script detached in the VM (so a dropped agent connection, or the
# agent restarting during a package upgrade, doesn't kill it), prints its log
# as it grows and returns its exit code. The log stays in the VM's /var/tmp.
# If the script dies without an exit code (the VM restarted, or something
# killed it), gx says so and returns 1 instead of waiting forever.
GX = r"""
qga() {  # qga <vmid> <timeout> <sh script> [args...]: run in the VM, print its output
  local vmid=$1 t=$2 out; shift 2
  out=$(qm guest exec "$vmid" --timeout "$t" -- sh -c "$@" 2>&1) || { printf '%s\n' "$out" >&2; return __AGENT_DOWN__; }
  printf '%s' "$out" | __UNPACK__
}
gx() {
  local vmid=$1 log=/var/tmp/lxcwatch-$2.log n=1 fails=0 chunk rc
  if ! qga "$vmid" 30 __START__ gx "$3" "$log" "lxcwatch-$2"; then
    echo '[lxcwatch] could not start the command in the VM (is qemu-guest-agent running?)'
    return __AGENT_DOWN__
  fi
  while :; do
    sleep 2
    if ! chunk=$(qga "$vmid" 30 __POLL__ gx "$log" "$n" 2>/dev/null); then
      fails=$((fails + 1))
      if [ $fails -ge 90 ]; then echo '[lxcwatch] lost contact with the VM for 3 minutes; the command may still be running in it'; return 1; fi
      continue
    fi
    fails=0
    t=${chunk%%$'\n'*}
    if [ "$chunk" != "$t" ]; then
      while IFS= read -r line; do
        case "$line" in
          "__GX_RC__ "*) rc=${line#__GX_RC__ }; qga "$vmid" 30 'rm -f "$1" "$1.pid" "$1.cmd" "$1.run"' gx "$log" >/dev/null 2>&1; return "$rc" ;;
          __GX_LOST__)
            echo '[lxcwatch] the command in the VM stopped without reporting a result (the VM restarted, or it was killed)'
            qga "$vmid" 30 'rm -f "$1" "$1.pid" "$1.cmd" "$1.run"' gx "$log" >/dev/null 2>&1; return 1 ;;
        esac
        printf '%s\n' "$line"
      done <<< "${chunk#*$'\n'}"
    fi
    [ "$t" -ge "$n" ] 2>/dev/null && n=$((t + 1))
  done
}
""".replace("__UNPACK__", _UNPACK).replace("__AGENT_DOWN__", str(AGENT_DOWN)) \
   .replace("__START__", shlex.quote(_GX_START)).replace("__POLL__", shlex.quote(_GX_POLL))


def run_line(kind: str, vmid: int, job_id: str, script: str) -> str:
    """A job-script line running sh `script` in the guest, with live output."""
    if kind == "qemu":
        return f"gx {vmid} {shlex.quote(job_id)} {shlex.quote(script)}"
    return f"pct exec {vmid} -- sh -c {shlex.quote(script)} </dev/null"
