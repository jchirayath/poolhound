"""Does rain take calcium out of this pool, and how much per inch?

THE QUESTION AN OWNER ACTUALLY ASKS: "when it rains I lose more calcium --
true, and by how much?" Calcium hardness moves for few reasons: a dose puts it
in, and water leaving takes it out -- splash, backwash, and rain that lifts the
level until the pool overflows or is drained back down. Evaporation does the
opposite: water leaves and the calcium stays. So between two lab results the
change that a DOSE does not explain is what the water did, and rain is the part
of that this product can measure, because weather.csv records it day by day.

THE MODEL, and why it is this small. For each pair of consecutive results FROM
THE SAME LAB:

    net change  =  measured change  -  calcium dosed in between
    net change  ~  a * days  +  b * inches of rain

`a` is the drift a dry day brings (splash, backwash, top-up water, the
evaporation that concentrates), `b` the extra a single inch of rain does on top.
Least squares, no intercept: zero days and no rain is zero change. Two terms
because this pool has about one lab result a fortnight and a third coefficient
would be fitted out of noise. Air temperature is reported beside each interval
and compared with what the model leaves unexplained, not fitted as a third
term, for the same reason.

SAME LAB ONLY. WaterGuru and Leslie's read this pool's calcium differently, and
a step from one lab's figure to the other's is as likely to be the two labs as
the pool -- CLAUDE.md's "two labs disagreeing is data, not error". A pair that
crosses labs is never an interval.

GRADED, NEVER STATED BARE. The answer says how many intervals it rests on and
whether the rain term is distinguishable from noise. With few results the
honest answer is "not yet", and the page says so rather than printing a slope.

Pure: no file is read here. render.py hands in what its loaders produced, so
this module and the rest of the page cannot disagree about a reading.
"""

import math

MIN_DAYS = 3          # shorter than this, a lab's own scatter is the whole change
MAX_DAYS = 60         # longer than this, too much happened to call it one interval
MIN_COVERED = 0.8     # share of an interval's days that must have a rain figure
MIN_INTERVALS = 4     # below this there is nothing to fit, only to list
WET_INCHES = 0.05     # a day with less than this is not a rainy day


def _ppm_dosed(doses, start, end, gallons, effects, when):
    """Calcium added between two results, in ppm, through chemicals.effects().

    The dose arithmetic lives in chemicals.py and nowhere else; this only sums
    what effects() says each logged dose did to `ch`. A dose effects() cannot
    convert is counted as UNKNOWN, and makes the interval unusable rather than
    silently zero -- an unmeasured dose read as no dose is exactly a pool that
    "gained calcium in the rain".
    """
    total, unknown = 0.0, False
    for r in doses:
        t = when(r.get("ts"))
        if not t or not (start < t <= end):
            continue
        try:
            fx = effects(r.get("chemical"), float(r.get("amount")), r.get("unit"),
                         r.get("pct"), gallons)
        except (TypeError, ValueError, KeyError):
            fx = None
        if fx is None:
            if (r.get("chemical") or "") == "calcium":
                unknown = True
            continue
        total += float(fx.get("ch", 0.0) or 0.0)
    return total, unknown


def drained_share(inches, depth_ft):
    """Share of the water replaced by draining `inches` and refilling.

    The level comes down `inches` from an average depth of `depth_ft`; each
    drain in turn replaces that share of what is there, so two drains compound
    rather than add. None when the depth is unknown -- inches of a pool of no
    known depth are not a share of anything.
    """
    if not depth_ft or depth_ft <= 0:
        return None
    keep = 1.0
    for i in inches:
        keep *= max(0.0, 1.0 - min(i / 12.0 / depth_ft, 1.0))
    return 1.0 - keep


def intervals(points, weather, doses, gallons, effects, when, drains=(),
              depth_ft=None):
    """One dict per consecutive same-lab pair, usable or not, oldest first.

    `points`  [{"d": measured, "v": ppm, "src": lab}] -- render.lab_history()["ch"]
    `weather` {"YYYY-MM-DD": {"precip_in": .., "air_max_f": ..}} -- weather_by_day()
    `doses`   chemicals.csv rows; `effects` is chemicals.effects
    `drains`  [(datetime, inches)] -- equipment.drains(); `depth_ft` the pool's
              average depth, from its traced shape, or None
    Each dict carries `use` (bool) and `why` (the reason it is left out), and
    `drained` (inches) with `drain_ppm`: the calcium those drains would have
    taken out if the refill held none -- an upper bound, because fill water
    usually holds some. None when there is no depth to make inches a share.
    """
    import datetime as dt
    by_src = {}
    for p in points:
        t = when(p.get("d"))
        if t is None or p.get("v") is None:
            continue
        by_src.setdefault(p.get("src") or "", []).append((t, float(p["v"])))
    out = []
    for src, pts in by_src.items():
        pts.sort()
        for (t0, v0), (t1, v1) in zip(pts, pts[1:]):
            days = (t1 - t0).total_seconds() / 86400.0
            row = {"src": src, "start": t0, "end": t1, "days": days,
                   "ch0": v0, "ch1": v1, "use": True, "why": ""}
            dosed, unknown = (_ppm_dosed(doses, t0, t1, gallons, effects, when)
                              if gallons else (0.0, False))
            row["dosed"] = dosed
            row["net"] = v1 - v0 - dosed
            took = [i for t, i in drains if t0 < t <= t1]
            row["drained"] = sum(took)
            share = drained_share(took, depth_ft) if took else 0.0
            row["drain_ppm"] = None if share is None else -v0 * share
            # The days between, by the pool's calendar: from the first result's
            # day up to but not including the second's.
            span = [t0.date() + dt.timedelta(days=i)
                    for i in range(max((t1.date() - t0.date()).days, 0))]
            rain = [weather.get(d.isoformat(), {}).get("precip_in") for d in span]
            heat = [weather.get(d.isoformat(), {}).get("air_max_f") for d in span]
            seen = [r for r in rain if r is not None]
            row["rain"] = sum(seen)
            row["wet_days"] = sum(1 for r in seen if r >= WET_INCHES)
            row["covered"] = len(seen) / len(span) if span else 0.0
            hs = [h for h in heat if h is not None]
            row["air_max"] = sum(hs) / len(hs) if hs else None
            if days < MIN_DAYS:
                row["use"], row["why"] = False, f"under {MIN_DAYS} days apart"
            elif days > MAX_DAYS:
                row["use"], row["why"] = False, f"over {MAX_DAYS} days apart"
            elif unknown:
                row["use"], row["why"] = False, "a calcium dose that could not be converted"
            elif not gallons and any(
                    (r.get("chemical") or "") == "calcium" and when(r.get("ts"))
                    and t0 < when(r.get("ts")) <= t1 for r in doses):
                row["use"], row["why"] = False, "a calcium dose, and no pool volume to size it"
            elif row["covered"] < MIN_COVERED:
                row["use"], row["why"] = False, "weather missing for too many of its days"
            out.append(row)
    out.sort(key=lambda r: r["start"])
    return out


_RANK = {"unclear": 0, "suggestive": 1, "measured": 2}


def _solve(use):
    """(a, b, se_a, se_b, t) for net ~ a*days + b*rain, or a (grade, why) refusal."""
    n = len(use)
    if n < MIN_INTERVALS:
        return ("not yet", f"{n} usable interval{'s' if n != 1 else ''}; "
                           f"{MIN_INTERVALS} are needed before anything is fitted")
    wet = sum(1 for r in use if r["rain"] >= WET_INCHES)
    if wet < 2 or wet == n and n < 6:
        return ("not yet", "too few intervals differ in how much rain they had")
    sxx = sum(r["days"] ** 2 for r in use)
    syy = sum(r["rain"] ** 2 for r in use)
    sxy = sum(r["days"] * r["rain"] for r in use)
    sxz = sum(r["days"] * r["net"] for r in use)
    syz = sum(r["rain"] * r["net"] for r in use)
    det = sxx * syy - sxy * sxy
    corr = sxy / math.sqrt(sxx * syy) if sxx and syy else 1.0
    if det <= 0 or corr > 0.95:
        return ("together", "the rainy intervals were also the long ones, so rain "
                            "and elapsed time cannot be told apart yet")
    a = (syy * sxz - sxy * syz) / det
    b = (sxx * syz - sxy * sxz) / det
    rss = sum((r["net"] - a * r["days"] - b * r["rain"]) ** 2 for r in use)
    s2 = rss / (n - 2) if n > 2 else float("inf")
    se_a = math.sqrt(s2 * syy / det)
    se_b = math.sqrt(s2 * sxx / det)
    t = abs(b) / se_b if se_b > 0 else float("inf")
    return (a, b, se_a, se_b, t)


def _grade(t):
    return "measured" if t >= 2 else "suggestive" if t >= 1 else "unclear"


def fit(rows):
    """Least squares of net ~ a*days + b*rain over the usable rows.

    Returns {"n", "a", "b", "se_a", "se_b", "grade", "why", "pivot", "without"};
    a and b are None when there is nothing to fit. Grades: "not yet" (too few
    intervals, or no rain in enough of them to tell), "together" (rain and
    elapsed days rose and fell together, so the record cannot split them),
    "unclear" (the rain term is inside its own noise), "suggestive" (one to two
    standard errors), "measured" (beyond two), and "one interval".

    "ONE INTERVAL" IS THE GRADE A STANDARD ERROR CANNOT GIVE. The first live
    fit read "measured, 5.6 standard errors" and nine of its ten intervals
    showed no rain effect at all: the tenth was a lab result of 307 then 80 ppm
    across a wet month, and least squares hands that much leverage to one
    extreme point while reporting a small error, because the error is measured
    against the same line that point dragged. So every usable interval is left
    out in turn, and if any single omission weakens the grade or flips the
    sign, the answer is that interval's, not the record's -- and the page names
    it and gives the figure without it, so the reader can decide whether to
    believe that one result.
    """
    use = [r for r in rows if r["use"]]
    n = len(use)
    out = {"n": n, "a": None, "b": None, "se_a": None, "se_b": None,
           "pivot": None, "without": None}
    got = _solve(use)
    if len(got) == 2:
        return dict(out, grade=got[0], why=got[1])
    a, b, se_a, se_b, t = got
    grade = _grade(t)
    for r in use:
        r["resid_per_day"] = (r["net"] - a * r["days"] - b * r["rain"]) / r["days"]
        r.pop("pivotal", None)
    out.update(a=a, b=b, se_a=se_a, se_b=se_b, grade=grade,
               why=f"rain term {t:.1f} standard errors from zero")
    if grade == "unclear":
        return out
    worst, worst_shift = None, -1.0
    for i, r in enumerate(use):
        alt = _solve(use[:i] + use[i + 1:])
        if len(alt) == 2:
            weaker, shift, alt_fit = True, float("inf"), None
        else:
            alt_fit = {"a": alt[0], "b": alt[1], "se_b": alt[3], "grade": _grade(alt[4])}
            weaker = (_RANK[alt_fit["grade"]] < _RANK[grade]
                      or (alt[1] < 0) != (b < 0))
            shift = abs(alt[1] - b)
        if weaker and shift > worst_shift:
            worst, worst_shift = (r, alt_fit), shift
    if worst is not None:
        r, alt_fit = worst
        r["pivotal"] = True
        out.update(grade="one interval", pivot=r, without=alt_fit,
                   why=f"leaving out the {r['src']} interval "
                       f"{r['start'].strftime('%-d %b')} to {r['end'].strftime('%-d %b')} "
                       f"changes the answer")
    return out


def drain_note(rows, depth_ft):
    """One sentence on what the logged drains account for, or "".

    Set beside the fit, not inside it: a drain is HOW rain costs this pool
    calcium -- the level rises, the water is let out, the calcium goes with
    it -- so taking drained intervals out of the rain fit would hide the very
    effect the owner asked about. What a logged drain adds is the check:
    whether the inches written down are enough to explain the fall measured.
    """
    hit = [r for r in rows if r.get("drained")]
    if not hit:
        return ""
    if not depth_ft:
        return (f"{len(hit)} interval{'s' if len(hit) != 1 else ''} had a logged "
                f"drain, but the pool has no traced depth, so the inches cannot "
                f"be turned into water replaced. Trace it on the Volume tab, or "
                f"enter its average depth in Settings.")
    parts = []
    for r in hit:
        exp = r["drain_ppm"] or 0.0
        # A share, not an adjective: "explains most of it" was the word for a
        # half, which is the kind of rounding this page exists not to do.
        verdict = (f"about {round(exp / r['net'] * 100 / 5) * 5:.0f}% of it"
                   if r["net"] < 0 else "against a fall that did not happen")
        parts.append(f"{r['start'].strftime('%-d %b')}–{r['end'].strftime('%-d %b')}: "
                     f"{r['drained']:g} in drained would take out up to "
                     f"{abs(exp):.0f} ppm, and {abs(r['net']):.0f} ppm "
                     f"{'fell' if r['net'] < 0 else 'rose'} — {verdict}")
    return ("Logged drains, at the pool's average depth of "
            f"{depth_ft:.1f} ft and taking refill water as calcium-free: "
            + "; ".join(parts) + ".")


def heat_link(rows):
    """Pearson r between air temperature and what the fit left unexplained.

    Not a coefficient: a direction. Warm intervals evaporate more, which
    concentrates calcium, so a positive r is what evaporation would predict.
    None below MIN_INTERVALS intervals that have both figures.
    """
    xs = [(r["air_max"], r["resid_per_day"]) for r in rows
          if r["use"] and r.get("air_max") is not None and "resid_per_day" in r]
    if len(xs) < MIN_INTERVALS:
        return None
    mx = sum(x for x, _ in xs) / len(xs)
    my = sum(y for _, y in xs) / len(xs)
    vx = sum((x - mx) ** 2 for x, _ in xs)
    vy = sum((y - my) ** 2 for _, y in xs)
    if vx <= 0 or vy <= 0:
        return None
    return {"r": sum((x - mx) * (y - my) for x, y in xs) / math.sqrt(vx * vy),
            "n": len(xs)}


def sentence(f):
    """The finding as one sentence, graded, for the page."""
    if f["b"] is None:
        return f"Not yet: {f['why']}."
    b, se = f["b"], f["se_b"]
    word = "loses" if b < 0 else "gains"
    if f["grade"] == "one interval":
        r, w = f["pivot"], f["without"]
        rest = ("without it there is too little left to fit"
                if w is None else
                f"without it, {abs(w['b']):.0f} ppm per inch "
                f"{'lost' if w['b'] < 0 else 'gained'} (± {w['se_b']:.0f}), "
                f"which is {'not distinguishable from noise' if w['grade'] == 'unclear' else w['grade']}")
        return (f"Rests on one result: with every interval, each inch of rain "
                f"{word} about {abs(b):.0f} ppm of calcium (± {se:.0f}), but that "
                f"comes from the {r['src']} interval {r['start'].strftime('%-d %b')} "
                f"to {r['end'].strftime('%-d %b')} ({r['ch0']:.0f} to {r['ch1']:.0f} ppm "
                f"with {r['rain']:.2f} in of rain); {rest}. Check that result, or "
                f"whether the pool was drained or refilled then.")
    lead = {"measured": "Measured", "suggestive": "Suggestive, not settled",
            "unclear": "Not distinguishable from noise"}[f["grade"]]
    return (f"{lead}: each inch of rain, this pool {word} about "
            f"{abs(b):.0f} ppm of calcium (± {se:.0f}) beyond the "
            f"{abs(f['a']):.1f} ppm a day it {'loses' if f['a'] < 0 else 'gains'} "
            f"anyway — from {f['n']} same-lab intervals; {f['why']}, and no "
            f"single interval decides it.")
