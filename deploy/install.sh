#!/usr/bin/env bash
# Install, or update, poolhound's server: run this ON the server.
#
#   git clone https://github.com/jchirayath/poolhound && cd poolhound
#   sudo ./deploy/install.sh
#
# It asks four things -- the web address, an email for the certificate, the
# pool's time zone and a password -- and does the rest: writes deploy/.env,
# the sign-in file and the agent token, starts the stack, schedules the
# collectors, waits for the site to answer, and tells you what to run on the
# Pi. Run it again after `git pull` to update; it keeps your settings.
#
#   sudo ./deploy/install.sh --reconfigure   # ask the questions again
#   sudo ./deploy/install.sh --add-user NAME # another person who may sign in,
#                                            # or a new password for one
#
# Unattended: set POOLHOUND_HOST, POOLHOUND_EMAIL, POOLHOUND_TZ and
# POOLHOUND_PASSWORD (or leave the password unset to have one generated) in
# the environment, and it asks nothing.
#
# Needs: Linux, Docker Engine with the compose plugin (it offers to install
# Docker if it is missing), ports 80 and 443 open to the internet, and the web
# address's DNS pointing at this machine. No cloud account.
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd -P)"
D="$SRC/deploy"
ENVF="$D/.env"
USERS="$D/caddy/users.caddy"
TOKEN="$D/agent.token"
COMPOSE=(docker compose -f "$D/compose.yml" --env-file "$ENVF")
CADDY_IMAGE="$(sed -nE 's/^ *image: (caddy:2@sha256:[0-9a-f]+).*/\1/p' "$D/compose.yml" | head -1)"
RECONFIGURE=0
ADD_USER=""
case "${1:-}" in
  "") ;;
  --reconfigure) RECONFIGURE=1 ;;
  --add-user) ADD_USER="${2:-}"
              [[ "$ADD_USER" =~ ^[A-Za-z0-9._-]{1,40}$ ]] \
                || { echo "usage: sudo $0 --add-user NAME   (letters, digits, . _ -)" >&2; exit 2; } ;;
  *) echo "usage: sudo $0 [--reconfigure | --add-user NAME]" >&2; exit 2 ;;
esac

c()   { printf '\n\033[1;36m==>\033[0m %s\n' "$*"; }
ok()  { printf '  \033[1;32m✓\033[0m %s\n' "$*"; }
warn(){ printf '  \033[1;33m!\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }
ask() {   # ask VAR "question" [default] -- the environment answers first
  local var="$1" q="$2" def="${3:-}" ans
  if [[ -n "${!var:-}" ]]; then return; fi
  [[ -t 0 ]] || die "$var is not set and there is no terminal to ask on"
  if [[ -n "$def" ]]; then read -r -p "  $q [$def]: " ans; else read -r -p "  $q: " ans; fi
  printf -v "$var" '%s' "${ans:-$def}"
}
# A setting already in deploy/.env, or nothing. Always succeeds: an absent
# file on the first run is not an error.
envget() { if [[ -f "$ENVF" ]]; then sed -nE "s/^$1=\"?([^\"]*)\"?\$/\1/p" "$ENVF" | tail -1; fi; }
# N random bytes as hex. od reads exactly N, so nothing downstream closes the
# pipe early -- which, under pipefail, would end the script.
rand()   { od -An -tx1 -N"$1" /dev/urandom | tr -d ' \n'; }
# set_user NAME: ask for (or generate) NAME's password, hash it with Caddy and
# put the line in users.caddy, replacing any line NAME already had. Sets
# PASSWORD and GENERATED for the summary.
set_user() {
  local user="$1" again hash
  GENERATED=0
  PASSWORD="${POOLHOUND_PASSWORD:-}"
  if [[ -z "$PASSWORD" && -t 0 ]]; then
    read -r -s -p "  Choose a password for '$user' (Enter to generate one): " PASSWORD; echo
    if [[ -n "$PASSWORD" ]]; then
      read -r -s -p "  Again: " again; echo
      [[ "$again" == "$PASSWORD" ]] || die "the two passwords differ"
      (( ${#PASSWORD} >= 10 )) || die "use at least 10 characters"
    fi
  fi
  if [[ -z "$PASSWORD" ]]; then PASSWORD="$(rand 10)"; GENERATED=1; fi
  # Over stdin, so the password is never in a process list.
  hash="$(printf '%s\n%s\n' "$PASSWORD" "$PASSWORD" \
          | docker run -i --rm "$CADDY_IMAGE" caddy hash-password 2>/dev/null | tail -1)"
  [[ "$hash" == \$2* ]] || die "could not hash the password with Caddy"
  umask 077
  { [[ -f "$USERS" ]] && awk -v u="$user" '$1 != u' "$USERS"
    printf '%s %s\n' "$user" "$hash"; } > "$USERS.new"
  chmod 0644 "$USERS.new"   # Caddy reads it; bcrypt hashes, not passwords
  mv -f "$USERS.new" "$USERS"
}
show_password() {
  if [[ "${GENERATED:-0}" == 1 ]]; then
    printf '    user: %s\n    password: %s   (shown once; write it down)\n' "$1" "$PASSWORD"
  fi
}

if [[ -n "$ADD_USER" ]]; then
  [[ "$(id -u)" -eq 0 ]] || die "run it with sudo"
  [[ -f "$ENVF" ]] || die "install first: sudo $0"
  set_user "$ADD_USER"
  "${COMPOSE[@]}" restart caddy >/dev/null
  ok "'$ADD_USER' may sign in now"
  show_password "$ADD_USER"
  echo "  Everyone who signs in is an admin unless [access] in the Settings config says otherwise."
  exit 0
fi

# ------------------------------------------------------------------ preflight
c "Checking this machine"
[[ "$(uname -s)" == Linux ]] || die "run this on the server (Linux)"
[[ "$(id -u)" -eq 0 ]] || die "run it with sudo"
[[ "$SRC" =~ ^/[A-Za-z0-9._/-]+$ ]] || die "the checkout's path ($SRC) has unusual characters; clone it somewhere plainer"
if ! command -v docker >/dev/null || ! docker compose version >/dev/null 2>&1; then
  warn "Docker Engine with the compose plugin is not installed"
  if [[ -t 0 ]]; then
    read -r -p "  Install it now with Docker's own script (get.docker.com)? [y/N] " yn
    [[ "$yn" =~ ^[Yy] ]] || die "install Docker (https://docs.docker.com/engine/install/) and run this again"
    curl -fsSL https://get.docker.com | sh
  else
    die "install Docker (https://docs.docker.com/engine/install/) and run this again"
  fi
fi
docker info >/dev/null 2>&1 || die "Docker is installed but not running: systemctl start docker"
ok "Docker $(docker version --format '{{.Server.Version}}'), compose $(docker compose version --short)"
# The project is named for the directory compose.yml is in, as `docker compose
# -f deploy/compose.yml` names it: "deploy".
ours="$(docker ps -q --filter label=com.docker.compose.project=deploy \
                    --filter label=com.docker.compose.service=caddy)"
for port in 80 443; do
  if ss -ltnH "sport = :$port" 2>/dev/null | grep -q . && [[ -z "$ours" ]]; then
    die "something else is listening on port $port; poolhound's Caddy needs 80 and 443"
  fi
done
ok "ports 80 and 443 are free (or already poolhound's)"

# ------------------------------------------------------------------ settings
c "Settings"
HAVE_ENV=0
[[ -f "$ENVF" ]] && HAVE_ENV=1
if (( HAVE_ENV && ! RECONFIGURE )); then
  ok "keeping deploy/.env (run with --reconfigure to change it)"
  POOLHOUND_HOST="$(envget PUBLIC_HOSTS)"
  POOLHOUND_TZ="$(envget TZ)"
else
  echo "  Four questions. Each has an example or a default in brackets."
  ask POOLHOUND_HOST "Web address for poolhound, e.g. pool.example.com" "$(envget PUBLIC_HOSTS)"
  POOLHOUND_HOST="$(printf '%s' "$POOLHOUND_HOST" | sed -E 's#^https?://##; s#/.*$##; s/ //g')"
  [[ "$POOLHOUND_HOST" =~ ^[A-Za-z0-9.-]+\.[A-Za-z]{2,}(,[A-Za-z0-9.-]+\.[A-Za-z]{2,})*$ ]] \
    || die "'$POOLHOUND_HOST' is not a host name (for several, separate them with commas)"
  ask POOLHOUND_EMAIL "Email for Let's Encrypt's certificate notices" "$(envget ACME_EMAIL)"
  [[ "$POOLHOUND_EMAIL" =~ ^[^@[:space:]]+@[^@[:space:]]+\.[A-Za-z]{2,}$ ]] \
    || die "'$POOLHOUND_EMAIL' is not an email address"
  host_tz="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
  was_tz="$(envget TZ)"
  ask POOLHOUND_TZ "The pool's time zone" "${was_tz:-${host_tz:-UTC}}"
  [[ -f "/usr/share/zoneinfo/$POOLHOUND_TZ" ]] \
    || die "'$POOLHOUND_TZ' is not a time zone name (like America/New_York or Europe/London)"
  secret="$(envget POOLHOUND_PROXY_SECRET)"
  [[ -n "$secret" ]] || secret="$(rand 32)"
  offbox="$(envget POOLHOUND_BACKUP_OFFBOX)"
  umask 077
  cat > "$ENVF.new" <<EOF
# Written by deploy/install.sh. Run it with --reconfigure to change these.
PUBLIC_HOSTS="$POOLHOUND_HOST"
ACME_EMAIL="$POOLHOUND_EMAIL"
TZ="$POOLHOUND_TZ"
AUTH_MODE=password
POOLHOUND_PROXY_SECRET="$secret"
# A directory on ANOTHER machine or disk for a second copy of each backup
# (an SMB or NFS mount, for example). Empty: backups stay on this machine.
POOLHOUND_BACKUP_OFFBOX="$offbox"
EOF
  mv -f "$ENVF.new" "$ENVF"
  ok "deploy/.env written (readable by root only)"
fi
PRIMARY="${POOLHOUND_HOST%%,*}"

# ------------------------------------------------------------------ sign-in
if [[ ! -s "$USERS" || "$RECONFIGURE" == 1 ]]; then
  c "Who signs in"
  user="${POOLHOUND_USER:-owner}"
  set_user "$user"
  ok "sign-in: user '$user' (more people: sudo $0 --add-user NAME)"
fi

# ------------------------------------------------------------------ the Pi's token
NEW_TOKEN=0
if [[ ! -s "$TOKEN" ]]; then
  umask 077
  rand 32 > "$TOKEN"
  NEW_TOKEN=1
  ok "a new agent token for the Pi, in deploy/agent.token"
fi
chown 1010:1010 "$TOKEN" && chmod 0600 "$TOKEN"

# ------------------------------------------------------------------ DNS
c "Checking DNS"
for h in ${POOLHOUND_HOST//,/ }; do
  if getent ahosts "$h" >/dev/null 2>&1; then
    ok "$h resolves ($(getent ahosts "$h" | awk 'NR==1{print $1}'))"
  else
    warn "$h does not resolve yet: point its DNS A record at this machine, or Caddy cannot get a certificate"
  fi
done

# ------------------------------------------------------------------ start
c "Building and starting the stack"
export REVISION
REVISION="$(git -c safe.directory="$SRC" -C "$SRC" describe --always --dirty --tags 2>/dev/null || echo unknown)"
install -d -m 0755 /var/lib/poolhound
install -d -o 1010 -g 1010 -m 0750 /var/lib/poolhound/backups
"${COMPOSE[@]}" build --pull poolhound
"${COMPOSE[@]}" up -d --remove-orphans
# A compose secret is a bind mount of the FILE, so a token written since the
# container started is a new inode it cannot see until it is recreated.
(( NEW_TOKEN )) && "${COMPOSE[@]}" up -d --force-recreate poolhound >/dev/null
ok "running ($REVISION)"

c "Scheduling the collectors"
"$D/install-cron.sh"

# ------------------------------------------------------------------ verify
c "Waiting for https://$PRIMARY/ (the certificate can take a minute)"
code=000
for _ in $(seq 1 36); do
  code="$(curl -s -o /dev/null -m 10 -w '%{http_code}' "https://$PRIMARY/api/health" || true)"
  [[ "$code" == 200 ]] && break
  sleep 5
done
if [[ "$code" == 200 ]]; then
  ok "https://$PRIMARY/ is answering"
else
  warn "https://$PRIMARY/ is not answering yet (last status: $code)"
  warn "  check DNS and that ports 80 and 443 reach this machine, then:"
  warn "  sudo docker compose -f $D/compose.yml logs caddy --tail 30"
fi

cat <<EOF

  Done. Open https://$PRIMARY/ and sign in.
EOF
[[ -n "${user:-}" ]] && show_password "$user"
cat <<EOF

  Next, the Raspberry Pi at the pool. On the Pi:
    git clone https://github.com/jchirayath/poolhound && cd poolhound
    sudo ./deploy/install-pi.sh
  It asks for this server's address (https://$PRIMARY) and the agent token,
  which you can display here with:
    sudo cat $TOKEN

  To update later: git pull && sudo ./deploy/install.sh
EOF
