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

# These lived in this file until it was split for readability. Each is
# re-exported so `server.NAME` keeps working for every caller, and so a test
# that swaps `server.NAME` still reaches the call made from inside it.
from .settings_write import (  # noqa: F401
    CLEAR, SETTABLE, WHY, _ai_url, _num,
    _s, _token, _url, edit_toml, toml_value,
)
from .doses import (  # noqa: F401
    CHEM_COLS, _edit_chemical, _log_chemical, delete_chemical, delete_stock,
    edit_chemical, edit_stock, log_chemical, log_stock,
)
from .shape_api import (  # noqa: F401
    clean_shape, combined_volume, compute_pool_shape, num_or_none, save_pool_shape,
)
from .manual_entry import (  # noqa: F401
    MANUAL_COLS, MANUAL_RANGE, measure_value, save_correction, save_maintenance,
    save_reading,
)
from .export import (  # noqa: F401
    EXPORTABLE, FILE_NEEDS, ROWS_MAX, export_one, export_zip,
    rows_slice,
)

# The page retries a write once, with a fresh token, when a refusal says this;
# checks/review_integration holds the page's pattern to the wording here.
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


# ------------------------------------------------------------------ stock
# Purchases and stocktakes. stock.py owns the shape, the validation and the
# arithmetic; these three only take the lock, find the row and write. Under a
# lock of their own, "stock", for the reason the dose routes take "chemicals":
# an append landing inside a rewrite is a row the browser was told about and
# the file does not hold.
#
# Editable in place, like a dose and unlike a lab result: these rows are OUR
# record of something we did, and nothing will put a wrong amount back.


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
        # this one had not. checks.gates.t_agent_ok_is_never_read_as_a_boolean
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
