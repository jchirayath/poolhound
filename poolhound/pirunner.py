"""The Pi runs the scenes and the schedules, and keeps them in step with the server.

docs/LOCAL-AND-SYNC.md is the design. In short: the Pi is the ONE runner, so a
schedule fires when the internet or the server is down and can never fire
twice; poolhound local edits the same scenes and schedules the web app does;
and the two copies are merged, last update wins, only when one of them
changed.

THE SAME CODE AS THE SERVER. Nothing here re-implements a rule. scenes.py
validates and orders a scene, schedule.py decides when a schedule is due, what
is missed, what an automatic off is and when to give up on one; this module
gives them what they need on the Pi:

  issue     a command, run here: validated, through the Guard (cooldowns,
            rate limit, ids), to AqualinkD -- the path a command from the
            server takes -- then schedule.note_command() for its automatic off
  samples   the panel as it is NOW, read every tick, in the server's sample
            shape, plus when each watched device came on (kept on the card,
            written only when that changes), for the household max-on
  storage   /var/lib/poolhound (POOLHOUND_DATA): scenes.json, schedules.json,
            the settings the server sent. Written only when something changed.

WHAT IT DOES NOT DO. It has no access list: the server withdraws a schedule
whose author lost the right, and that arrives here as a deletion. It cannot
send mail: what needs telling is in the history, which the server mails and
poolhound local shows.

STDLIB ONLY, like the agent that imports it.
"""
import datetime as dt
import json
import os
import threading
import time

from . import commands as C, scenes as SC, schedule as S, sync as SY, syncdefs as SD
from .httpread import JSON_CAP, read_capped

SETTINGS = "pi_settings.json"
ON_SINCE = "pi_on_since.json"
LOCAL_DOOR = "door:pool.html"
SYNC_RETRY_S = (30, 60, 120, 300, 600)

# WAKE, PRESS, READ BACK -- for what the Pi runs on its own. With the panel's
# sleep mode on, the FIRST command after a sleep is routinely lost while
# AqualinkD still answers 200 (measured from poolhound local; the daemon logs
# "didn't find a requested menu"). A press from the app has a person and a
# "pending" on the page to notice; a schedule at 19:00 has nobody. So a read
# wakes the panel first, and the result is what the panel REPORTS afterwards,
# never the 200. A failure here is reported, not hidden. The timings are
# poolhound local's, measured on this panel.
#
# ONE MORE PRESS, FOR AN AUX SWITCH IN A SCENE, AND NOTHING ELSE. The PD-6
# switches a circuit by walking the handheld's equipment menu, and a press near
# the end of a run of them is sometimes lost: PartyOn at 19:00 on 2026-12-10
# lit the pump, the pool light and the sheer, and the spa light -- fourth in a
# row, furthest down the menu -- never came on (and a spa light off was lost the
# same way on 12-07). A light pressed twice is a light; so `RETRY_ONCE` is the
# Aux circuits and a second press is made only when the panel's own reading
# said the first did not take. Heaters, the spa and the pump are not retried:
# the Guard's cooldowns stand between a retry and a short-cycled heater, and a
# second press inside one would be refused under a reason that hides the real
# one. Both presses are recorded; the scene still stops if the second fails.
WAKE_S = 5
# A DRAIN WAITS FOR A RESTING PUMP rather than being refused (drainpump.py).
# Up to this long: the pump's cooldown, or its longer one with a heater
# enabled. The wait is OUTSIDE the runner's lock, so an "everything off" is
# never held behind it -- and cancels it, through the epoch.
DRAIN_REST_MAX_S = 330
REST_MARGIN_S = 2
# POOLHOUND LOCAL'S DRAIN IS CAPPED PER DAY. The page needs no sign-in -- the
# house network is trusted with every circuit, the spa heater included -- but
# the server lets only an admin drain, and one run is at most DRAIN_MAX_MIN.
# Repeated opens from the house network stop at this many minutes in a day
# (the Pi's local day). Kept in /run beside the Guard's state, so the agent
# restarting -- every deploy, every watchdog kill -- does not hand the day's
# minutes back; tmpfs, because nothing writes to this Pi's card. A file that
# is there and cannot be read refuses the open: a cap read as zero is no cap.
# THE FLOOR, AND THE RAIN ABOVE IT: past these minutes the page may drain what
# the server says the rain since the last drain warrants (water.
# rain_allowance_min, through hameters), and the day keeps the largest figure
# it was told -- a drain resets "since the last drain", and must not shrink
# the day it was opened on. The rain is ended days only, so a storm counts
# from the day after it falls: the household chose 240 here on 2026-12-29
# knowing that, with the app, signed in, uncapped for the day of a storm.
LOCAL_DRAIN_DAY_MIN = 240
_LOCAL_DRAIN_DAY_LOCK = threading.Lock()
LOCAL_DRAIN_STATE = os.path.join("/run/poolhound" if os.path.isdir("/run") else "/tmp/poolhound",
                                 "local-drain.json")


def _drain_day_read(path):
    """(day, minutes used, minutes allowed); ("", 0, 0) when there is no file.
    Raises if it is unreadable. A file from before the allowance has none."""
    if not os.path.exists(path):
        return "", 0, 0
    with open(path, encoding="utf-8") as f:
        d = json.load(f)
    day, used, allow = str(d["day"]), int(d["minutes"]), int(d.get("allow") or 0)
    if used < 0 or allow < 0:
        raise ValueError("negative minutes")
    return day, used, allow


def _drain_day_write(path, day, used, allow=0):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump({"day": day, "minutes": used, "allow": allow}, f)
    os.replace(tmp, path)


def drain_day_now(path=None, now=None):
    """(minutes allowed today, minutes asked for today) for the page; None if
    the day file cannot be read, which the open itself then refuses."""
    today = (now or dt.datetime.now()).date().isoformat()
    try:
        with _LOCAL_DRAIN_DAY_LOCK:
            day, used, allow = _drain_day_read(path or LOCAL_DRAIN_STATE)
    except Exception:                                    # noqa: BLE001
        return None
    return drain_day_allowed(today, day, allow), (used if day == today else 0)


def drain_day_allowed(day, saved_day, saved_allow):
    """The day's cap: the floor, or the largest rain figure heard that day."""
    from . import hameters
    heard = hameters.rain_allowance(day)
    kept = saved_allow if saved_day == day else 0
    return max(LOCAL_DRAIN_DAY_MIN, heard, kept)
SETTLE_S = 14
SETTLE_SLOW_S = 45
SETPOINT_SETTLE_S = 20
SLOW = ("Spa", "Spa_Heater", "Pool_Heater")


def _retry_once(step):
    """True for a scene step worth a second press when the panel ignored the
    first: switching an Aux circuit (a light, the sheer) on or off."""
    return step.get("action") == "set" and str(step.get("device", "")).startswith("Aux_")


def _data():
    return os.environ.get("POOLHOUND_DATA") or "/var/lib/poolhound"


def _read_json(name, default):
    try:
        with open(os.path.join(_data(), name), encoding="utf-8") as f:
            v = json.load(f)
        return v if isinstance(v, type(default)) else default
    except (OSError, ValueError):
        return default


def _write_json(name, obj):
    """Atomic, and only called when the content changed."""
    from . import locking
    locking.replace_atomically(os.path.join(_data(), name), lambda f: json.dump(obj, f))


_EMAIL = __import__("re").compile(r"[^\s@,;()]+@[^\s@,;()]+")


def _door(by):
    """Which way a change came, never who made it."""
    by = str(by or "")
    if by in ("schedule", "auto-off"):
        return by
    if by.startswith("door:"):
        return "poolhound local"
    return "poolhound app" if by else ""


def _source(by):
    return {"poolhound local": "poolhound local", "schedule": "a schedule",
            "auto-off": "an automatic off"}.get(_door(by), "poolhound app")


class Runner:
    def __init__(self, execute, guard, read_sample, server=None, log=print,
                 record=None, after_ok=None, sleep=time.sleep, drain_rest=None):
        """`record(cmd, result, source)` adds the activity row; `after_ok(cmd)`
        reads the panel back and pushes it; `drain_rest(cmd)` is how many
        seconds a drain open must wait for the pump (drainpump.rest_s). All
        the agent's, injected."""
        self.drain_rest = drain_rest
        # EVERY DRAIN PRESS ADVANCES THIS, so an open waiting for the pump to
        # rest is refused when it resumes if anything about the drain was
        # pressed meanwhile -- a close, or another open.
        self.drain_gen = 0
        self._drain_gen_lock = threading.Lock()
        # The outcome of an open that waited, for the server: its first ack
        # said only that it was waiting. agent.main sets it to a second ack.
        self.after_deferred = None
        self.execute, self.guard, self.read_sample = execute, guard, read_sample
        self.server, self.log = server, log
        self.record, self.after_ok, self.sleep = record, after_ok, sleep
        self.lock = threading.Lock()           # one command at a time, from anywhere
        self.wake = threading.Event()          # something changed: sync
        self.stop = threading.Event()
        # EVERYTHING OFF CANCELS WHAT IS UNDER WAY. Bumped the moment an
        # all_off arrives, before it waits for the lock; a scene or a tick that
        # began under an older epoch sends no further ON. Without it a scene
        # half-way through -- pump, then the spa, then the heater -- carried on
        # after "everything off" and lit the spa again.
        self.epoch = 0
        self._epoch_lock = threading.Lock()
        self._tick_epoch = None
        self._failing = False
        self._cfg = (None, {})
        self.health = {"started": None, "last_tick": None, "ticks": 0, "errors": 0,
                       "last_error": None, "last_sync": None, "sync_error": None}
        os.makedirs(_data(), exist_ok=True)
        os.environ.setdefault("POOLHOUND_DATA", _data())

    # ------------------------------------------------------------ settings
    def cfg(self):
        """The settings the server last sent (circuit names, auto-off and
        max-on hours), or {} -- the built-in defaults -- on a Pi without one.

        READ AGAIN ONLY WHEN THE FILE CHANGED. One command asked for it four or
        five times, each an open and a parse on the SD card's filesystem. Keyed
        on inode, size and mtime: the file is only ever replaced atomically, so
        a new copy is a new inode. A deep copy each time, so no caller can edit
        what the next one reads.
        """
        import copy
        try:
            st = os.stat(os.path.join(_data(), SETTINGS))
            key = (st.st_ino, st.st_size, st.st_mtime_ns)
        except OSError:
            key = None
        if key is None:
            return {}
        if self._cfg[0] != key:
            self._cfg = (key, _read_json(SETTINGS, {}))
        return copy.deepcopy(self._cfg[1])

    # ------------------------------------------------------------ commands
    def _took(self, cmd):
        """True/False when the panel now reports what `cmd` asked; None when
        it reports nothing for that device (Aux 4 and 5 have no state)."""
        try:
            row = {k: ("" if v is None else str(v)) for k, v in self.read_sample().items()}
        except Exception:                                     # noqa: BLE001
            return False
        return S.panel_agrees(cmd, [(S.utcnow(), row)])

    def everything_off(self):
        """Mark that an all_off is on its way: whatever began before it sends
        no further ON. Returns the new epoch."""
        with self._epoch_lock:
            self.epoch += 1
            return self.epoch

    def _cancelled(self, cmd, epoch):
        """True when `cmd` would switch something ON after an all_off that
        arrived since `epoch` was taken. An OFF is never cancelled."""
        return (epoch is not None and self.epoch != epoch
                and cmd.get("action") != "all_off" and not C.is_off(cmd))

    def cancel_waiting_drain(self):
        """Advance the drain generation, so an open pressed before now is not
        opened. Every drain press calls it; a Close turned away because one
        is already under way calls it too. Returns the new generation."""
        with self._drain_gen_lock:
            self.drain_gen += 1
            return self.drain_gen

    def _rest(self, cmd):
        """Seconds this drain open must wait for a resting pump, or 0."""
        if not (self.drain_rest and cmd.get("action") == "drain" and cmd.get("value")):
            return 0.0
        try:
            w = float(self.drain_rest(cmd) or 0)
        except Exception:                                     # noqa: BLE001
            return 0.0
        return w if 0 < w <= DRAIN_REST_MAX_S else 0.0

    def run_command(self, cmd, by=None, verify=False, epoch=None,
                    rest_inline=False, on_rest=None, _rested=None):
        """One validated command, here and now. The path every press takes on
        the Pi: from the server's stream, from a scene, from a schedule.
        `verify` -- for what the Pi runs by itself -- wakes the panel first and
        judges by the panel's own report afterwards (WAKE_S). `epoch` -- from
        a scene or a tick -- is refused if "everything off" came since.

        THE LOCK IS HELD FOR THE PRESS AND NOTHING ELSE. It used to be held
        through the wake and the settle as well -- up to a minute a step -- so
        a ten-step scene blocked the server's command stream past
        agent.LINK_STALE_S and the systemd watchdog killed the agent
        mid-scene, and an "everything off" from the app waited behind the very
        scene it was meant to stop. The sleeps are outside it now.
        """
        if cmd.get("action") == "all_off":
            self.everything_off()
        # Taken FIRST, before anything is asked of the panel, so an
        # "everything off" from here on cancels a wait.
        ep = self.epoch if epoch is None else epoch
        gen = _rested
        if cmd.get("action") == "drain" and _rested is None:
            gen = self.cancel_waiting_drain()
        w = 0.0 if _rested is not None else self._rest(cmd)
        if w:
            wait = w + REST_MARGIN_S
            note = (f"the pump stopped moments ago and rests before it is started "
                    f"again, so the drain opens in about {wait:.0f} s")
            self.log(f"drain waits {wait:.0f} s for the pump to rest")
            if on_rest:
                on_rest(wait)
            if rest_inline:
                # poolhound local: already on a thread of its own, and its
                # caller wants the outcome, not the wait.
                self.sleep(wait)
                return self.run_command(cmd, by, verify, ep, _rested=gen)

            def later():
                self.sleep(wait)
                result = self.run_command(cmd, by, verify, ep, _rested=gen)
                if self.after_deferred:
                    try:
                        self.after_deferred(cmd, result)
                    except Exception as e:                    # noqa: BLE001
                        self.log(f"  the waited drain's outcome was not sent: "
                                 f"{type(e).__name__}")
            threading.Thread(target=later, daemon=True, name="poolhound-drain-rest").start()
            # NOT a result: nothing has moved. The open's own outcome is
            # recorded when it runs.
            return {"ok": True, "pending": True, "deferred_s": round(wait), "detail": note}
        if verify and not self._cancelled(cmd, epoch):
            try:
                self.read_sample()                        # wake the panel
            except Exception:                             # noqa: BLE001
                pass
            self.sleep(WAKE_S)
        sent = False
        with self.lock:
            try:
                if self._cancelled(cmd, epoch):
                    raise C.Refused("everything was switched off while this was "
                                    "waiting, so it was not sent")
                # EVERY OPEN, not only one that waited: an open and a close
                # pressed together race for the lock, and the open must not
                # win over a close pressed after it.
                opening = cmd.get("action") == "drain" and cmd.get("value")
                if opening and self._cancelled(cmd, ep):
                    raise C.Refused("everything was switched off while this was "
                                    "waiting, so it was not sent")
                if opening and gen is not None and self.drain_gen != gen:
                    raise C.Refused("the drain was pressed again while this open "
                                    "waited for the pump, so it was not opened")
                result = self.execute(cmd, self.guard)
                sent = bool(result.get("ok"))
            except C.Refused as e:
                result = {"ok": False, "refused": str(e)}
            except Exception as e:                            # noqa: BLE001
                result = {"ok": False, "error": f"{type(e).__name__}: {e}"}
        if verify and sent and cmd.get("action") in ("set", "heat", "setpoint"):
            self.sleep(SETPOINT_SETTLE_S if cmd["action"] == "setpoint" else
                       SETTLE_SLOW_S if cmd.get("device") in SLOW else SETTLE_S)
            if self._took(cmd) is False:
                result = {"ok": False, "detail": result.get("detail"), "unchanged": True,
                          "error": "AqualinkD accepted it but the panel did not "
                                   "change; the panel may have been asleep"}
        if self.record:
            self.record(cmd, result, _source(by or cmd.get("by")))
        # The owner's name for the circuit, as the alert and the page use it:
        # "Aux 3 on" in the journal beside "Spa light on" in the email made
        # two records of one press that a reader had to translate between.
        try:
            what = C.describe(cmd, self.cfg())
        except Exception:                                     # noqa: BLE001
            what = C.describe(cmd)
        self.log(f"ran {what} for {_door(by or cmd.get('by')) or 'nobody'}: "
                 f"{'ok' if result.get('ok') else result.get('refused') or result.get('error')}")
        if result.get("ok") and self.after_ok:
            self.after_ok(cmd)
        # AN OFF THAT DID NOT TAKE IS SAID, AND TRIED AGAIN. Not a refusal
        # (the Pi chose not to send it, and says why at once), and not the
        # scheduler's own, which tick() reports and retries itself.
        if not result.get("ok") and not result.get("refused"):
            try:
                if S.failed_off(cmd, by or cmd.get("by") or "",
                                result.get("error") or str(result.get("detail") or "no answer"),
                                failed=result.get("failed")):
                    self.wake.set()               # the server sends the alert
            except Exception as e:                            # noqa: BLE001
                self.log(f"  failed off not recorded: {type(e).__name__}: {e}")
        # THE AUTOMATIC OFF IS RECORDED FOR WHAT WAS SENT, not only for what the
        # read-back confirmed. A heater slower than the settle time, reported
        # "did not change", may still light a minute later -- and then nothing
        # would switch it off. An off for something already off is harmless:
        # the scheduler finds it off and sends nothing.
        if sent and cmd.get("action") in ("set", "setpoint", "heat"):
            try:
                S._CFG["cfg"] = self.cfg()
                S.note_command(cmd, by or cmd.get("by") or "", cmd.get("off_after_h"), self.cfg())
                self.wake.set()
            except Exception as e:                            # noqa: BLE001
                self.log(f"  automatic off not recorded: {type(e).__name__}: {e}")
                result["schedule_error"] = f"the automatic off could not be recorded: {e}"
        return result

    def run_scene(self, sid, by, epoch=None):
        """A scene's steps in the safe order, stopping at the first that does
        not take. "Then off after" rides on each ON step but the pump."""
        scene = SC.get(self.cfg(), str(sid or "")[:16])
        if scene is None:
            return {"ok": False, "error": "no such scene — it may have been deleted"}
        off = scene.get("off_after_h")
        offs = SC.off_steps(scene["steps"]) if off else []
        ran = []
        # Taken once, at the start (or by the tick that runs it): an
        # "everything off" from anywhere after this stops the scene.
        epoch = self.epoch if epoch is None else epoch
        for st in sorted(scene["steps"], key=SC.order_key):
            extra = off if st["device"] in offs and st["action"] != "setpoint" else None
            cmd = C.new_command(st["action"], st["device"], st["value"], by, extra)
            r = self.run_command(cmd, by, verify=True, epoch=epoch)
            if not r.get("ok") and r.get("unchanged") and _retry_once(st):
                self.log(f"  {C.describe(st, self.cfg())} did not take; pressing it once more")
                # A new command, so a new id: the Guard refuses a repeated id as a replay.
                cmd = C.new_command(st["action"], st["device"], st["value"], by, extra)
                r = self.run_command(cmd, by, verify=True, epoch=epoch)
            if not r.get("ok"):
                why = r.get("refused") or r.get("error") or "refused"
                return {"ok": False, "ran": ran, "scene": scene["name"],
                        "error": f"stopped at {C.describe(st, self.cfg())}: {why}"}
            ran.append(C.describe(st, self.cfg()))
        return {"ok": True, "ran": ran, "scene": scene["name"], "off_after_h": off}

    def stop_scene(self, sid, by):
        """Undo a scene: the off for each thing it switched on, heaters first
        and the pump last, never the pump while a heater is still on
        (scenes.run_stop). An off is never cancelled by an epoch, so none is
        passed."""
        scene = SC.get(self.cfg(), str(sid or "")[:16])
        if scene is None:
            return {"ok": False, "error": "no such scene — it may have been deleted"}

        def press(off):
            cmd = C.new_command(off["action"], off["device"], off["value"], by)
            r = self.run_command(cmd, by, verify=True)
            return bool(r.get("ok")), r.get("refused") or r.get("error")
        done, failed = SC.run_stop(scene, press)
        out = {"ok": not failed, "scene": scene["name"],
               "ran": [C.describe(o, self.cfg()) for o in done]}
        if failed:
            out["error"] = "not stopped: " + "; ".join(
                f"{C.describe(o, self.cfg())}: {w}" for o, w in failed)
        return out

    def issue(self, cmd, by, cfg, off_after_h=None):
        """schedule.tick()'s issue(): the shape server.command() answers in."""
        if cmd.get("action") == "scene":
            r = self.run_scene(cmd.get("device"), by, epoch=self._tick_epoch)
        elif cmd.get("action") == "scene_stop":
            # Offs only, so no epoch: an "everything off" never cancels an off.
            r = self.stop_scene(cmd.get("device"), by)
        else:
            r = self.run_command(C.new_command(cmd["action"], cmd["device"], cmd["value"],
                                               by, off_after_h), by, verify=True,
                                 epoch=self._tick_epoch)
        return {"what": S._what(cmd), "result": r, "pending": False}, None

    # ------------------------------------------------------------ the panel
    def samples(self, now):
        """[(time, row)], oldest first: when each watched device came on, then
        the panel now. What schedule.on_since() and panel_agrees() read."""
        row = {k: ("" if v is None else str(v)) for k, v in self.read_sample().items()}
        since = _read_json(ON_SINCE, {})
        changed = False
        for dev in list(S.max_on_hours(self.cfg())) + list(C.HEATERS) + ["Spa"]:
            col = C.state_column(dev)
            if not col:
                continue
            if row.get(col) == "1":
                if dev not in since:
                    since[dev] = S._iso(now)
                    changed = True
            elif row.get(col) == "0" and dev in since:
                del since[dev]
                changed = True
        if changed:
            _write_json(ON_SINCE, since)
        out = []
        for dev, t in since.items():
            col, at = C.state_column(dev), S._parse(t)
            if col and at and at < now:
                out.append((at, {col: "1"}))
        out.sort(key=lambda p: p[0])
        return out + [(now, row)]

    # ------------------------------------------------------------ the runner
    def tick(self, now=None):
        now = now or S.utcnow()
        cfg = self.cfg()
        S._CFG["cfg"] = cfg
        before = S.runtime_fp(S.export()[1])
        self._tick_epoch = self.epoch
        try:
            did = S.tick(cfg=cfg, now=now, issue=self.issue, samples=self.samples(now),
                         authority=lambda who: (True, "operate", "operate"),
                         keep_alive=False, notify=lambda **k: False)
        finally:
            self._tick_epoch = None
        if did or S.runtime_fp(S.export()[1]) != before:
            self.wake.set()
        return did

    def loop(self):
        self.health["started"] = S._iso(S.utcnow())
        while not self.stop.is_set():
            try:
                for d in self.tick():
                    self.log(f"schedule: {d[0]} {d[1]}")
                if self._failing:
                    self._failing = False
                    self.log("schedule tick recovered")
            except Exception as e:                            # noqa: BLE001
                self.health["errors"] += 1
                self.health["last_error"] = f"{type(e).__name__}: {e}"[:300]
                # ONCE PER EPISODE. With AqualinkD down every tick fails, every
                # twenty seconds, into a journal on the SD card. The count and
                # the last error stay in `health` for the page.
                if not self._failing:
                    self._failing = True
                    self.log(f"schedule tick failed: {self.health['last_error']} "
                             f"(said once; the next line is when it recovers)")
            finally:
                self.health["last_tick"] = S._iso(S.utcnow())
                self.health["ticks"] += 1
            self.stop.wait(S.TICK_S)

    # ------------------------------------------------------------ the sync
    def defs(self):
        return SY.local_defs(self.cfg())

    def sync_once(self):
        """One exchange. True if both sides now hold the same."""
        if self.server is None:
            return True
        defs = self.defs()
        _, runtime = S.export()
        ask = {"defs_fp": SY.defs_fp(defs), "runtime_fp": S.runtime_fp(runtime)}
        with self.server._req("/api/agent/sync", ask, "POST", 20) as r:
            ans = json.loads(read_capped(r, JSON_CAP, "the server's sync reply") or b"{}")
        if ans.get("same"):
            return True
        with self.server._req("/api/agent/sync", {"defs": defs, "runtime": runtime},
                              "POST", 30) as r:
            ans = json.loads(read_capped(r, JSON_CAP, "the server's sync reply") or b"{}")
        merged, _ = SY.clean_incoming(ans.get("defs"), self.cfg())
        merged = SD.merge(self.defs(), merged)
        settings = ans.get("settings") if isinstance(ans.get("settings"), dict) else None
        if settings is not None and settings != self.cfg():
            _write_json(SETTINGS, settings)
        changed = SY.install(merged, self.cfg())
        if S.adopt_autooffs(ans.get("handover")):
            changed = True
            self.log("took over the server's pending automatic offs")
        if changed:
            self.log("sync: brought the server's changes here")
        return True

    def sync_loop(self):
        """Sync at start, then whenever something changed here or the server
        says it changed there. A failure is retried with backoff while
        anything is left unsent."""
        tries = 0
        self.wake.set()
        while not self.stop.is_set():
            self.wake.wait()
            if self.stop.is_set():
                return
            self.wake.clear()
            try:
                self.sync_once()
                self.health["last_sync"], self.health["sync_error"] = S._iso(S.utcnow()), None
                tries = 0
            except Exception as e:                            # noqa: BLE001
                self.health["sync_error"] = f"{type(e).__name__}: {e}"[:200]
                delay = SYNC_RETRY_S[min(tries, len(SYNC_RETRY_S) - 1)]
                tries += 1
                self.log(f"sync failed ({self.health['sync_error']}); again in {delay}s")
                if self.stop.wait(delay):
                    return
                self.wake.set()

    def start(self):
        threading.Thread(target=self.loop, daemon=True, name="poolhound-runner").start()
        if self.server is not None:
            threading.Thread(target=self.sync_loop, daemon=True, name="poolhound-sync").start()

    # ------------------------------------------------------------ poolhound local
    def view(self):
        """Everything poolhound local shows, in one answer.

        NEVER WHO. This is served to the house network unauthenticated, like
        the activity list, and a schedule made on the server carries the
        signed-in address of whoever made it. Every `by` is reduced to which
        door it came through, and an address anywhere in a history line is
        taken out. The Pi keeps the real value: the server needs it to
        re-check that person's permission.
        """
        cfg = self.cfg()
        S._CFG["cfg"] = cfg
        sch = S.listing(cfg)
        # Which scenes are on, from the panel as it reads now. Unreadable, the
        # page offers both Run and Stop rather than guess.
        try:
            now = S.utcnow()
            panel = [(now, {k: ("" if v is None else str(v))
                            for k, v in self.read_sample().items()})]
        except Exception:                                     # noqa: BLE001
            panel = []
        sc = SC.listing(cfg, panel)
        for row in sch["schedules"] + sch["autooffs"] + sch["history"] + sc["scenes"]:
            if "by" in row:
                row["by"] = _door(row.get("by"))
            if isinstance(row.get("detail"), str):
                row["detail"] = _EMAIL.sub("someone", row["detail"])
        sch.pop("scheduler", None)             # the server thread's; not running here
        return {"scenes": sc, "schedules": sch, "devices": C.catalogue(cfg),
                "health": dict(self.health), "connected": self.server is not None}

    def local_setpoint(self, body):
        """poolhound local's Set: the command the app would send. (cmd, None)
        or (None, why).

        Checked HERE, before anything is pressed, so a value out of range or a
        cooldown still running is said at once rather than discovered in the
        activity list a minute later. The press itself is run_command(), with
        verify, on a thread the agent starts: the same validation, cooldowns,
        read-back and activity record as a press from the app. The house
        network can already PUT to AqualinkD with none of those, so this adds
        no reach; it gives the page the app's rules.
        """
        try:
            cmd = C.validate(C.new_command("setpoint", body.get("device"),
                                           body.get("value"), LOCAL_DOOR))
            if self.guard is not None:
                self.guard.check(cmd)
        except C.Refused as e:
            return None, str(e)
        return cmd, None

    def local_press(self, body):
        """poolhound local's On or Off for one circuit, as the app's press:
        (cmd, None), (None, why), or (None, None) for a circuit the app does
        not switch (the solar valve is the panel's), which the page then
        presses at AqualinkD itself, as it always did.

        THE PAGE USED TO PUT EVERY PRESS STRAIGHT TO AQUALINKD, so a heater
        switched there skipped the Guard -- the cooldown that stops a gas
        heater short-cycling -- and the "then off after" the app sets on every
        heater. Through here it gets both: an ON carries the app's own default
        off after for that device ([schedule.auto_off]), shown on the page's
        Switch off later list, where it can be cancelled like any other.
        """
        dev = body.get("device")
        if not isinstance(dev, str) or (dev not in C.SWITCHES and dev not in C.HEATERS):
            return None, None
        try:
            value = int(body.get("value"))
        except (TypeError, ValueError):
            return None, "a circuit is switched with 0 or 1"
        off_after = None
        if value == 1:
            h = S.auto_off_hours(self.cfg()).get(dev)
            off_after = h if h in C.OFF_AFTER_CHOICES else None
        try:
            cmd = C.validate(C.new_command("heat" if dev in C.HEATERS else "set",
                                           dev, value, LOCAL_DOOR, off_after))
            if self.guard is not None:
                self.guard.check(cmd)
        except C.Refused as e:
            return None, str(e)
        return cmd, None

    def local_all_off(self):
        """poolhound local's Everything off: the app's all_off, by the page's
        door. Returns the command for the agent to run on a thread.

        "Everything off" is marked HERE, before the agent's thread starts and
        before any lock is waited on, so a scene under way sends no further
        ON from this moment -- the same epoch an all_off from the app bumps.
        The presses are execute()'s all_off: heaters first, the pump last,
        every circuit attempted and each failure reported, never "done" over
        a pump still running."""
        cmd = C.validate(C.new_command("all_off", None, None, LOCAL_DOOR))
        self.everything_off()
        return cmd

    def local_drain(self, body, now=None):
        """poolhound local's Pool drain: open for N minutes, or 0 to close.
        (cmd, None) or (None, why), checked here so a refusal is said at once.
        The press is run_command() on a thread, so it is execute()'s drain --
        the valve's own timer set and read back, the pump started first when
        it is off (drainpump.py) -- exactly as a drain from the app."""
        try:
            m = body.get("minutes")
            cmd = C.validate(C.new_command("drain", C.DRAIN_DEVICE, m, LOCAL_DOOR))
            if self.guard is not None:
                self.guard.check(cmd)
        except C.Refused as e:
            return None, str(e)
        if cmd["value"]:
            today = (now or dt.datetime.now()).date().isoformat()
            path = getattr(self, "drain_state", LOCAL_DRAIN_STATE)
            # Not self.lock: that one is held through a whole press.
            with _LOCAL_DRAIN_DAY_LOCK:
                try:
                    day, used, allow = _drain_day_read(path)
                except Exception as e:                        # noqa: BLE001
                    return None, (f"the Pi cannot read today's drain minutes "
                                  f"({type(e).__name__}), so poolhound local will not open "
                                  "the drain. The poolhound app can, signed in as an admin.")
                cap = drain_day_allowed(today, day, allow)
                used = used if day == today else 0
                if used + cmd["value"] > cap:
                    left = max(0, cap - used)
                    rain = (" (more than its usual "
                            f"{LOCAL_DRAIN_DAY_MIN}, for the rain since the last drain)"
                            if cap > LOCAL_DRAIN_DAY_MIN else "")
                    return None, (f"poolhound local drains at most {cap} minutes today{rain}, "
                                  f"and {used} have been asked for"
                                  + (f": at most {left} more" if left else "")
                                  + ". The poolhound app can open it, signed in as an admin.")
                try:
                    _drain_day_write(path, today, used + cmd["value"], cap)
                except Exception as e:                        # noqa: BLE001
                    return None, (f"the Pi cannot record today's drain minutes "
                                  f"({type(e).__name__}), so poolhound local will not open "
                                  "the drain.")
                cmd["_day"] = today
        return cmd, None

    def local_drain_refund(self, cmd):
        """An open that was not carried out gives its minutes back."""
        if not cmd.get("value") or not cmd.get("_day"):
            return
        path = getattr(self, "drain_state", LOCAL_DRAIN_STATE)
        with _LOCAL_DRAIN_DAY_LOCK:
            try:
                day, used, allow = _drain_day_read(path)
                if day == cmd["_day"]:
                    _drain_day_write(path, day, max(0, used - cmd["value"]), allow)
            except Exception:                                 # noqa: BLE001
                pass                  # kept charged: the cautious direction

    def edit(self, what, body):
        """A change from poolhound local. (answer, None) or (None, why)."""
        cfg = self.cfg()
        S._CFG["cfg"] = cfg
        if what == "scene/save":
            r, err = SC.save(body, LOCAL_DOOR, cfg)
        elif what == "scene/delete":
            r, err = SC.delete(body, LOCAL_DOOR, cfg)
        elif what == "schedule/create":
            r, err = S.create(body, LOCAL_DOOR, cfg)
        elif what == "schedule/cancel":
            r, err = S.cancel(body, LOCAL_DOOR, cfg)
        elif what == "scene/run":
            r = self.run_scene(body.get("id"), LOCAL_DOOR)
            return r, None
        elif what == "scene/stop":
            return self.stop_scene(body.get("id"), LOCAL_DOOR), None
        else:
            return None, "no such action"
        if not err:
            self.wake.set()
        return r, err
