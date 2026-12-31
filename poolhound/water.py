"""Water in and water out: the fill meter, the drain meter, the drain valve.

docs/WATER-METERS.md owns the design. This module is its Phase 1, the
collecting half: what a reading is, what is refused, and how it is stored. The
deriving half -- runs, gallons between two lab results, the balance -- is
Phase 2 and will live here too, so that no two tabs can disagree about a
gallon.

WHAT A METER SENDS IS A RUN COUNTER, NOT A RUNNING TOTAL. Measured on the
drain meter, 2026-12-22: the RESTMO entity named `instant_flow_rate` counts up
from zero while water flows, holds its last value after the flow stops, and
starts from zero at the next run. So a stored reading is "how far the run in
progress, or the last one, had got", and a fall is the next run starting.

THE UNIT IS CONFIGURED, NEVER READ OFF HOME ASSISTANT'S LABEL. That meter's
label says `0.1L` and its numbers are whole litres: 121.3 on the meter was the
32 gallons the RESTMO app showed. Believing the label would store every drain
at a tenth of its size. The agent sends the unit it was told
(POOLHOUND_METER_UNIT), and `raw` and `unit` are kept beside the converted
figure, so a wrong setting is correctable afterwards.

AN IDLE METER SAYS NOTHING. The same meters went from one evening to the next
morning without a single report, because nothing flowed. So nothing here
grades a meter on how recently it reported: a silent meter is the ordinary
case. What can be judged is whether the agent reached Home Assistant (the
status file below), whether Home Assistant calls the meter unavailable, and
whether the drain counted water while the valve was open.
"""
import csv
import datetime as dt
import json
import math
import os
import re

from . import config, locking
from .values import CLOCK_SKEW, when

# THE COLUMN LIST, in one place (CLAUDE.md: every writer of a shared CSV calls
# locking.append_row, and a column list lives in ONE place).
COLS = ("ts", "role", "counter_gal", "raw", "unit", "battery", "read_at", "by")
FILE = "meters.csv"
LOCK = "meters"
STATUS = "meters-status.json"

METER_ROLES = ("fill", "drain")
VALVE_ROLES = ("valve",)
ROLES = METER_ROLES + VALVE_ROLES

# Litres become gallons here and nowhere else.
UNITS = {"L": 0.264172052, "gal": 1.0}

# A PLAUSIBILITY BOUND IN GALLONS, NOT A UNIT. A run counter larger than the
# whole pool several times over is a misread or a unit set wrong by a factor
# of a thousand, not a drain. (CLAUDE.md has the story of a temperature
# ceiling left on a salt reading; this one is named for what it bounds.)
METER_MAX_GAL = 50_000

# What Home Assistant says when it cannot see a device. Stored as said, with
# no figure, because "the meter could not be seen" is a fact worth keeping and
# a zero would be a reading nobody took.
GONE = ("unavailable", "unknown")
VALVE_STATES = {"on": "open", "off": "closed"}

# A reading older than the newest one already stored for its role by more
# than this is a replay, not a retry: a retry arrives within minutes.
REPLAY = dt.timedelta(days=1)

# How much of the file's tail is read to find duplicates. A duplicate only
# arrives from the agent retrying a push it is not sure landed.
TAIL = 256 * 1024

_STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?([+-]\d{2}:?\d{2}|Z)")
_HA_WORD = re.compile(r"[A-Za-z0-9_ .:-]{0,80}")


def gallons(raw, unit):
    """A meter's figure in US gallons, or ValueError saying why it is not one."""
    if unit not in UNITS:
        raise ValueError(f"unit {unit!r} is not one of {', '.join(UNITS)}")
    try:
        v = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{raw!r} is not a number")
    if not math.isfinite(v) or v < 0:
        raise ValueError(f"{raw!r} is not a finite, non-negative figure")
    g = v * UNITS[unit]
    if g > METER_MAX_GAL:
        raise ValueError(f"{g:.0f} gallons is past the {METER_MAX_GAL} gallon "
                         f"plausibility bound; check the unit")
    return round(g, 3)


def stamp(text):
    """Home Assistant's ISO time, as the local-with-offset form we store."""
    text = str(text or "").strip()
    if not _STAMP.fullmatch(text):
        raise ValueError("a reading needs an ISO timestamp with an offset")
    # Parsed by values.when(), which owns it, to naive-local, then given this
    # machine's offset back: the form every other writer stores.
    t = when(text)
    if t is None:
        raise ValueError("a reading needs an ISO timestamp with an offset")
    return t.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


def battery(v):
    """A battery percent, '' when absent, or ValueError."""
    if v in (None, ""):
        return ""
    try:
        b = float(v)
    except (TypeError, ValueError):
        if str(v).strip().lower() in GONE:
            return ""
        raise ValueError(f"battery {v!r} is not a number")
    if not math.isfinite(b) or not 0 <= b <= 100:
        raise ValueError(f"battery {v!r} is not a percent")
    return f"{b:g}"


def validate(reading, now=None):
    """One reading as the agent sent it -> the row to store, or ValueError.

    Refused: an unknown role, a time that is not ISO with an offset or is in
    the future, a meter figure that is not finite or not in a known unit, a
    valve state that is neither on nor off nor unseen, and a battery that is
    not a percent.
    """
    now = now or dt.datetime.now()
    role = str(reading.get("role") or "")
    if role not in ROLES:
        raise ValueError(f"role {role!r} is not one of {', '.join(ROLES)}")
    ts = stamp(reading.get("ts"))
    if when(ts) > now + CLOCK_SKEW:
        raise ValueError(f"{ts} is in the future")
    raw = str(reading.get("raw") if reading.get("raw") is not None else "").strip()
    row = {"ts": ts, "role": role, "counter_gal": "", "raw": raw, "unit": "",
           "battery": battery(reading.get("battery")), "by": "agent"}
    if raw.lower() in GONE:
        row["raw"] = raw.lower()
        return row
    if role in VALVE_ROLES:
        if raw.lower() not in VALVE_STATES:
            raise ValueError(f"a valve is on, off or unavailable, not {raw!r}")
        row["raw"] = VALVE_STATES[raw.lower()]
        return row
    unit = str(reading.get("unit") or "")
    row["counter_gal"] = f"{gallons(raw, unit):g}"
    row["unit"] = unit
    return row


def _tail(path):
    if not os.path.exists(path):
        return []
    with open(path, "rb") as f:
        size = os.fstat(f.fileno()).st_size
        f.seek(max(0, size - TAIL))
        chunk = f.read().decode("utf-8", "replace")
    lines = chunk.splitlines()
    if size > TAIL and lines:
        lines = lines[1:]               # mid-row after the seek
    elif lines:
        lines = lines[1:]               # the header
    out = []
    for f in csv.reader(lines):
        if len(f) >= 4:
            out.append(dict(zip(COLS, f)))
    return out


def ingest(body, cfg, now=None):
    """POST /api/agent/meter: what the agent read off Home Assistant.

    The body is {"read_at", "ha", "readings": [{role, ts, raw, unit, battery}]}.
    Each reading is validated on its own and the good ones are stored: one
    meter sending nonsense must not stop the valve's open-and-shut rows, which
    are what the drain-open alarm reads. A reading already stored (same role,
    time and figure) is skipped silently, because the agent re-sends its whole
    state hourly so that the status below stays fresh.

    The status file is written on every push, readings or none: it is how the
    server tells "the meters are quiet" from "the agent cannot reach Home
    Assistant", and an idle meter is the ordinary case.
    """
    if not isinstance(body, dict):
        return None, "a meter push is a JSON object"
    readings = body.get("readings")
    if not isinstance(readings, list) or len(readings) > 50:
        return None, "a meter push needs a list of at most 50 readings"
    now = now or dt.datetime.now()
    ha = str(body.get("ha") or "")
    if not _HA_WORD.fullmatch(ha):
        ha = "unreadable"
    read_at = ""
    try:
        read_at = stamp(body.get("read_at")) if body.get("read_at") else ""
    except ValueError:
        read_at = ""
    data = config.data_dir(cfg)
    path = os.path.join(data, FILE)
    stored, refused, kept = 0, [], {}
    until = _drain_until(body.get("drain_until"), now)
    if until is None:
        # KEPT FROM THE LAST PUSH THAT HAD ONE. The Pi forgets its drain when
        # the run's timer fires, which is the moment a valve that does not
        # shut needs the end remembered; asked_until() decides whether an end
        # belongs to the opening being judged.
        until = (status(cfg, data) or {}).get("drain_until")
    with locking.exclusive(data, LOCK):
        tail = _tail(path)
        seen = {(r["role"], r["ts"], r["raw"]) for r in tail}
        newest = {}
        for r in tail:
            t = when(r["ts"])
            if t and (r["role"] not in newest or t > newest[r["role"]]):
                newest[r["role"]] = t
        for rd in readings:
            if not isinstance(rd, dict):
                refused.append({"role": "", "why": "a reading is a JSON object"})
                continue
            try:
                row = validate(rd, now)
            except ValueError as e:
                refused.append({"role": str(rd.get("role") or "")[:16], "why": str(e)})
                continue
            kept[row["role"]] = {"ts": row["ts"], "raw": row["raw"],
                                 "battery": row["battery"]}
            t = when(row["ts"])
            last = newest.get(row["role"])
            if last and t < last - REPLAY:
                refused.append({"role": row["role"],
                                "why": f"{row['ts']} is more than a day older than "
                                       f"the newest reading already stored"})
                continue
            key = (row["role"], row["ts"], row["raw"])
            if key in seen:
                continue
            row["read_at"] = read_at
            locking.append_locked(path, COLS, row)
            seen.add(key)
            newest[row["role"]] = max(t, last) if last else t
            stored += 1
        _write_status(data, {"received_at": now.astimezone().isoformat(timespec="seconds"),
                             "read_at": read_at, "ha": ha, "roles": kept,
                             # Whether the Pi can open the drain. A boolean
                             # and nothing else: the page offers the buttons
                             # on it, and the agent refuses regardless.
                             "control": body.get("control") is True,
                             "drain_until": until})
    return {"stored": stored, "refused": refused}, None


_OFFSET_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:[+-]\d\d:?\d\d|Z)")


def _drain_until(raw, now):
    """The end of the drain the Pi opened, as an ISO stamp, or None.

    A stamp with its offset, no older than a day and no further ahead than
    the longest run: anything else is not believed, and the ceiling stands.
    """
    from .commands import DRAIN_MAX_MIN
    if not isinstance(raw, str) or not _OFFSET_STAMP.fullmatch(raw):
        return None
    t = when(raw)                         # local, naive, as every reading is
    if not t:
        return None
    n = now.astimezone().replace(tzinfo=None) if now.tzinfo else now
    if not n - dt.timedelta(days=1) <= t <= n + dt.timedelta(minutes=DRAIN_MAX_MIN + 60):
        return None
    return raw


def _write_status(data, st):
    path = os.path.join(data, STATUS)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(st, f, sort_keys=True)
    os.replace(tmp, path)


def status(cfg=None, data=None):
    """The last push's status, or None if the agent has never pushed one."""
    data = data or config.data_dir(cfg)
    try:
        with open(os.path.join(data, STATUS), encoding="utf-8") as f:
            st = json.load(f)
        return st if isinstance(st, dict) else None
    except (OSError, ValueError):
        return None


def valve_open_since(rows):
    """When the drain valve opened, if its newest row says open; else None.

    The opening is the first of the unbroken run of `open` rows at the end, so
    a valve reported open five times is still one opening, dated by the first.
    """
    vs = sorted(((when(r.get("ts")), r.get("raw")) for r in rows
                 if r.get("role") == "valve" and when(r.get("ts"))),
                key=lambda p: p[0])
    since = None
    for t, raw in vs:
        if raw == "open":
            since = since or t
        elif raw == "closed":
            since = None
        # "unavailable" says nothing about the valve, so it neither opens
        # nor closes the run.
    return since


# ------------------------------------------------------------------ alerts
#
# What bin/watch says about the water, decided here and sent there. Each
# problem is a key with how long it must have lasted before it is said
# (`after`), how often it is said again while it lasts (`remind`), and the
# words. watch.py keeps when each one began; this module never sends.

# A DRAIN IS ALARMED FOR NOT SHUTTING, NOT FOR BEING LONG. An open drain
# empties the pool at about 190 gallons an hour (12.0 L/min, calibrated on
# 2026-12-22), and it was alarmed at two hours until a storm on 2026-12-29
# needed hours of draining and the critical alarm fired on every run asked
# for. The fault is a valve that outlives its run: the Pi pushes when the run
# it opened ends (`drain_until`), and OVERRUN_MIN past that, still open, is
# said. A run with no known end -- opened from Smart Life, or a Pi that has
# forgotten -- is said past the longest run the product offers, plus the same
# grace. `[meters] drain_open_h` replaces that ceiling.
OVERRUN_MIN = 10
DRAIN_OPEN_H = None          # the ceiling, in hours; None is DRAIN_MAX_MIN + OVERRUN_MIN


def ceiling_h(open_h=None):
    """Hours open past which any drain is said, whatever it was asked for."""
    if open_h:
        return float(open_h)
    from .commands import DRAIN_MAX_MIN
    return (DRAIN_MAX_MIN + OVERRUN_MIN) / 60


def asked_until(st, since):
    """When the run that opened at `since` was asked to end, if the Pi said.

    Only an end that can belong to this opening counts: after it, and no
    further on than the longest run. An end from an earlier drain is before
    this one opened; one further ahead is a clock that moved.
    """
    from .commands import DRAIN_MAX_MIN
    u = when(str((st or {}).get("drain_until") or ""))
    if not u or not since:
        return None
    if since < u <= since + dt.timedelta(minutes=DRAIN_MAX_MIN + OVERRUN_MIN):
        return u
    return None


# A drain is judged once it has SHUT, never while it is open. MEASURED
# 2026-12-28/29: the meter's reports can reach Home Assistant hours late --
# after a restart of it, or when somebody opens the meter in the Smart Life
# app -- and arrive carrying the whole run, so silence during a drain is not
# a drain nothing counted. Half an hour after the close with no figure for
# the run is worth a word, because opening the app is what fetches it.
NO_COUNT_AFTER_CLOSE_MIN = 30
# The agent pushes the meters hourly at the least, so three hours without a
# push is the reader stopped, not a quiet pool.
READER_STALE_H = 3.0
# A DRAIN THAT RUNS BUT BARELY MOVES WATER. MEASURED 2026-12-28/30: a filter
# mesh inside the drain meter clogged over two days, and the drain ran at
# 10.6 L/min, then 5.9, 3.6 and finally 1.3 -- a nine-hour drain overnight
# took 62 L, what five minutes takes with the mesh out. Every other alarm
# here passed it: it was counted, and it was shorter than the ceiling. Under
# SLOW_FRACTION of the drain's usual rate, over at least SLOW_SPAN_MIN of
# figures the meter actually sent, is said. Judged only from figures that
# arrived -- a late meter is silence, never a slow drain (see above).
SLOW_FRACTION = 0.5
SLOW_SPAN_MIN = 15
LOW_BATTERY = 20
LABEL = {"fill": "fill meter", "drain": "drain meter", "valve": "drain valve"}

H = dt.timedelta(hours=1)


def usual_gpm(rows, cfg=None):
    """The rate a healthy drain runs at, for judging a slow one, or None.

    `[meters] drain_gpm` FIRST, because it is the calibrated figure and the
    median of measured drains is pulled down by the very clog this is for;
    the measured median only when it is not set.
    """
    try:
        v = float(((cfg or {}).get("meters") or {}).get("drain_gpm") or "nan")
    except (TypeError, ValueError):
        v = float("nan")
    if math.isfinite(v) and v > 0:
        return v
    return drain_rate(rows)[0]


def _run_figures(rows, opened, until=None):
    """[(t, gal)] the drain meter sent for the run that opened at `opened`.

    The figure held from the run before, re-reported after the opening, is
    not this run's water and is dropped.
    """
    figs = _figures(rows, "drain")
    held = None
    for t, g in figs:
        if t < opened:
            held = g
    # ANYWHERE in the run, not only at its start. MEASURED 2026-12-29 15:15:52:
    # the held 283.3 arrived in the same second as the new run's 6.4, between
    # it and 6.6, and was taken as the run's total; the run was 173 L.
    return [(t, g) for t, g in figs
            if opened <= t and (until is None or t < until) and g != held]


def _segments(run):
    """`run` split where the meter's counter went BACK, each a list of (t, gal).

    MEASURED 2026-12-29: with a clogged mesh the drain slowed to a trickle and
    the meter began a run of its own while the valve stayed open -- 62.4 L,
    then 0.1 eleven seconds later, counting again. Read as one run, its
    highest figure dropped everything after the reset. Each stretch is
    counted to its own highest figure, and the drain's water is their sum.
    """
    # A drop is a reset only if the count goes on FROM it. A lower figure the
    # next one climbs back over, or one nothing follows, is a stray: one
    # 35.1 arrived a minute after a 208 L drain shut.
    out = []
    for i, (t, g) in enumerate(run):
        if out and g < out[-1][-1][1]:
            nxt = run[i + 1][1] if i + 1 < len(run) else None
            if nxt is not None and nxt >= out[-1][-1][1]:
                continue
            out.append([])
        elif not out:
            out.append([])
        out[-1].append((t, g))
    return out[:1] + [sg for sg in out[1:] if len(sg) >= 2]


def open_rate(rows, opened, until=None):
    """(gallons a minute, minutes it is over) for the drain open now, or None.

    With `until`, for the drain that opened at `opened`, from figures before
    it: how fast it was running when it ended.

    Over the newest SLOW_SPAN_MIN or more of what the meter sent, from the
    opening (the run counter starts at nought there) when nothing later is
    far enough back. Only figures that ARRIVED are used: a burst that came
    late carries the volume it counted, so the span ending on it is honest,
    and a silence ends no span at all.
    """
    segs = _segments(_run_figures(rows, opened, until))
    if not segs:
        return None
    # Only the stretch since the meter last started its count: across a
    # reset the difference is not water. The opening is nought only for the
    # first stretch; after a reset the zero point is not known.
    run = segs[-1]
    t_n, g_n = run[-1]
    span = dt.timedelta(minutes=SLOW_SPAN_MIN)
    start = None
    for t, g in ([(opened, 0.0)] if len(segs) == 1 else []) + run[:-1]:
        if t_n - t >= span:
            start = (t, g)
    if not start:
        return None
    mins = (t_n - start[0]).total_seconds() / 60
    return (g_n - start[1]) / mins, mins


def problems(rows, st, now, open_h=DRAIN_OPEN_H, agent_ok=True, gpm=None):
    """{key: alert} for everything wrong with the water's instruments now.

    `rows` is meters.csv, `st` the agent's last status (or None: no meters
    configured, or never pushed, and nothing to say), `agent_ok` whether the
    agent's samples are arriving -- when they are not, the pool controller's
    own alarm already says so and a second one about its meters is noise.
    `gpm` is the drain's usual rate (usual_gpm()); without it a slow drain
    is not judged.
    """
    out = {}
    since = valve_open_since(rows)
    slow = _slow(rows, since, gpm)
    if slow:
        out["drain_slow"] = slow
    if since:
        open_for = now - since
        hrs = open_for.total_seconds() / 3600
        grace = dt.timedelta(minutes=OVERRUN_MIN)
        end = asked_until(st, since)
        alert = None
        if end and now >= end + grace:
            asked = (end - since).total_seconds() / 60
            alert = (f"The drain valve is still open past its {asked:.0f}-minute run",
                     f"Open since {since.strftime('%-d %b %H:%M')}, due shut "
                     f"{end.strftime('%H:%M')}")
        elif open_for >= dt.timedelta(hours=ceiling_h(open_h)):
            alert = (f"The drain valve has been open {hrs:.1f} hours",
                     f"Open since {since.strftime('%-d %b %H:%M')}")
        if alert:
            out["drain_open"] = {
                "after": dt.timedelta(0), "remind": H, "severity": "critical",
                "urgent": True, "group": None,
                "title": alert[0], "subtitle": alert[1],
                "message": ("An open drain lowers the pool by roughly 190 gallons an "
                            "hour, and this one has outlived the run it was opened "
                            "for, or is longer than any run poolhound offers. Press "
                            "Close it now on the Control tab's Pool drain card, or "
                            "close it from Smart Life. The valve shuts itself on its "
                            "own timer, so one still open now is either set for a "
                            "longer drain than poolhound knows of, or not shutting."),
            }
    runs = drain_runs(rows)
    if runs:
        o, c, gal = runs[-1]
        if gal is None and now - c >= dt.timedelta(minutes=NO_COUNT_AFTER_CLOSE_MIN):
            mins = (c - o).total_seconds() / 60
            out["drain_not_counted"] = {
                "after": dt.timedelta(0), "remind": 24 * H, "severity": "serious",
                "urgent": False, "group": None,
                "title": "The last drain has no count from the drain meter",
                "subtitle": (f"Open {o.strftime('%-d %b %H:%M')} for "
                             f"{mins:.0f} minutes"),
                "message": ("Open the drain meter in the Smart Life app: its "
                            "reports can stop reaching Home Assistant, and opening "
                            "it there makes the gateway send the run's total. If "
                            "the app shows nothing for this drain either, no water "
                            "flowed -- a hand valve shut, or the pump off. A drain "
                            "nothing counted is one the chemistry cannot account "
                            "for.")}
    if not st:
        return out
    got = when(str(st.get("received_at") or ""))
    if agent_ok and got and now - got >= dt.timedelta(hours=READER_STALE_H):
        out["meter_reader"] = {
            "after": dt.timedelta(0), "remind": 24 * H, "severity": "serious",
            "urgent": False, "group": "collectors",
            "title": "The water meters are not being read",
            "subtitle": f"Last read {got.strftime('%-d %b %H:%M')}",
            "message": ("The Pi's agent pushes the meters at least hourly and has "
                        "not for hours, while its panel samples still arrive. Its "
                        "meter thread has stopped or never started: "
                        "journalctl -u poolhound-agent says which.")}
        return out
    ha = str(st.get("ha") or "")
    if ha and ha != "ok":
        out["home_assistant"] = {
            "after": H, "remind": 24 * H, "severity": "serious",
            "urgent": False, "group": "collectors",
            "title": "The Pi cannot read Home Assistant",
            "subtitle": f"The meter reader gets {ha}",
            "message": ("Nothing is lost while this lasts if no water moves: each "
                        "meter holds its last run. A run that starts while the last "
                        "one was never read is lost. Check Home Assistant is up on "
                        "the Pi, and that the token in /etc/poolhound/ha.token is "
                        "still valid.")}
        return out
    for role, r in sorted((st.get("roles") or {}).items()):
        name = LABEL.get(role, role)
        if str(r.get("raw") or "") in GONE:
            out[f"unseen_{role}"] = {
                "after": 6 * H, "remind": 24 * H, "severity": "serious",
                "urgent": False, "group": "collectors",
                "title": f"Home Assistant cannot see the {name}",
                "subtitle": "It has said unavailable for hours",
                "message": ("Its gateway is offline, or its battery is flat. The "
                            "Smart Life app shows which; a gateway can be unplugged "
                            "and plugged back in, and a device the app cannot reach "
                            "may have to be paired again.")}
        try:
            b = float(r.get("battery") or "nan")
        except ValueError:
            continue
        if math.isfinite(b) and b < LOW_BATTERY:
            out[f"battery_{role}"] = {
                "after": dt.timedelta(0), "remind": 7 * 24 * H,
                "severity": "critical" if role == "valve" else "info",
                "urgent": role == "valve", "group": "collectors",
                "title": f"The {name}'s battery is at {b:.0f}%",
                "subtitle": "Replace it soon",
                "message": ("A valve whose battery dies while it is open is the worst "
                            "way for this to fail: the pool drains until somebody "
                            "notices." if role == "valve" else
                            "A meter with a flat battery counts nothing, and the "
                            "water it misses cannot be recovered.")}
    return out


def _slow(rows, since, gpm):
    """The drain_slow alert, or None.

    The drain open now when its rate can be judged; otherwise the last one
    that finished, so an alert already said does not end, and come back, at
    the opening of a drain too young to judge. A drain shorter than
    SLOW_SPAN_MIN, or one nothing counted, is not judged (drain_not_counted
    covers the second).
    """
    if not gpm or gpm <= 0:
        return None
    got = open_rate(rows, since) if since else None
    if got:
        rate, mins = got
        when_s = f"Open since {since.strftime('%-d %b %H:%M')}"
        now_s = "is draining"
    else:
        # The newest finished drain that CAN be judged: a ten-minute test
        # after a slow drain is no evidence the slow one was fixed, and
        # taking it ended the alert and raised it again half an hour later.
        span = dt.timedelta(minutes=SLOW_SPAN_MIN)
        runs = [r for r in drain_runs(rows) if r[2] is not None and r[1] - r[0] >= span]
        if not runs:
            return None
        o, c, gal = runs[-1]
        mins = (c - o).total_seconds() / 60
        # How fast it ran at the END, as an open drain is judged, not its
        # average: a mesh clogging during a drain averages fast. MEASURED
        # 2026-12-29: 1.4 gpm when it shut, 1.85 averaged, and the alert
        # ended at the close and came back at the next drain.
        end = open_rate(rows, o, c + dt.timedelta(seconds=1))
        rate = end[0] if end else gal / mins
        when_s = f"Open {o.strftime('%-d %b %H:%M')} for {mins:.0f} minutes"
        now_s = "drained"
    if rate >= SLOW_FRACTION * gpm:
        return None
    return {
        "after": dt.timedelta(0), "remind": 24 * H, "severity": "serious",
        "urgent": False, "group": None,
        "title": (f"The drain {now_s} at {rate:.1f} gallons a minute, "
                  f"against a usual {gpm:.1f}"),
        "subtitle": when_s,
        "message": ("The valve is open and the meter is counting, but little "
                    "water is getting through. On 2026-12-29 this was the "
                    "filter mesh inside the drain meter, clogged; a hand valve "
                    "part shut or the pump running slow does the same. A drain "
                    "this slow takes hours to do what minutes should, and "
                    "every other alarm passes it.")}


def recovered(key):
    """The one line said when a problem that was told of has ended."""
    role = key.split("_", 1)[1] if "_" in key else ""
    name = LABEL.get(role, role)
    return {"drain_open": "The drain valve is shut",
            "drain_not_counted": "The drain meter has reported the last drain",
            "drain_slow": "The drain is running at its usual rate",
            # Retired 2026-12-29; kept so an alert already told ends in words.
            "drain_not_counting": "The drain meter is counting, or the valve is shut",
            "meter_reader": "The water meters are being read again",
            "home_assistant": "The Pi is reading Home Assistant again",
            }.get(key) or (f"Home Assistant can see the {name} again"
                           if key.startswith("unseen_") else
                           f"The {name}'s battery is fine again")


# ------------------------------------------------------------------ telling
#
# THE DRAIN OPENING AND SHUTTING, BY EMAIL, as it happens. Asked for on
# 2026-12-31. Sent by the server the moment the Pi's push carries the valve's
# change (routes_agent.meter, on a thread), and caught up by bin/watch every
# thirty minutes for any that could not be sent then. Both go through
# tell_drain(), which keeps how far it has told in TOLD under its own lock, so
# an edge is told once and an edge that was not delivered is tried again.
# The `drain` switch on Settings ("The drain opens and shuts").
TOLD = "drain-told.json"
TOLD_LOCK = "drain-told"
# An edge older than this when first seen is history, not news: a server back
# after a day down would otherwise mail every drain it missed.
TELL_WITHIN = dt.timedelta(hours=6)


def drain_edges(rows):
    """[(when, "open" | "closed")] each time the valve changed, oldest first.
    `unavailable` says nothing about the valve and is no edge."""
    vs = sorted(((when(r.get("ts")), r.get("raw")) for r in rows
                 if r.get("role") == "valve" and when(r.get("ts"))
                 and r.get("raw") in ("open", "closed")), key=lambda p: p[0])
    out, prev = [], None
    for t, raw in vs:
        if raw != prev and prev is not None:
            out.append((t, raw))
        prev = raw
    return out


def edge_words(rows, st, at, edge):
    """(title, subtitle, message) for one edge."""
    sub = at.strftime("%-d %b at %H:%M")
    if edge == "open":
        end = asked_until(st, at)
        if end:
            mins = (end - at).total_seconds() / 60
            msg = (f"Due to shut at {end.strftime('%H:%M')}, after {mins:.0f} minutes. "
                   "The filter pump runs while it drains.")
        else:
            msg = ("It was not opened through poolhound -- from Smart Life, most "
                   "likely -- so how long it is set for is not known here. The "
                   "valve shuts on its own timer.")
        return "The pool drain opened", sub, msg
    run = next((r for r in drain_runs(rows) if r[1] == at), None)
    if run:
        mins = (run[1] - run[0]).total_seconds() / 60
        msg = f"It was open {mins:.0f} minutes. "
        msg += (f"The drain meter counted {run[2]:.0f} gallons." if run[2] is not None
                else "The drain meter's count for it may arrive later.")
    else:
        msg = "The drain meter's count for it may arrive later."
    return "The pool drain shut", sub, msg


def tell_drain(cfg, now=None, notify=None, rows=None, st=None, data=None):
    """Email each drain opening and shutting not yet told. Returns how many
    were sent. Never raises: the push and the watchdog both call it, and
    neither may fail over an email."""
    try:
        from . import watch
        notify = notify or watch.notify
        data = data or config.data_dir(cfg)
        now = now or dt.datetime.now()
        if rows is None:
            from . import render as R
            rows = R.rows(FILE)
        st = status(data=data) if st is None else st
        edges = drain_edges(rows)
        sent = 0
        with locking.exclusive(data, TOLD_LOCK):
            path = os.path.join(data, TOLD)
            try:
                with open(path, encoding="utf-8") as f:
                    through = when(str(json.load(f).get("through") or ""))
            except (OSError, ValueError, AttributeError):
                through = None

            def save(t):
                tmp = path + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    json.dump({"through": t.isoformat()}, f)
                os.replace(tmp, path)
            if through is None:
                # FIRST LOOK: adopt where the valve is, rather than mailing
                # the whole history.
                if edges:
                    save(edges[-1][0])
                return 0
            for t, edge in edges:
                if t <= through:
                    continue
                if now - t <= TELL_WITHIN:
                    title, sub, msg = edge_words(rows, st, t, edge)
                    ok = notify(title=title, subtitle=sub, message=msg,
                                url=watch.site_url(cfg, "#control"), cfg=cfg,
                                severity="info", group="drain")
                    if not ok:
                        break            # tried again by the next push or watch
                    sent += 1
                save(t)
                through = t
        return sent
    except Exception as e:                                   # noqa: BLE001
        import sys
        print(f"water: drain email not sent: {type(e).__name__}: {e}",
              file=sys.stderr, flush=True)
        return 0


# ------------------------------------------------------------------ draining
#
# How fast the drain runs, how much rain has fallen since the last drain, and
# how long to open it for. docs/WATER-METERS.md, "Opening the drain". Pure:
# rows in, figures out, so the Control tab and the email say the same thing.

# One inch of water over one square foot: 1/12 cubic foot, 7.48 gal a cube.
GAL_PER_SQFT_IN = 7.48052 / 12
# A run shorter than this is a test or a mistake, and its rate is mostly the
# meter's first report arriving late.
RATE_MIN_RUN_MIN = 5
RATE_MIN_RUN = dt.timedelta(minutes=RATE_MIN_RUN_MIN)
# Rain older than this is not what the pool is carrying now: the autofill,
# splash and evaporation have all moved the level since.
RAIN_WINDOW_DAYS = 7
# Net rain under this is not worth a drain; at or over HEAVY_RAIN_IN it is
# said by email as well as on the Control tab. `[meters] heavy_rain_in`.
SUGGEST_MIN_IN = 0.25
HEAVY_RAIN_IN = 1.0


def _figures(rows, role):
    out = []
    for r in rows:
        if r.get("role") != role:
            continue
        t = when(r.get("ts"))
        try:
            g = float(r.get("counter_gal") or "nan")
        except ValueError:
            continue
        if t and math.isfinite(g):
            out.append((t, g))
    return sorted(out, key=lambda p: p[0])


def drain_runs(rows):
    """[(opened, closed, gallons or None)] for every drain that has finished.

    Opened and closed come from the valve, the gallons from the drain meter's
    run counter. The counter holds the last run's figure until the next run
    starts and is re-reported with fresh times, so a figure equal to the one
    held from before the opening is not this run's water.

    A RUN'S FIGURE MAY ARRIVE HOURS AFTER IT CLOSED, and it is still this
    run's. MEASURED 2026-12-28/29: the gateway stopped relaying the meter's
    live reports; a 60-minute drain's 555.5 L reached Home Assistant two hours
    after the valve shut, when Home Assistant restarted, and the next drain's
    first report came 45 minutes into it, already at 373.7 L, when somebody
    opened the meter in the Smart Life app. The counter holds a run until the
    next one starts, so everything up to the next opening is this run's.
    """
    vs = sorted(((when(r.get("ts")), r.get("raw")) for r in rows
                 if r.get("role") == "valve" and when(r.get("ts"))),
                key=lambda p: p[0])
    spans, opened = [], None
    for t, raw in vs:
        if raw == "open":
            opened = opened or t
        elif raw == "closed" and opened:
            spans.append((opened, t))
            opened = None
    # The next opening, finished or not, bounds what a run can claim.
    opens = [o for o, _ in spans] + ([opened] if opened else [])
    out = []
    for i, (o, c) in enumerate(spans):
        nxt = opens[i + 1] if i + 1 < len(opens) else None
        segs = _segments(_run_figures(rows, o, nxt))
        out.append((o, c, sum(max(g for _, g in sg) for sg in segs) if segs else None))
    return out


def drain_rate(rows, cfg=None):
    """(gallons a minute, where that figure came from) or (None, why not).

    MEASURED BEFORE SET: the median of the drains the meter counted, because
    the rate is this pool's pipe and pump and changes as the level falls.
    `[meters] drain_gpm` stands in until one has been measured.
    """
    rates = sorted(g / ((c - o).total_seconds() / 60)
                   for o, c, g in drain_runs(rows)
                   if g and c - o >= RATE_MIN_RUN)
    if rates:
        n = len(rates)
        mid = rates[n // 2] if n % 2 else (rates[n // 2 - 1] + rates[n // 2]) / 2
        return mid, f"measured over {n} drain{'s' if n != 1 else ''}"
    try:
        v = float(((cfg or {}).get("meters") or {}).get("drain_gpm") or "nan")
    except (TypeError, ValueError):
        v = float("nan")
    if math.isfinite(v) and v > 0:
        return v, "from the drain_gpm setting; no drain has been measured yet"
    return None, "no drain has been measured yet, and drain_gpm is not set"


def surface_sqft(cfg=None, shape=None):
    """(square feet of water surface, where from) or (None, why not)."""
    try:
        v = float(((cfg or {}).get("meters") or {}).get("surface_sqft") or "nan")
    except (TypeError, ValueError):
        v = float("nan")
    if math.isfinite(v) and v > 0:
        return v, "the surface_sqft setting"
    if shape:
        from . import pool_shape
        try:
            got, _err = pool_shape.compute(shape)
        except Exception:                                  # noqa: BLE001
            got = None
        a = (got or {}).get("area_sqft")
        if a and a > 0:
            return float(a), "the outline saved on the Volume tab"
    return None, "the pool's surface area is not known: set surface_sqft or save an outline"


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return 0.0
    return f if math.isfinite(f) and f > 0 else 0.0


def suggestion(weather, rows, cfg=None, shape=None, now=None):
    """How long to open the drain for the rain since the last drain.

    NET OF EVAPORATION, AND SAID AS AN ESTIMATE. The rain is Open-Meteo's for
    the pool's location, not a gauge at the pool, and evaporation is its
    reference figure (et0), which a pool roughly matches. Only ended days are
    counted -- the day in progress is not a day -- after the last drain closed,
    and no further back than RAIN_WINDOW_DAYS. Water off the deck and the roof
    is not in it, so the figure is the least the rain added.
    """
    now = now or dt.datetime.now()
    today = now.date()
    runs = drain_runs(rows)
    last = runs[-1][1] if runs else None
    start = today - dt.timedelta(days=RAIN_WINDOW_DAYS)
    if last and last.date() >= start:
        start = last.date() + dt.timedelta(days=1)
    rain = evap = 0.0
    days = []
    for w in weather:
        t = when(str(w.get("date") or "")[:10])
        if not t:
            continue
        d = t.date()
        if start <= d < today:
            r = _num(w.get("rain_in") or w.get("precip_in"))
            rain += r
            evap += _num(w.get("et0_in"))
            days.append(d)
    net = max(0.0, rain - evap)
    m = (cfg or {}).get("meters") or {}
    heavy = _num(m.get("heavy_rain_in")) or HEAVY_RAIN_IN
    area, area_from = surface_sqft(cfg, shape)
    gpm, gpm_from = drain_rate(rows, cfg)
    out = {"from": start.isoformat(), "to": (today - dt.timedelta(days=1)).isoformat(),
           "days": len(days), "rain_in": round(rain, 2), "evap_in": round(evap, 2),
           "net_in": round(net, 2), "last_drain": last.isoformat() if last else None,
           "area_sqft": area, "area_from": area_from, "gpm": gpm, "gpm_from": gpm_from,
           "gallons": None, "minutes": None, "runs": 0,
           "worth_it": net >= SUGGEST_MIN_IN, "heavy": net >= heavy, "heavy_in": heavy}
    if area:
        out["gallons"] = round(net * area * GAL_PER_SQFT_IN)
        if gpm and out["worth_it"]:
            from .commands import DRAIN_MAX_MIN
            mins = math.ceil(out["gallons"] / gpm / 5) * 5
            out["minutes"] = mins
            out["runs"] = math.ceil(mins / DRAIN_MAX_MIN)
    return out


# POOLHOUND LOCAL'S DAY GROWS WITH THE RAIN. The page needs no sign-in, so its
# drain is capped per day on the Pi (pirunner.LOCAL_DRAIN_DAY_MIN); past that
# floor it may drain what the rain since the last drain calls for, with this
# much to spare -- the rain is an estimate, and the least the rain added.
# Sent to the Pi in the answer to every meter push; the Pi keeps the day's
# largest, since a drain resets "since the last drain" to nothing.
RAIN_MARGIN_MIN = 60


def rain_allowance_min(sg):
    """Minutes of draining the measured rain warrants, 0 when it warrants none."""
    m = sg.get("minutes") if sg.get("worth_it") else None
    return int(m) + RAIN_MARGIN_MIN if m else 0


def drain_words(sg):
    """The suggestion as a sentence: the Control tab's card and the email."""
    rain = (f"{sg['rain_in']:.2f} in of rain since "
            + ("the last drain" if sg.get("last_drain") else f"{sg['from']}")
            + f", less about {sg['evap_in']:.2f} in of evaporation: "
            f"{sg['net_in']:.2f} in more water")
    if sg.get("gallons") is None:
        return rain + f". {sg['area_from'][0].upper()}{sg['area_from'][1:]}, so it cannot be put in gallons."
    rain += f", about {sg['gallons']:,} gal"
    if not sg.get("worth_it"):
        return rain + ". Not worth a drain."
    if sg.get("minutes") is None:
        return rain + f". The drain's rate is not known ({sg['gpm_from']})."
    from .commands import DRAIN_MAX_MIN
    if sg["runs"] > 1:
        return (rain + f". Drain for about {sg['minutes']} min in all, as "
                f"{sg['runs']} runs of up to {DRAIN_MAX_MIN} min.")
    return rain + f". Drain for about {sg['minutes']} min."


def drain_state(rows, st, now=None):
    """What the Control tab shows live: is the valve open, since when, how
    much has gone, and can the Pi open it. /api/drain answers this."""
    now = now or dt.datetime.now()
    st = st or {}
    vs = [(when(r.get("ts")), r.get("raw")) for r in rows if r.get("role") == "valve"]
    vs = sorted((p for p in vs if p[0]), key=lambda p: p[0])
    since = valve_open_since(rows)
    state = "unknown"
    for _t, raw in reversed(vs):
        if raw in ("open", "closed"):
            state = raw
            break
    run = None
    if since:
        held = None
        figs = _figures(rows, "drain")
        for t, g in figs:
            if t < since:
                held = g
        now_figs = [g for t, g in figs if t >= since and g != held]
        run = max(now_figs) if now_figs else 0.0
    return {"state": state, "since": since.isoformat() if since else None,
            "open_min": round((now - since).total_seconds() / 60) if since else None,
            "run_gal": round(run, 1) if run is not None else None,
            "control": st.get("control") is True,
            "read_at": st.get("received_at"), "configured": bool(st)}
