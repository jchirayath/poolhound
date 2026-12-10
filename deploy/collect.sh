#!/usr/bin/env bash
# Run one poolhound collector, from the host's cron, in the poolhound-jobs
# service: the same image, data and lock volume as the server, and a memory
# limit of its own. Two writers on one CSV are kept apart by the locks both
# containers take in that shared volume. A collector does not start at all if
# the server is down, which is the correct failure -- a collector writing data
# nobody is serving is a silent problem.
set -euo pipefail
# SELF-LOCATING, in either layout. Installed by bootstrap-server.sh at
# $STACK/poolhound/collect.sh, the compose project it drives is one directory
# up. Run from a checkout -- the standalone stack, scheduled by
# deploy/install-cron.sh -- one directory up is the checkout, and the project
# is deploy/compose.yml, whose directory is also where compose finds .env.
cd "$(dirname "$(readlink -f "$0")")/.."
if [[ ! -f compose.yml && -f deploy/compose.yml ]]; then
  export COMPOSE_FILE="$PWD/deploy/compose.yml"
  # Tunnel mode (install.sh, compose.tunnel.yml): the same project install.sh
  # starts, so cloudflared is a service of it rather than an "orphan" every run
  # warns about. Asks only whether a token is set; the value is never read out.
  if grep -qE '^TUNNEL_TOKEN="?[A-Za-z0-9+/=_-]' deploy/.env 2>/dev/null; then
    COMPOSE_FILE="$COMPOSE_FILE:$PWD/deploy/compose.tunnel.yml"
  fi
fi

TOOL="${1:?usage: collect.sh <wg-collect|leslies|weather|updates|watch|render|backup> [args...]}"
shift || true

case "$TOOL" in
  wg-collect|leslies|weather|updates|watch|render|chem|backup) ;;
  *) echo "refusing to run '$TOOL' — not a known collector" >&2; exit 2 ;;
esac

# WHERE A FAILURE GETS RECORDED.
#
# Cron discarded stderr into MAILTO="", so every collector that died did so in
# silence -- bin/watch for weeks, on every run, which is the job whose whole
# purpose is to notice silence. The output now goes to a log; this records the
# OUTCOME, next to the data, where bootstrap-server.sh --check can judge it
# without ssh-ing around looking for a log.
#
# On the share deliberately. The point of the record is to survive the thing
# that failed: a container that will not start takes a status file inside it
# with it, and a VM that is rebuilt takes /var/log.
#
# THE AZURE LAYOUT'S SHARE. The standalone stack keeps its data in a named
# volume with no fixed path on the host, so its crontab sets this empty and
# only the host's copy below is written.
STATUS_DIR="${POOLHOUND_STATUS_DIR-/mnt/poolhound/.collector-status}"
# AND A COPY ON THE HOST, because the share is one of the things that fails.
#
# The share was the only place this was written, with the reasoning above: a
# container that will not start takes a status file inside it with it. True,
# and it covers the wrong outage. MEASURED: /mnt/poolhound failed to mount
# after a reboot, the container correctly refused to start rather than seed a
# second history, and collect.sh skipped every job for forty hours -- 86 times,
# including `watch` every thirty minutes. Each skip called record() and every
# one of them wrote into the unmounted directory or nowhere at all, because
# record() is deliberately best-effort. What survived was the status from
# BEFORE the outage, saying exit 0, ok.
#
# Neither location covers both failures on its own: the share survives a VM
# rebuild and not an unmounted share; the host survives an unmounted share and
# not a VM rebuild. So both are written and the reader takes whichever is
# newer.
LOCAL_STATUS_DIR=/var/lib/poolhound/status

# THE SHARE IS WRITABLE FROM INSIDE THE CONTAINER, AND THIS RUNS AS ROOT.
#
# A plain `printf > "$d/$TOOL"` follows a symlink. Anything that can write the
# share -- the container, by design -- could replace .collector-status/watch
# with a link to a file under /etc, and the next cron run would truncate it as
# root on the host. So the share is written AS THE CONTAINER'S OWN UID (setpriv,
# then runuser), never as root, and every write goes through a fresh temp file
# renamed over the target: mktemp refuses to open an existing name and rename
# replaces a link rather than following it. A directory that is itself a link
# is refused outright. The share is also mounted without mfsymlinks now, so a
# client cannot create a symlink on it at all; this holds without that.
SHARE_UID=1010

_write_status() {   # _write_status DIR TOOL LINE -- runs as whoever calls it
  local d="$1" f tmp
  [ -L "$d" ] && return 1
  mkdir -p -- "$d" 2>/dev/null || return 1
  [ -L "$d" ] && return 1
  tmp=$(mktemp "$d/.$2.XXXXXX") || return 1
  printf '%s\n' "$3" > "$tmp" && mv -Tf -- "$tmp" "$d/$2" || { rm -f -- "$tmp"; return 1; }
}

_as_share_uid() {   # run a command as the share's owner, never as root
  if command -v setpriv >/dev/null 2>&1; then
    setpriv --reuid="$SHARE_UID" --regid="$SHARE_UID" --clear-groups -- "$@"
  elif command -v runuser >/dev/null 2>&1 && getent passwd "$SHARE_UID" >/dev/null; then
    runuser -u "$(getent passwd "$SHARE_UID" | cut -d: -f1)" -- "$@"
  else
    return 1                 # refuse to write the share as root
  fi
}

record() {
  # $1 exit status, $2 note. Best-effort: a collector must not fail because its
  # bookkeeping did, so every write here is allowed to fall over quietly.
  local line
  line="$(date -Is)"$'\t'"$1"$'\t'"$2"
  if [[ -n "$STATUS_DIR" ]]; then
    _as_share_uid bash -c "$(declare -f _write_status); _write_status \"\$@\"" _ \
      "$STATUS_DIR" "$TOOL" "$line" 2>/dev/null || true
  fi
  _write_status "$LOCAL_STATUS_DIR" "$TOOL" "$line" 2>/dev/null || true
}

if ! docker compose ps --status running --services 2>/dev/null | grep -qx poolhound; then
  echo "$(date -Is) poolhound container is not running — skipping $TOOL" >&2
  record 1 "container not running"
  exit 1
fi

# ONE RUN AT A TIME PER TOOL, AND NO RUN FOREVER.
#
# Cron starts a job whether or not the previous one has finished, so a vendor
# that hangs stacked an hourly pull on top of every earlier one, each holding a
# docker exec and a CSV lock. The lock is local and per tool; a tick that finds
# it held records an ordinary SKIP -- the Collection tab's word for "the
# previous run is still going" -- and exits 0, because declining to start a
# second copy is not a failure.
LOCK_DIR=/run/poolhound
mkdir -p "$LOCK_DIR" && chmod 0700 "$LOCK_DIR"
exec 9>"$LOCK_DIR/collect-$TOOL.lock"
if ! flock -n 9; then
  echo "$(date -Is) $TOOL: previous run still going — skipped" >&2
  record 0 "skipped: previous run still going"
  docker compose run --rm -T --no-deps poolhound-jobs timeout 30 python -c \
    'import sys; sys.path.insert(0, "/app"); from poolhound import runlog; runlog.record(sys.argv[1], "skipped", detail="previous run still going", by=sys.argv[2])' \
    "$TOOL" "${POOLHOUND_RUN_BY:-cron}" </dev/null >/dev/null 2>&1 || true
  exit 0
fi

# The ceiling, per tool. Each is several times the slowest run seen: the two
# lab pulls and the weather are a login plus a handful of requests, watch may
# send mail with a 30 s SMTP timeout per message, render rewrites two pages,
# and backup tars the whole history off a CIFS share under per-file locks.
case "$TOOL" in
  wg-collect|leslies|weather|updates) LIMIT=300 ;;
  chem)                       LIMIT=120 ;;
  watch|render)               LIMIT=600 ;;
  backup)                     LIMIT=1800 ;;
esac

# NOT exec. exec replaces this shell, so nothing was left to record what
# happened -- the status file would only ever have said "started".
set +e
# IN poolhound-jobs, NOT IN THE SERVER'S CONTAINER. Every job used to be a
# `docker compose exec` into the server, so it spent the server's 512 MB --
# beside a photo decode the selftest had budgeted as if nothing else ran.
# `run --rm` starts a container of the same image with the same mounts, the
# same lock volume, and a memory limit of its own (compose.poolhound.yml).
#
# -e, because the container does not inherit the host's environment. Without
# it every scheduled run would record itself as "manual", which is the
# opposite of the mistake the default avoids and just as untrue.
#
# The limit is enforced INSIDE the container, because killing the docker
# client on the host leaves the process running; the outer timeout is only a
# backstop for a docker daemon that has stopped answering.
timeout -k 30 $((LIMIT + 60)) \
  docker compose run --rm -T --no-deps -e POOLHOUND_RUN_BY="${POOLHOUND_RUN_BY:-cron}" \
  poolhound-jobs timeout -k 30 "$LIMIT" python "/app/bin/$TOOL" "$@"
rc=$?
set -e
# 137 is SIGKILL: the timeout's -k, or the kernel when the job outgrew the
# jobs container's memory. Both are named, because "timed out" for an OOM
# kill sends whoever reads it after the wrong cause.
case "$rc" in
  0)       note=ok ;;
  124)     note="exit 124: timed out after ${LIMIT}s" ;;
  137)     note="exit 137: killed -- timed out after ${LIMIT}s, or out of memory" ;;
  *)       note="exit $rc" ;;
esac
record "$rc" "$note"
exit "$rc"
