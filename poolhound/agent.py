#!/usr/bin/env python3
"""The agent that runs on the Raspberry Pi.

WHAT IT IS FOR
  the server holds the data and serves the pages; the panel is here. This bridges the
  two without anything reaching into the house:

    every 15 min   read AqualinkD on localhost, POST the sample up to the server
    continuously   hold one SSE connection open and wait to be told something

  Both directions are opened from here. Nothing is forwarded on the router and
  the server has no route in — it can only leave a note and wait for this to collect
  it.

WHY SSE AND NOT POLLING
  A command should arrive in under a second, and polling for that costs about
  140 MB a month at fifteen-second intervals. One held connection with a
  heartbeat costs around seven, and delivers immediately. The trade between
  frequency and cost only exists if you poll.

WHY IT WRITES NOTHING TO THE SD CARD
  Two cards have already died on this board through write wear, which is the
  entire reason data collection was on a Mac until now. So this keeps its state
  in /run, which is a tmpfs: executed command ids and cooldown timers live in
  RAM and are lost on reboot, which is correct — a command from before a reboot
  is far past its expiry anyway.

  SURVIVING THE PROCESS IS THE POINT, and for a long time this paragraph was
  describing something that did not happen. STATE_DIR was created at startup
  and never written to; Guard held the interlocks in process memory. So every
  `update-pi.sh` deploy restarted the service and cleared the gas heater's
  300s cooldown — the only thing between a double-press and short-cycling it —
  along with the record of which commands had already run. A file in /run is
  still RAM and still no write to the card; what it adds is that a restart
  reads it back.

WHY IT REFUSES THINGS the server HAS ALREADY APPROVED
  the server sits behind Entra, which authenticates people well and protects nothing
  if the host itself is taken. AqualinkD has no password at all. So every command
  is checked here against commands.py before the panel sees it, and the server's
  approval is necessary rather than sufficient.

STDLIB ONLY
  No pip install on a box whose storage is the fragile part.
"""
import argparse, datetime as dt, http.server, json, os, socket, ssl, sys, threading, time
import urllib.error, urllib.parse, urllib.request

from . import commands as C
from . import programs as P
from .httpread import JSON_CAP, read_capped, read_head

STATE_DIR = "/run/poolhound" if os.path.isdir("/run") else "/tmp/poolhound"
# The interlocks, across a RESTART but not across a reboot. See Guard.
GUARD_STATE = os.path.join(STATE_DIR, "guard.json")
AQUALINK = os.environ.get("POOLHOUND_AQUALINK", "http://127.0.0.1:8000")
SAMPLE_EVERY = 900
HEARTBEAT_TIMEOUT = 120        # no traffic for this long means the link is gone

# ------------------------------------------------- telling systemd it is well
# WHAT THE PING HAS TO MEAN, which is the whole of this design.
#
# MEASURED. After a reboot the Pi's DNS was not up, and this agent sat
# `active` for eight minutes logging "stream lost (URLError); retrying in 60s"
# while reaching nothing. systemctl said active, so poolhound-agent-ensure
# correctly did nothing: `is-active` answers "is there a process", and the
# process was fine. It was the only thing that was.
#
# So a watchdog ping sent on a timer would be worthless here — it would prove
# a thread is scheduled, which was never in doubt. The ping is withheld when
# the agent has had NO CONTACT WITH THE SERVER for LINK_STALE_S, and systemd
# then restarts it. A fresh process re-resolves DNS and opens a new socket,
# which is exactly what the stuck one could not do.
#
# TEN MINUTES, NOT TWO. A real server outage is not this agent's fault and
# restarting cannot fix it, so the threshold is well past any ordinary blip:
# the server sends stream heartbeats inside HEARTBEAT_TIMEOUT, and reconnect
# backoff tops out at 60s, so a healthy agent is never quiet for ten minutes.
# During a long outage this does churn one restart every few minutes. That is
# accepted deliberately, and it is only affordable because the command
# interlocks now survive a restart in /run — before that, this would have
# cleared the gas heater's cooldown every time it fired.
LINK_STALE_S = 600
WATCHDOG_PING_S = 30

_LINK = {"at": 0.0, "warned": False}


def link_alive():
    """The server said something to us just now."""
    _LINK["at"] = time.time()
    _LINK["warned"] = False


def link_age():
    """Seconds since the server last said anything, or None before the start."""
    return None if not _LINK["at"] else time.time() - _LINK["at"]


def sd_notify(state):
    """Send one datagram to systemd, if systemd is listening.

    Stdlib only, like the rest of this file -- no pip install on a board whose
    storage is the fragile part. A no-op without NOTIFY_SOCKET, which is the
    case when the agent is run by hand, so nothing here depends on systemd
    being the thing that started it.
    """
    addr = os.environ.get("NOTIFY_SOCKET")
    if not addr:
        return False
    # systemd uses the abstract namespace when the path begins with @, which
    # in Python is a leading NUL rather than the character itself.
    if addr.startswith("@"):
        addr = "\0" + addr[1:]
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.connect(addr)
            s.sendall(state.encode())
        return True
    except OSError:
        # Never fatal. A watchdog that can take the agent down by failing to
        # report is worse than no watchdog.
        return False


def systemd_watchdog(stop):
    """Ping while the link is alive; go quiet when it is not."""
    if not os.environ.get("NOTIFY_SOCKET"):
        return
    while not stop.is_set():
        age = link_age()
        if age is not None and age < LINK_STALE_S:
            sd_notify("WATCHDOG=1")
        elif not _LINK["warned"]:
            # ONCE PER EPISODE, not every thirty seconds: this writes to the
            # journal, the journal is on the card, and two cards have already
            # died here.
            _LINK["warned"] = True
            log(f"no contact with the server for {age:.0f}s — withholding the "
                f"systemd watchdog ping, so it will restart this agent")
        stop.wait(WATCHDOG_PING_S)

# WATCHING THE PANEL, WHICH IS A DIFFERENT JOB FROM SAMPLING IT.
#
# The heartbeat above pushes every fifteen minutes whatever is happening. That
# records the pool but not the EVENTS in it: on 2026-09-30 the pump ran a
# second block from 21:00 past midnight, and because the WaterGuru pod measured
# before that evening and not again until the next, a gradual overnight rise in
# free chlorine arrived on the page as a single unexplained step. The runtime
# was in the data; the moment it changed was not.
#
# AND THERE ARE SIX DOORS TO THIS PANEL. AqualinkD's own UI, poolhound local
# (the optional page on the Pi), aquapda_sim, aqmanager, the Jandy wall remote, the panel's own keypad,
# and its internal schedules. Only commands poolhound ITSELF issued appear in
# its audit log, so five of those doors were invisible as actions -- which is
# exactly the question that could not be answered about that evening.
#
# Watching the panel covers all of them at once, because the panel is the
# authority and every door ends at it. Nothing here listens and nothing here is
# exposed: this is a GET to AqualinkD on loopback, and the agent stays the
# component that only ever connects outward.
# WHERE A DOOR'S CLAIM ARRIVES, AND WHY THIS LISTENS AT ALL.
#
# The agent's whole design is that it connects outward and waits: the panel has
# no password of its own, so nothing may reach toward it. This endpoint does not
# weaken that, and the reason is what it CANNOT do. It accepts one thing -- "a
# change you are about to see came through me" -- and it has no path to the
# panel, no path to the server's write API, and no credential. The worst a
# caller achieves is a false `door:` on a row that was going to be written
# anyway, by something already running on this LAN.
#
# 127.0.0.1 ONLY, AND NOT NEGOTIABLE. POOLHOUND_BIND on the server is allowed
# 0.0.0.0 because the container never publishes its port; there is no such
# second fact here, so there is no such second option. A browser cannot reach
# this directly -- a phone's 127.0.0.1 is the phone -- so the page reaches it
# through a reverse-proxy hop on the Pi's own web server, which is already how
# that page reaches AqualinkD.
CLAIM_HOST = "127.0.0.1"
# 8791, AND THE DEFAULT IS A GUESS WHEREVER IT LANDS. The first one picked was
# 8788, which on the Pi this runs on was already held by another of the
# household's own services --
# with netinv on 8787 next to it. A Raspberry Pi doing the household's odd jobs
# has a crowded loopback, and nothing here can know what else is on it, so the
# override below matters more than the number does.
CLAIM_PORT = int(os.environ.get("POOLHOUND_CLAIM_PORT", "8791"))
# How long a claim stands. A door claims just BEFORE it acts, and the watcher
# sees the result within WATCH_EVERY plus WATCH_SETTLE; much longer than that
# and an unrelated later change would inherit somebody else's door.
CLAIM_TTL = 60

WATCH_EVERY = 5          # how often the panel's state is compared
WATCH_SETTLE = 4         # quiet seconds before a burst is pushed as one row
WATCH_MIN_GAP = 45       # floor between change-pushes; coalesces, never drops


def watched_columns():
    """The sample columns that are panel STATE rather than a measurement.

    DERIVED FROM commands.py, which is the shared vocabulary both ends already
    validate against, so a control added there is watched here without anybody
    remembering to. A hand-written list is how salt-cell boost came to be
    missing from the one page that claims to enumerate every control.

    Temperatures, salt and wattage are deliberately NOT state: they drift
    continuously, and a watcher that treated them as changes would push a row
    every five seconds and record the weather as an event.
    """
    cols = {sw["column"] for sw in C.SWITCHES.values()}
    for sp in C.SETPOINTS.values():
        cols.add(sp["column"])
        # A setting that is also a measurement (pump speed) stays measured:
        # the panel moves it on its own, and each step is not an event.
        if not sp.get("measured"):
            cols.add(sp["value_column"])
    # None MEANS "THIS CONTROL HAS NO COLUMN", and three of them do not:
    # Aux_4, Aux_5 and SWG/Boost. A boost that is switched on is therefore not
    # observable in a sample at all -- not a gap this watcher can close, and
    # worth knowing rather than silently dropping.
    cols.discard(None)
    # AND ONE STATE COLUMN IS NOT A COMMAND. The solar valve is actuated by the
    # panel's own logic, which is why commands.py leaves Extra_Aux out on
    # purpose -- but it is still panel state, and it moving is still an event
    # in this pool. Added here deliberately rather than by accident, and the
    # inventory below is what stops a NEW column being classified as neither.
    cols.add("solar_valve")
    return frozenset(cols)


# COMPUTED ONCE. state_of() runs every WATCH_EVERY seconds, and the vocabulary
# it is derived from cannot change without a restart.
WATCHED_COLUMNS = watched_columns()


# What is a measurement rather than state: it drifts on its own, continuously,
# and a watcher that called these changes would push a row every five seconds
# and record the weather as an event.
MEASURED_COLUMNS = frozenset({
    "pump_rpm", "pump_watts", "salt_ppm",
    "pool_temp", "air_temp", "spa_temp",
})


def state_of(sample):
    """One sample's switch-and-setpoint state, as something comparable.

    Sorted, so two dicts that agree cannot compare unequal on ordering, and
    stringified, so 1 and "1" are the same state -- read_sample() yields ints
    for switches and floats for setpoints, and a round trip through the server
    makes them strings.
    """
    return tuple(sorted((k, str(sample.get(k, "")))
                        for k in WATCHED_COLUMNS))


class ChangeWatch:
    """Decides when a panel change has settled enough to be worth a row.

    ITS OWN CLASS BECAUSE THE DECISION IS THE HARD PART, and a decision buried
    in a `while True` is a decision no test can reach. Three things have to be
    true at once and each one is a defect if it is missing:

      SETTLE   this is a PDA panel -- AqualinkD drives an on-screen menu, and a
               single press can be reported as a short burst of intermediate
               states. Pushing each one would write the menu walk into the
               pool's history as four events.
      MIN_GAP  a flapping circuit, or a heater cycling on its own thermostat,
               must not be able to write hundreds of rows an hour.
      COALESCE and the floor must DELAY rather than DROP. A floor that discards
               loses the change it was meant to record, which is worse than
               the noise it was protecting against -- so a change seen inside
               the floor is held and pushed when the floor expires, carrying
               whatever the state is by then.

    The first fingerprint is never a change. Without that an agent restart
    pushes a spurious event every time, and this service restarts on every
    deploy.
    """

    def __init__(self, settle=WATCH_SETTLE, min_gap=WATCH_MIN_GAP):
        self.settle, self.min_gap = settle, min_gap
        self.known = None          # the state last pushed, or first observed
        self._pending = None       # (fingerprint, when it was first seen)
        self._last_push = None

    def saw(self, fingerprint, now):
        """True when this observation should be pushed as a sample."""
        if self.known is None:
            self.known = fingerprint
            return False
        if fingerprint == self.known:
            # Back to where it started inside the settle window -- a press and
            # an un-press, or a menu walk that returned. Nothing happened.
            self._pending = None
            return False
        if self._pending is None or self._pending[0] != fingerprint:
            self._pending = (fingerprint, now)      # still moving; restart it
            return False
        if now - self._pending[1] < self.settle:
            return False
        if self._last_push is not None and now - self._last_push < self.min_gap:
            return False                              # held, not dropped
        self.known = fingerprint
        self._pending = None
        self._last_push = now
        return True

def tz_mismatch(local=None, zone=None, year=None):
    """A sentence if this machine's clock zone is not the pool's, else None.

    AqualinkD's schedules are lines in /etc/cron.d, which cron fires in the
    SYSTEM zone; every time poolhound shows or writes is config.DEPLOY_TZ. A
    Pi left on UTC runs "19:00" at noon. Compared by OFFSET, at three instants
    (now, midwinter, midsummer), so a zone with the same rules under another
    name is not reported and one that differs only in summer is.
    `local(ts)` -> offset in seconds; injectable for the selftest.
    """
    from zoneinfo import ZoneInfo
    from . import config
    want = ZoneInfo(zone or config.DEPLOY_TZ)
    local = local or (lambda ts: dt.datetime.fromtimestamp(ts).astimezone()
                      .utcoffset().total_seconds())
    now = dt.datetime.now(dt.timezone.utc)
    y = year or now.year
    for at in (now, dt.datetime(y, 1, 15, 12, tzinfo=dt.timezone.utc),
               dt.datetime(y, 7, 15, 12, tzinfo=dt.timezone.utc)):
        theirs = at.astimezone(want).utcoffset().total_seconds()
        ours = local(at.timestamp())
        if ours != theirs:
            return (f"this Pi's clock zone is not the pool's ({zone or config.DEPLOY_TZ}): "
                    f"on {at:%d %b} it is UTC{ours / 3600:+g} here and "
                    f"UTC{theirs / 3600:+g} there, so AqualinkD's own schedules, "
                    f"which cron runs in this machine's zone, fire at a different "
                    f"hour from the one poolhound shows. timedatectl set-timezone "
                    f"fixes it.")
    return None


_REV = None

def revision():
    """Which commit this agent is running, from the REVISION file the deploy
    writes beside it. Read once: it cannot change without a restart, and the Pi
    must not be asked to stat a file on its SD card every fifteen minutes."""
    global _REV
    if _REV is None:
        try:
            here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
            with open(os.path.join(here, "REVISION")) as f:
                _REV = f.read().strip()[:60] or "unknown"
        except OSError:
            _REV = "unknown"
    return _REV


def log(msg):
    sys.stdout.write(f"{dt.datetime.now():%H:%M:%S} {msg}\n")
    sys.stdout.flush()


class Episode:
    """One line when something starts failing, one when it recovers.

    A loop that logs every failure writes to the journal every few seconds for
    as long as AqualinkD is down -- the watcher every five, the runner every
    twenty -- and the journal is on the card that has already killed two
    boards. The systemd watchdog learned this first (_LINK["warned"]); this is
    the same rule, for any loop that retries.
    """

    def __init__(self, what, say=None):
        self.what, self.say = what, say or log
        self.failing, self.count = False, 0

    def failed(self, e):
        self.count += 1
        if not self.failing:
            self.failing = True
            self.say(f"{self.what} failed: {type(e).__name__}: {e} "
                     f"(said once; the next line is when it recovers)")

    def ok(self):
        if self.failing:
            self.say(f"{self.what} recovered after {self.count} failed attempt(s)")
        self.failing, self.count = False, 0

def _longest_cooldown():
    """The longest any device can be held off, so pruning cannot drop a live one.

    Derived from commands.py rather than written down here: a second copy of
    the longest cooldown is a second copy that drifts the day somebody raises
    the heater's 300s, and the whole of the cooldown vocabulary lives there.
    """
    specs = list(C.SWITCHES.values()) + list(C.SETPOINTS.values())
    return max([s.get("cooldown_s", 0) for s in specs] + [60])


class Guard:
    """Idempotency, cooldowns and rate limiting, kept in /run.

    Separate from validation because these are about HISTORY rather than about
    the command itself: the same request can be perfectly legal twice and still
    be wrong the second time.

    WHY THIS IS ON DISK AND THE CLAIMS ARE NOT

    These three dicts used to be process memory only, while this module's
    docstring said the agent "keeps its state in /run" and Claims said "the
    agent's other state lives in /run for the same reason". Neither was true:
    STATE_DIR was created at startup and nothing was ever written into it.

    The consequence is specific. `update-pi.sh` restarts the service on every
    deploy, and a restart built a Guard with empty dicts — so the gas heater's
    300s cooldown, which is the only interlock standing between a double-press
    and short-cycling a pool heater, was cleared by deploying. An already-run
    command id was forgotten with it, so a resend that arrived across the
    restart would execute a second time rather than being refused.

    /run is a tmpfs, so this is still RAM and still no write to the card that
    two boards have already died on. What it survives is the process; what it
    does NOT survive is a reboot, which is correct and unchanged — MAX_AGE_S is
    300s, so every command from before a reboot is expired on arrival anyway,
    and a cooldown is a statement about the last few minutes.

    Wall clock on purpose: time.monotonic() restarts with the process, which is
    exactly the event this has to read across.
    """
    def __init__(self, path=GUARD_STATE):
        self.path = path
        self.done = {}        # command id -> when it ran
        self.last = {}        # device  -> when it last changed
        self.recent = []      # timestamps, for the rate limit
        # ITS OWN LOCK. check() is called from the HTTP thread (poolhound
        # local's Set asks before it presses) while record() runs on the
        # runner's; the runner's lock is not held by the first, so the dicts
        # were read and rewritten by two threads with nothing between them.
        self._lock = threading.RLock()
        self._load()

    def _load(self):
        """Read the interlocks back, and never fail to start over them.

        A corrupt or unreadable file must not stop the agent: it would take the
        pool's only sampler down with it. It is logged and the state starts
        empty, which is the behaviour that shipped — no worse than before, and
        loud about it.
        """
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
        except FileNotFoundError:
            return
        except Exception as e:                            # noqa: BLE001
            log(f"guard state unreadable ({type(e).__name__}), "
                f"starting with no cooldowns held: {self.path}")
            return
        try:
            now = time.time()
            self.done = {str(k): float(v) for k, v in (saved.get("done") or {}).items()}
            self.last = {str(k): float(v) for k, v in (saved.get("last") or {}).items()}
            self.recent = [float(t) for t in (saved.get("recent") or [])]
            # A clock that went BACKWARDS would leave a timestamp in the
            # future, and `now - future` is negative, which reads as "changed
            # ages ago" and waves the cooldown through. Drop those.
            self.done = {k: v for k, v in self.done.items() if v <= now}
            self.last = {k: v for k, v in self.last.items() if v <= now}
            self.recent = [t for t in self.recent if t <= now]
            self._prune(now)
            held = sum(1 for v in self.last.values()
                       if now - v < _longest_cooldown())
            if held:
                log(f"restored {held} cooldown(s) still in force from {self.path}")
        except Exception as e:                            # noqa: BLE001
            log(f"guard state malformed ({type(e).__name__}), starting empty")
            self.done, self.last, self.recent = {}, {}, []

    def _prune(self, now):
        """Keep only what can still refuse something."""
        self.done = {k: v for k, v in self.done.items()
                     if v > now - (C.MAX_AGE_S * 4)}
        self.last = {k: v for k, v in self.last.items()
                     if v > now - _longest_cooldown()}
        self.recent = [t for t in self.recent if now - t < C.RATE_WINDOW_S]

    def _save(self):
        """Write the interlocks where a restart will find them.

        Atomic, because a half-written file read by the next start is the one
        way this could make things worse than holding nothing. Never raises:
        the command has already run, and a bookkeeping failure must not be
        reported as a failed command — but it IS logged, because an agent
        silently not holding its cooldowns is the defect this replaced.
        """
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = f"{self.path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"done": self.done, "last": self.last,
                           "recent": self.recent}, f)
            os.replace(tmp, self.path)
        except Exception as e:                            # noqa: BLE001
            log(f"could not persist guard state ({type(e).__name__}): a restart "
                f"will not hold these cooldowns")

    def check(self, cmd, heating=False):
        """Refuse a replay, a burst, or a change inside its device's cooldown.

        AN OFF IS NEVER HELD BY A COOLDOWN. The cooldown exists so a burner or
        a motor is not started and stopped in quick succession -- and a heater
        switched on by mistake that cannot be switched off for five minutes is
        the hazard, not the protection. The replay and the rate limit still
        apply: an OFF is a command like any other in every other respect.
        `heating` is the panel's word that a heater is enabled (HEATER_FLOW).
        """
        with self._lock:
            now = time.time()
            if cmd["id"] in self.done:
                raise C.Refused("already executed — this is a resend, and running it "
                                "again would double the action")
            self.recent = [t for t in self.recent if now - t < C.RATE_WINDOW_S]
            if len(self.recent) >= C.RATE_LIMIT:
                raise C.Refused(f"rate limit: more than {C.RATE_LIMIT} commands in "
                                f"{C.RATE_WINDOW_S}s")
            d = cmd.get("device")
            if d and not C.is_off(cmd):
                cool = C.cooldown_for(cmd, heating=heating)
                since = now - self.last.get(C.cooldown_key(cmd), 0)
                if since < cool:
                    spec = (C.SWITCHES.get(d) or C.SETPOINTS.get(d)
                            or ({"label": C.DRAIN_LABEL} if d == C.DRAIN_DEVICE else {}))
                    why = spec.get("why") or ""
                    if heating and d in C.HEATER_FLOW:
                        why = ("A heater is enabled, so this would cycle its burner. "
                               + why).strip()
                    raise C.Refused(f"{spec.get('label', d)} changed {since:.0f}s ago and "
                                    f"has a {cool}s cooldown. {why}".strip())

    def rest_s(self, cmd, heating=False):
        """Seconds until `cmd`'s cooldown would let it through: 0 when it
        would now, and always 0 for an OFF, which no cooldown holds."""
        with self._lock:
            if not cmd.get("device") or C.is_off(cmd):
                return 0.0
            since = time.time() - self.last.get(C.cooldown_key(cmd), 0)
            return max(0.0, C.cooldown_for(cmd, heating=heating) - since)

    def record(self, cmd, also=()):
        """`also`: further cooldown keys this command changed -- every device
        "everything off" switched, so the pump cannot be started again a
        second after it stopped."""
        with self._lock:
            now = time.time()
            self.done[cmd["id"]] = now
            self.recent.append(now)
            if cmd.get("device"):
                self.last[C.cooldown_key(cmd)] = now
            for key in also:
                self.last[key] = now
            # Ids are only needed until they can no longer be replayed;
            # cooldowns until they can no longer refuse anything.
            self._prune(now)
            self._save()

# ONE READ OF THE PANEL SERVES EVERY THREAD THAT ASKS WITHIN THIS LONG. The
# sampler, the watcher (every five seconds), the schedules reporter and the
# runner's tick each asked AqualinkD for /api/devices on their own, on a board
# whose daemon is also driving a PDA menu. Kept as the raw bytes, so each
# caller parses its own copy and none can change another's. Cleared by every
# aq_set(): a read straight after a press must be of the panel after it.
DEVICES_CACHE_S = 2.0
_DEVICES = {"at": 0.0, "raw": None}
_DEVICES_LOCK = threading.Lock()


def _forget_devices():
    with _DEVICES_LOCK:
        _DEVICES["at"], _DEVICES["raw"] = 0.0, None


def aq_get(path, timeout=15, fresh=False):
    if path == "/api/devices" and not fresh:
        with _DEVICES_LOCK:
            if _DEVICES["raw"] is not None and \
                    0 <= time.monotonic() - _DEVICES["at"] < DEVICES_CACHE_S:
                return json.loads(_DEVICES["raw"])
    with urllib.request.urlopen(f"{AQUALINK}{path}", timeout=timeout) as r:
        raw = read_capped(r, JSON_CAP, "AqualinkD").decode()
    out = json.loads(raw)
    if path == "/api/devices":
        with _DEVICES_LOCK:
            _DEVICES["at"], _DEVICES["raw"] = time.monotonic(), raw
    return out

# AqualinkD's own route for a TEMPERATURE. Its plain /set route is on/off and
# answers anything but 0 or 1 with 400 "Invalid value" -- which is what every
# heater and freeze-protection setpoint from this agent got until 2026-10-10,
# measured. The salt cell's percentage has a route of its own already, as its
# device id says (SWG/Percent).
SETPOINT_ROUTE = {"Pool_Heater": "Pool_Heater/setpoint", "Spa_Heater": "Spa_Heater/setpoint",
                  "Freeze_Protect": "Freeze_Protect/setpoint"}


def aq_set(device, value, timeout=20):
    """AqualinkD wants PUT with a form body.

    Worth stating because the obvious-looking GET /api/<id>/set/<value> answers
    200 and does nothing — the daemon compares the circuit against itself and
    logs "not changing state, is same". That cost a day once.
    """
    _forget_devices()
    req = urllib.request.Request(
        f"{AQUALINK}/api/{device}/set", data=f"value={value}".encode(),
        headers={"Content-Type": "application/x-www-form-urlencoded"}, method="PUT")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, read_head(r).decode(errors="replace")[:200]
    finally:
        _forget_devices()


def heater_enabled(get=None):
    """Does the panel say a heater is enabled right now? True when it cannot
    be read: the answer only ever lengthens a cooldown, so the doubtful
    direction is the long one."""
    try:
        dev = {d.get("id"): d for d in (get or aq_get)("/api/devices").get("devices", [])}
    except Exception:                                     # noqa: BLE001
        return True
    return any(str((dev.get(h) or {}).get("state", "")).lower() in ("on", "enabled")
               for h in C.HEATERS)


# EVERYTHING OFF: the order, and why, is commands.ALL_OFF_* -- the Control
# tab's confirmation is built from the same names.
ALL_OFF_HEATERS = C.ALL_OFF_HEATERS
ALL_OFF_SWITCHES = C.ALL_OFF_SWITCHES


def execute(cmd, guard):
    # THE VALIDATED COPY IS THE ONE THAT RUNS. validate() normalises -- " 90 "
    # to 90, True to 1, "1e2" to 100 -- and this used to discard its answer
    # and send the raw value on to AqualinkD, so what was checked and what was
    # pressed could differ.
    cmd = C.validate(cmd)
    heating = (cmd.get("action") == "set" and cmd.get("device") in C.HEATER_FLOW
               and not C.is_off(cmd) and heater_enabled())
    guard.check(cmd, heating=heating)
    # Counted for drainpump.py: a pump a drain started and somebody else has
    # switched since is theirs, and the drain's end leaves it alone.
    from . import drainpump
    drainpump.switched(cmd)
    a = cmd["action"]
    if a == "all_off":
        # Every circuit is attempted even after one fails — a half-off pool is
        # better than stopping at the first error — but the outcome of each is
        # KEPT, not flattened into a string. This used to return ok:True
        # unconditionally, so "everything off" reported done in green with the
        # pump still running. It is the one command in the product that must
        # never overstate, and it was the only one that could not understate.
        results, failed = [], []
        def off(dev):
            try:
                status = aq_set(dev, 0)[0]
                results.append((dev, status))
                if not 200 <= status < 300:
                    failed.append(dev)
            except Exception as e:
                results.append((dev, str(e)[:40]))
                failed.append(dev)
        for dev in ALL_OFF_HEATERS + ALL_OFF_SWITCHES:
            off(dev)
        # The pump goes last: turning it off first strands anything still running.
        off(C.ALL_OFF_LAST)
        # EVERY DEVICE IT SWITCHED IS NOW IN ITS COOLDOWN, as if each had been
        # switched by hand: pump on, everything off, pump on a second later is
        # short-cycling whichever button did it.
        guard.record(cmd, also=ALL_OFF_HEATERS + ALL_OFF_SWITCHES + (C.ALL_OFF_LAST,))
        return {"ok": not failed, "detail": results,
                "failed": failed,
                "error": ("could not switch off: " + ", ".join(failed)) if failed else None}
    if a == "resync":
        # aq_get raises on a failure, so reporting ok unconditionally after it
        # returned is sound — but say so, rather than leaving the next reader to
        # work out that this literal is not the same mistake as the one above.
        aq_get("/api/devices", fresh=True)   # raises if the panel is unreachable
        guard.record(cmd)
        return {"ok": True, "detail": "re-read the panel"}
    if a == "program":
        return change_program(cmd, guard)
    if a == "cron":
        return change_cron(cmd, guard)
    if a == "drain":
        # Not the panel: the drain valve, through Home Assistant. havalve sets
        # and reads back the valve's own timer before it opens anything. The
        # drain is teed off the pump, so drainpump starts a stopped pump first
        # and stops it again when the drain ends.
        from . import havalve, drainpump
        def valve(c, after_shut):
            return havalve.execute(c, guard, log=log, after_shut=after_shut)
        pump_on, set_pump = drain_pump_on, lambda v: aq_set(drainpump.PUMP, v)
        if cmd["value"] == 0:
            return drainpump.close_drain(cmd, guard, pump_on, set_pump, valve, log=log)
        return drainpump.open_drain(cmd, guard, pump_on, set_pump, valve, log=log,
                                    heating=heater_enabled)
    if a == "setpoint":
        # A temperature goes to its own route; the device id stays the
        # vocabulary's, so the audit and the page are unchanged.
        status, body = aq_set(SETPOINT_ROUTE.get(cmd["device"], cmd["device"]), cmd["value"])
        guard.record(cmd)
        return {"ok": 200 <= status < 300, "detail": f"{status} {body}"}
    status, body = aq_set(cmd["device"], cmd["value"])
    guard.record(cmd)
    return {"ok": 200 <= status < 300, "detail": f"{status} {body}"}


# How long to follow a program change before calling it lost: a walk to the
# device and through the editor has taken under a minute; a button press
# queued behind it can hold it up to two more.
PROGRAM_FOLLOW_S = 240
# Set by main(): how a follow-up pushes a fresh report the moment a change
# lands, so the page does not wait half an hour to show it.
_REPORT = None
# Set by main(): the Pi's scheduler, whose health rides on the schedules report.
_RUNNER = None


def change_program(cmd, guard, poke=None, get=None, follow=None):
    """Ask the patched AqualinkD to change one program's times, and return.

    AqualinkD queues the change and answers at once; the walk through the
    panel's editor takes about a minute. The command stream must not stall for
    that, so this ACKS that the panel accepted the job, and a thread follows it
    to the end and pushes the panel's own answer -- the `set` object, read back
    off the panel after the save -- with a fresh schedules report.
    """
    poke = poke or aq_poke
    status, body = poke(f"/api/programs/set/{cmd['device']}/{cmd['value']}")
    guard.record(cmd)
    if not 200 <= status < 300:
        return {"ok": False, "error": f"AqualinkD refused it: {body.strip() or status}",
                "detail": f"{status} {body}"}
    (follow or _follow_program)(cmd, get or aq_get)
    return {"ok": True, "detail": "accepted by AqualinkD; the panel is being "
                                  "changed now, and the result arrives with "
                                  "the schedules"}


def aq_put_json(path, body, timeout=20):
    """A PUT with a JSON body, for /api/schedules/set. PUT for aq_poke's
    reason: a cross-site page can POST text at the Pi, it cannot PUT."""
    req = urllib.request.Request(f"{AQUALINK}{path}", data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json"}, method="PUT")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, read_head(r).decode(errors="replace")[:200]
    except urllib.error.HTTPError as e:
        return e.code, read_head(e).decode(errors="replace")[:200]


def change_cron(cmd, guard, get=None, put=None, report=None):
    """Replace AqualinkD's schedules with the list in the command, and check it.

    AqualinkD rewrites its whole cron file from what it is sent, so this:
      1. reads the list the Pi has NOW, and refuses unless it is the list the
         page was editing (`expect`) -- otherwise somebody's change, made in
         AqualinkD's own page meanwhile, would be wiped without a word;
      2. refuses if that list has an entry this code cannot show, which a
         save would delete;
      3. sends the new list, built field by field from the validated command
         -- never the command's own strings -- because each field becomes
         part of a line cron runs as root;
      4. reads it back and says ok only if the Pi now holds exactly that.
    Quick (AqualinkD writes a file), so it runs on the stream's thread.
    """
    get, put = get or aq_get, put or aq_put_json
    rep = report if report is not None else _REPORT

    def report_now():
        # The page shows what the Pi last reported, so tell the server now
        # rather than in half an hour -- after a save, and after a refusal
        # for a list that moved, or "reload it" would show the same old list.
        # On its own thread: the server is who is waiting for this ack.
        if rep:
            threading.Thread(target=_quietly, args=(rep,), daemon=True,
                             name="poolhound-cron-report").start()
    want = cmd["value"]["schedules"]
    try:
        err, have, dropped = P.shape_schedules(get("/api/schedules"))
    except Exception as e:
        why = f"could not read AqualinkD's schedules: {type(e).__name__}"
        return {"ok": False, "error": why, "detail": why}
    # Refusals are raised, as the Guard's are: the stream loop reports them
    # as `refused`, which is what the page shows.
    if err or dropped:
        raise C.Refused(err or "AqualinkD has schedules this page cannot show")
    if C.cron_fingerprint(have) != cmd["value"]["expect"]:
        report_now()
        raise C.Refused("AqualinkD's schedules changed on the Pi since the page read "
                        "them; the Pi's list is shown again in "
                        "a moment, and the change can be made to that")
    body = {"schedules": [{"enabled": "1" if e["enabled"] else "0",
                           **{k: e[k] for k in ("min", "hour", "daym", "month", "dayw",
                                                "url", "value")}}
                          for e in (C.cron_entry(x) for x in want)]}
    status, answer = put("/api/schedules/set", body)
    guard.record(cmd)
    if not 200 <= status < 300 or "Saved" not in answer:
        return {"ok": False, "error": f"AqualinkD did not save them: {answer.strip() or status}",
                "detail": f"{status} {answer}"}
    try:
        err, now_have, _ = P.shape_schedules(get("/api/schedules"))
    except Exception as e:
        why = f"saved, but could not be read back: {type(e).__name__}"
        return {"ok": False, "error": why, "detail": why}
    if C.cron_fingerprint(now_have) != C.cron_fingerprint(want):
        why = ("AqualinkD saved something other than what was sent; "
               f"it now holds {len(now_have)} schedule(s)")
        return {"ok": False, "error": why, "detail": why}
    report_now()
    return {"ok": True, "detail": f"AqualinkD now holds {len(now_have)} schedule(s)"}


def _quietly(fn):
    try:
        fn()
    except Exception as e:
        log(f"  schedules push after the change failed: {type(e).__name__}")


def _follow_program(cmd, get, clock=time.time, wait=time.sleep):
    def run():
        end = clock() + PROGRAM_FOLLOW_S
        st = {}
        while clock() < end:
            wait(5)
            try:
                st = (get("/api/programs") or {}).get("set") or {}
            except Exception:
                continue
            if st.get("state") in ("ok", "failed"):
                break
        log(f"  program change for {cmd['device']}: {st.get('state', 'no answer')}"
            f"{' - ' + st['error'] if st.get('error') else ''}")
        if _REPORT is not None:
            try:
                _REPORT()
            except Exception as e:
                log(f"  schedules push after the change failed: {type(e).__name__}")
    t = threading.Thread(target=run, daemon=True, name="poolhound-program")
    t.start()
    return t

class Server:
    """Everything that talks to the server, in one place so the token cannot leak into
    a URL, a log line or an exception by accident."""
    def __init__(self, base, token, verify=True):
        self.base = base.rstrip("/")
        self._token = token
        self.ctx = ssl.create_default_context()
        if not verify:
            self.ctx.check_hostname = False
            self.ctx.verify_mode = ssl.CERT_NONE

    def _req(self, path, data=None, method="GET", timeout=30):
        r = urllib.request.Request(
            f"{self.base}{path}",
            data=json.dumps(data).encode() if data is not None else None,
            method=method,
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self._token}",
                     # Which code is actually running on the Pi. the server stamps
                     # REVISION into its image and --check compares it to the
                     # served page's footer; the Pi had no equivalent, and
                     # update-pi.sh --check printed an agent.py MTIME -- which
                     # rsync -a preserves from the source checkout, so it
                     # reflects when the repo was cloned, not what is deployed.
                     # That gap is the reason update-pi.sh exists: the agent sat
                     # three weeks behind with nothing saying so.
                     "X-Poolhound-Revision": revision(),
                     "Accept": "application/json"})
        return urllib.request.urlopen(r, timeout=timeout, context=self.ctx)

    def push_note(self, changed, door):
        """Record WHAT changed and through which door, if a door said so.

        A separate route from the sample on purpose: the sample is the
        measurement and this is the story about it. Keeping them apart is what
        let this be added with no change to aqualink.COLS -- and samples.csv is
        1,935 rows of irreplaceable history whose header is written once, so a
        column added to it rewrites the whole file.
        """
        body = {"changed": list(changed), "door": door or ""}
        with self._req("/api/agent/note", body, "POST", 20):
            pass

    def push_sample(self, sample):
        with self._req("/api/agent/sample", sample, "POST", 30) as r:
            return r.status

    def push_meters(self, body):
        """The water meters and the drain valve (hameters.py); the server's answer."""
        with self._req("/api/agent/meter", body, "POST", 20) as r:
            return json.loads(read_capped(r, JSON_CAP))

    def ack(self, cmd_id, result):
        try:
            with self._req("/api/agent/ack", {"id": cmd_id, **result}, "POST", 20):
                return True
        except Exception as e:
            log(f"  ack for {cmd_id[:8]} failed: {type(e).__name__}")
            return False

    def stream(self):
        """Open the command stream and yield commands as they arrive."""
        r = urllib.request.Request(
            f"{self.base}/api/agent/commands",
            headers={"Authorization": f"Bearer {self._token}",
                     "X-Poolhound-Revision": revision(),
                     "Accept": "text/event-stream",
                     "Cache-Control": "no-store"})
        conn = urllib.request.urlopen(r, timeout=HEARTBEAT_TIMEOUT, context=self.ctx)
        # THE STREAM OPENED, so the name resolved, the socket connected and the
        # token was accepted. That is the strongest single statement of health
        # this agent can make, and it is what the systemd watchdog ping means.
        link_alive()
        buf = []
        for raw in conn:
            # EVERY LINE COUNTS, the heartbeats included. A `:` comment is the
            # server saying "still here" on an idle pool, and an idle pool is
            # the normal case — judging liveness on commands alone would call a
            # perfectly healthy quiet night a dead link.
            link_alive()
            line = raw.decode("utf-8", "replace").rstrip("\n")
            if line.startswith(":"):
                continue                       # heartbeat
            if line == "":
                if buf:
                    try:
                        yield json.loads("".join(buf))
                    except ValueError:
                        log("  stream sent something that was not JSON; ignored")
                    buf = []
                continue
            if line.startswith("data:"):
                buf.append(line[5:].lstrip())

def read_sample():
    """One reading of the panel, in the shape the server stores."""
    dev = {d["id"]: d for d in aq_get("/api/devices").get("devices", [])}
    def on(i):  return 1 if (dev.get(i, {}).get("state") == "on") else 0
    def pump_field(k, hi):
        """A numeric field hanging off the Filter_Pump device itself.

        -999 is AqualinkD's "no reading"; 0 is a real reading (the pump is off)
        and must be kept, because a day of zeroes is what proves the pump did
        not run rather than that nobody looked.
        """
        try:
            v = float(dev.get("Filter_Pump", {}).get(k))
        except (TypeError, ValueError):
            return ""
        return "" if v <= -100 or v > hi else v

    def sp_value(i):
        """The SETPOINT of a device, from its own spvalue field."""
        try:
            v = float(dev.get(i, {}).get("spvalue"))
        except (TypeError, ValueError):
            return ""
        return "" if v <= -100 or v > 120 else v

    def val(i):
        v = dev.get(i, {}).get("value")
        try:
            v = float(v)
        except (TypeError, ValueError):
            return ""
        # The sentinel belongs to commands.py, which both ends validate against.
        return "" if v <= C.NO_READING else v
    row = {
        "ts": dt.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
        "pump": on("Filter_Pump"), "spa": on("Spa"), "sheer": on("Aux_2"),
        "pool_light": on("Aux_1"), "spa_light": on("Aux_3"),
        "pool_heat": on("Pool_Heater"), "spa_heat": on("Spa_Heater"),
        "solar_valve": on("Extra_Aux"),
        "swg_pct": val("SWG/Percent"), "salt_ppm": val("SWG/PPM"),
        "pool_temp": val("Temperature/Pool"), "air_temp": val("Temperature/Air"),
        "spa_temp": val("Temperature/Spa"),
        # Read, not hardcoded empty. These two were written as "" on every
        # sample this agent has ever pushed -- 476 rows, not one value -- so the
        # column looked like a measurement that was always missing rather than
        # one nothing ever tried to take. They are not devices with a `value`:
        # AqualinkD reports them as fields ON the Filter_Pump object, which is
        # why they need their own accessor. A pump that does not report them
        # (single-speed, or a panel that does not expose them) still yields ""
        # and nothing downstream may claim otherwise.
        "pump_rpm": pump_field("Pump_RPM", 5000),
        "pump_watts": pump_field("Pump_Watts", 10000),
        # spvalue, NOT value. On these devices `value` is the CURRENT reading
        # and `spvalue` is the setpoint. Freeze_Protect.value tracks the air
        # temperature exactly -- 56 when Temperature/Air is 56 -- and its real
        # setpoint is 34; Pool_Heater.value is -999 whenever the pump is off
        # while its setpoint is 104 either way. Reading `value` recorded the
        # weather into a column named for a setpoint, and the control card
        # printed it as "now 56": a fabricated number in the shape of a real one.
        "freeze": on("Freeze_Protect"),
        "pool_set": sp_value("Pool_Heater"), "spa_set": sp_value("Spa_Heater"),
        "freeze_set": sp_value("Freeze_Protect"),
    }
    # val() drops AqualinkD's -999, which is the whole story for the two water
    # probes and only half of it for the salt cell: SWG/PPM latches instead,
    # answering the last measured figure for as long as the pump stays off. That
    # is not a reading, and it was being stored as one. See commands.py.
    return C.drop_stale_flow_readings(row)

# Which sample column reports each switch, so a command can be checked against
# the panel's own answer rather than assumed to have worked.
# From commands.py — the vocabulary this agent already validates every command
# against. Keeping a private copy here meant the Pi, which is released
# separately from the server, could disagree with the server about which column
# confirms which switch.
CONFIRM_COL = {d: c for d, c in C.STATE_COLUMN.items() if c}

def confirm_and_push(server, cmd, tries=(1.0, 3.0, 8.0, 20.0)):
    """Read the panel back after a command and push what it says.

    WHY THIS EXISTS
    The ack only ever meant "I sent it". The state the page SHOWS comes from a
    sample, and samples arrive every fifteen minutes — so a switch that was just
    turned on sat reading "waiting" for up to a quarter of an hour even though
    the panel had obeyed within a second.

    Pushing a reading straight after the command closes that gap to about a
    second. It is a real reading, not an assumption: if the panel has not
    actually changed, what gets pushed is the old state and the page keeps
    saying "waiting", which is the truth.

    RETRIED, BECAUSE THE PANEL IS NOT INSTANT
    This is a PDA panel: AqualinkD drives an on-screen menu and the reported
    state can lag the command by a few seconds. Reading once would frequently
    capture the old value and push a sample that says the opposite of what just
    happened — worse than saying nothing. So it reads a few times, stops as soon
    as the panel agrees with what was asked, and gives up quietly if it never
    does. Giving up is not a failure to report: the last reading still went up,
    and it still says "waiting", because it is.
    """
    dev = cmd.get("device")
    col = CONFIRM_COL.get(dev)
    want = None
    if cmd.get("action") == "set" and col:
        want = 1 if cmd.get("value") in (1, "1", True) else 0

    for n, delay in enumerate(tries):
        time.sleep(delay)
        try:
            s = read_sample()
        except Exception as e:
            log(f"  confirm read failed: {type(e).__name__}")
            return
        try:
            server.push_sample(s)
        except Exception as e:
            log(f"  confirm push failed: {type(e).__name__}")
            return
        if want is None:
            return                      # all_off, resync, setpoints: one push is enough
        if str(s.get(col, "")) == str(want):
            log(f"  {dev} confirmed {'on' if want else 'off'} after "
                f"{sum(tries[:n+1]):.0f}s")
            return
    log(f"  {dev} had not changed on the panel after "
        f"{sum(tries):.0f}s; the page will keep saying waiting")


def sampler(server, stop):
    """Push a sample every SAMPLE_EVERY seconds, forever, on its own thread.

    THIS IS A THREAD BECAUSE THE STREAM BLOCKS.

    It used to be a check at the top of the main loop, guarded by a comment
    saying "the sample loop runs whether or not the stream is healthy". It did
    not. `for cmd in server.stream()` blocks inside the generator until a COMMAND
    arrives, and heartbeats are swallowed with `continue` rather than yielded —
    so on a healthy, idle connection the loop never came back round and no
    sample was ever pushed. Samples only appeared when the stream DROPPED, which
    made the failure invisible during testing: every deploy restarted the
    container, dropped the stream, and produced a sample that looked like proof
    it was working. It recorded nothing for the 75 minutes it was left alone.

    A separate thread is the honest expression of the intent: the two jobs are
    independent, and neither should be able to stall the other.
    """
    while not stop.is_set():
        try:
            server.push_sample(read_sample())
        except Exception as e:
            # Never fatal. A panel that is briefly unreachable, or a server that
            # is restarting, must not end the sampler for the rest of the day.
            log(f"sample push failed: {type(e).__name__}: {e}")
        stop.wait(SAMPLE_EVERY)


# How often the agent re-reads both kinds of schedule and pushes them; owned by
# programs.py, because the server's staleness test is measured against it.
SCHEDULES_EVERY = P.PUSH_EVERY_S
# How often AqualinkD is asked to walk the panel's PROGRAM menus again. Rarely:
# the walk holds the panel's menus for about a minute, and a button pressed
# meanwhile waits behind it. The programs change when somebody edits them at
# the panel, which is seldom. The first walk is a few minutes after start, not
# at once, so a restart loop cannot keep the panel in its menus.
PROGRAMS_REFRESH_EVERY = 24 * 3600
PROGRAMS_FIRST_REFRESH = 300
PROGRAMS_WALK_S = 120          # how long to give a walk before reading its result


def read_schedules(get=None):
    """Both kinds, read independently: a 404 from a stock AqualinkD that cannot
    read the panel must not cost the cron schedules, and the reverse."""
    get = get or aq_get
    out = {}
    for key, route in (("programs", "/api/programs"), ("schedules", "/api/schedules")):
        try:
            out[key], out[key + "_err"] = get(route), ""
        except urllib.error.HTTPError as e:
            out[key], out[key + "_err"] = None, f"AqualinkD answered {e.code} to {route}"
        except Exception as e:
            out[key], out[key + "_err"] = None, f"{type(e).__name__} reading {route}"
    # The panel's own name for each of AqualinkD's devices -- Extra_Aux is
    # SOLAR HEAT -- so the page can tell when both kinds of schedule switch
    # the same equipment. Best effort: without it the page falls back to
    # labels, and a failure here must not cost either schedule.
    try:
        names = {d.get("id"): d.get("name") for d in get("/api/devices").get("devices", [])}
    except Exception:
        names = None
    return P.snapshot(out["programs"], out["programs_err"],
                      out["schedules"], out["schedules_err"], names=names,
                      runner=dict(_RUNNER.health) if _RUNNER is not None else None)


def aq_poke(path, timeout=15):
    """A PUT whose answer is a word, not JSON: /api/programs/refresh says Ok.

    PUT because the patched AqualinkD refuses these as a GET: a GET can be
    fired by any page open on a browser in the house, a cross-site PUT cannot.
    An HTTP error carries AqualinkD's own reason, which is worth showing.
    """
    req = urllib.request.Request(f"{AQUALINK}{urllib.parse.quote(path)}", data=b"",
                                 method="PUT")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, read_head(r).decode(errors="replace")[:200]
    except urllib.error.HTTPError as e:
        return e.code, read_head(e).decode(errors="replace")[:200]


def schedules_reporter(server, stop, get=None, poke=None, clock=time.time,
                       first_refresh=PROGRAMS_FIRST_REFRESH):
    """Push both kinds of schedule every SCHEDULES_EVERY, on its own thread.

    Its own thread for the reason sampler() is: nothing here may stall the
    command stream, and a panel walk that takes a minute must not delay a
    sample. Never fatal, for the same reason.
    """
    get, poke = get or aq_get, poke or aq_poke
    started = clock()
    last_refresh = None
    while not stop.is_set():
        now = clock()
        due = (now - started >= first_refresh if last_refresh is None
               else now - last_refresh >= PROGRAMS_REFRESH_EVERY)
        if due:
            last_refresh = now
            try:
                status, _ = poke("/api/programs/refresh")
                if not 200 <= status < 300:
                    raise RuntimeError(f"AqualinkD answered {status}")
                log("asked AqualinkD to read the panel's programs")
                if stop.wait(PROGRAMS_WALK_S):
                    return
            except Exception as e:
                log(f"panel programs refresh failed: {type(e).__name__}")
        try:
            body = read_schedules(get)
            with server._req("/api/agent/schedules", body, "POST", 20):
                pass
        except Exception as e:
            log(f"schedules push failed: {type(e).__name__}: {e}")
        # Wake for a due refresh too, not only at the next push.
        stop.wait(min(SCHEDULES_EVERY, max(5, first_refresh - (clock() - started)))
                  if last_refresh is None else SCHEDULES_EVERY)


class Claims:
    """Doors that have said they are about to change something.

    IN MEMORY AND NOWHERE ELSE. Nothing writes to this Pi's card -- it has
    already destroyed two -- and a claim is worth seconds, so a file would be
    wear for no benefit. The agent's other state lives in /run for the same
    reason.
    """

    # BOUNDED. Anything on the house LAN can post a claim, as fast as it
    # likes; only the newest unexpired one is ever read, so the rest is memory
    # a caller could grow without limit.
    MAX = 16

    def __init__(self, ttl=CLAIM_TTL):
        self.ttl = ttl
        self._claims = []              # (expires_at, door)
        self._lock = threading.Lock()

    def add(self, door, now):
        with self._lock:
            self._claims = [(e, d) for e, d in self._claims if e > now]
            self._claims.append((now + self.ttl, door))
            del self._claims[:-self.MAX]

    def take(self, now):
        """The most recent unexpired door, and forget it. None if nobody claimed.

        TAKEN, NOT READ. A claim explains ONE change; leaving it in place would
        let the next unrelated change -- a schedule firing an hour later --
        inherit a door it never came through, which is a false record of
        exactly the kind this is supposed to replace.
        """
        with self._lock:
            live = [(e, d) for e, d in self._claims if e > now]
            self._claims = []
            return live[-1][1] if live else None


ACTIVITY_STATE = os.path.join(STATE_DIR, "activity.json")
ACTIVITY_KEEP = 200
# A change seen this soon after poolhound ran a command on the same device is
# that command arriving, not a second event. The panel takes a few seconds and
# the watcher settles for WATCH_SETTLE plus WATCH_EVERY on top.
APP_WINDOW_S = 90

# Which watched column a setpoint's VALUE is reported in, for describing a
# change in it. From commands.py, the vocabulary both ends validate against.
_VALUE_DEVICE = {sp["value_column"]: d for d, sp in C.SETPOINTS.items()
                 if sp.get("value_column") and not sp.get("measured")}


def describe_change(col, value):
    """'Filter pump on', 'Pool heater set to 88', for one watched column.

    None for a column that went blank: a probe dropping out (the pump stopped,
    so the heater setpoint reads -999) is the panel losing a reading, not
    somebody doing something, and an activity list that said "Pool heater set
    to nothing" would be reporting the weather as an action.
    """
    v = str(value)
    if v == "":
        return None
    if col in _VALUE_DEVICE:
        try:
            v = f"{float(v):g}"
        except ValueError:
            pass
        return f"{C.label_for(_VALUE_DEVICE[col])} set to {v}"
    if col == "solar_valve":
        label = "Solar valve"
    else:
        label = C.label_for(C.COLUMN_DEVICE.get(col, col))
    word = {"1": "on", "0": "off"}.get(v, v)
    return f"{label} {word}"


class Activity:
    """What happened at the panel lately, for poolhound local's activity list.

    WHY THE AGENT HOLDS THIS. poolhound local's log was the browser's memory:
    what that one tab had done, forty lines, gone on reload. It could never say
    that the poolhound app had switched the pump, because nothing on the Pi
    recorded it in a place the page could read. The agent is the one process
    that sees both halves -- the commands it executes for the app and every
    change it watches arrive at the panel -- so it keeps the list.

    WHAT IT HOLDS IS SAFE TO SHOW THE HOUSE LAN, and that is deliberate. It is
    served unauthenticated through the Pi's web server, to a network that can
    already drive the panel with no sign-in. So it carries what changed and
    which way it came, and never WHO: a command's `by` is a signed-in identity
    on the server, and it stays there. "poolhound app" is the most it says.

    In /run like Guard, so it survives the agent restarting (every deploy) and
    not a reboot, and costs the SD card nothing. Wall clock, for the reason
    Guard gives: the restart is the event this has to read across.
    """

    def __init__(self, path=ACTIVITY_STATE, keep=ACTIVITY_KEEP):
        self.path, self.keep = path, keep
        self._lock = threading.Lock()
        self.events = []        # oldest first: {at, t, what, how, ok, device}
        self._load()

    def _load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                saved = json.load(f)
            now = time.time()
            # A stamp from the future is dropped, as Guard drops one: it would
            # sort above everything that really happened afterwards.
            self.events = [e for e in saved.get("events", [])
                           if isinstance(e, dict) and float(e.get("t", 0)) <= now
                           ][-self.keep:]
        except FileNotFoundError:
            return
        except Exception as e:                            # noqa: BLE001
            # Never stops the agent: this is a convenience for a page, and the
            # agent is the pool's only sampler.
            log(f"activity unreadable ({type(e).__name__}), starting empty")
            self.events = []

    def _save(self):
        try:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = f"{self.path}.{os.getpid()}.tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"events": self.events}, f)
            os.replace(tmp, self.path)
        except Exception as e:                            # noqa: BLE001
            log(f"could not persist activity ({type(e).__name__})")

    def add(self, what, how, ok=True, device=None, now=None):
        now = time.time() if now is None else now
        e = {"at": dt.datetime.fromtimestamp(now).astimezone()
                     .strftime("%Y-%m-%dT%H:%M:%S%z"),
             "t": now, "what": str(what)[:120], "how": str(how)[:60],
             "ok": bool(ok), "device": device}
        with self._lock:
            self.events.append(e)
            self.events = self.events[-self.keep:]
            self._save()
        return e

    def app_ran(self, device, now=None):
        """Did poolhound execute a command on `device` within APP_WINDOW_S --
        for the app, or for the Pi's own runner (pirunner._source)?"""
        now = time.time() if now is None else now
        with self._lock:
            return any(e.get("how") in AGENT_SOURCES and e.get("ok")
                       and (e.get("device") == device or e.get("device") == "*")
                       and 0 <= now - float(e["t"]) <= APP_WINDOW_S
                       for e in self.events)

    def recent(self, n=100):
        """Newest first, without the internal fields a page has no use for."""
        with self._lock:
            return [{k: e[k] for k in ("at", "what", "how", "ok")}
                    for e in reversed(self.events[-n:])]


# Every way this agent itself runs a command, as the activity list names it.
# A panel change within APP_WINDOW_S of one of these is that command, not a
# second change at the panel.
AGENT_SOURCES = ("poolhound app", "poolhound local", "a schedule", "an automatic off")


def record_command(activity, cmd, result, source="poolhound app"):
    """One activity row for a command this agent ran: from the server, or from
    the Pi's own runner (a schedule, an automatic off, poolhound local)."""
    if activity is None:
        return
    what = C.describe(cmd)
    if result.get("refused"):
        what += " — refused by the Pi"
    elif not result.get("ok"):
        what += " — failed"
    device = "*" if cmd.get("action") == "all_off" else cmd.get("device")
    activity.add(what, source, ok=bool(result.get("ok")), device=device)


def record_change(activity, changes, door):
    """Activity rows for a panel change the watcher saw.

    `changes` is [(column, new value)]. Each gets its own row, named for the
    way it came: the door that claimed it, else poolhound if the app just
    commanded that device (its own row is already there, so this one is
    skipped), else the panel or AqualinkD, which look alike from here.
    """
    if activity is None:
        return
    now = time.time()
    for col, v in changes:
        what = describe_change(col, v)
        if what is None:
            continue
        dev = C.COLUMN_DEVICE.get(col) or _VALUE_DEVICE.get(col)
        if door:
            how = door
        elif dev and activity.app_ran(dev, now):
            continue                 # the app's own command, already listed
        else:
            how = "panel or AqualinkD"
        activity.add(what, how, device=dev, now=now)


# poolhound local's edits: POST /local/<one of these>. See claim_server.
LOCAL_EDITS = ("scene/save", "scene/delete", "scene/run", "scene/stop",
               "schedule/create", "schedule/cancel",
               "setpoint", "all_off", "press", "drain")
LOCAL_HEADER = "X-Poolhound-Local"


def local_host_ok(host, extra=None):
    """Is this a name the house uses for the Pi? An IP address, localhost, a
    .local name, or one listed in POOLHOUND_LOCAL_HOSTS.

    AGAINST DNS REBINDING. The header and the JSON body stop a page on another
    site -- while it IS another site. A page whose own name has been pointed at
    the Pi's address is, to the visitor's browser, the same site, and sends
    both freely; what gives it away is the name it asked for. AqualinkD has the
    same exposure and no answer to it; this does."""
    import ipaddress
    h = str(host or "").strip().lower()
    if h.startswith("["):
        h = h[1:].split("]", 1)[0]
    elif h.count(":") == 1:
        h = h.split(":", 1)[0]
    if not h:
        return False
    try:
        ipaddress.ip_address(h)
        return True
    except ValueError:
        pass
    names = {"localhost"} | {x.strip().lower() for x in (extra if extra is not None else
             os.environ.get("POOLHOUND_LOCAL_HOSTS", "")).split(",") if x.strip()}
    # NOT a bare name ("pool-pi") by default: with a DNS search domain a bare
    # name resolves wherever that domain says, so whether it is safe depends
    # on the network. A household that uses one lists it.
    return h in names or (h.endswith(".local") and h.count(".") == 1)


_LOCAL_SCENE = threading.Lock()
# EVERYTHING OFF HAS A SLOT OF ITS OWN, never the scene's: an off that waited
# for the scene it is meant to stop would be the defect pirunner's epoch
# exists to prevent. One at a time, so the page cannot pile up threads.
_LOCAL_ALL_OFF = threading.Lock()
# One drain open or close at a time from poolhound local.
_LOCAL_DRAIN = threading.Lock()
# A close's own slot: never held by an open, and one close at a time.
_LOCAL_DRAIN_CLOSE = threading.Lock()
# WHAT BECAME OF THE LAST PRESS, for the drain card. The press answers 202 at
# once and the work takes half a minute or more, so the page said "started"
# and nothing else: on 2026-12-31 two presses were refused for the pump's
# cooldown and the refusal was in the journal alone. Our own words only --
# a refusal's reason is the Guard's or drainpump's; a failure's detail can be
# Home Assistant's or AqualinkD's text and stays in the journal, since this
# is served to the house network unauthenticated.
_LOCAL_DRAIN_LAST = {}
_LOCAL_DRAIN_LAST_LOCK = threading.Lock()


def _local_drain_said(cmd, state, words, opens_at=None):
    with _LOCAL_DRAIN_LAST_LOCK:
        _LOCAL_DRAIN_LAST.clear()
        _LOCAL_DRAIN_LAST.update({"id": cmd.get("id"), "state": state,
                                  "words": str(words)[:240], "at": time.time(),
                                  "opens_at": opens_at})


def _local_drain_outcome(cmd, result):
    """(state, words) for the card, from run_command's result."""
    if result.get("refused"):
        return "refused", f"not opened: {result['refused']}"
    if not result.get("ok"):
        return "failed", ("not opened" if result.get("not_opened") else "failed")  \
            + " -- the Pi's journal says why (journalctl -u poolhound-agent)"
    if not cmd.get("value"):
        return "done", "closed"
    pump = (result.get("pump_started") and "the pump was started for it, and goes "
            "off when it ends") or "the pump was already running"
    return "done", f"open for {cmd['value']} min; {pump}"


def local_drain_view(now=None):
    """What poolhound local's Pool drain card shows, from the Pi alone.

    The valve and the drain meter as the meter thread last read them off Home
    Assistant (hameters.latest()), when the open valve's own timer shuts it if
    this Pi opened it, and whether this Pi can open it at all. No address, no
    token, no entity id: served to the house network unauthenticated."""
    from . import hameters, havalve, drainpump, pirunner, water
    last = hameters.latest()
    day = pirunner.drain_day_now()
    roles = {r.get("role"): r for r in last.get("readings") or []}
    valve, drain = roles.get("valve") or {}, roles.get("drain") or {}
    until = havalve.open_until()
    now = time.time() if now is None else now
    gal = None
    try:
        gal = float(drain.get("raw")) * water.UNITS.get(drain.get("unit") or "", 1.0)
    except (TypeError, ValueError):
        pass
    return {"configured": bool(last), "control": bool(last.get("control")),
            "ha": last.get("ha"), "read_at": last.get("read_at"),
            "valve": water.VALVE_STATES.get(valve.get("raw"), valve.get("raw")),
            "valve_at": valve.get("ts"),
            "battery": valve.get("battery"),
            "drain_run_gal": None if gal is None else round(gal, 1),
            "drain_at": drain.get("ts"),
            "left_s": (max(0, int(until - now)) if until and until > now
                       and valve.get("raw") == "on" else None),
            "pump_started": drainpump.owner().get("drain") is not None,
            "max_min": C.DRAIN_MAX_MIN, "default_min": C.DRAIN_DEFAULT_MIN,
            # poolhound local's own day: its cap, and what has been asked for.
            "day_min": day[0] if day else None, "day_used": day[1] if day else None,
            "day_floor": pirunner.LOCAL_DRAIN_DAY_MIN,
            "last": _local_drain_last()}


def _local_drain_last():
    with _LOCAL_DRAIN_LAST_LOCK:
        return dict(_LOCAL_DRAIN_LAST) or None
# A CIRCUIT'S PRESS takes neither slot: an Off must never wait behind a scene.
# One in flight per circuit, so the page cannot queue presses of the heater.
_LOCAL_PRESSING = set()
_LOCAL_PRESSING_LOCK = threading.Lock()


def claim_server(claims, clock=None, activity=None, runner=None):
    """The loopback endpoint. Records a door's claim, and reads back activity.

    Returns the HTTPServer so a caller can shut it down; serve_forever() is the
    caller's to run on a thread.

    GET /activity is the one read, and what it returns is Activity.recent():
    what changed and which way it came, nothing about who. See Activity for why
    that is safe on a LAN that can already drive the panel.
    """
    clock = clock or time.monotonic

    class Handler(http.server.BaseHTTPRequestHandler):
        # ONE REQUEST AT A TIME (HTTPServer, below), so a caller that opens a
        # connection and sends nothing would otherwise hold the endpoint --
        # and poolhound local's every press -- for as long as it liked.
        timeout = 10

        def log_message(self, *a):     # its own log line, not stderr noise
            pass

        def _host_refused(self):
            """EVERY path here answers only to the Pi's own names (see
            local_host_ok): a rebound site must not read the schedules or
            claim a door any more than it may edit."""
            if local_host_ok(self.headers.get("Host")):
                return False
            self._reply(403, {"error": "reach poolhound local by the Pi's own address "
                                       "or name (POOLHOUND_LOCAL_HOSTS)"})
            return True

        def do_GET(self):
            if self._host_refused():
                return
            # Scenes and schedules, as the Pi holds and runs them, for
            # poolhound local. Read-only, and never WHO (Runner.view).
            if self.path.split("?")[0] == "/local":
                if runner is None:
                    return self._reply(503, {"error": "the runner is not running"})
                try:
                    return self._reply(200, runner.view())
                except Exception as e:                        # noqa: BLE001
                    return self._reply(500, {"error": f"{type(e).__name__}"})
            # The Pool drain card: the valve and the drain meter as the Pi last
            # read them off Home Assistant, and whether this Pi can open it.
            if self.path.split("?")[0] == "/local/drain":
                return self._reply(200, local_drain_view())
            # The older page's list: the scenes in running order.
            if self.path.split("?")[0] == "/scenes":
                if runner is None:
                    return self._reply(200, {"scenes": [], "error": "the runner is not running"})
                sc = runner.view()["scenes"]["scenes"]
                return self._reply(200, {"scenes": [
                    {"id": x["id"], "name": x["name"], "off_after_h": x.get("off_after_h"),
                     "what": x.get("what"), "steps": x["steps"]} for x in sc],
                    "fetched_at": int(time.time()), "error": None})
            if self.path.split("?")[0] != "/activity":
                return self._reply(404, {"error": "no such path"})
            events = activity.recent() if activity else []
            return self._reply(200, {
                "events": events,
                "kept": ACTIVITY_KEEP,
                "note": "kept in memory on the Pi: survives the agent "
                        "restarting, not the Pi rebooting"})

        def do_POST(self):
            if self._host_refused():
                return
            path = self.path.split("?")[0]
            if path.startswith("/local/"):
                return self._local(path[len("/local/"):])
            if path != "/claim":
                return self._reply(404, {"error": "no such path"})
            # JSON ONLY, as the /local edits: a cross-site page can send a
            # "simple" text/plain POST without asking, and cannot send this.
            if not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._reply(415, {"error": "expected application/json"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n < 0:
                    raise ValueError("negative length")
                if n > 4096:
                    return self._reply(413, {"error": "too large"})
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("not an object")
            except Exception:
                return self._reply(400, {"error": "expected a JSON object"})
            # ALLOWLISTED IN commands.py, which both ends validate against, and
            # written as `door:<name>` so it can never read as an identity.
            door = C.door_label(body.get("door"))
            if door is None:
                return self._reply(400, {"error": "unknown door"})
            claims.add(door, clock())
            # NOT LOGGED. Every press on poolhound local claims first, and the
            # journal is on the card; the door is named in the change's own
            # log line when the watcher sees it.
            return self._reply(200, {"noted": door})

        def _local(self, what):
            """An edit from poolhound local.

            ONLY WITH OUR HEADER AND A JSON BODY. Both make a browser send a
            CORS preflight first, which this server never answers, so a page
            on some other site cannot make a visitor's browser save a scene
            or a schedule here. The house network itself is trusted, as it
            already is by AqualinkD (docs/LOCAL-AND-SYNC.md).
            """
            if runner is None:
                return self._reply(503, {"error": "the runner is not running"})
            if what not in LOCAL_EDITS:
                return self._reply(404, {"error": "no such action"})
            if self.headers.get(LOCAL_HEADER) != "1" or \
                    not (self.headers.get("Content-Type") or "").startswith("application/json"):
                return self._reply(403, {"error": "poolhound local only"})
            try:
                n = int(self.headers.get("Content-Length") or 0)
                if n < 0:
                    raise ValueError("negative length")
                if n > 16384:
                    return self._reply(413, {"error": "too large"})
                body = json.loads(self.rfile.read(n) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("not an object")
            except Exception:
                return self._reply(400, {"error": "expected a JSON object"})
            if what == "press":
                # One circuit's On or Off, as the app presses it: validated,
                # the Guard's cooldown, the app's off after on an ON, a wake and
                # a read-back -- about half a minute, so started, not waited on.
                cmd, err = runner.local_press(body)
                if cmd is None and err is None:
                    return self._reply(422, {"error": "not a circuit poolhound switches",
                                             "direct": True})
                if err:
                    return self._reply(400, {"error": err})
                dev = cmd["device"]
                with _LOCAL_PRESSING_LOCK:
                    if dev in _LOCAL_PRESSING:
                        return self._reply(409, {"error": "that circuit is already being switched"})
                    _LOCAL_PRESSING.add(dev)

                def press_one():
                    try:
                        runner.run_command(cmd, cmd["by"], verify=True)
                    finally:
                        with _LOCAL_PRESSING_LOCK:
                            _LOCAL_PRESSING.discard(dev)
                threading.Thread(target=press_one, daemon=True, name="poolhound-local-press").start()
                return self._reply(202, {"started": True, "what": C.describe(cmd),
                                         "off_after_h": cmd.get("off_after_h")})
            if what == "drain":
                # Open for N minutes or close: about half a minute with the
                # pump started first and the valve's timer read back, so
                # started, not waited on, and one at a time.
                cmd, err = runner.local_drain(body)
                if err:
                    return self._reply(400, {"error": err})
                # A CLOSE TAKES NO SLOT. An open may be waiting minutes for the
                # pump to rest, holding it, and a Close is the one press that
                # must never be turned away; it also cancels that open
                # (Runner.drain_gen), which then gives its minutes back.
                closing = not cmd.get("value")
                if closing and not _LOCAL_DRAIN_CLOSE.acquire(blocking=False):
                    # Still cancels an open pressed since the close under way.
                    runner.cancel_waiting_drain()
                    return self._reply(409, {"error": "the drain is already being closed"})
                if not closing and not _LOCAL_DRAIN.acquire(blocking=False):
                    runner.local_drain_refund(cmd)
                    return self._reply(409, {"error": "the drain is already being opened or closed"})

                _local_drain_said(cmd, "sent", "sent to the Pi")

                def drain():
                    result = {}
                    try:
                        result = runner.run_command(
                            cmd, cmd["by"], rest_inline=True,
                            on_rest=lambda w: _local_drain_said(
                                cmd, "waiting", f"waiting {w:.0f} s for the pump to rest "
                                "after it stopped, then it starts the pump and opens",
                                opens_at=time.time() + w)) or {}
                    except Exception:                             # noqa: BLE001
                        result = {"ok": False}
                        raise
                    finally:
                        _local_drain_said(cmd, *_local_drain_outcome(cmd, result))
                        # ONLY AN OPEN CERTAINLY NOT SENT is refunded: refused
                        # before anything moved, or stopped before the valve
                        # was told to open. A failure after that, or one that
                        # cannot say, keeps its minutes.
                        if result.get("refused") or result.get("not_opened"):
                            runner.local_drain_refund(cmd)
                        (_LOCAL_DRAIN_CLOSE if closing else _LOCAL_DRAIN).release()
                threading.Thread(target=drain, daemon=True, name="poolhound-local-drain").start()
                return self._reply(202, {"started": True, "what": C.describe(cmd),
                                         "id": cmd.get("id")})
            if what == "all_off":
                # Marked at once (a scene under way sends no further ON), then
                # pressed on a thread, since execute() walks every circuit.
                # The outcome of each lands on the activity list.
                if not _LOCAL_ALL_OFF.acquire(blocking=False):
                    return self._reply(409, {"error": "everything is already being switched off"})
                try:
                    cmd = runner.local_all_off()
                except Exception as e:                        # noqa: BLE001
                    _LOCAL_ALL_OFF.release()
                    return self._reply(400, {"error": f"{type(e).__name__}: {e}"[:200]})

                def all_off():
                    try:
                        runner.run_command(cmd, cmd["by"])
                    finally:
                        _LOCAL_ALL_OFF.release()
                threading.Thread(target=all_off, daemon=True, name="poolhound-local-all-off").start()
                return self._reply(202, {"started": True, "what": C.describe(cmd)})
            if what in ("scene/run", "scene/stop"):
                # A scene takes a minute; this server answers one request at
                # a time. Started, and followed on the activity list -- ONE at
                # a time, so a caller cannot pile up threads, each waiting to
                # press the heater. Stop shares the slot: it is several
                # presses with a wake and a read-back each, just the same.
                if not _LOCAL_SCENE.acquire(blocking=False):
                    return self._reply(409, {"error": "a scene is already running or stopping"})

                def run():
                    try:
                        runner.edit(what, body)
                    finally:
                        _LOCAL_SCENE.release()
                threading.Thread(target=run, daemon=True, name="poolhound-local-scene").start()
                return self._reply(202, {"started": True})
            if what == "setpoint":
                # A setpoint the app could send (pump speed, from the page's
                # Set). Refused at once if the app would refuse it; otherwise
                # pressed with wake and read-back, which takes about half a
                # minute, so started rather than waited on -- and behind the
                # scene lock, so the page cannot queue presses either.
                cmd, err = runner.local_setpoint(body)
                if err:
                    return self._reply(400, {"error": err})
                if not _LOCAL_SCENE.acquire(blocking=False):
                    return self._reply(409, {"error": "the Pi is already running a scene or a press"})

                def press():
                    try:
                        runner.run_command(cmd, cmd["by"], verify=True)
                    finally:
                        _LOCAL_SCENE.release()
                threading.Thread(target=press, daemon=True, name="poolhound-local-setpoint").start()
                return self._reply(202, {"started": True, "what": C.describe(cmd)})
            try:
                result, err = runner.edit(what, body)
            except Exception as e:                            # noqa: BLE001
                return self._reply(500, {"error": f"{type(e).__name__}: {e}"[:200]})
            if err:
                return self._reply(400, {"error": err})
            return self._reply(200, {"ok": True, "result": result})

        def _reply(self, code, obj):
            raw = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    # HTTPServer, not ThreadingHTTPServer: this handles a handful of requests a
    # day and a thread per connection is a way for a LAN caller to make the
    # agent allocate.
    return http.server.HTTPServer((CLAIM_HOST, CLAIM_PORT), Handler)


def drain_pump_on():
    """Is the filter pump running, as the panel says now? For drainpump."""
    from . import drainpump
    return any(d.get("id") == drainpump.PUMP and d.get("state") == "on"
               for d in aq_get("/api/devices", fresh=True).get("devices", []))


DRAIN_STATE = os.path.join(STATE_DIR, "drain.json")


def restore_drain(guard, path=DRAIN_STATE, later=None):
    """At start, before any command runs: a drain open when the agent stopped
    has its end re-armed (drainpump.restore). Never raises."""
    from . import drainpump, havalve
    drainpump.STATE = path
    # The panel's programs, read when a drain ends: a pump the filter program
    # has on is left on (drainpump.PROGRAM_RUNS).
    drainpump.PROGRAM_RUNS = lambda: P.runs_now(aq_get("/api/programs", fresh=True),
                                                drainpump.PUMP, dt.datetime.now())
    try:
        until = drainpump.restore(guard, drain_pump_on,
                                  lambda v: aq_set(drainpump.PUMP, v),
                                  later or havalve._later, log=log)
        if until:
            havalve.restored(until)
        return until
    except Exception as e:                               # noqa: BLE001
        log(f"drain not restored ({type(e).__name__})")
        return None


def drain_watch(runner, guard, start=None):
    """The watcher's hook for a drain: the panel reporting the pump stopped,
    while a drain is open, goes to drainpump.pump_went_off() on its own thread
    (a press and a read-back take seconds; the watch must not wait). Closing
    the drain is a command through the runner, so it is recorded and audited
    like any other close."""
    from . import drainpump
    start = start or (lambda f: threading.Thread(target=f, daemon=True,
                                                 name="poolhound-drain-pump").start())

    def close(by):
        runner.run_command(C.new_command("drain", C.DRAIN_DEVICE, 0, by))

    def hook(pairs):
        if ("pump", "0") not in pairs or not drainpump.active().get("drain"):
            return
        start(lambda: drainpump.pump_went_off(
            guard, lambda v: aq_set(drainpump.PUMP, v), close, log=log,
            heating=heater_enabled))
    return hook


def watcher(server, stop, read=None, clock=None, claims=None, activity=None,
            on_change=None):
    """Push a sample the moment the panel's state changes, on its own thread.

    A SECOND THREAD, for the reason sampler() has a docstring about: the two
    jobs are independent and neither may be able to stall the other. The
    heartbeat records the pool every fifteen minutes; this records the moment
    something in it moved, and a pool where nothing moves for a day produces
    nothing here at all.

    THE HEARTBEAT IS NOT REPLACED. It is what makes silence detectable -- a
    panel that has gone unreachable pushes no changes either, and "no changes"
    looks exactly like a quiet afternoon. Losing that would trade an event log
    for a blind spot.

    IT PUSHES A WHOLE SAMPLE, not an event record, and that is what lets this
    be additive: by_day() accumulates the interval each sample REPRESENTS,
    capped at SEG_MAX, rather than counting rows -- so an extra row at an
    irregular time shortens the span of the one before it and makes runtime
    more accurate, not wrong. A row here needs no new file, no new column list,
    no new loader and no new route.

    `read` and `clock` are injectable so the loop is testable without a panel.
    `on_change(pairs)` hears every settled change, after it is recorded
    (drain_watch, below), and cannot fail the watch.
    """
    read = read or read_sample
    clock = clock or time.monotonic
    watch = ChangeWatch()
    down = Episode("watch", log)
    while not stop.is_set():
        try:
            sample = read()
            down.ok()
            before = watch.known
            now = clock()
            if watch.saw(state_of(sample), now):
                server.push_sample(sample)
                # THE SAMPLE FIRST, THE NOTE SECOND, and the note is allowed to
                # fail on its own. The row is the thing that cannot be
                # recovered later; a missing audit line is a gap in the story
                # of a change that is itself safely recorded.
                changed = [k for k, v in state_of(sample)
                           if dict(before or ()).get(k) != v] if before else []
                door = claims.take(now) if claims else None
                try:
                    server.push_note(changed, door)
                except Exception as e:
                    log(f"change note failed: {type(e).__name__}: {e}")
                # AND POOLHOUND LOCAL'S LIST, which is local and cannot fail the
                # watch: Activity swallows its own errors.
                pairs = [(k, v) for k, v in state_of(sample) if k in changed]
                record_change(activity, pairs, door)
                if on_change:
                    try:
                        on_change(pairs)
                    except Exception as e:                # noqa: BLE001
                        log(f"change hook failed: {type(e).__name__}: {e}")
                log("panel changed — pushed a sample"
                    + (f" ({door})" if door else ""))
        except Exception as e:
            # Never fatal, exactly as the sampler is not. A panel that is
            # briefly unreachable must not end the watch for the rest of the
            # day, and this thread holds no state that an exception corrupts:
            # ChangeWatch only ever advances on a successful push.
            down.failed(e)
        stop.wait(WATCH_EVERY)


def serve_stream(server, runner, link):
    """Run every command the open stream delivers, until it closes.

    Its own function so the loop can be driven without a server. `link`
    carries the reconnect backoff (reset by a real command) and whether an
    odd message has already been logged.
    """
    # Connected (again): whatever changed on either side while the link was
    # down is exchanged now.
    runner.wake.set()
    for cmd in server.stream():
        # NOT AN OBJECT IS NOT A COMMAND, and it must not end the stream:
        # cmd.get() raised, the loop reconnected at once with backoff just
        # reset to one second, and the server -- which would send the same
        # thing again -- had the agent in a tight reconnect loop.
        if not isinstance(cmd, dict):
            if not link.get("odd_warned"):
                link["odd_warned"] = True
                log(f"  stream sent a {type(cmd).__name__}, not a command; "
                    f"ignored (said once)")
            continue
        link["backoff"] = 1.0
        if cmd.get("type") == "sync":
            # The server's scenes or schedules changed. Not a command.
            runner.wake.set()
            continue
        # The runner records the activity row BEFORE the ack, which is a
        # network call of up to 20s: the watcher sees the panel move within
        # about ten, and finding no app row yet it would credit the change to
        # the panel. It also reads the panel back and pushes it, on its own
        # thread, for a command that did something.
        result = runner.run_command(cmd)
        server.ack(cmd.get("id"), result)


def main():
    ap = argparse.ArgumentParser(description="poolhound agent (runs on the Pi)")
    # NO DEFAULT HOST. This defaulted to one household's server, compiled into
    # every copy of a repository meant to be opened -- so somebody else's Pi,
    # started without --server, would have pointed its agent at our machine and
    # presented its bearer token there. It fails closed now: the address is
    # required, and the error says where to put it.
    # ONE SPELLING NOW, AND THE MIGRATION IS WHY IT TOOK A WHILE. This carried a
    # fallback to an older variable named after the server itself — which was
    # both a compatibility shim and the last place a tracked file named this
    # deployment's host. The variable is set in /etc/poolhound/agent.env ON THE
    # PI, a hand-maintained file no deploy touches: update-pi.sh rsyncs the code
    # and restarts the unit, and ships neither the unit file nor this one. So
    # dropping the fallback before the Pi was changed would have left a
    # correctly-deployed agent unable to find the server at its next restart,
    # with update-pi.sh --check reporting the revision as current — the exact
    # shape of failure this project keeps writing checks about.
    #
    # The order was therefore: rename the key on the Pi (the deployed agent
    # already read POOLHOUND_SERVER first), restart, confirm a sample landed at
    # the restart timestamp, and only then delete this. Done 2026-10-07.
    ap.add_argument("--server", default=os.environ.get("POOLHOUND_SERVER"))
    ap.add_argument("--token-file", default="/etc/poolhound/agent.token")
    ap.add_argument("--once", action="store_true", help="push one sample and exit")
    ap.add_argument("--insecure", action="store_true", help="skip TLS verification")
    a = ap.parse_args()
    if not a.server:
        ap.error("no server address. Pass --server https://<host>, or set "
                 "POOLHOUND_SERVER in /etc/poolhound/agent.env — the unit file "
                 "reads it from there.")

    try:
        with open(a.token_file) as f:
            token = f.read().strip()
    except OSError:
        sys.exit(f"no agent token at {a.token_file} — create it, chmod 600, and it "
                 f"must match the one the server was given")
    if os.stat(a.token_file).st_mode & 0o077:
        sys.exit(f"{a.token_file} is readable by others — chmod 600 it")

    os.makedirs(STATE_DIR, exist_ok=True)
    server = Server(a.server, token, verify=not a.insecure)

    if a.once:
        s = read_sample()
        log(f"sample: pump={s['pump']} swg={s['swg_pct']} pool={s['pool_temp']}")
        log(f"pushed, status {server.push_sample(s)}")
        return 0

    guard = Guard()
    # Before the runner starts, so no command can count a pump press the
    # restored drain then takes for its own (drainpump.restore).
    restore_drain(guard)
    link = {"backoff": 1.0, "odd_warned": False}
    log(f"agent up; panel {AQUALINK}, server {a.server}")
    # AqualinkD's own schedules are cron lines, and cron runs them in THIS
    # machine's zone; poolhound means the pool's. Said once, at start, and
    # nothing is written but the journal line.
    skew = tz_mismatch()
    if skew:
        log(skew)

    # Sampling is independent of the command stream and runs on its own thread,
    # so a healthy-but-idle stream cannot stall it and a dead stream cannot stop
    # the pool being recorded. Daemon so a KeyboardInterrupt still exits.
    stop = threading.Event()
    threading.Thread(target=sampler, args=(server, stop), daemon=True,
                     name="poolhound-sampler").start()
    global _REPORT
    def _report_now():
        with server._req("/api/agent/schedules", read_schedules(), "POST", 20):
            pass
    _REPORT = _report_now
    # The heartbeat and the watch are separate threads on purpose; see both
    # docstrings. One answers "what is the pool doing", the other "when did it
    # change", and a pool that is quiet must still produce the first.
    claims = Claims()
    # What poolhound local's activity list reads. See Activity.
    activity = Activity()
    # THE PI RUNS THE SCENES AND SCHEDULES, and keeps them in step with the
    # server only when either side changed (pirunner.py, docs/LOCAL-AND-SYNC.md).
    # Every command, from the server or from here, goes through it, so one
    # lock serialises them and every one gets its automatic off recorded.
    from . import pirunner
    from . import drainpump
    runner = pirunner.Runner(
        execute, guard, read_sample, server=server, log=log,
        drain_rest=lambda cmd: drainpump.rest_s(guard, drain_pump_on, heater_enabled),
        record=lambda cmd, result, source: record_command(activity, cmd, result, source),
        after_ok=lambda cmd: (cmd.get("action") in ("set", "setpoint", "heat", "all_off")
                              and threading.Thread(target=confirm_and_push, args=(server, cmd),
                                                   daemon=True, name="poolhound-confirm").start()))
    # An open that waited for the pump acked "waiting" at once; its outcome
    # follows as a second ack, which the server records over the first.
    runner.after_deferred = lambda cmd, result: server.ack(cmd.get("id"), result)
    runner.start()
    global _RUNNER
    _RUNNER = runner
    # Both kinds of equipment schedule, read off AqualinkD (programs.py), and
    # with them the runner's health -- so started AFTER the runner: the first
    # report went out without it, and Pool control said the Pi had not
    # reported its scheduler for the next half hour.
    threading.Thread(target=schedules_reporter, args=(server, stop), daemon=True,
                     name="poolhound-schedules").start()
    # RECORD-ONLY, ON LOOPBACK. See CLAIM_HOST for what this can and cannot do.
    # A failure to bind is not fatal: the watch is the floor and still captures
    # every change from every door, with no door named.
    try:
        claim_srv = claim_server(claims, activity=activity, runner=runner)
        threading.Thread(target=claim_srv.serve_forever, daemon=True,
                         name="poolhound-claims").start()
        log(f"claims on http://{CLAIM_HOST}:{CLAIM_PORT}/claim, "
            f"activity at /activity")
    except OSError as e:
        # NAMES THE FIX, because the first time this fired it said only that
        # the address was in use -- true, and silent about the one-line remedy.
        log(f"claim endpoint not listening on {CLAIM_HOST}:{CLAIM_PORT} "
            f"({type(e).__name__}: {e})")
        log(f"  set POOLHOUND_CLAIM_PORT to a free port in "
            f"/etc/poolhound/agent.env if something else holds it")
        log(f"  changes are still captured from every door; none will be named")
    threading.Thread(target=watcher, args=(server, stop),
                     kwargs={"claims": claims, "activity": activity,
                             "on_change": drain_watch(runner, guard)},
                     daemon=True, name="poolhound-watcher").start()
    # THE WATER METERS AND THE DRAIN VALVE, if this Pi has them
    # (docs/WATER-METERS.md). Read off Home Assistant; nothing set, nothing
    # started, and a bad setting is said once and costs the samples nothing.
    from . import hameters
    hameters.start(server, stop, log)

    # THE CLOCK STARTS AT LAUNCH, not at first contact. Otherwise link_age()
    # is None until the stream opens and the watchdog would ping forever on a
    # process that never connected at all -- which is the failure it is for.
    link_alive()
    if os.environ.get("NOTIFY_SOCKET"):
        threading.Thread(target=systemd_watchdog, args=(stop,), daemon=True,
                         name="poolhound-watchdog").start()
        log(f"systemd watchdog: pinging while the link is under "
            f"{LINK_STALE_S}s old")

    while True:
        try:
            serve_stream(server, runner, link)
            log("stream closed by the other end")
        except KeyboardInterrupt:
            log("stopping")
            stop.set()
            return 0
        except (urllib.error.URLError, socket.timeout, ssl.SSLError, OSError) as e:
            log(f"stream lost ({type(e).__name__}); retrying in {link['backoff']:.0f}s")
        except Exception as e:
            log(f"unexpected {type(e).__name__}: {e}; retrying in {link['backoff']:.0f}s")
        # This link drops: the wifi here runs around -63 dBm and has before.
        # Backoff keeps a server outage from becoming a connection storm.
        time.sleep(link["backoff"])
        link["backoff"] = min(link["backoff"] * 2, 60.0)

if __name__ == "__main__":
    sys.exit(main())
