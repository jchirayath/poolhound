"""On the Pi: a drain runs the filter pump, and puts it back as it found it.

THE DRAIN NEEDS THE PUMP. It is teed off the pump's discharge, so a valve
opened with the pump off moves no water: on 2026-12-25 a 110-minute drain ran
for fifty minutes at midnight, the meter counted nothing, and the alert for
exactly that fired. So an open starts the pump first when the panel says it is
off, and the end of the drain switches it off again -- but only a pump the
drain itself started. A pump that was already running is left running, and
one that somebody switched since (the app, a scene, a schedule, poolhound
local) is theirs, not the drain's.

THE PUMP IS STARTED BEFORE THE VALVE OPENS, and the valve is not opened when
it cannot be: an open with no pump is the defect this exists to fix, reported
as done. A valve that will not open puts a pump it started back off.

THE END IS THE DRAIN'S TIME, not the valve's read-back. The valve shuts on its
own timer; if the Pi cannot see it shut, switching off the pump it started is
still right, because with the pump off the drain moves nothing either.

WHAT THIS DOES NOT SURVIVE is the agent restarting mid-drain: the timer is a
thread. The valve still shuts itself, and the pump is left ON -- the harmless
direction -- until its own program or a person stops it.

Every press goes through the Guard like any other command: the pump's
cooldown can refuse the start (and then the drain is not opened), and an off
is never held by a cooldown.
"""
import threading
import time

from . import commands as C

PUMP = "Filter_Pump"
# How long the panel gets to report the pump running after the press. The
# agent's own read-back allows SETTLE_S for a switch; the pump answers in two.
PUMP_WAIT_S = 15
POLL_S = 1.0

_LOCK = threading.Lock()
# The drain that owns the pump, if one does: its command id and when its own
# pump ON was recorded in the Guard. Replaced by every open, so a timer left
# over from an earlier open of the same drain finds it is not the owner.
_OWNER = {"drain": None, "switches": None}
# EVERY OTHER PRESS OF THE PUMP, counted. agent.execute() calls switched() for
# any command that moves the pump -- the app, a scene, a schedule, poolhound
# local, everything off. Counted here, not read from the Guard's cooldown
# table: that table is pruned once a cooldown can no longer refuse anything,
# so a drain longer than the pump's cooldown found its own entry gone and took
# that for somebody else's press, leaving the pump on after every real drain.
_SWITCHES = {"n": 0}


def switched(cmd):
    """agent.execute(): `cmd` is about to run. Counted if it moves the pump."""
    if cmd.get("action") == "all_off" or cmd.get("device") == PUMP:
        with _LOCK:
            _SWITCHES["n"] += 1


def _reset():
    """For the tests."""
    with _LOCK:
        _OWNER["drain"], _OWNER["switches"] = None, None


def owner():
    with _LOCK:
        return dict(_OWNER)


def _press(value, by, guard, set_pump, heating=lambda: False):
    """One validated pump press through the Guard. (ok, detail, cmd).
    `heating` is agent.heater_enabled: an ON with a heater enabled gets the
    longer cooldown, exactly as execute() gives a `set` of the pump."""
    pc = C.validate(C.new_command("set", PUMP, value, by))
    guard.check(pc, heating=bool(value) and heating())   # raises Refused
    status, body = set_pump(value)
    ok = 200 <= status < 300
    if ok:
        guard.record(pc)
    return ok, f"{status} {body}", pc


def _wait_on(pump_on, sleep, clock, within=PUMP_WAIT_S):
    end = clock() + within
    while True:
        if pump_on():
            return True
        if clock() >= end:
            return False
        sleep(POLL_S)


def open_drain(cmd, guard, pump_on, set_pump, valve, sleep=time.sleep,
               clock=time.time, log=None, heating=lambda: False):
    """Start the pump if it is off, then open the valve. `valve(cmd,
    after_shut)` is havalve.execute; `after_shut` runs when its timer ends."""
    by = cmd.get("by")
    with _LOCK:
        already_ours = _OWNER["drain"] is not None
    started = False
    if already_ours and pump_on():
        # Opened again while our pump still runs: still ours, and this
        # drain's timer, not the earlier one's, is the one that stops it.
        started = True
        with _LOCK:
            _OWNER["drain"] = cmd["id"]
    elif not pump_on():
        try:
            ok, detail, _ = _press(1, by, guard, set_pump, heating)
        except C.Refused as e:
            raise C.Refused(f"the pump is off and cannot be started yet ({e}), so the "
                            "drain was not opened: it moves no water without it")
        if not ok:
            return {"ok": False, "not_opened": True,
                    "error": f"could not start the pump ({detail}), "
                    "so the drain was not opened: it moves no water without it"}
        if not _wait_on(pump_on, sleep, clock):
            _stop(by, guard, set_pump, log)
            return {"ok": False, "not_opened": True,
                    "error": "the panel did not report the pump running, "
                    "so the drain was not opened: it moves no water without it"}
        started = True
        with _LOCK:
            _OWNER["drain"] = cmd["id"]
            _OWNER["switches"] = _SWITCHES["n"]
    else:
        with _LOCK:
            _OWNER["drain"], _OWNER["switches"] = None, None

    def after_shut():
        finish(cmd["id"], by, guard, pump_on, set_pump, log)

    result = valve(cmd, after_shut if started else None)
    if not result.get("ok"):
        if started:
            finish(cmd["id"], by, guard, pump_on, set_pump, log)
        return result
    note = ("the pump was off, so it was started, and goes off again when the "
            "drain ends" if started else "the pump was already running and is "
            "left as it is")
    return dict(result, detail=f"{result.get('detail')}; {note}", pump_started=started)


def close_drain(cmd, guard, pump_on, set_pump, valve, log=None):
    """Close the valve, then stop a pump the drain started."""
    with _LOCK:
        ours = _OWNER["drain"]
    result = valve(cmd, None)
    if ours:
        stopped = finish(ours, cmd.get("by"), guard, pump_on, set_pump, log)
        if stopped:
            result = dict(result, detail=f"{result.get('detail')}; and the pump the "
                          "drain started is off")
    return result


def finish(drain_id, by, guard, pump_on, set_pump, log=None):
    """The drain `drain_id` has ended: stop the pump if it is still ours.
    Never raises -- it runs on a timer thread. True if the pump was stopped."""
    with _LOCK:
        if _OWNER["drain"] != drain_id:
            return False                 # a later open owns it, or nobody does
        seen, now_n = _OWNER["switches"], _SWITCHES["n"]
        _OWNER["drain"], _OWNER["switches"] = None, None
    try:
        if seen != now_n:
            if log:
                log("drain ended: the pump was switched since the drain started "
                    "it, so it is left as it is")
            return False
        if not pump_on():
            return False
        return _stop(by, guard, set_pump, log)
    except Exception as e:                               # noqa: BLE001
        if log:
            log(f"drain ended: could not stop the pump ({type(e).__name__})")
        return False


def _stop(by, guard, set_pump, log):
    try:
        ok, detail, _ = _press(0, by, guard, set_pump)
    except C.Refused as e:
        ok, detail = False, str(e)
    if log:
        log("drain ended: " + ("the pump it started is off" if ok
                               else f"could not stop the pump it started ({detail})"))
    return ok
