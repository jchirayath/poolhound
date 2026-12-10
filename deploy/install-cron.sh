#!/usr/bin/env bash
# Put the collectors' schedule on a STANDALONE server (deploy/compose.yml).
#
#   sudo ./deploy/install-cron.sh            # install, or bring up to date
#   sudo ./deploy/install-cron.sh --check    # is the installed schedule this one?
#        ./deploy/install-cron.sh --print    # show what would be installed
#
# Run it on the server, from the checkout the stack was started from. It
# installs /etc/cron.d/poolhound and /etc/logrotate.d/poolhound and creates
# the backup directory the containers write as uid 1010.
#
# WHY A SCRIPT AND NOT A SERVICE. The collectors (WaterGuru, Leslie's, weather,
# the watchdog, the six-hourly render, the nightly backup) are short jobs, each
# started by deploy/collect.sh in the poolhound-jobs service. Something on the
# host has to start them, and a scheduler container would need the Docker
# socket, which is root on the host. Cron is already there.
#
# THE SAME SCHEDULE AS THE AZURE DEPLOYMENT, from the same template,
# deploy/poolhound-cron: bootstrap-server.sh fills its stack path, and this
# fills the checkout's. One file says when each collector runs.
#
# The Azure deployment (bootstrap-server.sh) installs its own and does not use
# this; this refuses to replace a schedule it did not write.
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd -P)"
TEMPLATE="$SRC/deploy/poolhound-cron"
CRON=/etc/cron.d/poolhound
ROTATE=/etc/logrotate.d/poolhound
BACKUPS=/var/lib/poolhound/backups
STATUS=/var/lib/poolhound/status
MARK="# installed by deploy/install-cron.sh for the standalone stack"

ok()  { printf '  \033[1;32m✓\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

render() {
  # A cron line is a shell command run as root, so the path written into it
  # is held to characters that cannot mean anything else.
  [[ "$SRC" =~ ^/[A-Za-z0-9._/-]+$ ]] \
    || die "the checkout's path ($SRC) has characters cron would interpret; clone it somewhere plainer"
  [[ -f "$TEMPLATE" ]] || die "no $TEMPLATE"
  printf '%s\n' "$MARK"
  # The template's lines run $STACK/poolhound/collect.sh, which is where
  # bootstrap installs it; here it runs from the checkout. And the share the
  # Azure layout records outcomes on does not exist: POOLHOUND_STATUS_DIR
  # empty, so only the host's copy in /var/lib/poolhound/status is written.
  sed -e "s|^STACK=@@STACK@@\$|STACK=$SRC|" \
      -e 's|\$STACK/poolhound/collect\.sh|$STACK/deploy/collect.sh|g' \
      -e 's|^POOLHOUND_RUN_BY=cron$|POOLHOUND_RUN_BY=cron\nPOOLHOUND_STATUS_DIR=""|' \
      "$TEMPLATE"
}

case "${1:-install}" in
  --print)
    render
    exit 0 ;;
  --check)
    want="$(render)"
    fails=0
    if [[ ! -f "$CRON" ]]; then
      echo "  ! no $CRON: nothing is collected"; fails=1
    elif [[ "$(cat "$CRON")" != "$want" ]]; then
      echo "  ! $CRON is not this checkout's schedule: run sudo $0"; fails=1
    else
      ok "$CRON is this checkout's schedule"
    fi
    if [[ "$(stat -c %u:%g "$BACKUPS" 2>/dev/null)" == "1010:1010" ]]; then
      ok "$BACKUPS belongs to the containers' user"
    else
      echo "  ! $BACKUPS is missing or not owned by 1010:1010: the nightly backup cannot write"; fails=1
    fi
    exit "$fails" ;;
  install) ;;
  *) die "usage: $0 [--check | --print]" ;;
esac

[[ "$(uname -s)" == Linux ]] || die "run this on the server (Linux), not on the machine you deploy from"
[[ "$(id -u)" -eq 0 ]] || die "run it with sudo: it writes /etc/cron.d and /var/lib/poolhound"
[[ -f "$SRC/deploy/compose.yml" ]] || die "no deploy/compose.yml under $SRC"
command -v docker >/dev/null && docker compose version >/dev/null 2>&1 \
  || die "docker compose is not installed here"
command -v flock >/dev/null || die "flock is not installed (util-linux)"
# A CRON THAT READS /etc/cron.d. A minimal server image may have none at all.
if ! command -v cron >/dev/null && ! command -v crond >/dev/null; then
  if command -v apt-get >/dev/null; then
    apt-get update -qq && apt-get install -y -qq cron >/dev/null
  elif command -v dnf >/dev/null; then
    dnf install -y -q cronie >/dev/null
  else
    die "no cron here: install cron (Debian, Ubuntu) or cronie (Fedora, RHEL) and run this again"
  fi
  systemctl enable --now cron 2>/dev/null || systemctl enable --now crond 2>/dev/null || true
  ok "installed cron"
fi
[[ -d /etc/cron.d ]] || die "/etc/cron.d does not exist: this needs a cron that reads it (Debian's cron, or cronie)"

# CRON RUNS THESE AS ROOT. Anyone who can rewrite collect.sh or the compose
# file it drives can run anything as root, so neither may be writable by a
# group or by everybody. (Their owner can already run docker, which is root
# by another name.)
loose="$(find "$SRC" "$SRC/deploy" "$SRC/deploy/collect.sh" "$SRC/deploy/compose.yml" \
           "$SRC/deploy/compose.tunnel.yml" \
           -maxdepth 0 -perm /022 2>/dev/null || true)"
[[ -z "$loose" ]] || die "writable by group or others, and cron would run it as root:
$loose
  fix with: chmod go-w <each path above>"

if [[ -f "$CRON" ]] && ! grep -qxF "$MARK" "$CRON"; then
  die "$CRON exists and was not written by this script (bootstrap-server.sh's?); not replacing it"
fi

install -d -m 0755 /var/lib/poolhound
install -d -o 1010 -g 1010 -m 0750 "$BACKUPS"
chown 1010:1010 "$BACKUPS" && chmod 0750 "$BACKUPS"   # if docker made it first, as root
install -d -m 0755 "$STATUS"
ok "$BACKUPS, owned by the containers' user"

tmp="$(mktemp /etc/cron.d/.poolhound.XXXXXX)"
trap 'rm -f "$tmp"' EXIT
render > "$tmp"
chmod 0644 "$tmp"
mv -f "$tmp" "$CRON"
ok "$CRON: $(grep -c '^[0-9*].*collect\.sh' "$CRON") collector(s) scheduled"
install -m 0644 "$SRC/deploy/poolhound-logrotate" "$ROTATE"
ok "$ROTATE"

cat <<EOF

  Each run's output goes to /var/log/poolhound-cron.log, and its outcome to
  $STATUS. To run one now, rather than wait:
    sudo $SRC/deploy/collect.sh render
EOF
