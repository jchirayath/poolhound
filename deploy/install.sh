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
#   sudo ./deploy/install.sh --add-user NAME --role operate
#                                            # ...and what they may do:
#                                            # view, operate or admin
#   sudo ./deploy/install.sh --set-role NAME operate   # change it later
#   sudo ./deploy/install.sh --roles         # who may do what
#   sudo ./deploy/install.sh --check         # is it working? read-only
#   sudo ./deploy/install.sh --restore FILE  # put a backup tarball back
#   sudo ./deploy/install.sh --add-backup-key 'ssh-ed25519 AAAA... name'
#                                            # let another machine pull the
#                                            # backups, and nothing else
#
# Unattended: set POOLHOUND_HOST, POOLHOUND_EMAIL, POOLHOUND_TZ and
# POOLHOUND_PASSWORD (or leave the password unset to have one generated) in
# the environment, and it asks nothing. Pass them THROUGH sudo with env --
#   sudo env POOLHOUND_HOST=pool.example.com POOLHOUND_EMAIL=me@example.com \
#            POOLHOUND_TZ=Europe/London ./deploy/install.sh
# -- because `sudo -E` is refused outright by newer sudo implementations.
#
# Needs: Linux, Docker Engine with the compose plugin (it offers to install
# Docker if it is missing), ports 80 and 443 open to the internet, and the web
# address's DNS pointing at this machine. No cloud account.
#
# No open ports? (CGNAT, an ISP that blocks 80/443.) Create a Cloudflare
# Tunnel and paste its token when asked, or name a root-only file holding it
# in POOLHOUND_TUNNEL_TOKEN_FILE (POOLHOUND_TUNNEL_TOKEN works too, but through
# `sudo env` it is on a command line `ps` shows); then nothing here listens on
# the internet and DNS is Cloudflare's job.
# POOLHOUND_TUNNEL_TOKEN=off with --reconfigure goes back to ports 80/443.
# DEPLOY.md, "No open ports?", has the dashboard steps.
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
ROLE=""
SET_ROLE=""
LIST_ROLES=0
CHECK=0
RESTORE=""
BACKUP_KEY=""
USAGE="usage: sudo $0 [--reconfigure | --add-user NAME [--role view|operate|admin] | --set-role NAME view|operate|admin|remove | --roles | --check | --restore FILE | --add-backup-key 'PUBLIC KEY']"
case "${1:-}" in
  "") ;;
  --reconfigure) RECONFIGURE=1 ;;
  --add-user) ADD_USER="${2:-}"
              [[ "$ADD_USER" =~ ^[A-Za-z0-9._-]{1,40}$ ]] \
                || { echo "usage: sudo $0 --add-user NAME   (letters, digits, . _ -)" >&2; exit 2; }
              if [[ "${3:-}" == "--role" ]]; then ROLE="${4:-}"
              elif [[ -n "${3:-}" ]]; then echo "$USAGE" >&2; exit 2; fi ;;
  --set-role) SET_ROLE="${2:-}"; ROLE="${3:-}"
              [[ "$SET_ROLE" =~ ^[A-Za-z0-9._@+-]{1,254}$ ]] || { echo "$USAGE" >&2; exit 2; }
              [[ "$ROLE" =~ ^(view|operate|admin|remove)$ ]] || { echo "$USAGE" >&2; exit 2; } ;;
  --roles) LIST_ROLES=1 ;;
  --check) CHECK=1 ;;
  --restore) RESTORE="${2:-}"; [[ -n "$RESTORE" ]] || { echo "$USAGE" >&2; exit 2; } ;;
  --add-backup-key) BACKUP_KEY="${2:-}"; [[ -n "$BACKUP_KEY" ]] || { echo "$USAGE" >&2; exit 2; } ;;
  *) echo "$USAGE" >&2; exit 2 ;;
esac
[[ -z "$ROLE" || "$ROLE" =~ ^(view|operate|admin|remove)$ ]] \
  || { echo "the role is view, operate or admin" >&2; exit 2; }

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

# ------------------------------------------------------------------ no open ports
# CLOUDFLARE TUNNEL MODE (DEPLOY.md, "No open ports?"; compose.tunnel.yml):
# cloudflared dials out to Cloudflare, Caddy publishes nothing and serves the
# site over http to cloudflared alone. On whenever deploy/.env holds a
# TUNNEL_TOKEN. The token is a credential: it goes from the environment or a
# silent prompt into .env and nowhere else -- never printed, never logged, never
# on a command line (cloudflared reads it from its own environment).
TUNNEL_RE='^[A-Za-z0-9+/=_-]{32,}$'
tunnel_on() { [[ -r "$ENVF" ]] && grep -qE '^TUNNEL_TOKEN="?[A-Za-z0-9+/=_-]' "$ENVF"; }
use_compose() {   # COMPOSE as deploy/.env says: with the overlay in tunnel mode
  COMPOSE=(docker compose -f "$D/compose.yml" --env-file "$ENVF")
  if tunnel_on; then COMPOSE+=(-f "$D/compose.tunnel.yml"); fi
  return 0
}
use_compose
# Will THIS run use a tunnel? Before .env is (re)written, for the port check.
tunnel_planned() {
  [[ "${POOLHOUND_TUNNEL_TOKEN:-}" == off ]] && return 1
  if [[ -f "$ENVF" ]] && (( ! RECONFIGURE )); then tunnel_on; return; fi
  [[ -n "${POOLHOUND_TUNNEL_TOKEN:-}${POOLHOUND_TUNNEL_TOKEN_FILE:-}" ]] || tunnel_on
}
# pick_tunnel: TUNNEL_TOKEN_NEW = the token to use, or empty for ports 80/443.
# The environment answers first -- POOLHOUND_TUNNEL_TOKEN_FILE, a file holding
# it, which keeps the token off `sudo env ...`'s command line where `ps` shows
# it for the whole install; or POOLHOUND_TUNNEL_TOKEN itself; "off" turns a
# tunnel off -- then a terminal, silently, like a password, and otherwise
# whatever .env already had. A pasted `cloudflared ... install <token>` line is
# accepted: the token is its last word.
pick_tunnel() {
  local was t=""
  was="$(envget TUNNEL_TOKEN)"
  if [[ -n "${POOLHOUND_TUNNEL_TOKEN_FILE:-}" ]]; then
    [[ -f "$POOLHOUND_TUNNEL_TOKEN_FILE" && -r "$POOLHOUND_TUNNEL_TOKEN_FILE" ]] \
      || die "POOLHOUND_TUNNEL_TOKEN_FILE names no readable file"
    t="$(head -c 4096 -- "$POOLHOUND_TUNNEL_TOKEN_FILE")"
  else
    t="${POOLHOUND_TUNNEL_TOKEN:-}"
  fi
  if [[ -z "$t" && -t 0 ]]; then
    if [[ -n "$was" ]]; then
      read -r -s -p "  Cloudflare Tunnel token (Enter keeps the current one; off = use ports 80/443): " t; echo
    else
      read -r -s -p "  No open ports? Paste a Cloudflare Tunnel token (Enter = use ports 80/443): " t; echo
    fi
  fi
  t="$(printf '%s' "$t" | tr -d '\r' | sed -E 's/[[:space:]]+$//; s/.*[[:space:]]//')"
  [[ -z "$t" ]] && t="$was"
  [[ "$t" == off ]] && t=""
  [[ -z "$t" || "$t" =~ $TUNNEL_RE ]] \
    || die "that is not a Cloudflare Tunnel token: one long run of letters and digits, the last word of the install command the dashboard shows"
  TUNNEL_TOKEN_NEW="$t"
}
# The HTTP status for URL, asked from INSIDE Caddy's container: in tunnel mode
# nothing is published, so there is no port on this machine to ask. HOST is
# sent as the Host header, so the vhost answers as it would for a visitor.
# Only the first status line's code comes back. Cf-Visitor says "https", as
# Cloudflare would for a visitor on https: edge-tunnel.caddyfile believes it
# from loopback (this docker exec) and the tunnel network only, and sends
# anything else to https before the sign-in.
inside_code() {   # inside_code HOST URL
  { "${COMPOSE[@]}" exec -T caddy wget -S -q -O /dev/null -T 10 --header "Host: $1" \
      --header 'Cf-Visitor: {"scheme":"https"}' "$2" 2>&1 || true; } \
    | awk '/^ *HTTP\/[0-9.]+ [0-9]+/ && !f {c=$2; f=1} END{print (f ? c : "000")}'
}
# Has cloudflared a live connection to Cloudflare? Its /ready answers 200 only
# while it holds one; reached from Caddy, the one other thing on its network.
tunnel_ready() { [[ "$(inside_code cloudflared http://cloudflared:20241/ready)" == 200 ]]; }
# compose.tunnel.yml drops Caddy's ports with `!reset`, which Compose 2.24
# added. Whether an older one errors or quietly keeps 80 and 443 published is
# not something to leave to chance in the mode whose point is no open ports.
need_compose_reset() {
  local v
  v="$(docker compose version --short 2>/dev/null | sed 's/^v//')"
  [[ -n "$v" && "$(printf '%s\n' 2.24.0 "$v" | sort -V | head -1)" == 2.24.0 ]] \
    || die "tunnel mode needs Docker Compose 2.24 or later (this is ${v:-unknown})"
}
tunnel_preflight() {
  need_compose_reset
  ok "no open ports needed: tunnel mode (cloudflared dials out to Cloudflare)"
}
# The tunnel's answers, for the settings block: TUNNEL_TOKEN_NEW and
# tunnel_sites, which is each name as `http://name` -- the scheme is what keeps
# Caddy from asking Let's Encrypt for a certificate no challenge could reach --
# joined by ", ", because Caddy refuses a bare comma inside a site address.
tunnel_settings() {
  pick_tunnel
  tunnel_sites=""
  tunnel_subnet="$(envget TUNNEL_SUBNET)"   # kept across --reconfigure if set by hand
  [[ -z "$tunnel_subnet" || "$tunnel_subnet" =~ ^[0-9]{1,3}(\.[0-9]{1,3}){3}/(2[4-9]|3[0-2])$ ]] \
    || die "TUNNEL_SUBNET in deploy/.env must be a small IPv4 range, like 172.31.253.0/28"
  [[ -n "$TUNNEL_TOKEN_NEW" ]] || return 0
  need_compose_reset
  tunnel_sites="http://${POOLHOUND_HOST//,/, http://}"
  # No certificate is requested in this mode, so the email question is not
  # asked; Caddy's global options still name a contact, so one is kept.
  [[ -n "${POOLHOUND_EMAIL:-}" ]] || POOLHOUND_EMAIL="$(envget ACME_EMAIL)"
  : "${POOLHOUND_EMAIL:=nobody@example.invalid}"
  ok "tunnel mode: nothing published here; cloudflared carries $POOLHOUND_HOST (token not shown)"
}
# What the dashboard has to say, said once, where both waits can use it.
tunnel_hint() { printf "in the Cloudflare dashboard, the tunnel's public hostname %s must point at http://caddy:80" "$1"; }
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

# grant NAME ROLE: write the role into [access] in the deployment's config,
# inside the running container (poolhound.grant explains the rules). The first
# person in users.caddy -- whoever the first install set up -- is passed as the
# admin to keep, because the first grant turns the policy on.
grant() {
  local owner
  owner="$(awk 'NR==1{print $1}' "$USERS" 2>/dev/null || true)"
  "${COMPOSE[@]}" exec -T -w /app -e PYTHONPATH=/app poolhound \
    python -m poolhound.grant "$1" "$2" ${owner:+--ensure-admin "$owner"} \
    || die "the role was not saved (above says why)"
}

bad(){ printf '  \033[1;31m✗\033[0m %s\n' "$*"; FAILS=$((FAILS + 1)); }
insecure_for() { [[ "$1" == *.localhost ]] && printf '%s' -k; }

# ------------------------------------------------------------------ the off-site pull
# THE BACKUPS ARE ON THIS MACHINE, and a copy that dies with the machine is
# not a backup of it. --add-backup-key lets another machine fetch them over
# ssh with deploy/pull-backup.sh, and do NOTHING else: a system user,
# poolhound-backup, whose every key is pinned to deploy/backup-serve.sh by a
# forced command with `restrict`, which can list the tarballs, stream one,
# and stamp OFFSITE_STAMP once the far side has verified its copy. That stamp
# is the only way this machine can see a pull happen, and --check reads it.
BACKUP_USER=poolhound-backup
BACKUP_SERVE=/usr/local/libexec/poolhound-backup-serve
BACKUP_HOME=/var/lib/poolhound/backup-home
OFFSITE_STAMP=/var/lib/poolhound/status/offsite-pull
OFFSITE_STALE_H=72

install_backup_serve() {
  install -d -m 0755 /usr/local/libexec
  install -o root -g root -m 0755 "$D/backup-serve.sh" "$BACKUP_SERVE"
}

file_mtime() { stat -c %Y -- "$1" 2>/dev/null || stat -f %m -- "$1"; }

# The name of the last tarball an off-site puller acknowledged, or nothing.
# The stamp's CONTENTS are the backup user's to write, so only a name of the
# exact shape bin/backup writes is believed; its age is the file's mtime,
# which that user can set to now and to nothing else.
offsite_last() {
  local name
  [[ -f "$OFFSITE_STAMP" && ! -L "$OFFSITE_STAMP" ]] || return 1
  name="$(head -c 200 -- "$OFFSITE_STAMP" | head -1 | cut -f2 | tr -d '\r\n')"
  [[ "$name" =~ ^poolhound-[0-9]{8}-[0-9]{6}\.tgz$ ]] || return 1
  printf '%s\n' "$name"
}

# Is there a copy anywhere but here? POOLHOUND_BACKUP_OFFBOX, or a pull.
offsite_seen() { [[ -n "$(envget POOLHOUND_BACKUP_OFFBOX)" ]] || offsite_last >/dev/null; }

offsite_check() {   # one graded line for --check; never a failure, only a warning
  local off name age
  off="$(envget POOLHOUND_BACKUP_OFFBOX)"
  if [[ -n "$off" ]]; then ok "backups are also copied to $off"; return 0; fi
  if name="$(offsite_last)"; then
    age=$(( ($(date +%s) - $(file_mtime "$OFFSITE_STAMP")) / 3600 ))
    if (( age > OFFSITE_STALE_H )); then
      warn "the last off-site pull was ${age}h ago ($name): is the pulling machine's schedule running?"
    else ok "copied off this machine ${age}h ago ($name)"; fi
    return 0
  fi
  warn "every backup is on this machine only: copy them elsewhere (DEPLOY.md, Backups)"
}

add_backup_key() {
  local key="$1" type blob comment grp tmp ak host
  key="$(printf '%s' "$key" | tr -s ' \t' ' ' | sed -E 's/^ //; s/ $//')"
  # The whole line is matched, comment included, because it is written into
  # authorized_keys after an option list: a quote or a comma in it is the
  # difference between a key and a key with options of its own.
  [[ "$key" =~ ^(ssh-ed25519|ecdsa-sha2-nistp256|ecdsa-sha2-nistp384|ecdsa-sha2-nistp521|ssh-rsa|sk-ssh-ed25519@openssh\.com|sk-ecdsa-sha2-nistp256@openssh\.com)\ ([A-Za-z0-9+/]+={0,3})(\ ([A-Za-z0-9@._+:-]{1,100}))?$ ]] \
    || die "that is not one public key line (type, key, and an optional plain comment):
  on the pulling machine:  ssh-keygen -t ed25519 -N '' -f ~/.ssh/poolhound-backup
  then pass the contents of ~/.ssh/poolhound-backup.pub, quoted"
  type="${BASH_REMATCH[1]}"; blob="${BASH_REMATCH[2]}"; comment="${BASH_REMATCH[4]:-}"
  if command -v ssh-keygen >/dev/null; then
    tmp="$(mktemp)"
    printf '%s %s\n' "$type" "$blob" > "$tmp"
    ssh-keygen -l -f "$tmp" >/dev/null 2>&1 || { rm -f "$tmp"; die "ssh-keygen cannot read that key"; }
    rm -f "$tmp"
  fi
  command -v sshd >/dev/null || [[ -x /usr/sbin/sshd ]] \
    || warn "no ssh server is installed here; the pulling machine needs one to reach (apt install openssh-server)"

  c "The off-site backup key"
  # The group that owns /var/lib/poolhound/backups is gid 1010, the
  # containers' own. It usually has no name on the host; give it one.
  grp="$(getent group 1010 | cut -d: -f1 || true)"
  if [[ -z "$grp" ]]; then
    groupadd -g 1010 poolhound && grp=poolhound
    ok "group 1010 is now 'poolhound' (it owns the backup directory)"
  elif [[ "$grp" != poolhound ]]; then
    warn "gid 1010 is '$grp' here; $BACKUP_USER joins it to read the backups, and can run nothing else"
  fi
  if ! id -u "$BACKUP_USER" >/dev/null 2>&1; then
    useradd --system --user-group --groups "$grp" --no-create-home \
            --home-dir "$BACKUP_HOME" --shell /bin/sh "$BACKUP_USER"
    ok "system user $BACKUP_USER"
  else
    usermod -a -G "$grp" "$BACKUP_USER"
  fi
  # '*' rather than useradd's '!': no password will ever match either, but
  # OpenSSH without PAM refuses even a key for an account marked LOCKED.
  usermod -p '*' "$BACKUP_USER"
  install_backup_serve
  # The home and its key file are ROOT's: the user cannot edit the file that
  # pins it to one command. sshd's StrictModes accepts a root-owned file.
  install -d -o root -g root -m 0755 "$BACKUP_HOME" "$BACKUP_HOME/.ssh"
  ak="$BACKUP_HOME/.ssh/authorized_keys"
  [[ -f "$ak" && ! -L "$ak" ]] || { rm -f -- "$ak"; install -o root -g root -m 0644 /dev/null "$ak"; }
  chown root:root "$ak"; chmod 0644 "$ak"
  if grep -qF " $blob" "$ak"; then ok "that key was already allowed"
  else
    printf 'command="%s",restrict %s %s%s\n' "$BACKUP_SERVE" "$type" "$blob" "${comment:+ $comment}" >> "$ak"
    ok "key added: it may list and fetch backups, and nothing else"
  fi
  # Created EMPTY when missing ("never pulled"), never touched otherwise: a
  # fresh mtime here would read as a pull that did not happen.
  install -d -m 0755 /var/lib/poolhound /var/lib/poolhound/status
  if [[ -L "$OFFSITE_STAMP" || ! -f "$OFFSITE_STAMP" ]]; then
    rm -f -- "$OFFSITE_STAMP"
    install -o root -g "$BACKUP_USER" -m 0660 /dev/null "$OFFSITE_STAMP"
  fi
  chown root:"$BACKUP_USER" "$OFFSITE_STAMP"; chmod 0660 "$OFFSITE_STAMP"
  if command -v sshd >/dev/null && sshd -T 2>/dev/null | grep -Eqi '^(allowusers|allowgroups) '; then
    warn "sshd has AllowUsers/AllowGroups set: add $BACKUP_USER there, or it will be refused"
  fi
  host="$(envget PUBLIC_HOSTS)"; host="${host%%,*}"
  cat <<EOF

  On the machine that keeps the copy (Linux or a Mac), from a checkout:
    POOLHOUND_PULL_FROM=$BACKUP_USER@${host:-this-server} \\
    POOLHOUND_PULL_KEY=~/.ssh/poolhound-backup ./deploy/pull-backup.sh
  and once that works, the same with --install-schedule for a daily pull.
  sudo $0 --check then reports when the last copy was taken.
EOF
}

# --check's "The site" in tunnel mode. There is no port here to probe and no
# certificate of ours to read -- Cloudflare's edge holds the visitor's TLS -- so
# Caddy is asked from inside the stack, which still proves the vhost and the
# sign-in; then the tunnel; then the public name, end to end, through Cloudflare.
tunnel_check() {
  local host="$1" code gate pub plain
  code="$(inside_code "$host" http://127.0.0.1/api/health)"
  if [[ "$code" == 200 ]]; then ok "Caddy and poolhound answer for $host (asked inside the stack)"
  else bad "Caddy answered $code for $host/api/health: ${COMPOSE[*]} logs caddy --tail 30"; fi
  gate="$(inside_code "$host" http://127.0.0.1/admin.html)"
  case "$gate" in
    401|302|303) ok "the private page asks who you are ($gate)" ;;
    200) bad "the private page is served to anybody: check AUTH_MODE and caddy/users.caddy" ;;
    *) bad "the private page answered $gate" ;;
  esac
  if ! tunnel_ready; then
    bad "cloudflared has no connection to Cloudflare: is the token right? ${COMPOSE[*]} logs cloudflared --tail 30"
    return 0
  fi
  ok "cloudflared is connected to Cloudflare"
  pub="$(curl -s -o /dev/null -m 15 -w '%{http_code}' "https://$host/api/health" || true)"
  if [[ "$pub" == 200 ]]; then ok "https://$host/ answers through Cloudflare"
  else bad "https://$host/api/health answered $pub through Cloudflare: $(tunnel_hint "$host")"; fi
  # A visit over plain http must be sent to https before anything asks for a
  # password. 301 is Cloudflare's "Always Use HTTPS"; 308 is Caddy's backstop
  # (edge-tunnel.caddyfile), which works but means the dashboard step was missed.
  plain="$(curl -s -o /dev/null -m 15 -w '%{http_code} %{redirect_url}' "http://$host/" || true)"
  case "$plain" in
    "301 https://"*) ok "http://$host/ is sent to https by Cloudflare" ;;
    "308 https://"*) warn "http://$host/ is sent to https by Caddy, not Cloudflare: turn on Always Use HTTPS (DEPLOY.md)" ;;
    000*|"") warn "could not reach http://$host/ from here to see that it goes to https" ;;
    *) bad "http://$host/ answered ${plain%% *} instead of a redirect to https: turn on Always Use HTTPS (DEPLOY.md)" ;;
  esac
}
# The install's own wait, in tunnel mode: Caddy from inside, then the tunnel,
# then the public name once. Warnings, as the https wait's are: the stack is
# up whether or not the dashboard has been finished yet.
tunnel_wait() {
  local host="$1" code=000 pub=000
  c "Waiting for Caddy to answer for $host (asked inside the stack: nothing is published)"
  for _ in $(seq 1 36); do
    code="$(inside_code "$host" http://127.0.0.1/api/health)"
    [[ "$code" == 200 ]] && break
    sleep 5
  done
  if [[ "$code" == 200 ]]; then ok "Caddy and poolhound are answering for $host"
  else warn "Caddy is not answering for $host yet (last status: $code): sudo ${COMPOSE[*]} logs caddy --tail 30"; fi
  for _ in $(seq 1 6); do tunnel_ready && break; sleep 5; done
  if ! tunnel_ready; then
    warn "cloudflared has not connected to Cloudflare: check the token, then"
    warn "  sudo ${COMPOSE[*]} logs cloudflared --tail 30"
    return 0
  fi
  ok "cloudflared is connected to Cloudflare"
  pub="$(curl -s -o /dev/null -m 10 -w '%{http_code}' "https://$host/api/health" || true)"
  if [[ "$pub" == 200 ]]; then ok "https://$host/ answers through Cloudflare"
  else warn "https://$host/ does not answer yet ($pub): $(tunnel_hint "$host")"; fi
}

# ------------------------------------------------------------------ --check
# READ-ONLY, and it says what each answer means. "Is it working?" was four
# commands in DEPLOY.md to run by hand and interpret; this is the same
# questions, graded. ✗ is broken and makes the exit status non-zero; ! is
# worth knowing and does not. It changes nothing, so it is safe from cron.
if (( CHECK )); then
  [[ "$(id -u)" -eq 0 ]] || die "run it with sudo"
  [[ -f "$ENVF" ]] || die "not installed here: sudo $0"
  FAILS=0
  host="$(envget PUBLIC_HOSTS)"; host="${host%%,*}"
  k="$(insecure_for "$host")"

  c "The stack"
  running="$("${COMPOSE[@]}" ps --status running --services 2>/dev/null || true)"
  for svc in caddy poolhound; do
    if grep -qx "$svc" <<<"$running"; then ok "$svc is running"
    else bad "$svc is not running: sudo ${COMPOSE[*]} up -d"; fi
  done
  if tunnel_on; then
    if grep -qx cloudflared <<<"$running"; then ok "cloudflared is running (tunnel mode: no open ports)"
    else bad "cloudflared is not running: sudo $0"; fi
  fi
  img_rev="$("${COMPOSE[@]}" exec -T poolhound cat /app/REVISION 2>/dev/null | tr -d '\r\n' || true)"
  src_rev="$(git -c safe.directory="$SRC" -C "$SRC" describe --always --dirty --tags 2>/dev/null || echo unknown)"
  if [[ -z "$img_rev" ]]; then warn "could not read the running version"
  elif [[ "$img_rev" == "$src_rev" ]]; then ok "running this checkout's version ($img_rev)"
  else warn "running $img_rev, but this checkout is $src_rev: sudo $0 to update"; fi

  c "The site"
  if tunnel_on; then tunnel_check "$host"; else
  code="$(curl -s $k -o /dev/null -m 15 -w '%{http_code}' "https://$host/api/health" || true)"
  if [[ "$code" == 200 ]]; then ok "https://$host/ answers"
  else bad "https://$host/api/health answered $code: check DNS, ports 80/443, and the caddy log"; fi
  gate="$(curl -s $k -o /dev/null -m 15 -w '%{http_code}' "https://$host/admin.html" || true)"
  case "$gate" in
    401|302|303) ok "the private page asks who you are ($gate)" ;;
    200) bad "the private page is served to anybody: check AUTH_MODE and caddy/users.caddy" ;;
    *) bad "the private page answered $gate" ;;
  esac
  if [[ -z "$k" ]] && command -v openssl >/dev/null; then
    end="$(echo | openssl s_client -servername "$host" -connect "$host:443" 2>/dev/null \
           | openssl x509 -noout -enddate 2>/dev/null | cut -d= -f2)"
    if [[ -n "$end" ]]; then
      days=$(( ( $(date -d "$end" +%s) - $(date +%s) ) / 86400 ))
      if (( days < 7 )); then bad "the certificate expires in $days days; Caddy renews at 30, so renewal is failing"
      elif (( days < 21 )); then warn "the certificate expires in $days days; Caddy should have renewed it"
      else ok "certificate valid for $days more days"; fi
    else
      bad "no certificate could be read from $host:443"
    fi
  fi
  fi
  # Whether the Pi is connected is withheld from an anonymous /api/health, so
  # ask the history instead: the agent appends a sample every few minutes.
  # Only an integer comes back, and it is matched before it is used.
  last="$("${COMPOSE[@]}" exec -T poolhound stat -c %Y -- /data/samples.csv 2>/dev/null | tr -dc '0-9' || true)"
  if [[ ! "$last" =~ ^[0-9]+$ ]]; then
    warn "no panel samples yet (fine if you have no Pi; otherwise sudo ./deploy/install-pi.sh on it)"
  elif (( $(date +%s) - last > 1800 )); then
    warn "the last panel sample is $(( ($(date +%s) - last) / 60 )) minutes old: is the Pi's agent running? (journalctl -u poolhound-agent on the Pi)"
  else ok "the Pi is sending samples"; fi

  c "The collectors"
  if "$D/install-cron.sh" --check >/dev/null 2>&1; then ok "the cron schedule is installed for this checkout"
  else bad "the cron schedule is missing or stale: sudo $D/install-cron.sh"; fi
  now=$(date +%s)
  # job, the longest it may be quiet in hours, and whether a failure is
  # broken (✗) or worth knowing (!): a lab with no login fails every hour and
  # that is a choice, not a fault; the watchdog, the render and the backup are not.
  for spec in "watch 2 must" "render 8 must" "backup 27 must" \
              "weather 27 may" "wg-collect 3 may" "leslies 3 may"; do
    read -r job hrs need <<<"$spec"
    f="/var/lib/poolhound/status/$job"
    if [[ ! -f "$f" ]]; then warn "$job has not run yet"; continue; fi
    IFS=$'\t' read -r at rc note < "$f" || true
    age=$(( (now - $(date -d "$at" +%s 2>/dev/null || echo 0)) / 3600 ))
    if [[ "$rc" != 0 ]]; then
      [[ "$need" == must ]] && bad "$job failed ${age}h ago: $note" \
                            || warn "$job failed ${age}h ago: $note (no login set?)"
    elif (( age > hrs )); then
      [[ "$need" == must ]] && bad "$job last ran ${age}h ago; it should run every ${hrs}h or so" \
                            || warn "$job last ran ${age}h ago"
    else ok "$job ran ${age}h ago, ok"; fi
  done

  c "The history's copies"
  newest="$(ls -1t /var/lib/poolhound/backups/*.tgz 2>/dev/null | head -1 || true)"
  if [[ -z "$newest" ]]; then warn "no backup yet: the first is written at 02:40 UTC"
  else
    bage=$(( (now - $(stat -c %Y -- "$newest")) / 3600 ))
    if (( bage > 36 )); then bad "the newest backup is ${bage}h old"
    else ok "newest backup ${bage}h old"; fi
  fi
  offsite_check
  free=$(df --output=pcent / | tail -1 | tr -dc '0-9')
  if (( free >= 97 )); then bad "the disk is ${free}% full"
  elif (( free >= 90 )); then warn "the disk is ${free}% full"
  else ok "disk ${free}% used"; fi

  echo
  if (( FAILS )); then printf '  %d problem(s) above.\n' "$FAILS"; exit 1; fi
  echo "  Nothing broken."
  exit 0
fi

# ------------------------------------------------------------------ --restore
# PUT A BACKUP BACK, in one command, because the three docker commands this
# replaces would otherwise be typed by hand at the worst possible moment. The
# current history is copied aside FIRST, so a restore of the wrong file is
# itself undoable, and nothing is unpacked until the tarball has been read
# end to end and found to hold a history and no path that leaves /data.
if [[ -n "$RESTORE" ]]; then
  [[ "$(id -u)" -eq 0 ]] || die "run it with sudo"
  [[ -f "$ENVF" ]] || die "install first: sudo $0"
  [[ -f "$RESTORE" && -r "$RESTORE" ]] || die "no readable file at $RESTORE"
  RESTORE="$(cd "$(dirname "$RESTORE")" && pwd -P)/$(basename "$RESTORE")"
  c "Reading $RESTORE"
  list="$(tar tzf "$RESTORE" 2>/dev/null)" || die "that is not a readable .tgz"
  if grep -Eq '(^/|(^|/)\.\.(/|$))' <<<"$list"; then
    die "the tarball holds a path outside its own directory; refusing it"
  fi
  held="$(grep -Ex '(\./)?(samples|readings|lab|leslies|chemicals|manual)\.csv' <<<"$list" | sed 's#^\./##' | tr '\n' ' ' || true)"
  [[ -n "$held" ]] || die "no pool history in it (no samples.csv, readings.csv, lab.csv, leslies.csv, chemicals.csv or manual.csv)"
  ok "it holds: $held"
  if grep -Eqx '(\./)?samples\.csv' <<<"$list"; then
    n="$(tar xzOf "$RESTORE" "$(grep -Ex '(\./)?samples\.csv' <<<"$list" | head -1)" | wc -l)"
    ok "samples.csv: $((n > 0 ? n - 1 : 0)) samples"
  fi
  if [[ -t 0 ]]; then
    read -r -p "  Replace this server's history with it? Type RESTORE to go on: " yn
    [[ "$yn" == RESTORE ]] || die "nothing was changed"
  else
    [[ "${POOLHOUND_YES:-}" == 1 ]] || die "no terminal to ask on: set POOLHOUND_YES=1 to restore unattended"
  fi
  install -d -o 1010 -g 1010 -m 0750 /var/lib/poolhound/backups
  aside="pre-restore-$(date -u +%Y%m%dT%H%M%SZ).tgz"
  c "Copying the current history aside"
  "${COMPOSE[@]}" run --rm --no-deps -v /var/lib/poolhound/backups:/out \
    --entrypoint tar poolhound czf "/out/$aside" -C /data . \
    || die "could not copy the current history aside; nothing was changed"
  ok "/var/lib/poolhound/backups/$aside (restore it the same way to undo this)"
  c "Restoring"
  "${COMPOSE[@]}" stop poolhound >/dev/null
  if ! "${COMPOSE[@]}" run --rm --no-deps -v "$RESTORE:/restore.tgz:ro" \
        --entrypoint tar poolhound xzf /restore.tgz -C /data; then
    "${COMPOSE[@]}" up -d poolhound >/dev/null
    die "unpacking failed part-way; the copy aside is /var/lib/poolhound/backups/$aside"
  fi
  "${COMPOSE[@]}" up -d poolhound >/dev/null
  ok "unpacked into the data volume, and poolhound restarted"
  "$D/collect.sh" render >/dev/null 2>&1 && ok "pages rebuilt from the restored history" \
    || warn "the render did not run; it will at the next six-hourly slot"
  echo
  echo "  Done. Check it: sudo $0 --check"
  exit 0
fi

if [[ -n "$BACKUP_KEY" ]]; then
  [[ "$(id -u)" -eq 0 ]] || die "run it with sudo"
  [[ -f "$ENVF" ]] || die "install first: sudo $0"
  add_backup_key "$BACKUP_KEY"
  exit 0
fi

if (( LIST_ROLES )) || [[ -n "$SET_ROLE" ]]; then
  [[ "$(id -u)" -eq 0 ]] || die "run it with sudo"
  [[ -f "$ENVF" ]] || die "install first: sudo $0"
  if (( LIST_ROLES )); then
    "${COMPOSE[@]}" exec -T -w /app -e PYTHONPATH=/app poolhound python -m poolhound.grant --list
  else
    grant "$SET_ROLE" "$ROLE"
  fi
  exit 0
fi

if [[ -n "$ADD_USER" ]]; then
  [[ "$(id -u)" -eq 0 ]] || die "run it with sudo"
  [[ -f "$ENVF" ]] || die "install first: sudo $0"
  set_user "$ADD_USER"
  "${COMPOSE[@]}" restart caddy >/dev/null
  ok "'$ADD_USER' may sign in now"
  show_password "$ADD_USER"
  if [[ -n "$ROLE" ]]; then
    grant "$ADD_USER" "$ROLE"
  else
    echo "  What they may do: everyone is an admin until somebody is given a role;"
    echo "  after that, anyone not given one may only view. To set it:"
    echo "    sudo $0 --set-role $ADD_USER operate     # or view, admin"
  fi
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
if tunnel_planned; then
  tunnel_preflight
else
for port in 80 443; do
  if ss -ltnH "sport = :$port" 2>/dev/null | grep -q . && [[ -z "$ours" ]]; then
    die "something else is listening on port $port; poolhound's Caddy needs 80 and 443 (or use a tunnel: DEPLOY.md, \"No open ports?\")"
  fi
done
ok "ports 80 and 443 are free (or already poolhound's)"
fi

# ------------------------------------------------------------------ settings
c "Settings"
HAVE_ENV=0
[[ -f "$ENVF" ]] && HAVE_ENV=1
if (( HAVE_ENV && ! RECONFIGURE )); then
  ok "keeping deploy/.env (run with --reconfigure to change it)"
  POOLHOUND_HOST="$(envget PUBLIC_HOSTS)"
  POOLHOUND_TZ="$(envget TZ)"
else
  echo "  A few questions. Each has an example or a default in brackets."
  ask POOLHOUND_HOST "Web address for poolhound, e.g. pool.example.com" "$(envget PUBLIC_HOSTS)"
  POOLHOUND_HOST="$(printf '%s' "$POOLHOUND_HOST" | sed -E 's#^https?://##; s#/.*$##; s/ //g')"
  [[ "$POOLHOUND_HOST" =~ ^[A-Za-z0-9.-]+\.[A-Za-z]{2,}(,[A-Za-z0-9.-]+\.[A-Za-z]{2,})*$ ]] \
    || die "'$POOLHOUND_HOST' is not a host name (for several, separate them with commas)"
  tunnel_settings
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
# The same, as Caddy's site list: a bare comma is not a separator there.
CADDY_SITES="${POOLHOUND_HOST//,/, }"
ACME_EMAIL="$POOLHOUND_EMAIL"
TZ="$POOLHOUND_TZ"
AUTH_MODE=password
POOLHOUND_PROXY_SECRET="$secret"
# A directory on ANOTHER machine or disk for a second copy of each backup
# (an SMB or NFS mount, for example). Empty: backups stay on this machine.
POOLHOUND_BACKUP_OFFBOX="$offbox"
# No open ports: a Cloudflare Tunnel token, a credential (DEPLOY.md). Empty:
# Caddy publishes 80 and 443 and gets its own certificate.
TUNNEL_TOKEN="$TUNNEL_TOKEN_NEW"
TUNNEL_SITES="$tunnel_sites"
# The tunnel network, which Caddy trusts by address. Empty: 172.31.253.0/28.
TUNNEL_SUBNET="$tunnel_subnet"
EOF
  mv -f "$ENVF.new" "$ENVF"
  ok "deploy/.env written (readable by root only)"
  use_compose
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
if tunnel_on; then
  ok "tunnel mode: Cloudflare makes the DNS record when you add the public hostname"
else
for h in ${POOLHOUND_HOST//,/ }; do
  if getent ahosts "$h" >/dev/null 2>&1; then
    ok "$h resolves ($(getent ahosts "$h" | awk 'NR==1{print $1}'))"
  else
    warn "$h does not resolve yet: point its DNS A record at this machine, or Caddy cannot get a certificate"
  fi
done
fi

# ------------------------------------------------------------------ the image
# PULL THE IMAGE FOR THIS EXACT COMMIT WHEN ONE IS PUBLISHED, build otherwise.
# The build runs the whole selftest as its gate: minutes, and on a 1 GB VM it
# can run out of memory. .github/workflows/image.yml publishes every commit on
# main as ghcr.io/<owner>/<repo>:<full sha>, owner/repo being this clone's
# github.com origin, with a signed SLSA provenance attestation beside it.
#
# NOTHING IS PULLED, TAGGED OR RUN UNTIL cosign HAS VERIFIED THAT ATTESTATION:
# signed through Sigstore by a GitHub Actions run of THIS repository's
# .github/workflows/image.yml, on main or a v* tag, for THIS checkout's full
# commit, naming exactly one image digest. Only that digest is pulled, and by
# digest, so a tag moved after the check changes nothing. The image's own
# /app/REVISION proves nothing (whoever can push to the package can write
# it); it is read only afterwards, from the verified image, so the footer and
# `--check` agree with the checkout. cosign verifies anonymously; gh's
# verifier needs a GitHub login even for a public image, which a stranger's
# server should not have to hold. cosign is never installed from here.
#
# Anything missing, refused or ambiguous builds, with one line saying why. A
# -dirty tree always builds: no published image holds its edits.
# POOLHOUND_BUILD=1 forces a build.
attested_digest() {   # attested_digest NAME ID_REGEX SHA REF -> the one verified digest
  local att p st hex digests=""
  att="$(cosign verify-attestation --type slsaprovenance1 \
           --certificate-oidc-issuer https://token.actions.githubusercontent.com \
           --certificate-identity-regexp "$2" --certificate-github-workflow-sha "$3" \
           "$4" 2>/dev/null)" || return 1
  for p in $(sed -nE 's|.*"payload":"([A-Za-z0-9+/=]+)".*|\1|p' <<<"$att"); do
    st="$(base64 -d <<<"$p" 2>/dev/null)" || return 1
    grep -qF "\"gitCommit\":\"$3\"" <<<"$st" || return 1
    hex="$(grep -oE "\"subject\":\[\{\"name\":\"${1//./\\.}\",\"digest\":\{\"sha256\":\"[0-9a-f]{64}\"\}\}\]" <<<"$st" \
           | grep -oE '[0-9a-f]{64}')" || return 1
    [[ "$digests" == *"$hex"* ]] || digests+="$hex "
  done
  [[ "$digests" =~ ^[0-9a-f]{64}\ $ ]] || return 1   # one digest, or nothing
  echo "sha256:${digests% }"
}
use_published_image() {   # 0: poolhound's local image is now the verified published one
  local local_img url owner repo gh_owner gh_repo sha name id_re digest pinned rev why=""
  local_img="$(sed -nE 's/^    image: (poolhound:[A-Za-z0-9._-]+)$/\1/p' "$D/compose.yml" | head -1)"
  url="$(git -c safe.directory="$SRC" -C "$SRC" remote get-url origin 2>/dev/null || true)"
  if [[ "${POOLHOUND_BUILD:-}" == 1 ]]; then why="POOLHOUND_BUILD=1"
  elif [[ -z "$local_img" ]]; then why="compose.yml names no poolhound image"
  elif [[ "$REVISION" == *-dirty || "$REVISION" == unknown ]]; then why="this checkout has uncommitted changes"
  elif ! command -v cosign >/dev/null 2>&1; then why="cosign is not installed, so a published image cannot be verified (DEPLOY.md)"
  elif [[ ! "$url" =~ ^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$ ]]; then
    why="origin is not a GitHub clone"
  fi
  if [[ -z "$why" ]]; then
    gh_owner="${BASH_REMATCH[2]}"; gh_repo="${BASH_REMATCH[3]%.git}"
    owner="${gh_owner,,}"; repo="${gh_repo,,}"
    sha="$(git -c safe.directory="$SRC" -C "$SRC" rev-parse HEAD)"
    name="ghcr.io/$owner/$repo"
    id_re="(?i)^https://github\\.com/${gh_owner//./\\.}/${gh_repo//./\\.}/\\.github/workflows/image\\.yml@refs/(heads/main|tags/v[^/]+)\$"
    # The tag finds the attestation; the digest it names is then verified
    # again BY DIGEST, which is the only thing pulled.
    if ! digest="$(attested_digest "$name" "$id_re" "$sha" "$name:$sha")"; then
      why="no verified image for ${sha:0:12} (none published, not public, or its provenance does not check out)"
    elif pinned="$name@$digest"; [[ "$(attested_digest "$name" "$id_re" "$sha" "$pinned")" != "$digest" ]]; then
      why="the attested digest did not verify on its own"
    elif ! docker pull -q "$pinned" >/dev/null 2>&1; then
      why="the verified image would not pull"
    else
      # errexit is off inside a function called from `||`, so each step is
      # tested here rather than trusted to stop the script.
      rev="$(docker run --rm --network none --entrypoint cat "$pinned" /app/REVISION 2>/dev/null | tr -d '\r\n' || true)"
      if [[ "$rev" == "$REVISION" ]] && docker tag "$pinned" "$local_img"; then
        ok "pulled $pinned (provenance verified, $rev); no build needed"
        return 0
      fi
      if [[ "$rev" == "$REVISION" ]]; then why="could not tag the verified image as $local_img"
      else why="the verified image says ${rev:-nothing}, not $REVISION"; fi
    fi
  fi
  echo "  building here: $why"
  return 1
}

# ------------------------------------------------------------------ start
c "Building and starting the stack"
export REVISION
REVISION="$(git -c safe.directory="$SRC" -C "$SRC" describe --always --dirty --tags 2>/dev/null || echo unknown)"
install -d -m 0755 /var/lib/poolhound
install -d -o 1010 -g 1010 -m 0750 /var/lib/poolhound/backups
use_published_image || "${COMPOSE[@]}" build --pull poolhound
"${COMPOSE[@]}" up -d --remove-orphans
# A compose secret is a bind mount of the FILE, so a token written since the
# container started is a new inode it cannot see until it is recreated.
(( NEW_TOKEN )) && "${COMPOSE[@]}" up -d --force-recreate poolhound >/dev/null
ok "running ($REVISION)"

# ------------------------------------------------------------------ update notices
# Which public repository this came from, so the Collection tab can say when a
# newer release is out (poolhound/updates.py). Only a PUBLIC github.com origin:
# anything else -- a private fork, another host, no remote -- leaves the
# setting empty, and an empty setting asks nobody. A setting already there,
# or the check switched off in Settings, is kept.
origin="$(git -c safe.directory="$SRC" -C "$SRC" remote get-url origin 2>/dev/null || true)"
repo="$(printf '%s' "$origin" | sed -nE 's#^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)([A-Za-z0-9-]+/[A-Za-z0-9._-]+)$#\2#p')"
repo="${repo%.git}"
# Into a variable, not piped to grep -q: under pipefail an early grep exit
# can fail the pipeline on curl's SIGPIPE and read a public repo as private.
meta=""
[[ -n "$repo" ]] && meta="$(curl -fsS -m 10 -A poolhound-install "https://api.github.com/repos/$repo" 2>/dev/null || true)"
if [[ -n "$repo" && "$meta" =~ \"private\":\ *false ]]; then
  "${COMPOSE[@]}" exec -T -w /app -e PYTHONPATH=/app poolhound \
    python -m poolhound.updates --set-repo "$repo" </dev/null \
    && ok "update notices: GitHub is asked once a day for $repo's newest release (Settings turns it off)" \
    || warn "update notices not set up (above says why)"
else
  ok "update notices off: this checkout's origin is not a public GitHub repository"
fi

c "Scheduling the collectors"
"$D/install-cron.sh"
[[ -e "$BACKUP_SERVE" ]] && install_backup_serve   # an update reaches the backup key's helper too

# ------------------------------------------------------------------ verify
if tunnel_on; then
  tunnel_wait "$PRIMARY"
else
c "Waiting for https://$PRIMARY/ (the certificate can take a minute)"
code=000
# A *.localhost name never gets a public certificate: Caddy signs it with its
# own local authority, so for that name alone the check accepts one. Every
# other name must present a certificate the system trusts, or it is not up.
insecure=()
[[ "$PRIMARY" == *.localhost ]] && insecure=(-k)
for _ in $(seq 1 36); do
  code="$(curl -s "${insecure[@]}" -o /dev/null -m 10 -w '%{http_code}' "https://$PRIMARY/api/health" || true)"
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
offsite_seen || cat <<'EOF'

  Every backup is on this machine until a copy is taken somewhere else, and
  --check will say so until one is. DEPLOY.md, "Backups and restore", has the
  two commands: one here (--add-backup-key), one on the machine that keeps it.
EOF
