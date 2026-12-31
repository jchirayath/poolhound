"""The water meters and the drain valve: what is stored, and what is refused.

Every case is a reading that would be WRONG while looking right. A meter
figure a tenth of its size because Home Assistant's label was believed. A
held counter from the last drain read as water flowing now. A retry stored
twice. One meter's nonsense stopping the valve's rows, which are what the
drain-open alarm reads. The figures are the ones the drain meter actually
reported on 2026-12-22 (121.3 litres in a ten-minute run); the entity names
and the pool are not in here.
"""
import contextlib
import datetime as dt
import json
import os
import shutil
import tempfile

from ..selftest import check


@contextlib.contextmanager
def _data():
    """A data directory of its own, with POOLHOUND_DATA pointed at it.

    The variable wins over the cfg dict, and the image sets it to /data, so a
    fixture that does not own it reads somebody else's directory.
    """
    d = tempfile.mkdtemp(prefix="poolhound-water-")
    prev = os.environ.get("POOLHOUND_DATA")
    os.environ["POOLHOUND_DATA"] = d
    try:
        yield d, {"paths": {"data": d}, "_source": "<test>"}
    finally:
        if prev is None:
            os.environ.pop("POOLHOUND_DATA", None)
        else:
            os.environ["POOLHOUND_DATA"] = prev
        shutil.rmtree(d, ignore_errors=True)


def _stored(d):
    import csv
    p = os.path.join(d, "meters.csv")
    if not os.path.exists(p):
        return []
    with open(p, newline="") as f:
        return list(csv.DictReader(f))


# AN INSTANT, IN THE HOST'S LOCAL TIME. values.when() turns every offset
# stamp below into naive host-local time, so a naive NOW must be in that zone
# too: written as a bare 12:00 it was 12:00 Pacific on the workstation and
# 12:00 UTC on a CI runner, where 19:36Z is in the future (CLAUDE.md, "a case
# whose answer depends on the host's timezone"). 20:00Z is that same noon.
NOW = (dt.datetime(2026, 12, 22, 20, 0, tzinfo=dt.timezone.utc)
       .astimezone().replace(tzinfo=None))


def _r(role, ts, raw, unit="L", battery=""):
    return {"role": role, "ts": ts, "raw": raw, "unit": unit, "battery": battery}


def t_a_meter_figure_is_converted_from_the_configured_unit():
    """Litres become gallons once, and the label Home Assistant gives is refused.

    MEASURED: the drain meter's entity is labelled `0.1L` and its figures are
    whole litres -- 121.3 on the meter was the 32 gallons the RESTMO app
    showed. A design that took the label would store every drain at a tenth.
    So the unit is a setting the agent sends, `0.1L` is not one the server
    knows, and the raw figure and unit are kept beside the conversion.
    """
    from .. import water
    print("\n  water — units")
    row = water.validate(_r("drain", "2026-12-22T19:36:08.4+00:00", "121.3"), NOW)
    check("121.3 L is 32.04 gallons", row["counter_gal"], "32.044")
    check("the raw figure survives", (row["raw"], row["unit"]), ("121.3", "L"))
    check("gallons pass through", water.gallons("32", "gal"), 32.0)
    for unit in ("0.1L", "", "litres"):
        try:
            water.validate(_r("drain", "2026-12-22T19:36:08+00:00", "121.3", unit), NOW)
            got = "stored"
        except ValueError:
            got = "refused"
        check(f"unit {unit!r} is refused", got, "refused")


def t_a_reading_that_cannot_be_true_is_refused():
    """Not a number, not finite, negative, past the bound, a stranger, the future."""
    from .. import water
    print("\n  water — what is refused")
    bad = [
        ("a word", _r("drain", "2026-12-22T19:36:08+00:00", "lots")),
        ("NaN", _r("drain", "2026-12-22T19:36:08+00:00", "nan")),
        ("infinity", _r("drain", "2026-12-22T19:36:08+00:00", "inf")),
        ("negative", _r("drain", "2026-12-22T19:36:08+00:00", "-4")),
        ("past the bound", _r("drain", "2026-12-22T19:36:08+00:00", "9e9")),
        ("an unknown role", _r("spa", "2026-12-22T19:36:08+00:00", "1")),
        ("no offset", _r("drain", "2026-12-22T19:36:08", "1")),
        ("the future", _r("drain", "2026-12-23T19:36:08+00:00", "1")),
        ("a valve half open", _r("valve", "2026-12-22T19:36:08+00:00", "50")),
        ("a battery of 140%", _r("drain", "2026-12-22T19:36:08+00:00", "1", battery="140")),
    ]
    for what, rd in bad:
        try:
            water.validate(rd, NOW)
            got = "stored"
        except ValueError:
            got = "refused"
        check(f"{what} is refused", got, "refused")
    gone = water.validate(_r("drain", "2026-12-22T19:36:08+00:00", "unavailable"), NOW)
    check("an unseen meter is stored as unseen, with no figure",
          (gone["raw"], gone["counter_gal"]), ("unavailable", ""))
    v = water.validate(_r("valve", "2026-12-22T19:26:02+00:00", "on", unit=""), NOW)
    check("a valve's on is stored as open", v["raw"], "open")


def t_a_push_stores_each_reading_once_and_one_bad_one_stops_nothing():
    """Retries, hourly re-sends, a replay, and a meter sending nonsense.

    The agent re-sends its whole state every hour so the server can tell a
    quiet meter from an agent that cannot reach Home Assistant. Those re-sends
    must append nothing. And one meter's bad figure must not cost the valve
    its rows: the drain-open alarm reads them.
    """
    from .. import water
    print("\n  water — a push")
    with _data() as (d, cfg):
        body = {"read_at": "2026-12-22T19:36:10+00:00", "ha": "ok", "readings": [
            _r("drain", "2026-12-22T19:36:08+00:00", "121.3", battery="100"),
            _r("valve", "2026-12-22T19:36:08+00:00", "off", unit=""),
            _r("fill", "2026-12-22T19:36:08+00:00", "nan"),
        ]}
        out, err = water.ingest(body, cfg, now=NOW)
        check("the push is answered", err, None)
        check("two stored, the bad fill refused",
              (out["stored"], [r["role"] for r in out["refused"]]), (2, ["fill"]))
        out, _ = water.ingest(body, cfg, now=NOW)
        check("the same push again stores nothing", out["stored"], 0)
        check("and the file holds two rows", len(_stored(d)), 2)
        st = water.status(cfg)
        check("the status says Home Assistant answered", st["ha"], "ok")
        check("and carries the drain's battery", st["roles"]["drain"]["battery"], "100")
        old = {"read_at": "", "ha": "ok", "readings": [
            _r("drain", "2026-12-20T09:00:00+00:00", "5")]}
        out, _ = water.ingest(old, cfg, now=NOW)
        check("a reading two days older than the newest is a replay",
              (out["stored"], len(out["refused"])), (0, 1))
        check("every stored column is one water.COLS names",
              sorted(set(_stored(d)[0]) - set(water.COLS)), [])


def t_a_push_with_no_readings_still_says_the_agent_was_here():
    """An idle pool sends no figure; the status must still move.

    MEASURED: both meters went from one evening to the next morning without a
    report, because nothing flowed. So the push that says "I reached Home
    Assistant and nothing changed" is the ordinary one, and it is the only
    evidence the meter reader is alive.
    """
    from .. import water
    print("\n  water — an empty push")
    with _data() as (d, cfg):
        out, err = water.ingest({"read_at": "", "ha": "URLError", "readings": []},
                                cfg, now=NOW)
        check("answered, nothing stored", (err, out["stored"]), (None, 0))
        check("the status names what failed", water.status(cfg)["ha"], "URLError")
        out, err = water.ingest({"ha": "<script>", "readings": []}, cfg, now=NOW)
        check("words that are not an error's name are not kept",
              water.status(cfg)["ha"], "unreadable")
        out, err = water.ingest({"readings": "everything"}, cfg, now=NOW)
        check("a body that is not a list of readings is refused", out, None)


def t_a_held_counter_is_not_water_flowing():
    """The counter holds the last run's volume; re-reported, it is not a new run.

    MEASURED: after the ten-minute drain the counter held 121.3, and when the
    integration reloaded, Home Assistant re-reported 121.3 with a fresh time.
    The cross-check "did the drain count water while the valve was open" must
    read a CHANGE in the figure, or that reload would be a drain.
    """
    from .. import water
    print("\n  water — what counts as counting")
    rows = [
        {"role": "drain", "ts": "2026-12-22T11:36:08-0800", "counter_gal": "32.045"},
        {"role": "drain", "ts": "2026-12-22T11:50:00-0800", "counter_gal": "32.045"},
    ]
    # From a stamp with its offset, like the rows: a bare 11:45 was Pacific
    # on the workstation and UTC on a CI runner, eight hours after them.
    from ..values import when
    rows.append({"role": "valve", "ts": "2026-12-22T11:45:00-0800", "raw": "open"})
    rows.append({"role": "valve", "ts": "2026-12-22T11:51:00-0800", "raw": "closed"})
    check("the same figure re-reported is not this run's water",
          water.drain_runs(rows)[-1][2], None)
    rows.append({"role": "drain", "ts": "2026-12-22T11:52:00-0800", "counter_gal": "0.13"})
    check("the counter starting a new run is", water.drain_runs(rows)[-1][2], 0.13)


def t_the_valve_opening_is_dated_by_its_first_open_row():
    """Five rows saying open are one opening, dated by the first."""
    from .. import water
    from ..values import when
    print("\n  water — when the valve opened")
    rows = [
        {"role": "valve", "ts": "2026-12-22T11:00:00-0800", "raw": "closed"},
        {"role": "valve", "ts": "2026-12-22T11:26:02-0800", "raw": "open"},
        {"role": "valve", "ts": "2026-12-22T11:30:00-0800", "raw": "unavailable"},
        {"role": "valve", "ts": "2026-12-22T11:31:00-0800", "raw": "open"},
    ]
    check("open since the first open row",
          water.valve_open_since(rows), when("2026-12-22T11:26:02-0800"))
    rows.append({"role": "valve", "ts": "2026-12-22T11:36:08-0800", "raw": "closed"})
    check("closed is not open", water.valve_open_since(rows), None)


# ------------------------------------------------------------- on the Pi
TOKEN = "tok_" + "k3y" * 12        # a known token, to look for where it must not be


class _Resp:
    status = 200

    def __init__(self, body):
        import io
        self._b = io.BytesIO(json.dumps(body).encode())

    def read(self, n=-1):
        return self._b.read(n)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


@contextlib.contextmanager
def _opener(answer):
    """urllib.request.build_opener, swapped for one that records each request."""
    import urllib.request
    seen = []

    class Opener:
        def open(self, req, timeout=None):
            seen.append(req)
            return answer(req)
    real = urllib.request.build_opener
    urllib.request.build_opener = lambda *a, **k: Opener()
    try:
        yield seen
    finally:
        urllib.request.build_opener = real


ROLES = {"drain": ("sensor.drain_meter_run", "sensor.drain_meter_battery"),
         "valve": ("switch.drain_valve", "")}


def t_the_home_assistant_client_can_only_read():
    """GET /api/states/<entity>, and nothing else, ever.

    MEASURED, 2026-12-22: this API opened and shut the drain valve, with an
    admin token, in a drain test. A non-admin Home Assistant user can do the
    same, because that role restricts settings, not devices. So the client
    poolhound puts on the Pi has one method, it is a GET, and an entity name
    cannot be bent into another path.
    """
    from .. import hameters
    print("\n  water — the Pi's Home Assistant client")
    methods = sorted(k for k, v in vars(hameters.HomeAssistant).items()
                     if callable(v) and not k.startswith("_"))
    check("the client offers one method", methods, ["state"])
    ha = hameters.HomeAssistant("http://127.0.0.1:8123", TOKEN)
    answer = lambda req: _Resp({"state": "on", "last_updated": "2026-12-22T19:26:02+00:00"})
    with _opener(answer) as seen:
        hameters.read_all(ha, ROLES, "L")
        for bad in ("switch.drain_valve/../../services/switch/turn_on",
                    "switch.drain_valve?x=1", "../config"):
            try:
                ha.state(bad)
                got = "sent"
            except ValueError:
                got = "refused"
            check(f"an entity of {bad[:30]!r} is refused", got, "refused")
    check("three reads were made", len(seen), 3)
    check("every one a GET",
          sorted({r.get_method() for r in seen}), ["GET"])
    check("every one of a state, and nothing with a body",
          all(r.full_url.startswith("http://127.0.0.1:8123/api/states/")
              and r.data is None for r in seen), True)


def t_the_token_never_reaches_the_log():
    """A failed read is logged by the exception's name, never its words.

    An exception raised by a request can carry the request; one whose text
    held the Authorization header would put the token in the journal, which
    is read by anybody debugging the Pi.
    """
    from .. import hameters
    print("\n  water — the token and the journal")
    said = []

    def answer(req):
        raise RuntimeError(f"refused: {req.get_header('Authorization')}")
    ha = hameters.HomeAssistant("http://127.0.0.1:8123", TOKEN)
    with _opener(answer):
        r = hameters.Reader(ha, ROLES, "L", push=lambda b: {}, log=said.append)
        r.once()
    check("the failure was said", any("RuntimeError" in m for m in said), True)
    check("and the token was not", any(TOKEN in m for m in said), False)


def t_a_meter_read_is_pushed_on_a_change_and_hourly():
    """A change is pushed at once; no change, once an hour; and nothing more.

    The hourly push is what says the reader is alive, since an idle meter is
    silent for days. Pushing every five minutes regardless would be 288
    identical bodies a day for the server to turn away.
    """
    from .. import hameters
    print("\n  water — when the Pi pushes")
    states = {"sensor.drain_meter_run": ("121.3", "2026-12-22T19:36:08+00:00"),
              "sensor.drain_meter_battery": ("100", "2026-12-22T19:10:42+00:00"),
              "switch.drain_valve": ("off", "2026-12-22T19:36:08+00:00")}

    class HA:
        def state(self, e):
            return states[e]
    pushed, clock = [], [1000.0]
    r = hameters.Reader(HA(), ROLES, "L", push=lambda b: pushed.append(b) or {},
                        log=lambda m: None, clock=lambda: clock[0])
    r.once()
    check("the first read is pushed", len(pushed), 1)
    check("with the configured unit on the meter and none on the valve",
          [(x["role"], x["unit"]) for x in pushed[0]["readings"]],
          [("drain", "L"), ("valve", "")])
    clock[0] += 300
    r.once()
    check("an unchanged read five minutes on is not", len(pushed), 1)
    clock[0] += hameters.RESEND_EVERY
    r.once()
    check("an hour on, it is pushed anyway", len(pushed), 2)
    states["switch.drain_valve"] = ("on", "2026-12-22T20:00:00+00:00")
    clock[0] += 300
    r.once()
    check("the valve opening is pushed at once", len(pushed), 3)


def t_meter_settings_say_what_is_wrong_and_nothing_set_is_fine():
    """No meters is a Pi like any other; half a configuration is said."""
    from .. import hameters
    print("\n  water — the Pi's meter settings")
    roles, base, unit, problems = hameters.settings({})
    check("nothing set: no meters and nothing to say", (roles, problems), ({}, []))
    ok = {"POOLHOUND_HA": "http://127.0.0.1:8123", "POOLHOUND_METER_UNIT": "L",
          "POOLHOUND_METER_DRAIN": "sensor.drain_meter_run,sensor.drain_meter_battery",
          "POOLHOUND_VALVE_DRAIN": "switch.drain_valve"}
    roles, base, unit, problems = hameters.settings(ok)
    check("an entity and its battery", roles["drain"],
          ("sensor.drain_meter_run", "sensor.drain_meter_battery"))
    check("a complete setting has no problems", problems, [])
    for what, change in (("no unit", {"POOLHOUND_METER_UNIT": ""}),
                         ("Home Assistant's own label as the unit",
                          {"POOLHOUND_METER_UNIT": "0.1L"}),
                         ("plain http to the internet",
                          {"POOLHOUND_HA": "http://203.0.113.9:8123"}),
                         ("a path for an entity",
                          {"POOLHOUND_VALVE_DRAIN": "switch.x/../y"}),
                         ("no address", {"POOLHOUND_HA": ""})):
        env = dict(ok, **change)
        check(f"{what} is a problem", bool(hameters.settings(env)[3]), True)


# ------------------------------------------------------------- the alerts
T0 = dt.datetime(2026, 12, 22, 9, 0)


def _valve(at, raw):
    return {"role": "valve", "ts": at.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"), "raw": raw}


def _drain(at, gal):
    return {"role": "drain", "ts": at.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
            "counter_gal": str(gal), "raw": ""}


def _fresh(now, **kw):
    st = {"received_at": now.astimezone().isoformat(), "ha": "ok", "roles": {}}
    st.update(kw)
    return st


def _run_watch(rows, status, now, st, agent_ok=True):
    from .. import watch
    told = []
    watch._watch_meters({}, now, st, True, False, agent_ok=agent_ok,
                        notify_fn=lambda **k: told.append(k) or True,
                        meter_rows=rows, status=status, weather_rows=[], shape={})
    return [k["title"] for k in told]


def _until(at):
    return at.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")


def t_a_drain_left_open_is_said_at_once_and_again_hourly():
    """The alarm that matters most: an open drain empties the pool.

    A valve with no known end is said past the ceiling -- the longest run
    poolhound offers, plus OVERRUN_MIN -- urgently, again every hour while it
    stays open, and closed with one line when it shuts.
    """
    from .. import commands as C, water
    print("\n  water — the drain left open")
    rows = [_valve(T0, "open"), _drain(T0 + dt.timedelta(minutes=1), 3)]
    st = {}
    now = T0 + dt.timedelta(hours=2, minutes=5)
    check("two hours open is a drain, not an alarm", _run_watch(rows, _fresh(now), now, st), [])
    ceil = dt.timedelta(minutes=C.DRAIN_MAX_MIN + water.OVERRUN_MIN)
    now = T0 + ceil - dt.timedelta(minutes=1)
    check("nor a minute short of the ceiling", _run_watch(rows, _fresh(now), now, st), [])
    now = T0 + ceil + dt.timedelta(minutes=1)
    said = _run_watch(rows, _fresh(now), now, st)
    check("past the ceiling it is said", said, ["The drain valve has been open 8.2 hours"])
    p = water.problems(rows, _fresh(now), now)["drain_open"]
    check("critical and urgent", (p["severity"], p["urgent"]), ("critical", True))
    now += dt.timedelta(minutes=30)
    check("not again half an hour later", _run_watch(rows, _fresh(now), now, st), [])
    now += dt.timedelta(minutes=31)
    check("again an hour after it was said",
          len(_run_watch(rows, _fresh(now), now, st)), 1)
    rows.append(_valve(now, "closed"))
    now += dt.timedelta(minutes=5)
    check("and once when it shuts", _run_watch(rows, _fresh(now), now, st),
          ["The drain valve is shut"])
    check("and never again", _run_watch(rows, _fresh(now), now, st), [])
    check("a setting replaces the ceiling",
          "drain_open" in water.problems(rows[:2], _fresh(T0), T0 + dt.timedelta(hours=3),
                                         open_h=2.5), True)


def t_a_valve_that_outlives_its_run_is_said():
    """A drain asked for six hours is not a fault at five; at 6 h 10 it is.

    2026-12-29: a storm needed hours of draining, and a flat two-hour alarm
    fired on every run asked for. What the alarm is for is a valve that does
    not shut, and the Pi says when the run it opened ends.
    """
    from .. import water
    print("\n  water — a valve past its run")
    rows = [_valve(T0, "open")]
    end = T0 + dt.timedelta(hours=6)
    st = lambda now: _fresh(now, drain_until=_until(end))
    now = T0 + dt.timedelta(hours=5)
    check("five hours into a six-hour run: nothing",
          "drain_open" in water.problems(rows, st(now), now), False)
    now = end + dt.timedelta(minutes=water.OVERRUN_MIN - 1)
    check("just inside the grace: nothing",
          "drain_open" in water.problems(rows, st(now), now), False)
    now = end + dt.timedelta(minutes=water.OVERRUN_MIN + 1)
    got = water.problems(rows, st(now), now)
    check("past it: said, naming the run",
          got.get("drain_open", {}).get("title"),
          "The drain valve is still open past its 360-minute run")
    short = T0 + dt.timedelta(minutes=30)
    now = short + dt.timedelta(minutes=water.OVERRUN_MIN + 1)
    check("a thirty-minute run overrunning is said long before any ceiling",
          "drain_open" in water.problems(rows, _fresh(now, drain_until=_until(short)), now),
          True)
    old = T0 - dt.timedelta(hours=1)
    now = T0 + dt.timedelta(hours=2)
    check("an end from an earlier drain is not this run's",
          "drain_open" in water.problems(rows, _fresh(now, drain_until=_until(old)), now),
          False)


def t_the_server_remembers_the_run_the_pi_forgot():
    """The Pi forgets its drain when the run's timer fires -- the moment a
    valve that did not shut needs the end remembered. The server keeps it."""
    from .. import water
    print("\n  water — the run's end, kept")
    with _data() as (d, cfg):
        end = NOW + dt.timedelta(hours=2)
        stamp_ = end.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
        water.ingest({"ha": "ok", "readings": [], "drain_until": stamp_}, cfg, now=NOW)
        check("the end the Pi pushed is kept", water.status(cfg)["drain_until"], stamp_)
        water.ingest({"ha": "ok", "readings": []}, cfg, now=NOW + dt.timedelta(hours=3))
        check("and kept when the next push has none", water.status(cfg)["drain_until"], stamp_)
        far = (NOW + dt.timedelta(days=3)).astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
        water.ingest({"ha": "ok", "readings": [], "drain_until": far}, cfg, now=NOW)
        check("an end further off than any run is not believed",
              water.status(cfg)["drain_until"], stamp_)
        water.ingest({"ha": "ok", "readings": [], "drain_until": "tomorrow"}, cfg, now=NOW)
        check("nor words", water.status(cfg)["drain_until"], stamp_)
        water.ingest({"ha": "ok", "readings": [], "drain_until": "2026-12-22T21:00:00"},
                     cfg, now=NOW)
        check("nor a time with no offset", water.status(cfg)["drain_until"], stamp_)


def t_the_rain_widens_poolhound_locals_day():
    """Past its floor, the page may drain what the rain warrants, plus a margin.

    The server says the figure in its answer to each meter push; the Pi keeps
    the day's largest, because a drain resets "since the last drain" to
    nothing and must not shrink the day it was opened on.
    """
    import os, tempfile
    from .. import hameters, pirunner, water
    print("\n  water — poolhound local's day and the rain")
    check("rain worth a drain is its minutes plus the margin",
          water.rain_allowance_min({"worth_it": True, "minutes": 300}),
          300 + water.RAIN_MARGIN_MIN)
    check("rain not worth one adds nothing",
          water.rain_allowance_min({"worth_it": False, "minutes": None}), 0)
    day = dt.datetime(2026, 12, 30, 9, 0)
    today = day.date().isoformat()
    try:
        with tempfile.TemporaryDirectory() as tmp:
            state = os.path.join(tmp, "local-drain.json")

            def runner():
                x = pirunner.Runner.__new__(pirunner.Runner)
                x.guard, x.drain_state = None, state
                return x
            hameters._heard_rain(420, today)
            check("the rain raises the cap above the floor",
                  pirunner.drain_day_allowed(today, "", 0), 420)
            got = [runner().local_drain({"minutes": 200}, now=day)[0] is not None
                   for _ in range(3)]
            check("so three 200-minute runs stop at 420, not 240", got, [True, True, False])
            hameters._heard_rain(0, today)
            check("the server then saying 0, after the drain, does not shrink the day",
                  runner().local_drain({"minutes": 20}, now=day)[0] is not None, True)
            check("the page is told the day's cap and what is used",
                  pirunner.drain_day_now(state, day), (420, 420))
            hameters._heard_rain(600, "2026-12-29")
            check("a figure heard yesterday is not today's",
                  pirunner.drain_day_allowed(today, "", 0), pirunner.LOCAL_DRAIN_DAY_MIN)
            hameters._heard_rain(10 ** 6, today)
            check("a figure past a day of minutes is not believed",
                  hameters.rain_allowance(today), 0)
    finally:
        hameters._RAIN.update(day="", minutes=0)


def t_the_pi_pushes_the_end_of_the_drain_it_opened():
    """While a drain the Pi opened runs, every push carries its end."""
    from .. import drainpump, hameters
    print("\n  water — the Pi says when its drain ends")
    states = {"switch.drain_valve": ("on", "2026-12-22T20:00:00+00:00"),
              "sensor.drain_meter_run": ("0", "2026-12-22T20:00:00+00:00"),
              "sensor.drain_meter_battery": ("100", "2026-12-22T20:00:00+00:00")}

    class HA:
        def state(self, e):
            return states[e]
    pushed = []
    r = hameters.Reader(HA(), ROLES, "L", push=lambda b: pushed.append(b) or {},
                        log=lambda m: None)
    try:
        r.once()
        check("no drain of its own: no end", "drain_until" in pushed[-1], False)
        with drainpump._LOCK:
            drainpump._ACTIVE.update(drain="x", until=1767225600.0)
        r.once()
        import re
        check("a drain it opened: pushed at once, with its end, offset and all",
              (len(pushed), bool(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4}",
                                              pushed[-1].get("drain_until", "")))),
              (2, True))
    finally:
        drainpump._reset()


def t_a_drain_is_judged_uncounted_only_after_it_shuts():
    """Silence while the valve is open is not a drain nothing counted.

    MEASURED 2026-12-29: the meter counted from the moment the valve opened,
    and its first report reached Home Assistant 45 minutes in, already at
    373.7 L, when the meter was opened in the Smart Life app. The ten-minute
    alarm this replaced had already been sent. So a drain is judged once it
    has shut, and only after NO_COUNT_AFTER_CLOSE_MIN with nothing for it.
    """
    from .. import water
    print("\n  water — a drain the meter has not reported")
    rows = [_drain(T0 - dt.timedelta(days=1), 32.044), _valve(T0, "open")]
    now = T0 + dt.timedelta(minutes=45)
    check("forty-five minutes open and silent: nothing said yet",
          "drain_not_counted" in water.problems(rows, _fresh(now), now), False)
    rows.append(_valve(T0 + dt.timedelta(minutes=60), "closed"))
    now = T0 + dt.timedelta(minutes=75)
    check("a quarter of an hour after it shut: still held",
          "drain_not_counted" in water.problems(rows, _fresh(now), now), False)
    now = T0 + dt.timedelta(minutes=95)
    got = water.problems(rows, _fresh(now), now)
    check("half an hour after it shut, nothing for it: said",
          "drain_not_counted" in got, True)
    check("and it says where the total can be fetched from",
          "Smart Life" in got["drain_not_counted"]["message"], True)
    check("the figure held from yesterday re-reported does not clear it",
          "drain_not_counted" in water.problems(
              rows + [_drain(now, 32.044)], _fresh(now), now), True)
    rows.append(_drain(T0 + dt.timedelta(hours=3), 146.8))
    now = T0 + dt.timedelta(hours=3, minutes=5)
    check("the run's total arriving hours late clears it",
          "drain_not_counted" in water.problems(rows, _fresh(now), now), False)


def t_a_late_total_is_the_run_it_belongs_to():
    """A figure that arrives after the close, before the next opening, is that run's.

    MEASURED 2026-12-28: a 60-minute drain's 555.5 L reached Home Assistant
    two hours after the valve shut. Read within ten minutes of the close, as
    the drain's rate once was, it was a drain nothing counted.
    """
    from .. import water
    print("\n  water — a total that arrives late")
    o = T0
    rows = [_drain(o - dt.timedelta(days=1), 169.6),
            _valve(o, "open"), _valve(o + dt.timedelta(minutes=60), "closed"),
            _drain(o + dt.timedelta(hours=3), 146.75)]
    check("the late total is the run's", water.drain_runs(rows)[-1][2], 146.75)
    nxt = o + dt.timedelta(hours=5)
    rows += [_valve(nxt, "open"), _drain(nxt + dt.timedelta(minutes=1), 3.0),
             _valve(nxt + dt.timedelta(minutes=20), "closed")]
    runs = water.drain_runs(rows)
    check("and the next run's figures are not",
          [g for _, _, g in runs], [146.75, 3.0])


def _flow(opened, gpm, mins, every=5, start=0):
    """Drain-meter figures every `every` minutes from `start` to `mins`."""
    return [_drain(opened + dt.timedelta(minutes=m), round(gpm * m, 3))
            for m in range(max(start, every), mins + 1, every)]


def t_the_meters_own_quirks_are_not_water():
    """Three things the drain meter sent on 2026-12-29, each read as water.

    It began a count of its own while the valve stayed open (62.4 L, then
    0.1 and counting again); it sent the previous drain's held 283.3 in the
    same second as the new drain's 6.4; and one 35.1 arrived a minute after
    a 173 L drain shut.
    """
    from .. import water
    print("\n  water — the drain meter's own quirks")
    L = lambda m, g: _drain(T0 + dt.timedelta(minutes=m), g)
    held = _drain(T0 - dt.timedelta(days=1), 283.3)
    rows = [held, _valve(T0, "open"), L(1, 6.4), L(1, 283.3), L(2, 6.6),
            L(30, 100.0), L(60, 173.1), _valve(T0 + dt.timedelta(minutes=60), "closed"),
            L(61, 35.1)]
    check("a held figure mid-run, and a stray after the close, are not the run's",
          water.drain_runs(rows)[-1][2], 173.1)
    rows = [held, _valve(T0, "open"), L(5, 20.0), L(30, 100.0), L(31, 35.1),
            L(32, 101.0), L(60, 173.1), _valve(T0 + dt.timedelta(minutes=60), "closed")]
    check("nor is one stray low figure the count climbs back over",
          water.drain_runs(rows)[-1][2], 173.1)
    rows = [held, _valve(T0, "open"), L(5, 20.0), L(30, 62.4), L(31, 0.1), L(40, 9.0),
            L(60, 30.0), _valve(T0 + dt.timedelta(minutes=60), "closed")]
    check("a count the meter restarted mid-drain is added, not dropped",
          water.drain_runs(rows)[-1][2], 92.4)
    rows = rows[:-1]
    got = water.open_rate(rows, T0)
    check("and the rate is measured within the newest count, never across it",
          got is not None and got[0] > 0, True)
    check("nine minutes into a restarted count: too young to judge",
          water.open_rate(rows[:6], T0), None)


def t_a_drain_that_barely_moves_water_is_said():
    """A drain counted, and inside every limit, that drains almost nothing.

    MEASURED 2026-12-28/30: a filter mesh inside the drain meter clogged and
    the drain ran at 10.6 L/min, 5.9, 3.6, then 1.3 -- a nine-hour drain that
    took 62 L. It was counted and shorter than the ceiling, so nothing said
    a word. Judged only on figures the meter SENT: a late burst carries the
    volume it counted, and silence is never a slow drain.
    """
    from .. import water
    print("\n  water — a drain that barely moves water")
    usual = 3.17
    held = _drain(T0 - dt.timedelta(days=1), 32.0)
    p = lambda rows, now, gpm=usual: water.problems(rows, _fresh(now), now, gpm=gpm)

    rows = [held, _valve(T0, "open")] + _flow(T0, 3.0, 30)
    check("a drain at its usual rate: nothing said",
          "drain_slow" in p(rows, T0 + dt.timedelta(minutes=30)), False)

    rows = [held, _valve(T0, "open")] + _flow(T0, 0.34, 10)
    check("ten minutes of a slow drain: too soon to judge",
          "drain_slow" in p(rows, T0 + dt.timedelta(minutes=10)), False)
    rows = [held, _valve(T0, "open")] + _flow(T0, 0.34, 20)
    got = p(rows, T0 + dt.timedelta(minutes=20))
    check("twenty minutes at 1.3 L/min: said", "drain_slow" in got, True)
    check("with the rate and the usual one",
          "0.3 gallons a minute, against a usual 3.2" in got.get("drain_slow", {}).get("title", ""),
          True)
    check("and the mesh named as the last cause found",
          "mesh" in got.get("drain_slow", {}).get("message", ""), True)
    check("without a usual rate, nothing is judged",
          "drain_slow" in p(rows, T0 + dt.timedelta(minutes=20), gpm=None), False)

    # 2026-12-29: silent 45 minutes, then 373.7 L at once, then live.
    rows = [held, _valve(T0, "open")]
    check("forty minutes of silence is not a slow drain",
          "drain_slow" in p(rows, T0 + dt.timedelta(minutes=40)), False)
    rows += [_drain(T0 + dt.timedelta(minutes=45), 98.7)] + \
        [_drain(T0 + dt.timedelta(minutes=45 + m), round(98.7 + 2.2 * m, 3))
         for m in range(5, 21, 5)]
    check("a late burst and live figures after it, at 2.2: not slow",
          "drain_slow" in p(rows, T0 + dt.timedelta(minutes=65)), False)

    # A slow drain that finished stays said until a drain shows it fixed.
    rows = [held, _valve(T0, "open"), _valve(T0 + dt.timedelta(minutes=60), "closed"),
            _drain(T0 + dt.timedelta(minutes=60), 57.0)]
    later = T0 + dt.timedelta(hours=3)
    check("a finished drain at 0.95 gpm: said", "drain_slow" in p(rows, later), True)
    nxt = T0 + dt.timedelta(hours=4)
    rows += [_valve(nxt, "open")] + _flow(nxt, 3.1, 10)
    check("a new drain too young to judge does not end it",
          "drain_slow" in p(rows, nxt + dt.timedelta(minutes=10)), True)
    rows += _flow(nxt, 3.1, 20, start=15)
    check("one judged at its usual rate does",
          "drain_slow" in p(rows, nxt + dt.timedelta(minutes=20)), False)
    check("and the ending is said in words",
          water.recovered("drain_slow"), "The drain is running at its usual rate")

    check("the usual rate is the setting first",
          water.usual_gpm(rows, {"meters": {"drain_gpm": 3.17}}), 3.17)
    check("and the measured drains without one",
          round(water.usual_gpm(rows, {}), 2), 0.95)

    # A ten-minute test after a slow drain is no evidence it was fixed.
    rows = [held, _valve(T0, "open"), _valve(T0 + dt.timedelta(minutes=60), "closed"),
            _drain(T0 + dt.timedelta(minutes=60), 57.0),
            _valve(T0 + dt.timedelta(hours=2), "open")] + \
        _flow(T0 + dt.timedelta(hours=2), 3.1, 10) + \
        [_valve(T0 + dt.timedelta(hours=2, minutes=10), "closed")]
    check("a short test drain after a slow one does not end the alert",
          "drain_slow" in p(rows, T0 + dt.timedelta(hours=3)), True)

    # A mesh clogging DURING a drain averages fast and ends slow.
    rows = [held, _valve(T0, "open")] + _flow(T0, 3.0, 60) + \
        [_drain(T0 + dt.timedelta(minutes=60 + m), round(180 + 0.5 * m, 3))
         for m in range(5, 31, 5)] + [_valve(T0 + dt.timedelta(minutes=90), "closed")]
    check("a drain that slowed to 0.5 before it shut is said once it has",
          "drain_slow" in p(rows, T0 + dt.timedelta(hours=2)), True)

    from .. import watch
    told = []
    slow = [held, _valve(T0, "open")] + _flow(T0, 0.34, 20)
    watch._watch_meters({"meters": {"drain_gpm": 3.17}}, T0 + dt.timedelta(minutes=20),
                        {}, True, False, notify_fn=lambda **k: told.append(k) or True,
                        meter_rows=slow, status=_fresh(T0), weather_rows=[], shape={})
    check("the watchdog says it, against the configured rate",
          any("drain is draining at 0.3" in k["title"] for k in told), True)


def t_an_idle_meter_is_not_a_fault_and_a_stopped_reader_is():
    """A meter that reports nothing is a pool where nothing flowed.

    MEASURED: the meters went from one evening to the next morning without a
    single report. What CAN be judged is the reader: it pushes hourly, so a
    status hours old is a reader that stopped -- unless the agent itself is
    down, which the pool controller's alarm already says.
    """
    from .. import water
    print("\n  water — idle is not broken")
    now = T0
    check("no rows for days and a fresh status: nothing wrong",
          water.problems([], _fresh(now), now), {})
    old = _fresh(now - dt.timedelta(hours=5))
    check("a status five hours old: the reader has stopped",
          sorted(water.problems([], old, now)), ["meter_reader"])
    check("unless the agent is down, which is said elsewhere",
          water.problems([], old, now, agent_ok=False), {})
    check("an install with no meters says nothing", water.problems([], None, now), {})


def t_home_assistant_down_is_said_after_an_hour_not_at_once():
    """A restart of Home Assistant is not an outage; an hour of one is."""
    print("\n  water — Home Assistant not answering")
    st = {}
    now = T0
    down = _fresh(now, ha="URLError")
    check("at once: held", _run_watch([], down, now, st), [])
    now += dt.timedelta(minutes=61)
    check("an hour on: said", _run_watch([], _fresh(now, ha="URLError"), now, st),
          ["The Pi cannot read Home Assistant"])
    now += dt.timedelta(minutes=5)
    check("and its end, once", _run_watch([], _fresh(now), now, st),
          ["The Pi is reading Home Assistant again"])
    st = {}
    now = T0
    _run_watch([], _fresh(now, ha="URLError"), now, st)
    now += dt.timedelta(minutes=10)
    check("a blip that ended before it was said ends silently",
          _run_watch([], _fresh(now), now, st), [])


def t_a_low_valve_battery_is_critical_and_a_meters_is_not():
    """A valve that dies open drains the pool; a meter that dies loses a count."""
    from .. import water
    print("\n  water — batteries")
    now = T0
    st = _fresh(now, roles={"valve": {"raw": "closed", "battery": "12"},
                            "drain": {"raw": "0", "battery": "15"},
                            "fill": {"raw": "0", "battery": "100"}})
    got = water.problems([], st, now)
    check("both low batteries said, the full one not",
          sorted(got), ["battery_drain", "battery_valve"])
    check("the valve's is critical, the meter's is not",
          (got["battery_valve"]["severity"], got["battery_drain"]["severity"]),
          ("critical", "info"))
    unseen = _fresh(now, roles={"drain": {"raw": "unavailable", "battery": ""}})
    check("a meter Home Assistant cannot see is said",
          sorted(water.problems([], unseen, now)), ["unseen_drain"])


def t_the_meters_card_judges_the_reader_not_the_water():
    """No meters, no card; an idle pool is working; a silent reader is late."""
    from .. import collection
    print("\n  water — the Collection card")
    now = T0
    check("an install with no meters shows no card",
          collection._meters_card(st={}, rows=[], now=now), None)
    st = _fresh(now - dt.timedelta(minutes=20),
                roles={"drain": {"raw": "0", "battery": "100"}})
    check("a reader twenty minutes ago and no water for days: working",
          collection._meters_card(st=st, rows=[], now=now)["state"], "ok")
    st = _fresh(now - dt.timedelta(hours=5))
    check("no push for five hours: late",
          collection._meters_card(st=st, rows=[], now=now)["state"], "late")
    st = _fresh(now, ha="URLError")
    check("Home Assistant not answering: failed",
          collection._meters_card(st=st, rows=[], now=now)["state"], "failed")


# ------------------------------------------------------------------ draining
def t_a_drain_command_is_whole_minutes_and_bounded():
    """`drain` is minutes, 1 to DRAIN_MAX_MIN, or 0 to close, on the valve only.

    Bounded under the drain-open ceiling: a run the product offers is never
    long enough to raise the product's own alarm, unless it outlives itself.
    """
    from .. import commands as C, water
    print("\n  water — the drain command")
    def v(value, device=C.DRAIN_DEVICE):
        try:
            return C.validate(dict(C.new_command("drain", device, value)))["value"]
        except C.Refused:
            return "refused"
    check("ten minutes", v(10), 10)
    check("0 closes it", v(0), 0)
    check("the longest run", v(C.DRAIN_MAX_MIN), C.DRAIN_MAX_MIN)
    check("one minute more is refused", v(C.DRAIN_MAX_MIN + 1), "refused")
    check("a fraction is refused", v(1.5), "refused")
    check("a negative is refused", v(-5), "refused")
    check("True is not a minute", v(True), "refused")
    check("only the drain valve", v(10, device="Filter_Pump"), "refused")
    check("the longest run is under the open-too-long ceiling",
          C.DRAIN_MAX_MIN < water.ceiling_h() * 60, True)
    check("a close is an OFF, so no cooldown holds it",
          (C.is_off({"action": "drain", "value": 0}),
           C.is_off({"action": "drain", "value": 10})), (True, False))
    check("said as a person would read it",
          (C.describe({"action": "drain", "value": 30}),
           C.describe({"action": "drain", "value": 0})),
          ("Pool drain open for 30 min", "Pool drain closed"))
    from .. import scenes
    check("not a step a scene can hold", "drain" in scenes.ACTIONS, False)


class _HA:
    """A Home Assistant that answers the valve's services and reads."""

    def __init__(self, timer_takes=True, valve_moves=True, stores=lambda v: v - 1):
        self.timer, self.valve = "599", "off"
        self.timer_takes, self.valve_moves = timer_takes, valve_moves
        # As Valve Controller 3 does: a run of N seconds is stored as N - 1.
        self.stores = stores
        self.posts = []

    def __call__(self, req):
        url = req.full_url
        if req.get_method() == "POST":
            body = json.loads(req.data)
            self.posts.append((url.split("/api/services/")[1], body["entity_id"]))
            if url.endswith("number/set_value") and self.timer_takes:
                self.timer = str(float(self.stores(body["value"])))
            if url.endswith("switch/turn_on") and self.valve_moves:
                self.valve = "on"
            if url.endswith("switch/turn_off"):
                self.valve = "off"
            return _Resp([])
        ent = url.rsplit("/", 1)[1]
        return _Resp({"state": self.timer if ent.startswith("number.") else self.valve,
                      "last_updated": "2026-12-22T19:26:02+00:00"})


def _ctl():
    from .. import havalve
    return havalve.ValveControl("http://127.0.0.1:8123", TOKEN, "switch.drain_valve",
                                "number.drain_valve_watering_duration",
                                sleep=lambda s: None,
                                clock=iter(range(0, 10_000, 5)).__next__)


def t_the_drain_is_opened_only_after_its_timer_reads_back():
    """Set the valve's own timer, read it back, and only then open.

    The timer lives on the valve, so it shuts on time with the Pi and the
    server gone. An open whose timer was not confirmed is never sent. And
    only the valve's own state says it moved: on 2026-12-22 Home Assistant
    took an open with a 200 and the valve, its gateway offline, did nothing.
    """
    print("\n  water — opening the drain")
    ha = _HA()
    with _opener(ha):
        ok, detail = _ctl().open_for(30)
    check("opened", ok, True)
    check("timer first, then the valve",
          ha.posts, [("number/set_value", "number.drain_valve_watering_duration"),
                     ("switch/turn_on", "switch.drain_valve")])
    check("to thirty minutes, which the valve stores as 1799 s", ha.timer, "1799.0")
    ha = _HA(stores=lambda v: v - 120)
    with _opener(ha):
        ok, detail = _ctl().open_for(30)
    check("two minutes short is a timer that did not take: not opened",
          (ok, [p for p in ha.posts if p[0] == "switch/turn_on"]), (False, []))
    ha = _HA(timer_takes=False)
    with _opener(ha):
        ctl = _ctl()
        ok, detail = ctl.open_for(30)
    check("a timer that did not take: not opened", ok, False)
    check("and the valve never asked to open",
          [p for p in ha.posts if p[0] == "switch/turn_on"], [])
    check("which is the one failure that says the open was not sent",
          ctl.sent_open, False)
    ha = _HA(valve_moves=False)
    with _opener(ha):
        ctl = _ctl()
        ok, detail = ctl.open_for(30)
    check("a 200 with the valve still shut is not an open", ok, False)
    check("and a close is sent to make sure", ha.posts[-1][0], "switch/turn_off")
    check("but the open WAS sent, so its minutes stay charged", ctl.sent_open, True)
    ha = _HA()
    ha.valve = "on"
    with _opener(ha):
        ok, _d = _ctl().close()
    check("closed", (ok, ha.valve), (True, "off"))


def t_the_valve_closing_itself_is_reported_when_its_timer_ends():
    """The open is reported at once; the close is the valve's own timer, so
    the Pi watches for it from just before that runs out and reads the meters
    the moment the valve reads shut. 2026-12-23: without it the card said
    "Open" for four minutes after the valve had shut; 2026-12-24, with a read
    at a fixed delay after the minute, 18 s, because the valve shuts early."""
    from .. import havalve, hameters
    print("\n  water — the valve's own close is reported")

    class Guard:
        def record(self, cmd):
            pass

    class Ctl:
        def __init__(self, ok):
            self.ok = ok

        def open_for(self, m):
            return self.ok, "open"

        def close(self):
            return True, "closed"

    def run(cmd, ok=True):
        asked = []
        havalve.execute(cmd, Guard(), control=Ctl(ok),
                        later=lambda d, fn: asked.append((d, fn)))
        hameters._WAKE.clear()
        hameters._AT_ONCE.clear()
        return asked

    got = run({"action": "drain", "value": 1})
    check("a one-minute open starts watching just BEFORE its timer runs out",
          [d for d, fn in got], [60 - havalve.CLOSE_WATCH_EARLY_S])
    check("early enough for a valve set a second short",
          0 < havalve.CLOSE_WATCH_EARLY_S < 60, True)
    check("a close needs no second read", run({"action": "drain", "value": 0}), [])
    check("nor an open the valve did not take",
          run({"action": "drain", "value": 5}, ok=False), [])

    class Watched:
        def __init__(self, state):
            self.state, self.within = state, None

        def wait_shut(self, within):
            self.within = within
            if isinstance(self.state, Exception):
                raise self.state
            return self.state

    def close_seen(state):
        hameters._WAKE.clear()
        hameters._AT_ONCE.clear()
        lines, ctl = [], Watched(state)
        havalve.report_close(ctl, log=lines.append, tick=iter([0.0, 7.5]).__next__)
        got = (hameters._WAKE.is_set(), hameters._AT_ONCE.is_set(), lines, ctl.within)
        hameters._WAKE.clear()
        hameters._AT_ONCE.clear()
        return got

    woke, at_once, lines, within = close_seen("off")
    check("the valve reading shut has the meters read", woke, True)
    check("at once: Home Assistant already has it", at_once, True)
    check("and it watched past the timer, not only up to it",
          within, havalve.CLOSE_WATCH_EARLY_S + havalve.CLOSE_WATCH_S)
    check("the journal says how long it watched",
          lines, ["drain timing: watched 7.5s for the valve's own close; "
                  "it reads shut, reported at once"])
    woke, at_once, lines, _ = close_seen("on")
    check("a valve still open after the watch: an ordinary read, not 'at once'",
          (woke, at_once), (True, False))
    check("and it says so", lines[0].endswith("it still reads on, left to the next read"), True)
    woke, at_once, lines, _ = close_seen(OSError("down"))
    check("Home Assistant failing mid-watch raises nothing, and still reads",
          (woke, at_once, "unreadable (OSError)" in lines[0]), (True, False, True))


def t_each_drain_step_is_timed_in_the_journal():
    """2026-12-23 one open took 2 s from the press and the next 23 s, and
    the journal said only "ok". Each step is timed, and so is the delivery,
    so the slow one can be named rather than guessed at."""
    import datetime as dt
    from .. import havalve
    print("\n  water — each drain step is timed")
    ticks = iter([0.0, 0.3, 0.3, 18.5, 18.5, 18.9, 18.9, 21.0])
    ctl = havalve.ValveControl("http://127.0.0.1:8123", TOKEN, "switch.drain_valve",
                               "number.drain_valve_watering_duration",
                               sleep=lambda s: None,
                               clock=iter(range(0, 10_000, 5)).__next__,
                               tick=ticks.__next__)

    class Guard:
        def record(self, cmd):
            pass

    lines = []
    issued = (dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=2)).isoformat()
    with _opener(_HA()):
        havalve.execute({"action": "drain", "value": 1, "issued": issued}, Guard(),
                        control=ctl, later=lambda d, fn: None, log=lines.append)
    check("one journal line", len(lines), 1)
    line = lines[0] if lines else ""
    check("each step, with how long it took",
          line.split("; ", 1)[-1],
          "set timer 0.3s, timer read back 18.2s, open 0.4s, valve reports on 2.1s")
    check("and how long it took to arrive", line.startswith("drain timing: arrived 2."), True)
    check("an issue time it cannot read is said, not guessed",
          (havalve._delivery({"issued": "soon"}), havalve._delivery({})), (None, None))


def t_the_drain_client_can_call_three_things_and_no_others():
    """Three services on the two configured entities. A command cannot name
    an entity: they come from the Pi's settings."""
    from .. import havalve, hameters
    print("\n  water — what the drain client can call")
    ctl = _ctl()
    with _opener(_HA()) as seen:
        for call in (("switch", "turn_on", "switch.pool_heater"),
                     ("light", "turn_on", "switch.drain_valve"),
                     ("number", "set_value", "switch.drain_valve")):
            try:
                ctl._call(*call)
                got = "sent"
            except ValueError:
                got = "refused"
            check(f"{call[0]}.{call[1]} on {call[2]} is refused", got, "refused")
    check("and nothing reached Home Assistant", len(seen), 0)
    check("the meter reader still has one method, a read",
          sorted(k for k, v in vars(hameters.HomeAssistant).items()
                 if callable(v) and not k.startswith("_")), ["state"])
    try:
        havalve.ValveControl("http://127.0.0.1:8123", TOKEN, "switch.a/../b", "number.t")
        bad = "built"
    except ValueError:
        bad = "refused"
    check("an entity bent into a path is refused", bad, "refused")


def t_only_an_admin_may_open_the_drain():
    """The household's decision, 2026-12-22: the drain is admin only, while
    every other press on /api/control stays at operate."""
    from .. import access
    print("\n  water — who may open the drain")
    pol = {"access": {"admins": ["owner@x.y"], "operators": ["p@x.y"], "viewers": ["g@x.y"]}}
    check("an admin may", access.may_action("owner@x.y", "drain", pol)[0], True)
    check("an operator may not",
          access.may_action("p@x.y", "drain", pol)[:2], (False, "admin"))
    check("an operator still may switch a circuit",
          access.may_action("p@x.y", "set", pol)[0], True)
    check("a viewer may do neither",
          (access.may_action("g@x.y", "drain", pol)[0],
           access.may_action("g@x.y", "set", pol)[0]), (False, False))


def t_opening_the_drain_is_opt_in():
    """No timer setting, no control: the Pi that only watches stays watching."""
    from .. import commands as C, havalve
    print("\n  water — opening the drain is opt-in")
    base = {"POOLHOUND_HA": "http://127.0.0.1:8123",
            "POOLHOUND_VALVE_DRAIN": "switch.drain_valve,sensor.drain_valve_battery"}
    check("watching only", havalve.enabled(base), False)
    check("with the timer", havalve.enabled(dict(base, POOLHOUND_VALVE_DRAIN_TIMER=
                                                 "number.drain_valve_watering_duration")), True)
    check("a timer that is not a number entity",
          havalve.enabled(dict(base, POOLHOUND_VALVE_DRAIN_TIMER="switch.x")), False)
    try:
        havalve.client(env=base)
        got = "built"
    except C.Refused as e:
        got = "refused"
    check("a command on a watching Pi is refused, not ignored", got, "refused")


def _w_row(day, rain, et0):
    return {"date": day, "rain_in": str(rain), "precip_in": str(rain), "et0_in": str(et0)}


def t_the_drain_rate_is_measured_from_the_drains():
    """Gallons the meter counted over the minutes the valve was open.

    The 2026-12-22 test: 121.3 L (32.04 gal) in 606 s is 3.17 gal/min. The
    figure held from an earlier run and re-reported is not this run's water.
    """
    from .. import water
    print("\n  water — the drain's rate")
    o = T0
    rows = [_drain(o - dt.timedelta(hours=3), 50.0),          # held from before
            _valve(o, "open"), _drain(o + dt.timedelta(seconds=10), 50.0),
            _drain(o + dt.timedelta(minutes=5), 16.0),
            _drain(o + dt.timedelta(minutes=10), 32.04),
            _valve(o + dt.timedelta(seconds=606), "closed")]
    gpm, why = water.drain_rate(rows)
    check("3.17 gal a minute", round(gpm, 2), 3.17)
    check("and says it was measured", why, "measured over 1 drain")
    check("a setting stands in until one is measured",
          water.drain_rate([], {"meters": {"drain_gpm": 3.0}})[0], 3.0)
    check("and nothing is invented without either", water.drain_rate([])[0], None)
    short = [_valve(o, "open"), _drain(o + dt.timedelta(seconds=30), 1.0),
             _valve(o + dt.timedelta(minutes=1), "closed")]
    check("a one-minute test is not a rate", water.drain_rate(short)[0], None)


def t_rain_since_the_last_drain_becomes_minutes():
    """Net rain since the last drain, over the surface, at the drain's rate.

    Ended days only, after the last drain closed, and evaporation taken off.
    More than one run's worth is said as runs, because one run is capped.
    """
    from .. import commands as C, water
    print("\n  water — how long to drain for the rain")
    now = dt.datetime(2026, 12, 22, 15, 0)
    cfg = {"meters": {"surface_sqft": 600, "drain_gpm": 3.17}}
    weather = [_w_row("2026-12-18", 2.0, 0.05),     # before the last drain
               _w_row("2026-12-20", 0.6, 0.05),
               _w_row("2026-12-21", 0.5, 0.05),
               _w_row("2026-12-22", 3.0, 0.0)]       # today: not a day yet
    drained = [_valve(dt.datetime(2026, 12, 19, 10), "open"),
               _valve(dt.datetime(2026, 12, 19, 11), "closed")]
    sg = water.suggestion(weather, drained, cfg, None, now)
    check("only the days after the last drain, and not today",
          (sg["rain_in"], sg["evap_in"], sg["net_in"]), (1.1, 0.1, 1.0))
    check("an inch over 600 sq ft", sg["gallons"], 374)
    check("at 3.17 gal/min, to the next five minutes", sg["minutes"], 120)
    check("which is one run, since a run is a storm's worth",
          (sg["runs"], C.DRAIN_MAX_MIN >= 120), (1, True))
    check("and heavy enough to say by email", sg["heavy"], True)
    check("said in words",
          water.drain_words(sg).endswith("Drain for about 120 min."), True)
    dry = water.suggestion([_w_row("2026-12-21", 0.1, 0.05)], [], cfg, None, now)
    check("a damp day is not worth a drain", (dry["worth_it"], dry["minutes"]), (False, None))
    noarea = water.suggestion(weather, drained, {}, None, now)
    check("no surface area, no gallons invented",
          (noarea["gallons"], noarea["minutes"]), (None, None))


def t_heavy_rain_is_said_once():
    """Once per rain, and only where the drain meter is set up."""
    from .. import watch
    print("\n  water — heavy rain, said once")
    now = dt.datetime(2026, 12, 22, 15, 0)
    cfg = {"meters": {"surface_sqft": 600, "drain_gpm": 3.17}}
    weather = [_w_row("2026-12-21", 1.6, 0.05)]
    st, told = {}, []
    def run(status):
        watch._suggest_drain(cfg, now, st, True,
                             lambda **k: told.append(k["title"]) or True,
                             [], status, weather, {})
    run(None)
    check("not on an install without meters", told, [])
    run(_fresh(now))
    run(_fresh(now))
    check("once, however many runs see it", told, ["1.55 in of rain since the last drain"])


# ------------------------------------------------------------------ breakers
def _w(needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code("poolhound/water.py", "poolhound.water",
                                    needle, replacement)


def _h(needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code("poolhound/hameters.py", "poolhound.hameters",
                                    needle, replacement)


def _wa(needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code("poolhound/watch.py", "poolhound.watch",
                                    needle, replacement)


def _c(needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code("poolhound/collection.py", "poolhound.collection",
                                    needle, replacement)


def _cm(needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code("poolhound/commands.py", "poolhound.commands",
                                    needle, replacement)


def _hv(needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code("poolhound/havalve.py", "poolhound.havalve",
                                    needle, replacement)


def t_a_drain_runs_a_stopped_pump_and_puts_it_back():
    """The drain is teed off the pump, so an open with the pump off moves no
    water: 2026-12-25, fifty minutes of a 110-minute drain at midnight, the
    meter counting nothing. An open starts a stopped pump BEFORE the valve,
    and the drain's end stops it -- only a pump the drain started, and only
    if nobody switched it since."""
    from .. import drainpump as DP
    print("\n  water — a drain runs the pump, and puts it back as it found it")

    class Guard:
        def __init__(self):
            self.last, self.cooling = {}, False
            self._t = 0.0

        def check(self, cmd, heating=False):
            from ..commands import Refused
            if self.cooling and cmd["value"] == 1:
                raise Refused("Filter pump changed 30s ago and has a 120s cooldown.")

        def record(self, cmd):
            self._t += 1
            self.last[cmd["device"]] = self._t

    def run(pump, valve_ok=True, cooling=False, panel_follows=True):
        DP._reset()
        g, presses, order, ends = Guard(), [], [], []
        g.cooling = cooling
        state = {"on": pump}

        def set_pump(v):
            presses.append(v)
            order.append(f"pump {v}")
            if panel_follows:
                state["on"] = bool(v)
            return 200, "Ok"

        def valve(cmd, after_shut):
            order.append("valve close" if cmd["value"] == 0 else "valve open")
            ends.append(after_shut)
            return {"ok": valve_ok, "detail": "open" if valve_ok else "refused"}
        cmd = {"id": "d1", "action": "drain", "value": 10, "by": "owner"}
        r = DP.open_drain(cmd, g, lambda: state["on"], set_pump, valve,
                          sleep=lambda s: None, clock=iter(range(0, 999, 5)).__next__)
        return r, presses, order, ends, g, state, set_pump, valve

    r, presses, order, ends, g, state, set_pump, valve = run(pump=False)
    check("a stopped pump is started before the valve opens",
          order, ["pump 1", "valve open"])
    check("and the answer says so", "pump was off" in (r.get("detail") or ""), True)
    ends[0]()
    check("the drain's end stops the pump it started", presses, [1, 0])

    r, presses, order, ends, *_ = run(pump=True)
    check("a running pump is not pressed", presses, [])
    ends[0]()
    check("and the drain's end leaves a pump it did not start", presses, [])

    r, presses, order, ends, g, state, *_ = run(pump=False)
    g.last.clear()                       # the Guard prunes a cooldown it no longer needs
    ends[0]()
    check("a drain longer than the pump's cooldown still stops its pump",
          presses, [1, 0])

    r, presses, order, ends, g, state, *_ = run(pump=False)
    DP.switched({"action": "set", "device": "Filter_Pump", "value": 1})   # the app, since
    ends[0]()
    check("a pump switched by someone else since is theirs", presses, [1])

    from ..commands import Refused
    try:
        run(pump=False, cooling=True)
        refused = ""
    except Refused as e:
        refused = str(e)
    check("a pump in its cooldown is not forced, and no drain opens",
          "drain was not opened" in refused, True)

    r, presses, order, *_ = run(pump=False, valve_ok=False)
    check("a valve that would not open puts the pump back off", presses, [1, 0])

    r, presses, order, *_ = run(pump=False, panel_follows=False)
    check("a pump the panel never reports running opens no drain",
          ("valve open" in order, r.get("ok")), (False, False))

    r, presses, order, ends, g, state, set_pump, valve = run(pump=False)
    DP.close_drain({"id": "d2", "action": "drain", "value": 0, "by": "owner"},
                   g, lambda: state["on"], set_pump, valve)
    check("closing the drain stops the pump it started", presses, [1, 0])
    ends[0]()
    check("and the old timer finds nothing left to stop", presses, [1, 0])
    DP._reset()


def t_a_pump_stopped_mid_drain_is_started_again_or_the_drain_closed():
    """2026-12-26: a 110-minute drain opened with the pump running ran its last
    nine minutes with no flow, because the panel's program stopped the pump at
    16:03. A pump the PANEL stops mid-drain is started again, once, and is the
    drain's from then; a second stop, or a stop poolhound made, closes it."""
    from .. import drainpump as DP
    print("\n  water — a pump stopped mid-drain is started again, or the drain closed")

    class Guard:
        cooling = False
        def check(self, cmd, heating=False):
            from ..commands import Refused
            if self.cooling and cmd["value"] == 1:
                raise Refused("Filter pump has a 120s cooldown.")
        def record(self, cmd):
            pass

    def opened(pump=True, minutes=60):
        DP._reset()
        g, presses, closes, ends = Guard(), [], [], []
        state = {"on": pump}
        def set_pump(v):
            presses.append(v); state["on"] = bool(v); return 200, "Ok"
        def valve(cmd, after_shut):
            ends.append(after_shut); return {"ok": True, "detail": "open"}
        cmd = {"id": "d1", "action": "drain", "value": minutes, "by": "owner"}
        DP.open_drain(cmd, g, lambda: state["on"], set_pump, valve,
                      sleep=lambda s: None, clock=lambda: 1000.0)
        def stopped(at=1600.0):
            state["on"] = False
            return DP.pump_went_off(g, set_pump, closes.append, clock=lambda: at)
        return g, presses, closes, ends, stopped, state

    g, presses, closes, ends, stopped, state = opened(pump=True)
    check("the panel stopping a running pump mid-drain starts it again",
          (stopped(), presses, closes), ("restarted", [1], []))
    ends[0]()
    check("and the drain's end now stops it, since the drain started it",
          presses, [1, 0])

    g, presses, closes, ends, stopped, state = opened(pump=True)
    stopped()
    check("stopped at the panel a second time, the drain is closed instead",
          (stopped(), presses, closes), ("closed", [1], ["owner"]))

    g, presses, closes, ends, stopped, state = opened(pump=True)
    DP.switched({"action": "set", "device": "Filter_Pump", "value": 0})   # the app
    check("a pump poolhound switched off closes the drain, and is not restarted",
          (stopped(), presses, closes), ("closed", [], ["owner"]))

    g, presses, closes, ends, stopped, state = opened(pump=True)
    DP.switched({"action": "all_off"})
    check("so does everything off", (stopped(), closes), ("closed", ["owner"]))

    g, presses, closes, ends, stopped, state = opened(pump=False)
    check("a pump the drain started, stopped by the panel, is started again",
          (stopped(), presses), ("restarted", [1, 1]))

    g, presses, closes, ends, stopped, state = opened(pump=True)
    g.cooling = True
    check("a pump that cannot be started again closes the drain",
          (stopped(), presses, closes), ("closed", [], ["owner"]))

    g, presses, closes, ends, stopped, state = opened(pump=True, minutes=60)
    check("within two minutes of the drain's end, nothing is done",
          (stopped(at=1000.0 + 60 * 60 - 60), presses, closes), (None, [], []))

    g, presses, closes, ends, stopped, state = opened(pump=True)
    ends[0]()
    check("after the drain has ended, a stopped pump is nobody's business",
          (stopped(), presses, closes), (None, [], []))

    g, presses, closes, ends, stopped, state = opened(pump=True)
    DP.close_drain({"id": "d2", "action": "drain", "value": 0, "by": "owner"},
                   g, lambda: state["on"], lambda v: (200, "Ok"),
                   lambda c, a: {"ok": True, "detail": "closed"})
    check("and after it was closed", (stopped(), closes), (None, []))

    def boom(by):
        raise RuntimeError("no Home Assistant")
    g, presses, closes, ends, stopped, state = opened(pump=True)
    DP.switched({"action": "all_off"})
    state["on"] = False
    check("a close that fails does not raise on the watcher's thread",
          DP.pump_went_off(g, lambda v: (200, "Ok"), boom, clock=lambda: 1600.0), None)
    DP._reset()


def t_a_drain_survives_an_agent_restart():
    """The drain's end was a thread, and update-pi.sh restarts the agent on
    every deploy: a drain open across one forgot the pump it started (left ON
    after the valve shut) and stopped watching for the panel stopping it.
    Its state is in /run now, and restore() re-arms its end."""
    import json, os, tempfile
    from .. import drainpump as DP
    print("\n  water — a drain survives an agent restart")

    class Guard:
        def check(self, cmd, heating=False):
            pass
        def record(self, cmd):
            pass

    d = tempfile.mkdtemp()
    path = os.path.join(d, "drain.json")

    def restart():
        """The process dies: memory goes, the file in /run stays."""
        keep = DP.STATE
        DP.STATE = None
        DP._reset()
        DP.STATE = keep

    def opened(pump, minutes=60):
        DP.STATE = None
        DP._reset()
        DP.STATE = path
        state, presses = {"on": pump}, []
        def set_pump(v):
            presses.append(v); state["on"] = bool(v); return 200, "Ok"
        cmd = {"id": "d1", "action": "drain", "value": minutes, "by": "owner"}
        DP.open_drain(cmd, Guard(), lambda: state["on"], set_pump,
                      lambda c, a: {"ok": True, "detail": "open"},
                      sleep=lambda s: None, clock=lambda: 1000.0)
        return state, presses, set_pump

    def restored(state, set_pump, at):
        timers = []
        until = DP.restore(Guard(), lambda: state["on"], set_pump,
                           lambda delay, fn: timers.append((delay, fn)),
                           clock=lambda: at)
        return until, timers

    try:
        state, presses, set_pump = opened(pump=False)
        check("an open drain is written where a restart finds it",
              os.path.exists(path), True)
        restart()
        until, timers = restored(state, set_pump, at=1600.0)
        check("restored, its end is re-armed for the time that is left",
              (until, [t[0] for t in timers], DP.owner()["drain"]),
              (1000.0 + 3600, [3000.0], "d1"))
        timers[0][1]()
        check("and its end stops the pump the drain started before the restart",
              (presses, os.path.exists(path)), ([1, 0], False))

        state, presses, set_pump = opened(pump=True)
        restart()
        until, timers = restored(state, set_pump, at=1600.0)
        state["on"] = False
        check("after a restart, the panel stopping the pump mid-drain still starts it",
              DP.pump_went_off(Guard(), set_pump, lambda by: None,
                               clock=lambda: 1700.0), "restarted")
        timers[0][1]()
        check("and the restored drain's end stops it", presses, [1, 0])

        state, presses, set_pump = opened(pump=True)
        state["on"] = False
        DP.pump_went_off(Guard(), set_pump, lambda by: None, clock=lambda: 1600.0)
        restart()
        restored(state, set_pump, at=1650.0)
        state["on"] = False
        closes = []
        check("a pump already started again once is not started a second time "
              "across a restart", DP.pump_went_off(Guard(), set_pump, closes.append,
                                                   clock=lambda: 1700.0), "closed")

        state, presses, set_pump = opened(pump=False)
        restart()
        until, timers = restored(state, set_pump, at=1000.0 + 3600 + 30)
        check("a drain that ended while the agent was down is finished at once",
              (until, timers, presses), (None, [], [1, 0]))

        state, presses, set_pump = opened(pump=False)
        restart()
        until, timers = restored(state, set_pump,
                                 at=1000.0 + 3600 + DP.RESTORE_LATE_S + 60)
        check("one that ended long before leaves the pump alone: it may be "
              "somebody else's by now",
              (until, presses, DP.owner()["drain"]), (None, [1], None))

        with open(path, "w") as f:
            json.dump({"drain": "d9", "owner": "d9", "by": "x",
                       "until": 1000.0 + 10 * 3600}, f)
        restart()
        until, timers = restored({"on": True}, lambda v: (200, "Ok"), at=1000.0)
        check("an end further ahead than any drain runs is not believed",
              (until, timers, DP.active()["drain"]), (None, [], None))

        with open(path, "w") as f:
            f.write("{not json")
        restart()
        check("an unreadable file restores nothing and does not raise",
              restored({"on": True}, lambda v: (200, "Ok"), at=1000.0), (None, []))

        import time as _t
        from .. import agent, havalve
        havalve.restored(None)
        with open(path, "w") as f:
            json.dump({"drain": "d3", "owner": None, "by": "owner",
                       "until": _t.time() + 600}, f)
        restart()
        timers = []
        at = agent.restore_drain(Guard(), path=path,
                                 later=lambda delay, fn: timers.append(fn))
        check("the agent's restore puts the drain back on poolhound local's card",
              (havalve.open_until(), len(timers)), (at, 1))
        havalve.restored(None)
    finally:
        DP.STATE = None
        DP._reset()


def t_the_watcher_hands_a_stopped_pump_to_the_drain():
    """agent.drain_watch: only a pump going OFF, only while a drain is open,
    and on its own thread."""
    from .. import agent, drainpump as DP
    print("\n  water — the watcher tells the drain when the pump stops")
    started = []
    hook = agent.drain_watch(runner=None, guard=None, start=started.append)
    DP._reset()
    hook([("pump", "0")])
    check("no drain open: nothing is started", started, [])
    with DP._LOCK:
        DP._begin({"id": "d1", "value": 60, "by": "owner"}, lambda: 0.0)
    hook([("pump", "1")])
    hook([("spa", "0")])
    check("a pump going on, or another circuit, starts nothing", started, [])
    hook([("pump", "0"), ("spa", "0")])
    check("the pump going off during a drain is handed over", len(started), 1)
    DP._reset()


def t_the_drain_opening_and_shutting_is_emailed():
    """Asked for on 2026-12-31: an email when the drain starts and stops.

    Told by the push as it happens and caught up by the watchdog; each edge
    once, an undelivered one tried again, and a first look adopts where the
    valve is rather than mailing the history.
    """
    from .. import water
    print("\n  water — the drain opening and shutting, by email")
    rows = [_valve(T0 - dt.timedelta(hours=1), "closed"),
            _valve(T0 - dt.timedelta(minutes=50), "unavailable"),
            _valve(T0 - dt.timedelta(minutes=40), "closed")]
    check("unavailable and a repeat are no edge", water.drain_edges(rows), [])
    with _data() as (d, cfg):
        sent = []
        tell = lambda rows, now, st=None, ok=True: water.tell_drain(
            cfg, now=now, rows=rows, st=st or _fresh(now), data=d,
            notify=lambda **k: sent.append(k) or ok)
        old = rows + [_valve(T0 - dt.timedelta(minutes=30), "open")]
        check("a first look mails nothing", (tell(old, T0), sent), (0, []))
        rows = old + [_valve(T0 - dt.timedelta(minutes=20), "closed")]
        rows += [_drain(T0 - dt.timedelta(minutes=19), 31.7)]
        check("the shut is mailed", tell(rows, T0), 1)
        check("with how long it was open and what the meter counted",
              (sent[-1]["title"], sent[-1]["message"]),
              ("The pool drain shut",
               "It was open 10 minutes. The drain meter counted 32 gallons."))
        check("and on the drain's own switch on Settings", sent[-1]["group"], "drain")
        check("told once", tell(rows, T0 + dt.timedelta(minutes=5)), 0)

        opened = T0 + dt.timedelta(minutes=10)
        rows += [_valve(opened, "open")]
        st = _fresh(opened, drain_until=_until(opened + dt.timedelta(minutes=110)))
        n = len(sent)
        check("an opening the relay could not take is not marked told",
              tell(rows, opened, st, ok=False), 0)
        check("and is tried again", tell(rows, opened + dt.timedelta(minutes=1), st), 1)
        check("saying when it is due to shut",
              sent[-1]["message"].startswith("Due to shut at")
              and "after 110 minutes" in sent[-1]["message"], True)
        check("the failed try and the retry were both attempts", len(sent) - n, 2)
        rows += [_valve(opened + dt.timedelta(minutes=30), "closed"),
                 _valve(opened + dt.timedelta(minutes=31), "open")]
        check("one from Smart Life says its length is not known here",
              (tell(rows, opened + dt.timedelta(minutes=32)),
               "Smart Life" in sent[-1]["message"]), (2, True))
        rows += [_valve(opened + dt.timedelta(hours=1), "closed")]
        check("an edge older than six hours when first seen is history",
              tell(rows, opened + dt.timedelta(hours=8)), 0)

        from .. import watch
        rows += [_valve(opened + dt.timedelta(hours=9), "open")]
        told = []
        watch._watch_meters(cfg, opened + dt.timedelta(hours=9, minutes=1), {}, True, False,
                            notify_fn=lambda **k: told.append(k) or True,
                            meter_rows=rows, status=_fresh(opened), weather_rows=[],
                            shape={}, told_data=d)
        check("the watchdog catches up what the push did not send",
              [k["title"] for k in told if k.get("group") == "drain"],
              ["The pool drain opened"])
    import inspect
    from .. import routes_agent
    check("the push tells it at once, on a thread of its own",
          "threading.Thread(target=water.tell_drain" in inspect.getsource(routes_agent.meter),
          True)


def t_the_panels_program_window_is_read():
    """Whether one of the panel's programs has a device on now.

    MEASURED 2026-12-31: the filter program runs 10:00 AM to 4:00 PM, ALL
    DAYS, as AqualinkD reads it off the panel.
    """
    from .. import programs as P, commands as C
    print("\n  water — the panel's program window")
    raw = {"type": "programs", "state": "ok", "programs": [
        {"device": "FILTER PUMP", "pgm": 1, "of": 1, "on": "10:00 AM", "off": "4:00 PM",
         "days": "ALL DAYS"},
        {"device": "SPA", "pgm": 0, "of": 0, "on": "", "off": "", "days": ""}]}
    at = lambda h, m, day=31: dt.datetime(2026, 12, day, h, m)
    check("the panel's clock words read back",
          [C.clock_minutes(w) for w in ("10:00 AM", "4:00 PM", "12:00 AM", "12:30 PM", "13:00 PM")],
          [600, 960, 0, 750, None])
    check("10:19, inside the filter program", P.runs_now(raw, "Filter_Pump", at(10, 19)),
          (True, "until 4:00 PM"))
    check("9:59 and 4:00 PM are outside it",
          [P.runs_now(raw, "Filter_Pump", t)[0] for t in (at(9, 59), at(16, 0))], [False, False])
    check("a device with no program entered is not on", P.runs_now(raw, "Spa", at(12, 0))[0],
          False)
    check("programs not read are no program",
          P.runs_now(dict(raw, state="reading"), "Filter_Pump", at(12, 0))[0], False)
    wk = {"type": "programs", "state": "ok", "programs": [dict(raw["programs"][0], days="WEEKDAYS")]}
    check("a weekday program on a Saturday is not on",
          P.runs_now(wk, "Filter_Pump", dt.datetime(2027, 1, 2, 12, 0))[0], False)
    odd = {"type": "programs", "state": "ok", "programs": [dict(raw["programs"][0], days="MON WED")]}
    check("days the panel has not been seen to write are not guessed at",
          P.runs_now(odd, "Filter_Pump", at(12, 0))[0], False)
    night = {"type": "programs", "state": "ok", "programs": [
        dict(raw["programs"][0], on="10:00 PM", off="2:00 AM")]}
    check("a program past midnight runs into the next morning",
          [P.runs_now(night, "Filter_Pump", t)[0] for t in (at(23, 0), at(1, 0), at(3, 0))],
          [True, True, False])


def t_a_drain_leaves_on_a_pump_the_panels_program_wants():
    """MEASURED 2026-12-31: a drain opened at 08:29 started the pump, the
    filter program's 10:00 start found it already on, and the drain's end at
    10:19 stopped it for the rest of a program that runs to 4:00 PM."""
    from .. import drainpump as DP
    print("\n  water — a drain ends inside the filter program")

    class Guard:
        def check(self, cmd, heating=False):
            pass

        def record(self, cmd):
            pass
    saved = DP.PROGRAM_RUNS
    try:
        for runs, want, why in (((True, "until 4:00 PM"), [1], "inside the program: left on"),
                                ((False, None), [1, 0], "outside it: stopped")):
            DP._reset()
            DP.PROGRAM_RUNS = lambda r=runs: r
            presses, ends, said = [], [], []
            state = {"on": False}

            def set_pump(v):
                presses.append(v)
                state["on"] = bool(v)
                return 200, "Ok"
            DP.open_drain({"id": "d1", "action": "drain", "value": 110, "by": "owner"},
                          Guard(), lambda: state["on"], set_pump,
                          lambda c, after: ends.append(after) or {"ok": True, "detail": "open"},
                          sleep=lambda s: None, clock=iter(range(0, 999, 5)).__next__,
                          log=said.append)
            ends[0]()
            check(f"the drain's end, {why}", presses, want)
            if runs[0]:
                check("and the journal says why it was left on",
                      any("program runs it now, until 4:00 PM" in x for x in said), True)
        DP._reset()

        def broken():
            raise OSError("AqualinkD down")
        DP.PROGRAM_RUNS = broken
        presses, ends, said = [], [], []
        state = {"on": False}

        def set_pump2(v):
            presses.append(v)
            state["on"] = bool(v)
            return 200, "Ok"
        DP.open_drain({"id": "d2", "action": "drain", "value": 10, "by": "owner"},
                      Guard(), lambda: state["on"], set_pump2,
                      lambda c, after: ends.append(after) or {"ok": True, "detail": "open"},
                      sleep=lambda s: None, clock=iter(range(0, 999, 5)).__next__,
                      log=said.append)
        ends[0]()
        check("programs that cannot be read: the pump it started is stopped, as before",
              (presses, any("could not read the panel's programs" in x for x in said)),
              ([1, 0], True))
    finally:
        DP.PROGRAM_RUNS = saved
        DP._reset()


def t_a_drain_waits_for_a_resting_pump():
    """MEASURED 2026-12-31: two presses a minute after a drain ended were
    refused for the pump's 120 s cooldown -- the pump that drain had just
    stopped -- and poolhound local said "started". A drain now waits out the
    rest, outside the runner's lock, and an "everything off" cancels it."""
    from .. import agent, pirunner, drainpump as DP, commands as C
    print("\n  water — a drain waits for a resting pump")
    with _data():
        g = agent.Guard(path=os.path.join(os.environ["POOLHOUND_DATA"], "guard.json"))
        g.record(C.validate(C.new_command("set", "Filter_Pump", 0, "drain")))
        left = DP.rest_s(g, lambda: False)
        check("a pump stopped this second rests about its cooldown",
              115 <= left <= 120, True)
        check("a running pump does not hold a drain", DP.rest_s(g, lambda: True), 0.0)
        check("and an OFF is never held", g.rest_s(C.validate(
            C.new_command("set", "Filter_Pump", 0, "x"))), 0.0)

        def runner(rest, sleeps, ran, during=None):
            def execute(cmd, guard):
                ran.append(cmd["value"])
                return {"ok": True, "detail": "open", "pump_started": True}

            def sleep(s):
                sleeps.append(s)
                if during:
                    during()
            r = pirunner.Runner(execute, None, lambda: {}, log=lambda *a: None,
                                sleep=sleep, drain_rest=lambda cmd: rest)
            return r
        cmd = C.validate(C.new_command("drain", C.DRAIN_DEVICE, 110, "owner"))

        sleeps, ran, waited = [], [], []
        r = runner(50, sleeps, ran)
        got = r.run_command(dict(cmd), "owner", rest_inline=True, on_rest=waited.append)
        check("poolhound local: waits, then opens, and answers with the open",
              (sleeps, ran, got.get("ok"), waited), ([52], [110], True, [52]))

        import threading
        sleeps, ran = [], []
        r = runner(50, sleeps, ran)
        before = set(threading.enumerate())
        got = r.run_command(dict(cmd), "owner")
        for t in set(threading.enumerate()) - before:
            t.join(5)
        check("from the app: answered at once as waiting, not as opened",
              (got.get("deferred_s"), "opens in about 52 s" in got.get("detail", "")),
              (52, True))
        check("and opened once the pump has rested", (sleeps, ran), ([52], [110]))

        sleeps, ran = [], []
        r = runner(50, sleeps, ran, during=lambda: r.everything_off())
        got = r.run_command(dict(cmd), "owner", rest_inline=True)
        check("everything off during the wait cancels the drain",
              (ran, "everything was switched off" in (got.get("refused") or "")), ([], True))

        sleeps, ran = [], []
        close = C.validate(C.new_command("drain", C.DRAIN_DEVICE, 0, "owner"))
        r = runner(50, sleeps, ran, during=lambda: r.run_command(dict(close), "owner"))
        got = r.run_command(dict(cmd), "owner", rest_inline=True)
        check("a close while the open waits shuts it, and the open is not opened",
              (ran, "pressed again" in (got.get("refused") or "")), ([0], True))

        sleeps, ran, acks = [], [], []
        r = runner(50, sleeps, ran)
        r.after_deferred = lambda c, res: acks.append((c["id"], res.get("ok")))
        before = set(threading.enumerate())
        first = r.run_command(dict(cmd), "owner")
        for t in set(threading.enumerate()) - before:
            t.join(5)
        check("the first ack says pending; the outcome follows as a second",
              (first.get("pending"), acks), (True, [(cmd["id"], True)]))

        import inspect
        src = inspect.getsource(agent.claim_server)
        check("poolhound local's Close takes no slot an open could be holding",
              "if not closing and not _LOCAL_DRAIN.acquire(blocking=False):" in src
              and "closing = not cmd.get(\"value\")" in src, True)
        check("and closes have one slot of their own, a turned-away one still cancelling",
              "if closing and not _LOCAL_DRAIN_CLOSE.acquire(blocking=False):\n"
              "                    # Still cancels an open pressed since the close under way.\n"
              "                    runner.cancel_waiting_drain()" in src, True)

        # An open that did NOT wait, overtaken by a close before the lock.
        sleeps, ran = [], []
        r = runner(0, sleeps, ran)
        real = r.lock

        class Gate:
            def __enter__(self):
                if not ran:
                    r.cancel_waiting_drain()       # a close pressed now
                return real.__enter__()

            def __exit__(self, *a):
                return real.__exit__(*a)
        r.lock = Gate()
        got = r.run_command(dict(cmd), "owner")
        check("an open a close overtook on its way to the lock is not opened",
              (ran, "pressed again" in (got.get("refused") or "")), ([], True))

        sleeps, ran = [], []
        r = runner(pirunner.DRAIN_REST_MAX_S + 1, sleeps, ran)
        r.run_command(dict(cmd), "owner", rest_inline=True)
        check("a rest longer than any the pump takes is not waited for",
              (sleeps, ran), ([], [110]))
        sleeps, ran = [], []
        r = runner(50, sleeps, ran)
        r.run_command(C.validate(C.new_command("drain", C.DRAIN_DEVICE, 0, "owner")),
                      "owner", rest_inline=True)
        check("a close never waits", sleeps, [])

    words = agent._local_drain_outcome
    check("the card's words: refused, with the Pi's reason",
          words(cmd, {"ok": False, "refused": "Filter pump changed 71s ago"}),
          ("refused", "not opened: Filter pump changed 71s ago"))
    check("a failure's own text stays in the journal",
          "401 Unauthorized" in words(cmd, {"ok": False, "error": "401 Unauthorized"})[1],
          False)
    check("and an open says what the pump did",
          words(cmd, {"ok": True, "pump_started": True}),
          ("done", "open for 110 min; the pump was started for it, and goes off when it ends"))


def t_poolhound_local_shows_and_opens_the_drain():
    """The Pi's own page drains the pool with the internet down: the card
    reads the valve and meter off the Pi, and an open is the app's own drain
    command -- validated, the Guard's, the pump handled -- never a bare call.
    What it serves the house network names no entity and no token."""
    import json
    from .. import agent, hameters, havalve, drainpump, pirunner
    print("\n  water — poolhound local's Pool drain card")
    saved = dict(hameters._LATEST)
    try:
        hameters._LATEST.clear()
        check("a Pi with no meters offers no drain",
              agent.local_drain_view()["control"], False)
        hameters._LATEST.update(read_at="2026-12-25T01:00:00-0800", ha="ok", control=True,
            readings=[{"role": "valve", "raw": "on", "ts": "t", "battery": "31", "unit": ""},
                      {"role": "drain", "raw": "121.3", "ts": "t", "battery": "100", "unit": "L"}])
        havalve._OPEN_UNTIL["at"] = 1000.0 + 600
        v = agent.local_drain_view(now=1000.0)
        check("open, with the minutes its own timer has left",
              (v["valve"], v["left_s"]), ("open", 600))
        check("this run's water in gallons", v["drain_run_gal"], 32.0)
        check("no entity id or token in what the house network is served",
              "switch." in json.dumps(v) or "number." in json.dumps(v), False)
    finally:
        hameters._LATEST.clear()
        hameters._LATEST.update(saved)
        havalve._OPEN_UNTIL["at"] = None
    import datetime as dt
    r = pirunner.Runner.__new__(pirunner.Runner)
    # ITS OWN COUNT, NOT THE MACHINE'S. Without drain_state this runner used
    # LOCAL_DRAIN_STATE -- /tmp/poolhound on a Mac, /run/poolhound on a Linux
    # box -- so every run added 20 minutes to a real file, and the twelfth run
    # of the day found the cap reached and failed this case.
    import tempfile as _tf
    _own = _tf.mkdtemp(prefix="poolhound-drain-")
    r.guard, r.drain_state = None, _own + "/local-drain.json"
    cmd, err = r.local_drain({"minutes": 20})
    check("an open is the app's drain command, by the page's door",
          (cmd and cmd["action"], cmd and cmd["value"], cmd and cmd["by"]),
          ("drain", 20, pirunner.LOCAL_DOOR))
    check("and a run past the cap is refused before anything moves",
          r.local_drain({"minutes": 999})[0], None)
    check("the agent takes it as one of the page's edits",
          "drain" in agent.LOCAL_EDITS, True)
    import os, tempfile
    day = dt.datetime(2026, 12, 25, 9, 0)
    with tempfile.TemporaryDirectory() as tmp:
        state = os.path.join(tmp, "local-drain.json")

        def runner():
            x = pirunner.Runner.__new__(pirunner.Runner)
            x.guard, x.drain_state = None, state
            return x
        r = runner()
        got = [r.local_drain({"minutes": 110}, now=day)[0] is not None for _ in range(3)]
        check("repeated opens stop at the day's cap", got, [True, True, False])
        check("an agent restart does not hand the minutes back",
              runner().local_drain({"minutes": 110}, now=day)[0], None)
        c = runner().local_drain({"minutes": 20}, now=day)[0]
        runner().local_drain_refund(c)
        check("an open that was not carried out gives its minutes back",
              runner().local_drain({"minutes": 20}, now=day)[0] is not None, True)
        check("a close is never capped",
              r.local_drain({"minutes": 0}, now=day)[0] is not None, True)
        check("and the next day starts again",
              r.local_drain({"minutes": 110}, now=day + dt.timedelta(days=1))[0] is not None, True)
        with open(state, "w") as f:
            f.write("{not json")
        check("a count it cannot read refuses the open",
              runner().local_drain({"minutes": 1}, now=day)[0], None)


def _dp_cap():
    from .structure import _break_live_code
    return lambda: _break_live_code(
        "poolhound/pirunner.py", "poolhound.pirunner",
        "                if used + cmd[\"value\"] > cap:",
        "                if False:")

def _dp_view():
    from .structure import _break_live_code
    return lambda: _break_live_code(
        "poolhound/agent.py", "poolhound.agent",
        '    until = havalve.open_until()', '    until = None')

def _brk(path, mod, needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code(path, mod, needle, replacement)


def _pr(needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code("poolhound/pirunner.py", "poolhound.pirunner",
                                    needle, replacement)


def _dp(needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code("poolhound/drainpump.py", "poolhound.drainpump",
                                    needle, replacement)

def _ac(needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code("poolhound/access.py", "poolhound.access",
                                    needle, replacement)


def _register():
    from .structure import PROVES
    PROVES.extend([
        (t_poolhound_local_shows_and_opens_the_drain,
         _dp_cap(),
         "poolhound local able to drain the pool all day, run after run"),
        (t_poolhound_local_shows_and_opens_the_drain,
         _dp_view(),
         "poolhound local's card blind to a drain under way"),
        (t_a_drain_runs_a_stopped_pump_and_puts_it_back,
         _dp("    elif not pump_on():", "    elif False:"),
         "a drain opened with the pump off, moving no water"),
        (t_a_drain_runs_a_stopped_pump_and_puts_it_back,
         _dp("        if seen != now_n:", "        if False:"),
         "a pump somebody switched since stopped by the drain's end"),
        (t_a_pump_stopped_mid_drain_is_started_again_or_the_drain_closed,
         _dp('            _ACTIVE["restarted"] = True', '            pass'),
         "a person at the wall stopping the pump fought for as long as the drain runs"),
        (t_a_pump_stopped_mid_drain_is_started_again_or_the_drain_closed,
         _dp('        if _SWITCHES["n"] != a["switches"]:', '        if False:'),
         "a pump poolhound switched off on purpose started again by the drain"),
        (t_a_pump_stopped_mid_drain_is_started_again_or_the_drain_closed,
         _dp("    result = valve(cmd, after_shut)", "    result = valve(cmd, None)"),
         "a drain that found the pump running never stopping the pump it restarted"),
        (t_a_drain_survives_an_agent_restart,
         _dp('                   switches=_SWITCHES["n"], restarted=False)\n    _persist()',
             '                   switches=_SWITCHES["n"], restarted=False)'),
         "an open drain kept only in memory, forgotten by every deploy"),
        (t_a_drain_survives_an_agent_restart,
         _dp("        later(left, end)", "        pass"),
         "a restored drain whose end nobody re-armed, leaving its pump on"),
        (t_a_drain_survives_an_agent_restart,
         _dp('                           restarted=bool(saved.get("restarted")))',
             '                           restarted=False)'),
         "a restart handing the drain a second restart of a pump stopped at the wall"),
        (t_a_drain_survives_an_agent_restart,
         _dp("        if owner and -left > RESTORE_LATE_S:", "        if False:"),
         "a pump stopped on restore long after the drain ended, when it is not the drain's"),
        (t_a_drain_survives_an_agent_restart,
         _dp("        if until is not None and until > now + C.DRAIN_MAX_MIN * 60 + 60:",
             "        if False:"),
         "a drain end from a clock that went backwards believed"),
        (t_a_drain_survives_an_agent_restart,
         lambda: __import__("poolhound.checks.structure", fromlist=["x"])._break_live_code(
             "poolhound/agent.py", "poolhound.agent",
             "            havalve.restored(until)", "            pass"),
         "poolhound local's card blind to a drain restored after a restart"),
        (t_the_watcher_hands_a_stopped_pump_to_the_drain,
         lambda: __import__("poolhound.checks.structure", fromlist=["x"])._break_live_code(
             "poolhound/agent.py", "poolhound.agent",
             '        if ("pump", "0") not in pairs or not drainpump.active().get("drain"):',
             '        if True:'),
         "the panel stopping the pump mid-drain never reaching the drain"),
        (t_a_drain_command_is_whole_minutes_and_bounded,
         _cm("        if m != int(m) or not 0 <= m <= DRAIN_MAX_MIN:", "        if False:"),
         "a drain longer than its cap, or a fraction of a minute, accepted"),
        (t_each_drain_step_is_timed_in_the_journal,
         _hv('        state = self._timed("valve reports on", self._wait, self.valve, lambda s: s == "on")',
             '        state = self._wait(self.valve, lambda s: s == "on")'),
         "the valve's own answer to an open left out of the step timings"),
        (t_the_valve_closing_itself_is_reported_when_its_timer_ends,
         _hv("        later(m * 60 - CLOSE_WATCH_EARLY_S, at_end)", "        pass"),
         "the valve's own close left to the next five-minute read"),
        (t_the_valve_closing_itself_is_reported_when_its_timer_ends,
         _hv("    hameters.wake(at_once=shut)", "    hameters.wake()"),
         "a close already seen in Home Assistant read only after the usual wait"),
        (t_the_drain_is_opened_only_after_its_timer_reads_back,
         _hv("        if not took(got):", "        if False:"),
         "the drain opened with its own timer unconfirmed"),
        (t_the_drain_is_opened_only_after_its_timer_reads_back,
         _hv("TIMER_SLACK_S = 1", "TIMER_SLACK_S = 0"),
         "the valve's own one-second rounding read as a timer that did not take"),
        (t_the_drain_is_opened_only_after_its_timer_reads_back,
         _hv("TIMER_SLACK_S = 1", "TIMER_SLACK_S = 600"),
         "a timer minutes short of the run taken as set"),
        (t_the_drain_is_opened_only_after_its_timer_reads_back,
         _hv('        if state != "on":', "        if False:"),
         "a 200 from Home Assistant taken as the valve opening"),
        (t_the_drain_client_can_call_three_things_and_no_others,
         _hv("        if allowed.get((domain, service)) != entity:",
             "        if (domain, service) not in allowed:"),
         "a valve service called on another entity"),
        (t_only_an_admin_may_open_the_drain,
         _ac('ACTION_NEEDS = {"drain": "admin"}', 'ACTION_NEEDS = {}'),
         "an operator able to drain the pool"),
        (t_opening_the_drain_is_opt_in,
         _hv('    timer = (env.get(ENV_TIMER) or "").strip()',
             '    timer = (env.get(ENV_TIMER) or "number.drain_valve_watering_duration").strip()'),
         "a Pi that only watches the valve made able to open it"),
        (t_the_drain_rate_is_measured_from_the_drains,
         _w("            if opened <= t and (until is None or t < until) and g != held]", "            if opened <= t and (until is None or t < until)]"),
         "the last run's held figure counted as this run's water"),
        (t_the_drain_opening_and_shutting_is_emailed,
         _w("                if t <= through:\n                    continue",
            "                if False:\n                    continue"),
         "a drain edge already told mailed again"),
        (t_the_drain_opening_and_shutting_is_emailed,
         _w("                    if not ok:\n                        break",
            "                    if False:\n                        break"),
         "a drain email the relay refused marked as told"),
        (t_the_drain_opening_and_shutting_is_emailed,
         _w("                if edges:\n                    save(edges[-1][0])\n                return 0",
            "                through = dt.datetime(2000, 1, 1)"),
         "the whole drain history mailed on a first look"),
        (t_the_drain_opening_and_shutting_is_emailed,
         _w("                if now - t <= TELL_WITHIN:", "                if True:"),
         "a day of missed drains mailed when the server comes back"),
        (t_the_drain_opening_and_shutting_is_emailed,
         _wa("    if told_data is not None or not injected:", "    if False:"),
         "the watchdog never catching up a drain email the push could not send"),
        (t_the_panels_program_window_is_read,
         _brk("poolhound/programs.py", "poolhound.programs",
              "            hit = on <= t < off and now.weekday() in days",
              "            hit = on <= t <= off and now.weekday() in days"),
         "a program counted as running at the minute it ends"),
        (t_the_panels_program_window_is_read,
         _brk("poolhound/programs.py", "poolhound.programs",
              '        days = _DAYS.get(p["days"].upper())',
              '        days = _DAYS.get(p["days"].upper(), range(7))'),
         "days the panel has not been seen to write guessed as every day"),
        (t_a_drain_leaves_on_a_pump_the_panels_program_wants,
         _dp("        runs, until = _program_runs(log)\n        if runs:",
             "        runs, until = _program_runs(log)\n        if False:"),
         "a drain's end stopping the pump in the middle of the filter program"),
        (t_a_drain_waits_for_a_resting_pump,
         _pr("        w = 0.0 if _rested is not None else self._rest(cmd)", "        w = 0.0"),
         "a drain pressed while the pump rests refused, as on 2026-12-31"),
        (t_a_drain_waits_for_a_resting_pump,
         _pr("        ep = self.epoch if epoch is None else epoch", "        ep = None"),
         "a drain waiting for the pump opened after everything was switched off"),
        (t_a_drain_waits_for_a_resting_pump,
         _pr("                if opening and gen is not None and self.drain_gen != gen:",
             "                if False:"),
         "a drain closed while its open waited for the pump, opened anyway"),
        (t_a_drain_waits_for_a_resting_pump,
         _pr("        gen = _rested\n", "        gen = None\n"),
         "an open that did not wait left out of the drain's generation"),
        (t_a_drain_waits_for_a_resting_pump,
         _pr("                if self.after_deferred:", "                if False:"),
         "the server left believing a waited drain's first word, \"waiting\""),
        (t_a_drain_waits_for_a_resting_pump,
         _brk("poolhound/agent.py", "poolhound.agent",
              "                closing = not cmd.get(\"value\")",
              "                closing = False"),
         "poolhound local's Close turned away while an open waits for the pump"),
        (t_a_drain_waits_for_a_resting_pump,
         _brk("poolhound/agent.py", "poolhound.agent",
              '    if not result.get("ok"):\n        return "failed", (',
              '    if not result.get("ok"):\n        return "failed", str(result.get("error")) or ('),
         "Home Assistant's or AqualinkD's own text served to the house network"),
        (t_a_drain_that_barely_moves_water_is_said,
         _w("    if rate >= SLOW_FRACTION * gpm:", "    if True:"),
         "a drain moving almost no water passed by every alarm"),
        (t_a_drain_that_barely_moves_water_is_said,
         _w("        if t_n - t >= span:", "        if True:"),
         "a slow drain judged on its first few minutes of figures"),
        (t_a_drain_that_barely_moves_water_is_said,
         _w("        return v\n    return drain_rate(rows)[0]",
            "        pass\n    return drain_rate(rows)[0]"),
         "a clogged drain's own median taken as its usual rate"),
        (t_a_drain_that_barely_moves_water_is_said,
         _wa("                           gpm=water.usual_gpm(meter_rows, cfg))",
             "                           gpm=None)"),
         "the watchdog never asking whether the drain is slow"),
        (t_the_meters_own_quirks_are_not_water,
         _w("            if opened <= t and (until is None or t < until) and g != held]",
            "            if opened <= t and (until is None or t < until)]"),
         "the last drain's held figure, sent mid-run, taken as this run's total"),
        (t_the_meters_own_quirks_are_not_water,
         _w("sum(max(g for _, g in sg) for sg in segs) if segs else None))",
            "max(g for sg in segs for _, g in sg) if segs else None))"),
         "a count the meter restarted mid-drain dropped from the drain's water"),
        (t_the_meters_own_quirks_are_not_water,
         _w("            if nxt is not None and nxt >= out[-1][-1][1]:\n                continue",
            "            if False:\n                continue"),
         "one stray low figure read as the meter starting a new count"),
        (t_the_meters_own_quirks_are_not_water,
         _w("    return out[:1] + [sg for sg in out[1:] if len(sg) >= 2]", "    return out"),
         "a stray figure after the close added to the drain's water"),
        (t_the_meters_own_quirks_are_not_water,
         _w("    run = segs[-1]", "    run = [x for sg in segs for x in sg]"),
         "a drain's rate measured across the meter restarting its count"),
        (t_the_meters_own_quirks_are_not_water,
         _w("([(opened, 0.0)] if len(segs) == 1 else [])", "[(opened, 0.0)]"),
         "a restarted count measured from the valve's opening"),
        (t_a_drain_that_barely_moves_water_is_said,
         _w("        rate = end[0] if end else gal / mins", "        rate = gal / mins"),
         "a drain that clogged as it ran judged by its average"),
        (t_a_drain_that_barely_moves_water_is_said,
         _w("if r[2] is not None and r[1] - r[0] >= span]", "if r[2] is not None]"),
         "a ten-minute test drain ending a slow drain's alert"),
        (t_rain_since_the_last_drain_becomes_minutes,
         _w("        if start <= d < today:", "        if start <= d <= today:"),
         "the day still in progress counted as a day of rain"),
        (t_heavy_rain_is_said_once,
         _wa('    if not sg["heavy"] or seen.get("rain_told") == sg["to"]:',
             '    if not sg["heavy"]:'),
         "the same rain emailed every half hour"),
        (t_a_meter_figure_is_converted_from_the_configured_unit,
         _w('UNITS = {"L": 0.264172052, "gal": 1.0}',
            'UNITS = {"L": 0.264172052, "gal": 1.0, "0.1L": 0.0264172052}'),
         "Home Assistant's label believed as the unit"),
        (t_a_reading_that_cannot_be_true_is_refused,
         _w("    if not math.isfinite(v) or v < 0:", "    if False:"),
         "a non-finite or negative meter figure stored"),
        (t_a_push_stores_each_reading_once_and_one_bad_one_stops_nothing,
         _w("            if key in seen:\n                continue",
            "            if False:\n                continue"),
         "an hourly re-send appended as new readings"),
        (t_a_push_stores_each_reading_once_and_one_bad_one_stops_nothing,
         _w("            if last and t < last - REPLAY:", "            if False:"),
         "a replayed reading stored"),
        (t_a_push_with_no_readings_still_says_the_agent_was_here,
         _w("    if not _HA_WORD.fullmatch(ha):", "    if False:"),
         "arbitrary text from the Pi kept in the status"),
        (t_a_held_counter_is_not_water_flowing,
         _w("            if opened <= t and (until is None or t < until) and g != held]", "            if opened <= t and (until is None or t < until)]"),
         "a held counter re-reported read as a drain in progress"),
        (t_the_valve_opening_is_dated_by_its_first_open_row,
         _w("            since = since or t", "            since = t"),
         "a valve opening dated by its latest open row"),
        (t_the_home_assistant_client_can_only_read,
         _h('        if not ENTITY.fullmatch(entity or ""):', "        if False:"),
         "an entity name bent into another path"),
        (t_the_token_never_reaches_the_log,
         _h('            self.log(f"meters: could not read Home Assistant ({ha})")',
            '            self.log(f"meters: could not read Home Assistant ({ha}) {self.ha.__dict__}")'),
         "the client, token and all, written into the journal"),
        (t_a_meter_read_is_pushed_on_a_change_and_hourly,
         _h("        due = fp != self.last or self.clock() - self.pushed_at >= RESEND_EVERY",
            "        due = fp != self.last"),
         "the hourly push that says the reader is alive, dropped"),
        (t_a_drain_left_open_is_said_at_once_and_again_hourly,
         _w("        elif open_for >= dt.timedelta(hours=ceiling_h(open_h)):",
            "        elif open_for >= dt.timedelta(hours=ceiling_h(open_h) * 8):"),
         "a drain open for hours not said"),
        (t_a_valve_that_outlives_its_run_is_said,
         _w("        if end and now >= end + grace:", "        if False:"),
         "a valve open past the run it was asked for not said"),
        (t_a_valve_that_outlives_its_run_is_said,
         _w("    if since < u <= since + dt.timedelta(minutes=DRAIN_MAX_MIN + OVERRUN_MIN):",
            "    if u:"),
         "an earlier drain's end taken for this one's"),
        (t_the_server_remembers_the_run_the_pi_forgot,
         _w("        until = (status(cfg, data) or {}).get(\"drain_until\")",
            "        until = None"),
         "the run's end forgotten when the Pi forgets it"),
        (t_the_rain_widens_poolhound_locals_day,
         _pr("    return max(LOCAL_DRAIN_DAY_MIN, heard, kept)",
             "    return max(LOCAL_DRAIN_DAY_MIN, heard)"),
         "a drain shrinking the day's rain allowance it was opened under"),
        (t_the_pi_pushes_the_end_of_the_drain_it_opened,
         _h("        if until:\n            body[\"drain_until\"] = until", "        pass"),
         "the Pi's drain end never sent"),
        (t_a_drain_left_open_is_said_at_once_and_again_hourly,
         _wa("        if told and now - told < p[\"remind\"] and not force:",
             "        if told and not force:"),
         "a drain still open never said again"),
        (t_a_drain_is_judged_uncounted_only_after_it_shuts,
         _w("        if gal is None and now - c >= dt.timedelta(minutes=NO_COUNT_AFTER_CLOSE_MIN):",
            "        if gal is None:"),
         "a drain called uncounted the moment it shut"),
        (t_a_drain_is_judged_uncounted_only_after_it_shuts,
         _w("        if gal is None and now - c >= dt.timedelta(minutes=NO_COUNT_AFTER_CLOSE_MIN):",
            "        if now - c >= dt.timedelta(minutes=NO_COUNT_AFTER_CLOSE_MIN):"),
         "a drain the meter counted called uncounted"),
        (t_a_late_total_is_the_run_it_belongs_to,
         _w("_run_figures(rows, o, nxt))",
            "_run_figures(rows, o, c + dt.timedelta(minutes=10)))"),
         "a run's total that arrived late dropped"),
        (t_an_idle_meter_is_not_a_fault_and_a_stopped_reader_is,
         _w("    if agent_ok and got and now - got >= dt.timedelta(hours=READER_STALE_H):",
            "    if agent_ok and got and now - got >= dt.timedelta(0):"),
         "an idle meter called a stopped reader"),
        (t_home_assistant_down_is_said_after_an_hour_not_at_once,
         _wa("        if now - began < p[\"after\"] and not force:", "        if False:"),
         "a Home Assistant restart said as an outage"),
        (t_home_assistant_down_is_said_after_an_hour_not_at_once,
         _wa("        if not rec.get(\"told\"):\n            continue", "        if False:\n            continue"),
         "an end said of a problem nobody was told of"),
        (t_a_low_valve_battery_is_critical_and_a_meters_is_not,
         _w('"severity": "critical" if role == "valve" else "info",',
            '"severity": "info",'),
         "the valve's flat battery said as a notice"),
        (t_the_meters_card_judges_the_reader_not_the_water,
         _c('    if "meter_reader" in found:', '    if False:'),
         "a reader that stopped pushing shown as working"),
        (t_meter_settings_say_what_is_wrong_and_nothing_set_is_fine,
         _h("        why = endpoint_problem(base)", "        why = None"),
         "a Bearer token sent in clear text to the internet"),
    ])


_register()
