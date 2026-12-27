"""The WaterGuru cassette forecast and the vendor's dosing advice.

Each fixture is the shape the vendor actually sends, cut down to the fields
read: refillables[] with a pad count, measurements[].alerts[].advice with an
addChemical action. Answers are worked out by hand in the case.
"""
import os
import tempfile

from .. import advice as A, cassette as C, collect_wg as W
from ..render import num, when
from ..selftest import check, in_deploy_tz


def _resp(left=186, cap=192, refill="2026-12-09T22:55:33Z", hrs=24, advice=True,
          measured="2026-12-09T22:50:00Z"):
    alert = {"category": "MEASUREMENT", "source": "PH", "condition": "HIGH",
             "text": "pH high",
             "advice": {"action": {
                 "summary": "Add 1.3 cups of 31.45% concentration muriatic acid",
                 "addChemical": {"chemical": "ACID_MURIATIC", "label": "muriatic acid",
                                 "asVolume": {"amount": {"floatVal": 1.3},
                                              "concentrationPct": {"floatVal": 31.45},
                                              "unit": "CUP"}}}}}
    batt = {"type": "BATT", "label": "Battery", "pctLeft": 40,
            "alerts": [{"advice": {"action": {"refillRefillable": {"refillable": "BATT"}}}}]}
    return {"waterBodies": [{
        "pods": [{"pod": {"measAutoHrs": hrs},
                  "refillables": [batt, {"label": "Cassette", "unit": "pad",
                                         "amountLeft": str(left), "maxAmount": str(cap),
                                         "refillTime": refill}]}],
        "measurements": [{"type": "PH", "measureTime": measured, "floatValue": 7.8,
                          "alerts": [alert] if advice else []},
                         {"type": "FREE_CL", "measureTime": measured, "floatValue": 1.6,
                          "alerts": []}]}]}


def t_the_collector_keeps_the_cassette_and_the_advice():
    print("\n  WaterGuru — the cassette count and the vendor's advice are kept")
    r = W.pod_row(_resp(), "F")
    check("the cassette is found by its pads, not the battery beside it",
          (r["cassette_left"], r["cassette_max"], r["auto_hrs"]), ("186", "192", "24"))
    check("a response with no cassette writes no pod row",
          W.pod_row({"waterBodies": [{"pods": [{"refillables": []}]}]}, "F"), None)
    adv = W.advice_rows(_resp(), "F")
    check("one advice row per measurement and analyte, keyed on both",
          [(a["id"], a["chemical"], a["amount"], a["unit"], a["pct"]) for a in adv],
          [("2026-12-09T22:50:00Z|PH", "ACID_MURIATIC", "1.3", "CUP", "31.45")])
    check("a battery 'advice' is not a dose", len(W.advice_rows(_resp(advice=False), "F")), 0)

    d = tempfile.mkdtemp()
    check("first pull writes both", W.record_pod_and_advice(_resp(), "T1", d), (True, 1))
    check("the same pull again writes nothing", W.record_pod_and_advice(_resp(), "T2", d),
          (False, 0))
    check("a pad used is a new cassette row",
          W.record_pod_and_advice(_resp(left=185), "T3", d)[0], True)

    # Backfill reads saved responses by their file stamp and touches only
    # the two new files.
    raw = os.path.join(d, "raw")
    os.makedirs(raw)
    import json
    for name, left in (("wg-20261201-1500.json", 190), ("wg-20261202-1500.json", 189)):
        with open(os.path.join(raw, name), "w") as f:
            json.dump(_resp(left=left, refill="2026-11-30T00:00:00Z"), f)
    d2 = tempfile.mkdtemp()
    files, pods, adv_n = W.backfill(raw, d2)
    check("backfill reads every saved response", (files, pods, adv_n), (2, 2, 1))
    check("and writes nothing else",
          sorted(f for f in os.listdir(d2) if f.endswith(".csv")), ["pod.csv", "wg_advice.csv"])
    check("twice is safe", W.backfill(raw, d2)[1:], (0, 0))


def _row(fetched, left, refill="R1", hrs="24", cap="192"):
    return {"fetched": fetched, "cassette_left": str(left), "cassette_max": cap,
            "cassette_refilled": refill, "auto_hrs": hrs}


def t_the_cassette_forecast_says_what_it_rests_on():
    print("\n  cassette — measured rate when there is one, the schedule until then")
    # Two days in: too little history, so the schedule's 1 a day. 180 pads
    # from 2 Dec 12:00 -> 180 days -> 31 May 2027.
    # The date is the POOL's: 2 Dec 12:00 at -08:00 is already the 3rd at
    # UTC+14, and when() answers in the process's zone, as the page does.
    young = [_row("2026-11-30T12:00:00-08:00", 182), _row("2026-12-02T12:00:00-08:00", 180)]
    with in_deploy_tz():
        fc = C.forecast(young, None, when, num)
    check("young cassette: the schedule's rate", (fc["basis"], fc["per_day"]), ("schedule", 1.0))
    check("and its date", fc["runs_out"].strftime("%Y-%m-%d"), "2027-05-31")
    # Ten days, 25 pads -> 2.5 a day; 100 left -> 40 days after 10 Dec.
    old = [_row("2026-11-30T12:00:00-08:00", 125), _row("2026-12-10T12:00:00-08:00", 100)]
    fc = C.forecast(old, None, when, num)
    check("ten days in: its own measured rate", (fc["basis"], round(fc["per_day"], 2)),
          ("measured", 2.5))
    check("days left from that rate", round(fc["days_left"]), 40)
    # A refill starts the run again: the old cassette's rate is not this one's.
    refilled = old + [_row("2026-12-11T12:00:00-08:00", 192, refill="R2")]
    check("a refill restarts the history",
          C.forecast(refilled, None, when, num)["basis"], "schedule")
    # A count that rises under the same stamp is a new cassette too.
    risen = old + [_row("2026-12-11T12:00:00-08:00", 192)]
    check("so does a count that rises", C.forecast(risen, None, when, num)["span_days"], 0.0)
    check("nothing recorded is no forecast", C.forecast([], None, when, num), None)

    # The action: quiet with months left, a watch inside a month, a do inside ten days.
    check("months left: nothing to do", C.actions(C.forecast(young, None, when, num)), [])
    # 30 pads in 10 days = 3 a day; 50 left = about 17 days: inside a month,
    # outside ten days.
    soon = [_row("2026-11-30T12:00:00-08:00", 80), _row("2026-12-10T12:00:00-08:00", 50)]
    check("inside a month: keep an eye on it",
          [a["pri"] for a in C.actions(C.forecast(soon, None, when, num))], ["watch"])
    late = [_row("2026-11-30T12:00:00-08:00", 60), _row("2026-12-10T12:00:00-08:00", 10)]
    check("inside ten days: do it", [a["pri"] for a in C.actions(C.forecast(late, None, when, num))],
          ["do"])
    said = C.actions(C.forecast(young, None, when, num), "Replace cassette soon")
    check("the pod's own alert makes it a do, in one item, in its words",
          (len(said), said[0]["pri"], "Replace cassette soon" in said[0]["detail"]),
          (1, "do", True))


def t_vendor_advice_is_a_second_opinion_about_the_current_reading():
    print("\n  advice — the vendor's dose, beside ours, only while it is current")
    rows = [{"source": "PH", "measured": "2026-12-09T22:50:00Z", "chemical": "ACID_MURIATIC",
             "amount": "1.3", "unit": "CUP", "pct": "31.45",
             "summary": "Add 1.3 cups of <b>31.45%</b> muriatic acid"}]
    now = {"ph": "2026-12-09T22:50:00Z", "free_cl": "2026-12-09T22:50:00Z"}
    cur = A.current(rows, now, when)
    check("advice about the newest reading is current", list(cur), ["ph"])
    check("advice about a replaced reading is not",
          A.current(rows, {"ph": "2026-12-10T22:50:00Z"}, when), {})
    s = A.sentence(cur["ph"])
    check("the unit is converted through chemicals.py (1.3 cups = 10.4 fl oz)",
          "about 10 fl oz" in s, True)
    check("and the vendor's words are escaped", ("<b>" in s, "&lt;b&gt;" in s), (False, True))
    acts = [{"measure": "ph", "title": "Bring pH down", "pri": "do", "dose": "x"}]
    left = A.attach(acts, cur)
    check("it lands on this page's action for the same measure",
          (bool(acts[0].get("vendor")), left), (True, {}))
    lone = A.unmatched(A.attach([], cur))
    check("advice this page does not prescribe is watched, never queued as a pour",
          [(a["pri"], a["dose"]) for a in lone], [("watch", "")])


def t_a_lab_result_is_kept_under_its_own_time():
    """New pod-tested lab values are recorded; old ones are not restamped.

    MEASURED 2026-12-09: a new cassette tested TA 56, CH 363, CYA 48 and SI
    -0.49 at 22:55Z, while salt, phosphates, copper and iron still dated from
    the 24 Oct mailed sample. Every row was dated by labResultsTime, so the
    new results read as the 24 Oct row and were dropped. And the reader took
    only the newest row, so a row with blanks would then have hidden the salt.
    """
    from .. import render
    print("\n  WaterGuru — a lab result is kept under its own time")
    old, new = "2026-10-24T19:41:23.166Z", "2026-12-09T22:55:33.652Z"

    def m(t, v, at):
        return {"type": t, "measureTime": at, "floatValue": v}
    meas = {x["type"]: x for x in [m("TA", 56, new), m("CH", 363, new), m("CYA", 48, new),
                                   m("SATURATION_INDEX", -0.49, new), m("SALT", 3963, old),
                                   m("PHOSPHATES", 208, old), m("COPPER", 0.2, old),
                                   m("IRON", 0.1, old)]}
    rows = W.lab_rows({"labResultsTime": old}, meas, "F")
    check("one row per measurement time, oldest first",
          [r["measured"] for r in rows], [old, new])
    check("the new row holds only what was measured then",
          {k: v for k, v in (rows[-1] if rows else {}).items()
           if v != "" and k not in ("measured", "fetched")},
          {"ta": 56, "ch": 363, "cya": 48, "saturation_index": -0.49})
    check("salt keeps its own date, never the new one",
          [(r["measured"], r["salt"]) for r in rows if r["salt"] != ""], [(old, 3963)])
    check("a measure with no time of its own falls back to the lab's time",
          [r["measured"] for r in W.lab_rows({"labResultsTime": old},
                                             {"SALT": {"type": "SALT", "floatValue": 1}}, "F")],
          [old])

    on_disk = [{"measured": old, "ta": "91", "ch": "292", "cya": "41", "salt": "3963"},
               {"measured": new, "ta": "56", "ch": "363", "cya": "48", "salt": ""}]
    cur = render.best_lab((on_disk, "WaterGuru lab"))
    check("the reader takes the newest value of EACH measure across rows",
          tuple((cur.get(k) or {}).get("value") for k in ("ta", "cya", "salt"))
          + ((cur.get("salt") or {}).get("measured"),), (56, 48, 3963, old))
    check("one row is still accepted as a source",
          render.best_lab((on_disk[0], "WaterGuru lab"))["ta"]["value"], 91)


def t_a_mailed_result_is_placed_on_the_day_it_was_sampled():
    """A mailed result is dated by when its water was taken, not reported.

    MEASURED 2026-12-23: WaterGuru reported a mailed sample that afternoon
    (labResultsTime 21:11Z) whose water was taken on the 18th. Stored as the
    23rd, it outranked that morning's pod cassette in best_lab(): the page
    showed alkalinity 91 as current while the pod read 64 and the pool, with
    an acid dose since the sample, was about 78.
    """
    import csv as _csv, shutil
    from .. import corrections as CORR, render, server
    print("\n  WaterGuru — a mailed result is placed on the day it was sampled")
    pod, mail = "2026-12-23T19:49:00.264Z", "2026-12-23T21:11:18.282Z"
    cols = ["measured", "fetched", "ta", "ch", "cya", "salt", "phosphates",
            "copper", "iron", "saturation_index"]
    d = tempfile.mkdtemp()
    dd = os.path.join(d, "data"); os.makedirs(dd)
    with open(os.path.join(dd, "lab.csv"), "w", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=cols); w.writeheader()
        w.writerow({"measured": "2026-12-18T19:48:33.000Z", "ta": "77", "ch": "372", "cya": "40"})
        w.writerow({"measured": pod, "ta": "64", "ch": "331", "cya": "45"})
        w.writerow({"measured": mail, "ta": "91", "ch": "306", "cya": "35",
                    "salt": "3829", "copper": "0.1", "iron": "0.1"})
    prev_data, prev_env = render.DATA, os.environ.get("POOLHOUND_DATA")
    # Which side of the 18th's cassette reading the estimate lands on is a
    # local-time answer: the zone is stated, not taken from the host.
    tz = in_deploy_tz(); tz.__enter__()
    try:
        os.environ["POOLHOUND_DATA"] = dd
        render.DATA = dd
        cfg = {}
        rs = render.rows("lab.csv")
        m = [r for r in rs if r.get("result_at")]
        check("only the mailed row is re-dated, never the cassette's",
              [r["measured"] for r in rs if not r.get("result_at")],
              ["2026-12-18T19:48:33.000Z", pod])
        check("with nothing recorded it is placed on an estimate, and says so",
              [(r["measured"], r["sample_dated"], r["result_at"]) for r in m],
              [(CORR.estimate_sampled(mail), "estimated", mail)])
        check("and the rows are read in time order after it moves",
              [r["ta"] for r in rs], ["91", "77", "64"])
        cur = render.best_lab((rs, "WaterGuru lab"))
        check("the pod's newer alkalinity is current, not the mailed one",
              cur["ta"]["value"], 64)
        check("salt still comes from the mailed result",
              cur["salt"]["value"], 3829)

        refused = []
        for args in (("2026-12-25",),          # after the result came back, in any zone
                     ("2026-08-01",),          # months before: a year typo
                     ("18 Dec",)):             # not a date
            try:
                CORR.record("lab", mail, "sampled", value=args[0], by="t", cfg=cfg)
                refused.append(False)
            except ValueError:
                refused.append(True)
        try:
            CORR.record("lab", pod, "sampled", value="2026-12-22", by="t", cfg=cfg)
            refused.append(False)
        except ValueError:
            refused.append(True)
        check("an impossible sample date, or one on a pod reading, is refused",
              refused, [True, True, True, True])

        CORR.record("lab", mail, "sampled", value="2026-12-18", by="t", cfg=cfg)
        rs = render.rows("lab.csv")
        m = [r for r in rs if r.get("result_at")]
        check("a recorded date replaces the estimate",
              [(r["measured"], r["sample_dated"]) for r in m], [("2026-12-18", "logged")])
        check("and /api/rows answers with the same dates",
              sorted(r["measured"] for r in server.rows_slice("lab.csv", cfg)["rows"]),
              sorted(r["measured"] for r in rs))
        CORR.record("lab", mail, "set", field="ta", value="90", by="t", cfg=cfg)
        check("a correction is still keyed on the result's own stamp",
              [r["ta"] for r in render.rows("lab.csv") if r.get("result_at")], ["90"])
    finally:
        tz.__exit__(None, None, None)
        render.DATA = prev_data
        if prev_env is None:
            os.environ.pop("POOLHOUND_DATA", None)
        else:
            os.environ["POOLHOUND_DATA"] = prev_env
        shutil.rmtree(d, ignore_errors=True)


def t_a_posted_sample_dates_the_result_it_becomes():
    """"Posted a sample" on the day it goes out dates the result when it comes.

    The result arrives days later under the day the lab reported it, and the
    owner then had to remember when the water was taken. A posting is recorded
    before there is any result to attach it to, and each mailed result claims
    the earliest posting not yet claimed: samples come back in the order they
    were sent.
    """
    import csv as _csv, datetime as _dt, shutil
    from .. import corrections as CORR, render
    print("\n  WaterGuru — a posted sample dates the result it becomes")
    P, E = CORR.pair_postings, {}
    first, second = "2026-12-06T21:00:00.000Z", "2026-12-23T21:11:18.282Z"
    with in_deploy_tz():
        check("two postings, two results: each claims the one before it, in order",
              P([second, first], E, ["2026-12-18", "2026-12-01"]),
              ({first: "2026-12-01", second: "2026-12-18"}, []))
        check("a posting after a result is not that result's, and is still waiting",
              P([first], E, ["2026-12-18"]), ({}, ["2026-12-18"]))
        check("a date recorded on the result claims the posting of the same day",
              P([second], {second: "2026-12-18"}, ["2026-12-18"]), ({}, []))
        check("a posting months before a result is not paired with it",
              P([second], E, ["2026-09-01"]), ({}, ["2026-09-01"]))
    today = _dt.date(2026, 12, 23)
    check("posted today is accepted, tomorrow and a year back are not",
          [CORR.check_posted_date(v, today)[0] is not None
           for v in ("2026-12-23", "2026-12-24", "2025-12-23", "23/12")],
          [True, False, False, False])

    cols = ["measured", "fetched", "ta", "ch", "cya", "salt", "phosphates",
            "copper", "iron", "saturation_index"]
    d = tempfile.mkdtemp()
    dd = os.path.join(d, "data"); os.makedirs(dd)
    with open(os.path.join(dd, "lab.csv"), "w", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=cols); w.writeheader()
        w.writerow({"measured": second, "ta": "91", "salt": "3829"})
    with open(os.path.join(dd, "corrections.csv"), "w", newline="") as f:
        w = _csv.DictWriter(f, fieldnames=CORR.COLS); w.writeheader()
        for day in ("2026-12-18", "2026-12-22"):
            w.writerow({"at": day + "T09:00:00-0800", "by": "t", "source": "lab",
                        "measured": "", "field": "", "action": "posted",
                        "value": day, "note": ""})
    prev_data, prev_env = render.DATA, os.environ.get("POOLHOUND_DATA")
    tz = in_deploy_tz(); tz.__enter__()
    try:
        os.environ["POOLHOUND_DATA"] = dd
        render.DATA = dd
        got = [(r["measured"], r["sample_dated"]) for r in render.rows("lab.csv")]
        check("the result is placed on the day it was posted, and says so",
              got, [("2026-12-18", "posted")])
        check("and the later posting is still waiting for its own result",
              CORR.waiting({}), ["2026-12-22"])
        refused = False
        try:
            CORR.record("leslies", "", "posted", value="2026-12-23", by="t", cfg={})
        except ValueError:
            refused = True
        check("only a WaterGuru sample can be posted", refused, True)
    finally:
        tz.__exit__(None, None, None)
        render.DATA = prev_data
        if prev_env is None:
            os.environ.pop("POOLHOUND_DATA", None)
        else:
            os.environ["POOLHOUND_DATA"] = prev_env
        shutil.rmtree(d, ignore_errors=True)


def t_a_pod_misread_does_not_move_the_stabiliser():
    """The pod misread CYA two days running (11, then 24, against 35-45 from
    every test before) and each misread set the free-chlorine target: 0.6-1.1,
    then 1.2-2.4, calling a correct 4.4 "over target" on the email, both tabs,
    the chart and Ask AI. Stabiliser is read as the median of one source's
    newest five, so two bad days move nothing, and a real change (a drain)
    shows by the third reading. Sources are never mixed: a newer Leslie's test
    still wins outright."""
    from .. import render as R
    with in_deploy_tz():
        def pod(day, cya):
            return {"measured": f"2026-12-{day:02d}T19:49:00.000Z", "cya": str(cya), "ta": "60"}
        hist = [pod(19, 40), pod(20, 41), pod(21, 39), pod(22, 41), pod(23, 45)]
        bad = hist + [pod(24, 11), pod(25, 24)]
        got = R.current_lab(bad, [])["cya"]
        check("two misread days leave stabiliser where the tests put it",
              got["value"], 39.0)
        check("and the page can still say what the pod read today",
              (got.get("raw"), got.get("of")), (24.0, 5))
        check("it is dated by the newest reading", got["measured"], bad[-1]["measured"])
        check("and the tile says it is a median, and what the pod read",
              "median of its last 5 readings; the newest read 24" in
              R.tile("Cyanuric acid", got, " ppm", (30, 50, 80), fmt="{:.0f}"), True)
        check("alkalinity is still the newest reading, not a median",
              R.current_lab(bad, [])["ta"]["value"], 60.0)
        tg = R.targets(R.current_lab(bad, []), "salt_cell", "")
        check("so the chlorine target is not dragged down by them",
              tg["free_cl"][0] >= 1.8, True)
        drained = hist + [pod(24, 30), pod(25, 31), pod(26, 30)]
        check("a real fall shows by the third reading",
              R.current_lab(drained, [])["cya"]["value"], 31.0)
        les = [{"measured": "2026-12-26", "cya": "33"}]
        g = R.current_lab(bad, les)["cya"]
        check("a newer Leslie's test still wins outright, unmixed",
              (g["source"], g["value"]), ("Leslie's", 33.0))
        check("a steady reading carries no raw figure",
              "raw" in R.current_lab([pod(21, 40), pod(22, 40), pod(23, 40)], [])["cya"], False)
        check("fewer than three readings are read as they are",
              R.current_lab([pod(22, 40), pod(23, 11)], [])["cya"]["value"], 11.0)
