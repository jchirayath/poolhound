"""Home's weather and calcium additions, and the postal code that feeds them.

Every answer here is worked out by hand from the fixture: a pool that loses
0.5 ppm of calcium a dry day and 20 ppm per inch of rain, measured by two labs
that disagree by 40 ppm -- so a fit that ever paired across labs is visibly
wrong, not subtly wrong.
"""
import datetime as dt
import os
import tempfile

from .. import calcium as CA, weather as WX
from ..selftest import check


def _when(v):
    return v if isinstance(v, dt.datetime) else (
        dt.datetime.fromisoformat(v) if v else None)


# 0.5 ppm a dry day, 20 ppm an inch: the truth the fit has to recover.
_A, _B = -0.5, -20.0
_START = dt.datetime(2026, 6, 1, 9)
_GAPS = [(14, 0.0), (10, 1.5), (21, 0.4), (7, 0.0), (12, 2.0), (16, 0.8)]


def _pool():
    """Points for two labs, weather by day, and a calcium dose in one interval."""
    weather, pts = {}, []
    t, ch, dosed_at = _START, 400.0, None
    pts.append({"d": t, "v": ch, "src": "Lab A"})
    pts.append({"d": t + dt.timedelta(hours=5), "v": ch + 40, "src": "Lab B"})
    for i, (days, rain) in enumerate(_GAPS):
        for k in range(days):
            day = (t + dt.timedelta(days=k)).date().isoformat()
            # all the interval's rain on its second day; air warmer when wetter
            weather[day] = {"precip_in": rain if k == 1 else 0.0,
                            "air_max_f": 80.0 + i}
        t2 = t + dt.timedelta(days=days)
        ch = ch + _A * days + _B * rain
        if i == 2:                       # 10 ppm of calcium poured in mid-way
            dosed_at = t + dt.timedelta(days=3)
            ch += 10.0
        pts.append({"d": t2, "v": ch, "src": "Lab A"})
        pts.append({"d": t2 + dt.timedelta(hours=5), "v": ch + 40, "src": "Lab B"})
        t = t2
    doses = [{"ts": dosed_at.isoformat(), "chemical": "calcium",
              "amount": "1", "unit": "lb", "pct": "77"}]
    return pts, weather, doses


def _fx(chem, amount, unit, pct, gallons):
    # 1 lb of calcium chloride is 10 ppm in this pool, by construction.
    return {"ch": 10.0 * amount} if chem == "calcium" else None


def t_calcium_and_rain_are_fitted_from_same_lab_intervals():
    print("\n  calcium and rain — same lab only, doses taken out, graded")
    pts, weather, doses = _pool()
    rows = CA.intervals(pts, weather, doses, 20000, _fx, _when)
    check("every interval is within one lab",
          all(r["src"] in ("Lab A", "Lab B") for r in rows)
          and len(rows) == 2 * len(_GAPS), True)
    dosed = [r for r in rows if r["dosed"]]
    check("the logged dose is counted once per lab, as 10 ppm",
          [round(r["dosed"], 1) for r in dosed], [10.0, 10.0])
    check("and taken out of that interval's net change",
          round(dosed[0]["net"], 6), round(_A * 21 + _B * 0.4, 6))
    f = CA.fit(rows)
    check("the rain term is recovered, ppm per inch", round(f["b"], 3), _B)
    check("and the dry-day drift beside it", round(f["a"], 3), _A)
    check("an exact fit is graded measured", f["grade"], "measured")
    check("the sentence says loses, and per inch",
          "loses about 20 ppm" in CA.sentence(f), True)


def t_calcium_says_not_yet_rather_than_a_slope():
    pts, weather, doses = _pool()
    few = [p for p in pts if p["src"] == "Lab A"][:4]
    f = CA.fit(CA.intervals(few, weather, doses, 20000, _fx, _when))
    check("three intervals are not enough to fit", (f["grade"], f["b"]), ("not yet", None))
    check("and the page sentence says not yet", CA.sentence(f).startswith("Not yet"), True)
    # A dose with no pool volume to size it makes that interval unusable,
    # never a free gain of calcium.
    rows = CA.intervals(pts, weather, doses, None, _fx, _when)
    check("an unsized calcium dose leaves its interval out",
          sum(1 for r in rows if not r["use"] and "volume" in r["why"]), 2)
    # Missing weather is missing, not dry.
    holey = {k: v for i, (k, v) in enumerate(sorted(weather.items())) if i % 3}
    rows = CA.intervals(pts, holey, doses, 20000, _fx, _when)
    check("an interval missing a third of its weather is left out",
          all(not r["use"] for r in rows), True)


def t_one_extreme_interval_cannot_make_the_rain_term_measured():
    """The first live fit: nine intervals with no rain effect and one result
    that fell 227 ppm across a wet month. Least squares called it 5.6 standard
    errors; it is one result, and the page must say which."""
    print("\n  calcium and rain — leave each interval out; one result is not a finding")
    t0 = dt.datetime(2026, 6, 1, 9)
    jitter = [3, -4, 2, -1, 5, -3, 1, -2, 4]
    rains = [0.0, 0.3, 0.0, 0.6, 0.1, 0.0, 0.9, 0.2, 0.0]
    rows = []
    for i, (j, rain) in enumerate(zip(jitter, rains)):
        rows.append({"src": "Lab A", "start": t0 + dt.timedelta(days=14 * i),
                     "end": t0 + dt.timedelta(days=14 * i + 12), "days": 12.0,
                     "ch0": 300.0, "ch1": 300.0 + j, "net": float(j), "rain": rain,
                     "dosed": 0.0, "use": True, "why": "", "air_max": 80.0})
    bad = {"src": "Lab A", "start": t0 + dt.timedelta(days=140),
           "end": t0 + dt.timedelta(days=171), "days": 31.0, "ch0": 307.0,
           "ch1": 80.0, "net": -227.0, "rain": 5.49, "dosed": 0.0, "use": True,
           "why": "", "air_max": 64.0}
    rows.append(bad)
    f = CA.fit(rows)
    check("one extreme interval is graded as one interval", f["grade"], "one interval")
    check("and it is the one named", f["pivot"] is bad, True)
    check("the figure without it is given and is not a finding",
          f["without"]["grade"] in ("unclear", "suggestive"), True)
    check("the sentence sends the reader to that result",
          "Rests on one result" in CA.sentence(f) and "307 to 80" in CA.sentence(f), True)
    clean = [r for r in rows if r is not bad]
    for r in clean:
        r.pop("pivotal", None)
    check("nine quiet intervals alone are not measured", CA.fit(clean)["grade"] != "measured", True)


def t_a_logged_drain_is_counted_as_water_replaced():
    """A drain is how rain costs this pool calcium. Inches over the pool's
    average depth is the share replaced; two drains compound; a depth nobody
    traced is not a share of anything; and a drain is never a number on a
    task that is not one."""
    from .. import equipment as E
    print("\n  drains — inches become water replaced, and only for a drain")
    check("6 inches off a 5 ft pool is a tenth of the water",
          round(CA.drained_share([6.0], 5.0), 4), 0.1)
    check("two drains compound rather than add",
          round(CA.drained_share([6.0, 6.0], 5.0), 4), 0.19)
    check("no traced depth is no share", CA.drained_share([6.0], None), None)
    check("a drain must say how far", _raises(lambda: E.drain_inches("drain", "")), True)
    check("and inches on a filter cleaning are refused",
          _raises(lambda: E.drain_inches("filter", "4")), True)
    check("a drain's inches are kept as typed", E.drain_inches("drain", "6"), "6")
    rows = [{"task": "drain", "ts": "2026-11-10T09:00", "inches": "6"},
            {"task": "filter", "ts": "2026-11-11T09:00", "inches": ""},
            {"task": "drain", "ts": "2026-11-20T09:00", "inches": "18"}]
    got = E.drains(rows, _when)
    check("the log yields only the drains, oldest first",
          [i for _, i in got], [6.0, 18.0])
    # 307 -> 80 across the month both drains fell in, on a 5 ft pool
    pts = [{"d": dt.datetime(2026, 10, 24, 9), "v": 307.0, "src": "Lab A"},
           {"d": dt.datetime(2026, 11, 24, 9), "v": 80.0, "src": "Lab A"}]
    weather = {(dt.date(2026, 10, 24) + dt.timedelta(days=i)).isoformat():
               {"precip_in": 0.2, "air_max_f": 64.0} for i in range(31)}
    rows = CA.intervals(pts, weather, [], 20000, _fx, _when, drains=got, depth_ft=5.0)
    r = rows[0]
    check("the interval carries the inches drained", r["drained"], 24.0)
    check("and the calcium they take out at most, 307 x (1 - 0.9 x 0.7)",
          round(r["drain_ppm"], 1), round(-307 * (1 - 0.9 * 0.7), 1))
    note = CA.drain_note(rows, 5.0)
    check("the note says how much of the fall the drains account for",
          "114 ppm" in note and "227 ppm fell" in note and "about 50% of it" in note, True)


def t_the_average_depth_setting_takes_feet_and_nothing_else():
    from .. import server
    sec, key, coerce = server.SETTABLE["average_depth_ft"]
    check("it is stored under [pool]", (sec, key), ("pool", "average_depth_ft"))
    check("four and a half feet is kept", coerce("4.5"), 4.5)
    check("half a foot is refused, not clamped", coerce("0.5"), None)
    check("and blank withdraws it", coerce("") is server.CLEAR, True)


def _raises(fn):
    try:
        fn()
    except ValueError:
        return True
    return False


def t_a_postal_code_only_moves_the_pool_to_the_place_that_holds_it():
    print("\n  postal code — the geocoder's place must hold the code")
    payload = {"results": [
        {"name": "Elsewhere 10001", "country_code": "US", "latitude": 1.0,
         "longitude": 1.0, "postcodes": ["99999"]},
        {"name": "Somewhere", "country_code": "CA", "latitude": 2.0,
         "longitude": 2.0, "postcodes": ["10001"]},
        {"name": "New York", "admin1": "New York", "country_code": "US",
         "latitude": 40.71427, "longitude": -74.00597, "postcodes": ["10001", "10002"]},
    ]}
    check("the first result is not taken on trust",
          WX.pick_place(payload, "10001", "US"), (40.7, -74.0, "New York, New York"))
    check("nothing holds the code, nothing is returned",
          WX.pick_place(payload, "55555", "US"), None)
    check("a malformed code is refused before anything is sent",
          WX.postal_problem("1; drop", "US") is not None, True)
    check("as is a country that is not two letters",
          WX.postal_problem("10001", "USA") is not None, True)


def t_a_postal_code_in_settings_sets_the_weather_location():
    from .. import server
    d = tempfile.mkdtemp()
    path = os.path.join(d, "config.toml")
    with open(path, "w") as f:
        f.write('[pool]\nvolume_gallons = 20000\n')
    calls = []

    def fake(postal, country, timeout=10, opener=None):
        calls.append((postal, country))
        if postal == "00000":
            raise ValueError("no place in US holds the postal code 00000; nothing was changed")
        return 37.4, -122.1, "Mountain View, California"
    real, saved_env = WX.geocode, os.environ.pop("POOLHOUND_DATA", None)
    WX.geocode = fake
    try:
        out, err = server.save_settings({"weather_postal": "94041",
                                         "weather_country": "us"}, {"_source": path})
        cfg = server.tomllib.load(open(path, "rb"))
        check("a new code is looked up and its place stored",
              (err, cfg["weather"]["latitude"], cfg["weather"]["longitude"],
               cfg["weather"]["place"]),
              (None, 37.4, -122.1, "Mountain View, California"))
        check("the country is stored upper-case", cfg["weather"]["country"], "US")
        cfg["_source"] = path
        server.save_settings({"weather_postal": "94041", "weather_country": "US"}, cfg)
        check("an unchanged code is not looked up again", len(calls), 1)
        out, err = server.save_settings({"weather_postal": "00000"}, cfg)
        check("a code that matches nowhere refuses the whole save",
              (out, "nothing was saved" in (err or "")), (None, True))
        check("and leaves the stored place alone",
              server.tomllib.load(open(path, "rb"))["weather"]["place"],
              "Mountain View, California")
    finally:
        WX.geocode = real
        if saved_env is not None:
            os.environ["POOLHOUND_DATA"] = saved_env


def t_temperature_and_rain_charts_draw_no_invented_target():
    from .. import render
    print("\n  weather charts — no band where there is no target; no bar where no figure")
    svg = render.line_chart([("2026-06-01T09:00", 78.0), ("2026-06-02T09:00", 80.0)],
                            None, "{:.0f}", "°F", title="Water")
    check("a chart with no target draws no band", 'class="band"' in svg, False)
    check("and says so to a screen reader", "no target range" in svg, True)
    days = [(dt.date(2026, 6, 1), 0.4), (dt.date(2026, 6, 2), None),
            (dt.date(2026, 6, 3), 0.0), (dt.date(2026, 6, 4), 1.2)]
    rain = render.rain_chart(days)
    check("one bar per day that rained, none for a missing day",
          rain.count('class="rainbar"'), 2)
    check("the description totals what fell", "1.60 inches in all" in rain, True)
