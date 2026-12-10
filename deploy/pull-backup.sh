#!/usr/bin/env bash
# =============================================================================
# pull-backup.sh — bring the pool's history off the VM and onto this machine.
#
#   ./pull-backup.sh            pull the newest tarball, verify it, prune
#   ./pull-backup.sh --check    grade what is already here, change nothing
#
# TWO WAYS TO REACH THE SERVER, chosen by one variable.
#
#   POOLHOUND_PULL_FROM unset   the author's Azure VM: `az ssh` and an Entra
#                               certificate, the server named by server.env.
#                               Everything below about the VM is this mode,
#                               and its LaunchAgent runs it with no arguments
#                               and no environment of its own.
#   POOLHOUND_PULL_FROM=poolhound-backup@pool.example.com
#                               a server installed with deploy/install.sh,
#                               over plain ssh, as the user that
#                               `install.sh --add-backup-key` created. That
#                               key is pinned on the server to
#                               deploy/backup-serve.sh, which can list the
#                               tarballs, stream one and record the pull --
#                               no sudo and no shell. POOLHOUND_PULL_KEY names
#                               the private key (optional: ssh's defaults and
#                               ~/.ssh/config apply without it).
#
#   ./pull-backup.sh --print-schedule    the daily schedule for this machine
#   ./pull-backup.sh --install-schedule  ...and install it: a crontab line
#                               on Linux, a LaunchAgent on a Mac. Plain-ssh
#                               mode only; the Azure mode's LaunchAgent is the
#                               template in deploy/launchd/.
#
# ONE SCRIPT AND NOT TWO, because what makes a copy trustworthy -- the name
# shape, the future-stamp refusal, the shrink check, the quarantine, the prune
# by arrival -- is the same whichever way the bytes arrive, and a second copy
# of it is the drift seams.py exists for. Only the transport differs.
#
# WHY THIS EXISTS
#
# docs/THREAT_MODEL.md's third open item, and the first of the two gaps
# docs/ASVS-L2.md calls out as the ones that would actually hurt: the nightly
# tarball `bin/backup` writes lands on the VM's own local disk. That is the one
# place guaranteed to fail separately from the Azure Files share, which is
# exactly what it was for — and it does not survive losing the VM. Everything
# irreplaceable in this product would then be gone: years of readings that
# cannot be re-measured.
#
# A workstation is off-box. That is the whole of the argument.
#
# WHAT THIS IS NOT
#
# IT IS NOT A COLLECTOR, and the distinction is the one CLAUDE.md's "nothing
# operational runs on a workstation" rule is actually about.
# `config.refuse_off_deployment()` exists because a pull started from a laptop
# APPENDS to a second data directory that nothing serves and nothing
# reconciles — two fabricated doses reached this household's chemicals.csv
# that way, and a shadow data directory accumulated for eight days before
# anybody noticed. This writes no CSV, touches no data directory, and reads
# only. It is read-only on the server too: it `cat`s a file and takes nothing
# else.
#
# Running `bin/backup` here instead would be the defect that rule exists to
# stop, wearing a backup's clothes. MEASURED on 2026-10-07: this checkout's
# data/ directory holds runs.csv and nothing else, 12 KB. A nightly job over
# it would produce a dated tarball, every night, containing none of the pool —
# and would look exactly like a working backup.
#
# THE FRESHNESS QUESTION IS ABOUT THE SERVER'S TARBALL, NOT THIS DOWNLOAD.
#
# A successful copy of a three-day-old tarball is a successful copy of a
# three-day-old tarball. This project has the same lesson written down about
# collectors — "a skip is not a success, and a wall of skips is not freshness",
# where lateness was measured from the most recent ATTEMPT while a skip wrote a
# fresh timestamp and collected nothing. So the age that is graded here is the
# age of the file ON THE SERVER, and a pull that works perfectly over a stale
# tarball is reported as stale.
#
# PREREQUISITES
#   az login, with Virtual Machine Administrator Login on the VM. The same
#   certificate bootstrap-server.sh uses, reused when it is still good.
# =============================================================================
set -euo pipefail

for _envf in .env server.env; do
  [ -f "$(dirname "$0")/$_envf" ] && . "$(dirname "$0")/$_envf" && break
done

RG="${RG:-CHANGE-ME-resource-group}"
VM="${VM:-CHANGE-ME-vm}"
HOST_IP="${SERVER_IP:-CHANGE-ME-ip}"
# WHICH SUBSCRIPTION THE VM IS IN, named rather than inherited. Without it
# `az ssh config` asks whatever `az account set` last chose, and a laptop
# that also works in another subscription answers ResourceGroupNotFound --
# MEASURED: five 04:10 pulls failed that way while the copy aged, because
# the default had been switched for unrelated work. And `--subscription`
# alone is NOT the fix: it picks where the VM is looked up, while the
# certificate is signed for the DEFAULT account's identity, which the VM then
# refuses ("Permission denied (publickey)"). So the default is switched for
# the mint and put back on every exit. Optional: an install whose only
# subscription is the default keeps working unchanged.
AZ_SUB=(); [ -z "${AZ_SUBSCRIPTION:-}" ] || AZ_SUB=(--subscription "$AZ_SUBSCRIPTION")
# Under $HOME, never a fixed /tmp name: az ssh config writes the certificate
# and its private key beside this file. The same directory bootstrap uses.
SSHCFG="${SERVER_SSH_CONFIG:-$HOME/.ssh/poolhound/ssh.config}"
PULL_FROM="${POOLHOUND_PULL_FROM:-}"
PULL_KEY="${POOLHOUND_PULL_KEY:-}"
[ -n "$PULL_FROM" ] || { mkdir -p "$(dirname "$SSHCFG")" && chmod 700 "$(dirname "$SSHCFG")"; }
SRC="$(cd "$(dirname "$0")/.." && pwd)"

# WHERE THE COPIES LAND, and deliberately NOT inside the repository.
#
# This tree is publishable and is meant to be opened; one household's pool
# history has no business inside it, which is why data/ is gitignored and why
# the CSVs were removed from version control on purpose. A backup directory in
# here would be one `git add -A` away from publishing the thing this exists to
# protect. Outside, by default, and the guard below refuses the inside case
# whatever anybody sets.
DEST="${POOLHOUND_PULL_DIR:-$HOME/Backups/poolhound}"
REMOTE_DIR="/var/lib/poolhound/backups"
# BY COUNT, NEVER BY AGE ALONE. Pruning on mtime deleted copies whenever the
# clock said so -- a laptop asleep for five weeks would wake, pull nothing new
# (or fail to), and delete every copy it held. Now: the newest KEEP_N are kept
# whatever their age, plus the newest of each of the last KEEP_MONTHS months.
KEEP_N="${POOLHOUND_PULL_KEEP:-30}"
KEEP_MONTHS="${POOLHOUND_PULL_KEEP_MONTHS:-12}"
# Two nights of slack, the same figure bootstrap-server.sh --check grades the
# server's own copy against. A nightly job that missed once is not an alarm.
STALE_H="${POOLHOUND_PULL_STALE_H:-48}"

c()   { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
ok()  { printf '\033[1;32m  ✓\033[0m %s\n' "$*"; }
warn(){ printf '\033[1;33m  !\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

# Everything whose loss would be permanent. A tarball that OPENS but holds none
# of these is the failure this verification is for: `tar -tzf` succeeding tells
# you the gzip stream is intact, not that the thing inside is a pool. The names
# come from config.HISTORY_FILES; samples.csv is the one every deployment has.
WANT_INSIDE="samples.csv"
# config.HISTORY_FILES, which a selftest holds this to. A stranger's server
# may have no Pi and so no samples.csv at all; for that pool a copy must hold
# at least one of these. GROWS_ONLY is the subset nothing ever deletes a row
# from (a dose and a stock count can be deleted on the page, so those two may
# legitimately get shorter).
HISTORY="samples.csv readings.csv leslies.csv lab.csv chemicals.csv manual.csv stock.csv"
GROWS_ONLY="samples.csv readings.csv leslies.csv lab.csv manual.csv"

has_member() {   # has_member "LISTING" NAME -- no pipe, so no SIGPIPE under pipefail
  case $'\n'"$1"$'\n' in *$'\n'"$2"$'\n'*) return 0 ;; esac
  return 1
}

lines_in() {     # lines_in TARBALL MEMBER -- its line count, 0 when it is absent
  tar -xzOf "$1" "$2" 2>/dev/null | wc -l | tr -d ' '
}

# IS THIS A POOL, AND HAS ITS HISTORY NOT SHRUNK? verify_copy PART PREV STRICT
# prints why not and returns 1 (will not open), 2 (no pool in it) or 3
# (shrunk, which the caller quarantines). STRICT is the author's rule --
# samples.csv must be there and must not be shorter than PREV's -- and it is
# also applied whenever PREV held samples.csv, so a pool that HAD a Pi cannot
# pass by losing it. Without it: at least one history file, and none of the
# GROWS_ONLY files shorter than in PREV.
verify_copy() {
  local part="$1" prev="$2" strict="${3:-0}" inside prev_inside="" f held="" now_n then_n check
  inside=$(tar -tzf "$part" 2>/dev/null) || { echo "the copy will not open as a gzip tarball"; return 1; }
  [ -z "$prev" ] || prev_inside=$(tar -tzf "$prev" 2>/dev/null || true)
  has_member "$prev_inside" "$WANT_INSIDE" && strict=1
  for f in $HISTORY; do has_member "$inside" "$f" && held="$held $f"; done
  if [ "$strict" = 1 ]; then
    has_member "$inside" "$WANT_INSIDE" || {
      echo "the tarball opens but has no $WANT_INSIDE in it — that is not this pool.
  What it holds: $(printf '%s' "$inside" | tr '\n' ' ')"; return 2; }
    check="$WANT_INSIDE"
  else
    [ -n "$held" ] || {
      echo "the tarball opens but holds none of the pool's history ($HISTORY).
  What it holds: $(printf '%s' "$inside" | tr '\n' ' ')"; return 2; }
    check="$GROWS_ONLY"
  fi
  [ -n "$prev" ] || return 0
  for f in $check; do
    now_n=$(lines_in "$part" "$f")
    then_n=$(lines_in "$prev" "$f")
    if [ "${then_n:-0}" -gt 0 ] && [ "${now_n:-0}" -lt "$then_n" ]; then
      echo "the new tarball's $f has $now_n line(s) and $(basename "$prev") had $then_n."
      return 3
    fi
  done
  return 0
}

# THE NAMES IN THE SERVER'S BACKUP DIRECTORY ARE THE CONTAINER'S TO CHOOSE.
#
# It is bind-mounted read-write into poolhound, so a compromised container can
# create poolhound-29991231-000000.tgz. Anything here that ordered by the
# stamp in a name would then prune the real copies in its favour, and a shrink
# baseline chosen by name would refuse every later pull. So: a remote name
# whose stamp is in the future is refused; local copies are ordered by their
# LOCAL ARRIVAL (the mtime set when this script accepted them) and never by
# name; and the listing is a find -print0, never parsed ls output.
mtime_of() { stat -c %Y -- "$1" 2>/dev/null || stat -f %m -- "$1"; }
month_of() { date -d "@$1" +%Y%m 2>/dev/null || date -r "$1" +%Y%m; }

stamp_epoch() {   # poolhound-YYYYMMDD-HHMMSS.tgz -> its stamp, READ AS UTC
  # bin/backup stamps in the container's local zone, which is behind UTC, so
  # reading it as UTC places it EARLIER than the real instant: a genuine name
  # is never "in the future" here, and an age computed from it errs long.
  local s=${1#poolhound-}
  s=${s%.tgz}
  TZ=UTC date -d "${s:0:8} ${s:9:2}:${s:11:2}:${s:13:2}" +%s 2>/dev/null \
    || TZ=UTC date -j -f '%Y%m%d-%H%M%S' "$s" +%s 2>/dev/null
}

choose_newest() {  # names on stdin -> the newest believable one on stdout
  # Returns 3 when a future-stamped name was seen (and ignored), so the caller
  # can fail the run loudly while still pulling the real newest copy.
  local cand st now_s best=0 name="" planted=0
  now_s=$(date '+%s')
  while IFS= read -r cand; do
    [ -n "$cand" ] || continue
    case "$cand" in
      poolhound-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-[0-9][0-9][0-9][0-9][0-9][0-9].tgz) ;;
      *) warn "ignoring a name bin/backup does not write: $(printf '%q' "$cand")" >&2; continue ;;
    esac
    st=$(stamp_epoch "$cand") || { warn "ignoring an unreadable stamp: $cand" >&2; continue; }
    # A STAMP IN THE FUTURE is a name somebody chose, not one bin/backup wrote.
    if [ "$st" -gt $(( now_s + 3600 )) ]; then
      warn "REFUSING $cand: its stamp is in the future — planted, not written by bin/backup" >&2
      planted=1
      continue
    fi
    if [ "$st" -gt "$best" ]; then best=$st; name=$cand; fi
  done
  printf '%s\n' "$name"
  [ "$planted" -eq 0 ] || return 3
}

local_copies() {  # "arrival-epoch<TAB>path", newest arrival first
  local f
  find "$1" -maxdepth 1 -type f -name 'poolhound-*.tgz' -print0 2>/dev/null \
    | while IFS= read -r -d '' f; do
        printf '%s\t%s\n' "$(mtime_of "$f")" "$f"
      done | sort -rn
}

prune_copies() {   # prune_copies DIR -- prints how many it removed
  local gone=0 kept=0 months=" " m f mo
  while IFS=$'\t' read -r m f; do
    [ -n "$f" ] || continue
    mo=$(month_of "$m")
    if [ "$kept" -lt "$KEEP_N" ]; then
      kept=$((kept+1))
    elif [ "${months#* $mo }" = "$months" ] && [ "$(printf '%s' "$months" | wc -w)" -lt "$KEEP_MONTHS" ]; then
      :                                 # the newest arrival of an older month
    else
      rm -f -- "$f" && gone=$((gone+1))
      continue
    fi
    case "$months" in *" $mo "*) ;; *) months="$months$mo " ;; esac
  done <<< "$(local_copies "$1")"
  echo "$gone"
}


MODE="${1:-pull}"

# ---------------------------------------------------------------- plain-ssh mode
#
# THE ADDRESS AND THE KEY PATH GO ON AN ssh COMMAND LINE, and into a crontab
# or a plist when the schedule is installed. So they are matched before
# anything uses them: a destination starting with "-" is an ssh OPTION
# (-oProxyCommand=... runs a local command), and a quote or a % in a crontab
# line is syntax.
SAFE_PATH='^[A-Za-z0-9._/@+-]+$'
if [ -n "$PULL_FROM" ]; then
  [[ "$PULL_FROM" =~ ^([A-Za-z0-9._-]+@)?[A-Za-z0-9][A-Za-z0-9.-]*$ ]] \
    || die "POOLHOUND_PULL_FROM must be user@host or a host (an alias in ~/.ssh/config is fine): $(printf '%q' "$PULL_FROM")"
  case "$PULL_KEY" in "~/"*) PULL_KEY="$HOME/${PULL_KEY#\~/}" ;; esac
  if [ -n "$PULL_KEY" ]; then
    [[ "$PULL_KEY" =~ $SAFE_PATH ]] || die "POOLHOUND_PULL_KEY has characters this script will not pass on: $(printf '%q' "$PULL_KEY")"
    [ -r "$PULL_KEY" ] || die "no readable private key at $PULL_KEY"
  fi
fi

# The daily schedule, for THIS mode only. A crontab line on Linux; a
# LaunchAgent on a Mac, because cron does not fire while a Mac sleeps (the
# plist template in deploy/launchd/ says more). Its own label, so it can never
# replace the Azure mode's LaunchAgent on the same machine.
SCHED_LABEL=com.poolhound.backup-pull-ssh
SCHED_TAG="# poolhound-backup-pull"
schedule_text() {   # schedule_text OS SELF -- prints the cron line or the plist
  local os="$1" self="$2" v
  for v in "$self" "$DEST" ${PULL_KEY:+"$PULL_KEY"}; do
    [[ "$v" =~ $SAFE_PATH ]] || die "$(printf '%q' "$v") has characters a schedule line cannot carry safely; move it, or set POOLHOUND_PULL_DIR"
  done
  if [ "$os" = Darwin ]; then
    printf '%s\n' '<?xml version="1.0" encoding="UTF-8"?>' \
      '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">' \
      '<plist version="1.0">' '<dict>' \
      "  <key>Label</key><string>$SCHED_LABEL</string>" \
      "  <key>ProgramArguments</key><array><string>$self</string></array>" \
      '  <key>StartCalendarInterval</key><dict><key>Hour</key><integer>4</integer><key>Minute</key><integer>10</integer></dict>' \
      '  <key>EnvironmentVariables</key><dict>' \
      '    <key>PATH</key><string>/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>' \
      "    <key>POOLHOUND_PULL_FROM</key><string>$PULL_FROM</string>" \
      "    <key>POOLHOUND_PULL_DIR</key><string>$DEST</string>"
    [ -z "$PULL_KEY" ] || printf '%s\n' "    <key>POOLHOUND_PULL_KEY</key><string>$PULL_KEY</string>"
    printf '%s\n' '  </dict>' \
      "  <key>StandardOutPath</key><string>$DEST/pull.log</string>" \
      "  <key>StandardErrorPath</key><string>$DEST/pull.err</string>" \
      '  <key>RunAtLoad</key><false/>' '</dict>' '</plist>'
  else
    printf '10 4 * * * POOLHOUND_PULL_FROM=%s%s POOLHOUND_PULL_DIR=%s %s >>%s/pull.log 2>&1 %s\n' \
      "$PULL_FROM" "${PULL_KEY:+ POOLHOUND_PULL_KEY=$PULL_KEY}" "$DEST" "$self" "$DEST" "$SCHED_TAG"
  fi
}

case "$MODE" in
  --check) printf '%s  poolhound: grading the local copies\n' \
             "$(date '+%Y-%m-%d %H:%M:%S %z')" ;;
  --print-schedule|--install-schedule) ;;
  *)       printf '%s  poolhound: pulling the history off the %s\n' \
             "$(date '+%Y-%m-%d %H:%M:%S %z')" "${PULL_FROM:-VM}" ;;
esac

# ---------------------------------------------------------------- the destination
#
# --check NEVER CREATES IT. A directory that this script made a moment ago is
# not evidence of anything, and "it does not exist" is the wrong answer to
# "is there a backup here" — the right one is "no copy exists", which is what
# the --check branch says. A grader that reports a missing directory instead of
# a missing backup is a grader that buries its own finding.
if [ "$MODE" != "--check" ] && [ "$MODE" != "--print-schedule" ]; then
  mkdir -p "$DEST" 2>/dev/null || true
  [ -d "$DEST" ] || die "$DEST does not exist and could not be created"
  # 700, AND THE TARBALLS 600 BELOW. What arrives here is not just readings:
  # the archive carries config.toml, which holds the house address and the
  # paths to every credential, and audit.csv, which holds the email address of
  # everybody who has ever touched the pool. On the share those files are
  # mounted 0660; a directory under $HOME is 755 by default, which on a shared
  # or managed Mac is every other account on the machine.
  chmod 700 "$DEST" 2>/dev/null || true
fi

# A COPY INSIDE THE THING IT IS COPYING IS NOT A COPY. bin/backup refuses a
# destination inside the data directory for this reason; the version of that
# mistake available here is a destination inside the checkout, which is both a
# publication risk and — if POOLHOUND_DATA were ever pointed at this tree — the
# original defect exactly.
case "$(cd "$DEST" 2>/dev/null && pwd || printf '%s' "$DEST")/" in
  "$SRC"/*) die "$DEST is inside the checkout at $SRC.
  This tree is published; one household's pool history does not belong in it.
  Set POOLHOUND_PULL_DIR to somewhere outside, or leave it at the default." ;;
esac

case "$MODE" in
  --print-schedule|--install-schedule)
    [ -n "$PULL_FROM" ] || die "set POOLHOUND_PULL_FROM (and POOLHOUND_PULL_KEY) first, as for a pull.
  The Azure mode's schedule is deploy/launchd/com.poolhound.backup-pull.plist."
    sched=$(schedule_text "$(uname -s)" "$SRC/deploy/pull-backup.sh") || exit 1
    if [ "$MODE" = --print-schedule ]; then printf '%s\n' "$sched"; exit 0; fi
    mkdir -p "$DEST" && chmod 700 "$DEST"
    if [ "$(uname -s)" = Darwin ]; then
      plist="$HOME/Library/LaunchAgents/$SCHED_LABEL.plist"
      mkdir -p "$(dirname "$plist")"
      printf '%s\n' "$sched" > "$plist"
      launchctl bootout "gui/$(id -u)/$SCHED_LABEL" 2>/dev/null || true
      launchctl bootstrap "gui/$(id -u)" "$plist" || die "launchctl would not load $plist"
      ok "daily at 04:10: $plist (log: $DEST/pull.log)"
    else
      command -v crontab >/dev/null || die "no crontab here; add this line to your scheduler:
$sched"
      { crontab -l 2>/dev/null | grep -vF "$SCHED_TAG" || true; printf '%s\n' "$sched"; } | crontab - \
        || die "crontab refused the line"
      ok "daily at 04:10 in your crontab (log: $DEST/pull.log)"
    fi
    ok "check on it any time: ./deploy/pull-backup.sh --check"
    exit 0 ;;
esac

# ---------------------------------------------------------------- --check only
if [ "$MODE" = "--check" ]; then
  c "what is already on this machine"
  newest=$(local_copies "$DEST" | head -1 | cut -f2-)
  if [ -z "$newest" ]; then
    warn "NO LOCAL COPY EXISTS in $DEST"
    warn "  the VM is the only thing holding this pool's history"
    warn "  run it once by hand:  ./deploy/pull-backup.sh"
    exit 1
  fi
  age_h=$(( ( $(date '+%s') - $(mtime_of "$newest") ) / 3600 ))
  n=$(local_copies "$DEST" | grep -c . || true)
  size=$(du -h "$newest" | cut -f1 | tr -d ' ')
  if [ "$age_h" -le "$STALE_H" ]; then
    ok "$n copy(ies) here; the newest is ${age_h}h old, $size"
    ok "$(basename "$newest")"
    exit 0
  fi
  warn "the newest local copy is ${age_h}h old — the daily pull is not running"
  if [ -z "$PULL_FROM" ]; then
    warn "  launchctl print gui/$(id -u)/com.poolhound.backup-pull | grep -i 'last exit'"
  elif [ "$(uname -s)" = Darwin ]; then
    warn "  launchctl print gui/$(id -u)/$SCHED_LABEL | grep -i 'last exit'; and $DEST/pull.err"
  else
    warn "  crontab -l | grep poolhound-backup-pull; and $DEST/pull.log"
  fi
  exit 1
fi

# ---------------------------------------------------------------- plain ssh
#
# The plain-ssh mode's whole transport. The key is pinned on the server to
# backup-serve.sh, so the "commands" below are three words that script
# matches -- never a shell line. ServerAlive for the reason given at the
# Azure mode's SSH below; BatchMode because a schedule cannot answer a prompt,
# and so accept-new: the first connection records the server's host key, and
# every later one refuses a key that has changed.
if [ -n "$PULL_FROM" ]; then
  SSH=(ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new -o ConnectTimeout=20
       -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
  [ -z "$PULL_KEY" ] || SSH+=(-i "$PULL_KEY" -o IdentitiesOnly=yes)
  HOST_IP="$PULL_FROM"
  REMOTE_HINT="sudo ./deploy/collect.sh backup, from the checkout on the server"
  "${SSH[@]}" "$HOST_IP" list >/dev/null \
    || die "cannot reach $HOST_IP, or it refused this key.
  Try by hand:  ssh ${PULL_KEY:+-i $PULL_KEY }$HOST_IP list
  On the server the key goes in with:  sudo ./deploy/install.sh --add-backup-key '<the .pub line>'"
else
REMOTE_HINT="sudo \$STACK/poolhound/collect.sh backup"
# (The Azure mode, from here to the matching `fi` below the SSH array.)

# ---------------------------------------------------------------- the certificate
#
# Lifted from bootstrap-server.sh rather than shared, because a shell library
# between two scripts that are each run by hand is a third thing to keep
# working. The REASON it is bounded is worth carrying across, though: an
# unbounded `az ssh config` once sat here for fifty-three minutes with both
# streams sent to /dev/null, and from a launchd job that is a backup that
# silently never finishes.
command -v az >/dev/null || die "azure-cli required (brew install azure-cli)"
az account show --query user.name -o tsv >/dev/null 2>&1 \
  || die "not logged in to Azure — run: az login
  A scheduled pull cannot do this for you. This is the one failure mode that
  needs a person, which is why it exits non-zero rather than warning."

bounded() {
  local secs="$1"; shift
  "$@" & local pid=$!
  ( sleep "$secs"; kill -TERM "$pid" 2>/dev/null
    sleep 5;       kill -KILL "$pid" 2>/dev/null ) & local dog=$!
  local rc=0; wait "$pid" || rc=$?
  kill "$dog" 2>/dev/null; wait "$dog" 2>/dev/null
  return "$rc"
}

cert_until() {
  local cert; cert=$(awk -F'"' '/CertificateFile/{print $2; exit}' "$1" 2>/dev/null)
  [ -s "$cert" ] || return 1
  ssh-keygen -L -f "$cert" 2>/dev/null | awk '/Valid:/{print $5; exit}'
}

cert_good() {
  local until_ exp now
  until_=$(cert_until "$1") || return 1
  [ -n "$until_" ] || return 1
  exp=$(date -j -f '%Y-%m-%dT%H:%M:%S' "$until_" '+%s' 2>/dev/null) \
    || exp=$(date -d "$until_" '+%s' 2>/dev/null) || return 1
  now=$(date '+%s')
  [ $(( exp - now )) -gt 600 ]
}

c "Entra SSH certificate"
AZLOG="$(mktemp "${TMPDIR:-/tmp}/poolhound-az-ssh-pull.XXXXXX")"
AZ_PREV=""
az_restore() {
  [ -n "$AZ_PREV" ] || return 0
  az account set --subscription "$AZ_PREV" >/dev/null 2>&1 \
    || warn "could not put the az default back to $AZ_PREV: az account set --subscription $AZ_PREV"
  AZ_PREV=""
}
trap 'rm -f "$AZLOG"; az_restore' EXIT
if [ -n "${AZ_SUBSCRIPTION:-}" ]; then
  cur=$(az account show --query id -o tsv 2>/dev/null || true)
  want=$(az account show "${AZ_SUB[@]}" --query id -o tsv 2>/dev/null) \
    || die "az knows no subscription $AZ_SUBSCRIPTION (AZ_SUBSCRIPTION in server.env)"
  if [ "$cur" != "$want" ]; then
    AZ_PREV="$cur"
    az account set "${AZ_SUB[@]}" || die "could not switch az to $AZ_SUBSCRIPTION"
  fi
fi
# The certificate must be for the identity the VM admits -- the account that
# owns AZ_SUBSCRIPTION -- and not merely unexpired: a certificate minted while
# the default was another account is valid for an hour and refused every time.
me=$(az account show --query user.name -o tsv 2>/dev/null || true)
cert_mine() {
  local cert; cert=$(awk -F'"' '/CertificateFile/{print $2; exit}' "$1" 2>/dev/null)
  [ -n "$me" ] && [ -s "$cert" ] && ssh-keygen -L -f "$cert" 2>/dev/null \
    | awk '/Principals:/{p=1; next} p && /^[[:space:]]+[^[:space:]]/{print $1; next} {p=0}' \
    | grep -Fqx -- "$me"
}
if cert_good "$SSHCFG" && cert_mine "$SSHCFG"; then
  ok "reusing $SSHCFG — valid until $(cert_until "$SSHCFG")"
else
  bounded 120 az ssh config --file "$SSHCFG" --resource-group "$RG" --name "$VM" \
          --overwrite >"$AZLOG" 2>&1 \
    || { [ -s "$AZLOG" ] && sed 's/^/    /' "$AZLOG" >&2
         die "az ssh config did not finish within 120s (or failed); its output is printed above"; }
  ok "minted a certificate — valid until $(cert_until "$SSHCFG")"
fi
az_restore
# ServerAlive, because a link that goes quiet mid-copy otherwise holds this
# job -- and the laptop awake -- until TCP gives up, which can be hours.
SSH=(ssh -F "$SSHCFG" -o BatchMode=yes -o ConnectTimeout=20
     -o ServerAliveInterval=15 -o ServerAliveCountMax=4)
"${SSH[@]}" "$HOST_IP" true 2>/dev/null || die "cannot reach the server at $HOST_IP"
fi

# ---------------------------------------------------------------- what to fetch
#
# A FILENAME OUT OF THAT DIRECTORY IS NOT A SHELL TOKEN, and this project has
# already paid for the lesson: the backup freshness check read the newest
# tarball's name off the server and interpolated it into
# `sudo sh -c "… stat -c %Y '$bk' …"`. That directory is bind-mounted
# read-write into the container, so a compromised poolhound could create
# `poolhound-$(whatever).tgz` and have it run as root on the host the next time
# anybody ran --check. Container to host, through the check added to prove the
# backups were real.
#
# So: the name is chosen entirely on the far side, comes back as a BASENAME
# only, and is refused here unless it matches the shape bin/backup writes —
# `poolhound-YYYYMMDD-HHMMSS.tgz` and nothing else. Only after that is it
# allowed to appear in a command, where it is additionally quoted and guarded
# with `--`.
c "the newest tarball on the server"
# Every name, as a glob loop on the far side (no ls), links skipped there.
if [ -n "$PULL_FROM" ]; then
  names=$("${SSH[@]}" "$HOST_IP" list 2>/dev/null | tr -d '\r' || true)
else
names=$("${SSH[@]}" "$HOST_IP" \
  'sudo sh -c '"'"'for f in /var/lib/poolhound/backups/poolhound-*.tgz; do [ -f "$f" ] && [ ! -L "$f" ] && printf "%s\n" "${f##*/}"; done'"'"'' \
  2>/dev/null | tr -d '\r' || true)
fi

planted=""
name=$(choose_newest <<< "$names") || planted=1
now_s=$(date '+%s')
best=0
[ -z "$name" ] || best=$(stamp_epoch "$name")

[ -n "$name" ] || die "NO USABLE BACKUP on the server in $REMOTE_DIR
  Nothing to pull, and nothing protecting this pool's history.
  Run it there:  $REMOTE_HINT"

# The age of the newest tarball ON THE SERVER, from its stamp (read as UTC, so
# it errs long by the zone offset). Graded below, after the copy, because a
# perfect copy of a stale tarball is still a stale backup.
remote_h=$(( (now_s - best) / 3600 ))

ok "$name${remote_h:+, ${remote_h}h old on the server}"

# ---------------------------------------------------------------- the copy
#
# To a .part file first, verified, then moved into place. A half-written
# tarball that carries the final name is worse than no tarball at all: it is
# the only copy somebody will reach for, and it will not open. The same
# argument the agent's guard file makes about an atomic write, for the same
# reason.
target="$DEST/$name"
part="$target.part"
if [ -f "$target" ]; then
  ok "already here — not re-fetching $(du -h "$target" | cut -f1 | tr -d ' ')"
else
  c "copying"
  rm -f "$part"
  # `cat --` with the validated basename. Nothing on the far side re-parses it.
  # And never through a link: the directory is the container's to write, and a
  # root `cat` of a planted symlink would hand this machine a host file.
  # In the plain-ssh mode backup-serve.sh matches `get NAME` and checks the
  # name's shape and the link again on its side.
  if [ -n "$PULL_FROM" ]; then
    "${SSH[@]}" "$HOST_IP" "get $name" > "$part" \
      || { rm -f "$part"; die "the copy failed; nothing was left behind"; }
  else
  "${SSH[@]}" "$HOST_IP" "sudo sh -c '[ -f \"\$1\" ] && [ ! -L \"\$1\" ] && exec cat -- \"\$1\"' _ '$REMOTE_DIR/$name'" > "$part" \
    || { rm -f "$part"; die "the copy failed; nothing was left behind"; }
  fi

  [ -s "$part" ] || { rm -f "$part"; die "the copy produced an empty file"; }

  # DOES IT OPEN, AND IS THERE A POOL IN IT? `tar -tzf` succeeding says the
  # gzip stream is intact. It does not say the archive holds anything worth
  # keeping — and this checkout's own data directory would produce a tarball
  # that opens and contains runs.csv alone, which is exactly the shape of a
  # backup that looks fine and is not one.
  #
  # AND THE HISTORY HAS NOT SHRUNK. samples.csv is append-only, so fewer rows
  # than the copy before this one means a truncated or replaced file on the
  # server -- and keeping that while pruning the good copies away is how a
  # backup loses the thing it protects. Compared with the last ACCEPTED copy
  # by arrival, never by name. A shrunken copy is kept in quarantine/ for a
  # person to look at, nothing is pruned, the run fails -- and the next pull
  # still compares against the last accepted copy, so it is not blocked.
  # verify_copy (above) is the rule, for both modes; the Azure mode is STRICT.
  prev=$(local_copies "$DEST" | head -1 | cut -f2-)
  vrc=0
  why=$(verify_copy "$part" "$prev" "$([ -n "$PULL_FROM" ] && echo 0 || echo 1)") || vrc=$?
  case "$vrc" in
    0) ;;
    3) mkdir -p "$DEST/quarantine" && chmod 700 "$DEST/quarantine"
       mv -f "$part" "$DEST/quarantine/$name"
       chmod 600 "$DEST/quarantine/$name" 2>/dev/null || true
       die "$why
  It is append-only, so the history on the server has SHRUNK. The new copy is
  in $DEST/quarantine/, nothing was pruned, and the last accepted copy stays
  the baseline. Look at that file on the server before anything else runs." ;;
    *) rm -f "$part"; die "$why" ;;
  esac
  inside=$(tar -tzf "$part" 2>/dev/null)

  mv -f "$part" "$target"
  touch -- "$target"                     # its arrival: what ordering reads
  chmod 600 "$target" 2>/dev/null || true
  ok "$(du -h "$target" | cut -f1 | tr -d ' ') verified, $(printf '%s\n' "$inside" | wc -l | tr -d ' ') file(s) inside"
fi

# TELL THE SERVER, in the plain-ssh mode: it cannot see a pull otherwise, and
# install.sh --check says "every backup is on this machine only" until it
# hears. Only after the copy is held here and verified. Best-effort: the copy
# is real whether or not the stamp lands, so a failure warns and goes on.
if [ -n "$PULL_FROM" ]; then
  "${SSH[@]}" "$HOST_IP" "ack $name" >/dev/null \
    || warn "the server did not record this pull; its --check will not see it (re-run --add-backup-key there)"
fi

# ---------------------------------------------------------------- prune
#
# A disk that fills is an outage, which is the reason bin/backup prunes its own
# directory on the far side. BY COUNT here: the newest KEEP_N by local ARRIVAL,
# plus the newest arrival of each of the last KEEP_MONTHS months. Only this
# script's own naming is ever considered, so nothing else can be deleted.
gone=$(prune_copies "$DEST")
[ "$gone" -eq 0 ] || ok "pruned $gone beyond the newest $KEEP_N and one a month for $KEEP_MONTHS months"

# ---------------------------------------------------------------- the verdict
#
# THE LAST LINE IS ABOUT THE POOL, NOT ABOUT THIS SCRIPT. Exiting 0 here means
# there is a current copy of this household's history on this machine. It does
# NOT mean the download worked, because the download working over a stale
# tarball is a thing that can happen every night for a month.
n=$(local_copies "$DEST" | grep -c . || true)
if [ -n "${planted:-}" ]; then
  warn "the server's backup directory holds a future-stamped name — see above"
  warn "  something other than bin/backup wrote there; treat the container as suspect"
  exit 1
fi
if [ -n "$remote_h" ] && [ "$remote_h" -gt "$STALE_H" ]; then
  warn "the server's newest tarball is ${remote_h}h old — its nightly job is not running"
  warn "  this copy is current with the SERVER and neither is current with the pool"
  warn "  check there: $REMOTE_HINT"
  exit 1
fi
ok "$n copy(ies) in $DEST — this pool's history now exists somewhere the VM cannot take with it"
