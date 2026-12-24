"""The volume the logged doses measure, and the rules that keep it honest.

The fixture is a pool that holds 20,000 gallons while Settings says 15,000,
read by two labs that disagree (by 8 ppm of alkalinity, 40 of calcium and
200 of salt), with each measure drifting on its own and rain diluting it --
heaviest in the weeks something was dosed, so a fit that does not take rain
out credits the dose with the rain. Every figure is worked out from those
constants; nothing is estimated from a run.
"""
import datetime as dt

from .. import volume_fit as VF
from ..selftest import check

TRUE_GAL, SET_GAL = 20000.0, 15000.0
# ppm per unit per 10,000 gallons: what the fixture's effects() says.
_PER = {"bicarb": ("ta", 7.0), "acid": ("ta", -3.0), "calcium": ("ch", 8.0),
        "salt": ("salt", 12.0), "shock": ("free_cl", 8.76)}
_DRIFT = {"ta": (0.3, -2.0), "ch": (-0.5, -15.0), "salt": (-2.0, -60.0)}
_OFFSET = {"ta": 8.0, "ch": 40.0, "salt": 200.0}
_START = {"ta": 70.0, "ch": 300.0, "salt": 3000.0}
_T0 = dt.datetime(2026, 5, 1, 9)
# (days, rain inches, dose or None): rain falls mostly in dosed weeks.
_WEEKS = [(7, 0.0, ("bicarb", 4)), (7, 0.2, None), (7, 1.5, ("salt", 30)),
          (7, 0.0, None), (7, 1.2, ("calcium", 6)), (7, 0.0, ("acid", 5)),
          (7, 0.3, None), (7, 1.8, ("bicarb", 6)), (7, 0.0, None),
          (7, 1.0, ("salt", 25)), (7, 0.0, ("calcium", 8)), (7, 0.1, None),
          (7, 0.0, None), (7, 0.6, None)]
# A lab's scatter, deterministic: small next to the doses, not zero.
_JITTER = [0.4, -0.3, 0.1, -0.5, 0.2, 0.0, -0.2, 0.3, -0.1, 0.5, -0.4, 0.2,
           0.0, -0.3, 0.1]


def _when(v):
    if isinstance(v, dt.datetime):
        return v
    return dt.datetime.fromisoformat(v) if v else None


def fx(chem, amount, unit, pct, gallons):
    if chem not in _PER:
        return None
    m, c = _PER[chem]
    return {m: c * float(amount) * 10000.0 / gallons}


def _pool(extra_reading=None):
    """(series, weather, doses) for the fixture pool."""
    series = {m: [] for m in VF.FIT_MEASURES}
    weather, doses = {}, []
    level = dict(_START)
    t = _T0
    for m in _DRIFT:
        for src, off in (("Lab A", 0.0), ("Lab B", _OFFSET[m])):
            series[m].append({"d": t + dt.timedelta(hours=5 if off else 0),
                              "v": level[m] + off, "src": src})
    for i, (days, rain, dose) in enumerate(_WEEKS):
        for k in range(days):
            weather[(t + dt.timedelta(days=k)).date().isoformat()] = {
                "precip_in": rain if k == 2 else 0.0}
        if dose:
            chem, amt = dose
            doses.append({"ts": (t + dt.timedelta(days=3)).isoformat(),
                          "chemical": chem, "amount": str(amt), "unit": "lb",
                          "pct": ""})
            m, c = _PER[chem]
            level[m] += c * amt * 10000.0 / TRUE_GAL
        for m, (a, b) in _DRIFT.items():
            level[m] += a * days + b * rain
        t = t + dt.timedelta(days=days)
        for m in _DRIFT:
            j = _JITTER[i % len(_JITTER)] * VF.NOISE[m] * 0.3
            for src, off in (("Lab A", 0.0), ("Lab B", _OFFSET[m])):
                series[m].append({"d": t + dt.timedelta(hours=5 if off else 0),
                                  "v": level[m] + off + (j if off else -j),
                                  "src": src})
    if extra_reading:
        m, point = extra_reading
        series[m].append(point)
    return series, weather, doses


def _fit(series, weather, doses, have_weather=True):
    rows = VF.intervals(series, weather, doses, SET_GAL, fx, _when)
    return rows, VF.fit(rows, SET_GAL, have_weather)


def t_the_doses_measure_a_volume_the_settings_got_wrong():
    print("\n  volume from doses — same instrument only, drift and rain taken out")
    rows, f = _fit(*_pool())
    got = f["gallons"] or 0.0
    check("the fit finds the 20,000 gallons the doses landed in, within 3%",
          abs(got - TRUE_GAL) / TRUE_GAL < 0.03, True)
    check("and calls it measured", f["grade"], "measured")
    check("the interval holds the truth",
          bool(f["lo"] and f["hi"] and f["lo"] <= TRUE_GAL <= f["hi"]), True)
    check("no interval crosses from one lab to the other",
          all(r["src"] in ("Lab A", "Lab B") for r in rows if not r.get("reading")),
          True)
    check("and the sentence says how far Settings is off",
          "33% more than the 15,000 in Settings" in VF.sentence(f, SET_GAL), True)


def t_a_reading_taken_while_a_dose_mixes_is_set_aside():
    print("\n  volume from doses — a reading inside the settle window is not the pool")
    series, weather, doses = _pool()
    t = _when(doses[0]["ts"]) + dt.timedelta(hours=2)
    # Two hours after 4 lb of bicarbonate, the skimmer reads the plume: +40.
    plume = ("ta", {"d": t, "v": 110.0, "src": "Lab A"})
    rows, f = _fit(*_pool(extra_reading=plume))
    aside = [r for r in rows if r.get("reading")]
    check("the plume reading is set aside, and says why",
          [(r["measure"], "still mixing" in r["why"]) for r in aside], [("ta", True)])
    check("and the volume is unmoved by it",
          abs((f["gallons"] or 0) - TRUE_GAL) / TRUE_GAL < 0.03, True)


def t_a_result_with_only_a_date_cannot_be_ordered_against_a_dose():
    print("\n  volume from doses — a dated result on a dose's day is set aside")
    series, weather, doses = _pool()
    day = _when(doses[0]["ts"]).date().isoformat()
    point = ("ta", {"d": day, "v": 140.0, "src": "Lab A", "dated": True})
    rows, f = _fit(*_pool(extra_reading=point))
    aside = [r for r in rows if r.get("reading")]
    check("the same-day result is set aside as unorderable",
          [r["why"] for r in aside],
          ["a dose the same day, and this result has no time"])


def t_two_doses_are_not_an_answer():
    print("\n  volume from doses — too few dosed intervals says not yet")
    series, weather, doses = _pool()
    rows, f = _fit(series, weather, doses[:2])
    check("two doses grade as not yet", f["grade"], "not yet")
    check("and the sentence says so", VF.sentence(f, SET_GAL).startswith("Not yet"), True)


def t_one_wild_result_cannot_set_the_volume():
    print("\n  volume from doses — leave each dose out; one result is not a finding")
    series, weather, doses = _pool()
    # This pool's own shape: one lab, four doses, and one result that is
    # plausible on its face -- 12 ppm high after the first bicarbonate, which
    # is a lab's bad day and not an absurdity a noise estimate would catch.
    # (A reading 60 high IS caught that way: the lab's own scatter swells and
    # the interval stops counting as a dose. That is the noise rule working.)
    series = {m: [p for p in v if p["src"] == "Lab A"] for m, v in series.items()}
    doses = doses[:4]
    after = _T0 + dt.timedelta(days=7)
    for p in series["ta"]:
        if p["d"] == after:
            p["v"] += 12.0
    rows, f = _fit(series, weather, doses)
    check("the answer is graded as resting on one interval", f["grade"], "one interval")
    check("and names the alkalinity interval it rests on",
          (f["pivot"] or {}).get("measure"), "ta")
    check("and gives the answer without it, for the reader to weigh",
          bool((f["without"] or {}).get("gallons")), True)


def t_chlorine_gives_a_ceiling_not_an_estimate():
    print("\n  volume from doses — free chlorine bounds the volume from above")
    t0 = dt.datetime(2026, 12, 10, 12)
    pod = [(t0 - dt.timedelta(days=k), 2.0 + 0.1 * k) for k in range(6, 0, -1)]
    pod += [(t0, 2.0), (t0 + dt.timedelta(days=1), 5.4)]
    dose = [{"ts": (t0 + dt.timedelta(hours=1)).isoformat(), "chemical": "shock",
             "amount": "1", "unit": "lb", "pct": "73"}]
    b = VF.chlorine_bounds(pod, dose, SET_GAL, fx, _when)
    # The days before fell 0.1 a day, so the rise is 3.4 + 0.1 = 3.5 ppm against
    # 8.76 x 10,000 / 15,000 = 5.84 predicted: at most 15,000 x 5.84 / 3.5.
    check("the rise is net of the trend the days before had",
          round(b[0]["rise"], 2), 3.5)
    check("and the ceiling is the volume that rise allows",
          round(b[0]["bound"]), round(SET_GAL * 5.84 / 3.5))
