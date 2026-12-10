"""The saturation index: which readings it is built from, how old they may be,
and what it says.

Pure: callers pass the readings in. render.current_saturation() is the one
caller that reads the files.
"""
import datetime as dt
from .values import CLOCK_SKEW, ago, newest, num, tested, when


# ------------------------------------------------------------- saturation index
# How far back "the coldest the water has been" looks. A month, because the
# question is "what does the water do when it is cold", and a pool that was
# cold in March has had six months of evaporation and top-ups since -- the
# calcium and alkalinity the index is computed from are TODAY'S, so the
# temperature it is paired with should be recent enough to be the same water.
LSI_WINDOW_DAYS = 30


def _water_temps(samples, col):
    """(when, degF) for every sample in which `col` is the WATER'S temperature.

    THROUGH drop_stale_flow_readings(), on a copy. The panel's temperature probe
    sits in the plumbing, and with the pump off it reads the pipe in the
    equipment pad: in the sun at noon, in the night air at 4 a.m. Both
    collectors already blank it at write time; rows from before that rule are
    still on disk and history is not rewritten, so the reader applies the same
    rule rather than trusting that every row on disk was written after it.
    Computing a winter index from a 4 a.m. pipe would call the pool aggressive
    on the strength of a reading that was never the pool's.
    """
    from . import commands as _c
    out = []
    for s in samples:
        # flow_reading() is drop_stale_flow_readings() asked about one cell, so
        # the shared row is neither copied nor changed.
        t = num(_c.flow_reading(s, col))
        if t is None:
            continue
        d = when(s.get("ts"))
        if d is not None:
            out.append((d, t))
    return out


def _sat_entry(e):
    """A reconciled reading as the saturation index reports it: value, source, age."""
    if not e or e.get("value") is None:
        return None
    return {"value": e["value"], "source": e.get("source") or "",
            "measured": e.get("measured") or "", "age": ago(e.get("measured"))}


# What each input is called in a sentence, and which ones the index cannot be
# computed without. CYA and TDS are not here: their absence is handled, and
# SAID, rather than refused.
SAT_REQUIRED = (("ph", "a pH reading"), ("ch", "a calcium reading"),
                ("ta", "an alkalinity reading"))


SAT_NAMES = {"ph": "pH", "ch": "calcium", "ta": "alkalinity", "cya": "CYA",
             "tds": "TDS"}


def saturation(LAB, DAILY, samples, reported=(), shares=None, now=None):
    """This pool's saturation index -- now, in the spa, and at its coldest.

    PURE: every input is handed in, so the cases in bin/selftest can state a
    pool and know the answer. current_saturation() is the loader that hands it
    THIS pool, and is what every consumer calls; Home, Pool chemistry and the
    assistant must not be able to disagree about whether the water is eating
    the plaster.

    The arithmetic is chemicals.saturation_index(). What lives here is which
    reading each term rests on:

      * pH from the daily reconciliation, calcium/alkalinity/CYA/TDS from the
        labs -- the same best_lab() the tiles read, so the index is computed
        from the numbers printed beside it.
      * Temperature from the panel, only where the pump was moving water past
        the probe (_water_temps). "now" is the newest such reading, with its
        age; if the pump is off at this moment that is said, because the
        index then describes the water as it was when it last ran.
      * The spa at its SETPOINT where the panel reports one -- the temperature
        the heater is driving it to, which is the one that scales the heater
        exchanger -- and at its last measured temperature otherwise.
      * The coldest flowing reading in the last LSI_WINDOW_DAYS, because cold
        water is when a pool goes aggressive and a pool checked only in the
        afternoon never sees it.

    THE OLDEST INPUT BOUNDS THE ANSWER. A calcium reading from June and a pH
    from this morning make an index no fresher than June, so the report names
    the oldest reading it rests on rather than the newest.

    When pH, calcium or alkalinity is missing there is no index, and `missing`
    says which -- there is no typical calcium that would make an answer about
    this water. TDS missing is filled with a stated default (raised to the
    measured salt on a salt pool, since salt IS dissolved solids); CYA missing
    is said, because it reads the index HIGH.

    `reported` is ((row, name), ...) for the labs' OWN indices, carried beside
    the computed one and never averaged with it. A lab computes its index at a
    temperature it does not report to us; the two differing is information
    about temperature as much as about either instrument.
    """
    from . import chemicals as CH
    now = now or dt.datetime.now()
    LAB, DAILY = LAB or {}, DAILY or {}
    ins = {"ph": _sat_entry(DAILY.get("ph")),
           "ch": _sat_entry(LAB.get("ch")), "ta": _sat_entry(LAB.get("ta")),
           "cya": _sat_entry(LAB.get("cya")), "tds": _sat_entry(LAB.get("tds")),
           "salt": _sat_entry(LAB.get("salt"))}
    missing = [w for k, w in SAT_REQUIRED if ins[k] is None]

    # TDS: measured, or a stated floor.
    if ins["tds"]:
        tds, tds_note = ins["tds"]["value"], ""
    elif ins["salt"] and ins["salt"]["value"] > CH.TDS_ASSUMED:
        tds = ins["salt"]["value"]
        tds_note = (f"No lab has reported TDS, so it is taken as the measured salt, "
                    f"{tds:.0f} ppm — a floor, since salt is only part of what is "
                    f"dissolved. More would lower the index slightly.")
    else:
        tds = CH.TDS_ASSUMED
        tds_note = (f"No lab has reported TDS, so {tds:.0f} ppm is assumed. It is "
                    f"the gentlest term: 4000 ppm would lower the index by about 0.06.")
    cya_note = ("" if ins["cya"] else
                "No CYA reading is on file, so all of the alkalinity is counted as "
                "carbonate. Stabiliser would make the true index LOWER than this.")

    def at(temp_f):
        if missing or temp_f is None:
            return None
        return CH.saturation_index(ins["ph"]["value"], temp_f, ins["ch"]["value"],
                                   ins["ta"]["value"],
                                   ins["cya"]["value"] if ins["cya"] else None, tds)

    horizon = now + CLOCK_SKEW
    # max() and a filtered min() rather than a sort of the whole history: the
    # newest reading and the coldest of the last month are all this reads, and
    # sorting five years of samples to take the last element was most of the
    # index's cost. Ties resolve exactly as the sort's last element did.
    temps = [p for p in _water_temps(samples, "pool_temp") if p[0] <= horizon]
    last_sample = newest([s for s in samples
                          if when(s.get("ts")) and when(s.get("ts")) <= horizon], "ts")
    pump_off = str((last_sample or {}).get("pump", "")).strip() == "0"

    cur = None
    if temps:
        d, t = max(temps)
        cur = {"temp_f": t, "at": d.isoformat(timespec="minutes"),
               "age": ago(d.isoformat()), "pump_off_now": pump_off, "result": at(t)}

    cold = None
    since = now - dt.timedelta(days=LSI_WINDOW_DAYS)
    window = [p for p in temps if p[0] >= since]
    if window:
        d, t = min(window, key=lambda p: (p[1], p[0]))
        cold = {"temp_f": t, "at": d.isoformat(timespec="minutes"),
                "age": ago(d.isoformat()), "days": LSI_WINDOW_DAYS, "result": at(t)}

    spa = None
    if shares is not False:
        sets = [(when(s.get("ts")), num(s.get("spa_set"))) for s in samples]
        sets = [(d, v) for d, v in sets if d and v is not None and d <= horizon]
        if sets:
            d, t = max(sets)
            spa = {"temp_f": t, "kind": "setpoint"}
        elif meas := [p for p in _water_temps(samples, "spa_temp") if p[0] <= horizon]:
            d, t = max(meas)
            spa = {"temp_f": t, "kind": "measured"}
        if spa:
            spa.update({"at": d.isoformat(timespec="minutes"), "age": ago(d.isoformat()),
                        "shares": shares, "result": at(spa["temp_f"])})

    labs = []
    for row, name in reported:
        v = num((row or {}).get("saturation_index"))
        if v is not None:
            labs.append({"source": name, "value": v,
                         "measured": row.get("measured") or "",
                         "age": ago(row.get("measured"))})

    used = [(k, ins[k]) for k in ("ph", "ch", "ta", "cya", "tds") if ins[k]]
    oldest = None
    if used and not missing:
        # An unparseable date is the OLDEST, not the newest: a reading nobody
        # can date cannot vouch for anything.
        k, e = min(used, key=lambda p: when(p[1]["measured"]) or dt.datetime.min)
        oldest = dict(e, name=SAT_NAMES[k])

    return {"missing": missing, "inputs": ins, "tds": tds,
            "tds_measured": bool(ins["tds"]), "tds_note": tds_note,
            "cya_note": cya_note, "oldest": oldest,
            "now": cur, "spa": spa, "coldest": cold, "reported": labs}


def saturation_sources(sat):
    """Which reading each term rests on, as one line: the action cards' `src`."""
    if not sat:
        return ""
    bits = []
    for k in ("ph", "ch", "ta", "cya", "tds"):
        e = sat["inputs"].get(k)
        if e:
            bits.append(f"{SAT_NAMES[k]} {e['source']} "
                        f"{tested(e.get('measured')) or e['age']}".strip())
    if sat.get("now"):
        bits.append(f"water {sat['now']['temp_f']:.0f}°F, panel {sat['now']['age']}".strip())
    return " · ".join(bits)
