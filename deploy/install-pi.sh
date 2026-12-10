#!/usr/bin/env bash
# Install, or update, the poolhound agent: run this ON the Raspberry Pi.
#
#   git clone https://github.com/jchirayath/poolhound && cd poolhound
#   sudo ./deploy/install-pi.sh
#
# It asks for the server's address and the agent token (the server's
# install.sh says where to read it), checks that AqualinkD answers, creates
# the poolhound user and /etc/poolhound, and installs and starts the agent
# with deploy/update-pi.sh. Run it again after `git pull` to update; it keeps
# your settings.
#
#   sudo ./deploy/install-pi.sh --reconfigure   # ask again
#
# Unattended: POOLHOUND_SERVER, POOLHOUND_TOKEN_FILE (a file holding the
# token), and optionally POOLHOUND_AQUALINK and POOLHOUND_TZ, passed through
# sudo with `sudo env VAR=value ./deploy/install-pi.sh` (`sudo -E` is refused
# by newer sudo implementations).
#
# Needs: Raspberry Pi OS (or Debian) with Python 3.11 or newer -- bookworm or
# later -- and AqualinkD already running on this Pi, wired to the panel.
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd -P)"
ETC=/etc/poolhound
ENVF="$ETC/agent.env"
TOKF="$ETC/agent.token"
RECONFIGURE=0
[[ "${1:-}" == "--reconfigure" ]] && RECONFIGURE=1
[[ -z "${1:-}" || "$RECONFIGURE" == 1 ]] || { echo "usage: sudo $0 [--reconfigure]" >&2; exit 2; }

c()   { printf '\n\033[1;36m==>\033[0m %s\n' "$*"; }
ok()  { printf '  \033[1;32m✓\033[0m %s\n' "$*"; }
warn(){ printf '  \033[1;33m!\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }
envget() { if [[ -f "$ENVF" ]]; then sed -nE "s/^$1=(.*)\$/\1/p" "$ENVF" | tail -1; fi; }

c "Checking this Pi"
[[ "$(uname -s)" == Linux ]] || die "run this on the Raspberry Pi"
[[ "$(id -u)" -eq 0 ]] || die "run it with sudo"
min_py="$(sed -nE 's/^MIN_PYTHON = \(([0-9]+), ([0-9]+)\)$/\1.\2/p' "$SRC/poolhound/config.py")"
/usr/bin/python3 -c "import sys; sys.exit(sys.version_info[:2] < tuple(map(int, '$min_py'.split('.'))))" 2>/dev/null \
  || die "/usr/bin/python3 is older than $min_py; use Raspberry Pi OS bookworm or later"
ok "python $(/usr/bin/python3 -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
missing=()
for t in rsync curl sudo git; do command -v "$t" >/dev/null || missing+=("$t"); done
if (( ${#missing[@]} )); then
  DEBIAN_FRONTEND=noninteractive apt-get update -qq
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "${missing[@]}" >/dev/null 2>&1
  ok "installed ${missing[*]}"
fi

c "Settings"
if [[ -f "$ENVF" && -s "$TOKF" && "$RECONFIGURE" == 0 ]]; then
  ok "keeping $ENVF and $TOKF (run with --reconfigure to change them)"
else
  server="${POOLHOUND_SERVER:-}"
  if [[ -z "$server" ]]; then
    [[ -t 0 ]] || die "POOLHOUND_SERVER is not set and there is no terminal to ask on"
    was="$(envget POOLHOUND_SERVER)"
    read -r -p "  The server's address, e.g. https://pool.example.com${was:+ [$was]}: " server
    server="${server:-$was}"
  fi
  [[ "$server" == http*://* ]] || server="https://$server"
  server="${server%/}"
  [[ "$server" =~ ^https://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] \
    || die "'$server' is not an https address of a server"
  if curl -fsS -m 15 "$server/api/health" >/dev/null 2>&1; then
    ok "$server answers"
  else
    warn "$server did not answer /api/health; carrying on, but check the address"
  fi

  if [[ -n "${POOLHOUND_TOKEN_FILE:-}" ]]; then
    token="$(tr -d ' \r\n' < "$POOLHOUND_TOKEN_FILE")"
  elif [[ -s "$TOKF" && "$RECONFIGURE" == 0 ]]; then
    token="$(cat "$TOKF")"
  else
    [[ -t 0 ]] || die "POOLHOUND_TOKEN_FILE is not set and there is no terminal to ask on"
    echo "  The agent token: on the server, run   sudo cat <checkout>/deploy/agent.token"
    read -r -s -p "  Paste it here (it is not shown): " token; echo
    token="$(printf '%s' "$token" | tr -d ' \r\n')"
  fi
  [[ "$token" =~ ^[A-Za-z0-9_-]{32,}$ ]] \
    || die "that does not look like an agent token (32 or more letters, digits, - or _)"

  aqua="${POOLHOUND_AQUALINK:-$(envget POOLHOUND_AQUALINK)}"
  aqua="${aqua:-http://127.0.0.1:8000}"
  if curl -fsS -m 8 "$aqua/api/devices" >/dev/null 2>&1; then
    ok "AqualinkD answers at $aqua"
  else
    warn "AqualinkD did not answer at $aqua/api/devices. The agent will keep trying;"
    warn "  install and start AqualinkD (README, step 3), or set POOLHOUND_AQUALINK."
  fi

  tz="${POOLHOUND_TZ:-$(envget POOLHOUND_TZ)}"
  sys_tz="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
  if [[ -z "$tz" && -t 0 ]]; then
    read -r -p "  The pool's time zone [${sys_tz:-UTC}]: " tz
  fi
  tz="${tz:-${sys_tz:-UTC}}"
  [[ -f "/usr/share/zoneinfo/$tz" ]] || die "'$tz' is not a time zone name (like America/New_York)"
  # AqualinkD's own schedules run in the Pi's zone, so the two must agree.
  if [[ "$sys_tz" != "$tz" ]]; then
    timedatectl set-timezone "$tz" && ok "this Pi's clock zone set to $tz"
  fi

  id -u poolhound >/dev/null 2>&1 || useradd -r -s /usr/sbin/nologin poolhound
  install -d -m 0750 -o root -g poolhound "$ETC"
  umask 077
  printf '%s\n' "$token" > "$TOKF.new"
  chown poolhound:poolhound "$TOKF.new" && chmod 0600 "$TOKF.new" && mv -f "$TOKF.new" "$TOKF"
  cat > "$ENVF.new" <<EOF
# Written by deploy/install-pi.sh. Run it with --reconfigure to change these.
POOLHOUND_SERVER=$server
POOLHOUND_AQUALINK=$aqua
POOLHOUND_TZ=$tz
EOF
  chmod 0600 "$ENVF.new" && mv -f "$ENVF.new" "$ENVF"
  ok "$ENVF and $TOKF written (the token readable by the poolhound user only)"
fi

c "Installing the agent"
# git describe as root, in a checkout somebody else owns: allowed for this
# one directory, for these commands only.
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=safe.directory GIT_CONFIG_VALUE_0="$SRC"
PI_HOST=local "$SRC/deploy/update-pi.sh"

# WHICH AQUALINKD. The patched build in deploy/aqualinkd/ answers
# GET /api/programs with JSON; stock v3.1.0 answers 404. Stock still switches
# the circuits and runs its own schedules, so this is a warning and not a stop
# -- but it is said here, because otherwise the panel's programs are simply
# missing from the Control tab with nothing to say why, and stock's schedule
# save is open to any web page on the house network (deploy/aqualinkd/README).
aq_now="$(envget POOLHOUND_AQUALINK)"; aq_now="${aq_now:-http://127.0.0.1:8000}"
c "Checking which AqualinkD this is"
if curl -fsS -m 8 "$aq_now/api/programs" 2>/dev/null \
     | /usr/bin/python3 -c 'import json,sys; sys.exit(not isinstance(json.load(sys.stdin), dict))' 2>/dev/null; then
  ok "AqualinkD has poolhound's programs patch: the panel's own programs will show"
elif curl -fsS -m 8 "$aq_now/api/devices" >/dev/null 2>&1; then
  warn "this is a stock AqualinkD. Switching and AqualinkD's own schedules work;"
  warn "  the panel's own programs will not appear on the Control tab, and stock"
  warn "  v3.1.0's schedule save can be used by any web page open on this house"
  warn "  network to run a command as root on this Pi. deploy/aqualinkd/README.md"
  warn "  builds and installs the patched version, which closes both."
else
  warn "AqualinkD did not answer at $aq_now; the agent will keep trying"
fi

server_now="$(envget POOLHOUND_SERVER)"
cat <<EOF

  Done. The agent is running and pushing to $server_now.
  Within a minute or two the server's page shows the panel's state.

  To update later:  git pull && sudo ./deploy/install-pi.sh
  To see what it is doing:  journalctl -u poolhound-agent -f
EOF
