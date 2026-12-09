#!/usr/bin/env bash
# Ship the agent to the Pi and restart it.
#
# WHY THIS EXISTS
#
# bootstrap-server.sh deploys the server. Nothing deployed the Pi, so the agent
# was whatever had last been rsynced by hand -- and it sat three weeks behind
# without anything saying so. The cost of that gap was not abstract: the agent
# hardcoded pump_rpm and pump_watts to "" and the fix could not take effect,
# because shipping it was a step somebody had to remember.
#
# The Pi is NOT reachable from the server and must not be. This runs from a machine
# on the house LAN, which is the only place that can see both.
#
#   PI_HOST=<address> ./deploy/update-pi.sh            deploy and restart
#   PI_HOST=<address> ./deploy/update-pi.sh --check    report, change nothing
#   sudo PI_HOST=local ./deploy/update-pi.sh           the same, ON the Pi
#
# PI_HOST is required. PI_USER and PI_KEY default to you and your default
# ed25519 key; that user needs passwordless sudo on the Pi, which Raspberry Pi
# OS gives the first user it creates. A Pi that has never been set up is
# refused: deploy/install-pi.sh does the first install, on the Pi.
set -euo pipefail

SRC="$(cd "$(dirname "$0")/.." && pwd)"
PI_USER="${PI_USER:-$(whoami)}"
PI_KEY="${PI_KEY:-$HOME/.ssh/id_ed25519}"
DEST="${PI_DEST:-/opt/poolhound}"
SVC="${PI_SVC:-poolhound-agent}"

c()   { printf '\033[1;36m==>\033[0m %s\n' "$*"; }
ok()  { printf '\033[1;32m  ✓\033[0m %s\n' "$*"; }
warn(){ printf '\033[1;33m  !\033[0m %s\n' "$*"; }
die() { printf '\033[1;31mERROR:\033[0m %s\n' "$*" >&2; exit 1; }

CHECK=0
[[ "${1:-}" == "--check" ]] && CHECK=1

# The address comes from the environment rather than this file, for the same
# reason the server's script takes CHANGE-ME defaults: this repository is meant
# to be opened, and one household's internal addresses are not part of it. It
# used to fall back to config.toml in the checkout, read with the checkout's
# venv -- a workstation's copy of the pool's config; the machine that runs this
# script holds no poolhound state now.
[[ -n "${PI_HOST:-}" ]] || die "no Pi address: set PI_HOST to the Pi's address on the pool's LAN,
  or PI_HOST=local to run this on the Pi itself (deploy/install-pi.sh does)"

SSH=(ssh -o BatchMode=yes -o ConnectTimeout=10 -i "$PI_KEY")
# ON THE PI ITSELF, OR OVER SSH. PI_HOST=local runs every step below in this
# shell instead of through ssh -- that is how deploy/install-pi.sh, run on
# the Pi, installs and updates without a second machine or an ssh key. Every
# step goes through remote(), so the two ways are one script.
LOCAL=0
[[ "$PI_HOST" == local ]] && LOCAL=1
remote() {
  if (( LOCAL )); then bash -c "$1"; else "${SSH[@]}" "$PI_USER@$PI_HOST" "$1"; fi
}
(( LOCAL )) || "${SSH[@]}" "$PI_USER@$PI_HOST" true 2>/dev/null \
  || die "cannot ssh to the Pi as $PI_USER with $PI_KEY at $PI_HOST.
  Set PI_USER / PI_KEY, and note that ssh on macOS does NOT resolve mDNS
  .local names even when ping and dscacheutil do — if $PI_HOST ends in
  .local and the Pi is reachable, pass PI_HOST=<address> instead."

c "What is running now"
# An MTIME IS NOT A VERSION. This printed the mtime of agent.py, which rsync -a
# preserves from the source checkout -- so it reported when the repo was cloned,
# not which commit is deployed. The exact blind spot this script's own header
# says it exists to close: "the agent sat three weeks behind without anything
# saying so", and --check could not detect that state.
# `|| true` INSIDE the command: systemctl answers "inactive" with exit 3, and
# a Pi that has never been installed has no REVISION for cat to read -- under
# pipefail either failure ended the whole script before it said anything.
state=$(remote "systemctl is-active $SVC 2>/dev/null || true" | tr -d '\r' | tail -1)
state="${state:-unknown}"
pi_rev=$(remote "cat $DEST/REVISION 2>/dev/null || true" | tr -d '\r' | tail -1)
want_rev="$(git -C "$SRC" describe --always --dirty --tags 2>/dev/null || echo unknown)"
printf '  service  : %s/%s\n' "$state" \
  "$(remote "systemctl is-enabled $SVC 2>/dev/null || true" | tr -d '\r' | tail -1)"
printf '  deployed : %s\n' "${pi_rev:-(no REVISION — deploy again to stamp it)}"
printf '  here     : %s\n' "$want_rev"

# THE PI'S PYTHON IS DEBIAN'S, not the image's and not a venv: the unit runs
# /usr/bin/python3, which is 3.13 on trixie and whatever the next release makes
# it after that. The gates run on the image's 3.12 and hold the source to
# config.MIN_PYTHON, so the Pi is the one interpreter nothing here had ever
# named. Asked of the same path the unit's ExecStart names, and refused below
# the floor -- in a deploy as well as --check, because shipping code to an
# interpreter that cannot parse it stops the agent at the restart below.
pi_py=$(remote \
  "/usr/bin/python3 -c 'import sys; print(\"%d.%d\" % sys.version_info[:2])'" 2>/dev/null \
  | tr -d '\r' | tail -1)
min_py=$(sed -nE 's/^MIN_PYTHON = \(([0-9]+), ([0-9]+)\)$/\1.\2/p' "$SRC/poolhound/config.py")
printf '  python   : %s (the floor is %s)\n' "${pi_py:-unknown}" "${min_py:-unknown}"
py_ok=0
if [[ "$pi_py" =~ ^([0-9]+)\.([0-9]+)$ ]] && [[ "$min_py" =~ ^([0-9]+)\.([0-9]+)$ ]]; then
  read -r pma pmi <<<"${pi_py/./ }"
  read -r fma fmi <<<"${min_py/./ }"
  (( pma > fma || (pma == fma && pmi >= fmi) )) && py_ok=1
fi
if (( ! py_ok )); then
  msg="the Pi's /usr/bin/python3 is '${pi_py:-unknown}', below poolhound's floor of ${min_py:-unknown} (config.MIN_PYTHON)"
  (( CHECK )) || die "$msg — refusing to ship code it cannot run"
fi

if (( CHECK )); then
  # And --check now ASSERTS. It exited 0 whether the service was active, failed
  # or absent, having printed facts and judged none of them.
  fails=0
  [[ "$state" == "active" ]] || { warn "the agent is '$state', not running"; fails=$((fails+1)); }
  if (( py_ok )); then
    ok "the Pi's python $pi_py is at or above the floor ($min_py)"
  else
    warn "$msg"; fails=$((fails+1))
  fi
  if [[ -z "$pi_rev" ]]; then
    warn "the Pi carries no REVISION — cannot tell which code is running there"
    fails=$((fails+1))
  elif [[ "$pi_rev" != "$want_rev" ]]; then
    warn "STALE AGENT — the Pi is running '$pi_rev', this checkout is '$want_rev'"
    warn "  run ./deploy/update-pi.sh to ship it"
    fails=$((fails+1))
  else
    ok "the Pi is running this checkout's code ($pi_rev)"
  fi
  # AND IS THIS CHECKOUT CURRENT? The comparison above is with whatever is
  # checked out HERE, so a Pi deployed from a feature branch, from a dirty
  # tree, or from a clone that has not been pulled matched it and read
  # "current". The server's --check learned the same thing on 2026-09-28, and
  # it is one helper so the two grade the same drift the same way — including
  # treating pi_rev, which is read off another machine, as untrusted input it
  # validates before git sees it. Skipped when there is no REVISION: that is
  # already a failure above, and counting it twice says nothing new.
  if [[ -n "$pi_rev" ]]; then
    "$SRC/deploy/rev-freshness.sh" --what "the Pi" "$pi_rev" || fails=$((fails+1))
  fi

  # THE SAME SECRET AT BOTH ENDS, compared without revealing it. The
  # fingerprint function existed for exactly this and had no callers, so the
  # one question neither script asked was whether the Pi and the server agree about
  # the token — which is the difference between "the agent is down" and "the
  # agent is being refused".
  # AS THE SERVICE'S USER, and allowed to fail. The token file is 0600
  # poolhound:poolhound, so read as the ssh user this raised PermissionError,
  # and under `set -euo pipefail` a failing pipeline in an assignment ends the
  # script: --check exited 1 straight after the freshness lines, printing
  # nothing, and the token and telemetry checks below never ran over ssh.
  # A failure here is the "resolves NO agent token" warning, not an exit.
  pi_fp=$(remote \
    "cd $DEST 2>/dev/null && sudo -n -u poolhound python3 -c \"from poolhound import vault; print(vault.agent_token_fingerprint() or '')\"" \
    2>/dev/null | tr -d '\r' | tail -1) || pi_fp=""
  if [[ -z "$pi_fp" ]]; then
    warn "the Pi resolves NO agent token — it cannot authenticate to the server"
    fails=$((fails+1))
  else
    ok "the Pi holds an agent token (fingerprint $pi_fp)"
    echo "    the server's, for comparison:  ./deploy/bootstrap-server.sh --check"
  fi

  c "Is the agent reporting pump telemetry?"
  # AND THIS ASKED THE QUESTION WITHOUT JUDGING THE ANSWER. It printed three
  # fields and contributed nothing to `fails`, so --check exited 0 with
  # "(absent)" three times on screen -- while its own comment right here says
  # those columns mean "either an agent too old to read the fields or a pump
  # that does not report them, and those are very different problems". Naming
  # two different problems and then distinguishing neither is how the salt
  # ceiling bug survived: bin/sample stored a blank for salt on every sample it
  # ever took, and the column read as a panel that does not report salinity.
  #
  # The remote end emits one parseable line so the judging happens here, where
  # the other checks are, rather than being buried in a nested quoting level.
  telem=$(remote "
    curl -fsS --max-time 8 http://127.0.0.1:8000/api/devices 2>/dev/null \
      | python3 -c \"
import json,sys
d={x['id']:x for x in json.load(sys.stdin).get('devices',[])}
p=d.get('Filter_Pump',{})
print('TELEM|' + '|'.join(str(p.get(k, '')) for k in ('Pump_RPM','Pump_Watts','Pump_GPM')))
\" || echo 'NOANSWER'
  " 2>/dev/null | tr -d '\r' | tail -1)

  if [[ "$telem" == NOANSWER* || -z "$telem" ]]; then
    # AqualinkD binds 0.0.0.0:8000 with no authentication and the agent is on
    # the same box, so no answer here is the controller being unreachable from
    # the machine whose entire job is reading it.
    warn "AqualinkD did not answer on 127.0.0.1:8000 — the agent cannot read the panel"
    fails=$((fails+1))
  else
    IFS='|' read -r _tag rpm watts gpm <<< "$telem"
    printf '  Pump_RPM    %s\n  Pump_Watts  %s\n  Pump_GPM    %s\n' \
      "${rpm:-(absent)}" "${watts:-(absent)}" "${gpm:-(absent)}"
    if [[ -z "$rpm" && -z "$watts" && -z "$gpm" ]]; then
      # All three missing is the agent-too-old case. A pump that is simply OFF
      # still reports the fields, as zeros.
      warn "the panel reports NO pump telemetry at all — RPM, watts and GPM are all absent"
      warn "  an agent too old to read them, or a pump that does not report them; they are different problems"
      fails=$((fails+1))
    elif [[ -z "$rpm" || -z "$watts" || -z "$gpm" ]]; then
      warn "pump telemetry is partial — some fields are reported and some are not"
      fails=$((fails+1))
    else
      ok "the panel is reporting all three pump fields"
    fi
  fi
  (( fails == 0 )) && ok "nothing to fix" || warn "$fails problem(s)"
  exit $(( fails > 0 ))
fi

# A FIRST INSTALL IS NOT AN UPDATE. The agent's unit reads
# /etc/poolhound/agent.env and runs as the poolhound user, and neither is
# something this script makes up: the server's address and the agent token
# are the owner's to give. install-pi.sh asks for them, on the Pi.
if ! remote "test -f /etc/poolhound/agent.env && id -u poolhound >/dev/null 2>&1"; then
  die "this Pi has never been set up for poolhound (no /etc/poolhound/agent.env or no
  poolhound user). On the Pi, in a clone of this repository:
    sudo ./deploy/install-pi.sh"
fi

c "Backing up the current install"
# IN A ROOT-OWNED 0700 DIRECTORY, NOT /tmp. /tmp is world-writable, and the
# pruning below runs as root: any local account could plant a name there and
# have root act on it. Here only root can create anything. It is on the SD
# card -- one small tarball per deploy, three kept -- which is a cost worth
# paying for a step back from a bad deploy. To restore:
#   sudo tar xzf /var/backups/poolhound/poolhound-pre-<stamp>.tgz -C /opt
BKDIR="${PI_BACKUP_DIR:-/var/backups/poolhound}"
# NOTHING TO BACK UP ON A FIRST INSTALL, and tar of a missing directory fails
# the whole run.
if remote "test -d $DEST"; then
remote \
  "sudo install -d -m 0700 -o root -g root '$BKDIR' && sudo tar czf '$BKDIR'/poolhound-pre-\$(date +%Y%m%d-%H%M%S).tgz -C \$(dirname $DEST) \$(basename $DEST)"
# AND ONLY THE NEWEST THREE ARE KEPT, chosen with NUL-separated names from
# find -- never by parsing ls -- and only among root-owned regular files with
# our own name, so nothing in the directory can steer what root deletes.
remote \
  "sudo find '$BKDIR' -maxdepth 1 -type f -user root -name 'poolhound-pre-*.tgz' -printf '%T@ %p\\0' | sort -zrn | tail -zn +4 | cut -zd' ' -f2- | xargs -0r sudo rm -f --"
ok "backup written to $BKDIR on the Pi (the newest three are kept)"
else
  ok "first install: nothing to back up yet"
fi

c "Stamping the revision"
# So the agent can say what it is running and --check can compare it. Written
# into the rsync payload and removed from the checkout straight after, for the
# same reason the server's deploy does: version_string() and agent.revision() both
# read this file, and leaving it behind makes every later local render claim the
# commit of the last deploy.
REV="$(git -C "$SRC" describe --always --dirty --tags 2>/dev/null || echo unknown)"
printf '%s\n' "$REV" > "$SRC/REVISION"
trap 'rm -f "$SRC/REVISION"' EXIT
ok "$REV"

c "Shipping the source"
# Same exclusions as the server's deploy, plus the screenshots: the Pi runs the agent
# and never renders a page, so the images are dead weight on an SD card.
#
# AND WHAT A WORKSTATION HOLDS THAT THE PI MUST NOT. .claude/ is this
# machine's session state and worktrees -- whole copies of the repository;
# deploy/server.env is the deployment's own facts, gitignored on purpose; and
# a stray REVISION.* is a stamp from some other deploy. REVISION itself, the
# file written just above, is the one that ships.
#
# --no-owner --no-group: -a carries the WORKSTATION's uid and gid (501:20 on
# a Mac) onto the Pi, where they name some other account or none. As root
# (--rsync-path sudo) the receiver then chowns every file to them. Without
# the two flags the files belong to root, who runs the copy.
EXCLUDES=(--exclude '.git' --exclude '.venv' --exclude 'data' --exclude 'site'
          --exclude '__pycache__' --exclude '*.pyc' --exclude 'config/config.toml'
          --exclude 'docs/screenshots' --exclude '.claude' --exclude 'deploy/server.env'
          --exclude 'deploy/.env' --exclude 'deploy/agent.token' --exclude 'REVISION?*')
if (( LOCAL )); then
  # A clone made AT the install directory would be synced onto itself, and
  # --delete would then remove what the excludes protect.
  [[ "$(cd "$SRC" && pwd -P)" != "$(mkdir -p "$DEST" && cd "$DEST" && pwd -P)" ]] \
    || die "this checkout is $DEST itself; clone it anywhere else and run it from there"
  rsync -a --no-owner --no-group --delete "${EXCLUDES[@]}" "$SRC/" "$DEST/"
else
  rsync -az --no-owner --no-group --delete --rsync-path="sudo rsync" \
    -e "ssh -o BatchMode=yes -i $PI_KEY" "${EXCLUDES[@]}" \
    "$SRC/" "$PI_USER@$PI_HOST:$DEST/"
fi
ok "source on the Pi"

c "Installing the systemd units"
# THIS DEPLOY DID NOT INSTALL THEM, AND THEY HAD ALREADY DRIFTED.
#
# rsync ships the source to $DEST and stopped there, so the unit under
# /etc/systemd/system was whatever had been hand-placed on the Pi — dated
# 2026-09-12, with a Description naming the server's hostname that the
# repository's copy deliberately does not contain. A unit file in the tree
# that no deploy installs is documentation, not configuration, and the proof
# is that the ordering-cycle fix for this exact unit could not have reached
# the Pi by running this script.
#
# Copied through a temp path because $DEST is owned by root after rsync and
# install(1) wants to set the mode itself.
for unit in poolhound-agent.service poolhound-agent-ensure.service \
            poolhound-agent-ensure.timer; do
  remote \
    "sudo install -m 0644 -o root -g root '$DEST/deploy/$unit' \
       '/etc/systemd/system/$unit'"
  ok "$unit"
done
remote "sudo systemctl daemon-reload"

# THE HEALER IS ENABLED HERE, not assumed. A timer that is shipped and never
# enabled is the same class of defect as a unit that is in the tree and never
# installed.
remote \
  "sudo systemctl enable --now poolhound-agent-ensure.timer" >/dev/null 2>&1
# And the agent itself, so a boot starts it at once rather than at the timer's
# first tick. A Pi set up by hand had this done by hand; a fresh one did not.
remote "sudo systemctl enable $SVC" >/dev/null 2>&1 || true
tstate=$(remote \
  "systemctl is-active poolhound-agent-ensure.timer" 2>/dev/null || echo unknown)
[[ "$tstate" == "active" ]] \
  && ok "the ensure timer is $tstate — a stopped agent is started within 5 min" \
  || warn "the ensure timer is $tstate — the agent will NOT self-heal"

# AND THE CYCLE THAT CAUSED ALL THIS, asked of the running system rather than
# of the file. systemd only reports it at boot, so this reads the current
# boot's journal: a deleted job leaves `inactive (dead)` with Result=success,
# which is indistinguishable from "nobody asked for it" at a glance.
if remote \
     "journalctl -b --no-pager 2>/dev/null | grep -q 'ordering cycle.*$SVC'"; then
  # A CYCLE IS REPORTED ONCE, AT BOOT, AND NEVER WITHDRAWN. So this says
  # nothing about whether the unit just installed still has the problem --
  # and reporting it the same way either way would mean every deploy between
  # the fix and the next reboot looked like the fix had failed.
  if remote \
       "grep -qE '^After=.*aqualinkd' /etc/systemd/system/$SVC.service"; then
    warn "ORDERING CYCLE on $SVC this boot — its start job was DELETED, and the"
    warn "  unit just installed still orders behind aqualinkd.service, which is"
    warn "  WantedBy=multi-user.target and After=multi-user.target. Fix After=."
  else
    warn "systemd reported an ordering cycle on $SVC EARLIER THIS BOOT and"
    warn "  deleted its start job — that is the history of this boot, not the"
    warn "  state of the unit just installed, which no longer orders behind it."
    warn "  Nothing to do: it clears at the next reboot, and the ensure timer"
    warn "  would start the agent within 5 minutes even if it recurred."
  fi
else
  ok "no ordering cycle on $SVC this boot"
fi

c "Restarting the agent"
remote "sudo systemctl restart $SVC"
sleep 5
state=$(remote "systemctl is-active $SVC" 2>/dev/null || echo unknown)
[[ "$state" == "active" ]] && ok "agent is $state" || die "agent is $state — check journalctl -u $SVC"

c "Verifying"
remote "sudo journalctl -u $SVC --since '-30 seconds' --no-pager | tail -4 | sed 's/^/    /'"
warn "the next sample is the proof: check pump_rpm and pump_watts are populated"
c "Done."
