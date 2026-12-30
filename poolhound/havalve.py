"""On the Pi: open and close the pool's drain valve through Home Assistant.

docs/WATER-METERS.md, "Opening the drain". A `drain` command arrives through
the ordinary command stream -- validated by commands.py on both machines,
audited on the server, held by the Guard here -- and this is what carries it
out. Nothing else in poolhound can change the valve.

THE VALVE'S OWN TIMER IS SET FIRST AND READ BACK. An open is three steps:
set the valve's run timer to the minutes asked for, read the timer back and
refuse unless it says exactly that, then open. The timer lives on the valve,
so the valve shuts itself on time with this Pi, Home Assistant and the server
all gone; an open whose timer could not be confirmed is never sent, because
it could run until the battery dies.

ONLY A READ-BACK SAYS IT HAPPENED. On 2026-12-22 Home Assistant accepted an
open, answered 200, and the valve did nothing: its gateway was offline and
the cloud took the command anyway. So the answer is the valve's own state
after the call, not the call's status. An open that the valve does not report
within OPEN_WAIT_S is reported as not done, and a close is sent to make sure.

OPT-IN, AND NARROW. The meter reader (hameters.py) reads and cannot do
anything else, and that stays true. This client exists only when the Pi names
the valve's timer in POOLHOUND_VALVE_DRAIN_TIMER, and it can call exactly
three services on exactly the two entities configured: the timer's set_value,
and the valve's turn_on and turn_off. The entity names come from the Pi's
settings and never from a command.
"""
import json
import os
import threading
import time
import urllib.request

from . import commands as C
from . import hameters

ENV_TIMER = "POOLHOUND_VALVE_DRAIN_TIMER"
# How long the valve gets to report each step. It answered in two to three
# seconds through Valve Controller 3's gateway; a cloud round trip on a slow
# morning is slower.
OPEN_WAIT_S = 20
POLL_S = 1.0
# MEASURED, 2026-12-22: Valve Controller 3 stores a run of N seconds as N - 1.
# Set to 60 it reads back 59; set to ten minutes in its own app it read 599.
# An exact match refused every open, which failed safe and drained nothing. A
# second either way is the valve's own rounding; anything more is a timer that
# did not take, and the drain stays shut.
TIMER_SLACK_S = 1
# THE VALVE SHUTS ITSELF, AND NOBODY SAID SO. An open reports at once
# (hameters.wake()), but the close is the valve's own timer, and the server
# heard of it only at the next five-minute read: on 2026-12-23 the card said
# "Open" for four minutes after the valve had shut. A read at a fixed delay
# after the timer was the next fix, and it is timed from the wrong event: the
# valve is set one second short and shut 57 s into a one-minute run on
# 2026-12-24, so a read 5 s after the minute landed 8 s after the close and
# the card said "Closed." 18 s after it. So the Pi WATCHES instead: from
# CLOSE_WATCH_EARLY_S before the timer runs out, it asks Home Assistant every
# POLL_S, and the moment the valve reads shut it reads the meters at once.
# Past CLOSE_WATCH_S after the timer it stops watching and asks for an
# ordinary read; a valve still open then is the drain-open alert's business,
# not this thread's.
CLOSE_WATCH_EARLY_S = 5
CLOSE_WATCH_S = 30


class ValveControl:
    """Three Home Assistant service calls on two fixed entities, and reads."""

    def __init__(self, base, token, valve, timer, sleep=time.sleep, clock=time.time,
                 tick=time.monotonic):
        for e in (valve, timer):
            if not hameters.ENTITY.fullmatch(e or ""):
                raise ValueError("not an entity id")
        if not valve.startswith("switch.") or not timer.startswith("number."):
            raise ValueError("the valve is a switch and its timer a number")
        self.base = base.rstrip("/")
        self._token = token
        self.valve, self.timer = valve, timer
        self.sleep, self.clock = sleep, clock
        # HOW LONG EACH STEP TOOK, for the journal. 2026-12-23 one open took
        # 2 s from the press and the next 23 s, and nothing said where the
        # time went. A separate clock from `clock`, which paces the waits.
        self.tick, self.steps = tick, []
        self.reads = hameters.HomeAssistant(base, token)

    def _timed(self, label, fn, *a, **kw):
        t0 = self.tick()
        try:
            return fn(*a, **kw)
        finally:
            self.steps.append((label, self.tick() - t0))

    def timing(self):
        """The last command's steps, as the journal says them."""
        return ", ".join(f"{label} {secs:.1f}s" for label, secs in self.steps)

    def _call(self, domain, service, entity, **data):
        allowed = {("number", "set_value"): self.timer,
                   ("switch", "turn_on"): self.valve,
                   ("switch", "turn_off"): self.valve}
        if allowed.get((domain, service)) != entity:
            raise ValueError("not a call this client makes")
        from .assistant import _NoRedirect
        from .httpread import JSON_CAP, read_capped
        req = urllib.request.Request(
            f"{self.base}/api/services/{domain}/{service}", method="POST",
            data=json.dumps(dict(entity_id=entity, **data)).encode(),
            headers={"Authorization": f"Bearer {self._token}",
                     "Content-Type": "application/json"})
        # NO REDIRECT IS FOLLOWED: urllib carries the Bearer header across one.
        with urllib.request.build_opener(_NoRedirect).open(req, timeout=15) as r:
            read_capped(r, JSON_CAP)
            return r.status

    def _wait(self, entity, ok, within=OPEN_WAIT_S):
        end = self.clock() + within
        while True:
            state = self.reads.state(entity)[0]
            if ok(state):
                return state
            if self.clock() >= end:
                return state
            self.sleep(POLL_S)

    def open_for(self, minutes):
        """(ok, detail). Sets and reads back the valve's timer, then opens."""
        secs = int(minutes) * 60
        self.steps = []
        # Whether the open was ever sent. poolhound local refunds a day's
        # minutes only for an open that certainly was not.
        self.sent_open = False
        self._timed("set timer", self._call, "number", "set_value", self.timer, value=secs)
        took = lambda s: _seconds(s) is not None and abs(_seconds(s) - secs) <= TIMER_SLACK_S
        got = self._timed("timer read back", self._wait, self.timer, took)
        if not took(got):
            return False, (f"the valve's timer did not take {minutes} min "
                           f"(it reads {got or 'nothing'}), so it was not opened")
        self.sent_open = True
        self._timed("open", self._call, "switch", "turn_on", self.valve)
        try:
            state = self._timed("valve reports on", self._wait, self.valve, lambda s: s == "on")
        except Exception:                                  # noqa: BLE001
            # The open went out and its answer cannot be read: shut it, so a
            # valve in an unknown state is not left to its timer alone.
            try:
                self._call("switch", "turn_off", self.valve)
            except Exception:                              # noqa: BLE001
                pass
            raise
        if state != "on":
            try:
                self._call("switch", "turn_off", self.valve)
            except Exception:                              # noqa: BLE001
                pass
            return False, (f"Home Assistant took the open, but the valve still "
                           f"reports {state or 'nothing'}: check its gateway")
        return True, f"open, and its own timer shuts it in {minutes} min"

    def close(self):
        self.steps = []
        self._timed("close", self._call, "switch", "turn_off", self.valve)
        state = self._timed("valve reports off", self._wait, self.valve, lambda s: s == "off")
        if state != "off":
            return False, (f"Home Assistant took the close, but the valve still "
                           f"reports {state or 'nothing'}: close it at the valve")
        return True, "closed"

    def wait_shut(self, within):
        """The valve's state once it reads shut, or when `within` runs out."""
        return self._wait(self.valve, lambda s: s == "off", within=within)


def _seconds(state):
    try:
        return int(float(state))
    except (TypeError, ValueError):
        return None


def settings(env=None):
    """(valve_entity, timer_entity, why_not). Both empty when not enabled."""
    env = os.environ if env is None else env
    timer = (env.get(ENV_TIMER) or "").strip()
    if not timer:
        return "", "", "the drain valve is not set up to be opened from poolhound on this Pi"
    roles, base, _unit, problems = hameters.settings(env)
    if problems:
        return "", "", problems[0]
    valve = (roles.get("valve") or ("", ""))[0]
    if not valve:
        return "", "", f"{ENV_TIMER} is set and {hameters.ENV_ROLES['valve']} is not"
    if not hameters.ENTITY.fullmatch(timer) or not timer.startswith("number."):
        return "", "", f"{ENV_TIMER} is not a number entity"
    if not valve.startswith("switch."):
        return "", "", f"{hameters.ENV_ROLES['valve']} is not a switch, so it cannot be opened"
    return valve, timer, None


def enabled(env=None):
    return settings(env)[2] is None


_CLIENT = None
# When the valve's own timer shuts it, as epoch seconds, while a drain this Pi
# opened is under way; for poolhound local's card. Cleared by a close.
_OPEN_UNTIL = {"at": None}


def open_until():
    return _OPEN_UNTIL["at"]


def restored(at):
    """drainpump.restore() found a drain still open after an agent restart."""
    _OPEN_UNTIL["at"] = at


def client(env=None, token_file=hameters.TOKEN_FILE):
    """The control client, built once, or raise Refused saying why there is none."""
    global _CLIENT
    if _CLIENT is not None and env is None:
        return _CLIENT
    valve, timer, why = settings(env)
    if why:
        raise C.Refused(why)
    token, why = hameters.read_token(token_file)
    if not token:
        raise C.Refused(why)
    base = (os.environ if env is None else env).get(hameters.ENV_HA, "").strip()
    made = ValveControl(base, token, valve, timer)
    if env is None:
        _CLIENT = made
    return made


def _later(delay, fn):
    t = threading.Timer(delay, fn)
    t.daemon = True       # never what keeps the agent from stopping
    t.start()


def _delivery(cmd, now=None):
    """Seconds from the server issuing `cmd` to its arriving here, or None.
    Two machines' clocks, so a few tenths either way are theirs, not the link's."""
    import datetime as dt
    from .values import when        # the one parser of a stored timestamp
    issued = when(cmd.get("issued"))
    if issued is None:
        return None
    return ((now or dt.datetime.now()) - issued).total_seconds()


def report_close(ctl, log=None, tick=time.monotonic):
    """Watch the valve shut itself, then have the meters read at once.
    Runs on its own timer thread, so nothing here may raise."""
    t0 = tick()
    try:
        state = ctl.wait_shut(CLOSE_WATCH_EARLY_S + CLOSE_WATCH_S)
    except Exception as e:                               # noqa: BLE001
        state = f"unreadable ({type(e).__name__})"
    shut = state == "off"
    # Seen shut in Home Assistant already, so the read need not wait for it.
    hameters.wake(at_once=shut)
    if log:
        log(f"drain timing: watched {tick() - t0:.1f}s for the valve's own close; "
            + ("it reads shut, reported at once" if shut
               else f"it still reads {state or 'nothing'}, left to the next read"))


def execute(cmd, guard, control=None, later=_later, log=None, after_shut=None):
    """Carry out a validated `drain` command. The Guard has already checked it.
    `after_shut` runs once the valve's own timer has run out (drainpump.py)."""
    arrived = _delivery(cmd)
    ctl = control or client()
    m = cmd["value"]
    try:
        ok, detail = ctl.close() if m == 0 else ctl.open_for(m)
    except C.Refused:
        raise
    except Exception as e:                               # noqa: BLE001
        # The name only: an exception from a request can carry the request.
        ok, detail = False, f"could not reach Home Assistant ({type(e).__name__})"
    if log:
        # Every step, even a failed one: the slow step is the one to find.
        steps = getattr(ctl, "timing", lambda: "")()
        log("drain timing: "
            + (f"arrived {arrived:.1f}s after it was issued" if arrived is not None
               else "issue time unknown")
            + (f"; {steps}" if steps else ""))
    guard.record(cmd)
    not_opened = bool(m) and not ok and not getattr(ctl, "sent_open", True)
    if ok:
        _OPEN_UNTIL["at"] = time.time() + m * 60 if m else None
    # Tell the server now rather than at the next five-minute read, so the
    # page and the drain-open alert see the valve move when it moved.
    hameters.wake()
    if ok and m:
        # And again the moment its own timer shuts it: see CLOSE_WATCH_EARLY_S.
        def at_end():
            report_close(ctl, log)
            if after_shut:
                after_shut()
        later(m * 60 - CLOSE_WATCH_EARLY_S, at_end)
    return {"ok": ok, "detail": detail, "error": None if ok else detail,
            "not_opened": not_opened}
