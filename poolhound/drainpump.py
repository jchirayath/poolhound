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

A PUMP THAT STOPS PART-WAY THROUGH A DRAIN is noticed by the agent's change
watcher, which calls pump_went_off(). The panel's own program stops the pump at
its hour whether or not a drain is running: on 2026-12-26 a 110-minute drain
ran its last nine minutes with no flow because the program stopped the pump at
16:03. So a pump stopped by the PANEL (its program, or a person at the wall)
during a drain is started again, once, and is then the drain's, stopped when
the drain ends. Stopped a second time, the drain is closed instead: a person
at the wall who means it is not fought. A pump stopped by POOLHOUND (the app, a
scene, a schedule, poolhound local, everything off -- anything switched()
counts) was stopped on purpose, so the drain is closed, since it moves nothing
without the pump. Within END_MARGIN_S of the drain's end, nothing is done.

AN AGENT RESTART MID-DRAIN is survived: the timer is a thread, and
update-pi.sh restarts the agent on every deploy. What the drain knows -- which
drain is open, until when, who opened it, whether its pump has been restarted
once, and whether it owns the pump -- is written to STATE on every change
(in /run, which is tmpfs: nothing here writes to the card), and restore()
reads it back at start and re-arms the drain's end for the time that is left.
A drain whose end passed while the agent was down is finished at once, unless
it passed more than RESTORE_LATE_S ago: by then the panel's own program, or a
person, may have started the pump for its own reasons, so it is left ON --
the harmless direction -- and logged. A reboot clears /run, and with it the
drain; the valve still shuts on its own timer. Presses made before the
restart are not counted after it: the agent was down, so none could be.

A PUMP THE PANEL'S PROGRAM WANTS ON IS NOT THE DRAIN'S TO STOP. MEASURED
2026-12-31: a drain opened at 08:29 started the pump; the filter program's
10:00 start found it already running, so nothing switched; the drain ended at
10:19 and stopped the pump for the rest of a program that runs to 4:00 PM.
At the drain's end the panel's programs are read (PROGRAM_RUNS), and a pump
one of them has on now is left on, for the program to stop at its hour.

Every press goes through the Guard like any other command, and an off is
never held by a cooldown. A pump RESTING after it stopped -- typically the
pump the last drain just switched off -- is waited out rather than refused:
rest_s() says how long, and the runner waits that long OUTSIDE its lock
(pirunner.DRAIN_REST_MAX_S). On 2026-12-31 two presses a minute after a drain
ended were refused for the pump's 120 s cooldown, and the page said started.
"""
import json
import os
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

# THE DRAIN THAT IS OPEN, whoever owns the pump: its id, who opened it, when
# its timer ends, the pump-press count when it opened, and whether its pump
# has already been started again once (pump_went_off).
_ACTIVE = {"drain": None, "by": None, "until": None, "switches": None, "restarted": False}

# A pump that stops this close to the drain's end is left alone: the valve
# is about to shut itself, and a restart would only short-cycle the motor.
END_MARGIN_S = 120
# Where the drain's state is kept across an agent restart (agent.main sets it,
# in /run). None, as in the tests unless they set it, persists nothing.
STATE = None
# A drain that ended longer ago than this while the agent was down does not
# have its pump stopped on restore: the pump may be somebody else's by now.
RESTORE_LATE_S = 300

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
        _end(None, force=True)
        _persist()


def _begin(cmd, clock):
    """Locked by the caller."""
    _ACTIVE.update(drain=cmd["id"], by=cmd.get("by"), until=clock() + cmd["value"] * 60,
                   switches=_SWITCHES["n"], restarted=False)
    _persist()


def _end(drain_id, force=False):
    """Locked by the caller. Forget the open drain, if it is `drain_id`."""
    if force or _ACTIVE["drain"] == drain_id:
        _ACTIVE.update(drain=None, by=None, until=None, switches=None, restarted=False)
        _persist()


def active():
    with _LOCK:
        return dict(_ACTIVE)


# (True, "until 4:00 PM") when a panel program has the pump on now, else
# (False, None). agent.main sets it from AqualinkD's /api/programs; None,
# as in the tests unless they set it, is a pool with no program.
PROGRAM_RUNS = None


def _program_runs(log=None):
    if PROGRAM_RUNS is None:
        return False, None
    try:
        return PROGRAM_RUNS()
    except Exception as e:                                   # noqa: BLE001
        if log:
            log(f"drain ended: could not read the panel's programs ({type(e).__name__})")
        return False, None


def rest_s(guard, pump_on, heating=lambda: False):
    """Seconds before a drain could start the pump: 0 when it is running, or
    off and free to start. The pump's cooldown only -- the Guard's replay and
    rate checks are the press's own."""
    try:
        if pump_on():
            return 0.0
    except Exception:                                        # noqa: BLE001
        return 0.0
    pc = C.validate(C.new_command("set", PUMP, 1, "drain"))
    return guard.rest_s(pc, heating=bool(heating()))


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
            _persist()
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
            _persist()
    else:
        with _LOCK:
            _OWNER["drain"], _OWNER["switches"] = None, None
            _persist()

    def after_shut():
        # Every drain: one that found the pump running may own it by now,
        # if the panel stopped it and pump_went_off() started it again.
        with _LOCK:
            _end(cmd["id"])
        finish(cmd["id"], by, guard, pump_on, set_pump, log)

    result = valve(cmd, after_shut)
    if not result.get("ok"):
        if started:
            finish(cmd["id"], by, guard, pump_on, set_pump, log)
        return result
    with _LOCK:
        _begin(cmd, clock)
    note = ("the pump was off, so it was started, and goes off again when the "
            "drain ends" if started else "the pump was already running and is "
            "left as it is")
    return dict(result, detail=f"{result.get('detail')}; {note}", pump_started=started)


def close_drain(cmd, guard, pump_on, set_pump, valve, log=None):
    """Close the valve, then stop a pump the drain started."""
    with _LOCK:
        ours = _OWNER["drain"]
        _end(None, force=True)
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
        _persist()
    try:
        if seen != now_n:
            if log:
                log("drain ended: the pump was switched since the drain started "
                    "it, so it is left as it is")
            return False
        if not pump_on():
            return False
        runs, until = _program_runs(log)
        if runs:
            if log:
                log(f"drain ended: the pump is left on, because the panel's own "
                    f"program runs it now, {until}")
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


def pump_went_off(guard, set_pump, close, clock=time.time, log=None,
                  heating=lambda: False):
    """The change watcher saw the panel report the pump stopped. If a drain is
    open, keep it moving water or close it (the module docstring says which).
    `close(by)` closes the drain as a command. Never raises: it runs on its
    own thread. Returns "restarted", "closed" or None."""
    with _LOCK:
        a = dict(_ACTIVE)
        if not a["drain"] or a["until"] is None or a["until"] - clock() < END_MARGIN_S:
            return None
        if _SWITCHES["n"] != a["switches"]:
            why = "poolhound switched the pump off"
        elif a["restarted"]:
            why = "the pump was stopped at the panel a second time"
        else:
            why = None
            _ACTIVE["restarted"] = True
            _persist()
    try:
        if why is None:
            try:
                ok, detail, _ = _press(1, a["by"], guard, set_pump, heating)
            except C.Refused as e:
                ok, detail = False, str(e)
            if ok:
                with _LOCK:
                    if _ACTIVE["drain"] == a["drain"]:
                        # The drain's now: its end switches it off again.
                        _OWNER["drain"], _OWNER["switches"] = a["drain"], _SWITCHES["n"]
                        _persist()
                if log:
                    log("drain: the panel stopped the pump mid-drain, so it was started "
                        "again, and goes off when the drain ends")
                return "restarted"
            why = f"the pump could not be started again ({detail})"
        if log:
            log(f"drain: {why} mid-drain, so the drain is closed: it moves no water "
                "without the pump")
        close(a["by"])
        return "closed"
    except Exception as e:                               # noqa: BLE001
        if log:
            log(f"drain: the pump stopped mid-drain and nothing could be done "
                f"({type(e).__name__}); the valve still shuts on its own timer")
        return None


def _persist():
    """Locked by the caller. Write the drain's state where a restart finds it,
    or remove it when there is none. Atomic, and never raises: the drain has
    already moved, and a bookkeeping failure must not be reported as a failed
    command -- but it is logged, since a restart would then forget the drain."""
    if not STATE:
        return
    try:
        if not _ACTIVE["drain"] and not _OWNER["drain"]:
            try:
                os.remove(STATE)
            except FileNotFoundError:
                pass
            return
        os.makedirs(os.path.dirname(STATE), exist_ok=True)
        tmp = f"{STATE}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"drain": _ACTIVE["drain"], "by": _ACTIVE["by"],
                       "until": _ACTIVE["until"], "restarted": _ACTIVE["restarted"],
                       "owner": _OWNER["drain"]}, f)
        os.replace(tmp, STATE)
    except Exception as e:                               # noqa: BLE001
        _say(f"could not persist the drain's state ({type(e).__name__}): a restart "
             "would forget the drain")


_LOG = [None]


def _say(msg):
    if _LOG[0]:
        _LOG[0](msg)


def restore(guard, pump_on, set_pump, later, clock=time.time, log=None):
    """agent.main(), before any command runs: read back a drain that was open
    when the agent stopped, and re-arm its end. `later(delay, fn)` is
    havalve's timer. Returns when the valve's timer shuts it (epoch seconds)
    while it is still open, else None. Never raises: the agent is the pool's
    only sampler, and a drain is not worth trading it for."""
    _LOG[0] = log
    if not STATE:
        return None
    try:
        with open(STATE, encoding="utf-8") as f:
            saved = json.load(f)
    except FileNotFoundError:
        return None
    except Exception as e:                               # noqa: BLE001
        _say(f"drain state unreadable ({type(e).__name__}); no drain restored")
        return None
    try:
        now = clock()
        drain = saved.get("drain")
        owner = saved.get("owner")
        until = saved.get("until")
        until = float(until) if until is not None else None
        drain = str(drain) if drain else None
        owner = str(owner) if owner else None
        by = saved.get("by")
        by = by if isinstance(by, str) else None
        # A drain can be open no longer than its ceiling; an end beyond that is
        # a clock that went backwards, and believing it would hold the pump.
        if until is not None and until > now + C.DRAIN_MAX_MIN * 60 + 60:
            _say("drain state ends further ahead than any drain can run "
                 "(the clock moved?); no drain restored")
            until = None
        if until is None or not (drain or owner):
            with _LOCK:
                _OWNER["drain"], _OWNER["switches"] = None, None
                _end(None, force=True)
            return None
        ident = drain or owner
        with _LOCK:
            n = _SWITCHES["n"]
            _ACTIVE.update(drain=drain, by=by, until=until, switches=n,
                           restarted=bool(saved.get("restarted")))
            _OWNER["drain"], _OWNER["switches"] = (owner, n) if owner else (None, None)
            _persist()

        def end():
            with _LOCK:
                _end(ident)
            # By id, not by `owner`: pump_went_off() may make this drain the
            # pump's owner after the restore.
            finish(ident, by, guard, pump_on, set_pump, log)

        left = until - now
        if left > 0:
            later(left, end)
            _say(f"drain restored: open for {left / 60:.0f} more min"
                 + ("; the pump it started goes off at its end" if owner else ""))
            return until
        if owner and -left > RESTORE_LATE_S:
            with _LOCK:
                _OWNER["drain"], _OWNER["switches"] = None, None
                _end(ident, force=True)
            _say(f"drain ended {-left / 60:.0f} min ago while the agent was down; "
                 "the pump it started is left as it is, since it may be somebody "
                 "else's by now")
            return None
        _say("drain ended while the agent was down; finishing it now")
        end()
        return None
    except Exception as e:                               # noqa: BLE001
        _say(f"drain state malformed ({type(e).__name__}); no drain restored")
        with _LOCK:
            _OWNER["drain"], _OWNER["switches"] = None, None
            _end(None, force=True)
        return None
