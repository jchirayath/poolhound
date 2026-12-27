"""What the voice assistants may see and do, said once for both of them.

Alexa and Google describe a home in different words -- endpoints and
directives, devices and intents -- and say the same few things in them: here
is a switch, here is a heater with a temperature, here is a scene, turn this
on. This module is those few things. `voice_alexa.py` and `voice_google.py`
only translate, so the two cannot disagree about which devices a voice may
reach, what a heater is set to, or whether a spoken command is allowed.

A VOICE IS A THIRD DOOR TO THE ONE COMMAND PATH

Every command here goes through `server.command()` -- the function the
Control tab's buttons and the scheduler use -- so validation, the queue's rate
limit, audit.csv, the auto-off rules and the Pi's Guard (cooldowns, replay,
expiry) apply unchanged, and the agent cannot tell a spoken command from a
press. Nothing here talks to the queue or the Pi. Do not give it a shortcut.

WHO A VOICE COMMAND IS

The person who linked the account (voice_oauth), asked for their level again
on every request through `access.role()` with the roles they last presented.
`operate` to act, `view` to be told the devices and their state. A link is not
a level: withdrawing somebody in the policy withdraws their voice too.

WHAT IS NOT OFFERED, AND WHY

  * the drain valve -- it empties water that has to be bought back and
    re-balanced, and the household made it admin-only on the Control tab;
    "Alexa, turn on the drain" is not a sentence anybody should be able to
    say by accident.
  * salt cell boost -- it runs for a fixed period and has no off; it is not
    a switch, and a voice assistant would present it as one.
  * freeze protection, salt cell output and pump speed -- settings a person
    should change deliberately, once (commands.SETPOINTS says why for each).
  * an Aux circuit nobody has named under [circuits] -- the Control tab
    warns that poolhound does not know what it switches; a voice assistant
    would offer "Aux 4" with no warning at all.

A HEATER LIT BY VOICE is governed by `[voice] heater_on`: "refuse" (the
default), "pin" (Google asks for the voice PIN; Alexa, which has no PIN for a
switch or a thermostat, refuses), or "allow". LIGHTING IS WHAT FIRES THE
BURNER, not only the heater's own switch: starting the pump or spa mode while
a heater is enabled, or raising an enabled heater's temperature, lights it as
surely (commands.HEATER_FLOW), and a scene is judged step by step. An OFF and
a lowered temperature are never subject to it. A scene is offered only when a
voice could make every one of its steps.

A LINK NEEDS STANDING, NOT A DEFAULT (access.standing): under a policy, the
person must be named in it or hold a role they presented recently, so
somebody removed from the directory does not keep the policy's default level
through a link that outlives them. Links also expire (voice_oauth.LINK_DAYS).
"""
import datetime as dt
import hmac
import re
import threading
import time

from . import access, commands as CMD, config

POLICIES = ("refuse", "pin", "allow")
DEFAULT_HEATER_ON = "refuse"

# Devices a voice assistant is never offered, with the reason (docstring).
NEVER = {
    "SWG/Boost": "runs for a fixed period and has no off",
    CMD.DRAIN_DEVICE: "empties water that has to be bought back",
}

# Which water each heater warms, for the temperature a thermostat reports.
# AqualinkD reports the pool and the spa apart, and only with the pump on.
HEATER_WATER = {"Pool_Heater": "pool_temp", "Spa_Heater": "spa_temp"}

ALL_OFF_ID = "all-off"
WATER_ID = "water"
DEFAULT_ALL_OFF_NAME = "Pool shutdown"
DEFAULT_WATER_NAME = "Pool water"
NAME_MAX = 64

# A sample older than this means the panel is not being read, whatever the
# link says: the platform is told the device is unreachable rather than given
# a state that may be an hour old.
STALE_S = 1800
# A reading taken this long after a heater command is the panel's answer to
# it, whether or not it agrees. Sooner than that, only agreement settles it.
# The Pi stamps the sample and the server stamps the command, so the margin
# is the skew this codebase already tolerates between clocks
# (values.CLOCK_SKEW) plus two minutes for the panel to act.
from .values import CLOCK_SKEW as _SKEW
SETTLED_S = int(_SKEW.total_seconds()) + 120
# Commands from before this process started are not in its in-memory log, so
# a sample older than this cannot be squared against what was asked.
PROCESS_START = time.time()

# What each kind of endpoint can be asked to do.
OPS = {
    "switch": {"on", "off"},
    "heater": {"on", "off", "setpoint", "adjust"},
    "scene": {"activate", "deactivate"},
    "all_off": {"activate"},
    "water": set(),
}


def settings(cfg=None):
    v = (cfg if cfg is not None else config.load()).get("voice") or {}
    return v if isinstance(v, dict) else {}


def enabled(cfg=None):
    return settings(cfg).get("enabled") is True


PLATFORMS = ("alexa", "google")
# What each platform can be set to. Alexa has no PIN prompt for a switch or a
# thermostat, so "pin" is not an Alexa choice; written there by hand, it is
# read as refuse, which is what it always meant on Alexa.
PLATFORM_POLICIES = {"alexa": ("refuse", "allow"), "google": POLICIES}


def heater_on_policy(cfg=None, platform=None):
    """refuse, pin or allow, for one platform.

    `heater_on_<platform>` (set on the Settings tab) wins; `heater_on` is the
    shared fallback; unset or unknown is refuse. A choice the platform cannot
    honour -- pin on Alexa -- is refuse."""
    s = settings(cfg)
    raw = s.get(f"heater_on_{platform}") if platform in PLATFORMS else None
    p = str(raw or s.get("heater_on") or DEFAULT_HEATER_ON).strip().lower()
    if p not in POLICIES:
        return DEFAULT_HEATER_ON
    if platform in PLATFORM_POLICIES and p not in PLATFORM_POLICIES[platform]:
        return DEFAULT_HEATER_ON
    return p


PIN_RE = re.compile(r"[0-9]{4,12}")


def pin_ok(pin):
    """A voice PIN is four to twelve digits: it is spoken, and Google's own
    guidance is digits. Anything else is not a PIN, and is treated as unset."""
    return bool(PIN_RE.fullmatch(str(pin or "")))


def _name(raw, default):
    s = re.sub(r"[\x00-\x1f<>&\"']", "", str(raw or "")).strip()[:NAME_MAX]
    return s or default


def endpoints(cfg=None):
    """Every endpoint offered, as a list of plain dicts, in a stable order."""
    from . import scenes as SC
    cfg = cfg if cfg is not None else config.load()
    s = settings(cfg)
    cat = CMD.catalogue(cfg)
    out = []
    for dev in CMD.SWITCHES:
        if dev in NEVER or "/" in dev:
            continue
        if not cat["switches"][dev]["named"]:
            continue                       # an unnamed Aux circuit; see docstring
        out.append({"id": f"switch-{dev}", "kind": "switch", "device": dev,
                    "name": CMD.label_for(dev, cfg)})
    for h in CMD.HEATERS:
        spec = CMD.SETPOINTS[h]
        out.append({"id": f"heater-{h}", "kind": "heater", "device": h,
                    "name": CMD.label_for(h, cfg), "min": spec["min"], "max": spec["max"],
                    "water": HEATER_WATER.get(h)})
    try:
        scenes = SC.load(cfg)
    except Exception:                                   # noqa: BLE001
        scenes = []
    for sc in scenes:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", str(sc.get("id") or "")):
            continue
        if not scene_offerable(sc, cat):
            continue
        out.append({"id": f"scene-{sc['id']}", "kind": "scene", "device": sc["id"],
                    "name": _name(sc.get("name"), "Scene"),
                    "reversible": bool(SC.stop_steps(sc.get("steps") or []))})
    out.append({"id": ALL_OFF_ID, "kind": "all_off",
                "name": _name(s.get("all_off_name"), DEFAULT_ALL_OFF_NAME)})
    if s.get("readings", True) is not False:
        out.append({"id": WATER_ID, "kind": "water",
                    "name": _name(s.get("water_name"), DEFAULT_WATER_NAME)})
    only = s.get("devices")
    if isinstance(only, list) and only:
        keep = {str(x) for x in only}
        out = [e for e in out if e["id"] in keep]
    return out


def scene_offerable(sc, cat):
    """May a voice run this scene? Only if a voice could make every step.

    A scene is presses made in one go, so a voice running one could reach
    whatever its steps reach -- boost, freeze protection, the pump's speed, a
    circuit nobody named -- through the one endpoint the list above leaves
    them out of. Asked of the scene as it is NOW: find() re-reads the scenes
    on every command, so a scene edited after discovery is judged again.
    """
    for st in sc.get("steps") or []:
        dev, act = st.get("device"), st.get("action")
        if dev in NEVER:
            return False
        if act == "setpoint" and dev not in CMD.HEATERS:
            return False
        if act == "set" and not (cat["switches"].get(dev) or {}).get("named"):
            return False
        if act not in ("set", "heat", "setpoint"):
            return False
    return True


def find(eid, cfg=None):
    return next((e for e in endpoints(cfg) if e["id"] == eid), None)


# ------------------------------------------------------------------ state
def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if f == CMD.NO_READING else f


def snapshot(now=None):
    """What the panel and the labs last said, once per request.

    The live facts come from where /api/health takes them -- the newest sample
    and the queue -- and never from a render, which may be another process.
    """
    from . import render, server
    now = now or dt.datetime.now(dt.timezone.utc)
    # THE LOG BEFORE THE READING. A command confirmed between the two reads is
    # then seen as asked-and-unanswered -- unknown, which is safe -- where the
    # other order could see neither the command nor its effect.
    try:
        from .queue_ import HISTORY
        log = server.QUEUE.history(HISTORY)
    except Exception:                                   # noqa: BLE001
        log = None
    try:
        row = render.newest_in("samples.csv", "ts") or {}
    except Exception:                                   # noqa: BLE001
        row = {}
    try:
        states = server.current_states()
    except Exception:                                   # noqa: BLE001
        states = {}
    at = render.when(row.get("ts", "")) if row else None
    age = None
    if at:
        if at.tzinfo is None:
            at = at.astimezone()
        age = max(0.0, (now - at).total_seconds())
    try:
        daily = render.current_daily()
    except Exception:                                   # noqa: BLE001
        daily = {}
    pending = unsettled_heaters(log, states)
    # The page's amber marks, for SAYING a command is unconfirmed ("is the
    # pump on"). Never for the heater gate: that is `pending`, above.
    try:
        waiting = server.pending_devices()
    except Exception:                                   # noqa: BLE001
        waiting = {}
    linked = bool(getattr(server.QUEUE, "agents_connected", 0))
    return {"row": row, "states": states, "age_s": age, "daily": daily,
            "pending": pending, "waiting": waiting,
            "online": linked and age is not None and age <= STALE_S}


def state(ep, snap):
    """The neutral state of one endpoint: what each adapter reports."""
    st = snap.get("states") or {}
    out = {"online": bool(snap.get("online")), "age_s": snap.get("age_s")}
    k = ep["kind"]
    if k == "switch":
        out["on"] = {"on": True, "off": False}.get(st.get(ep["device"]))
    elif k == "heater":
        out["on"] = {"on": True, "off": False}.get(st.get(ep["device"]))
        out["setpoint"] = _num((st.get("setpoints") or {}).get(ep["device"]))
        out["water"] = _num(CMD.flow_reading(snap.get("row") or {}, ep["water"])) \
            if ep.get("water") else None
    elif k == "water":
        out["water"] = _num(CMD.flow_reading(snap.get("row") or {}, "pool_temp"))
        for m in ("free_cl", "ph"):
            e = (snap.get("daily") or {}).get(m) or {}
            out[m] = _num(e.get("value"))
            out[m + "_at"] = e.get("measured")
    return out


# --------------------------------------------------------------- the voice PIN
PIN_TRIES, PIN_WINDOW_S = 5, 900
_pin_misses = {}
_pin_lock = threading.Lock()


def _pin():
    from . import vault
    try:
        _label, pin, _src = vault.credentials_for("voicepin")
    except Exception:                                   # noqa: BLE001
        return None
    pin = str(pin or "").strip()
    return pin if pin_ok(pin) else None


def _pin_locked(who, now):
    with _pin_lock:
        recent = [t for t in _pin_misses.get(who, []) if now - t < PIN_WINDOW_S]
        _pin_misses[who] = recent
        return len(recent) >= PIN_TRIES


def _pin_miss(who, now):
    with _pin_lock:
        _pin_misses.setdefault(who, []).append(now)


# --------------------------------------------------------------- acting
def outcome(status, message="", **extra):
    """One answer, in the vocabulary both adapters translate from.

    done      the panel took it          pending   sent, not yet confirmed
    offline   nothing reaches the panel  range     a value outside the device's
    busy      try again shortly          refused   the agent or the server said no
    policy    [voice] does not allow it  pin_needed / pin_wrong / pin_locked
    denied    this person may not        unknown / unsupported
    """
    return {"status": status, "message": message, **extra}


def unsettled_heaters(log, states, full=None, now=None):
    """Heaters the reading cannot vouch for: a set, or None for all of them.

    NOT pending_devices(). That is the page's amber mark, and two of its
    choices are right for a badge and wrong for a burner: it gives up after
    PENDING_GIVES_UP_S, so a heat-on the panel never confirmed turns back into
    "off" a few minutes later; and it keeps only the newest command per
    heater, so a refused one hides an accepted heat-on behind it.

    Here every command for a heater that was accepted or is unanswered, and
    that the reading `states` (current_states(), whose `_ts` is the sample it
    read) has not answered, makes that heater unknown, however old. A reading
    answers a command if it is newer and agrees with it, or if it is
    SETTLED_S newer, when it is the panel's word either way. Only a command
    the Pi REFUSED is skipped -- refused means it never acted; a failure may
    have acted halfway. Where the log cannot reach back far enough -- it is
    unreadable, or full, or this process began, less than SETTLED_S before
    the reading, so a lost command might be unanswered -- every heater is
    unknown. So is a reading stamped further ahead of this clock than the
    skew allows: a Pi clock that far out makes every comparison here a guess."""
    from . import values
    from .queue_ import HISTORY
    full = HISTORY if full is None else full
    if log is None:
        return None
    at = values.when(str((states or {}).get("_ts") or ""))
    if at is None:
        return None
    sample = at.timestamp()
    now = time.time() if now is None else now
    if sample > now + _SKEW.total_seconds():
        return None
    if sample < PROCESS_START + SETTLED_S:
        return None
    if len(log) >= full and log and (_stamp(log[-1]) or float("inf")) + SETTLED_S > sample:
        return None
    out = set()
    for h in log:
        cmd = h.get("cmd") or {}
        dev, a = cmd.get("device"), cmd.get("action")
        if dev not in CMD.HEATERS or a not in ("heat", "setpoint"):
            continue
        res = h.get("result") or {}
        if res.get("refused"):
            continue                    # the Pi refused it: nothing was done
        t = _stamp(h)
        if t is None:
            return None
        if sample >= t + SETTLED_S:
            continue
        if sample >= t:
            if a == "heat":
                want = "on" if cmd.get("value") in (1, "1", True) else "off"
                if (states or {}).get(dev) == want:
                    continue
            else:
                got = _num(((states or {}).get("setpoints") or {}).get(dev))
                try:
                    if got is not None and abs(got - float(cmd.get("value"))) < 0.51:
                        continue
                except (TypeError, ValueError):
                    pass
        out.add(dev)
    return out


def _stamp(h):
    from . import values
    t = values.when(str(h.get("at") or ""))
    return t.timestamp() if t else None


def _known(dev, snap):
    """Does the snapshot say anything about this heater worth believing?

    FAIL CLOSED. "off" in a reading is evidence only while the reading is
    current: the agent connected and a sample inside STALE_S. And a command
    for the heater that the panel has not yet confirmed -- a heat-on queued a
    moment ago, by voice or by the page -- makes the reading out of date, in
    whichever direction it went (unsettled_heaters(); None from it means
    every heater is unknown)."""
    snap = snap or {}
    pending = snap.get("pending")
    return bool(snap.get("online")) and pending is not None and dev not in pending


def _enabled(dev, snap):
    """Is this heater enabled, as far as the panel has said? Unknown is yes."""
    if not _known(dev, snap):
        return True
    return ((snap or {}).get("states") or {}).get(dev) != "off"


def _fires(cmd, snap, pending=()):
    """Would this one command light a burner? `pending` are heaters an
    earlier step of the same scene has just switched on."""
    a, dev, v = cmd.get("action"), cmd.get("device"), cmd.get("value")
    on = v in (1, "1", True)
    if a == "heat":
        return on
    # WHAT LIGHTS A HEATER WITHOUT BEING ONE (commands.HEATER_FLOW): water
    # moving past an enabled heater fires it, and that is the pump starting or
    # spa mode switching the valves. "Turn on the spa" with the spa heater
    # enabled is lighting it.
    if a == "set" and on and dev in CMD.HEATER_FLOW:
        return any(_enabled(h, snap) or h in pending for h in CMD.HEATERS)
    # And raising the temperature of an enabled heater above the water calls
    # for heat. Lowering it never does; an unknown current setpoint is a raise.
    if a == "setpoint" and dev in CMD.HEATERS and (_enabled(dev, snap) or dev in pending):
        cur = (_num(((snap or {}).get("states") or {}).get("setpoints", {}).get(dev))
               if _known(dev, snap) else None)
        try:
            return cur is None or float(v) > cur
        except (TypeError, ValueError):
            return True
    return False


def lights_a_heater(cmd, cfg=None, snap=None):
    """Would this command light a heater? A scene is asked each step, in the
    order it runs, so a step after "heater on" sees that heater as on."""
    if cmd.get("action") == "scene":
        from . import scenes as SC
        sc = SC.get(cfg, str(cmd.get("device") or ""))
        pending = set()
        for st in sorted((sc or {}).get("steps") or [], key=SC.order_key):
            if _fires(st, snap, pending):
                return True
            if st.get("action") == "heat" and st.get("value") in (1, "1", True):
                pending.add(st.get("device"))
        return False
    return _fires(cmd, snap)


def command_for(ep, op, value=None, snap=None):
    """(the command a press would send, None) or (None, outcome)."""
    k, dev = ep["kind"], ep.get("device")
    if op not in OPS.get(k, set()):
        return None, outcome("unsupported", f"{ep['name']} cannot be asked that")
    if k == "switch":
        return {"action": "set", "device": dev, "value": 1 if op == "on" else 0}, None
    if k == "heater":
        if op in ("on", "off"):
            return {"action": "heat", "device": dev, "value": 1 if op == "on" else 0}, None
        if op == "adjust":
            cur = state(ep, snap or {}).get("setpoint")
            if cur is None:
                return None, outcome("unsupported",
                                     f"the panel has not said what {ep['name']} is set to, "
                                     "so it cannot be raised or lowered by an amount")
            try:
                value = cur + float(value)
            except (TypeError, ValueError):
                return None, outcome("range", "that is not a number of degrees",
                                     min=ep["min"], max=ep["max"])
        try:
            v = int(round(float(value)))
        except (TypeError, ValueError):
            return None, outcome("range", "that is not a temperature",
                                 min=ep["min"], max=ep["max"])
        if not ep["min"] <= v <= ep["max"]:
            return None, outcome("range", f"{ep['name']} accepts {ep['min']} to "
                                          f"{ep['max']} °F, not {v}",
                                 min=ep["min"], max=ep["max"])
        return {"action": "setpoint", "device": dev, "value": v}, None
    if k == "scene":
        return {"action": "scene" if op == "activate" else "scene_stop",
                "device": dev}, None
    if k == "all_off":
        return {"action": "all_off"}, None
    return None, outcome("unsupported", f"{ep['name']} cannot be asked that")


def execute(who, eid, op, value=None, channel="", pin=None, cfg=None,
            pin_supported=False, now=None):
    """Do one spoken command, through the one command path. Returns outcome()."""
    from . import audit, server
    cfg = cfg if cfg is not None else config.load()
    now_s = now or time.time()
    ep = find(eid, cfg)
    if ep is None:
        return outcome("unknown", "poolhound offers no such device")
    have = access.standing(who, cfg)
    if not access.allows(have, "operate"):
        return outcome("denied", f"switching the pool needs operate access and "
                                 f"{who} has {have or 'no standing in the access policy'}")
    snap = snapshot()
    cmd, why = command_for(ep, op, value, snap)
    if why:
        return why

    # Offline first: nothing would reach the panel anyway, and with no agent
    # every heater reads as possibly enabled, so the policy would otherwise
    # answer for a fault it did not cause.
    if not getattr(server.QUEUE, "agents_connected", 0):
        return outcome("offline", "no agent is connected, so nothing reaches the panel")
    if lights_a_heater(cmd, cfg, snap):
        pol = heater_on_policy(cfg, str(channel or "").lower())
        if pol == "refuse" or (pol == "pin" and not pin_supported):
            return outcome("policy", "lighting a heater by voice is turned off in "
                                     "poolhound's [voice] settings; use the Control tab")
        if pol == "pin":
            want = _pin()
            if want is None:
                return outcome("policy", "a voice PIN is required and none is set; "
                                         "set one on the Settings tab")
            if _pin_locked(who, now_s):
                return outcome("pin_locked", "too many wrong PINs; try again later")
            if pin in (None, ""):
                return outcome("pin_needed", "a PIN is needed to light a heater")
            if not hmac.compare_digest(str(pin), want):
                _pin_miss(who, now_s)
                return outcome("pin_wrong", "that PIN is not right")

    if cmd["action"] in ("set", "heat", "setpoint"):
        try:
            CMD.validate({"id": "0" * 16, "issued": dt.datetime.now(dt.timezone.utc)
                          .isoformat(timespec="seconds"), **cmd})
        except CMD.Refused as e:
            return outcome("range", str(e))
    if not server.exempt_from_write_limit("/api/control", cmd) and not server.rate_ok(who):
        return outcome("busy", "too many commands; slow down")

    r, err = server.command(dict(cmd), cfg, who)
    if err:
        st = "offline" if "no agent is connected" in err else "refused"
        got = outcome(st, err)
    else:
        res = (r or {}).get("result")
        if res is None:
            got = outcome("pending", "sent; the panel has not confirmed it yet")
        elif res.get("ok"):
            got = outcome("done", "")
        else:
            got = outcome("refused", str(res.get("refused") or res.get("error")
                                         or "the agent refused it"))
    got["cmd"] = cmd
    # THE CHANNEL, BESIDE THE COMMAND'S OWN ROW. command() wrote `control` as
    # this person; this row says it was spoken, and to which assistant, keyed
    # by the same id so the two join on disk.
    audit.record("voice", eid, f"{channel}: {CMD.describe(cmd, cfg)} — {got['status']}"
                               + (f": {got['message']}" if got["message"] else ""),
                 by=who, cfg=cfg, id=(r or {}).get("id", ""))
    if r is not None:
        try:
            from . import renderer
            renderer.request(urgent=False)     # the audit panel shows the row
        except Exception:                                # noqa: BLE001
            pass
    return got


def may_view(who, cfg=None):
    """Told the devices at all? Standing, not the policy's default: see
    access.standing()."""
    have = access.standing(who, cfg if cfg is not None else config.load())
    return have is not None and access.allows(have, "view")


def f_to_c(f):
    return None if f is None else round((float(f) - 32) * 5 / 9, 1)


def c_to_f(c):
    return float(c) * 9 / 5 + 32
