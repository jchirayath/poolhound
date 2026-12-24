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
# by newer sudo implementations). Water meters, optional and only through
# Home Assistant (docs/WATER-METERS.md): POOLHOUND_HA, POOLHOUND_HA_TOKEN_FILE,
# POOLHOUND_METER_UNIT, and any of POOLHOUND_METER_FILL, POOLHOUND_METER_DRAIN
# and POOLHOUND_VALVE_DRAIN; and POOLHOUND_VALVE_DRAIN_TIMER, the valve's run
# timer, only to let poolhound OPEN the drain.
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
  # THE METER LINES ARE KEPT. This block rewrites the file whole, and the
  # meters are asked for separately below; without this a --reconfigure of
  # the server address would silently stop the meters being read.
  if [[ -f "$ENVF" ]]; then
    grep -E '^POOLHOUND_(HA|METER_[A-Z_]+|VALVE_[A-Z_]+)=' "$ENVF" >> "$ENVF.new" || true
  fi
  chmod 0600 "$ENVF.new" && mv -f "$ENVF.new" "$ENVF"
  ok "$ENVF and $TOKF written (the token readable by the poolhound user only)"
fi

c "Water meters (optional)"
# Read through Home Assistant on this Pi or the house network, never from the
# meters directly: battery meters sleep and answer only their cloud.
HATOKF="$ETC/ha.token"
entity_ok() { [[ -z "$1" || "$1" =~ ^[a-z_]+\.[a-z0-9_]+(,[a-z_]+\.[a-z0-9_]+)?$ ]]; }
if [[ -n "$(envget POOLHOUND_HA)" && -s "$HATOKF" && "$RECONFIGURE" == 0 ]]; then
  ok "keeping the meter settings in $ENVF and $HATOKF"
elif [[ -z "${POOLHOUND_HA:-}" && ! -t 0 ]]; then
  ok "no meters (set POOLHOUND_HA and the meter entities to read some)"
else
  ha="${POOLHOUND_HA:-}"
  if [[ -z "$ha" ]]; then
    was="$(envget POOLHOUND_HA)"
    read -r -p "  Read water meters through Home Assistant? Its address, e.g. http://127.0.0.1:8123, or Enter for none${was:+ [$was]}: " ha
    ha="${ha:-$was}"
  fi
  if [[ -z "$ha" ]]; then
    ok "no meters"
  else
    ha="${ha%/}"
    [[ "$ha" =~ ^https?://[A-Za-z0-9.-]+(:[0-9]+)?$ ]] || die "'$ha' is not the address of Home Assistant"
    # THE AGENT'S OWN RULE, BEFORE THE TOKEN IS ASKED FOR. The regex above
    # lets plain http reach any host, and the check below sends the token, so
    # without this an address typed wrong would get the token in clear text
    # before the agent ever refused it. One owner: assistant.endpoint_problem.
    why="$(cd "$SRC" && /usr/bin/python3 -I -c 'import sys; sys.path.insert(0, sys.argv[2])
from poolhound.assistant import endpoint_problem
print(endpoint_problem(sys.argv[1]) or "")' "$ha" "$SRC" 2>&1)" \
      || die "could not check '$ha' against the agent's rule: $why"
    [[ -z "$why" ]] || die "$ha: $why"
    ask() {   # ask VAR "question": the variable's value, else the terminal, else what is set
      local v="${!1:-}" old; old="$(envget "$1")"
      if [[ -z "$v" && -t 0 ]]; then read -r -p "  $2${old:+ [$old]}: " v; fi
      v="${v:-$old}"
      entity_ok "$v" || die "$1: '$v' is not an entity id, or an entity id and its battery's"
      printf '%s' "$v"
    }
    echo "  Each answer is a Home Assistant entity id, optionally a comma and its battery's."
    echo "  On a RESTMO the run counter is the entity named ..._instant_flow_rate."
    fill="$(ask POOLHOUND_METER_FILL "The fill meter, or Enter for none")"
    drain="$(ask POOLHOUND_METER_DRAIN "The drain meter, or Enter for none")"
    valve="$(ask POOLHOUND_VALVE_DRAIN "The drain valve's switch, or Enter for none")"
    [[ -n "$fill$drain$valve" ]] || die "Home Assistant is set and no meter or valve is"
    # OPENING THE DRAIN IS OPT-IN, and only with the valve's own run timer:
    # the agent sets it and reads it back before it opens anything, so the
    # valve shuts itself on time whatever else fails (poolhound/havalve.py).
    timer=""
    if [[ -n "$valve" ]]; then
      timer="${POOLHOUND_VALVE_DRAIN_TIMER:-}"
      oldt="$(envget POOLHOUND_VALVE_DRAIN_TIMER)"
      if [[ -z "$timer" && -t 0 ]]; then
        read -r -p "  To open the drain from poolhound: the valve's run timer (a number entity, e.g. number.x_watering_duration), or Enter to only watch it${oldt:+ [$oldt]}: " timer
      fi
      timer="${timer:-$oldt}"
      [[ -z "$timer" || "$timer" =~ ^number\.[a-z0-9_]+$ ]] || die "POOLHOUND_VALVE_DRAIN_TIMER: '$timer' is not a number entity"
      [[ -z "$timer" || "${valve%%,*}" == switch.* ]] || die "the drain valve must be a switch entity for poolhound to open it"
    fi
    unit="${POOLHOUND_METER_UNIT:-$(envget POOLHOUND_METER_UNIT)}"
    if [[ -z "$unit" && -t 0 ]]; then
      read -r -p "  The unit the meters count in, L or gal (a RESTMO counts litres, whatever Home Assistant's label says) [L]: " unit
    fi
    unit="${unit:-L}"
    [[ "$unit" == L || "$unit" == gal ]] || die "the unit is L or gal, not '$unit'"
    if [[ -n "${POOLHOUND_HA_TOKEN_FILE:-}" ]]; then
      hatok="$(tr -d ' \r\n' < "$POOLHOUND_HA_TOKEN_FILE")"
    elif [[ -s "$HATOKF" && "$RECONFIGURE" == 0 ]]; then
      hatok="$(cat "$HATOKF")"
    else
      [[ -t 0 ]] || die "POOLHOUND_HA_TOKEN_FILE is not set and there is no terminal to ask on"
      echo "  A long-lived token from Home Assistant: make a user for poolhound that is NOT an"
      echo "  administrator, sign in as it, and create one under its profile, Security."
      if [[ -n "$timer" ]]; then
        echo "  It can switch devices. poolhound uses it to read, and to open and close the drain valve."
      else
        echo "  It can still switch devices, the drain valve included; poolhound only reads with it."
      fi
      read -r -s -p "  Paste it here (it is not shown): " hatok; echo
      hatok="$(printf '%s' "$hatok" | tr -d ' \r\n')"
    fi
    [[ "$hatok" =~ ^[A-Za-z0-9._-]{32,}$ ]] || die "that does not look like a Home Assistant token"
    # The header goes in on stdin (-K -), not on the command line, where every
    # user on this Pi could read the token out of the process list.
    code="$(printf 'header = "Authorization: Bearer %s"\n' "$hatok" \
            | curl -s -o /dev/null -w '%{http_code}' -m 8 -K - "$ha/api/" || true)"
    if [[ "$code" == 200 ]]; then ok "Home Assistant answers at $ha and accepts the token"
    else warn "Home Assistant at $ha answered '$code' to the token; the agent will keep trying"; fi
    umask 077
    printf '%s\n' "$hatok" > "$HATOKF.new"
    chown poolhound:poolhound "$HATOKF.new" && chmod 0600 "$HATOKF.new" && mv -f "$HATOKF.new" "$HATOKF"
    grep -vE '^POOLHOUND_(HA|METER_[A-Z_]+|VALVE_[A-Z_]+)=' "$ENVF" > "$ENVF.new" || true
    {
      printf 'POOLHOUND_HA=%s\n' "$ha"
      printf 'POOLHOUND_METER_UNIT=%s\n' "$unit"
      [[ -n "$fill" ]] && printf 'POOLHOUND_METER_FILL=%s\n' "$fill"
      [[ -n "$drain" ]] && printf 'POOLHOUND_METER_DRAIN=%s\n' "$drain"
      [[ -n "$valve" ]] && printf 'POOLHOUND_VALVE_DRAIN=%s\n' "$valve"
      [[ -n "$timer" ]] && printf 'POOLHOUND_VALVE_DRAIN_TIMER=%s\n' "$timer"
      true
    } >> "$ENVF.new"
    chmod 0600 "$ENVF.new" && mv -f "$ENVF.new" "$ENVF"
    ok "meters written to $ENVF, the token to $HATOKF (the poolhound user only)"
  fi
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
