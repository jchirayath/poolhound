"""How much water is in this pool, measured by what the logged doses did.

THE QUESTION. `volume_gallons` is the figure every dose calculation divides
by, and on most installs it is a guess -- "estimated, not measured" is what
the example config says beside it. Every logged dose is an experiment on
that guess: 10 lb of bicarbonate predicts +48 ppm of alkalinity in 15,000
gallons, and if the labs see +36 the pool holds more water than that. One
dose is a noisy answer. Every dose, read together and corrected for what the
pool would have done anyway, is a measurement.

THE MODEL. For each pair of consecutive results FROM THE SAME INSTRUMENT, of
a measure a dose can move:

    change  =  k · predicted  +  a_m · days  +  b_m · inches of rain

`predicted` is what chemicals.effects() says the doses in between did, at the
configured volume -- the dose arithmetic is that module's and nowhere else.
`k` is how strongly the pool actually responded, and since a dose's effect is
inversely proportional to the water it lands in, the pool holds
`configured / k` gallons. ONE `k` across every measure: alkalinity, calcium,
stabiliser and salt all dilute in the same water. `a_m` and `b_m` are each
measure's own drift and rain response -- calcium.py's two terms -- fitted from
the same record, mostly from the intervals with no dose in them, which is
what lets an undosed fortnight sharpen a dosed one. No intercept: no time,
no rain, no dose is no change.

Weighted least squares, each interval weighted by how noisy its instrument
is. The noise starts from a prior per measure and instrument (`NOISE`) and is
replaced by the instrument's own residual scatter once it has enough
intervals to say -- a prior is a guess, and a guess this module exists to
replace should not be the thing it leans on longest.

WHAT IS LEFT OUT, AND WHY
  pH. The step from alkalinity to pH is a rule of thumb anchored at TA 90
  (THEORY.md, "the soft part"); a pH response measures that rule as much as
  the water. The acid's effect on ALKALINITY is the solid relation and is
  used.
  Free chlorine is not in the fit, because it is consumed while it is being
  measured -- a day's sun takes a share of a shock nobody logged. It is
  reported beside the fit as a BOUND: if the chlorine had all survived, the
  pool could hold at most this much water.
  Pairs across instruments: CLAUDE.md, "two labs disagreeing is data". A step
  from one lab's figure to the other's measures the labs.
  A reading taken while a dose is still mixing (`SETTLE_H`, per chemical:
  salt takes a day, granular stabiliser a week). A result recorded as a date
  with no time, on the day of a dose: which came first is not on record.
  A logged drain, unless the pool's depth turns its inches into a share; with
  one, the drain's dilution is subtracted as a known effect.

GRADED, NEVER STATED BARE -- calcium.py's rule, including its hardest lesson:
a standard error is measured against the line the most extreme point dragged,
so every dosed interval is left out in turn, and if one alone moves the answer
past `PIVOT_SHARE` the finding is that interval's, and the page names it.

Pure: no file is read here. render.py's loaders hand in what they read, so
this and every other section cannot disagree about a reading.
"""

import datetime as dt
import math

from .fit import t_crit

# The measures a logged dose moves that a lab or the panel measures well.
FIT_MEASURES = ("ta", "ch", "cya", "salt")
LABEL = {"ta": "alkalinity", "ch": "calcium", "cya": "stabiliser",
         "salt": "salt", "free_cl": "free chlorine"}

# Hours a dose needs before a reading means the pool rather than the eddy
# around the place it went in. Solids dissolve; granular stabiliser sits in a
# sock for a week (chemicals.py says so to the person holding the bag).
SETTLE_H = {"salt": 24, "calcium": 12, "cya": 168}
SETTLE_DEFAULT_H = 6

# One reading's noise, in ppm, by measure and instrument: the PRIOR, used
# until an instrument has MIN_FOR_OWN_NOISE intervals to measure its own.
# Lab photometers resolve a few ppm of alkalinity and stabiliser and tens of
# calcium; a salt figure is good to about a hundred, and the panel's reads in
# steps of a hundred. A kit read by eye is given twice its lab's noise.
NOISE = {"ta": 5.0, "ch": 15.0, "cya": 4.0, "salt": 100.0}
BY_HAND = 2.0
MIN_FOR_OWN_NOISE = 6
NOISE_FLOOR = 0.5            # an instrument's own scatter, at least this share of its prior

MAX_DAYS = 45                # longer than this, too much happened to call it one interval
MIN_COVERED = 0.8            # share of an interval's days that must have a rain figure
WET_INCHES = 0.05
MIN_DOSED = 3                # dosed intervals before anything is called an answer
INFORMATIVE_SNR = 2.0        # a dose smaller than this many noise-widths says nothing
PIVOT_SHARE = 0.15           # one interval moving the volume this far decides it
MEASURED_SHARE = 0.20        # 95% half-width within this share of the answer: measured
ROUGH_SHARE = 0.50           # within this: rough; beyond it: too wide to use


# ------------------------------------------------------------ the arithmetic
def _invert(m):
    """Gauss-Jordan with partial pivoting; None when singular."""
    n = len(m)
    a = [row[:] + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(m)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(a[r][c]))
        if abs(a[p][c]) < 1e-12:
            return None
        a[c], a[p] = a[p], a[c]
        piv = a[c][c]
        a[c] = [x / piv for x in a[c]]
        for r in range(n):
            if r != c and a[r][c]:
                f = a[r][c]
                a[r] = [x - f * y for x, y in zip(a[r], a[c])]
    return [row[n:] for row in a]


def _wls(rows, cols):
    """Weighted least squares of row["y"] on [row["x"][c] for c in cols].

    Returns (beta, cov_unscaled, rss_weighted) or None when the columns do not
    separate on this record.
    """
    p = len(cols)
    xtx = [[0.0] * p for _ in range(p)]
    xty = [0.0] * p
    for r in rows:
        x = [r["x"].get(c, 0.0) for c in cols]
        w = r["w"]
        for i in range(p):
            xty[i] += w * x[i] * r["y"]
            for j in range(p):
                xtx[i][j] += w * x[i] * x[j]
    inv = _invert(xtx)
    if inv is None:
        return None
    beta = [sum(inv[i][j] * xty[j] for j in range(p)) for i in range(p)]
    rss = sum(r["w"] * (r["y"] - sum(b * r["x"].get(c, 0.0)
                                     for b, c in zip(beta, cols))) ** 2
              for r in rows)
    return beta, inv, rss


# ------------------------------------------------------------ the intervals
def _settle(chem):
    return dt.timedelta(hours=SETTLE_H.get(chem, SETTLE_DEFAULT_H))


def _dose_effects(doses, gallons, effects, when):
    """[(when, chemical, {measure: ppm at the configured volume} or None)]."""
    out = []
    for d in doses:
        t = when(d.get("ts"))
        if t is None:
            continue
        chem = d.get("chemical") or ""
        try:
            fx = effects(chem, float(d.get("amount")), d.get("unit"),
                         d.get("pct"), gallons)
        except (TypeError, ValueError, KeyError):
            fx = None
        out.append((t, chem, fx))
    out.sort(key=lambda e: e[0])
    return out


def _moves(fx, m):
    """Whether a dose's effect map touches measure m; None means unconvertible."""
    return fx is None or abs(float(fx.get(m, 0.0) or 0.0)) > 0


def noise(m, src):
    """The prior for one reading of measure m from instrument src."""
    return NOISE[m] * (BY_HAND if src == "By hand" else 1.0)


def intervals(series, weather, doses, gallons, effects, when,
              drains=(), depth_ft=None):
    """One dict per consecutive same-instrument pair of each fitted measure.

    `series`  {measure: [{"d": time, "v": ppm, "src": instrument,
                          "dated": True when only the date is known}]}
    `weather` weather_by_day(); `doses` chemicals.csv rows; `effects` the
              chemicals.effects signature (chem, amount, unit, pct, gallons)
    `drains`  [(datetime, inches)]; `depth_ft` average depth or None

    Each dict carries `use` and, when unused, `why`. Readings set aside before
    pairing (mixing, a same-day date-only result) are returned as dicts with
    `reading` True, so the page can count what it did not use.
    """
    fxs = _dose_effects(doses, gallons, effects, when)
    out = []
    for m in FIT_MEASURES:
        by_src = {}
        for p in series.get(m, []):
            t = p["d"] if isinstance(p["d"], dt.datetime) else when(p["d"])
            if t is None or p.get("v") is None:
                continue
            by_src.setdefault(p.get("src") or "", []).append(
                (t, float(p["v"]), bool(p.get("dated"))))
        for src, pts in by_src.items():
            pts.sort()
            kept = []
            for t, v, dated in pts:
                why = ""
                for td, chem, fx in fxs:
                    if not _moves(fx, m):
                        continue
                    if dated and td.date() == t.date():
                        why = "a dose the same day, and this result has no time"
                        break
                    if not dated and td < t < td + _settle(chem):
                        why = (f"taken {(t - td).total_seconds() / 3600:.0f} h "
                               f"after a dose, while it was still mixing")
                        break
                if why:
                    out.append({"reading": True, "measure": m, "src": src,
                                "at": t, "v": v, "why": why})
                else:
                    kept.append((t, v, dated))
            for (t0, v0, _), (t1, v1, _) in zip(kept, kept[1:]):
                out.append(_interval(m, src, t0, v0, t1, v1, fxs, weather,
                                     drains, depth_ft))
    return out


def _interval(m, src, t0, v0, t1, v1, fxs, weather, drains, depth_ft):
    days = (t1 - t0).total_seconds() / 86400.0
    row = {"measure": m, "src": src, "start": t0, "end": t1, "days": days,
           "v0": v0, "v1": v1, "use": True, "why": "", "chems": [], "doses": []}
    pred, unknown = 0.0, False
    for td, chem, fx in fxs:
        if not (t0 < td <= t1) or not _moves(fx, m):
            continue
        if fx is None:
            unknown = True
            continue
        pred += float(fx.get(m, 0.0))
        row["chems"].append(chem)
        row["doses"].append(td)
    row["predicted"] = pred
    took = [i for t, i in drains if t0 < t <= t1]
    row["drained"] = sum(took)
    drop = 0.0
    if took and depth_ft:
        from .calcium import drained_share
        drop = -v0 * (drained_share(took, depth_ft) or 0.0)
    row["drain_ppm"] = drop
    row["y"] = v1 - v0 - drop
    span = [t0.date() + dt.timedelta(days=i)
            for i in range(max((t1.date() - t0.date()).days, 0))]
    rain = [(weather.get(d.isoformat()) or {}).get("precip_in") for d in span]
    seen = [r for r in rain if r is not None]
    row["rain"] = sum(seen)
    row["covered"] = len(seen) / len(span) if span else 1.0
    if days > MAX_DAYS:
        row["use"], row["why"] = False, f"over {MAX_DAYS} days apart"
    elif days <= 0:
        row["use"], row["why"] = False, "two results at the same moment"
    elif unknown:
        row["use"], row["why"] = False, "a dose that could not be converted"
    elif took and not depth_ft:
        row["use"], row["why"] = False, "a logged drain, and no depth to size it"
    elif weather and row["covered"] < MIN_COVERED:
        row["use"], row["why"] = False, "weather missing for too many of its days"
    return row


# ------------------------------------------------------------ the fit
def _columns(use, have_weather):
    """The model's columns: k first, then each measure's drift and rain terms
    the record can carry. A measure with one interval gets no drift term (it
    would fit that interval exactly and say nothing), and a rain term needs
    two intervals that differ in rain."""
    cols, assumed = ["k"], []
    for m in FIT_MEASURES:
        rs = [r for r in use if r["measure"] == m]
        if not rs:
            continue
        if len(rs) >= 3:
            cols.append(f"a:{m}")
        else:
            assumed.append(m)
        wet = sum(1 for r in rs if r["rain"] >= WET_INCHES)
        if have_weather and len(rs) >= 5 and 2 <= wet < len(rs):
            cols.append(f"b:{m}")
    return cols, assumed


def _design(use, sigma):
    for r in use:
        m = r["measure"]
        r["x"] = {"k": r["predicted"], f"a:{m}": r["days"], f"b:{m}": r["rain"]}
        s = sigma.get((m, r["src"])) or noise(m, r["src"])
        r["sd"] = math.sqrt(2.0) * s
        r["w"] = 1.0 / r["sd"] ** 2


def _solve(use, have_weather, gallons):
    """The fit over `use`: a dict with k, its interval and the volume, or a
    dict with only `why` when the record cannot carry it."""
    cols, assumed = _columns(use, have_weather)
    # Drop terms that do not separate (a column of zeros, or two the same),
    # rain first, until the matrix inverts.
    got = _wls(use, cols)
    while got is None and len(cols) > 1:
        cols.pop()
        got = _wls(use, cols)
    if got is None:
        return {"why": "the doses and the drift cannot be told apart on this record"}
    beta, inv, rss = got
    n, p = len(use), len(cols)
    df = n - p
    # Weighted by the noise each instrument is known to have, so a residual
    # scatter near 1 is the noise agreeing with itself. Fewer than three
    # degrees of freedom cannot measure the scatter, so the prior stands.
    s2 = rss / df if df >= 3 else 1.0
    s2 = max(s2, 1.0) if df < 6 else s2
    k = beta[0]
    se = math.sqrt(max(inv[0][0] * s2, 0.0))
    tc = t_crit(df)
    lo, hi = k - tc * se, k + tc * se
    coef = dict(zip(cols, beta))
    res = {"k": k, "se": se, "k_lo": lo, "k_hi": hi, "df": df, "n": n,
           "coef": coef, "assumed": assumed, "s2": s2}
    if k > 0:
        res["gallons"] = gallons / k
    if lo > 0:
        res["lo"], res["hi"] = gallons / hi, gallons / lo
    return res


def _residual(r, coef):
    return r["y"] - sum(coef.get(c, 0.0) * v for c, v in r["x"].items())


def _own_noise(use, coef):
    """Each instrument's scatter about the fit, where it has enough intervals
    to say; floored at NOISE_FLOOR of its prior, because a few lucky pairs are
    not an instrument better than its maker claims."""
    sig = {}
    groups = {}
    for r in use:
        groups.setdefault((r["measure"], r["src"]), []).append(r)
    for (m, src), rs in groups.items():
        if len(rs) < MIN_FOR_OWN_NOISE:
            continue
        ss = sum(_residual(r, coef) ** 2 for r in rs) / len(rs)
        sig[(m, src)] = max(math.sqrt(ss / 2.0), NOISE_FLOOR * noise(m, src))
    return sig


def fit(rows, gallons, have_weather=True):
    """The volume the doses measure, graded.

    Returns {"grade", "why", "gallons", "lo", "hi", "k", "n", "dosed",
    "pivot", "without", "by_measure", "noise"}. Grades:
      "not yet"     too few dosed intervals, or the doses cannot be told from drift
      "wide"        an answer whose 95% interval is wider than ROUGH_SHARE
      "rough"       within ROUGH_SHARE
      "measured"    within MEASURED_SHARE
      "one interval" leaving a single dosed interval out moves it past PIVOT_SHARE
    Each used interval gains `implied` (the volume it alone says, drift taken
    out) and `resid`.
    """
    out = {"grade": "not yet", "why": "", "gallons": None, "lo": None, "hi": None,
           "k": None, "n": 0, "dosed": 0, "pivot": None, "without": None,
           "by_measure": {}, "noise": {}, "assumed": []}
    if not gallons:
        out["why"] = "the pool has no configured volume to test"
        return out
    use = [r for r in rows if not r.get("reading") and r["use"]]
    out["n"] = len(use)
    _design(use, {})
    first = _solve(use, have_weather, gallons) if use else {"why": "no intervals"}
    sigma = _own_noise(use, first["coef"]) if "coef" in first else {}
    _design(use, sigma)
    out["noise"] = {f"{m}|{s}": v for (m, s), v in sigma.items()}
    dosed = [r for r in use if abs(r["predicted"]) >= INFORMATIVE_SNR * r["sd"]]
    # DOSES, NOT INTERVALS. Two labs reading the same dose are two intervals
    # and one experiment: counting intervals called two doses four.
    events = sorted({t for r in dosed for t in r["doses"]})
    out["dosed"] = len(events)
    for r in use:
        r["informative"] = r in dosed
    if len(events) < MIN_DOSED:
        out["why"] = (f"{len(events)} dose{'s' if len(events) != 1 else ''} large enough "
                      f"to see past the labs' own scatter; {MIN_DOSED} are needed")
        return out
    res = _solve(use, have_weather, gallons)
    if "k" not in res:
        out["why"] = res["why"]
        return out
    out.update({k: res.get(k) for k in ("k", "gallons", "lo", "hi", "assumed")})
    out["k_lo"], out["k_hi"], out["df"] = res["k_lo"], res["k_hi"], res["df"]
    for r in use:
        r["resid"] = _residual(r, res["coef"])
        drift = sum(res["coef"].get(c, 0.0) * v for c, v in r["x"].items() if c != "k")
        net = r["y"] - drift
        r["net"] = net
        r["implied"] = (gallons * r["predicted"] / net
                        if r["informative"] and net * r["predicted"] > 0 else None)
    # By measure, so a reader sees whether alkalinity and calcium agree.
    for m in FIT_MEASURES:
        mine = [r for r in use if r["measure"] == m]
        if sum(1 for r in mine if r["informative"]) < 1:
            continue
        sub = _solve(mine, have_weather, gallons)
        if "k" in sub:
            out["by_measure"][m] = {k: sub.get(k) for k in ("gallons", "lo", "hi", "n")}
            out["by_measure"][m]["dosed"] = sum(1 for r in mine if r["informative"])
    if res["k_lo"] <= 0 or res.get("gallons") is None:
        out["grade"] = "not yet"
        out["why"] = "the doses so far scatter too widely to say how much water they landed in"
        return out
    half = (res["hi"] - res["lo"]) / 2.0 / res["gallons"]
    grade = ("measured" if half <= MEASURED_SHARE else
             "rough" if half <= ROUGH_SHARE else "wide")
    out["grade"], out["half"] = grade, half
    out["why"] = (f"{len(events)} doses large enough to read, across "
                  f"{len(use)} same-instrument intervals")
    # Leave out each dosed result in turn, and each DOSE in turn (every
    # interval holding it): a wild reading is one interval, and a dose the
    # second lab read the same way would hide it from the first test alone.
    trials = [(r, [r]) for r in dosed]
    for t in events:
        mine = [r for r in dosed if t in r["doses"]]
        if len(mine) > 1:
            lead = max(mine, key=lambda r: abs(r["resid"]) / r["sd"])
            trials.append((lead, mine))
    worst, worst_shift = None, 0.0
    for r, drop in trials:
        rest = [x for x in use if not any(x is d for d in drop)]
        alt = _solve(rest, have_weather, gallons)
        g = alt.get("gallons")
        shift = (abs(g - res["gallons"]) / res["gallons"]
                 if g and alt.get("k_lo", 0) > 0 else float("inf"))
        if shift > worst_shift:
            worst, worst_shift = (r, alt), shift
    for r in use:
        r.pop("pivotal", None)
    if worst is not None and worst_shift > PIVOT_SHARE:
        r, alt = worst
        r["pivotal"] = True
        out["grade"], out["pivot"] = "one interval", r
        out["without"] = ({"gallons": alt["gallons"], "lo": alt.get("lo"),
                           "hi": alt.get("hi")}
                          if alt.get("gallons") and alt.get("k_lo", 0) > 0 else None)
        out["why"] = (f"leaving out the {LABEL[r['measure']]} interval "
                      f"{r['start'].strftime('%-d %b')} to {r['end'].strftime('%-d %b')} "
                      f"({r['src']}) moves the answer more than "
                      f"{PIVOT_SHARE * 100:.0f}%")
    return out


# ------------------------------------------------------------ free chlorine
def chlorine_bounds(pod, doses, gallons, effects, when, trend_days=7):
    """For each chlorine dose: the most water the pod's rise allows.

    `pod` is [(datetime, free chlorine)], the pod's daily readings. The rise is
    the first settled reading after the dose less the last one before it,
    less what the days before had been doing (their mean daily change, so a
    pool that was already drifting up does not credit the dose with it).
    Chlorine is only ever LOST between those readings -- the sun and the
    water's demand take it -- so the true rise was at least this large, and
    the volume at most `configured x predicted / rise`. A bound, not an
    estimate; the page says which.
    """
    pod = sorted((t, v) for t, v in pod if t is not None and v is not None)
    out = []
    for td, chem, fx in _dose_effects(doses, gallons, effects, when):
        if not fx or not fx.get("free_cl"):
            continue
        pred = float(fx["free_cl"])
        before = [(t, v) for t, v in pod if t <= td]
        after = [(t, v) for t, v in pod if t >= td + _settle(chem)]
        row = {"at": td, "chem": chem, "predicted": pred, "bound": None}
        if not before or not after:
            row["why"] = "no pod reading on both sides yet"
            out.append(row)
            continue
        (t0, v0), (t1, v1) = before[-1], after[0]
        days = (t1 - t0).total_seconds() / 86400.0
        if days > 3:
            row["why"] = "the readings either side are too far apart"
            out.append(row)
            continue
        prior = [p for p in before if p[0] >= t0 - dt.timedelta(days=trend_days)]
        trend = ((prior[-1][1] - prior[0][1]) /
                 ((prior[-1][0] - prior[0][0]).total_seconds() / 86400.0)
                 if len(prior) >= 3 and prior[-1][0] > prior[0][0] else 0.0)
        rise = v1 - v0 - trend * days
        row.update(v0=v0, v1=v1, t0=t0, t1=t1, trend=trend, rise=rise)
        if rise <= 0:
            row["why"] = "the pod saw no rise to measure"
        else:
            row["bound"] = gallons * pred / rise
        out.append(row)
    return out


# ------------------------------------------------------------ the words
def sentence(f, configured):
    """The finding as one sentence, for the page."""
    if f["grade"] == "not yet" or f["gallons"] is None:
        return f"Not yet: {f['why']}."
    def gal(x):
        return f"{round(x / 100) * 100:,.0f}"
    rng = (f" (95% between {gal(f['lo'])} and {gal(f['hi'])})"
           if f.get("lo") and f.get("hi") else "")
    diff = (f["gallons"] - configured) / configured
    vs = ("about what Settings says" if abs(diff) < 0.05 else
          f"{abs(diff) * 100:.0f}% {'more' if diff > 0 else 'less'} than the "
          f"{gal(configured)} in Settings")
    if f["grade"] == "one interval":
        r, w = f["pivot"], f["without"]
        rest = ("without it there is too little left to say" if not w else
                f"without it, about {gal(w['gallons'])}"
                + (f" ({gal(w['lo'])}–{gal(w['hi'])})" if w.get("lo") else ""))
        return (f"Rests on one dose: with every interval the doses say about "
                f"{gal(f['gallons'])} gallons{rng}, {vs}, but that comes from the "
                f"{LABEL[r['measure']]} change {r['start'].strftime('%-d %b')} to "
                f"{r['end'].strftime('%-d %b')} ({r['src']}, {r['v0']:.0f} to "
                f"{r['v1']:.0f}); {rest}. Check that result before changing the volume.")
    lead = {"measured": "Measured", "rough": "Roughly",
            "wide": "Too wide to act on yet"}[f["grade"]]
    return (f"{lead}: the doses say this pool holds about {gal(f['gallons'])} "
            f"gallons{rng}, {vs} — from {f['why']}, and no single dose decides it.")
