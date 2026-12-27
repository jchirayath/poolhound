"""Alexa proactive state: tell Alexa when a device changes, rather than wait to be asked.

WHY THIS EXISTS. Discovery used to say `proactivelyReported: false,
retrievable: true` -- "ask me". Alexa did not ask: with the household on
Alexa+, "is the filter pump on" was answered "currently off" while the panel
said on, and not one ReportState reached the server all day. Alexa answers a
state question from the state it has STORED, and nothing had ever told it.
So poolhound now tells it.

HOW, in Amazon's terms (Smart Home, payload version 3):

  1. When the skill is enabled, Alexa sends Alexa.Authorization.AcceptGrant
     with a one-time grant code. accept_grant() trades it at Login with
     Amazon, using the "Alexa Skill Messaging" client id and secret from the
     skill's Permissions page (vault service `alexaevents`), for an access
     token and a refresh token. Both are stored SEALED (vault.seal) in that
     person's link record, so the share holds ciphertext and the key stays in
     the vault's own volume.
  2. look() compares what each endpoint would report now with what was last
     sent, and posts an Alexa.ChangeReport to the events gateway for each one
     that moved -- the switch's powerState, a heater's mode or setpoint, the
     water's temperature, and connectivity. The first pass after a start
     sends everything, which is what corrects a store that is already wrong.
  3. A token Amazon refuses as expired is refreshed once and the report
     retried; a skill the person disabled (SKILL_DISABLED_EXCEPTION) drops
     the grant, so nothing is sent for a link that is gone.

WHERE IT RUNS: only in the serving process (server.main starts it), because
the state it reads includes whether the Pi's agent is connected, and only that
process knows. Every send leaves through post(), which follows no redirect:
the request carries a Bearer token, and urllib keeps headers across one.

WITHOUT THE CREDENTIAL nothing changes: discovery keeps saying "ask me",
AcceptGrant is accepted and discarded as before, and look() does nothing. An
install that never turns this on is not made to fail.
"""
import json
import threading
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request

from . import voice as V, voice_oauth as O

SERVICE = "alexaevents"
PURPOSE = "alexa-events-v1"            # vault.seal()'s associated data
LWA_TOKEN = "https://api.amazon.com/auth/o2/token"
# Amazon's events gateway, one per region; the skill's region decides which.
GATEWAYS = {"NA": "https://api.amazonalexa.com/v3/events",
            "EU": "https://api.eu.amazonalexa.com/v3/events",
            "FE": "https://api.fe.amazonalexa.com/v3/events"}
TICK_S = 30                            # the samples arrive minutes apart
REFRESH_EARLY_S = 120                  # refresh a token this long before it ends
TIMEOUT_S = 10
# The endpoint kinds that have a state; a scene has none to report.
STATEFUL = ("switch", "heater", "water")

_LAST = {}                             # link id -> endpoint id -> what was sent
_LOCK = threading.Lock()
_STOP = threading.Event()
_THREAD = None
# What /api/health says about the reporter (health(), below). Wall-clock
# seconds, like the rest of this module. `configured` and `grants` are what
# the last pass FOUND, so health never asks Key Vault itself: it is polled
# every few seconds by every open page.
STATUS = {"started": None, "last_tick": None, "sent": 0, "failed": 0,
          "last_sent_at": None, "last_error": None, "last_error_at": None,
          "configured": None, "grants": None}


def _fail(why):
    """Record a failure where health() reads it. The reason is our own words
    and a status code -- never a token, and never Amazon's body."""
    STATUS["last_error"] = str(why)[:200]
    STATUS["last_error_at"] = time.time()


# ------------------------------------------------------------ configuration
def credentials():
    """(client_id, client_secret) of the Alexa Skill Messaging client, or
    (None, None). Never printed."""
    from . import vault
    try:
        cid, secret, _src = vault.credentials_for(SERVICE)
    except Exception:                                   # noqa: BLE001
        return None, None
    return (cid, secret) if cid and secret else (None, None)


def configured(cfg=None):
    """Voice is on and Amazon's pair is stored: the one condition under
    which discovery may promise proactive reports."""
    return V.enabled(cfg) and credentials()[0] is not None


def gateway(cfg=None):
    region = str(O.settings(cfg).get("alexa_events_region") or "NA").upper()
    return GATEWAYS.get(region, GATEWAYS["NA"])


# --------------------------------------------------------------- transport
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):               # noqa: D401
        return None


def post(url, body, headers):
    """(status, parsed JSON or {}) -- never raises for an HTTP answer.

    Swapped by the checks; nothing here reaches the network in a test."""
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    opener = urllib.request.build_opener(_NoRedirect)
    try:
        with opener.open(req, timeout=TIMEOUT_S) as r:
            raw = r.read(65536)
            status = r.status
    except urllib.error.HTTPError as e:
        raw, status = e.read(65536), e.code
    try:
        return status, json.loads(raw.decode() or "{}")
    except ValueError:
        return status, {}


def _lwa(form):
    """One call to Login with Amazon's token endpoint -> (status, answer)."""
    return post(LWA_TOKEN, urllib.parse.urlencode(form).encode(),
                {"Content-Type": "application/x-www-form-urlencoded"})


# --------------------------------------------------------------- the grant
def _store(link_id, grant, cfg):
    """Put (or with grant=None, drop) one link's sealed grant."""
    def change(links):
        v = links.get(str(link_id))
        if v is None:
            return False
        if grant is None:
            v.pop("events", None)
        else:
            v["events"] = grant
        return True
    return O._write(cfg, change)


def _seal_grant(answer, now):
    from . import vault
    return {"access": vault.seal(answer["access_token"], PURPOSE),
            "refresh": vault.seal(answer["refresh_token"], PURPOSE),
            "expires": now + int(answer.get("expires_in") or 3600)}


def accept_grant(link, code, cfg=None, now=None):
    """Alexa.Authorization.AcceptGrant -> None when accepted, or why not.

    Not configured: accepted and discarded, exactly as before this existed --
    refusing would stop the skill being enabled at all. Configured and the
    trade fails: refused, so the person sees the enable fail and tries again,
    rather than a link that silently never reports."""
    now = now or time.time()
    cid, secret = credentials()
    if cid is None:
        return None
    if not code:
        return "no grant code"
    status, answer = _lwa({"grant_type": "authorization_code", "code": str(code),
                           "client_id": cid, "client_secret": secret})
    if status != 200 or not answer.get("access_token") or not answer.get("refresh_token"):
        return f"Login with Amazon answered {status}"
    if not _store(link["id"], _seal_grant(answer, now), cfg):
        return "the link is gone"
    with _LOCK:
        _LAST.pop(str(link["id"]), None)       # a new grant: report everything
    from . import audit
    audit.record("voice.events", "Alexa", f"proactive state granted (link {link['id']})",
                 by=link.get("who"), cfg=cfg, id=str(link["id"]))
    return None


def _access(link_id, grant, cfg, now, force=False):
    """A usable access token for one grant, refreshing it when it is due."""
    from . import vault
    if not force and grant.get("expires", 0) - REFRESH_EARLY_S > now:
        tok = vault.unseal(grant.get("access"), PURPOSE)
        if tok:
            return tok
    refresh = vault.unseal(grant.get("refresh"), PURPOSE)
    cid, secret = credentials()
    if not refresh or cid is None:
        return None
    status, answer = _lwa({"grant_type": "refresh_token", "refresh_token": refresh,
                           "client_id": cid, "client_secret": secret})
    if status != 200 or not answer.get("access_token"):
        _fail(f"token refresh answered {status}")
        return None
    answer.setdefault("refresh_token", refresh)
    _store(link_id, _seal_grant(answer, now), cfg)
    return answer["access_token"]


# -------------------------------------------------------------- the report
def _values(props):
    """What a property list SAYS, without when it was sampled: the thing to
    compare, so a report is sent for a change and not for the clock."""
    return {(p["namespace"], p.get("instance"), p["name"]): json.dumps(p["value"], sort_keys=True)
            for p in props}


def change_report(eid, token, changed, unchanged):
    from . import voice_alexa as VA
    return {"event": {"header": VA._header("Alexa", "ChangeReport"),
                      "endpoint": {"scope": {"type": "BearerToken", "token": token},
                                   "endpointId": eid},
                      "payload": {"change": {"cause": {"type": "PERIODIC_POLL"},
                                             "properties": changed}}},
            "context": {"properties": unchanged}}


def _send(link_id, grant, eid, changed, unchanged, cfg, now):
    """Post one ChangeReport -> "sent", "retry" or "gone"."""
    url = gateway(cfg)
    for force in (False, True):
        tok = _access(link_id, grant, cfg, now, force=force)
        if tok is None:
            return "retry"
        body = json.dumps(change_report(eid, tok, changed, unchanged)).encode()
        status, answer = post(url, body, {"Content-Type": "application/json",
                                          "Authorization": f"Bearer {tok}"})
        if status in (200, 202):
            return "sent"
        kind = str(((answer.get("payload") or {}).get("code"))
                   or answer.get("code") or "")
        if status == 403 and "SKILL_DISABLED" in kind:
            return "gone"
        if status == 401 and not force:
            continue                    # INVALID_ACCESS_TOKEN: refresh once
        _fail(f"events gateway answered {status} {kind}".strip())
        return "retry"
    return "retry"


def look(cfg=None, now=None, snap=None):
    """One pass: report every endpoint whose state moved since the last send.

    Returns the number of reports sent. A report that could not be sent is
    not remembered as sent, so the next pass tries it again."""
    from . import config, voice_alexa as VA
    cfg = cfg if cfg is not None else config.load()
    STATUS["configured"] = bool(configured(cfg))
    if not STATUS["configured"]:
        STATUS["grants"] = 0
        return 0
    now = now or time.time()
    # THE SAME TWO QUESTIONS A DIRECTIVE IS ASKED, before anything is sent: is
    # the link still live (link_days), and may its person still see the pool.
    # A report is the pool's state handed to that person's Alexa, so a link
    # whose commands would be refused gets no reports either -- and its grant
    # is dropped rather than skipped, so nothing is left to resume later.
    # Revoking a link needs nothing here: the grant lives inside its record.
    grants = {}
    for lid, v in O._read(cfg).items():
        if v.get("client") != "alexa" or not isinstance(v.get("events"), dict):
            continue
        if O._expired(v, now, cfg) or not V.may_view(v.get("who"), cfg):
            _store(lid, None, cfg)
            with _LOCK:
                _LAST.pop(lid, None)
            continue
        grants[lid] = v["events"]
    STATUS["grants"] = len(grants)
    if not grants:
        return 0
    snap = snap if snap is not None else V.snapshot()
    current = {}
    for ep in V.endpoints(cfg):
        if ep["kind"] in STATEFUL:
            current[ep["id"]] = VA.properties(ep, V.state(ep, snap))
    sent = 0
    for lid, grant in grants.items():
        with _LOCK:
            last = dict(_LAST.get(lid) or {})
        for eid, props in current.items():
            vals = _values(props)
            before = last.get(eid)
            if before == vals:
                continue
            changed = [p for p in props if before is None
                       or before.get((p["namespace"], p.get("instance"), p["name"]))
                       != vals[(p["namespace"], p.get("instance"), p["name"])]]
            unchanged = [p for p in props if p not in changed]
            got = _send(lid, grant, eid, changed, unchanged, cfg, now)
            if got == "gone":
                _store(lid, None, cfg)
                with _LOCK:
                    _LAST.pop(lid, None)
                break
            if got == "sent":
                last[eid] = vals
                sent += 1
                STATUS["sent"] += 1
                STATUS["last_sent_at"] = now
            else:
                STATUS["failed"] += 1
        else:
            with _LOCK:
                _LAST[lid] = last
    return sent


# ------------------------------------------------------------------ health
def _iso(t):
    import datetime as dt
    return (dt.datetime.fromtimestamp(t, dt.timezone.utc).isoformat(timespec="seconds")
            if t else None)


def health(now=None):
    """What /api/health says about the reporter, from THIS process -- the one
    that owns the thread. A render or a `docker exec` has no thread and says
    so, which is the reason this is asked of the server and not of a shell.

    `stale` is the scheduler's rule: no thread, or no pass for three ticks.
    `failing` is a failure newer than the last report that went through,
    which is the case a quiet reporter otherwise hides."""
    now = now or time.time()
    running = bool(_THREAD and _THREAD.is_alive())
    last = STATUS["last_tick"]
    stale = not running or last is None or now - last > TICK_S * 3 + 30
    err_at, sent_at = STATUS["last_error_at"], STATUS["last_sent_at"]
    return {"running": running, "stale": stale, "tick_s": TICK_S,
            "configured": STATUS["configured"], "grants": STATUS["grants"],
            "started": _iso(STATUS["started"]), "last_tick": _iso(last),
            "sent": STATUS["sent"], "failed": STATUS["failed"],
            "last_sent_at": _iso(sent_at),
            "last_error": STATUS["last_error"], "last_error_at": _iso(err_at),
            "failing": bool(err_at and (sent_at is None or err_at > sent_at))}


# ------------------------------------------------------------------ thread
def _loop():
    while not _STOP.is_set():
        try:
            look()
        except Exception as e:                          # noqa: BLE001
            # The CLASS only: health() hands this to every signed-in page,
            # and an exception's text can hold whatever it was handed -- a
            # token in a URL or a body. The detail goes to the server's own
            # log, which is where an operator reads a traceback anyway.
            _fail(f"reporter pass raised {type(e).__name__}")
            traceback.print_exc()
        finally:
            STATUS["last_tick"] = time.time()
        _STOP.wait(TICK_S)


def start():
    """Start the thread once per process. server.main() only: it needs the
    process that holds the agent's connection, and a render or a cron job
    must not become a second reporter."""
    global _THREAD
    if _THREAD and _THREAD.is_alive():
        return _THREAD
    _STOP.clear()
    STATUS["started"] = time.time()
    _THREAD = threading.Thread(target=_loop, name="poolhound-alexa-events", daemon=True)
    _THREAD.start()
    return _THREAD
