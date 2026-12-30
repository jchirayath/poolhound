"""On the Pi: read the water meters and the drain valve off Home Assistant.

docs/WATER-METERS.md, "On the Pi". The agent reads; the server never reaches
in. Every METER_EVERY seconds this reads each configured entity, and pushes
to /api/agent/meter when anything changed, and every RESEND_EVERY seconds
when nothing did -- because an idle meter sends nothing for days, and the
push is the only way the server can tell "nothing flowed" from "the agent
cannot reach Home Assistant".

READS ONLY, AND THE CLIENT CANNOT DO ANYTHING ELSE. The Home Assistant token
can operate devices whatever user it belongs to: Home Assistant's non-admin
role restricts its settings, not its entities, and 2026-12-22's drain test
opened and shut the drain valve through this very API. Somebody holding the
token can empty the pool. So HomeAssistant below offers one operation, a GET
of /api/states/<entity>, for an entity name that cannot carry a path, and a
check holds it to that.

NEVER FATAL. The agent is the pool's only sampler, and a meter is not worth
losing samples over: a bad setting is said once in the journal and the meter
thread does not start; a failed read is logged by the exception's NAME, never
its text, since an exception from a request can hold the request.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

ENV_HA = "POOLHOUND_HA"
ENV_UNIT = "POOLHOUND_METER_UNIT"
# role -> the setting that names its entity, and optionally its battery
# entity after a comma: "sensor.x_instant_flow_rate,sensor.x_voltage".
ENV_ROLES = {"fill": "POOLHOUND_METER_FILL",
             "drain": "POOLHOUND_METER_DRAIN",
             "valve": "POOLHOUND_VALVE_DRAIN"}
TOKEN_FILE = "/etc/poolhound/ha.token"

METER_EVERY = 300
RESEND_EVERY = 3600

# Set by havalve after it opens or closes the drain, so the server sees the
# valve move now rather than at the next five-minute read.
_WAKE = threading.Event()


_AT_ONCE = threading.Event()


def wake(at_once=False):
    """Read soon. `at_once` when the change is already seen in Home Assistant,
    so the usual few seconds for it to arrive there would only be a delay."""
    if at_once:
        _AT_ONCE.set()
    _WAKE.set()

# A Home Assistant entity id: a domain, a dot, an object id. Nothing that can
# reach another path, a query or another host.
ENTITY = re.compile(r"[a-z_]+\.[a-z0-9_]+")


class HomeAssistant:
    """GET one entity's state. There is deliberately no other method."""

    def __init__(self, base, token):
        self.base = base.rstrip("/")
        self._token = token

    def state(self, entity):
        """(state, last_updated) for `entity`, as Home Assistant says them."""
        if not ENTITY.fullmatch(entity or ""):
            raise ValueError("not an entity id")
        from .assistant import _NoRedirect
        req = urllib.request.Request(
            f"{self.base}/api/states/{entity}", method="GET",
            headers={"Authorization": f"Bearer {self._token}",
                     "Accept": "application/json"})
        # NO REDIRECT IS FOLLOWED: urllib carries the Bearer header across one.
        opener = urllib.request.build_opener(_NoRedirect)
        from .httpread import JSON_CAP, read_capped
        with opener.open(req, timeout=10) as r:
            s = json.loads(read_capped(r, JSON_CAP))
        return str(s.get("state", "")), str(s.get("last_updated", ""))


def settings(env=None):
    """({role: (entity, battery_entity or "")}, base, unit, problems).

    Nothing set is not a problem: a Pi with no meters leaves every one of
    these unset, and the thread does not start. Something set and something
    missing is, and is said.
    """
    env = os.environ if env is None else env
    roles, problems = {}, []
    for role, key in ENV_ROLES.items():
        v = (env.get(key) or "").strip()
        if not v:
            continue
        parts = [p.strip() for p in v.split(",")]
        ent, bat = parts[0], (parts[1] if len(parts) > 1 else "")
        if len(parts) > 2 or not ENTITY.fullmatch(ent) or (bat and not ENTITY.fullmatch(bat)):
            problems.append(f"{key} is not an entity id, or an entity id and its battery's")
            continue
        roles[role] = (ent, bat)
    base = (env.get(ENV_HA) or "").strip()
    unit = (env.get(ENV_UNIT) or "").strip()
    if not roles and not base:
        return {}, "", "", problems
    if not base:
        problems.append(f"{ENV_HA} is not set: the address of Home Assistant")
    else:
        from .assistant import endpoint_problem
        why = endpoint_problem(base)
        if why:
            problems.append(f"{ENV_HA}: {why}")
    from . import water
    if any(r in water.METER_ROLES for r in roles) and unit not in water.UNITS:
        problems.append(f"{ENV_UNIT} must be one of {', '.join(water.UNITS)}: "
                        f"the unit the meters count in. Home Assistant's own "
                        f"label is not used; on a RESTMO it is ten times wrong")
    if not roles:
        problems.append(f"{ENV_HA} is set and no meter or valve is")
    return roles, base, unit, problems


def read_token(path=TOKEN_FILE):
    """The token, or (None, why). Refused when anyone but its owner can read it."""
    try:
        st = os.stat(path)
        with open(path) as f:
            tok = f.read().strip()
    except OSError:
        return None, f"no Home Assistant token at {path}"
    if st.st_mode & 0o077:
        return None, f"{path} is readable by others; chmod 600 it"
    if not tok:
        return None, f"{path} is empty"
    return tok, None


def read_all(ha, roles, unit):
    """(readings, "ok" or the failure's name). One failure ends the read."""
    from . import water
    out = []
    for role, (ent, bat) in roles.items():
        try:
            state, ts = ha.state(ent)
            b = ha.state(bat)[0] if bat else ""
        except Exception as e:
            return out, type(e).__name__
        out.append({"role": role, "ts": ts, "raw": state,
                    "unit": unit if role in water.METER_ROLES else "",
                    "battery": b})
    return out, "ok"


# THE LAST READ, kept for poolhound local's Pool drain card: the page asks the
# Pi, not the server, so it works with the internet down. In memory only.
_LATEST = {}
_LATEST_LOCK = threading.Lock()


def latest():
    with _LATEST_LOCK:
        return {k: (list(v) if isinstance(v, list) else v) for k, v in _LATEST.items()}


# WHAT THE SERVER SAYS THE RAIN WARRANTS, in minutes of draining, and the
# Pi's local day it was said on (water.rain_allowance_min). In memory: the
# day's largest is kept in pirunner's day file, and a restart is answered by
# the next push, which is at once.
_RAIN = {"day": "", "minutes": 0}


def rain_allowance(day):
    """Minutes the server last said the rain warrants, if it said so on `day`."""
    with _LATEST_LOCK:
        return _RAIN["minutes"] if _RAIN["day"] == day else 0


def _heard_rain(n, day):
    try:
        n = int(n)
    except (TypeError, ValueError):
        return
    if 0 <= n <= 24 * 60:
        with _LATEST_LOCK:
            _RAIN.update(day=day, minutes=n)


def _drain_until():
    """When the drain this Pi opened shuts, as a stamp with its offset, or None."""
    from . import drainpump
    u = drainpump.active().get("until")
    if not u:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%S%z", time.localtime(u))


class Reader:
    """Decides when a read is worth a push. Separate from the loop for testing."""

    def __init__(self, ha, roles, unit, push, log, clock=time.time, control=False):
        self.ha, self.roles, self.unit = ha, roles, unit
        # Whether this Pi can open the drain (havalve.enabled()), so the page
        # offers the buttons only where the agent would carry them out.
        self.control = bool(control)
        self.push, self.log, self.clock = push, log, clock
        self.last = None            # what the server last accepted
        self.pushed_at = 0.0
        self.failed = None          # the last failure said, so it is said once

    def once(self):
        readings, ha = read_all(self.ha, self.roles, self.unit)
        with _LATEST_LOCK:
            _LATEST.update(read_at=time.strftime("%Y-%m-%dT%H:%M:%S%z"), ha=ha,
                           readings=readings, control=self.control)
        if ha != "ok" and ha != self.failed:
            self.log(f"meters: could not read Home Assistant ({ha})")
        elif ha == "ok" and self.failed:
            self.log("meters: Home Assistant answers again")
        self.failed = None if ha == "ok" else ha
        until = _drain_until()
        fp = (ha, until, tuple(sorted((r["role"], r["ts"], r["raw"], r["battery"])
                                      for r in readings)))
        due = fp != self.last or self.clock() - self.pushed_at >= RESEND_EVERY
        if not due:
            return False
        body = {"read_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "ha": ha, "readings": readings, "control": self.control}
        if until:
            body["drain_until"] = until
        try:
            res = self.push(body) or {}
        except Exception as e:
            self.log(f"meters: push failed ({type(e).__name__})")
            return False
        if "local_drain_min" in res:
            _heard_rain(res["local_drain_min"], time.strftime("%Y-%m-%d"))
        for r in res.get("refused") or []:
            self.log(f"meters: the server refused the {r.get('role')} reading: "
                     f"{str(r.get('why'))[:160]}")
        self.last, self.pushed_at = fp, self.clock()
        return True


def start(server, stop, log, env=None, token_file=TOKEN_FILE):
    """Start the meter thread if this Pi has meters; say why not if it cannot."""
    import threading
    roles, base, unit, problems = settings(env)
    if not roles and not base and not problems:
        return None
    for p in problems:
        log(f"meters: {p}; not reading the meters")
    if problems:
        return None
    token, why = read_token(token_file)
    if not token:
        log(f"meters: {why}; not reading the meters")
        return None
    from . import havalve
    control, why_not = havalve.enabled(env), havalve.settings(env)[2]
    if (env or os.environ).get(havalve.ENV_TIMER) and why_not:
        log(f"drain: {why_not}; the drain cannot be opened from poolhound")
    reader = Reader(HomeAssistant(base, token), roles, unit, server.push_meters, log,
                    control=control)

    def run():
        while not stop.is_set():
            try:
                reader.once()
            except Exception as e:        # never fatal, never the message
                log(f"meters: read failed ({type(e).__name__})")
            # A wake is a read soon, not at once: the valve's own state takes
            # a moment to reach Home Assistant after it moves.
            end = time.monotonic() + METER_EVERY
            while not stop.is_set() and time.monotonic() < end:
                if _WAKE.wait(1):
                    _WAKE.clear()
                    if not _AT_ONCE.is_set():
                        stop.wait(5)
                    _AT_ONCE.clear()
                    break

    t = threading.Thread(target=run, daemon=True, name="poolhound-meters")
    t.start()
    log(f"meters: reading {', '.join(sorted(roles))} off Home Assistant every "
        f"{METER_EVERY}s" + ("; the drain can be opened from poolhound" if control else ""))
    return t
