#!/usr/bin/env python3
"""Render the collected data into a single static dashboard page.

WHY A STATIC FILE AND NOT A SERVER
  Everything this page shows is already on disk in four CSVs written by cron.
  A server would add a process to supervise, a port to firewall and a runtime
  dependency to install, in exchange for nothing — the data changes four times
  an hour at most. `render` writes site/index.html; open it, or point any web
  server at site/. It also means the page survives the repo being copied to a
  machine with no Python at all.

WHAT THE PAGE IS TRYING TO SHOW
  A pool reading on its own is a number without a cause. The WaterGuru says pH
  7.8 on Tuesday; the useful question is what the pool DID between Monday's
  reading and Tuesday's — how long the pump ran, how long the spa spilled over,
  whether the sheer descent was on, how hard the cell was driving. That is why
  the centre of this page is not the chart but the DAY STRIP: one 24-hour lane
  per day showing every piece of equipment that ran, with that day's chemistry
  printed at the end of the row. Cause on the left, effect on the right, one row
  per day, so the eye does the correlation before the regression ever runs.

COLOUR
  Three equipment series only, in fixed order, from a palette checked with the
  dataviz validator for CVD separation and contrast on both surfaces:
     pump #2a78d6   spa #eb6834   sheer #1baf7a
  The sheer green sits at 2.74 contrast on the light surface, which is legal
  only with a non-colour fallback — hence the always-present legend, the direct
  hour labels, and the full table view at the bottom of the page.
"""
import contextlib, csv, datetime as dt, html, json, math, os, re, sys, time
from . import config, style, locking
from . import csvcache as _csvcache
from . import access as _access
from . import schedule_ui as _schedule_ui
from . import programs_ui as _programs_ui
from . import scenes_ui as _scenes_ui
from . import brand as _brand
from .icons import icon, icon_for
from . import help as helpdoc

CFG  = config.load()
DATA = config.data_dir(CFG)
SITE = config.site_dir(CFG)
POOL = CFG.get("pool", {})

def reload():
    """Re-read the configuration into this module's globals.

    Everything below reads CFG/POOL/DATA/SITE as module globals, bound once when
    the module was imported. That is right for a one-shot `bin/render` and wrong
    for the server, which renders in its OWN process after every write: a
    Settings save reached config.toml and the page handed straight back to the
    browser was still drawn from whatever this process happened to start with.
    It presented as "saving the pool volume does nothing", and worse — the dose
    catalogue shipped to the browser carried the stale figure while
    /api/chemical, which reloads per request, logged against the new one.

    Called at the top of build(), which is the only place that matters: every
    render goes through it, and nothing else caches a derived value past it.
    """
    global CFG, DATA, SITE, POOL
    CFG  = config.load()
    DATA = config.data_dir(CFG)
    SITE = config.site_dir(CFG)
    POOL = CFG.get("pool", {})

def _config_dir():
    """The directory holding config.toml — where the "config" lock is taken.

    server.edit_toml() locks on `dirname(config.toml)`, so anything that wants
    to read the file without a write landing halfway has to name the same place.
    config.load() records where it found the file; the fallback is the data
    directory, which is where a deployed install keeps it anyway.
    """
    src = CFG.get("_source")
    return os.path.dirname(os.path.abspath(src)) if src else config.data_dir(CFG)

# Definitions for the terms that carry weight here and are opaque to anyone who
# has not read the chemistry tab. Kept as Python and serialised to JSON rather
# than written as a JavaScript object literal: an apostrophe in "the water's
# resistance" silently ended the string and took the whole script with it, which
# is a bug this shape cannot have.
GLOSSARY = {
    "cya": "Cyanuric acid — chlorine stabiliser. It shields chlorine from UV, and it "
           "sets the free-chlorine target: aim for about 7.5% of the CYA reading.",
    "free chlorine": "Chlorine still available to sanitise, as opposed to chlorine "
                     "already spent on something. Its correct level is a fraction of "
                     "cyanuric acid, not a fixed number.",
    "alkalinity": "Dissolved carbonates — the water's resistance to pH change, and the "
                  "reservoir that feeds pH back up after acid. A salt pool wants less "
                  "of it than a chlorine pool, because the cell pushes pH up all day.",
    "saturation index": "Whether the water will deposit calcium or dissolve it. Below "
                        "about -0.3 it takes calcium out of plaster and grout; above "
                        "+0.3 it leaves scale.",
    "swg": "Salt water generator — the cell that makes chlorine from dissolved salt "
           "while the pump runs.",
    "hocl": "Hypochlorous acid — the form of free chlorine that actually kills things. "
            "How much of your chlorine is in this form is decided by pH.",
}

# --- series palette (validated; do not recolour without re-running the checker)
# From style.SERIES, which is the one place it is written down. These used to be
# re-typed here, so the CSS and the SVG charts this module draws could disagree
# and nothing would say so — the legend and the line are the same decision.
C_PUMP, C_SPA, C_SHEER = style.SERIES["pump"], style.SERIES["spa"], style.SERIES["sheer"]

# --------------------------------------------------------------------- loading
# Which CSVs a correction can speak about, by the source name corrections.csv
# uses. Anything not here (samples, chemicals) is read untouched.
CORRECTABLE = {"readings.csv": "readings", "lab.csv": "lab",
               "leslies.csv": "leslies", "manual.csv": "manual"}

def rows(name, data=None):
    """Read a CSV, with any corrections already applied.

    Corrections used to be applied in build() instead, which was described as
    "once, at the point everything else reads from". It was not: Pool chemistry,
    two Settings panels and — worst — the notifier all called rows() directly and
    got the raw file, so a reading the owner had explicitly marked as fouled went
    on driving the public chemistry narrative and the alerts after Home had
    stopped showing it. Applying them HERE is what that sentence always meant;
    there is now no raw path left to take by accident.

    PARSED ONCE PER PROCESS, NOT ONCE PER CALLER. csvcache keeps the raw rows
    against the file's identity, and the corrected, de-duplicated result is
    kept here against that identity plus corrections.csv's, so an append, a
    rewrite or a new correction is read fresh and nothing else is re-parsed.
    Each caller gets its own list of shared rows that refuse to be changed;
    `dict(r)` is the mutable copy. See csvcache.py.

    `data` names another data directory, for a caller -- the server -- that
    holds a config of its own rather than this module's DATA.
    """
    return list(_rows_tuple(name, data))

def _rows_tuple(name, data=None):
    """rows(), as the shared tuple itself. A new parse is a new tuple, so its
    identity is a version number for anything derived from it -- newest_in()."""
    p = os.path.join(DATA if data is None else data, name)
    src = CORRECTABLE.get(name)
    if not src and name not in DEDUP_ON:
        return _csvcache.read(p) or ()
    ident = _csvcache.identity(p)
    if ident is None:
        return ()
    from . import corrections as CORR
    key = (ident, _csvcache.identity(CORR.path()) if src else None)
    hit = _ROWS_CACHE.get(p)
    if hit is not None and hit[0] == key:
        return hit[1]
    out = list(_csvcache.read(p) or ())
    if src:
        F = _csvcache.FrozenRow
        out = [r if type(r) is F else F(r) for r in CORR.apply(out, src)]
    out = tuple(_dedup_measurements(out, name))
    _ROWS_CACHE[p] = (key, out)
    return out

# {path: (identity key, tuple of FrozenRow)} for the files rows() corrects or
# de-duplicates. The rest are served straight from csvcache.
_ROWS_CACHE = {}


# One measurement recorded twice is still one measurement.
#
# Both labs return their WHOLE history on every pull and the collectors dedup on
# the measurement timestamp — but the dedup used to READ the file, decide, and
# only then take the lock, so two runs could both find a timestamp absent and
# both write it. That race is fixed; the row it already produced is still on
# disk, and this household's readings.csv carries the 2026-09-08 reading twice.
#
# HISTORY IS NOT REWRITTEN — the same rule drop_stale_flow_readings() follows,
# and the reason corrections.csv exists rather than a delete. So the duplicate
# is collapsed on the way IN, once, in the one function everything reads
# through. Not a correction either: a correction records a judgement that a
# reading was wrong, and this reading is fine. It was just filed twice.
#
# dose_response_block() had been carrying its own copy of this, inline, because
# pairing a dose against a doubled reading is visibly wrong. Every other reader
# — the averages, the charts, the notifier — had no such workaround and counted
# the measurement twice.
DEDUP_ON = {
    "readings.csv": "measured",
    "lab.csv": "measured",
    "leslies.csv": "measured",
    "manual.csv": "measured",
}

def _dedup_measurements(out, name):
    """Collapse rows that describe the same measurement of the same file.

    Keyed to the minute, because that is the resolution the collectors dedup at
    and a re-pull can differ in seconds. The FIRST occurrence is kept: it is the
    one every earlier render already showed, so this changes what is counted
    without changing what is displayed.
    """
    key = DEDUP_ON.get(name)
    if not key:
        return out
    seen, keep = set(), []
    for r in out:
        k = (r.get(key) or "")[:16]
        if not k:
            keep.append(r)          # nothing to dedup on; never silently dropped
            continue
        if k in seen:
            continue
        seen.add(k)
        keep.append(r)
    return keep

def newest(rs, field="measured"):
    """The row with the latest parsed timestamp, not the last one in the file.

    File order is append order, and append order is not measurement order the
    moment anything backfills — a re-pull, a manual `--from-file` run, two
    collectors finishing out of sequence. Rows whose timestamp will not parse
    sort last among themselves rather than winning outright, so a malformed cell
    cannot promote itself to "current".
    """
    if not rs:
        return {}
    dated = [(when(r.get(field)), i, r) for i, r in enumerate(rs)]
    good = [d for d in dated if d[0] is not None]
    if not good:
        return rs[-1]
    return max(good, key=lambda d: (d[0], d[1]))[2]

# {(path, field): (row count, first row, last row, the newest row)}
_NEWEST = {}

def newest_in(name, field="measured", data=None):
    """newest(rows(name), field), worked out once per version of the file.

    /api/health asks this of samples.csv on every poll -- twice -- and the
    answer only changes when a sample lands. rows() hands out the same row
    objects until the file changes, and an append adds a new last row, so
    the remembered answer is keyed on the length and on the first and last
    row OBJECTS. A re-parse makes new objects, so it cannot outlive the file
    it describes; it goes through rows() so it reads what every reader reads.
    """
    rs = rows(name) if data is None else rows(name, data)
    if not rs:
        return newest(rs, field)
    k = (os.path.join(DATA if data is None else data, name), field)
    hit = _NEWEST.get(k)
    if hit is not None and hit[0] == len(rs) and hit[1] is rs[0] and hit[2] is rs[-1]:
        return hit[3]
    got = newest(rs, field)
    _NEWEST[k] = (len(rs), rs[0], rs[-1], got)
    return got

def current_ta(default=90.0):
    """The newest alkalinity either lab reports, reconciled the usual way.

    A loader, and here rather than in a panel, because more than one place needs
    it and they must not disagree: the Pool chemistry dose tables and the dose
    catalogue shipped to the browser both scale acid by it. Acid moves pH
    further in a less buffered pool, so quoting a dose against the wrong
    alkalinity is wrong by the ratio of the two — 23% at this pool's measured 73
    against the 90 default, in the overdose direction.
    """
    try:
        cur = best_lab((rows("lab.csv"), "WaterGuru lab"),
                       (newest(rows("leslies.csv")), "Leslie's"),
                       (rows("manual.csv"), "By hand"))
        entry = (cur or {}).get("ta") or {}
        got = num(entry.get("value") if isinstance(entry, dict) else entry)
        return got if got else default
    except Exception:
        return default


def ta_is_measured():
    """Has anybody actually measured this pool's alkalinity?

    current_ta() falls back to 90 when nothing has, and every acid dose scales
    by it -- 23% in the OVERDOSE direction against this pool's measured 73, by
    that function's own arithmetic. The volume has three separate disclosures
    for exactly this situation and alkalinity had none, so an install with no
    lab result quoted acid doses against an invented buffer as confidently as
    against a measured one.

    Same shape as config.volume() returning None: the caller has to ask, so it
    cannot forget.
    """
    try:
        cur = best_lab((rows("lab.csv"), "WaterGuru lab"),
                       (newest(rows("leslies.csv")), "Leslie's"),
                       (rows("manual.csv"), "By hand"))
        entry = (cur or {}).get("ta") or {}
        return num(entry.get("value") if isinstance(entry, dict) else entry) is not None
    except Exception:
        return False

def household_prices(cfg=None):
    """What this household pays per chemical: Settings, else the newest
    purchase on the stock record. One call, because the upkeep table, the
    by-month ledger and the assistant each built this dict for themselves and
    a fourth copy that forgot the purchases would price the same jug two ways
    on one tab."""
    from . import stock as _stock
    cfg = cfg if cfg is not None else CFG
    return _stock.household_prices(
        {k: config.chemical_price(k, cfg) for k in config.PRICE_SETTINGS},
        rows(_stock.FILE), float((cfg.get("pool") or {}).get("acid_pct", 31.45)),
        when, num)


def upkeep_now(now=None):
    """upkeep.estimate() over the whole record, as the page computes it.

    For the callers that are not build() -- the watchdog, bin/chem --stock,
    the assistant -- which otherwise each rebuilt the same nine arguments.
    """
    from . import upkeep as _upkeep
    samples, chems, readings = rows("samples.csv"), rows("chemicals.csv"), rows("readings.csv")
    lab = best_lab((rows("lab.csv"), "WaterGuru lab"),
                   (newest(rows("leslies.csv")), "Leslie's"),
                   (rows("manual.csv"), "By hand"))
    tg = targets(lab, POOL.get("sanitiser"),
                 (newest(rows("leslies.csv")) or {}).get("sanitizer", ""))
    return _upkeep.estimate(
        by_day(samples, chems, readings), samples, chems, readings,
        config.volume(CFG), current_ta(), float(POOL.get("acid_pct", 31.45)),
        (tg.get("cya") or (None,) * 3)[1], now or dt.datetime.now(), when, num,
        prices=household_prices())


def stock_now(est=None, now=None):
    """stock.summary() for this install: on hand, rate, and how long.

    `est` is the upkeep estimate the caller already has, so build() does not
    work the acid balance out twice per render.
    """
    from . import stock as _stock
    now = now or dt.datetime.now()
    if est is None:
        try:
            est = upkeep_now(now)
        except Exception:
            est = None
    return _stock.summary(rows(_stock.FILE), rows("chemicals.csv"), est, now,
                          when, num, float(POOL.get("acid_pct", 31.45)),
                          config.stock_low_weeks(CFG))


def num(v):
    """CSV cells are strings and often empty. Anything unparseable is absent,
    not zero — a missing SWG reading must not average in as 0%.

    AND THE PANEL'S SENTINEL IS ABSENT TOO. AqualinkD answers commands.NO_READING
    for a measurement it cannot take, and float() turns that into a perfectly
    ordinary number. drop_stale_flow_readings() blanks those at WRITE time and
    CLAUDE.md is explicit that history is never rewritten — so any sentinel that
    reached the file before that rule existed, or by a path that bypasses it, is
    still on disk and was still being averaged as a measurement.

    Measured: 23 honest readings of 3315 ppm salt plus ONE sentinel row put the
    published figure at 3135.2 — a 180 ppm error on the public page, from a
    value the panel used to say "I cannot measure that right now".

    The docstring above already makes this argument for the empty string. The
    sentinel is the same claim in a different spelling, and was not held to it.
    """
    try:
        if v is None or v == "": return None
        f = float(v)
    except (TypeError, ValueError):
        return None
    # commands.py owns the sentinel; <= because the panel has answered -1000
    # and worse on a cold bus, and none of those is a reading either.
    return None if f <= _NO_READING else f

# Bound once: num() runs about a million times a render, and an import
# statement inside it was a fifth of its cost. commands.py imports nothing of
# ours, so this cannot be circular.
from .commands import NO_READING as _NO_READING

# {timestamp string: parsed}. See when().
_WHEN_MEMO = {}
_WHEN_TZ = None
_WHEN_MEMO_MAX = 2_000_000

def when(v):
    """Parse either flavour we store: local-with-offset from our own writers,
    UTC 'Z' from the WaterGuru payload. Returned naive-local so every timestamp
    on the page sits on the same clock the pool actually runs on.

    EACH DISTINCT STRING IS PARSED ONCE. A render asked this about eighty times
    per sample row -- 2.3 million calls for a year of samples, a third of the
    whole render, nearly all of it in astimezone(). The answer depends on the
    string and on the process's timezone and nothing else, so it is memoised on
    the string and the memo is dropped whenever the zone changes: time.tzset()
    rebinds time.tzname, which is what selftest.in_deploy_tz() calls. A
    datetime is immutable, so handing the same one to every caller is safe.
    """
    global _WHEN_TZ
    if not v: return None
    if time.tzname is not _WHEN_TZ:
        _WHEN_MEMO.clear()
        _WHEN_TZ = time.tzname
    try:
        return _WHEN_MEMO[v]
    except KeyError:
        pass
    except TypeError:
        return _when_parse(v)
    t = _when_parse(v)
    if len(_WHEN_MEMO) >= _WHEN_MEMO_MAX:
        _WHEN_MEMO.clear()
    _WHEN_MEMO[v] = t
    return t

def _when_parse(v):
    try:
        t = dt.datetime.fromisoformat(v.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t.astimezone().replace(tzinfo=None) if t.tzinfo else t

# ------------------------------------------------------------- lab reconciliation
# Measures that come from a lab rather than the pod.
LAB_MEASURES = ["ta", "ch", "cya", "salt", "phosphates", "copper", "iron",
                "saturation_index", "tds", "total_hardness", "borate"]

# The three the pod reads daily -- and which used to be reconciled NOWHERE.
#
# They were excluded from LAB_MEASURES on the reasoning that "the pod reads them
# every day, and for those two the recency of a daily reading beats the
# precision of a monthly one". That is right whenever there IS a pod. It also
# meant pH and free chlorine could enter this product through exactly one door:
# readings.csv, the WaterGuru pod. The hand-entry form accepts them, validates
# them, stores them in manual.csv and audits them -- and every consumer read
# `latest`, so on an install with a test kit and a Leslie's history and no pod
# subscription the two measures that drive nearly every decision this product
# exists to support both read "unknown", and "What to do next" offered no acid
# dose and no chlorine dose at all.
#
# Reconciling them the same most-recent-wins way, WITH the pod as one of the
# sources, keeps the original reasoning intact: a pod reading daily wins on
# recency every time, automatically, and when there is no pod the test kit is
# used instead of nothing.
DAILY_MEASURES = ["ph", "free_cl", "total_cl"]

def best_lab(*sources, measures=None):
    """Reconcile the lab sources into one current value per measure.

    Both sources are laboratories: WaterGuru analyses a mailed-in sample,
    Leslie's runs a bench photometer on one carried into the store. Neither is
    the junior partner, so the rule is not "prefer the better instrument" — it is
    simply MOST RECENT WINS, per measure. Calcium moves slowly and cyanuric acid
    barely at all, but alkalinity can shift 20 ppm in a week on one dose of acid,
    so a three-week-old number is a historical fact rather than a current one.

    What is NOT done is averaging. Where two labs disagree, the mean is a number
    neither of them measured, and it hides the one question worth asking: did the
    pool change, or did the labs?
    """
    out = {}
    for m in (measures or LAB_MEASURES):
        best = None
        # A source is one row, or a LIST of rows read newest-per-measure. A
        # WaterGuru lab row carries only what was measured at its time -- the
        # pod's cassette reports alkalinity, calcium and stabiliser on its own
        # clock while salt waits for a mailed sample -- so "the newest row" is
        # the wrong question: it hid every measure the newest row left blank.
        candidates = [(row, name) for src, name in sources
                      for row in (src if isinstance(src, list) else [src])]
        for src, name in candidates:
            v = num(src.get(m)) if src else None
            if v is None: continue
            d = src.get("measured", "")
            # Compared as TIMES, not as strings. The two sources do not store the
            # same shape: WaterGuru writes a UTC instant ("2026-08-14T20:52:32.662Z")
            # and Leslie's writes a bare local date ("2026-05-21"). Sorting those
            # lexicographically is only accidentally right -- a WaterGuru sample
            # at 02:00Z is the PREVIOUS evening locally, so against a Leslie's
            # test dated that next day the string compare picks WaterGuru and the
            # clock says Leslie's. "Most recent wins" then silently loses by up to
            # a day, on the reconciliation the whole two-labs rule rests on.
            # when() already normalises both flavours to local; an unparseable
            # date sorts last rather than winning.
            t = when(d)
            if best is None or (t is not None and
                                (best["_t"] is None or t > best["_t"])):
                best = {"value": v, "source": name, "measured": d, "_t": t}
        if best:
            best.pop("_t", None)
            out[m] = best
    return out

# The smallest gap in each measure that would actually change what you do about
# it. A percentage alone is not enough to call an instrument unreliable: copper
# reading 0.1 against 0.2 is a 50% gap and also one significant digit on a number
# where both answers mean the same thing — "traces, nothing to act on". Without
# this floor the table would report rounding as a change in the pool.
MATTERS = {"ta": 10, "ch": 25, "cya": 10, "salt": 200, "phosphates": 100,
           "copper": 0.3, "iron": 0.3, "saturation_index": 0.3, "tds": 300,
           "total_hardness": 25, "borate": 10,
           # Also used to compare TARGETS, where the daily measures matter too.
           "ph": 0.15, "free_cl": 0.5}

def disagreements(older, newer):
    """Every measure both labs report, with the change between them.

    Deliberately NOT called "error". Two labs a week apart differ for two reasons
    that this table cannot tell apart: the labs measure differently, or the pool
    actually moved. Alkalinity falling 95 to 73 over seven days is exactly what
    one dose of muriatic acid does to this pool — so the chemical log, not this
    table, is what settles it.
    """
    out = []
    for m in LAB_MEASURES:
        a, b = num((older or {}).get(m)), num((newer or {}).get(m))
        if a is None or b is None: continue
        scale = max(abs(a), abs(b), 1e-9)
        rel = abs(b - a) / scale
        out.append({"m": m, "a": a, "b": b, "diff": b - a, "rel": rel,
                    "material": rel > 0.2 and abs(b - a) >= MATTERS.get(m, 0)})
    out.sort(key=lambda d: (-d["material"], -d["rel"]))
    return out

def lab_history(*sources):
    """Every lab measurement from every source, as one time series per measure.

    Merged for plotting but tagged by source, so a reader can see whether a jump
    is one lab disagreeing with another or the same lab watching the pool change.
    """
    series = {}
    for rowset, name in sources:
        for r in rowset:
            d = r.get("measured", "")
            if not d: continue
            for m in LAB_MEASURES:
                v = num(r.get(m))
                if v is None: continue
                series.setdefault(m, []).append({"d": d, "v": v, "src": name})
    for m in series:
        series[m].sort(key=lambda p: p["d"])
    return series

# How far ahead of us a timestamp may sit before it is a fault rather than a
# clock. The Pi, the server and two vendor APIs each keep their own time; five
# minutes is the tolerance save_reading() and the dose log already use, and this
# is that same decision in the one place every reader can see it.
CLOCK_SKEW = dt.timedelta(minutes=5)

def is_future(iso):
    """Is this timestamp implausibly ahead of now? Absent/unparseable is not."""
    d = when(iso)
    return bool(d) and d > dt.datetime.now() + CLOCK_SKEW

def ago(iso):
    """A gap in words. Resolves below a day, because the collectors are judged
    on hours: a sampler that last ran nine hours ago is a fault, and calling
    that "today" reads as though nothing is wrong.

    A GAP IN THE FUTURE IS NOT FRESHNESS. `secs` is negative for a timestamp
    ahead of now, and every branch below tested an upper bound only — so a row
    dated next year, or next century, read "just now". That is not cosmetic:
    collector_health() and the watchdog judge staleness on this same arithmetic,
    so ONE future-dated row made a dead collector look current, and bin/watch
    sent a RECOVERED all-clear for a sampler that had not returned data in a
    day. It then stayed quiet for as long as the bad timestamp stayed ahead.

    The "is this in the future" fact existed in exactly one place — the hand
    entry form, which refuses it — and in none of the three that share this
    arithmetic and are described as unable to disagree. They agreed on the
    wrong answer.
    """
    d = when(iso)
    if not d: return ""
    secs = (dt.datetime.now() - d).total_seconds()
    if secs < -CLOCK_SKEW.total_seconds():
        return "dated in the future"
    if secs < 90:            return "just now"
    if secs < 3600:          return f"{secs/60:.0f} min ago"
    if secs < 86400:
        h = secs / 3600
        return "1 hour ago" if h < 1.5 else f"{h:.0f} hours ago"
    days = secs / 86400
    return "1 day ago" if days < 2 else f"{days:.0f} days ago"

def stamp(iso):
    """When a reading was taken, as a date a reader can check against a test
    strip or a receipt: "Tue 10 Nov 08:14".

    ago() alone goes stale on a page built once and read for hours -- "3 hours
    ago" is true at render time and wrong by lunch. The date does not move.

    A DATE WITHOUT A TIME STAYS WITHOUT ONE. Leslie's results are stored as a
    bare date, which when() reads as midnight; printing "00:00" would invent a
    time nobody measured. The year is added only when it is not this one.
    """
    d = when(iso)
    if not d: return ""
    fmt = "%a %-d %b" + ("" if d.year == dt.datetime.now().year else " %Y")
    if "T" in iso or " " in iso.strip():
        fmt += " %H:%M"
    return d.strftime(fmt)

def tested(iso):
    """stamp() and ago() together, for the action cards' `src`:
    "tested Tue 10 Nov 08:14 (3 hours ago)"."""
    s = stamp(iso)
    return f"tested {s} ({ago(iso)})" if s else ""

# EVERY MEASURE, not only the ones a lab chart draws. The three the pod reads
# daily were absent, so anything that looked a name up for them got the column
# key back -- "free_cl" where the rest of the page says "Free chlorine". The
# page itself never noticed because it writes those three as literals in the
# six places it needs them, which is the same fact in seven spellings.
MEASURE_NAMES = {"ph": "pH", "free_cl": "Free chlorine", "total_cl": "Total chlorine",
                 "ta": "Alkalinity", "ch": "Calcium", "cya": "Cyanuric acid",
                 "salt": "Salt", "phosphates": "Phosphates", "copper": "Copper",
                 "iron": "Iron", "saturation_index": "Saturation index",
                 "tds": "TDS", "total_hardness": "Total hardness", "borate": "Borate"}

# ------------------------------------------------------------ collector health
# How stale each source may get before silence is more likely than quiet.
# One set of thresholds, used by both the dashboard warning and the notifier,
# so the two can never disagree about whether a source has stopped.
#
# The pod measures once a day and the pull runs at 14:00, so 36 hours means one
# missed day raises it and a pull that merely runs late does not. The sampler
# runs every 15 minutes, so two hours is eight consecutive misses. Leslie's only
# updates when a sample is carried into a store, which is why its threshold is
# long enough to be effectively informational.
#
# Weather is measured on the DATE of its newest day, which is yesterday at
# best, so a daily pull that is working always looks a day old; four days is
# two missed runs on top of that. Informational, like Leslie's: a gap closes
# itself on the next run that works, because the archive is asked for every
# day that has no archive row — nothing is lost by the silence, only delayed.
STALE_AFTER = {"sample": dt.timedelta(hours=2),
               "waterguru": dt.timedelta(hours=36),
               "leslies": dt.timedelta(days=75),
               "weather": dt.timedelta(days=4)}

# WaterGuru reports GREEN / YELLOW / RED. Printing that verbatim put a
# COLOUR NAME where a status word belongs: a badge reading "yellow" in amber
# says the same thing twice and means neither. Worse, it is the one element on
# the page that is genuinely colour-alone — the word adds no information a
# colourblind reader could use.
OVERALL_WORD = {"green": "all good", "ok": "all good", "yellow": "needs attention",
                "red": "act now", "unknown": "no reading"}


def verdict_pill(latest, now=None):
    """The masthead's verdict: (class, word, title) from the newest pod test.

    IT IS THE POD'S WORD, SO IT SAYS SO, AND IT EXPIRES. The pill said "all
    good" with no source, the source lived in a title= that no phone shows,
    and a verdict from a pod that stopped reporting a week ago went on saying
    "all good" in green. Past the WaterGuru staleness threshold the pill gives
    the reading's age, in grey, instead of its verdict.
    """
    status = (latest.get("status") or "").lower()
    if not status:
        return "unknown", OVERALL_WORD["unknown"], "No WaterGuru reading yet"
    measured = when(latest.get("measured")) if latest.get("measured") else None
    if measured is None or (now or dt.datetime.now()) - measured > STALE_AFTER["waterguru"]:
        age = ago(latest.get("measured")) if measured else "of unknown age"
        return ("unknown", f"pod reading {age}",
                f"WaterGuru's last verdict was {status.upper()}, "
                "too long ago to stand as current")
    return (status, f"pod: {OVERALL_WORD.get(status, status)}",
            f"WaterGuru's own verdict on its last test: {status.upper()}")


# Which collectors need a credential before they can run at all, and the vault
# service each one asks for. The Pi's agent needs none — it is pushed to, not
# pulled from — so it is absent here on purpose and `_source_configured` says
# "cannot tell" for it rather than guessing.
NEEDS_CREDENTIAL = {"waterguru": "waterguru", "leslies": "leslies"}


def _source_configured(key):
    """True / False / None — has this collector been given what it needs?

    None means the question does not apply or could not be answered, and the
    caller must then say nothing about configuration rather than assume either
    way. A vault that cannot be read is exactly that case: reporting "not set
    up" because the store is corrupt would send somebody to re-enter
    credentials that are already there.
    """
    service = NEEDS_CREDENTIAL.get(key)
    if not service:
        return None
    try:
        from . import vault
        st = vault.status()
        if isinstance(st, dict) and st.get("error"):
            return None                      # unreadable, not unconfigured
        entry = (st.get("services") or {}).get(service) if isinstance(st, dict) else None
        if entry is None:
            return None
        return bool(entry.get("stored") or entry.get("legacy_file"))
    except Exception:                        # noqa: BLE001
        return None


def collector_health(samples, readings, leslies, weather=None):
    # The fix texts are the same on every install: a standalone server keeps
    # its logins in the store the Settings form writes, as the Azure one keeps
    # them in Key Vault, so "~/.waterguru" was right on neither.
    # WEATHER IS JUDGED ONLY WHEN IT IS SET UP, and only ever as information.
    # It is optional context for a fit, not a reading anything acts on, so an
    # install without coordinates hears nothing about it here (the Collection
    # card says "not set up"), and one with them is never told to FIX it from
    # Home: actions() shows warn and missing, and a weather gap is neither.
    from . import weather as _wx
    _wx_on = weather is not None and _wx.configured(CFG)

    """Say when a source has stopped, because stale data looks exactly like
    current data on a dashboard.

    Every number on this page is timestamped, but a reader scanning tiles sees
    values, not dates — so a collector that died three weeks ago presents as a
    calm, healthy pool. That failure is silent by construction and has to be
    surfaced deliberately.
    """
    now = dt.datetime.now()
    out = []
    for key, rowset, field, label, fix in (
        ("sample",    samples,  "ts",       "Pool controller",
         # The fix text has to name something reachable on THIS machine. On
         # the server the AqualinkD address on Settings is disabled and labelled
         # "Not used on this server", and ~/.waterguru does not exist -- the
         # credential is in Key Vault or in the store the Settings form writes.
         # So the one screen whose job is to say what to do sent the owner to a
         # field the same product calls inert, and to a file path that is
         # neither in use nor settable anywhere in the UI.
         #
         # And a fresh install has no agent at all: the old fallback sent its
         # owner to "the address on Settings", a field that no longer exists
         # since the server stopped polling the panel itself.
         "Check the Pi's agent is installed and connected: on the Pi, "
         "sudo ./deploy/install-pi.sh installs it with this server's agent "
         "token, and journalctl -u poolhound-agent says why it is not "
         "reaching this server."),
        ("waterguru", readings, "measured", "WaterGuru pod",
         "Check the pod has battery and signal, and that the WaterGuru login "
         "under Settings, Logins is current."),
        ("leslies",   leslies,  "measured", "Leslie's lab",
         "Nothing is broken — this only updates when a sample is taken in."),
    ) + ((("weather", weather, "date", "Weather",
           "See the Weather card on Collection. A gap fills itself in on the "
           "next run that works — every day without an archive row is asked "
           "for again."),) if _wx_on else ()):
        # A ROW DATED IN THE FUTURE CANNOT BE THE LAST THING WE RECEIVED.
        #
        # `last` was max() over every parsed timestamp, so one future-dated row
        # became the newest — and `now - last` is then NEGATIVE, which is never
        # greater than STALE_AFTER, so the source silently dropped out of this
        # list entirely. Measured: a dead sampler warned "last returned data
        # 1 day ago"; append one row dated a year ahead and bin/watch printed
        # RECOVERED for the same dead sampler, then stayed quiet for as long as
        # the bad timestamp stayed ahead of now.
        #
        # Excluded from the freshness question, and reported as its own fault,
        # because a collector writing timestamps we cannot have received is a
        # real problem — a clock wrong on the Pi, or a vendor returning
        # nonsense — and silently dropping the row would hide it the way the
        # negative gap did.
        ahead = [d for r in rowset
                 if (d := when(r.get(field))) and d > now + CLOCK_SKEW]
        ds = [d for r in rowset
              if (d := when(r.get(field))) and d <= now + CLOCK_SKEW]
        last = max(ds) if ds else None
        if ahead:
            out.append({"key": key + "-future", "label": label, "state": "warn",
                        "text": f"has {len(ahead)} reading(s) dated in the future "
                                f"(newest {max(ahead):%Y-%m-%d %H:%M}) — a clock is "
                                f"wrong somewhere, and they are not counted as fresh",
                        "fix": "Check the clock on the machine that wrote them."})
        if last is None:
            # "BROKEN" AND "NEVER SET UP" ARE DIFFERENT PROBLEMS.
            #
            # This decided a source was broken purely from "no rows in its
            # CSV", so an install with no WaterGuru account was told to check a
            # pod's battery and signal, and a credential file it was never
            # asked to create. On a drop-kit install three of the four
            # top-priority items were about services the owner does not have
            # and never will — and the very same page, in Settings, correctly
            # reported "Missing — no credentials — this source cannot run".
            # Two panels, one fact, opposite answers.
            configured = _source_configured(key)
            if configured is False:
                out.append({"key": key, "label": label, "state": "info",
                            "text": "is not set up",
                            "fix": f"Add the {label} login on Settings if you "
                                   f"have one. If you do not, nothing here is "
                                   f"wrong and this is the only place it will "
                                   f"be mentioned."})
            else:
                out.append({"key": key, "label": label,
                            "state": "info" if key == "weather" else "missing",
                            "text": "has never returned anything", "fix": fix})
        elif now - last > STALE_AFTER[key]:
            out.append({"key": key, "label": label,
                        "state": "warn" if key not in ("leslies", "weather") else "info",
                        "text": f"last returned data {ago(last.isoformat())}",
                        "fix": fix})
    return out

def weather_by_day(rs=None, today=None):
    """Daily weather keyed by the pool's calendar date: {"2026-10-08": {...}}.

    THE LOADER THE FIT WILL READ, and here because render.py owns the loaders:
    a Home row and a coefficient fit must not be able to disagree about how
    much sun fell on a day. Each value is a float or None — absent is absent,
    never zero, for the reason num() gives: a missing rain figure averaged in
    as 0 is a dry day nobody observed. Each day also carries `source` (archive
    or forecast) and `carried`, the fields filled from a superseded row, so a
    consumer can weigh a provisional figure as one.

    A day that has not ENDED is not a day. weather.py never writes one, and
    this refuses one anyway, because a reader is the last place a row can be
    stopped before something treats half an afternoon's sun as a day's.
    """
    from . import weather as _wx
    rs = rows(_wx.FILE) if rs is None else rs
    today = today or _wx.today_local()
    out = {}
    for r in rs:
        try:
            d = dt.date.fromisoformat((r.get("date") or "").strip())
        except ValueError:
            continue
        if d >= today:
            continue
        day = {m: num(r.get(m)) for m in _wx.MEASURES}
        day["source"] = (r.get("source") or "").strip()
        day["carried"] = (r.get("carried") or "").strip()
        out[d.isoformat()] = day
    return out


def _wx_configured():
    from . import weather as _w
    try:
        return _w.configured(CFG)
    except Exception:                                    # noqa: BLE001
        return False


def weather_line(day):
    """One ended day's weather as the short text a Home day row carries.

    Text, not a fourth colour: the series palette is validated as a set of
    three. Sun as the day's shortwave energy, because that is the measure the
    fit separates from heat; rain only when there was any; the air's high and
    low. "provisional" where the figures are the forecast model's rather than
    the archive's, so a number that may yet be revised says so.
    """
    if not day:
        return ""
    bits = []
    if day.get("sun_mj_m2") is not None:
        bits.append(f"sun {day['sun_mj_m2']:.0f} MJ/m²")
    if day.get("precip_in"):
        bits.append(f"rain {day['precip_in']:.2f} in")
    hi, lo = day.get("air_max_f"), day.get("air_min_f")
    if hi is not None and lo is not None:
        bits.append(f"air {hi:.0f}/{lo:.0f}°")
    if bits and day.get("source") == "forecast":
        bits.append("provisional")
    return " · ".join(bits)


def trajectory(readings, samples, measure="free_cl", min_points=4):
    """Where a measure is heading, and when it gets there.

    A pool does not respond to a change in cell output the way a dimmer responds
    to a switch. Production is constant and loss is proportional to how much is
    there, so after any adjustment the level decays towards a new equilibrium:

        d(FC)/dt = P - k*FC     ->     settles at P/k

    Fitting P and k from consecutive readings turns "it is still falling" into a
    number and a date, which is the difference between waiting on purpose and
    waiting because nobody knows.

    The reason this matters more than it sounds: the natural move four days into
    a change is to make another one. Doing that stacks a second adjustment on an
    unconverged first, so neither can be attributed afterwards and the usual
    result is overshoot in the other direction.
    """
    rows_, seen = [], set()
    for r in sorted(readings, key=lambda r: r.get("measured", "")):
        k = (r.get("measured") or "")[:16]
        v = num(r.get(measure))
        d = when(r.get("measured"))
        if k and k not in seen and v is not None and d:
            seen.add(k); rows_.append((d, v))
    if len(rows_) < min_points:
        return None

    # Consecutive daily deltas against the midpoint value they apply to.
    pts = []
    for i in range(len(rows_) - 1):
        dt_days = (rows_[i + 1][0] - rows_[i][0]).total_seconds() / 86400.0
        if not (0.5 <= dt_days <= 2.5):
            continue
        pts.append(((rows_[i][1] + rows_[i + 1][1]) / 2,
                    (rows_[i + 1][1] - rows_[i][1]) / dt_days))
    # The first step after an adjustment is a transient, not part of the decay.
    pts = pts[1:]
    if len(pts) < 2:
        return None

    n = len(pts)
    sx = sum(a for a, _ in pts); sy = sum(b for _, b in pts)
    sxx = sum(a * a for a, _ in pts); sxy = sum(a * b for a, b in pts)
    den = n * sxx - sx * sx
    if abs(den) < 1e-9:
        return None
    slope = (n * sxy - sx * sy) / den
    k_loss = -slope
    prod = (sy - slope * sx) / n
    if k_loss <= 0.01:
        return None                      # not decaying towards anything

    # Production scales with pump runtime, and this pool's has been moving. The
    # fit averages whatever the runtime was across its window, so projecting
    # forward on that average is wrong whenever the schedule has changed —
    # which is exactly when someone is most likely to be asking.
    hours = {}
    for s in samples:
        d = (s.get("ts") or "")[:10]
        if d and s.get("pump") == "1":
            hours[d] = hours.get(d, 0) + 0.25
    # THE NEWEST SAMPLED DAY HAS NOT FINISHED, and counting its hours-so-far as
    # a day's runtime is how this told the page the opposite of the truth. Cron
    # renders every six hours, so most renders land mid-afternoon: at 14:10 the
    # day held 4.75 h against a 7.29 h average, the ratio came out 0.65, and
    # equilibrium_adjusted read 2.86 ppm -- under a 2.9 target -- while the same
    # pool at its last COMPLETE day (6.50 h) was settling towards 3.66. The
    # Power card then offered to give back runtime that was never spare, and an
    # owner reading it would have left a cell that is over-producing alone.
    #
    # Prorating the partial day by elapsed clock is worse, not better: the pump
    # runs in a block rather than uniformly, so 4.75 h seen by 14:10 scales up
    # to 8 h and overstates it in the other direction. The data itself says
    # which days are finished -- any day before the newest one sampled -- so the
    # partial day is dropped from BOTH statistics rather than estimated. It
    # rejoins the window tomorrow, whole.
    partial = max(((s.get("ts") or "")[:10] for s in samples), default="")
    window = [(d.strftime("%Y-%m-%d"), hours.get(d.strftime("%Y-%m-%d"), 0.0))
              for d, _ in rows_]
    window = [h for day, h in window if h > 0 and day != partial]
    ratio, recent, avg = 1.0, None, None
    if len(window) >= 2:
        avg = sum(window) / len(window)
        recent = window[-1]
        if avg > 0:
            ratio = recent / avg

    cur = rows_[-1][1]
    eq = prod / k_loss
    eq_adj = (prod * ratio) / k_loss
    out = {"current": cur, "k": k_loss, "production": prod,
           "equilibrium": eq, "equilibrium_adjusted": eq_adj,
           "pump_avg_h": avg, "pump_recent_h": recent, "pump_ratio": ratio,
           "project": []}
    for d in (2, 4, 7, 14):
        out["project"].append((d, eq_adj + (cur - eq_adj) * math.exp(-k_loss * d)))
    return out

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

def current_saturation(samples=None, now=None):
    """The saturation report for THIS pool, from render's own loaders.

    The one door. Pool chemistry and the assistant call this; build() calls it
    with the samples it already read. Same reconciliation, same source names,
    same answer -- a second assembly of "which calcium" is the defect this
    project keeps finding.
    """
    lab, les, man = rows("lab.csv"), rows("leslies.csv"), rows("manual.csv")
    ph_ = newest(les)
    LAB = best_lab((lab, "WaterGuru lab"), (ph_, "Leslie's"), (man, "By hand"))
    DAILY = best_lab((newest(rows("readings.csv")), "WaterGuru pod"),
                     (lab, "WaterGuru lab"), (ph_, "Leslie's"), (man, "By hand"),
                     measures=DAILY_MEASURES)
    return saturation(LAB, DAILY,
                      rows("samples.csv") if samples is None else samples,
                      reported=_sat_reported(les, lab, man),
                      shares=POOL.get("spa_shares_water"), now=now)

def _sat_reported(leslies, lab, manual):
    """Each source's newest row that CARRIES an index -- not its newest row.

    A Leslie's visit that skipped the index would otherwise hide the one it
    reported a week earlier, and "the lab has not said" is a different fact
    from "the lab said, last time".
    """
    def has(rs):
        return newest([r for r in rs if num(r.get("saturation_index")) is not None])
    return ((has(leslies), "Leslie's"), (has(lab), "WaterGuru lab"),
            (has(manual), "By hand"))

# ---------------------------------------------------------------------- actions
def actions(LAB, latest, TG, chems, health, gallons, acid_pct, traj=None,
            DAILY=None, public=False, sat=None):
    """Turn the state of the water into a ranked list of things to do.

    A dashboard that only reports leaves the reader to do the chemistry, which
    is the work this project exists to remove. Each item therefore carries the
    dose, computed for this pool, not just the observation.

    Ordering is by consequence, not by how far a number sits outside its band.
    Aggressive water dissolves plaster continuously and permanently; a high pH
    is a loss of sanitiser effectiveness that reverses the moment it is
    corrected. Sorting by percentage-out-of-range would put them the wrong way
    round.
    """
    from . import chemicals as CH
    out = []

    def liquid(floz):
        """A liquid dose in both units the jug and the measuring cup carry:
        "48 fl oz (0.38 gal)". Quarts were dropped -- nothing on a muriatic
        acid or bleach label is marked in them."""
        return f"{floz:.0f} fl oz ({floz/128:.2f} gal)"

    def dose(chem, target_effect, key):
        """How much of `chem` produces `target_effect` on `key`, in whole units
        someone can actually pour.

        Through chemicals.amount_for, and WITH the measured alkalinity. These
        cards carry the most prominent dose figure in the product — "Bring pH
        down: 48 fl oz (0.38 gal)" is what somebody acts on — and they were computing it at
        the 90 default like the copy in chemistry.py was.
        """
        # No volume, no dose. Every figure here multiplies through `gallons`,
        # so an install that has not been told how big the pool is must get no
        # number rather than a number about a notional 15,000-gallon pool. The
        # caller turns a None into an absent dose line, not into the string
        # "None".
        if gallons is None:
            return None
        c = CH.CHEMICALS[chem]
        base = CH.amount_for(chem, key, target_effect, gallons,
                             c["default_pct"], ta_now)
        if base is None:
            return None
        if c["phase"] == "liquid":
            return liquid(base)
        return f"{base:.1f} lb" if base >= 1 else f"{base*16:.0f} oz"

    def dose_line(chem, target_effect, key, of):
        """The whole "45 fl oz (0.35 gal) of 31.45% muriatic acid" line, or nothing at all.

        Every call site used to interpolate dose() into an f-string, so a dose
        that could not be computed rendered as the literal text "None of 77%
        calcium chloride" on the most prominent card in the product. An absent
        dose is an empty string, which the cards already handle — two of them
        pass dose="" deliberately.
        """
        amt = dose(chem, target_effect, key)
        return f"{amt} of {of}" if amt else ""

    ch  = LAB.get("ch", {}).get("value")
    ta  = LAB.get("ta", {}).get("value")
    ta_now = ta if ta else 90.0          # what the acid figures scale against
    cya = LAB.get("cya", {}).get("value")
    salt = LAB.get("salt", {}).get("value")
    # From the reconciliation, not from the pod alone. Reading `latest` here is
    # what left "What to do next" with no acid dose and no chlorine dose on an
    # install whose owner had typed both numbers in by hand that morning.
    DAILY = DAILY or {}
    ph  = (DAILY.get("ph") or {}).get("value")
    fc  = (DAILY.get("free_cl") or {}).get("value")
    if ph is None: ph = num(latest.get("ph"))
    if fc is None: fc = num(latest.get("free_cl"))

    def prov(*keys):
        """Which reading an item rests on, and how old it is.

        render.py:211's own docstring says "a reader scanning tiles sees values,
        not dates" — the tiles were given provenance for exactly that reason and
        the action cards, which are the things somebody actually acts on, were
        not. The top card can prescribe 19 lb of calcium chloride off a lab
        result three weeks old, and STALE_AFTER for Leslie's is 75 days, so no
        warning fires for another seven weeks.
        """
        bits = []
        for k in keys:
            e = LAB.get(k) or {}
            if e.get("measured"):
                age = tested(e["measured"])       # tested() takes the ISO string
                bits.append(f"{e.get('source', 'lab')} {age}".strip())
        return " · ".join(dict.fromkeys(bits))

    def prov_pod(*also):
        """Provenance for an item resting on the pod reading (pH, free chlorine),
        plus any lab measures it is judged against."""
        # Name the source that actually supplied the number. This said
        # "WaterGuru pod" unconditionally, so an action resting on a test-kit
        # reading was attributed to a pod the install may not even have.
        e = (DAILY.get("free_cl") or DAILY.get("ph") or {})
        raw = e.get("measured") or latest.get("measured") or latest.get("fetched") or ""
        src = e.get("source") or "WaterGuru pod"
        age = tested(raw)
        bits = [f"{src} {age}".strip()] if age else []
        extra = prov(*also)
        if extra:
            bits.append(extra)
        return " · ".join(bits)

    # THE SATURATION INDEX, computed at the water's own temperature. It is the
    # quantity the calcium item below is really about -- "water short of
    # calcium takes it from the plaster" is a statement about the index -- so
    # where it is known it is what decides, and where it is not the cards say
    # what they always said. sat is current_saturation()'s report.
    sat = sat or {}
    s_now = ((sat.get("now") or {}).get("result") or {}).get("lsi")
    s_temp = (sat.get("now") or {}).get("temp_f")
    s_cold = ((sat.get("coldest") or {}).get("result") or {}).get("lsi")
    s_spa = ((sat.get("spa") or {}).get("result") or {}).get("lsi")
    LO, HI = CH.LSI_BALANCED

    def lsi_at_ph(target_ph):
        """The index at today's water temperature if pH were `target_ph`."""
        if s_now is None:
            return None
        ins = sat["inputs"]
        r = CH.saturation_index(target_ph, s_temp, ins["ch"]["value"],
                                ins["ta"]["value"],
                                ins["cya"]["value"] if ins.get("cya") else None,
                                sat.get("tds"))
        return r["lsi"] if r else None

    # 1. Calcium. Low calcium is the only item here that does permanent damage.
    ca_card = None
    if ch is not None and ch < TG["ch"][0]:
        need = TG["ch"][1] - ch
        ca_card = dict(pri="do", measure="ch", title="Raise calcium hardness",
            detail=f"{ch:.0f} ppm against a target of {TG['ch'][0]:.0f}–{TG['ch'][2]:.0f}. "
                   f"Water short of calcium takes it from the plaster and the grout, and "
                   f"that damage does not reverse when the number is fixed.",
            dose=dose_line('calcium', need, 'ch', '77% calcium chloride'),
            src=prov("ch"),
            note="Dissolve in a bucket first — it gets hot. Re-test in a week.")
        if s_now is not None:
            ca_card["detail"] += (
                f" Computed at the water's {s_temp:.0f}°F, the saturation index is "
                f"<b>{s_now:+.2f}</b>"
                + (" — aggressive, so that is happening now." if s_now < LO else
                   f", inside the balanced band for the moment — but it is calcium "
                   f"that holds it there, not pH." ))
            ca_card["src"] = saturation_sources(sat)
        out.append(ca_card)

    # 1b. THE INDEX ITSELF IS AGGRESSIVE, with calcium inside its band. Same
    # consequence as item 1 -- plaster dissolving, permanently -- so it sits
    # beside it, above anything that reverses when corrected. It carries no
    # dose of its own: which lever to pull depends on which term is low, and
    # the cards for pH and alkalinity below already carry those doses.
    if ca_card is None and s_now is not None and s_now < LO:
        terms = []
        if ph is not None and ph < TG["ph"][0]:
            terms.append(f"pH {ph:.2f} is under its band")
        if ta is not None and ta < TG["ta"][0]:
            terms.append(f"alkalinity {ta:.0f} is under its band")
        if ch is not None and ch < TG["ch"][1]:
            terms.append(f"calcium {ch:.0f} is below the {TG['ch'][1]:.0f} aimed for")
        out.append(dict(pri="do", title="The water is aggressive to plaster",
            detail=(f"The saturation index, computed from these readings at the water's "
                    f"{s_temp:.0f}°F, is <b>{s_now:+.2f}</b> — below {LO:+.1f}, where "
                    f"water takes calcium out of plaster and grout rather than "
                    f"leaving it there. "
                    + ("It is low because " + "; ".join(terms) + "."
                       if terms else
                       "No single reading is out of its band; it is their "
                       "combination at this temperature.")),
            dose="", src=saturation_sources(sat),
            note=("Calcium is the lever that stays put; pH is the one that drifts "
                  "back. Raise whichever term above is low, and re-test.")))

    # 2. pH. Costs sanitiser effectiveness every hour it sits high.
    if ph is not None and ph > TG["ph"][2]:
        need = ph - TG["ph"][1]
        floz = (None if gallons is None else
                CH.amount_for("acid", "ph", -need, gallons, acid_pct, ta_now))
        if floz is None:
            amt = ""
        else:
            amt = liquid(abs(floz))
        # WHERE THE ACID LANDS THE INDEX. Lowering pH lowers the saturation
        # index one-for-one, and on a pool whose calcium is only just holding
        # it up the dose this card prescribes is the one that tips the water
        # aggressive. The dose does not change -- chlorine still needs it --
        # but the reader is told what it costs, and what makes room for it.
        lands = lsi_at_ph(TG["ph"][1])
        cost = ""
        if lands is not None and lands < LO:
            cost = (f" At {TG['ph'][1]:.1f} and the water's {s_temp:.0f}°F the saturation "
                    f"index would be <b>{lands:+.2f}</b> — aggressive to plaster — so "
                    f"this pool cannot hold that pH without more calcium to make room.")
        out.append(dict(pri="do", measure="ph", title="Bring pH down",
            src=prov_pod() if not cost else prov_pod() + " · " + saturation_sources(sat),
            detail=f"{ph:.2f} against a target of {TG['ph'][1]:.1f}. At this pH only about "
                   f"{hocl_fraction(ph):.0f}% of the free chlorine is in the active form, "
                   f"against {hocl_fraction(7.4):.0f}% at 7.4 — the same chlorine, mostly "
                   f"switched off." + cost,
            dose=f"{amt} of {acid_pct:g}% muriatic acid" if amt else "",
            note="Pour slowly over a return with the pump running, never into the skimmer."
                 + ("" if public else " Log it on the Chemicals tab.")))
    elif ph is not None and ph < TG["ph"][0]:
        # "Makes the water aggressive" was asserted with nothing consulted. It
        # is a claim about the saturation index, and where the index is known
        # the card says what it actually is -- including when the calcium is
        # holding it up and the claim would have been false.
        if s_now is None:
            low_says = "Low pH with this pool's calcium makes the water aggressive to plaster."
        elif s_now < LO:
            low_says = (f"At the water's {s_temp:.0f}°F that puts the saturation index at "
                        f"<b>{s_now:+.2f}</b> — aggressive to plaster.")
        else:
            low_says = (f"At the water's {s_temp:.0f}°F the saturation index is still "
                        f"{s_now:+.2f}, inside the balanced band — the calcium is "
                        f"holding it up, so the plaster is not paying for this yet.")
        out.append(dict(pri="watch", measure="ph", title="pH is below target",
            src=prov_pod() if s_now is None else saturation_sources(sat),
            detail=f"{ph:.2f} against {TG['ph'][0]:.1f}–{TG['ph'][2]:.1f}. " + low_says,
            dose="", note="Aerate rather than dose — the spillover raises pH on its own."))

    # 3. Free chlorine, judged against CYA rather than a fixed band.
    if fc is not None and fc < TG["free_cl"][0]:
        need = TG["free_cl"][1] - fc
        out.append(dict(pri="do", measure="free_cl", title="Free chlorine is low",
            src=prov_pod("cya"),
            detail=f"{fc:.1f} ppm against {TG['free_cl'][0]:.1f}–{TG['free_cl'][2]:.1f}, "
                   f"which is set by cyanuric acid at {cya:.0f} ppm." if cya else
                   f"{fc:.1f} ppm against {TG['free_cl'][0]:.1f}–{TG['free_cl'][2]:.1f}.",
            dose=dose_line('chlorine', need, 'free_cl', '12.5% liquid chlorine'),
            note="Or raise the cell output — the lasting fix is the dial, not the jug."))
    elif fc is not None and fc > TG["free_cl"][2]:
        st, _ = verdict(fc, TG["free_cl"], "free_cl")
        if st == "high":
            out.append(dict(pri="do", title="Free chlorine is too high",
            src=prov_pod("cya"),
                detail=f"{fc:.1f} ppm, far above the {TG['free_cl'][2]:.1f} this pool needs "
                       f"at cyanuric acid {cya:.0f}. At this level it bleaches swimwear and "
                       f"liners." if cya else f"{fc:.1f} ppm.",
                dose="", note="Turn the cell right down and let it fall before swimming."))
        else:
            detail = (f"{fc:.1f} ppm against a target ceiling of {TG['free_cl'][2]:.1f}. "
                      f"Nothing is going wrong — this is surplus, not excess, and the only "
                      f"cost is a cell working harder than it has to.")
            note = "Turn the cell down a step and re-read in two days."
            if traj and traj["equilibrium_adjusted"] < fc - 0.15:
                soon = next((v for d, v in traj["project"] if d == 4), None)
                inband = next((d for d, v in traj["project"]
                               if v <= TG["free_cl"][2]), None)
                detail += (f" It is already falling towards about "
                           f"<b>{traj['equilibrium_adjusted']:.1f} ppm</b> at the current "
                           f"runtime, losing {traj['k']*100:.0f}% of the gap each day"
                           + (f", so roughly {soon:.1f} in four days" if soon else "")
                           + (f" and inside the band within about {inband} days"
                              if inband else "") + ".")
                note = ("Wait rather than adjust again. A second change now lands on top of "
                        "one that has not finished, and then neither can be credited with "
                        "what happened — the usual result is overshooting the other way.")
                if traj.get("pump_ratio") and abs(traj["pump_ratio"] - 1) > 0.2:
                    note += (f" Note the pump has been running "
                             f"{traj['pump_recent_h']:.1f} h against an average of "
                             f"{traj['pump_avg_h']:.1f} h over these readings; runtime moves "
                             f"chlorine production more than the dial does, so settle that "
                             f"first.")
            out.append(dict(pri="watch", title="More chlorine than the pool needs",
            src=prov_pod("cya"),
                detail=detail, dose="", note=note))

    # 4. Alkalinity and salt, both slow and both cheap to correct.
    if ta is not None and ta < TG["ta"][0]:
        out.append(dict(pri="watch", measure="ta", title="Alkalinity is low",
            src=prov("ta"),
            detail=f"{ta:.0f} ppm against {TG['ta'][0]:.0f}–{TG['ta'][2]:.0f}. Low alkalinity "
                   f"does not slow the pH climb so much as make it erratic.",
            dose=dose_line('bicarb', TG['ta'][1] - ta, 'ta', 'sodium bicarbonate'),
            note=""))
    if salt is not None and salt < TG["salt"][0]:
        out.append(dict(pri="watch", measure="salt", title="Salt is low",
            src=prov("salt"),
            detail=f"{salt:.0f} ppm against {TG['salt'][0]:.0f}–{TG['salt'][2]:.0f}. Below "
                   f"range the cell throttles back or stops.",
            dose=dose_line('salt', TG['salt'][1] - salt, 'salt', 'pool salt'),
            note="Brush it off the floor and run the pump a day before re-testing."))

    # 4b. The index somewhere other than today's pool. Watch items: nothing is
    # being damaged at this moment, and each names the temperature it is
    # about, because the same water is balanced at one and not at another.
    if s_now is not None and s_now > HI:
        out.append(dict(pri="watch", title="The water is inclined to scale",
            detail=(f"The saturation index at the water's {s_temp:.0f}°F is "
                    f"<b>{s_now:+.2f}</b>, above {HI:+.1f}. Scale forms first on the "
                    f"salt cell plates, where it cuts chlorine output, and on the "
                    f"hottest surface the water touches."),
            dose="", src=saturation_sources(sat),
            note="pH is the lever: nothing but replacing water takes calcium out."))
    elif (s_spa is not None and s_spa > HI and (s_now is None or s_now <= HI)):
        sp = sat["spa"]
        out.append(dict(pri="watch", title="The heated spa is inclined to scale",
            detail=(f"The same water at the spa's {sp['temp_f']:.0f}°F "
                    f"{'setpoint' if sp['kind'] == 'setpoint' else 'reading'} gives a "
                    f"saturation index of <b>{s_spa:+.2f}</b>, above {HI:+.1f}. Warm "
                    f"water holds less calcium carbonate, and it comes out of solution "
                    f"on the heater's exchanger first — the most expensive surface "
                    f"in the system to descale."
                    + ("" if sp.get("shares") is True else
                       " This assumes the spa shares the pool's water; if it is "
                       "filled separately, these readings are not its readings.")),
            dose="", src=saturation_sources(sat),
            note="Holding pH at the low end of its band is what buys the spa room."))
    if s_cold is not None and s_now is not None and s_cold < LO <= s_now:
        cd = sat["coldest"]
        out.append(dict(pri="watch", title="Cold water turns this pool aggressive",
            detail=(f"Balanced at the water's {s_temp:.0f}°F, but at {cd['temp_f']:.0f}°F — "
                    f"the coldest the water has been in the last {cd['days']} days, "
                    f"{cd['age']} — the same readings give <b>{s_cold:+.2f}</b>. "
                    f"Colder water holds more calcium carbonate before it is "
                    f"saturated, so it goes looking for some in the plaster; winter is "
                    f"when this happens, and colder nights will push it further."),
            dose="", src=saturation_sources(sat),
            note="Raise calcium before the cold rather than pH during it."))

    # 5. WHAT THE POD IS COMPLAINING ABOUT, IN THIS PAGE'S OWN VOICE.
    #
    # The vendor's alert string was printed raw as the first thing on Home: 450
    # characters in which eight of ten clauses were the same complaint restated
    # per analyte ("Total Alkalinity measurement outdated", "Calcium Hardness
    # measurement outdated", …), two were things this page says far better
    # twenty lines below with the actual numbers, and exactly one — "Replace
    # Cassette soon" — was a dated, money-costing action with a consumable
    # behind it. That one never reached "What to do next" at all, so the only
    # item on the page with a part to buy was the one the action list ignored.
    #
    # Undifferentiated vendor text placed above the thing that replaces it is
    # the product arguing against itself. Parsed here: the consumable becomes an
    # action, the N "outdated" clauses collapse into one action naming them, and
    # a clause that merely restates a measure this page already judges is
    # dropped, because the tile beside it carries the number and the target.
    # The raw string still ships, below the actions, in the pod's own words.
    # ESCAPED AT THE BOUNDARY. `detail` is interpolated into the page WITHOUT
    # escaping, on purpose -- the author-written details carry <b> and friends --
    # so every clause of this string is untrusted text arriving at a sink that
    # trusts its input. It comes off a vendor API into readings.csv and then
    # straight onto the PUBLIC page: an alerts value of
    # `Replace cassette <img src=x onerror=...>` rendered as live markup, which
    # was demonstrated before this line existed. Escaping here rather than at
    # the sink keeps the deliberate markup in the hand-written details working.
    alert_clauses = [html.escape(a.strip()) for a in
                     str(latest.get("alerts") or "").split(";") if a.strip()]
    stale_measures, consumables, other_alerts = [], [], []
    # The measures this page states with a number, a target and a verdict.
    JUDGED = ("free chlorine", "ph", "total alkalinity", "alkalinity",
              "calcium hardness", "cyanuric acid", "salt", "saturation index",
              "phosphates", "copper", "iron")
    for a in alert_clauses:
        low = a.lower()
        if "outdated" in low:
            m = re.match(r"(.*?)\s+measurement outdated", a, re.I)
            stale_measures.append((m.group(1) if m else a).strip())
        elif "cassette" in low or "cartridge" in low or "replace" in low:
            consumables.append(a)
        elif any(low.startswith(j) for j in JUDGED):
            continue                    # the tiles say this with the number
        else:
            other_alerts.append(a)

    if consumables:
        out.append(dict(pri="do", title="The pod wants a new cassette",
            detail="The WaterGuru pod says: " + "; ".join(consumables) +
                   ". The cassette is what does the measuring, so when it runs "
                   "out the daily free-chlorine and pH readings on this page "
                   "stop — silently, looking exactly like a pool nobody tested.",
            dose="", src=prov_pod(), consumable="; ".join(consumables),
            note="Order it before it expires; there is no local way to refill one."))

    if stale_measures:
        n = len(stale_measures)
        out.append(dict(pri="watch",
            title=f"{n} lab measure{'' if n == 1 else 's'} the pod calls out of date",
            detail=f"The pod reports {', '.join(stale_measures).lower()} as measured "
                   f"too long ago to rely on. These are the ones no daily sensor "
                   f"covers — they come from a posted sample or a carried-in one — "
                   f"so they go stale unless somebody sends water somewhere.",
            dose="", src=prov_pod(),
            note="Post a WaterGuru sample, or carry one to Leslie's; either updates "
                 "all of them at once."))

    for a in other_alerts:
        out.append(dict(pri="watch", title="The pod reports something else",
            detail=f"WaterGuru says: {a}. It is carried through rather than "
                   f"interpreted, because this page has no reading behind it.",
            dose="", src=prov_pod(), note=""))

    # THE DIAGNOSIS IS PUBLIC; THE REMEDY IS NOT.
    #
    # h["fix"] is operator guidance — "Check the pod has battery and signal, and
    # that ~/.waterguru is valid", "the address on Settings is right". It was
    # rendered into the PUBLIC build, where the reader has no Settings tab, no
    # pod and no shell. Six such instructions shipped on a cold install, and one
    # of them printed a credential FILE PATH into the build whose whole premise
    # is that token paths do not survive into it.
    #
    # The build's existing dead-link assertion only catches `data-tab-link=` in
    # markup, so prose naming a private tab in plain text sailed past it. The
    # leak list now carries the credential paths too, so the specific half
    # cannot recur silently.
    for h in health:
        if h["state"] in ("warn", "missing"):
            out.append(dict(pri="fix", title=f"{h['label']} {h['text']}",
                detail="Stale data looks exactly like current data on a dashboard, so this "
                       "is worth fixing before reading anything above as today's pool.",
                dose="", note="" if public else h["fix"],
                go=("collection", "See it on Collection")))

    if gallons is None:
        out.insert(0, dict(pri="fix", title="Nobody has said how big this pool is",
            detail="Every dose figure multiplies through the volume, so the items below "
                   "report what the water is doing but cannot say how much of anything to "
                   "add. This is the one number no sensor can supply.",
            dose="", src="",
            note=("Work it out on the Volume tab."
                  if public else
                  "Set it in Settings, or work it out on the Volume tab."),
            go=("volume", "Work it out on Volume")))

    if not chems:
        out.append(dict(pri="watch", title="No chemical additions logged yet",
            detail="Every dose recorded is a change the model can attribute; every dose "
                   "missing is noise it has to absorb. This is the one input no sensor "
                   "can supply.",
            dose="", note=("" if public else
                           "Log one on the Chemicals tab, or with bin/chem."),
            go=("chemicals", "Log a dose")))
    return out

def action_link(a):
    """Where to act on one of Home's items, as a link to the tab that does it.

    The list said what to do and left the reader to find where: "log it on
    the Chemicals tab" in grey, with nothing to press. An item names its tab
    in `go`; one that pours something goes to Chemicals, where the dose is
    logged once it is in. An item with nowhere to go gets no link.
    """
    go = a.get("go") or (("chemicals", "Log the dose once it is in")
                         if a.get("dose") else None)
    if not go or go[0] not in TAB_ORDER:
        return ""
    tab, text = go
    return (f'<p class="a-go"><a href="#{tab}" data-tab-link="{tab}">'
            f'{html.escape(text)} &rarr;</a></p>')


def stock_actions(summary):
    """Home's items for a shelf running low, LAST and as "keep an eye on".

    Last because Home is ordered by consequence and a jug to buy is the least
    consequential thing on it: nothing is wrong with the water. At
    stock.HOME_PRI, which says why. And with no dose, so the queue above does
    not take it for a water change and tell it to wait.
    """
    from . import stock as _stock
    out = []
    for e in _stock.needs_buying(summary or []):
        title, detail = _stock.action_text(e)
        out.append(dict(pri=_stock.HOME_PRI, title=title, detail=html.escape(detail),
                        dose="", src="",
                        note=("Record what you buy, or a count of what is on "
                              "the shelf, on the Chemicals tab."),
                        go=("chemicals", "Open Chemicals")))
    return out


def hocl_fraction(ph):
    """Percentage of free chlorine present as hypochlorous acid — the form that
    actually sanitises. The reason pH matters more than the chlorine number."""
    table = {7.0: 75, 7.2: 63, 7.4: 52, 7.5: 50, 7.6: 40, 7.8: 30, 8.0: 22}
    ks = sorted(table)
    p = min(max(ph, ks[0]), ks[-1])
    for a, b in zip(ks, ks[1:]):
        if a <= p <= b:
            return table[a] + (table[b] - table[a]) * (p - a) / (b - a)
    return table[ks[-1]]

# ---------------------------------------------------------------------- targets
def targets(lab, sanitiser=None, sanitiser_note=""):
    """Free-chlorine target is not a constant — it is a fraction of cyanuric
    acid. CYA absorbs UV for the chlorine, so a pool at CYA 80 needs roughly
    twice the FC of one at CYA 40 to hold the same sanitising power. The
    industry rule for a salt pool is 5% of CYA as the floor and 7.5% as the
    aim. Printing a flat '1-3 ppm' band would call this pool's 6.2 ppm wildly
    high when what matters is 6.2 against a CYA-38 target of 2.9."""
    cya = None
    if lab:
        c = lab.get("cya")
        cya = c["value"] if isinstance(c, dict) else num(c)
    if cya:
        fc = (round(cya * 0.05, 1), round(cya * 0.075, 1), round(cya * 0.10, 1))
    else:
        fc = (2.0, 3.0, 4.0)
    salt_pool = (sanitiser or "salt_cell") == "salt_cell"

    # Alkalinity is where the generic chart is actively wrong for this pool. A
    # chlorine pool wants TA 80-120; a salt pool wants it LOWER — around 60-90 —
    # because the cell is a permanent upward push on pH and TA is the reservoir
    # that feeds the rebound. Judging a salt pool against the chlorine-pool band
    # calls a correctly-run pool "low" and invites someone to add bicarbonate,
    # which is the opposite of what it needs.
    ta = (60, 75, 90) if salt_pool else (80, 100, 120)

    # Calcium likewise. The usual 200-400 is fine for a pool sitting at pH 7.6+;
    # a salt pool held down near 7.5 for chlorine effectiveness needs more
    # calcium to keep the saturation index out of the aggressive zone.
    ch = (250, 350, 450) if salt_pool else (200, 300, 400)

    # If the lab states its own salt range — Leslie's returns e.g. "Salt
    # 3000-4000" alongside the results — believe the instrument that produced
    # the number rather than a remembered figure.
    salt = (3000, 3200, 3600)
    m = re.search(r"(\d{3,5})\s*[-–]\s*(\d{3,5})", sanitiser_note or "")
    if m:
        lo, hi = float(m.group(1)), float(m.group(2))
        salt = (lo, (lo + hi) / 2, hi)

    return {
        "free_cl": fc,
        "ph":      (7.4, 7.5, 7.6),
        "salt":    salt,
        "ta":      ta,
        "cya":     (30, 50, 80),
        "ch":      ch,
    }

# Above the target band, some measures are a problem and some are merely more
# than the pool needs. Where that distinction exists, this is where it lives:
# the value past which it stops being surplus and starts being a fault.
TOO_MUCH = {
    # Free chlorine is capped by the target at 10% of cyanuric acid, which is
    # what the pool NEEDS. The safety bound is much higher — around 40% of CYA —
    # but calling 12 ppm "surplus" stretches the word past usefulness, so the
    # line is drawn at twice the target ceiling. Between the two the only cost is
    # a cell working harder than it has to.
    "free_cl": lambda band: band[2] * 2.0,
    "salt":    lambda band: band[2] * 1.15,
    "ta":      lambda band: band[2] * 1.4,
    "ch":      lambda band: band[2] * 1.5,
    "cya":     lambda band: band[2] * 1.6,
}

def verdict(v, band, measure=None):
    """Four states, because 'above the band' is not one thing.

    Calling free chlorine at 4.6 ppm "high" next to calcium that is genuinely
    eating the plaster puts two different situations in the same voice, and the
    reader learns to discount both. WaterGuru's own range for this pool is
    1.6-5.4 and it had already stopped alerting, while this page was still
    saying high — which is the kind of disagreement that makes someone stop
    trusting the page rather than the number.

    'over' means more than the pool needs and nothing is going wrong. 'high'
    means act.
    """
    if v is None or not band: return "unknown", ""
    lo, _, hi = band
    if v < lo: return "low", "↓"
    if v > hi:
        ceiling = TOO_MUCH.get(measure)
        if ceiling and v <= ceiling(band):
            return "over", "↑"
        return "high", "↑"
    return "ok", ""

# ------------------------------------------------------------------ day rollup
SEG_MAX = dt.timedelta(minutes=20)   # a sample covers at most this much time

def sample_spans(samples):
    """(when, span, sample) for every sample, oldest first: the time it stands for.

    THE ONE PLACE A SAMPLE BECOMES TIME. by_day() folds these into calendar
    days and fit.py folds them into the stretch between two readings; if each
    worked out spans for itself, the day strip and the coefficient fit could
    disagree about how long the pump ran — which is the one number both of
    them rest on. A sample stands for the quarter-hour after it, capped at
    SEG_MAX, so an outage is a gap and not hours of fictional pumping.
    """
    S = [(when(s.get("ts")), s) for s in samples]
    S = sorted([p for p in S if p[0]], key=lambda p: p[0])
    for i, (t, s) in enumerate(S):
        nxt = S[i + 1][0] if i + 1 < len(S) else None
        span = min(nxt - t, SEG_MAX) if nxt else SEG_MAX
        if span.total_seconds() <= 0:
            continue
        yield t, span, s

def by_day(samples, chems, readings):
    """Fold the 15-minute sample stream into one record per calendar day.

    Runtime is accumulated from the interval each sample REPRESENTS, capped at
    SEG_MAX: the sampler fires every 15 minutes, so a sample stands for the
    quarter-hour after it, but if the Mac was asleep or the Pi unreachable the
    next sample may be hours later and must not be counted as hours of pump
    runtime. Capping turns an outage into a visible gap instead of a fiction."""
    days = {}

    def slot(d):
        return days.setdefault(d, {
            # heat: gas heating is the most expensive thing this pool can do,
            # the notifier mails about every one of its edges, and there was
            # nowhere in the product to look up when it ran or for how long.
            "date": d, "segs": [],
            "hours": {"pump": 0.0, "spa": 0.0, "sheer": 0.0, "heat": 0.0},
            "swg": [], "temp": [], "salt": [], "spa_temp": [],
            "chem": [], "reading": None,
        })

    for t, span, s in sample_spans(samples):
        d = slot(t.date().isoformat())

        for key, col in (("pump", "pump"), ("spa", "spa"), ("sheer", "sheer"),
                         ("heat", "pool_heat")):
            if s.get(col) == "1":
                d["hours"][key] += span.total_seconds() / 3600.0
                # Store as fractional hours-of-day so the strip can place it.
                start = t.hour + t.minute / 60 + t.second / 3600
                d["segs"].append({"k": key, "a": start,
                                  "b": min(24.0, start + span.total_seconds() / 3600.0),
                                  "t": t.strftime("%H:%M")})
        for key, col in (("swg", "swg_pct"), ("temp", "pool_temp"),
                         ("salt", "salt_ppm"), ("spa_temp", "spa_temp")):
            v = num(s.get(col))
            if v is not None: d[key].append(v)

    for c in chems:
        t = when(c.get("ts"))
        if not t: continue
        d = slot(t.date().isoformat())
        d["chem"].append({"at": t.hour + t.minute / 60, "time": t.strftime("%H:%M"),
                          "what": c.get("chemical", ""), "amt": c.get("amount", ""),
                          "unit": c.get("unit", ""), "pct": c.get("pct", ""),
                          "note": c.get("note", "")})

    for r in readings:
        t = when(r.get("measured"))
        if not t: continue
        slot(t.date().isoformat())["reading"] = r

    for d in days.values():
        d["segs"].sort(key=lambda s: s["a"])
        for k in ("swg", "temp", "salt", "spa_temp"):
            d[k] = round(sum(d[k]) / len(d[k]), 1) if d[k] else None
    return [days[k] for k in sorted(days, reverse=True)]

def power_block(e, rated, cost, traj=None, fc_target=None):
    """The Power and runtime card.

    Says what it knows and, when it knows nothing, says why and what would fix
    it -- rather than rendering an empty chart or a zero. The advice at the end
    reuses the free-chlorine fit that already exists instead of introducing a
    second model of the same pool: the salt cell only makes chlorine while the
    pump runs, so production scales with runtime and the equilibrium the fit
    reports is the equilibrium AT THE RUNTIME IT OBSERVED. That assumption is
    stated on the page, because it is the whole basis of the suggestion.
    """
    hrs = e["hours_per_day"]
    out = []

    if not e["any"]:
        hrs = e["hours_per_day_window"]
        why = ("the pump has never reported its wattage to the controller"
               if not e["ever_reported_watts"] else
               "no wattage has been reported recently")
        out.append(
            '<div class="card"><p class="empty" style="margin:0">'
            + (f'The pump ran <b>{hrs:.1f} h a day</b> on average over these days. '
               if hrs else 'No pump runtime has been recorded yet. ')
            + f'There is no energy figure because {why}, and no pump rating has '
              'been entered. Put the rating from the pump\'s label into Settings '
              'and the hours above become kilowatt-hours \u2014 an estimate, and '
              'labelled as one.</p></div>')
        return "".join(out)

    lab = {"measured": "measured at the pump",
           "rated": "estimated from the rating you entered, not measured",
           "mixed": "part measured, part estimated from the rating"}[e["basis"]]
    kpd, ctot = e["kwh_per_day"], e["cost_total"]

    # The same tile object the water measures use — .tl/.tv/.tu, which is what
    # the stylesheet actually defines. The first spelling of this invented
    # .k/.v classes that exist nowhere, so the label and the value ran together
    # as "Pump runtime5.8 h" with no type hierarchy at all.
    def tile(label, value, unit, cls=""):
        return (f'<div class="tile{cls}"><div class="tl">{label}</div>'
                f'<div class="tv">{value}<span class="tu">{unit}</span></div></div>')

    tiles = [tile("Pump runtime", f"{hrs:.1f}", "h/day"),
             tile("Energy", f"{kpd:.1f}", "kWh/day")]
    if cost:
        # class="priv": runtime and kilowatt-hours are facts about the pool's
        # equipment, but what it COSTS is a fact about the household's bill, and
        # the public/private split in this product is drawn on exactly that line
        # — is this about the POOL or about the HOUSE. The build strips it from
        # index.html by class, along with the money in the advice below.
        tiles.append(tile("Cost", f"{kpd * cost:,.2f}", "/day", cls=" priv"))
    # Say what the figures cover. Without this the card averaged over the days
    # it had watts for and presented the result as though it described the whole
    # window -- and on this install the pump only started reporting wattage
    # recently, so every window for weeks is the partial case.
    kd, wd = e.get("known_days") or 0, e.get("window_days") or 0
    covers = (f'Both figures cover the <b>{kd} of {wd} days</b> the pump reported '
              f'its wattage, so they can be read against each other. '
              if kd and wd and kd != wd else
              f'Both figures cover all {wd} days shown. ' if wd else "")
    out.append('<div class="card"><div class="tiles">' + "".join(tiles) + "</div>"
               f'<p class="sub" style="margin:10px 0 0">Energy is {lab}. {covers}'
               f'Runtime is measured from the samples, with any gap in sampling '
               f'left as a gap rather than counted as running.</p></div>')

    # What the runtime could be, from the model that already exists.
    if traj and fc_target and traj.get("equilibrium_adjusted") and traj.get("pump_recent_h"):
        eq, now_h = traj["equilibrium_adjusted"], traj["pump_recent_h"]
        if eq > 0 and now_h > 0 and hrs:
            # TWO RUNTIMES, AND THE SAVING IS MEASURED AGAINST THE ONE ON SCREEN.
            #
            # `hrs` is the tile's figure: the mean over the days this card
            # covers, from by_day(), which caps each sample's interval so an
            # outage reads as a gap. `now_h` is the trajectory's: ONE day, the
            # day of the last reading, counted as a flat 0.25 h per sample with
            # the pump on. They are different quantities and the card printed
            # both, six lines apart, as though they were the same one — 5.1 h/day
            # in the tile and "the 6.50 h this pool has been running" below it.
            #
            # Worse, the saving was 6.50 - want_h: a difference against a SINGLE
            # DAY, presented as a per-day saving and priced as one, which
            # overstated the headline benefit of the section about six-fold. The
            # runtime that would hold the target is a schedule and stands on its
            # own; what changing to it SAVES has to be measured from the runtime
            # this pool actually averages, which is the number beside it.
            want_h = now_h * (fc_target / eq)
            delta = hrs - want_h
            saved = (e["kwh_per_day"] / hrs * delta)
            # Named, so the two never read as one number contradicting itself.
            basis = (f'The fit is built on the <b>{now_h:.2f} h</b> the pump ran on '
                     f'the most recent day with a reading; the saving above is '
                     f'measured from the <b>{hrs:.1f} h a day</b> it has averaged '
                     f'over the days this card covers. '
                     if abs(now_h - hrs) > 0.05 else "")
            if delta > 0.25:
                # Wrapped whole, em dash included, so stripping it from the
                # public build leaves a complete sentence rather than a dangling
                # "— about a day".
                money = (f'<span class="priv"> \u2014 about '
                         f'<b>{saved * cost:,.2f} a day</b></span>' if cost else "")
                out.append(
                    f'<div class="card" style="margin-top:12px"><p style="margin:0">'
                    f'<b>There is runtime to give back.</b> Free chlorine is settling '
                    f'towards <b>{eq:.1f} ppm</b> at the runtime this pool has been '
                    f'keeping, against a target of <b>{fc_target:.1f}</b>. The '
                    f'cell only makes chlorine while the pump runs, so if production '
                    f'scales with runtime, about <b>{want_h:.2f} h</b> would hold the '
                    f'target \u2014 roughly <b>{delta:.2f} h a day</b> less than the '
                    f'<b>{hrs:.1f} h</b> above, <b>{saved:.1f} kWh</b>{money}.</p>'
                    f'<p class="sub" style="margin:8px 0 0">{basis}Change one thing at a time '
                    f'and give it a week: the pool takes days to settle, and a second '
                    f'change landing on an unfinished one leaves neither creditable. '
                    f'Filtration and skimming also need runtime, and this figure knows '
                    f'only about chlorine.</p></div>')
            elif delta < -0.25:
                out.append(
                    f'<div class="card" style="margin-top:12px"><p style="margin:0">'
                    f'<b>Runtime is short for the chlorine this pool needs.</b> Free '
                    f'chlorine settles towards <b>{eq:.1f} ppm</b> at the runtime this '
                    f'pool has been keeping, below the <b>{fc_target:.1f}</b> target. On '
                    f'the same assumption about <b>{want_h:.2f} h</b> would hold it '
                    f'\u2014 <b>{-delta:.2f} h a day</b> more than the <b>{hrs:.1f} h</b> '
                    f'above \u2014 or raise the cell output instead, which costs less '
                    f'than the extra pumping.</p>'
                    + (f'<p class="sub" style="margin:8px 0 0">{basis}</p>' if basis else "")
                    + '</div>')

    return "".join(out)

def energy(days, samples, rated=None, cost=None):
    """What the pump cost to run, per day, and what that figure rests on.

    THE FIGURE HAS TO NAME ITS BASIS

    There are two very different numbers here and conflating them would be the
    same defect as quoting a dose against a volume nobody set. A MEASURED figure
    multiplies real runtime by watts the panel actually reported. An ESTIMATED
    one multiplies real runtime by a rating somebody typed off the pump's label,
    which is its draw at full speed and is wrong by however much a variable
    speed pump is throttled. Both are useful; presenting the second as the first
    is not.

    So every day carries its own basis, and a day with no watts and no rating
    gets hours and no energy at all rather than a plausible-looking zero.

    Runtime comes from by_day(), which caps each sample's interval so an outage
    reads as a gap instead of hours the pump did not run.
    """
    # Mean draw while the pump was actually running, per day. Samples taken with
    # the pump off are excluded rather than averaged in: they are real readings
    # of a stopped pump and would drag the mean toward zero, understating the
    # energy of the hours it did run.
    watts = {}
    for smp in samples:
        t = when(smp.get("ts"))
        if not t or str(smp.get("pump", "")).strip() not in ("1", "1.0"):
            continue
        w = num(smp.get("pump_watts"))
        if w is None or w <= 0:
            continue
        watts.setdefault(t.date().isoformat(), []).append(w)

    out, total_kwh, measured_days, rated_days = [], 0.0, 0, 0
    for d in days:
        hrs = d["hours"]["pump"]
        ws = watts.get(d["date"]) or []
        if ws:
            mean_w, basis = sum(ws) / len(ws), "measured"
            # A day the pump never ran contributes no energy whichever number it
            # would have used, so it must not colour the basis: one idle day
            # falling through to the rating made a fully measured week report
            # itself as "part estimated".
            if hrs > 0: measured_days += 1
        elif rated:
            mean_w, basis = float(rated), "rated"
            if hrs > 0: rated_days += 1
        else:
            out.append({"date": d["date"], "hours": hrs, "kwh": None,
                        "watts": None, "basis": None, "cost": None, "n": 0})
            continue
        kwh = mean_w / 1000.0 * hrs
        total_kwh += kwh
        out.append({"date": d["date"], "hours": hrs, "kwh": kwh, "watts": mean_w,
                    "basis": basis, "n": len(ws),
                    "cost": (kwh * cost) if cost else None})

    known = [e for e in out if e["kwh"] is not None]
    # THE TWO TILES MUST SHARE A DENOMINATOR.
    #
    # kwh_per_day averaged over the days that HAVE a figure; hours_per_day
    # averaged over EVERY day in the window. Printed side by side with the same
    # "/day" unit, over a window where the pump only recently began reporting
    # watts, that is two answers to two different questions wearing one label:
    # with five of six days unmeasured the card asserted a pool pump averaging
    # 55 W and called it "measured at the pump". The savings advice divides one
    # by the other, so the money figure inherited the mismatch.
    #
    # A day with no energy figure is UNKNOWN, not zero, so it cannot simply join
    # the average. Both figures are therefore taken over the days that have one,
    # and the card says how many days that is. The full-window runtime is kept
    # separately for the no-energy case, which is the only honest use for it.
    hrs_known = ([e["hours"] for e in known] or None)
    return {
        "days": out,
        "any": bool(known),
        "known_days": len(known),
        "window_days": len(out),
        # "measured" only when every day that has a figure got it from a
        # reading. One rated day in the set makes the total an estimate, and the
        # page says so rather than averaging the two kinds of number silently.
        "basis": ("measured" if measured_days and not rated_days else
                  "rated" if rated_days and not measured_days else
                  "mixed" if measured_days and rated_days else None),
        "measured_days": measured_days, "rated_days": rated_days,
        "kwh_total": total_kwh if known else None,
        "kwh_per_day": (total_kwh / len(known)) if known else None,
        "cost_total": (total_kwh * cost) if (known and cost) else None,
        # Over the SAME days the energy figure covers, so kwh/hrs is a real
        # mean draw and the two tiles can be read against each other.
        "hours_per_day": (sum(hrs_known) / len(hrs_known)) if hrs_known else
                         ((sum(e["hours"] for e in out) / len(out)) if out else None),
        # Over the whole window. Only for the case where there is no energy
        # figure at all and runtime is the only thing that can be said.
        "hours_per_day_window": (sum(e["hours"] for e in out) / len(out)) if out else None,
        "ever_reported_watts": bool(watts),
    }

# ----------------------------------------------------------------------- charts
_SVG_SEQ = [0]

def name_svg(title, desc):
    """The two elements that give one `svg role="img"` a name, and the tie to them.

    A CHART WAS ANNOUNCED AS ITS OWN AXIS TICKS. With no aria-labelledby the
    accessible name of an svg falls back to its text content, which for these
    charts is every tick, every point tooltip and every last-value label run
    together: measured in a browser, the free-chlorine trend computed a name
    beginning "target 2.90.84.17.3" and continuing through both labs' dated
    readings, and the thirty day strips all computed the SAME 468-character
    string of "Pump — 08:00Pump — 08:15…" with nothing in any of them naming
    its date. Of the twenty charts on the public page, the three named ones
    were the Help diagrams — which already do this correctly — so the pattern
    did not have to be invented, only applied.

    `<desc>` is the sentence a reader gets instead of the picture, so it states
    the SHAPE: how many readings, over what span, between what values. Derived
    from the series each chart was handed rather than written beside it, because
    a hand-written "rising steadily" is a claim that goes stale the next time
    cron renders.

    Returns (attrs, elements). The elements must be the svg's FIRST children:
    an `<svg><title>` that is not first is still announced by some browsers as a
    tooltip for whatever precedes it.
    """
    _SVG_SEQ[0] += 1
    n = _SVG_SEQ[0]
    t, d = f"cx{n}t", f"cx{n}d"
    return (f' aria-labelledby="{t} {d}"',
            f'<title id="{t}">{html.escape(title)}</title>'
            f'<desc id="{d}">{html.escape(desc)}</desc>')


def _span_words(pts):
    """How many readings and over what span, in words — with the honest singular.

    Said once here rather than in each of the three chart builders, so a strip
    and a trend cannot describe the same history two different ways.
    """
    if not pts:
        return "no readings"
    n = len(pts)
    a, b = pts[0][0], pts[-1][0]
    if n == 1 or a.date() == b.date():
        return f"one reading on {a.strftime('%-d %b')}" if n == 1 else \
               f"{n} readings on {a.strftime('%-d %b')}"
    return f"{n} readings from {a.strftime('%-d %b')} to {b.strftime('%-d %b')}"


# The mark each secondary source is drawn with, in order. SHAPE, NOT HUE — the
# reasoning is below where they are drawn, and it is why adding a third source
# here does not touch the palette. Each is a closed path centred on (0,0),
# scaled by r, so one loop draws any of them.
_REF_MARKS = {
    # Leslie's: the hollow diamond this chart has always used.
    "s-les": "M0,-{r} L{r},0 L0,{r} L-{r},0 Z",
    # By hand: a hollow square. Distinguishable from the diamond at 12px even
    # when the two sit on the same pixel, which they do whenever somebody
    # carries a sample in and tests it at home the same day.
    "s-man": "M-{a},-{a} L{a},-{a} L{a},{a} L-{a},{a} Z",
}


# The windows the trend charts offer, newest-first, and how far back each
# reaches. `None` is everything there is.
#
# NO "DAY". The pod reports once a day, so a one-day window is a chart with a
# single point on it and no line — a control that produces an empty frame
# teaches a reader the control is broken. The shortest window that draws a
# shape is a week.
CHART_RANGES = [("week", "Week", dt.timedelta(days=7)),
                ("month", "Month", dt.timedelta(days=31)),
                ("year", "Year", dt.timedelta(days=365)),
                ("all", "All", None)]


def range_bar(default="all", label="Time range"):
    """The control itself, once per section rather than once per chart.

    The two trend charts are, in line_chart()'s own words, "two charts, same x,
    stacked" — so they must share a window. A per-chart control let somebody
    put chlorine on a week and pH on a year, which silently breaks the one
    property that makes reading them together mean anything.
    """
    return (f'<div class="rangebar" role="group" aria-label="{html.escape(label)}">'
            + "".join(
                f'<button type="button" class="rbtn" data-range="{k}" '
                f'aria-pressed="{"true" if k == default else "false"}">'
                f'{html.escape(t)}</button>' for k, t, _ in CHART_RANGES)
            + "</div>")


def ranged_chart(build, default="all"):
    """The same chart at several spans. See range_bar() for the control.

    RENDERED ONCE PER SPAN, SERVER-SIDE, rather than redrawn in the browser.
    line_chart() computes its own scale, ticks, target band and accessible
    description from whatever points it is handed, so a narrower window is a
    filtered call and nothing else — every variant is as correct as the one
    that was there before, including its <desc>, which a client-side rescale
    would have had to reproduce and keep in step.

    The cost is a few kilobytes of duplicated SVG. The alternative was putting
    the series into the page as data and writing a drawing engine in the page
    script, which is a great deal of machinery to own for a control that picks
    between four numbers.

    `build(since)` renders the chart for one window; `since` is a datetime or
    None. Empty windows are dropped rather than offered, so the control never
    presents a span this pool has no readings in.
    """
    now = dt.datetime.now()
    out = []
    for key, text, delta in CHART_RANGES:
        svg = build(now - delta if delta else None)
        # A chart with nothing in it says "No readings collected yet", which is
        # true of a chart and false of a WINDOW: there are readings, just not
        # these. Detected here rather than left to each caller, because the
        # caller that forgets produces a page telling somebody their pool has
        # never been measured.
        if svg is not None and 'class="empty"' in svg:
            svg = None
        if svg is None:
            # EVERY WINDOW IS OFFERED, even an empty one, and it says which
            # window it is. Dropping the button instead would leave the two
            # stacked charts offering different spans, and "No readings
            # collected yet" — what the chart says when it has nothing — is
            # false here: there are readings, just not in the last week.
            svg = (f'<p class="empty">No readings in the last '
                   f'{html.escape(text.lower())}.</p>')
        out.append(f'<div class="rv" data-range="{key}"'
                   f'{"" if key == default else " hidden"}>{svg}</div>')
    return f'<div class="ranged" data-default="{default}">' + "".join(out) + "</div>"


def line_chart(series, band, fmt="{:.1f}", unit="", refs=None, ref_label="",
               title="Trend", extra=(), source="s-pod"):
    """One measure, one axis. Never two scales in one frame — a pH line and an
    FC line share nothing but a clock, and drawing them together invents
    crossings that mean nothing. Two charts, same x, stacked.

    `extra` is any number of further sources, each `(series, label, class)`.
    It used to be exactly one, named `refs`, which is why by-hand results —
    accepted by the entry form, validated, stored and audited — appeared on the
    lab-history charts and on no trend chart at all. Somebody with a test kit
    and no pod could enter a chlorine reading and watch it not be drawn.

    Every drawn element carries its source class, so the page can show and hide
    a source without redrawing anything.
    """
    sources = list(extra)
    if refs:
        sources.insert(0, (refs, ref_label or "second lab", "s-les"))
    W, H = 720, 168
    L, R, T, B = 44, 14, 14, 26
    pts  = [(when(m), v) for m, v in series if when(m) and v is not None]
    # Each secondary source, cleaned the same way and kept apart.
    secs = [(sorted((when(m), v) for m, v in (ser or [])
                    if when(m) and v is not None), lbl, cls)
            for ser, lbl, cls in sources]
    secs = [(p_, lbl, cls) for p_, lbl, cls in secs if p_]
    rpts = [pt for p_, _, _ in secs for pt in p_]
    # The raw measured string each point came from, so a dot can find its OWN
    # row in the tables below rather than opening a dialog that repeats the
    # tooltip and then tells the reader to go and look it up. Kept beside pts
    # rather than inside it: the tuples are unpacked as pairs in six places.
    keys = {when(m): str(m) for m, v in series if when(m) and v is not None}
    if not pts and not rpts:
        return '<p class="empty">No readings collected yet.</p>'
    pts.sort(); rpts.sort()

    # NO BAND IS A STATE, not a missing argument: water and air temperature
    # have no target, and a shaded "acceptable range" invented for them would
    # be a chart asserting an opinion nobody holds.
    ys = [v for _, v in pts] + [v for _, v in rpts] + \
        ([band[0], band[2]] if band else [])
    lo, hi = min(ys), max(ys)
    pad = (hi - lo) * 0.25 or max(abs(hi) * 0.05, 0.5)
    lo, hi = lo - pad, hi + pad

    # The x-range must span BOTH sources, or the photometer points — which are
    # usually older than the pod's — would be drawn outside the frame.
    alltimes = [d.timestamp() for d, _ in pts + rpts]
    t0, t1 = min(alltimes), max(alltimes)
    if t1 - t0 < 3600:
        t0, t1 = t0 - 43200, t1 + 43200

    def X(t): return L + (t.timestamp() - t0) / max(t1 - t0, 1) * (W - L - R)
    def Y(v): return T + (hi - v) / max(hi - lo, 1e-9) * (H - T - B)

    bandw = (f"a target band of {fmt.format(band[0])}{unit} to "
             f"{fmt.format(band[2])}{unit}" if band else "")
    desc = (f"Line chart. {_span_words(pts)}, "
            f"between {fmt.format(min(v for _, v in pts))}{unit} and "
            f"{fmt.format(max(v for _, v in pts))}{unit}"
            + (f", against {bandw}." if band else ". There is no target range.")
            if pts else
            f"Line chart with no readings from the main source"
            + (f"; the target is {bandw[2:]}." if band else "."))
    for p_, lbl, cls in secs:
        shape = "squares" if cls == "s-man" else "diamonds"
        desc += (f" {len(p_)} {lbl} result{'s' if len(p_) != 1 else ''} "
                 f"{'are' if len(p_) != 1 else 'is'} drawn as hollow {shape} on the "
                 f"same axis, never joined to the line.")
    if pts:
        desc += f" The latest is {fmt.format(pts[-1][1])}{unit} on {pts[-1][0].strftime('%-d %b')}."
    lab, names = name_svg(title, desc)
    o = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img"{lab}>', names]
    # Target band first, so data always draws on top of context.
    if band:
        o.append(f'<rect x="{L}" y="{Y(band[2]):.1f}" width="{W-L-R}" '
                 f'height="{max(Y(band[0])-Y(band[2]),1):.1f}" class="band"/>')
        o.append(f'<line x1="{L}" y1="{Y(band[1]):.1f}" x2="{W-R}" y2="{Y(band[1]):.1f}" class="aim"/>')
        o.append(f'<text x="{W-R-2}" y="{Y(band[1])-5:.1f}" class="aim-lbl" text-anchor="end">'
                 f'target {fmt.format(band[1])}</text>')

    for v in (lo + (hi - lo) * f for f in (0, 0.5, 1)):
        o.append(f'<text x="{L-8}" y="{Y(v)+4:.1f}" class="ytick" text-anchor="end">{fmt.format(v)}</text>')

    # Every other source, same measure, same axis. Distinguished by MARK SHAPE
    # rather than hue: hollow marks against the pod's filled circle. Colour is
    # already carrying equipment identity elsewhere on this page, and reusing
    # the spa orange here to mean "Leslie's" would make one hue mean two things.
    # That reasoning is why a THIRD source costs a shape and not a colour.
    for p_, lbl, cls in secs:
        tmpl = _REF_MARKS.get(cls, _REF_MARKS["s-les"])
        for t_, v in p_:
            x, y = X(t_), Y(v)
            d = tmpl.format(r=6, a=4.6)
            o.append(f'<path transform="translate({x:.1f},{y:.1f})" d="{d}" '
                     f'class="refmark {cls}">'
                     f'<title>{html.escape(lbl)} {html.escape(t_.strftime("%-d %b"))} '
                     f'— {html.escape(fmt.format(v))}{html.escape(unit)}</title></path>')

    if len(pts) > 1:
        d = " ".join(f'{"M" if i == 0 else "L"}{X(t):.1f},{Y(v):.1f}' for i, (t, v) in enumerate(pts))
        o.append(f'<path d="{d}" class="line {source}"/>')
    for t, v in pts:
        o.append(f'<circle cx="{X(t):.1f}" cy="{Y(v):.1f}" r="5" class="dot {source}" '
                 f'data-x="{X(t):.1f}" data-y="{Y(v):.1f}" '
                 f'data-key="{html.escape(keys.get(t, ""))}" '
                 f'data-label="{html.escape(t.strftime("%a %-d %b %H:%M"))}" '
                 f'data-value="{html.escape(fmt.format(v) + unit)}"><title>'
                 f'{html.escape(t.strftime("%a %-d %b %H:%M"))} — {html.escape(fmt.format(v))}{html.escape(unit)}'
                 f'</title></circle>')

    if not pts:
        o.append("</svg>"); return "".join(o)
    # The newest point is the one being acted on, so it gets the only label.
    lt, lv = pts[-1]
    anchor = "end" if X(lt) > W - 90 else "start"
    dx = -10 if anchor == "end" else 10
    o.append(f'<text x="{X(lt)+dx:.1f}" y="{Y(lv)-10:.1f}" class="lastlbl" '
             f'text-anchor="{anchor}">{fmt.format(lv)}{unit}</text>')
    span = sorted(pts + rpts)
    o.append(f'<text x="{L}" y="{H-6}" class="xtick">{span[0][0].strftime("%-d %b")}</text>')
    if len(span) > 1:
        o.append(f'<text x="{W-R}" y="{H-6}" class="xtick" text-anchor="end">{span[-1][0].strftime("%-d %b")}</text>')
    o.append("</svg>")
    return "".join(o)

def rain_chart(days, title="Rain each day"):
    """Daily rain as bars, on its own axis. `days` is [(date, inches or None)].

    BARS, NOT A LINE: rain is an amount that fell on a day, and a line joining
    Tuesday's half inch to Thursday's nothing draws rain on the Wednesday that
    had none. A day with no figure draws NO bar and is not a dry day -- absent
    is absent, as weather_by_day() keeps it. Neutral ink rather than a series
    colour: the three series colours already mean pump, spa and sheer.
    """
    W, H = 720, 140
    L, R, T, B = 44, 14, 14, 26
    pts = sorted((d, v) for d, v in days if v is not None)
    if not pts:
        return '<p class="empty">No weather collected yet.</p>'
    hi = max(max(v for _, v in pts), 0.25)
    d0, d1 = pts[0][0], pts[-1][0]
    span = max((d1 - d0).days, 1) + 1
    bw = max((W - L - R) / span * 0.8, 1.2)

    def X(d): return L + ((d - d0).days + 0.5) / span * (W - L - R)
    def Y(v): return T + (hi - v) / hi * (H - T - B)

    wet = [(d, v) for d, v in pts if v >= 0.05]
    total = sum(v for _, v in pts)
    most = max(pts, key=lambda p: p[1])
    desc = (f"Bar chart of daily rain from {d0.strftime('%-d %b %Y')} to "
            f"{d1.strftime('%-d %b %Y')}: {total:.2f} inches in all, on "
            f"{len(wet)} day{'s' if len(wet) != 1 else ''} of at least 0.05 inch"
            + (f"; the wettest was {most[0].strftime('%-d %b')} with "
               f"{most[1]:.2f} inches." if most[1] > 0 else "; none fell."))
    lab, names = name_svg(title, desc)
    o = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img"{lab}>', names]
    for v in (0, hi / 2, hi):
        o.append(f'<text x="{L-8}" y="{Y(v)+4:.1f}" class="ytick" '
                 f'text-anchor="end">{v:.2f}</text>')
    o.append(f'<line x1="{L}" y1="{Y(0):.1f}" x2="{W-R}" y2="{Y(0):.1f}" class="hgrid"/>')
    for d, v in pts:
        if v <= 0:
            continue
        o.append(f'<rect x="{X(d)-bw/2:.1f}" y="{Y(v):.1f}" width="{bw:.1f}" '
                 f'height="{max(Y(0)-Y(v), 0.8):.1f}" class="rainbar">'
                 f'<title>{html.escape(d.strftime("%a %-d %b"))} — {v:.2f} in</title></rect>')
    o.append(f'<text x="{L}" y="{H-6}" class="xtick">{d0.strftime("%-d %b")}</text>')
    o.append(f'<text x="{W-R}" y="{H-6}" class="xtick" text-anchor="end">'
             f'{d1.strftime("%-d %b")}</text>')
    o.append(f'<text x="{L+4}" y="{T+2:.1f}" class="aim-lbl">inches</text>')
    o.append("</svg>")
    return "".join(o)


def calcium_section(rows, f, heat, have_weather, drain_note=""):
    """Home's calcium-and-rain card: the graded finding, then every interval.

    EVERY INTERVAL IS LISTED, the unusable ones too with their reason, because
    a finding that rests on four pairs out of eleven should show the other
    seven rather than let a reader assume there were only four.
    """
    from . import calcium as _ca
    if not have_weather:
        return ('<p class="empty">No weather collected yet. Set the pool\u2019s '
                'postal code on the <a href="#settings" data-tab-link="settings">'
                'Settings</a> tab and rain starts to be recorded.</p>')
    if not rows:
        return ('<p class="empty">Fewer than two calcium results from the same lab, '
                'so there is no interval to look at yet.</p>')
    body = []
    for r in rows:
        air = f"{r['air_max']:.0f}°" if r.get("air_max") is not None else "—"
        body.append(
            "<tr" + ("" if r["use"] else ' class="ca-out"') + ">"
            f"<td>{html.escape(r['start'].strftime('%-d %b'))} → "
            f"{html.escape(r['end'].strftime('%-d %b'))}</td>"
            f"<td>{html.escape(r['src'])}</td>"
            f"<td class=\"num\">{r['days']:.0f}</td>"
            f"<td class=\"num\">{r['ch0']:.0f} → {r['ch1']:.0f}</td>"
            f"<td class=\"num\">{r['dosed']:+.0f}</td>"
            f"<td class=\"num\">{r['net']:+.0f}</td>"
            f"<td class=\"num\">{r['rain']:.2f}</td>"
            f"<td class=\"num\">{(format(r['drained'], 'g') + ' in') if r.get('drained') else '—'}</td>"
            f"<td class=\"num\">{air}</td>"
            f"<td>{('used — the answer rests on it' if r.get('pivotal') else 'used') if r['use'] else html.escape(r['why'])}</td></tr>")
    heat_s = ""
    if heat:
        lean = ("warmer intervals kept more calcium than rain and time explain, "
                "which is what evaporation concentrating it would do"
                if heat["r"] > 0.3 else
                "warmer intervals lost more calcium than rain and time explain"
                if heat["r"] < -0.3 else
                "air temperature shows no clear link to what is left over")
        heat_s = (f'<p class="sub">Temperature: r = {heat["r"]:+.2f} over '
                  f'{heat["n"]} intervals — {lean}. A direction, not a coefficient.</p>')
    drain_s = (f'<p class="sub">{html.escape(drain_note)}</p>' if drain_note else
               '<p class="sub">No drains logged. If water was let out — to stop '
               'an overflow after rain, or to lower the level — mark it under '
               '<i>What was done</i> on Equipment health below, with how many '
               'inches came off, and this section counts the calcium that went '
               'with it.</p>')
    return (f'<p class="ca-find">{html.escape(_ca.sentence(f))}</p>' + heat_s + drain_s +
            '<div class="scroll"><table><caption class="sr">'
            'Calcium between consecutive results from the same lab</caption>'
            '<thead><tr><th scope="col">Between</th><th scope="col">Lab</th>'
            '<th scope="col" class="num">Days</th><th scope="col" class="num">Calcium, ppm</th>'
            '<th scope="col" class="num">Dosed</th><th scope="col" class="num">Net</th>'
            '<th scope="col" class="num">Rain, in</th><th scope="col" class="num">Drained</th>'
            '<th scope="col" class="num">Air high</th>'
            '<th scope="col">In the fit</th></tr></thead><tbody>'
            + "".join(body) + "</tbody></table></div>")


def setup_missing(gallons, have_readings, have_weather, have_panel):
    """[(what, why it matters, where to fix it)] for a pool not yet set up.

    FROM THE DATA, NOT FROM A CHECKLIST TICKED ONCE. A fresh install opens on a
    Home page that computes no dose and does not say why: the volume is unset,
    nothing has been collected, the weather has no location. DEPLOY.md called
    all of that optional, and only the volume truly is not. Each item here is
    true until the thing it asks for exists, so the card goes away by itself
    and comes back if, say, a lab login stops producing readings.
    """
    out = []
    if not gallons:
        out.append(("Pool volume",
                    "every dose is a quantity per gallon, so none can be worked out",
                    '<a href="#volume" data-tab-link="volume">Pool volume</a> to '
                    'trace it, or type it in <a href="#settings" '
                    'data-tab-link="settings">Settings</a>'))
    if not have_readings:
        out.append(("Readings",
                    "nothing has been measured yet, so there is nothing to act on",
                    'a WaterGuru or Leslie\u2019s login under <a href="#settings" '
                    'data-tab-link="settings">Settings \u2192 Logins</a>, or a test '
                    'kit result on <a href="#collection" data-tab-link="collection">'
                    'Collection</a>'))
    if not have_weather:
        out.append(("Where the pool is",
                    "no rain or air temperature, and no calcium-and-rain estimate",
                    'the postal code in <a href="#settings" data-tab-link="settings">'
                    'Settings</a>'))
    if not have_panel:
        out.append(("Pool controller (optional)",
                    "no pump hours, no controls, no equipment health",
                    'the Raspberry Pi at the panel: DEPLOY.md, step 2'))
    return out


def setup_card(missing):
    """The card itself, or "" once nothing is missing."""
    if not missing:
        return ""
    items = "".join(f"<li><b>{html.escape(w)}</b> — {html.escape(why)}. "
                    f"Set it with {fix}.</li>" for w, why, fix in missing)
    return ('<div class="card setup-card" role="note" aria-label="Finish setting up">'
            '<p class="setup-h">Finish setting up</p>'
            f'<ul>{items}</ul>'
            '<p class="sub" style="margin:6px 0 0">This goes away by itself as each '
            'one is done.</p></div>')


# Fixed order and fixed style per lab, so a source keeps its identity across
# every panel and never changes appearance because a filter changed the mix.
# WHICH WATERGURU. The vendor sells two instruments and this product reads
# both: the SENSE pod floating in the water, which reports pH and free chlorine
# daily into readings.csv, and the mailed-in sample it analyses in a lab, which
# reports the eight-measure panel into lab.csv. They share a brand and nothing
# else — no measure appears in both files.
#
# The label here was "WaterGuru", and it meant the lab. The Trend charts above
# call the other one "WaterGuru pod, daily". So the page named one vendor two
# ways and left a reader to work out that the WaterGuru on the alkalinity chart
# and the WaterGuru on the chlorine chart were different machines sampling on
# different schedules — which is exactly the distinction those charts exist to
# make visible.
SOURCE_ORDER = ["WaterGuru lab", "Leslie's", "By hand"]
SOURCE_STYLE = {"WaterGuru lab": "s-wg", "Leslie's": "s-les", "By hand": "s-man"}

def lab_chart(measure, points, band, fmt="{:.0f}"):
    """One measure's lab history, small.

    These are small multiples rather than five series on one axis: alkalinity
    near 80, calcium near 250 and salt near 3500 share no scale, and forcing them
    together would either flatten four of them into a line at the bottom or need
    a second axis — which is never the answer.

    Each panel therefore gets its own y-range, and the target band is drawn
    behind the data so the shape of the series is read against where it should
    be rather than against an arbitrary zero.
    """
    W, H, L, R, T, B = 300, 126, 40, 12, 12, 22
    pts = [(when(p["d"]), p["v"], p["src"]) for p in points if when(p["d"])]
    # As in line_chart: the raw measured string, so a point can find its row.
    keys = {when(p["d"]): str(p["d"]) for p in points if when(p["d"])}
    if not pts:
        return (f'<div class="lab-mini"><h3>{html.escape(MEASURE_NAMES.get(measure, measure))}</h3>'
                f'<p class="empty">no readings</p></div>')
    pts.sort()

    ys = [v for _, v, _ in pts] + ([band[0], band[2]] if band else [])
    lo, hi = min(ys), max(ys)
    pad = (hi - lo) * 0.2 or max(abs(hi) * 0.06, 0.5)
    lo, hi = lo - pad, hi + pad
    # A concentration cannot be negative. Padding the range below zero draws an
    # axis label like "-44 ppb", which is not a quantity that exists and makes
    # the reader distrust the panel. The saturation index is the one measure here
    # that genuinely goes negative.
    if measure != "saturation_index":
        lo = max(lo, 0.0)

    t0 = pts[0][0].timestamp(); t1 = pts[-1][0].timestamp()
    if t1 - t0 < 3600: t0, t1 = t0 - 86400, t1 + 86400

    def X(d): return L + (d.timestamp() - t0) / (t1 - t0) * (W - L - R)
    def Y(v): return T + (hi - v) / max(hi - lo, 1e-9) * (H - T - B)

    # The six lab-history panels announced as bare number strings — "5496" then
    # every dated tooltip — which never said WHICH measure they were. The <h3>
    # beside each one carries the name; nothing tied it to the picture. It is
    # repeated into the title here rather than pointed at with aria-labelledby,
    # because the heading is a sibling of the svg and outside it, and a name
    # that depends on an id defined elsewhere in the document is the tie that
    # breaks when a panel is moved.
    mname = MEASURE_NAMES.get(measure, measure)
    srcs = [s for s in SOURCE_ORDER if any(x[2] == s for x in pts)]
    ldesc = (f"Small line chart of {mname.lower()}. {_span_words(pts)}, "
             f"between {fmt.format(min(v for _, v, _ in pts))} and "
             f"{fmt.format(max(v for _, v, _ in pts))}.")
    if band:
        ldesc += f" The target band is {fmt.format(band[0])} to {fmt.format(band[2])}."
    ldesc += (f" One line per source ({', '.join(srcs)}), never one line through both, "
              f"so where they sit apart that gap is the labs disagreeing."
              if len(srcs) > 1 else f" All of it from {srcs[0]}." if srcs else "")
    lab, names = name_svg(f"{mname} — lab history", ldesc)
    o = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img"{lab}>', names]
    if band:
        o.append(f'<rect x="{L}" y="{Y(band[2]):.1f}" width="{W-L-R}" '
                 f'height="{max(Y(band[0])-Y(band[2]),1):.1f}" class="band"/>')
    for v in (lo, hi):
        o.append(f'<text x="{L-6}" y="{Y(v)+3.5:.1f}" class="ytick" text-anchor="end">{fmt.format(v)}</text>')

    # ONE LINE PER LAB, never a line through both.
    #
    # A single line joining every point implies one instrument watching the pool
    # move. It is two instruments sampling on different days, so a step between
    # consecutive points from different labs may be the pool changing or may be
    # the labs disagreeing — and drawing it as one continuous series silently
    # asserts the first. Each lab therefore gets its own line; where the lines
    # sit apart at the same moment, that separation is the disagreement, drawn
    # rather than hidden.
    for src in SOURCE_ORDER:
        sp = [(a, b) for a, b, s in pts if s == src]
        if not sp: continue
        cls = SOURCE_STYLE[src]
        if len(sp) > 1:
            d = " ".join(f'{"M" if i == 0 else "L"}{X(a):.1f},{Y(b):.1f}'
                         for i, (a, b) in enumerate(sp))
            o.append(f'<path d="{d}" class="labline {cls}"/>')
        for a, b in sp:
            x, y = X(a), Y(b)
            tip = (f'<title>{html.escape(src)} {html.escape(a.strftime("%-d %b"))}'
                   f' — {html.escape(fmt.format(b))}</title>')
            # The shared tip layer keys on .dot and reads these two attributes.
            # They were missing here, so six of the lab-history points rendered
            # the literal string "undefinedundefined" — and they carried
            # tabindex=0, so a keyboard user reached it too. Leslie's points get
            # them as well: on the chart whose entire purpose is comparing two
            # labs, only one lab's points were inspectable.
            dat = (f'data-label="{html.escape(src)} {html.escape(a.strftime("%-d %b"))}" '
                   f'data-key="{html.escape(keys.get(a, ""))}" '
                   f'data-value="{html.escape(fmt.format(b))}"')
            if cls == "s-wg":
                o.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" class="dot" '
                         f'{dat}>{tip}</circle>')
            else:
                o.append(f'<path d="M{x:.1f},{y-5:.1f} L{x+5:.1f},{y:.1f} L{x:.1f},{y+5:.1f} '
                         f'L{x-5:.1f},{y:.1f} Z" class="refmark dot" {dat}>{tip}</path>')
        # Each lab labels its own latest value, so a panel where they disagree
        # shows both numbers rather than only whichever happens to be newer.
        #
        # The two labs sample within days of each other, so their last points sit
        # close together and their labels collide. Rather than detect the overlap,
        # give each source a fixed side — WaterGuru above its point, Leslie's
        # below — which cannot collide however near the values fall, and stays
        # stable as data arrives instead of jumping when a collision appears.
        la, lv = sp[-1]
        anchor = "end" if X(la) > W - 52 else "start"
        dy = -9 if cls == "s-wg" else 15
        o.append(f'<text x="{X(la) + (-9 if anchor=="end" else 9):.1f}" y="{Y(lv)+dy:.1f}" '
                 f'class="lastlbl sm {cls}" text-anchor="{anchor}">{fmt.format(lv)}</text>')

    o.append(f'<text x="{L}" y="{H-5}" class="xtick">{pts[0][0].strftime("%-d %b")}</text>')
    if len(pts) > 1:
        o.append(f'<text x="{W-R}" y="{H-5}" class="xtick" text-anchor="end">{pts[-1][0].strftime("%-d %b")}</text>')
    o.append("</svg>")

    # No target band means no verdict to give. An "unknown" pill on every
    # untargeted measure is noise pretending to be information. The verdict
    # follows the most recent reading from either lab, matching the tiles.
    pill = ""
    if band:
        st, arrow = verdict(pts[-1][1], band)
        pill = f'<span class="pill p-{st}">{arrow} {st}</span>'
    return (f'<div class="lab-mini"><div class="lm-h">'
            f'<h3>{html.escape(MEASURE_NAMES.get(measure, measure))}</h3>{pill}</div>'
            + "".join(o) + '</div>')

def _lanes():
    """The day strip's three lanes. The third is Aux 2 by whatever name the
    owner gave it in [circuits]; it was typed here as "Sheer descent"."""
    from . import commands as _C
    return [("pump", C_PUMP, "Pump"), ("spa", C_SPA, "Spa"),
            ("sheer", C_SHEER, _C.label_for("Aux_2"))]

def strip(day):
    """A day as 24 hours of equipment, three lanes, 2px apart.

    The 2px gap is not decoration: abutting fills of different hue read as one
    shape, and the whole point of the strip is telling apart 'the pump ran and
    the spa spilled the whole time' from 'the pump ran and the spa did not'."""
    W, LH, GAP, PAD = 640, 9, 2, 2
    H = PAD * 2 + len(_lanes()) * LH + (len(_lanes()) - 1) * GAP
    def X(h): return h / 24 * W

    # THIRTY OF THESE SHARED ONE NAME AND NONE OF THEM CARRIED ITS DATE.
    #
    # Measured: the day strips computed accessible names of 468 to 596
    # characters, every one of them the same run of "Pump — 08:00Pump — 08:15…"
    # point tooltips, so a reader working down the list of days heard the same
    # paragraph thirty times and could not tell which day any of it was. The
    # runtimes are already printed as text beside each strip — that is one of
    # the three non-colour fallbacks bin/contrast checks for — so the desc says
    # the same figures rather than inventing a second account of the day.
    try:
        _d = dt.date.fromisoformat(day["date"])
        when_ = _d.strftime("%A %-d %B")
    except (KeyError, TypeError, ValueError):
        when_ = str(day.get("date", "an unnamed day"))
    h_ = day.get("hours") or {}
    ran = ", ".join(f"{name.lower()} {h_[key]:.1f}h" for key, _c, name in _lanes()
                    if h_.get(key))
    ndoses = len(day.get("chem") or [])
    sdesc = (f"A 24-hour timeline, one lane each for "
             f"{', '.join(n.lower() for _k, _c, n in _lanes())}. "
             + (f"That day: {ran}." if ran else "None of the three ran that day.")
             + (f" {ndoses} dose{'s' if ndoses != 1 else ''} logged, "
                f"marked above the lanes." if ndoses else ""))
    lab, names = name_svg(f"{when_} — what the equipment did", sdesc)
    o = [f'<svg viewBox="0 0 {W} {H}" class="strip" preserveAspectRatio="none" '
         f'role="img"{lab}>', names]
    for h in range(3, 24, 3):
        o.append(f'<line x1="{X(h):.1f}" y1="0" x2="{X(h):.1f}" y2="{H}" class="hgrid"/>')
    for i, (key, colour, name) in enumerate(_lanes()):
        y = PAD + i * (LH + GAP)
        o.append(f'<rect x="0" y="{y}" width="{W}" height="{LH}" class="lane"/>')
        for s in day["segs"]:
            if s["k"] != key: continue
            x, w = X(s["a"]), max(X(s["b"]) - X(s["a"]), 1.5)
            o.append(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="{LH}" rx="2" '
                     f'fill="{colour}"><title>{name} — {s["t"]}</title></rect>')
    for c in day["chem"]:
        x = X(c["at"])
        o.append(f'<path d="M{x-4:.1f},0 L{x+4:.1f},0 L{x:.1f},6 Z" class="chemmark">'
                 f'<title>{html.escape(c["time"])} — {html.escape(c["amt"])} {html.escape(c["unit"])} '
                 f'{html.escape(c["what"])} @ {html.escape(str(c["pct"]))}%</title></path>')
    o.append("</svg>")
    return "".join(o)

# ------------------------------------------------------------------------ page
def tile(label, value, unit, band, note="", fmt="{:.1f}", src="", help="", measure=None):
    v = value["value"] if isinstance(value, dict) else num(value)
    if isinstance(value, dict) and not src:
        src = f"{value['source']} · {ago(value['measured'])}"
    state, arrow = verdict(v, band, measure)
    shown = fmt.format(v) if v is not None else "—"
    tgt = f"{fmt.format(band[0])}–{fmt.format(band[2])}" if band else ""
    # A term the reader may not know gets its definition attached in place,
    # from GLOSSARY, rather than sending them to another tab to find out what
    # the tile is even measuring.
    lbl = (f'<span data-help="{html.escape(help)}">{html.escape(label)}</span>'
           if help else html.escape(label))
    return (f'<div class="tile s-{state}">'
            f'<div class="tl">{lbl}</div>'
            f'<div class="tv">{shown}<span class="tu">{html.escape(unit)}</span></div>'
            f'<div class="tb"><span class="pill p-{state}">{arrow} {state}</span>'
            f'<span class="tt">target {tgt}</span></div>'
            + (f'<div class="tn">{html.escape(note)}</div>' if note else "")
            + (f'<div class="tsrc">{html.escape(src)}</div>' if src else "")
            + '</div>')

def version_string():
    """Version, plus the commit if this is a checkout.

    A generated page outlives the code that made it — it sits in site/ until the
    next collector run — so "which build produced this?" is a real question when
    something on it looks wrong. `git describe` answers it when the repository is
    present and is simply skipped when it is not, because a released copy should
    not need git to render its own footer.
    """
    from . import __version__
    v = f"v{__version__}"

    rev = revision()
    return v + f" · {rev}" if rev else v


def revision():
    """The running build's `git describe --always --dirty --tags`, or "".

    THE ONE READER, because two things ask: the footer, and the update check
    (updates.py), which compares this against the newest published release. Two
    readers with their own order of git-versus-REVISION would be two answers to
    "what is running", and the update notice would be wrong exactly when the
    footer was right.
    """
    # GIT FIRST, WHERE THERE IS A GIT. This read REVISION first, and the deploy
    # writes REVISION into the SOURCE TREE and used to leave it there -- so every
    # page rendered on the developer's machine afterwards was stamped with the
    # commit of the last deploy, for ever. The footer is documented as the only
    # way a reader can tell a fresh page from a month-old one, and on the machine
    # that writes the code it was wrong by thirty-four commits.
    #
    # The deploy no longer leaves the file behind, and the order here means that
    # even if something does, a checkout describes itself correctly. REVISION
    # remains the answer for a deployed copy, which has no .git -- the rsync
    # excludes it deliberately -- and is the only place the question can be
    # answered there.
    # exists(), not isdir(): in a git WORKTREE `.git` is a FILE holding a
    # gitdir: pointer, so isdir() called every worktree "not a checkout" and
    # stamped its pages v0.1.0 with no commit at all — the one thing this
    # function exists to put there, missing exactly where several branches are
    # being rendered side by side and telling them apart matters most.
    if os.path.exists(os.path.join(config.root(), ".git")):
        try:
            import subprocess
            r = subprocess.run(
                ["git", "-C", config.root(), "describe", "--always", "--dirty", "--tags"],
                capture_output=True, text=True, timeout=3)
            if r.returncode == 0 and r.stdout.strip():
                return r.stdout.strip()[:60]
        except (OSError, subprocess.SubprocessError):
            # Only "git is not here" is expected and ignorable. A broader except
            # hid a NameError in this function for exactly as long as it existed:
            # the footer silently lost its commit id and nothing said why.
            pass

    rev_file = os.path.join(config.root(), "REVISION")
    try:
        if os.path.exists(rev_file):
            with open(rev_file) as f:
                rev = f.read().strip()[:60]
            if rev:
                return rev
    except OSError:
        pass
    return ""


def check_public_is_usable(page):
    """The public build must not ship a feature the public cannot operate.

    The Pool Volume Calculator is one of the four public tabs and the headline
    reason to visit the site. Every one of its buttons was inside a `.factions`
    row, and `body.no-api .factions .btn { display:none }` hid the lot whenever
    the page had no write token -- which on the public deployment is every
    visitor. So the calculator rendered as a form with no way to submit it,
    beside a note reading "Start it with bin/serve": an instruction addressed to
    a developer and shown to the public. It was invisible to every check the
    project had, because the markup was present and correct; only a browser on
    the real site could see it, and .click() on a display:none button reports
    success.

    So the rule is asserted here instead: a button that drives a route this
    product deliberately leaves public must carry `pure`, and `pure` must be
    exempt from the no-api rule.
    """
    from . import style
    css = style.CSS
    if "body.no-api .factions .btn:not(.pure)" not in css:
        raise ValueError(
            "the no-api rule no longer exempts .pure buttons, so the public "
            "volume calculator is hidden from the public again")
    for bid in ("design-calc", "shape-calc", "spa-calc"):
        m = re.search(r'<button[^>]*id="' + bid + r'"[^>]*>', page)
        if not m:
            continue                      # not in this build, which is fine
        if "pure" not in m.group(0).split("id=")[0]:
            raise ValueError(
                f"{bid} drives a public, pure route but is not marked `pure`, so "
                f"body.no-api hides it from every anonymous visitor")


def _site(key, default=""):
    return str((CFG.get("site") or {}).get(key) or default).strip()


def _signout_url():
    """Where "Sign out" goes, from config rather than compiled in.

    This was one household's oauth2-proxy and one household's domain, hardcoded
    into a repository meant to be opened -- so every install rendered a sign-out
    link pointing at somebody else's sign-in service. [site] proxy_host and host
    say it instead; with neither set the menu entry is dropped rather than
    guessed at, because a Sign out that goes somewhere arbitrary is worse than
    no Sign out.
    """
    import urllib.parse as _u
    proxy, host = _site("proxy_host"), _site("host")
    if not proxy or not host:
        return ""
    back = _u.quote(f"https://{host}/?signedout=1", safe="")
    return f"https://{proxy}/oauth2/sign_out?rd={back}"


def _signout_domain(host=None):
    """What to CALL the set of sites a sign-out covers, for the notice.

    CONSERVATIVELY. This was the last two labels, which for a host under a
    two-part public suffix is the suffix itself -- a pool under a British
    commercial domain was "the other" sites of the whole suffix, a claim about
    half a country. Without a copy of
    the public suffix list the honest move is to claim less: drop only the
    leftmost label, and not even that when what remains looks like a suffix
    (a two-letter country code under a label of three letters or fewer, the
    shape of the British, Australian and New Zealand commercial suffixes). An
    address is named as itself.
    """
    host = (_site("host") if host is None else host).strip().strip(".").lower()
    labels = [p for p in host.split(".") if p]
    if len(labels) <= 2 or all(p.isdigit() for p in labels) or ":" in host:
        return host
    rest = labels[1:]
    looks_like_suffix = (len(rest) == 2 and len(rest[1]) == 2 and len(rest[0]) <= 3)
    return host if looks_like_suffix else ".".join(rest)


def _collection_badge():
    """A count on the tab when a source needs attention, or nothing.

    Same rule as Home's badge: it counts only what is actionable now, because a
    badge that is always lit is furniture. A number here means a collector has
    failed or is overdue — not that an alarm fired, which is the pool's problem
    rather than the plumbing's.
    """
    try:
        from . import collection as _c, runlog
        bad = [x for x in _c.summary(runlog.rows())
               if x["state"] in _c.NEEDS_ATTENTION]
    except Exception:                                   # noqa: BLE001
        return ""
    if not bad:
        return ""
    return (f'<span class="badge" aria-label="{len(bad)} collection source(s) '
            f'need attention">{len(bad)}</span>')


def section_icon_coverage(page):
    """Which rendered `<h2>`s got an icon chosen for them, and which took the default.

    `icons.SECTION_ICONS` is a hand-maintained list of heading substrings, and
    `icon_for()` answers "list" for anything it does not recognise — so a
    heading that matches nothing and a heading deliberately given the list glyph
    are indistinguishable from the outside, and the miss is silent. Measured
    against the pages this build writes: 23 of 45 headings on the authenticated
    page and 14 of 30 on the public one match no key at all, which is not a
    fallback rate anybody chose.

    The table is READ here, never copied: a second list of substrings beside
    the first is the exact defect this project keeps finding. This returns the
    measurement so a check can pin it and say the number out loud, instead of
    the rate being a thing nobody has ever looked at.

    Returns (matched, uncovered_titles).
    """
    from .icons import SECTION_ICONS
    titles = [re.sub(r"<[^>]+>", "", m.group(1)).strip()
              for m in re.finditer(r"<h2>(.*?)</h2>", page, re.S)]
    uncovered = [t for t in titles
                 if not any(k in t.lower() for k, _ in SECTION_ICONS)]
    return len(titles) - len(uncovered), uncovered


def a11y_wiring(page):
    """Two ties that assistive technology needs and a reader never sees.

    DERIVED FROM THE RENDERED PAGE, not maintained beside it. Both of these are
    the shape of defect this project keeps finding — one fact spelled in two
    places — so neither is a list. The tabs are found by the role they already
    carry and matched to panels by the id convention the page already uses, and
    the status regions are found by the class the page already gives them.
    Applied after the public build has cut its private panels out, so nothing
    points at an element that is no longer in the file.

    1. STATUS MESSAGES WERE WATCHED BY NOTHING. Measured in a browser on both
       builds: `[aria-live], [role=status], [role=alert], output` matched ZERO
       elements. Every form on the page reports through a `.fmsg` span — the
       text that says "logged — reloading", "saved as the pool volume", or why a
       write was refused — and each one was written into the DOM with nothing to
       announce it, so a screen-reader user pressed a button that starts a gas
       heater or records a dose and got silence either way. A .fmsg that never
       changes announces nothing, which is why this can be applied to all of
       them rather than to a chosen few.

    2. THE TABS NAMED NO PANEL. role=tablist/tab/tabpanel were all present and
       the arrow keys worked, but no tab carried aria-controls and no panel
       carried aria-labelledby, so the relationship a screen reader uses to move
       from a tab to its content — and to say which section the content belongs
       to — was absent on all seven.

    Returns (page, statuses, tabs_tied) so the build can assert it did something.
    """
    n_status = 0
    def _status(m):
        nonlocal n_status
        el = m.group(0)
        if re.search(r'\brole\s*=\s*"', el):
            return el
        n_status += 1
        return el[: len(m.group(1)) + 1] + ' role="status"' + el[len(m.group(1)) + 1:]
    page = re.sub(r'<(span|div|p)\b(?=[^>]*\bclass="[^"]*\bfmsg\b[^"]*")[^>]*>',
                  _status, page)

    # The tab buttons, however their attributes are ordered — the same lesson
    # declared_tabs() records: attribute order is not something an author thinks
    # about, so it must not be something a rule depends on.
    tied = []
    def _tab(m):
        el = m.group(0)
        if not re.search(r'\brole\s*=\s*"tab"', el):
            return el
        t = re.search(r'\bdata-tab\s*=\s*"([a-z0-9_-]+)"', el)
        if not t or f'id="tab-{t.group(1)}"' not in page:
            return el          # a tab whose panel this build cut out
        tied.append(t.group(1))
        return el[:7] + f' id="tabbtn-{t.group(1)}" aria-controls="tab-{t.group(1)}"' + el[7:]
    page = re.sub(r'<button\b[^>]*>', _tab, page)
    for t in tied:
        page = re.sub(rf'(<div class="panel" id="tab-{t}")',
                      rf'\1 aria-labelledby="tabbtn-{t}"', page, count=1)
    return page, n_status, len(tied)


def check_svg_styles(page):
    """A tag-like token inside an SVG <style> discards every rule after it.

    An SVG <style> is FOREIGN CONTENT, not raw text like an HTML one: the parser
    ends the element at the first `<`, so a stray angle bracket -- in a comment,
    even -- silently throws away the rest of the stylesheet. It happened here:
    the word `<text>` inside a CSS comment took every .lbl/.ttl/.sm/.bx rule with
    it and the whole wiring diagram fell back to black on white, while the page
    rendered and looked entirely plausible. Exactly the class of failure this
    build step exists to catch, and it was invisible to every check we had.
    """
    for m in re.finditer(r"<svg\b.*?</svg>", page, re.S):
        for st in re.finditer(r"<style>(.*?)</style>", m.group(0), re.S):
            bad = re.search(r"<[a-zA-Z/!]", st.group(1))
            if bad:
                near = st.group(1)[max(0, bad.start() - 40): bad.start() + 40]
                raise ValueError(
                    "a tag-like token inside an SVG <style> ends the style "
                    "element and discards every rule after it: "
                    f"...{near.strip()}...")


# Every tab the page declares, however the attributes are written.
#
# THE GATE WAS DEFEATED BY ATTRIBUTE ORDER. Both the build assertion and the
# selftest matched `<button role="tab" data-tab="...">` — one regex requiring
# the two attributes adjacent and in that order. A tab written
# `<button data-tab="secrets" role="tab">` is invisible to it, is therefore not
# "unclassified", is not in PRIVATE_TABS so the public build does not strip it,
# and ships to anonymous visitors. Demonstrated by adding exactly that button
# plus a panel carrying a house address: all three gates exited 0 and the
# address was in index.html.
#
# This is the same shape as the sentinel regex that required whoami() adjacent
# to its comparison and so matched none of the five call sites it was written
# for. Attribute order is not something an author thinks about, so it must not
# be something a gate depends on.
# The landing page's screenshots, and where they come from.
#
# They are committed under docs/ because they cannot be regenerated where they
# are needed: bin/screenshots drives a real browser, and the container that
# renders in production has no browser in it and never will. So they are a
# build input, like the icons, rather than something the deploy produces.
#
# Copied into the site directory rather than referenced out of docs/, because
# the site directory is what the HTTP handler is rooted at -- it serves exactly
# one tree and that is the point of it. Nothing else in this product writes a
# non-HTML file there, which is why the copy says out loud what it is doing.
CARDS_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                         "docs", "screenshots", "cards")
CARDS_DIR = "screenshots"          # under the site directory, and in the markup
# WebP at quality 85: 286 KB for the eight cards against 507 KB as PNG, on the
# one page every anonymous visitor loads. bin/screenshots writes them in it.
CARD_EXT = ".webp"


def copy_cards():
    """Put the landing page's screenshots where the server can serve them.

    Returns the number copied. Never raises: a render that fails because an
    ornamental PNG could not be copied is a page nobody can read over a picture
    nobody needed, and this runs on every pushed sample. A missing card leaves
    the img's alt text, which says what the picture was of.

    Copies only what has changed. `bin/render` runs after every sample, every
    write and every six hours; re-writing two hundred kilobytes onto a CIFS
    share each time to no effect is the kind of cost that is invisible until
    somebody reads an Azure bill.
    """
    import shutil
    n = 0
    try:
        dest = os.path.join(SITE, CARDS_DIR)
        os.makedirs(dest, exist_ok=True)
        for name in sorted(os.listdir(CARDS_SRC)):
            if not name.endswith(CARD_EXT):
                continue
            src, dst = os.path.join(CARDS_SRC, name), os.path.join(dest, name)
            if (os.path.exists(dst)
                    and os.path.getsize(dst) == os.path.getsize(src)
                    and os.path.getmtime(dst) >= os.path.getmtime(src)):
                continue
            shutil.copy2(src, dst)
            n += 1
        # The PNG a card used to be, where its WebP now stands. Nothing links
        # it any more; left, it is a second copy of the picture on the share.
        for name in os.listdir(dest):
            stem, ext = os.path.splitext(name)
            if ext == ".png" and os.path.exists(os.path.join(CARDS_SRC, stem + CARD_EXT)):
                os.remove(os.path.join(dest, name))
    except OSError:
        return n
    return n


def _favicon_href():
    """brand.favicon_svg() as a data: URL for <link rel=icon>.

    Percent-encoded by hand rather than base64: an SVG favicon that a person
    can read in view-source is worth the few characters, and quote() with a
    generous safe-list leaves it legible. The `#` of a colour literal MUST be
    encoded -- unencoded it ends the URL and the icon silently becomes a blank
    square, which is the classic way this breaks.

    THREE CHARACTERS CANNOT BE LEFT ALONE, and the first version left all three.
    The SVG's own attribute quotes ended the href on the very first one, so the
    rest of the drawing fell out of the tag and `">` was printed in the corner
    of every page -- visible in a browser within a minute, which is the only
    reason it did not ship. They are turned into single quotes rather than
    encoded, because the mark stays readable that way and an SVG attribute is
    happy with either. And `<`/`>` ARE encoded: legal inside an attribute value,
    but this build reads its own output with regexes that match `<[^>]+>`, and a
    stray `>` in an attribute is a tag boundary as far as every one of them is
    concerned.
    """
    from urllib.parse import quote
    return ("data:image/svg+xml,"
            + quote(_brand.favicon_svg().replace('"', "'"), safe="/:=' "))


def order_tabs(page, order):
    """Lay the nav out in `order`, and refuse if the two disagree.

    THE NAV ORDER IS DATA, NOT MARKUP. The buttons used to sit in the template
    in one fixed sequence and the public build simply deleted some of them,
    which meant the public order was whatever was left over -- Poolhound info
    third, on the page whose entire job is to be the first thing read.

    Refuses on a mismatch in either direction rather than silently dropping or
    appending: a button the order does not name would vanish from the page
    while remaining in the file, and an order naming a button that is not there
    is a rule protecting nothing. Both are the failure this project keeps
    finding, and both are cheap to detect here because the set is tiny.
    """
    m = re.search(r'(<nav class="tabs"[^>]*>)(.*?)(</nav>)', page, re.S)
    if not m:
        raise ValueError("no tab nav in the page to order")
    buttons = {}
    for b in re.finditer(r'<button role="tab" data-tab="(?P<t>[a-z]+)".*?</button>',
                         m.group(2), re.S):
        buttons[b.group("t")] = b.group(0)
    if set(buttons) != set(order):
        raise ValueError(
            f"the nav has tab button(s) {sorted(set(buttons) - set(order))} that "
            f"the order does not name, and the order names "
            f"{sorted(set(order) - set(buttons))} that the nav does not have. "
            f"A button missing from the order would be dropped from the page "
            f"without being removed from the build.")
    # THE DIVIDER, DRAWN FROM THE ORDER RATHER THAN WRITTEN INTO THE MARKUP.
    # The nav has two groups — the screens that operate the pool, then the ones
    # that explain it — and which button starts the second depends entirely on
    # this tuple. A class hand-placed in the template would be a second copy of
    # that decision, and it would be wrong on the public build, where the
    # group-start button is the FIRST button and a divider before it would be a
    # line hanging off the left edge of the bar.
    #
    # aria-hidden and not a tab: a tablist whose children are not all tabs is a
    # tablist an assistive technology may report wrongly, and removing it from
    # the accessibility tree entirely is what keeps that true.
    out = []
    for i, t in enumerate(order):
        if t == TAB_GROUP_START and i:
            out.append('<span class="tabsep" aria-hidden="true"></span>')
        out.append(buttons[t])
    return page[:m.start(2)] + "\n  " + "\n  ".join(out) + "\n" + page[m.end(2):]


def set_default_tab(page, tab):
    """Open the page on `tab`: one selected button, one visible panel, matched.

    WRITTEN, NOT ASSUMED. The template can only carry one default, and there
    are two builds that want different ones -- so the public build used to
    inherit whatever the authenticated markup said and was only correct by
    coincidence. Worse, the coincidence was about to break: the tab the markup
    selected is now one the public build cuts out, which would have left a page
    with no selected tab and every panel hidden. Blank, valid, and serving.

    Every button and every panel is rewritten from this one argument, so the
    two cannot disagree, and the result is asserted below rather than trusted.
    """
    def button(m):
        want = "true" if m.group("t") == tab else "false"
        return re.sub(r'aria-selected="(?:true|false)"',
                      f'aria-selected="{want}"', m.group(0))

    page = re.sub(r'<button role="tab" data-tab="(?P<t>[a-z]+)".*?</button>',
                  button, page, flags=re.S)

    def panel(m):
        t, attrs = m.group("t"), re.sub(r"\s+hidden\b", "", m.group("attrs"))
        return f'<div class="panel" id="tab-{t}"{attrs}{"" if t == tab else " hidden"}>'

    page = re.sub(r'<div class="panel" id="tab-(?P<t>[a-z]+)"(?P<attrs>[^>]*?)>',
                  panel, page)

    selected = re.findall(
        r'<button role="tab" data-tab="([a-z]+)"[^>]*aria-selected="true"', page)
    shown = re.findall(r'<div class="panel" id="tab-([a-z]+)"(?![^>]*\shidden)', page)
    if selected != [tab] or shown != [tab]:
        raise ValueError(
            f"default tab {tab!r}: the page ended up with selected={selected} "
            f"and visible={shown}. Exactly one of each, and the same one, or "
            f"the page opens blank or opens on two things at once.")
    return page


def declared_tabs(html):
    """The data-tab value of every element carrying role="tab"."""
    out = set()
    for m in re.finditer(r'<button\b[^>]*>', html):
        el = m.group(0)
        if not re.search(r'\brole\s*=\s*"tab"', el):
            continue
        t = re.search(r'\bdata-tab\s*=\s*"([a-z0-9_-]+)"', el)
        if t:
            out.add(t.group(1))
    return out


def check_page(page, whole_page=False):
    """Refuse to write a page whose scripts or embedded data are broken.

    Both halves of this have already failed in practice. An apostrophe in "the
    water's resistance" ended a JavaScript string literal and took the entire
    script with it — tabs, forms, theme, everything — while the page still
    rendered and still looked correct in a screenshot. The failure is invisible
    unless the console is open, which is exactly the kind of thing a build step
    should catch instead of a person.

    JSON is checked always, because that needs nothing but the standard library.
    JavaScript is checked when node is installed — and the server's image now installs
    it, because for as long as it did not, the syntax check this docstring
    describes had never once run on the machine that renders the page after every
    sample, every write and every six hours from cron. It was exercised only on a
    laptop. A missing node is still not a hard error, because a released copy
    must be able to render without a JavaScript toolchain, but it is no longer
    SILENT: rendering without the check is a fact worth one line on stderr.
    """
    # ONE PASS OVER EVERY SCRIPT ELEMENT, BRANCHING ON ITS PARSED ATTRIBUTES.
    #
    # Both halves of this used to spell the JSON block as `id` before `type`,
    # including the "blocks not validated" guard that existed to catch a block
    # the pattern missed — so a block written `type="application/json" id="x"`
    # was invisible to the JSON check, invisible to the guard, and excluded from
    # the JavaScript check as well, which is every half of this function at once.
    # Attribute ORDER is not something an author thinks about, so it must not be
    # something the gate depends on. Nothing here matches a fixed spelling any
    # more: the attributes are read, and the branch is taken from what they say.
    #
    # Ids may contain hyphens — saved-shape, pool-templates, spa-templates — and
    # an earlier \w+ matched none of those, so the validator covered exactly the
    # two blocks that cannot vary and skipped the one built from the owner's own
    # data.
    ids, scripts, unchecked, odd = [], [], [], []
    for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", page, re.S):
        attrs, body = m.group(1), m.group(2)
        mt = re.search(r'\btype\s*=\s*"([^"]*)"', attrs)
        mi = re.search(r'\bid\s*=\s*"([^"]*)"', attrs)
        typ = (mt.group(1).strip().lower() if mt else "")
        sid = mi.group(1) if mi else "(no id)"
        if "src=" in attrs:
            unchecked.append(attrs.strip())
        elif typ == "application/json":
            ids.append(sid)
            try:
                json.loads(body)
            except json.JSONDecodeError as e:
                raise ValueError(f"embedded JSON '{sid}' is not valid: {e}") from None
        elif typ in ("", "text/javascript", "module"):
            scripts.append(body)
        else:
            # Not "fine" — unrecognised. A type this function does not know how
            # to check is a block nothing checks, which is the failure the whole
            # function exists to prevent.
            odd.append(f'{sid} (type="{typ}")')
    # Opening tags too, not only complete elements: a src= script that never
    # closes matches no element and would slip past the loop above.
    unchecked += [a.strip() for a in re.findall(r"<script\b([^>]*)>", page)
                  if "src=" in a and a.strip() not in unchecked]
    if odd:
        raise ValueError(
            f"script block(s) {odd} carry a type this gate does not know how to "
            f"validate, so nothing checked them. Add a branch for it here, or "
            f"use application/json.")
    if unchecked:
        raise ValueError(
            f"script tag(s) loading external source were not syntax checked: "
            f"{unchecked}. This page ships its own JavaScript; a src= here is "
            f"either a mistake or a dependency nothing validates.")
    # ONE EXECUTABLE INLINE SCRIPT PER BUILD. headers.csp_for_text() hashes
    # what it finds in the served file, so a second executable block would be
    # allowed by the policy simply by being there. The served side refuses to
    # hash more than one; this is the side that stops such a page being
    # written. A fragment (the selftest's) may carry none; a build may not.
    if len(scripts) > 1 or (whole_page and len(scripts) != 1):
        raise ValueError(
            f"the page carries {len(scripts)} executable inline <script> "
            f"element(s); each build must carry exactly one, because the "
            f"page's security policy allows whatever inline script it hashes. "
            f"Move the code into the one script, or make a data block "
            f"type=\"application/json\".")

    try:
        import shutil, subprocess, tempfile
        if not shutil.which("node"):
            print("  note: node not installed — inline JavaScript was NOT syntax "
                  "checked", file=sys.stderr)
            return
        for i, src in enumerate(scripts):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                f.write(src); path = f.name
            try:
                r = subprocess.run(["node", "--check", path],
                                   capture_output=True, text=True, timeout=15)
                if r.returncode != 0:
                    # The WHOLE message. node --check puts only `path:line` on
                    # its first line and the caret and the actual "SyntaxError:
                    # Unexpected identifier" on the next few, so keeping line one
                    # threw away the half that says what is wrong. The temp path
                    # is meaningless to a reader, so it is stripped out.
                    # Both spellings: macOS resolves /tmp to /private/tmp, so
                    # node reports a path that is not the string we opened, and
                    # a plain replace left "/private<inline script 0>".
                    hide = f"<inline script {i}>"
                    detail = r.stderr.strip()
                    for form in {path, os.path.realpath(path)}:
                        detail = detail.replace(form, hide)
                    detail = detail.strip()
                    raise ValueError(
                        f"inline script {i} has a syntax error:\n{detail}")
            finally:
                os.unlink(path)
    except subprocess.TimeoutExpired:
        # TimeoutExpired IS a SubprocessError, so the clause below swallowed it
        # and the build reported success having checked nothing. A node that
        # hangs is not the same fact as a node that is absent.
        print("  note: node --check timed out — inline JavaScript was NOT fully "
              "syntax checked", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as e:
        # Only "node could not be run" is expected here. Say which.
        print(f"  note: could not run node --check ({type(e).__name__}) — inline "
              f"JavaScript was NOT syntax checked", file=sys.stderr)

# ---------------------------------------------------------------- data tables
# One component for every table that grows. The old one truncated to the last
# 40 rows with no way to reach the rest — 394 samples on file, 40 reachable, and
# nothing on the page admitting it. Silent truncation is the failure mode here,
# not scrolling: a reader cannot ask for what they cannot see is missing.
#
# WHAT THIS GIVES EVERY TABLE
#   a sticky header, so scrolling a long table does not lose the column names
#   a filter box, which is the only practical way through a few hundred rows
#   click-to-sort on any column
#   an HONEST count — "showing 40 of 394" — and a control to show them all
#   a bounded height, so one big table cannot make the page unnavigable
#
# The row cap is about page weight, not privacy: these tables are on the public
# panel and always have been. A year of samples is ~35,000 rows and nobody wants
# that inlined, so a bounded slice is rendered and the page says what it is.

DEFAULT_SHOW = 40          # rows visible before "show all"
MAX_RENDER   = 400         # rows put into the page at all

# What is running at this moment, in the shared state vocabulary.
#
# On Home because that is where somebody looks first, and "is the pump on?" is
# the question asked most often and answered least directly — until now it took
# reading a day strip and working out where the right-hand edge was.
#
# Equipment only, not chemistry: the tiles above already carry the chemistry and
# repeating it here in a different visual language would make two ways of saying
# the same thing.
NOW_ITEMS = [
    ("pump",        "Filter pump"),
    ("spa",         "Spa"),
    # The three owner-named circuits: label_for() at render, from [circuits].
    ("sheer",       "Aux_2"),
    ("pool_light",  "Aux_1"),
    ("spa_light",   "Aux_3"),
    ("pool_heat",   "Pool heater"),
    ("spa_heat",    "Spa heater"),
    ("solar_valve", "Solar valve"),
    # The agent has written this column all along and watch.py mails the owner
    # when it changes. It was missing here, so the one place to look after
    # getting that mail -- "is freeze protection still running?" -- did not
    # answer it.
    ("freeze",      "Freeze protection"),
]

def now_strip(samples):
    """The current state of each circuit, from the newest sample.

    Deliberately says how old the reading is. A strip of green that turns out to
    be four hours stale is worse than no strip, because it answers the question
    confidently and wrongly — so the age rides alongside and goes amber when the
    sampler has clearly stopped.
    """
    if not samples:
        return ('<p class="empty">No equipment samples yet — the agent on the Pi '
                'writes one every fifteen minutes.</p>')
    # newest(), not the last row appended. That was defect 10 of the acceptance
    # review and it was fixed on Home and nowhere else -- both labs return their
    # whole history on every pull and the agent re-pushes after a reconnect, so
    # a row arriving out of order is normal rather than exotic.
    last = newest(samples, "ts")
    age = ago(last.get("ts"))
    d = when(last.get("ts"))
    stale = bool(d and (dt.datetime.now() - d).total_seconds() > 2400)

    chips = []
    from . import commands as _C
    for col, label in NOW_ITEMS:
        if label in _C.SWITCHES:
            label = _C.label_for(label)
        raw = str(last.get(col, "")).strip()
        if raw == "":
            state, word = "unknown", "no reading"
        elif raw == "1":
            state, word = "on", "on"
        else:
            state, word = "off", "off"
        chips.append(f'<span class="st st-{state}" data-col="{col}" '
                     f'data-device="{STATE_DEVICE.get(col, "")}">'
                     f"<b>{html.escape(label)}</b><i>{word}</i></span>")

    swg = last.get("swg_pct", "")
    if swg != "":
        chips.append(f'<span class="st st-{"on" if float(swg or 0) > 0 else "off"}">'
                     f'<b>Cell output</b><i>{html.escape(str(swg))}%</i></span>')

    agecls = "st-pending" if stale else "st-off"
    return (f'<div class="nowstrip">{"".join(chips)}</div>'
            f'<div class="st-legend"><span class="st {agecls}">'
            f'<b>reported</b><i>{html.escape(age)}</i></span>'
            f'<span class="st st-on"><b>on</b></span>'
            f'<span class="st st-off"><b>off</b></span>'
            f'<span class="st st-pending"><b>waiting for the next reading</b></span>'
            f'</div>')

# Which control each sample column belongs to, so a pending command can find its
# chip. The control tab owns the same mapping in the other direction; this is the
# only place the two meet, and it is one line each.
# The inverse of commands.STATE_COLUMN. The comment that used to sit here said
# "this is the only place the two meet, and it is one line each" — it was one of
# five places, across two machines.
from . import commands as _CMD
STATE_DEVICE = dict(_CMD.COLUMN_DEVICE)

# Which build is being rendered. data_table() needs it -- the reach control
# calls a gated route, so offering it on the public page would be a button that
# always 401s -- and threading a parameter through every call site is a lot of
# churn for one boolean. Set once at the top of _build(), the same way reload()
# sets the config every helper reads.
_PUBLIC = False


def data_table(name, data, cols, note="", show=DEFAULT_SHOW, cap=MAX_RENDER,
               newest_first=True, source=None):
    """One table, with an honest count. `note` is PLAIN TEXT, never markup.

    It used to be neither: nothing said which it was, it was inserted into the
    page unescaped, and the one caller that wanted emphasis wrote `&lt;b&gt;`
    — so the main page carried the literal characters `<b>What the pool did</b>`,
    angle brackets and all, in the middle of a sentence. It validated, it passed
    node --check, and only a browser could see it.

    Text, and escaped here, is the half of that choice that cannot come back: a
    note is a sentence, and a table that one day takes its note from a CSV
    column must not be able to inject a tag by doing so. Emphasis inside a note
    is spelled with quotation marks.
    """
    if not data:
        return (f'<div class="dtable-empty"><b>{html.escape(name)}</b>'
                f'<span>nothing recorded yet</span></div>')

    total = len(data)
    rows = list(reversed(data)) if newest_first else list(data)
    rendered = rows[:cap]

    head = "".join(
        # data-col is the sort INDEX; data-field is the CSV column name. The
        # reach control fills this table from /api/rows, whose rows are keyed
        # by name, and reading the visible header text instead would break the
        # moment a column is renamed for display.
        #
        # A REAL BUTTON INSIDE THE HEADER CELL. The cell was itself
        # `role="columnheader button"` with tabindex=0 -- two roles on one
        # element, of which assistive technology honours one, so the header
        # was announced either as a header that could not be pressed or as a
        # button that headed nothing. aria-sort stays on the <th>, where the
        # column semantics are; the button is what takes focus and Enter.
        f'<th scope="col" data-col="{i}" data-field="{html.escape(c)}">'
        f'<button type="button" class="th-sort" '
        f'title="Sort by {html.escape(c)}">{html.escape(c)}</button></th>'
        for i, c in enumerate(cols))

    body = []
    for n, r in enumerate(rendered):
        cells = "".join(f'<td>{html.escape(str(r.get(c, "")))}</td>' for c in cols)
        body.append(f'<tr{"" if n < show else " hidden"}>{cells}</tr>')

    # Said plainly, and only where it is true. "Showing 40 of 40" is noise.
    if total > len(rendered):
        truth = (f'showing the most recent <b class="dt-shown">{show}</b> of '
                 f'{len(rendered)} rendered &middot; {total:,} on file')
    elif len(rendered) > show:
        truth = f'showing <b class="dt-shown">{show}</b> of {total:,}'
    else:
        truth = f'{total:,} row{"" if total == 1 else "s"}'

    more = ('<button type="button" class="btn dt-more">Show all</button>'
            if len(rendered) > show else '')
    # The whole file, not the window. A table that honestly says "40 of 9,103"
    # is still a dead end if the other 9,063 are only reachable by ssh-ing to
    # the server. Rendered only on the authenticated build, because it is this
    # household's data; the link 404s for anyone else regardless.
    grab = (f'<a class="dt-get" href="/api/export/{source}" download '
            f'title="Download every row as CSV">&darr; CSV</a>'
            if source else '')

    # REACHING PAST THE WINDOW, not just admitting it. The count says
    # "showing 40 of 387" and the filter says how many rows it could not
    # search -- both added because silent truncation is the worse failure --
    # and neither was a way to SEE the rows they name. The controller writes 96
    # samples a day here, so the page's reach ran out within a fortnight.
    #
    # Only when rows are genuinely out of view, and only on the authenticated
    # build: /api/rows needs `view`, and a control the public page cannot use
    # reads as broken rather than as absent.
    reach = ('<span class="dt-reach">'
             '<label>from <input type="date" class="dt-from"></label>'
             '<label>to <input type="date" class="dt-to"></label>'
             '<button type="button" class="btn dt-fetch">Fetch</button>'
             '<span class="dt-fetched"></span></span>'
             if (source and not _PUBLIC and total > len(rendered)) else '')

    return f'''<div class="dtable" data-show="{show}" data-total="{total}"
     data-rendered="{len(rendered)}"{f' data-csv="{source}"' if source else ""}>
  <div class="dt-bar">
    <b class="dt-name">{html.escape(name)}</b>
    <input type="search" class="dt-filter" placeholder="Filter&hellip;"
           aria-label="Filter {html.escape(name)}">
    <span class="dt-count"><span class="dt-truth">{truth}</span
      ><span class="dt-search" hidden></span></span>
    {reach}{more}{grab}
  </div>
  {f'<p class="dt-note">{html.escape(note)}</p>' if note else ''}
  <div class="dt-scroll">
    <table class="raw">
      <thead><tr>{head}</tr></thead>
      <tbody>{"".join(body)}</tbody>
    </table>
  </div>
  <p class="dt-none" hidden></p>
</div>'''

def strip_elements(page, opening_re, tag="div"):
    """Remove an element and everything inside it, counting nesting.

    A regex cannot do this, and the one that used to try got it wrong in the
    worst way: `<div class="refresh-wrap">.*?</div>\\s*</div>` stops at the
    SECOND closing tag, but that element nests three deep, so one `</div>` was
    left behind on every public build. A stray close tag does not look like an
    error — it silently reparents everything after it, which is how the header
    ended up with its controls dumped onto a line of their own below the page.

    Counting opens and closes is the only way to be right, and being right here
    matters more than usual: this is the function that decides what an anonymous
    visitor is allowed to see.
    """
    out, pos = [], 0
    for m in re.finditer(opening_re, page):
        if m.start() < pos:
            continue                       # inside something already removed
        out.append(page[pos:m.start()])
        depth, i = 1, m.end()
        open_tag, close_tag = f"<{tag}", f"</{tag}>"
        while depth and i < len(page):
            no = page.find(open_tag, i)
            nc = page.find(close_tag, i)
            if nc == -1:
                i = len(page); break       # unbalanced input: drop the rest
            if no != -1 and no < nc:
                depth += 1; i = no + len(open_tag)
            else:
                depth -= 1; i = nc + len(close_tag)
        pos = i
    out.append(page[pos:])
    return "".join(out)


def with_subnav(panel_html, panel_id):
    """Build a jump-list for a panel from the sections it actually contains.

    Derived rather than declared. A hand-written list of links is a second copy
    of the page structure, and the failure mode is silent: someone renames a
    section, the nav keeps pointing at the old anchor, and nothing complains.
    Reading the headings out of the rendered panel means the nav cannot describe
    a page that does not exist.

    Sections without an id get one from their heading, because an anchor nobody
    remembered to add is the commonest reason a jump-list has a dead entry.
    """
    out, items = [], []
    pos = 0
    for m in re.finditer(r'<section(?P<attrs>[^>]*)>\s*<h2>(?P<title>.*?)</h2>',
                         panel_html, re.S):
        attrs, title = m.group("attrs"), re.sub(r"<[^>]+>", "", m.group("title")).strip()
        sid = re.search(r'id="([^"]+)"', attrs)
        if sid:
            sid, new_attrs = sid.group(1), attrs
        else:
            sid = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40]
            sid = f"{panel_id}-{sid}"
            new_attrs = f' id="{sid}"' + attrs
        out.append(panel_html[pos:m.start()])
        out.append(f'<section{new_attrs}><h2>{icon(icon_for(title), 17, "h-ico")}'
                   f'<span>{title}</span></h2>')
        pos = m.end()
        items.append((sid, title))
    out.append(panel_html[pos:])
    body = "".join(out)
    if len(items) < 2:
        return body, ""
    links = "".join(
        f'<a href="#{sid}" data-jump="{sid}">{icon(icon_for(title), 14)}'
        f'<span data-label="{html.escape(title, quote=True)}">'
        f'{html.escape(title)}</span></a>' for sid, title in items)
    return body, f'<nav class="subnav" aria-label="Sections">{links}</nav>'

def fill(template, **values):
    """Substitute @@name@@ tokens.

    str.format cannot be used on this template any more: it now carries the
    page's JavaScript and a JSON catalogue, both full of braces, and every one
    would have to be doubled to survive formatting. Doubling braces in code that
    is read and edited as code is a standing invitation to a syntax error that
    only appears at render time, so the placeholders were made unambiguous
    instead. A missing key raises rather than leaving @@name@@ visible on the
    page.
    """
    out = template
    for k, v in values.items():
        out = out.replace("@@" + k + "@@", str(v))
    # [a-z_] only would have let @@homeTab@@ or @@tab2@@ through unfilled, to be
    # rendered as literal text on the page. CLAUDE.md sells this seam on exactly
    # one property -- "render.fill() raises on an unfilled one" -- so the pattern
    # has to match every token spelling the template can hold, not the subset
    # that happened to be in use.
    missing = re.findall(r"@@([A-Za-z0-9_]+)@@", out)
    if missing:
        raise KeyError(f"unfilled template tokens: {sorted(set(missing))}")
    return out

# Which tabs may be served without a login. The division is not "read versus
# write" -- it is whether the content is about the POOL or about the HOUSE.
# Chemistry is impersonal and mildly interesting; the rest names an address, an
# email, an internal IP, and can switch a gas heater on.
#
# HOME MOVED ACROSS. It was public, and nothing on it was a secret -- it is
# derived from the same measurements the chemistry reference is. But it is a
# DASHBOARD, and a dashboard answers "how is it doing" to somebody who has not
# been told what "it" is, which is what every anonymous visitor to this address
# is. It also carried this household's current readings and runtime to no
# purpose: the argument for publishing chemistry is that it is useful to
# somebody else's pool, and that argument does not reach our chlorine.
#
# THE TWO TUPLES ARE DECLARED ONCE, HERE, and help.py reads them from this
# module. There used to be a second copy of PUBLIC_TABS in help.py, and it was
# the LIVE one: the copy here was referenced by nothing, so a reader editing the
# tuple that sits beside the excision -- the obvious place -- changed a constant
# with no readers and Help went on linking to whatever it linked to before.
#
# PUBLIC_TABS IS ALSO THE PUBLIC NAV ORDER. See order_tabs().
PUBLIC_TABS = ("info", "volume", "chemistry", "help", "policies")
PRIVATE_TABS = ("control", "home", "chemicals", "collection", "settings", "ask")

# The nav order on the AUTHENTICATED build, which is a different question from
# which tabs exist. Somebody who has signed in came to operate the pool, so the
# screens that do that come first and the reference material goes last; a
# stranger came to find out what this is, so the public build leads with the
# page that says.
#
# Derived nowhere else: one ordered tuple per build, and order_tabs() lays the
# nav out from it. The alternative -- one order in the markup and a mental note
# that the public build "just drops some" -- is what put Poolhound info third on
# the page whose whole job is to be read first.
#
# THE TAIL OF THIS TUPLE IS PUBLIC_TABS, IN ITS ORDER. That is what the divider
# means: everything after it is the page a stranger gets, sitting in the same
# sequence they would see it in. Chemistry moved across to make it true —
# it is a reference, not an instrument, and it was the one public tab stranded
# among the screens that operate the pool.
TAB_ORDER = ("home", "control", "settings", "chemicals", "ask", "collection",
             "info", "volume", "chemistry", "help", "policies")

# Where the reference group starts, for the divider the nav draws before it.
# Named rather than counted, so reordering the tuple above moves the rule.
TAB_GROUP_START = "info"

# Which tab each build opens on. It is the FIRST tab in each build's order, and
# that is the whole rule: a nav whose first item is not the page you land on
# reads as a bug in the nav. The authenticated page therefore opens on Home,
# which is where the water is now, what is running and what to do next; the
# public page opens on the explanation, because somebody who has not signed in
# came to find out what this is.
#
# It opened on Pool control until the nav was reordered to put Home first, on
# the reasoning that somebody who signed in came to operate the pool. Still
# true, and the controls are one tab away — but the dashboard answers "is
# anything wrong" before you have asked anything, which is the question you
# actually arrive with.
PRIVATE_DEFAULT_TAB = "home"
PUBLIC_DEFAULT_TAB = "info"

# What the PUBLIC page must still have once the private half has been cut out of
# it. The excision is done with regexes over the rendered page, and a pattern
# that reaches one element too far fails silently in the direction nothing was
# watching: the leak list proves no control endpoint survived, which is equally
# true of a blank page. These are the four public tabs, the script that drives
# them, and the two pure routes the calculator and the photo tracer call.
PUBLIC_MUST_SURVIVE = (
    r'id="tab-info"', r'id="tab-volume"', r'id="tab-chemistry"', r'id="tab-help"',
    r'id="tab-policies"',
    r'data-tab="info"', r'data-tab="volume"', r'data-tab="chemistry"', r'data-tab="help"',
    r'data-tab="policies"',
    r"/api/pool-shape/compute", r"/api/photo", r"/api/health",
    r'id="design-calc"', r'id="shape-detect"',
    r"<script", r"</script>",
)

# AND WHAT MUST STILL BE IN THOSE TABS. The list above is ids and endpoints, and
# an excision that empties the home and chemistry panels while leaving their
# wrapper divs passes every one of it: 37% of the page gone, four tab ids
# present, build exits 0. The check stopped one element short of the mistake it
# was written to catch — "the page does not contain a control endpoint" is
# equally true of a page with nothing in it, and so is "the page has a div
# called tab-home".
#
# These are contents rather than containers, and they are counted, because one
# surviving tile does not make a panel. The numbers are floors for an install
# with NO DATA AT ALL, which is the leanest the page ever legitimately gets:
# seven tiles and fifteen tables on an empty install, against four and six here.
# RETUNED WHEN HOME WENT PRIVATE. Two of the four entries here counted things
# that only ever existed on Home -- the reading tiles, and data_table()'s row
# counter -- so once Home moved behind the sign-in they were floors of 4 and 1
# against an actual of 0, and they failed the build, correctly, the first time
# it ran. They have not been deleted: they moved to PRIVATE_MUST_SURVIVE_COUNTS
# below, which is the build they now describe. A floor quietly dropped because
# it started failing is a guarantee quietly withdrawn.
PUBLIC_MUST_SURVIVE_COUNTS = (
    (r"<table", 10),            # the tables that are the non-colour route
    (r"<svg", 20),              # diagrams, the calculator, icons
    (r'class="card', 5),        # the panels have contents, not just wrappers
    # The landing page's screenshots and Help's figures. A public build with no
    # figure in it has lost the tab this address exists to serve.
    (r"<figure", 5),
)

# The same idea for the authenticated build, which had no such check at all --
# every count here was aimed at the public page, on the assumption that the
# private one could not be hollowed out because nothing cuts it. Nothing cuts
# it deliberately; a panel that renders empty empties it just as well, and the
# two components that most need saying are exactly the ones that moved.
PRIVATE_MUST_SURVIVE_COUNTS = (
    (r'class="tile', 4),        # the current-reading tiles
    # data_table() in either of its two forms: the honest count on a table that
    # has rows, or the "nothing recorded yet" card on one that does not. A page
    # carrying neither has lost the component this project's truncation rule
    # lives in.
    (r'class="dt-count"|class="dtable-empty"', 1),
)

# THIS USED TO BE A RATIO, AND THE RATIO STOPPED MEANING ANYTHING.
#
# It was PUBLIC_MIN_FRACTION = 0.70: the public page divided by the page it was
# cut from. The argument for it was that the ratio is stable because "the tables
# that grow are in both" -- 0.79 empty, 0.87 with a year of samples -- so a
# sudden drop meant an over-greedy excision.
#
# That argument died with this change. Every table that grows with history is
# now on Home, Chemicals or Collection, which are all private, and the public
# page is made of material that does not grow at all: an explanation, a
# reference, a calculator and a help document. Measured right now, the same
# install gives 0.742 with an empty data directory and 0.574 with this pool's
# history in it -- a floor that both sides of that pass has to sit under 0.57,
# by which point it is under HALF the page and catches nothing. And it would
# keep falling. A check that has to be lowered every year is a check that is
# eventually lowered past the thing it was watching for.
#
# So the invariant is restated in the terms that are now true: the public page
# does not grow, therefore it has a SIZE, and the size is 386 KB empty against
# 390 KB full. A floor in bytes says what the ratio used to say, does not age,
# and is not fooled by the private half getting bigger.
#
# The over-greedy excision this replaced is now caught where it happens rather
# than by its shadow: every private panel is cut at its own end marker and the
# build refuses if the marker is not found exactly once. See the strip loop.
PUBLIC_MIN_BYTES = 300_000

# The marker on the one card that carries this household's computed saturation
# index. A pattern for the public build's leak list; see build().
HOUSEHOLD_LSI_MARK = r'data-lsi="household"'
# And the card that carries this household's fitted coefficients. Home is cut
# from the public build whole, and the fit is not even computed for it; this is
# what says so if either stops being true.
HOUSEHOLD_FIT_MARK = r'data-fit="household"'
# And the line saying a newer poolhound is out (collection.update_notice). It
# names the version this install runs and where it came from, which is a fact
# about one deployment, so it is private -- on the Collection tab, which the
# public build cuts whole. On the leak list so that stays checked.
UPDATE_NOTICE_MARK = r'data-update="notice"'

def build_all():
    """BOTH builds, public first: [(public, path, bytes), ...].

    The one spelling of "render the site". bin/render, the collectors, the
    server's render thread and its first start each wrote this loop, and the
    collectors wrote half of it -- `render.build()` alone, which rebuilt
    admin.html and left the public page at whatever cron last drew. Public
    first, because a failure in the authenticated build then leaves a fresh
    public page beside a stale private one, which --check compares for.
    """
    out = []
    for public in (True, False):
        p, s = build(public=public)
        out.append((public, p, s))
    return out

def build(public=False, out_name=None):
    """Render the page, one render at a time. See _build() for what it renders.

    ONE RENDER AT A TIME, BECAUSE THE RENDER READS SHARED GLOBALS.

    _build() begins by calling reload(), which REBINDS this module's CFG/DATA/
    SITE/POOL (and panels' and chemistry's copies of the same figures). The
    server renders from ThreadingTCPServer daemon threads, after every write and
    three times per agent sample, so two renders overlap routinely — and when
    they do, thread B's reload() swaps the volume out from under thread A
    halfway down its page. The result was ONE served admin.html quoting the
    Chemicals dose arithmetic against 31,337 gallons and the Settings and Pool
    chemistry panels against 47,521: "two tabs must not be able to disagree
    about what the current alkalinity is", broken inside a single file.
    replace_atomically() does not help — it makes the file SWAP atomic and says
    nothing about the content that was assembled into it.

    The cheapest correct fix is the one the CSV writers already use: rendering
    is a read-modify-write of process-wide state, so it takes the same kind of
    exclusive lock. `render` is its own lock name, so it never contends with a
    dose being appended; the critical section is a whole render rather than a
    few milliseconds, hence the longer timeout.
    """
    with locking.exclusive(config.data_dir(), "render", timeout=60.0):
        return _build(public=public, out_name=out_name)

def _build(public=False, out_name=None):
    """Render the page. Two variants rather than one page with things hidden.

    Client-side hiding is not a security boundary: the markup is still in the
    file, and "the tab is not shown" is one view-source away from "here is the
    internal address of the pool controller". So the public build never contains
    the private panels at all, and the proxy protects the path that serves the
    other one. A misconfigured rule then fails by showing too little rather than
    too much.
    """
    # Set before anything renders: data_table() reads it to decide whether to
    # offer a control that calls a route the public page may not call.
    global _PUBLIC
    _PUBLIC = public
    # Chart ids count from one in every page. The counter is process-wide and
    # was never reset, so admin.html's ids depended on how many charts the
    # public build had drawn before it in the same process -- and in the
    # serving process, on every render since it started. They only have to be
    # unique within one page.
    _SVG_SEQ[0] = 0

    # Pick up a configuration that changed since this process started. The server
    # renders in-process straight after writing config.toml, so without this the
    # page it hands back is drawn from the values it booted with — the save
    # succeeds and the screen denies it. panels and chemistry hold their own
    # copies of the same figures and are reloaded alongside; all three are
    # imported by then, and reload() is cheap next to the render itself.
    #
    # ALL THREE FROM ONE CONFIG. They are three separate config.load() calls,
    # and a Settings save landing between them gave panels one volume and
    # chemistry another inside a single page — the Chemicals tab estimating a
    # dose against 31,337 gallons while Pool chemistry computed against 47,521.
    # The render lock in build() stops two RENDERS interleaving; it says nothing
    # about a WRITE landing mid-fan-out, so the fan-out is done under the same
    # "config" lock server.edit_toml() takes to write the file. It is held for
    # three file reads, not for the render.
    from . import chemistry as _chem, panels as _panels
    with contextlib.ExitStack() as held:
        try:
            held.enter_context(locking.exclusive(_config_dir(), "config", timeout=30.0))
        except RuntimeError:
            # Already held by this thread — which is the guarantee we came for,
            # given. Taking it twice would block on ourselves until the timeout.
            pass
        reload()
        _panels.reload()
        _chem.reload()

    samples  = rows("samples.csv")
    # Corrections come from rows() itself now, so a dropped reading is gone from
    # the tiles, the charts, the targets, the tables, Pool chemistry, Settings
    # AND the notifier alike. Applying them per-caller guaranteed that one of
    # them eventually forgot, and four of the five had.
    readings = rows("readings.csv")
    lab      = rows("lab.csv")          # WaterGuru — mailed-in sample
    leslies  = rows("leslies.csv")      # Leslie's — bench photometer
    manual   = rows("manual.csv")       # entered by hand: a kit, strips, another store
    chems    = rows("chemicals.csv")
    # Open-Meteo, per ended day. Optional: absent, every day row simply carries
    # no weather text. Rendered only into Home, which is private.
    from . import weather as _wx
    weather_rows = rows(_wx.FILE)
    WX = weather_by_day(weather_rows)

    # Newest MEASURED, not last appended. These were [-1], which is file order —
    # so any out-of-order append reordered reality, including the
    # `bin/wg-collect --from-file` workflow CLAUDE.md itself prescribes for
    # development. It made Home announce "last reading 4 days ago" and show a
    # stale "Free Chlorine high" over the current, correct reading.
    latest    = newest(readings)
    wg_lab    = newest(lab)
    photo     = newest(leslies)
    LAB       = best_lab((lab, "WaterGuru lab"), (photo, "Leslie's"),
                         (manual, "By hand"))
    # pH and free chlorine, reconciled across every source that reports them --
    # the pod included, so a pod reading daily still wins on recency. Without
    # this the only door for these two was readings.csv, and an install without
    # a WaterGuru subscription got "unknown" on the two tiles that drive most of
    # what this product is for.
    DAILY     = best_lab((latest, "WaterGuru pod"), (lab, "WaterGuru lab"),
                         (photo, "Leslie's"), (manual, "By hand"),
                         measures=DAILY_MEASURES)
    HIST      = lab_history((lab, "WaterGuru lab"), (leslies, "Leslie's"),
                            (manual, "By hand"))
    # Order the pair by date so the comparison reads older -> newer, which is
    # what makes "did the pool change?" the natural question instead of "which
    # one is wrong?".
    pair = sorted([(wg_lab, "WaterGuru lab"), (photo, "Leslie's")],
                  key=lambda s: s[0].get("measured", ""))
    DISAGREE  = disagreements(pair[0][0], pair[1][0])
    TG        = targets(LAB, POOL.get("sanitiser"), photo.get("sanitizer", ""))
    labcharts = "".join(
        lab_chart(m, HIST[m], TG.get(m), "{:.2f}" if m in ("copper", "iron", "saturation_index") else "{:.0f}")
        for m in ("ta", "ch", "cya", "salt", "phosphates", "copper", "iron",
                  "saturation_index")
        if HIST.get(m))
    # HOME IS NOT IN THE PUBLIC FILE, SO IT IS NOT COMPUTED FOR IT. The day
    # strip, the trend charts, the right-now strip, the power card and the
    # data tables all live in #tab-home, which the public build cuts whole --
    # and by_day() over the whole history was a third of a public render, spent
    # on a panel nobody would receive. The same `"" if public` guards the
    # charts, the tables, the power card and the right-now strip below, and
    # checks/review_perf holds that a public render calls none of them.
    days     = [] if public else by_day(samples, chems, readings)

    fc_state, _ = verdict((DAILY.get("free_cl") or {}).get("value"), TG["free_cl"])
    ph_state, _ = verdict((DAILY.get("ph") or {}).get("value"), TG["ph"])
    overall, overall_word, overall_title = verdict_pill(latest)

    # -- header ---------------------------------------------------------------
    # "LAST READING" HAD ONE NUMBER AND TWO SOURCES BEHIND IT, AND IT NAMED
    # NEITHER.
    #
    # This read the newest WaterGuru POD measurement and printed it, unqualified,
    # at the top of every authenticated page. The pod is pulled once a day, so a
    # perfectly healthy pool says "last reading 19 h ago" — while the Pi's agent
    # had delivered a panel sample two minutes earlier.
    #
    # MEASURED: the live page said 19 hours against a newest sample of 07:58:23,
    # rendered 07:58:26. The owner read it as the agent having stopped, which is
    # the only sensible reading of an unqualified nineteen hours on a product
    # whose own empty state promises a sample "every fifteen minutes".
    #
    # So the line names both, because there are two streams and one figure
    # cannot answer for them: the panel every fifteen minutes, the chemistry
    # once a day. Printing the fresher of the two would be worse than the bug —
    # it would hide a dead agent behind a lab result.
    #
    # ago() rather than this function's own arithmetic. It had a second spelling
    # of "how old is this" (`f"{hrs:.0f} h ago"`) sitting four lines from the
    # loader that owns it, and the two disagreed in wording on every page:
    # "19 h ago" in the masthead against "19 hours ago" in the tile below it.
    panel_age = ago(newest(samples, "ts").get("ts")) if samples else ""
    pod_age = ago(latest.get("measured")) if latest.get("measured") else ""
    age = " · ".join(p for p in (f"panel {panel_age}" if panel_age else "",
                                 f"pod {pod_age}" if pod_age else "") if p)

    # -- tiles ----------------------------------------------------------------
    cya = LAB.get("cya", {}).get("value")
    cya_age = ago(LAB.get("cya", {}).get("measured", "")) if LAB.get("cya") else ""
    pod_src = f"WaterGuru pod · {ago(latest.get('measured'))}" if latest else ""

    # WaterGuru publishes its own acceptable range for free chlorine, and it is
    # wider than the one derived here. Where the reading falls between the two,
    # the page was saying "high" while the vendor had stopped alerting — which
    # reads as the page being broken rather than as two defensible opinions. So
    # the vendor's range is put on the tile whenever they disagree.
    fc_note = f"target scales with CYA {cya:.0f}" if cya else "no CYA on file"
    wg_t = rows("wg_targets.csv")
    fc_now = (DAILY.get("free_cl") or {}).get("value")
    if wg_t and fc_now is not None:
        try:
            import json as _json
            raw = sorted(os.listdir(os.path.join(DATA, "raw")))
            wgf = [f for f in raw if f.startswith("wg-")]
            if wgf:
                d = _json.load(open(os.path.join(DATA, "raw", wgf[-1])))
                for m in d["waterBodies"][0]["measurements"]:
                    if m.get("type") == "FREE_CL":
                        fr = m["cfg"]["floatRanges"]
                        lo, hi = fr["GREEN_MIN"], fr["GREEN_MAX"]
                        if fc_now > TG["free_cl"][2] and fc_now <= hi:
                            fc_note = (f"above the {TG['free_cl'][2]:.1f} this pool needs, "
                                       f"still inside WaterGuru's {lo:g}–{hi:g}")
                        break
        except Exception:
            pass
    tiles = [
        # No src= override: tile() derives the source and its age from the
        # reconciled entry, so a reading that came from a test kit says so
        # instead of being labelled as the pod's.
        tile("Free chlorine", DAILY.get("free_cl"), " ppm", TG["free_cl"], fc_note,
             help="free chlorine", measure="free_cl"),
        tile("pH", DAILY.get("ph"), "", TG["ph"],
             "acid lowers, cell and aeration raise", "{:.2f}"),
        tile("Salt", LAB.get("salt"), " ppm", TG["salt"], "the cell's raw material", "{:.0f}",
             measure="salt"),
        tile("Alkalinity", LAB.get("ta"), " ppm", TG["ta"], "buffers pH swing", "{:.0f}",
             help="alkalinity", measure="ta"),
        tile("Cyanuric acid", LAB.get("cya"), " ppm", TG["cya"],
             "UV shield for chlorine — it sets the chlorine target", "{:.0f}",
             help="cya"),
        tile("Calcium", LAB.get("ch"), " ppm", TG["ch"], "scale and plaster", "{:.0f}",
             measure="ch"),
    ]

    # -- charts ---------------------------------------------------------------
    # EVERY SOURCE THAT REPORTS THIS MEASURE, not just the two that used to fit.
    # The pod is the line; Leslie's and anything typed by hand are marks on the
    # same axis, never joined to it. by-hand readings were accepted, validated,
    # stored and audited, and drawn nowhere near these two.
    def _trend(measure, band, fmt_, unit_, title_):
        def build(since):
            def take(rowset):
                return [(r.get("measured"), num(r.get(measure))) for r in rowset
                        if not since or (when(r.get("measured"))
                                         and when(r.get("measured")) >= since)]
            pod = take(readings)
            ex = [(take(leslies), "Leslie's", "s-les"),
                  (take(manual), "By hand", "s-man")]
            if not any(v is not None for _, v in pod) and \
               not any(v is not None for ser, _, _ in ex for _, v in ser):
                return None          # nothing in this window; do not offer it
            return line_chart(pod, band, fmt_, unit_, title=title_, extra=ex)
        return ranged_chart(build)

    fc_chart = "" if public else _trend("free_cl", TG["free_cl"], "{:.1f}", " ppm",
                                       "Free chlorine over time")
    ph_chart = "" if public else _trend("ph", TG["ph"], "{:.2f}", "", "pH over time")
    # WATER TEMPERATURE HAS NO TARGET, so no band: line_chart() draws none
    # rather than an invented comfort range. The pod's own reading, the one
    # it takes with every chlorine and pH test.
    temp_chart = "" if public else _trend("water_temp", None, "{:.0f}", "°F",
                                         "Water temperature over time")

    # -- weather --------------------------------------------------------------
    # Rain and air temperature from weather.csv, through the one loader the
    # fit reads, so a chart and a coefficient cannot disagree about a day.
    # Two frames, never one: inches and degrees share nothing but the dates.
    WX = {} if public else weather_by_day()

    def _wx_days(since):
        out = []
        for k, day in WX.items():
            try:
                d = dt.date.fromisoformat(k)
            except ValueError:
                continue
            if since is None or d >= since.date():
                out.append((d, day))
        return sorted(out, key=lambda p: p[0])

    def _rain(since):
        ds = _wx_days(since)
        return rain_chart([(d, day.get("precip_in")) for d, day in ds]) if ds else None

    def _air(since):
        ds = [(dt.datetime.combine(d, dt.time(15)).isoformat(), day.get("air_max_f"))
              for d, day in _wx_days(since) if day.get("air_max_f") is not None]
        return (line_chart(ds, None, "{:.0f}", "°F", title="Air temperature, daily high",
                           source="s-air") if ds else None)

    rain_chart_html = "" if public or not WX else ranged_chart(_rain)
    air_chart_html = "" if public or not WX else ranged_chart(_air)

    # -- calcium and rain -----------------------------------------------------
    # The owner's question, answered with a grade: see calcium.py for the model
    # and for why only same-lab pairs count. chemicals.effects() is handed in so
    # the dose arithmetic stays in the one module that owns it.
    calcium_html = ""
    if not public:
        from . import calcium as _ca
        from . import chemicals as CH

        def _fx(chem, amount, unit, pct, gallons):
            spec = CH.CHEMICALS.get(chem)
            if spec is None:
                return None
            return CH.effects(chem, amount, unit,
                              float(pct) if pct not in (None, "") else spec["default_pct"],
                              gallons)
        # Drains from the maintenance log, and the depth that makes inches a
        # share of the water: the traced shape's average, the one figure the
        # Volume tab already shows. No trace, no depth, and the page says so.
        from . import equipment as _eqm, pool_shape as _ps
        _drains = _eqm.drains(rows(_eqm.FILE), when)
        _depth = None
        try:
            _shape = _ps.load()
            if _shape and _shape.get("points"):
                _v, _ = _ps.compute(_shape)
                _depth = (_v or {}).get("average_depth_ft")
        except Exception:                                # noqa: BLE001
            _depth = None        # a shape that will not compute is no depth
        if not _depth:
            try:
                _depth = float(POOL.get("average_depth_ft") or 0) or None
            except (TypeError, ValueError):
                _depth = None
        CA_ROWS = _ca.intervals(HIST.get("ch", []), WX, chems, config.volume(CFG), _fx,
                                when, drains=_drains, depth_ft=_depth)
        CA_FIT = _ca.fit(CA_ROWS)
        CA_HEAT = _ca.heat_link(CA_ROWS)
        calcium_html = calcium_section(CA_ROWS, CA_FIT, CA_HEAT, bool(WX),
                                       _ca.drain_note(CA_ROWS, _depth))

    # -- day rows -------------------------------------------------------------
    # Bounded at 30, and it SAYS SO. This is the same silent truncation
    # data_table() exists to prevent — 92 days on file and 30 drawn, with
    # nothing on the page admitting the other 62 were there. A reader cannot ask
    # for what they cannot see is missing, and the rule was written for the
    # tables and never applied to the strip beside them.
    DAY_WINDOW = 30
    shown_days, total_days = days[:DAY_WINDOW], len(days)

    # WHICH DAYS THE DRILL-DOWN CAN ACTUALLY REACH.
    #
    # Every day row used to be a button labelled "Show the samples for 7
    # September", and clicking it filtered the samples table to that date. But
    # the samples table renders the newest MAX_RENDER rows, which at one sample
    # per fifteen minutes is about four days — so twenty-five of the thirty days
    # offered filtered the table to nothing and landed the reader on "Nothing
    # matches that filter". A control advertised on thirty days worked on five.
    #
    # Raising the cap to cover the window would mean 2,880 sample rows in the
    # page, which is the page-weight problem the cap exists for. So the promise
    # is made to match the reach instead: the days the table holds are buttons,
    # the rest are rows, and the strip says where the line falls. A row that
    # cannot deliver is not a button.
    #
    # Same slice data_table() will render: reversed(samples) capped, which is
    # the last MAX_RENDER rows of the file.
    drillable = {(s.get("ts") or "")[:10] for s in list(reversed(samples))[:MAX_RENDER]}
    drillable.discard("")

    rowhtml = []
    for d in shown_days:
        date = dt.date.fromisoformat(d["date"])
        r = d["reading"] or {}
        chips = []
        for key, lbl, f, band in (("free_cl", "FC", "{:.1f}", TG["free_cl"]),
                                  ("ph", "pH", "{:.2f}", TG["ph"])):
            v = num(r.get(key))
            st, _ = verdict(v, band)
            chips.append(f'<span class="chip c-{st}"><b>{lbl}</b>{f.format(v) if v is not None else "—"}</span>'
                         if v is not None else f'<span class="chip c-none"><b>{lbl}</b>—</span>')
        h = d["hours"]
        can_drill = d["date"] in drillable
        drill_attrs = (f' role="button" aria-label="Show the samples for {date:%-d %B}"'
                       if can_drill else
                       f' aria-label="{date:%-d %B} — its samples are older than '
                       f'the rows in the table below"')
        rowhtml.append(f'''<div class="drow{"" if can_drill else " drow-far"}" data-date="{d["date"]}"{drill_attrs}>
      <div class="dwhen"><span class="dd">{date.strftime("%a")}</span><span class="dm">{date.strftime("%-d %b")}</span></div>
      <div class="dstrip">{strip(d)}</div>
      <div class="dmeta">
        <span class="run" title="pump runtime"><i style="background:{C_PUMP}"></i>{h["pump"]:.1f}h</span>
        <span class="run" title="spa runtime"><i style="background:{C_SPA}"></i>{h["spa"]:.1f}h</span>
        <span class="run" title="sheer descent runtime"><i style="background:{C_SHEER}"></i>{h["sheer"]:.1f}h</span>
        <!-- No colour swatch. The series palette is validated as a SET -- three
             colours, checked for contrast on both surfaces and for separation
             under three kinds of colour vision deficiency -- and adding a
             fourth in passing would invalidate that check. Heater hours are
             text, which is also the non-colour channel the other three lanes
             are required to carry anyway. -->
        <span class="run" title="pool heater runtime">heater {h["heat"]:.1f}h</span>
        <!-- by_day() has computed a daily mean water temperature and a daily
             mean salt reading for every day in the history since it was
             written, and NOTHING displayed either. Meanwhile the Salt tile
             showed a lab figure from a different instrument while the cell had
             been measuring salt continuously the whole time. A computed value
             with no reader is how the next person concludes the feature
             exists. -->
        <span class="swg">{" · ".join(x for x in (
            f'cell {d["swg"]:.0f}%' if d["swg"] is not None else "",
            f'water {d["temp"]:.0f}°' if d["temp"] is not None else "",
            f'spa {d["spa_temp"]:.0f}°' if d["spa_temp"] is not None else "",
            f'salt {d["salt"]:.0f}' if d["salt"] is not None else "") if x)}</span>
        <!-- The day's weather, beside what the equipment did that day: the
             causes the fit cannot see from inside the pool. Text only, and
             absent rather than "—" on a day with none, so an install without
             [weather] reads exactly as it did. -->
        {(f'<span class="wx" title="weather that day, Open-Meteo">'
          f'{html.escape(weather_line(WX.get(d["date"])))}</span>')
         if weather_line(WX.get(d["date"])) else ""}
      </div>
      <div class="dchips">{"".join(chips)}</div>
    </div>''')
    if not rowhtml:
        rowhtml = ['<p class="empty">No equipment samples yet — the sampler writes one every 15 minutes.</p>']
    else:
        say = []
        if total_days > len(shown_days):
            first = dt.date.fromisoformat(days[len(shown_days) - 1]["date"])
            oldest = dt.date.fromisoformat(days[-1]["date"])
            # "and in the tables below" was the second half of this sentence and
            # it was not true: the samples table holds the newest few hundred
            # rows, which is four days, not thirty. The CSV is where the rest is.
            say.append(
                f'Showing the most recent {len(shown_days)} of {total_days} days, '
                f'back to {first:%-d %b}. {total_days - len(shown_days)} earlier '
                f'days — to {oldest:%-d %b} — are on file, in samples.csv.')
        n_drill = sum(1 for d in shown_days if d["date"] in drillable)
        if n_drill and n_drill < len(shown_days):
            edge = dt.date.fromisoformat(
                min(d["date"] for d in shown_days if d["date"] in drillable))
            say.append(
                f'The {n_drill} day{"" if n_drill == 1 else "s"} back to '
                f'{edge:%-d %b} can be opened in the samples table below — that '
                f'is as far back as the {MAX_RENDER:,} rendered rows reach. '
                f'Earlier rows are in the CSV rather than in this page, so those '
                f'days are shown here but do not open.')
        # CREDITED WHERE IT IS SHOWN. Open-Meteo's data is CC BY 4.0, which
        # asks for attribution beside the use, and the reader is owed the two
        # facts that qualify every figure: it is for a rounded location, not
        # this garden, and "provisional" is a model's figure the archive has
        # not yet replaced.
        if any(d["date"] in WX for d in shown_days):
            from . import weather as _wx
            say.append(
                f'Weather is Open-Meteo’s (CC BY 4.0) for the pool’s '
                f'location rounded to {_wx.ROUND_DEG:g}°: sun is the '
                f'day’s solar energy, air is the high and low. '
                f'“Provisional” marks a forecast model’s figure '
                f'that the archive has not yet replaced.')
        if say:
            rowhtml.append(f'<p class="dt-note">{" ".join(say)}</p>')

    # -- what to do next ------------------------------------------------------
    HEALTH = collector_health(samples, readings, leslies, weather_rows)
    TRAJ = trajectory(readings, samples, "free_cl")
    # Not even computed for the public build. Home is cut out of that page
    # whole, but "it is in a panel that gets removed" is the hidden-not-absent
    # argument this project refuses everywhere else: the computed index is a
    # fact about this household's water, so it never enters that assembly.
    SAT = None if public else current_saturation(samples)
    ACTS = actions(LAB, latest, TG, chems, HEALTH,
                   config.volume(CFG),
                   float(POOL.get("acid_pct", 31.45)), traj=TRAJ, DAILY=DAILY,
                   public=public, sat=SAT)
    # Equipment health: the filter, the cell, the heater. Private -- it is this
    # household's equipment, and its one control writes. All of it lives in
    # equipment.py; these lines only hand it what the loaders already read.
    from . import equipment as _equipment, audit as _audit, fit as _cellfit
    EQUIP = None if public else _equipment.assess(
        samples, readings, chems, rows(_equipment.FILE), _audit.load(CFG),
        dt.datetime.now(), when, num,
        # fit.py's k_prod, window by window: the same estimator as "What
        # moves this pool", so the cell's yield and that table's "chlorine
        # the salt cell makes" cannot disagree about one coefficient.
        fit=lambda r, s: _cellfit.cell_rate(
            r, s, chems,
            [(lab, "WaterGuru lab"), (leslies, "Leslie's"), (manual, "By hand")],
            WX, config.volume(CFG)),
        salt_low=(TG.get("salt") or (None,))[0], cfg=CFG, weather=WX)
    ACTS += _equipment.actions(EQUIP)
    # The WaterGuru cassette, forecast from its own count (cassette.py), and
    # the vendor's dosing advice beside this page's (advice.py). Private: the
    # household's device and the household's water. The pod's own "replace
    # cassette" alert is folded INTO the forecast's item, so the page says one
    # thing about the cassette rather than two; the public build keeps the
    # alert-only item it always had.
    from . import advice as _advice, cassette as _cassette
    POD_FC = None if public else _cassette.forecast(
        rows("pod.csv"), dt.datetime.now(), when, num)
    if POD_FC:
        _said = "; ".join(a["consumable"] for a in ACTS if a.get("consumable"))
        ACTS = [a for a in ACTS if not a.get("consumable")] + \
            _cassette.actions(POD_FC, _said)
    if not public:
        _now_t = {k: (DAILY.get(k) or LAB.get(k) or {}).get("measured")
                  for k in set(_advice.MEASURE.values())}
        ACTS += _advice.unmatched(_advice.attach(
            ACTS, _advice.current(rows("wg_advice.csv"), _now_t, when)))
    # Anomalies: what is wrong THIS hour -- a heater with no water through it,
    # a spa too hot, a freezing night with the pump stopped. Private, like
    # equipment health. watch.anomaly_inputs() is what bin/watch hands the
    # same detector, so the alert and this list cannot disagree; long_runs is
    # equipment's answer, handed through rather than computed twice.
    from . import anomaly as _anomaly, watch as _watch
    ANOM = None if public else _anomaly.detect(
        samples, dt.datetime.now(), when, num, cfg=CFG,
        long=(EQUIP or {}).get("long"),
        **_watch.anomaly_inputs(CFG, samples))
    _an_acts = _anomaly.actions(ANOM)
    # An open serious anomaly goes FIRST: a heater firing with no water
    # through it outranks any dose, and outranks a volume nobody has set.
    ACTS = ([a for a in _an_acts if a["pri"] == "fix"] + ACTS
            + [a for a in _an_acts if a["pri"] != "fix"])
    # What keeping it balanced takes, by the week and the year. Private: it is
    # this household's consumption, read off this household's record.
    from . import upkeep as _upkeep
    UPKEEP = None if public else _upkeep.estimate(
        days, samples, chems, readings, config.volume(CFG), current_ta(),
        float(POOL.get("acid_pct", 31.45)), (TG.get("cya") or (None,) * 3)[1],
        dt.datetime.now(), when, num, prices=household_prices())
    # What is on the shelf, and how long it lasts at that rate. Private for the
    # reason the upkeep is: it is this household's cupboard.
    STOCK = None if public else stock_now(UPKEEP)
    ACTS += stock_actions(STOCK)
    PRI = {"do": ("Do this", "act-do"), "fix": ("Fix", "act-fix"),
           "watch": ("Keep an eye on", "act-watch")}
    # The badge counts only what is actionable now. Counting "keep an eye on"
    # items too would make the number permanent, and a badge that is always lit
    # is a badge nobody reads.
    n_now = len([a for a in ACTS if a["pri"] in ("do", "fix")])
    badge = (f'<span class="badge" aria-label="{n_now} things to do">{n_now}</span>'
             if n_now else "")
    if ACTS:
        # A RANKED LIST OF POURS IS A QUEUE, NOT A TO-DO LIST.
        #
        # The page states its own governing rule twice — one change at a time,
        # give it a week — and then offered two "Do this" cards, each with a
        # dose, with nothing between them saying which comes first or that the
        # second should wait. A reader who is not the author does both on
        # Saturday, and by this page's own argument neither can then be
        # credited with whatever happens. The chemistry tab has the right answer
        # ("Calcium first, then pH") and Home did not carry it.
        #
        # The ordering is already by consequence, so the first item that pours
        # something IS the one to do; every later pour is labelled as next and
        # says what it is waiting on. Items with no dose — a stale collector, a
        # cassette to order, a volume nobody has set — are not water changes and
        # are not queued behind one.
        poured = 0
        rows_ = []
        for a in ACTS:
            tag, cls = PRI[a["pri"]]
            queued = ""
            if a["dose"]:
                poured += 1
                if poured > 1:
                    tag = "Then, once that has settled"
                    queued = ('<p class="a-n">Wait for the change above to finish '
                              'before adding this. Two adjustments in flight at once '
                              'cannot be told apart afterwards, and the usual result '
                              'is overshooting in the other direction.</p>')
            rows_.append(
                f'<li class="{cls}">'
                f'<div class="a-h"><span class="a-tag">{html.escape(tag)}</span>'
                f'<h3>{html.escape(a["title"])}</h3></div>'
                f'<p class="a-d">{a["detail"]}</p>'
                + (f'<p class="a-dose"><b>{html.escape(a["dose"])}</b></p>' if a["dose"] else "")
                # The vendor's second opinion (advice.py), already escaped there.
                + (f'<p class="a-n">{a["vendor"]}</p>' if a.get("vendor") else "")
                + queued
                + (f'<p class="a-n">{html.escape(a["note"])}</p>' if a["note"] else "")
                # Where the number came from and how old it is. Prose that states
                # a figure goes stale; a prescription that states one without
                # saying when it was measured goes stale silently.
                + (f'<p class="a-src">from {html.escape(a["src"])}</p>'
                   if a.get("src") else "")
                + action_link(a)
                + '</li>')
        acts_block = f'<ol class="actions">{"".join(rows_)}</ol>'
    else:
        acts_block = ('<div class="card"><p class="empty">Nothing needs doing. Every '
                      'measure is inside its range and every source has reported '
                      'recently.</p></div>')

    # -- where the two instruments disagree -----------------------------------
    # Ordered by relative gap, because the ordering IS the finding: it says which
    # measures actually moved between the two samples and which held steady.
    if DISAGREE:
        cmp_rows = "".join(
            f'<tr><td>{html.escape(MEASURE_NAMES.get(d["m"], d["m"]))}</td>'
            f'<td class="n">{d["a"]:g}</td>'
            f'<td class="n">{d["b"]:g}</td>'
            f'<td class="n gap-{"wide" if d["material"] else "ok"}">'
            f'{d["diff"]:+g}<span class="rel">{d["rel"]*100:.0f}%</span></td>'
            f'<td>{"moved, or the labs read differently" if d["material"] else ("too small to read into" if d["rel"] > 0.2 else "steady")}</td>'
            f'</tr>' for d in DISAGREE)
        material = [d for d in DISAGREE if d["material"]]
        gap_days = ""
        d0, d1 = when(pair[0][0].get("measured")), when(pair[1][0].get("measured"))
        if d0 and d1: gap_days = f"{abs((d1 - d0).days)} days"
        if material:
            names = ", ".join(MEASURE_NAMES.get(d["m"], d["m"]).lower() for d in material)
            verdict_line = (f'Over the {gap_days} between them, <b>{html.escape(names)}</b> '
                            f'moved by more than that. Whether the pool changed or the labs '
                            f'differ is not decidable from this table — the chemical log is '
                            f'what settles it, since one dose of acid takes this pool\'s '
                            f'alkalinity down by about that much.')
        else:
            verdict_line = (f'Nothing moved materially in the {gap_days} between them, which '
                            f'is the strongest evidence available that both labs are '
                            f'measuring the same pool.')
        cmp_html = f'''<div class="card">
      <div class="scroll"><table>
        <thead><tr><th>Measure</th>
        <th>{html.escape(pair[0][1])}<br><span class="th2">{html.escape(pair[0][0].get("measured","")[:10])}</span></th>
        <th>{html.escape(pair[1][1])}<br><span class="th2">{html.escape(pair[1][0].get("measured","")[:10])}</span></th>
        <th>Change</th><th></th></tr></thead>
        <tbody>{cmp_rows}</tbody></table></div>
      <p class="sub" style="margin:14px 0 0">Neither column is averaged into the
      other — a mean would erase the only thing this table is for. A gap counts as
      real only when it is both proportionally large and big enough in absolute
      terms to change what you would do; copper at 0.1 against 0.2 is half the
      value and still the same conclusion. {verdict_line}</p>
    </div>'''
    else:
        cmp_html = ('<p class="empty">Only one lab source so far — nothing to '
                    'cross-check against yet.</p>')

    # -- model readiness ------------------------------------------------------
    # WHAT A PAIRED DAY IS, COUNTED ONCE.
    #
    # Three things were wrong in one sentence. It counted CSV ROWS, and both
    # labs return their whole history on every pull — nine rows for six
    # readings, a 50% overstatement, with collect_wg.py carrying a comment
    # saying exactly this. It counted READINGS while promising PAIRED DAYS, and
    # printed the day count beside them, so the binding constraint was on screen
    # and not in the arithmetic. And the countdown ran on the reading count, so
    # the page and the Pool chemistry tab stated two different numbers for the
    # same quantity.
    #
    # A paired day is a day that has BOTH a chemistry reading and equipment
    # runtime, which is what fitting a coefficient actually needs. Distinct
    # measurement timestamps, the same dedup key the collectors use.
    # [:16] is the key chemistry.what_the_data_supports() and trajectory()
    # already dedup on, so all three agree on how many readings there are.
    n_read = len({(r.get("measured") or "")[:16] for r in readings if r.get("measured")})
    n_days = len(days)
    paired = [d for d in days if d["reading"] and sum(d["hours"].values()) > 0]
    n_pair = len(paired)
    # THE COUNTDOWN IS GONE BECAUSE THE FIT EXISTS. This sentence used to end
    # "needs about 30 paired days; N more to go. Until then this page is a
    # record, not a model" -- a promise about a fit nothing performed. The fit
    # now says for itself, per coefficient, how many days it used and what
    # would settle the rest, so a second, rounder threshold here would be a
    # second answer to the same question.
    model = (f'<p class="sub" style="margin:0 0 12px"><b>{n_read}</b> chemistry '
             f'reading{"s" if n_read != 1 else ""} against <b>{n_days}</b> '
             f'day{"s" if n_days != 1 else ""} of equipment runtime, which pair up '
             f'on <b>{n_pair}</b> day{"s" if n_pair != 1 else ""}.</p>')

    # -- what moves this pool --------------------------------------------------
    # THEORY.md's coefficient table, fitted. Private for the reason the
    # saturation index is: every figure is this household's water. Not even
    # computed for the public build -- "it is in a panel that gets cut" is the
    # hidden-not-absent argument, and HOUSEHOLD_FIT_MARK on the leak list is
    # what says so if that ever stops being true.
    #
    # A FIT THAT RAISES DOES NOT TAKE THE PAGE WITH IT. It reads every file the
    # household has and runs a regression over them, and a render that dies
    # takes Pool control with it. The failure is printed where the fit would
    # have been, by name, so it is not quiet either.
    FIT_HTML = ""
    if not public:
        from . import fit as _fit
        try:
            FIT = _fit.analyse(
                samples, readings, manual, chems,
                [(lab, "WaterGuru lab"), (leslies, "Leslie's"), (manual, "By hand")],
                WX, config.volume(CFG), float(POOL.get("acid_pct", 31.45)))
            FIT_HTML = _fit.block(FIT)
        except Exception as e:                       # noqa: BLE001
            print(f"  the coefficient fit failed: {type(e).__name__}: {e}",
                  file=sys.stderr)
            FIT_HTML = (f'<div class="card" data-fit="household"><p class="empty">'
                        f'The fit could not run on this record '
                        f'({html.escape(type(e).__name__)}). Everything else on '
                        f'this page is unaffected.</p></div>')

    # -- raw tables (the non-colour route to every number on this page) --------
    # Only the authenticated build carries download links. The route is gated
    # anyway, so a link in the public file would merely be a 401 the reader
    # cannot act on — and the public build's rule is that private things are NOT
    # IN THE FILE rather than hidden in it.
    def src(name):
        return None if public else name

    tables = "" if public else (data_table("WaterGuru pod readings", readings,
                    ["measured", "free_cl", "ph", "water_temp", "skimmer_flow", "status", "alerts"],
                    source=src("readings.csv"))
              + data_table("WaterGuru lab (mailed-in sample)", lab,
                      ["measured", "ta", "ch", "cya", "salt", "phosphates",
                       "copper", "iron", "saturation_index"], source=src("lab.csv"))
              + data_table("Leslie's in-store tests", leslies,
                      ["measured", "score", "free_cl", "total_cl", "ph", "ta", "ch",
                       "cya", "iron", "copper", "phosphates", "salt", "issues"],
                      source=src("leslies.csv"))
              # EVERY column the form accepts. Five of the eleven measures it
              # stores -- total_cl, phosphates, copper, iron, saturation_index --
              # were absent here, and the row-detail dialog reads its field names
              # off this header, so it inherited the same blind spot. Somebody
              # who typed a saturation index had no way to confirm it was kept
              # short of the export. data_table already scrolls wide tables.
              + data_table("Entered by hand", manual,
                      ["measured", "source", "ph", "free_cl", "total_cl", "ta",
                       "ch", "cya", "salt", "phosphates", "copper", "iron",
                       "saturation_index", "note", "by"], source=src("manual.csv"),
                      # WHERE THEY WERE RECORDED IS ONLY SAYABLE WHERE THAT
                      # SCREEN EXISTS. This named the Settings tab
                      # unconditionally, and this table is in BOTH builds — so
                      # the public-prose assertion added a few commits ago
                      # refused the render outright the moment manual.csv held
                      # a single row. Recording one hand reading through the UI
                      # broke bin/render, and with it cron's six-hourly render.
                      # Latent only because this household has no manual.csv.
                      #
                      # The assertion was right and the prose was wrong, which
                      # is the direction to prefer — but a build that fails on
                      # ordinary data is still a defect, and this one was found
                      # by two review lanes hitting it while doing other work
                      # rather than by anything here.
                      note=("Test-kit and strip results"
                            + ("" if public else " recorded on the Settings tab")
                            + ". Reconciled with the pod and both labs the same "
                            "way they are with each other: most recent wins per "
                            "measure, never averaged. That now includes pH and "
                            "free chlorine, which used to reach the page only "
                            "from a WaterGuru pod."))
              # The five equipment columns that had no historical view anywhere:
              # not the day strip, not this table, and so not the row detail
              # either. The notifier mails about every heater edge and there was
              # nowhere in the product to look up when the heater ran.
              + data_table("AqualinkD controller samples", samples,
                      ["ts", "pump", "pump_rpm", "pump_watts", "swg_pct", "salt_ppm",
                       "pool_temp", "air_temp", "spa", "sheer",
                       "pool_light", "spa_light", "pool_heat", "spa_heat",
                       "solar_valve", "freeze", "pool_set", "spa_set", "freeze_set"],
                      source=src("samples.csv"),
                      note="One row every fifteen minutes, so this is the table that "
                           "grows. Filtering and sorting act on the rows in the page, "
                           "which is the most recent window rather than the whole file "
                           "\u2014 a date older than that is in the CSV, not here. "
                           "Click any row to see it in full; click a day in "
                           "\u201cWhat the pool did\u201d to jump to that day, if "
                           "that day is one of the ones this window reaches."))

    alerts = latest.get("alerts") or ""
    alert_html = (f'<div class="alerts" style="margin:14px 0 0">'
                  f'<b>WaterGuru, in its own words</b> {html.escape(alerts)}</div>'
                  if alerts else "")

    from . import chemistry, panels     # imported here: both read render's loaders
    from . import markup as _markup
    from . import collection as _collection
    from . import info as _info
    from . import policies as _policies
    from . import assistant as _assistant

    # Shown to a reader whose role is `view`, on the three tabs that can act.
    # Rendered for everybody and revealed by the page script, because the page
    # is one file and cannot be built per person. Hidden means hidden, not
    # absent: without a sentence saying why, a screen of greyed-out controls
    # reads as a broken product rather than a deliberate permission.
    #
    # THE LEVEL IS WRITTEN BY THE PAGE SCRIPT, not baked in here. This sentence
    # used to read "You are signed in with view-only access" and was revealed to
    # everybody below admin -- so an `operate` reader saw it on a Pool control
    # tab whose every control was enabled for them. The empty span is filled in
    # once /api/health has said which level this actually is.
    ROLE_NOTE = (
        '<div class="v-warn role-note" hidden style="margin-bottom:14px">'
        + icon("alert", 15)
        + ' <b>You are signed in with <span class="role-note-what">limited '
        'access</span></b> The controls on this tab are shown so you can see '
        'what the pool can do, and the ones you may not use are disabled. '
        'Whoever administers this install can change that in Settings.</div>')

    def wrap(html_, pid, role_note=False):
        body, nav = with_subnav(html_, pid)
        return nav + (ROLE_NOTE if role_note else "") + body

    page = fill(TEMPLATE,
        css=style.CSS, extra_css=(chemistry.EXTRA_CSS + _equipment.EXTRA_CSS
                                  + _anomaly.EXTRA_CSS),
        anomalies=_anomaly.section(ANOM, CFG, has_samples=bool(samples)),
        equipment=_equipment.section(EQUIP, name_svg),
        equipment_js=_equipment.JS,
        chemistry_panel=wrap(chemistry.panel(public=public), "chem"),
        # THE PRIVATE PANELS ARE NOT COMPUTED FOR THE PUBLIC BUILD. They were
        # rendered in full and then cut out below -- Collection and Ask alone
        # were about half of the public render's time. The excision still runs
        # and still asserts, over panels that are now empty to begin with.
        control_panel=("" if public else
                       wrap(panels.control_panel(), "ctl", role_note=True)),
        help_panel=wrap(helpdoc.help_panel(public=public), "help"),
        volume_panel=wrap(panels.volume_panel(public=public), "vol"),
        # The public page had no way in at all: the control tab is simply absent,
        # so the only route to it was knowing to type /admin.html. Somebody who
        # owns the pool should not have to be told the URL of their own
        # dashboard. On the authenticated build this becomes the identity the
        # proxy asserted, which is also the quickest way to see that sign-in is
        # actually working rather than silently letting everyone through.
        signin=('<a class="signin" href="/admin.html" rel="nofollow">'
                + icon("plug", 14) + '<span>Sign in</span></a>') if public else
               ('<span class="whobox" id="whobox" hidden>'
                # A DISCLOSURE, NOT A MENU. role="menu" promised arrow keys,
                # roving focus and menuitem semantics, none of which the page
                # implemented; a button that shows a link is what this is.
                '<button type="button" class="whoami" id="whoami" aria-expanded="false" '
                'aria-controls="whomenu"></button>'
                '<span class="whomenu" id="whomenu" hidden>'
                # No URL means no entry. An anchor with href="" reloads the
                # current page, so a menu item reading "Sign out" that silently
                # does not is worse than the absence of one.
                + (f'<a class="signout" rel="nofollow" '
                   f'href="{html.escape(_signout_url(), quote=True)}">Sign out</a>'
                   if _signout_url() else
                   '<span class="signout dim">Sign out is not '
                   'configured \u2014 set [site] proxy_host and host</span>')
                + '</span></span>'),
        icon_volume=icon("shapes", 15),
        # Both filled from [site]; with nothing configured the notice says
        # "signed out of poolhound" and stops, rather than naming a domain the
        # reader has never heard of.
        # AS DATA, NOT AS MARKUP. Both used to be pasted raw into a JS string
        # that went into innerHTML -- config text becoming HTML and an href.
        # They are JSON now, and the notice is built with DOM calls; the host
        # is URL-encoded by the page, where the URL is assembled.
        signout_scope=_markup.script_json(_signout_domain()),
        signout_host=_markup.script_json(_site("host")),
        # THE MASTHEAD SAID HOW THE POOL WAS DOING, ON THE PAGE THAT NO LONGER
        # DOES. Moving Home behind the sign-in was a decision about whose
        # readings these are -- and then the header above it went on telling
        # every anonymous visitor "NEEDS ATTENTION" and "last reading 8 days
        # ago", which is the headline of the dashboard that had just been taken
        # away, printed in larger type. Half a privacy change is a privacy
        # change that reads as one.
        #
        # Emitted as whole elements rather than as blanked-out contents, so the
        # public masthead has no empty pill sitting in it waiting to be noticed.
        # AND IT HAS TO READ AS A SENTENCE IN BOTH STATES. "last reading " was
        # a fixed prefix with the age appended, so an install with nothing in
        # it yet said "last reading no reading yet" — the empty case written as
        # if it were the ordinary one with a hole in it. An install with no
        # readings is the first thing a new deployment sees.
        # NO "last reading " PREFIX ANY MORE. The age now names its own source
        # — "panel 2 minutes ago · pod 19 hours ago" — so the prefix would read
        # "last reading panel 2 minutes ago", and the prefix was the half of
        # the sentence doing the misleading: one source, unqualified, standing
        # for the whole product. The empty case still has to read as a
        # sentence, which is why it is a whole alternative rather than this one
        # with a hole in it: an install with nothing in it yet once said "last
        # reading no reading yet".
        freshness=("" if public else
                   f'<span class="age">'
                   f'{html.escape(age) if age else "no readings yet"}'
                   f'</span>'),
        verdict=("" if public else
                 f'<span class="grade {html.escape(overall)}" '
                 f'title="{html.escape(overall_title)}">'
                 f'{html.escape(overall_word)}</span>'),
        # What this is, and then the three things it does. The same block in
        # both builds — the public page and the signed-in page are the same
        # product.
        #
        # ASSEMBLED FROM info.PURPOSE, not typed here. It names the three
        # problems this exists to solve, and it was typed here once: the
        # original described only the measurement half, leaving the two things
        # a reader is most likely to have come for — reaching the controller,
        # and working out the volume — unmentioned on the page that offers
        # them. That was fixed, and then the landing page's own opening
        # section made the identical cut, because the three were a sentence in
        # this file rather than a fact anything could read. They are now in
        # one place and both readers take them from it.
        masthead=_info.masthead(public),
        page_title=html.escape(_info.page_title(), quote=True),
        description=html.escape(_info.WHAT_IT_IS, quote=True),
        icon_help=icon("book", 15),
        icon_policies=icon("shield", 15),
        policies_panel=wrap(_policies.panel(public=public), "policies"),
        policy_links=_policies.footer_links(),
        chemicals_panel=("" if public else
                         wrap(panels.chemicals_panel(UPKEEP, STOCK), "dose",
                              role_note=True)),
        collection_panel=("" if public else
                          wrap(_collection.panel(public=public), "col")),
        info_panel=wrap(_info.panel(public=public), "info"),
        ask_panel="" if public else wrap(_assistant.panel(public=public), "ask"),
        # THE MARK, ON THE TAB THAT IS NAMED AFTER IT. One drawing, from
        # brand.py, at the size the other tab glyphs use -- so the landing tab
        # is recognisable as this product rather than as another line icon.
        mark_tab=_brand.mark(15),
        # AND THE FAVICON, WHICH WAS A THIRD DRAWING OF THE MARK. It was a
        # hand-typed drop on its own -- no pool, a colour literal instead of
        # the palette -- sitting in the template where brand.py could not see
        # it. seams.py guards the mark by its POOL path, so a copy carrying
        # only the drop was invisible to the one check that exists to stop
        # exactly this. It is the same drawing as the masthead now, and the
        # seam has a second pattern that would have caught it.
        favicon=_favicon_href(),
        collection_badge="" if public else _collection_badge(),
        settings_panel=("" if public else
                        wrap(panels.settings_panel(), "set", role_note=True)),
        catalogue=panels.catalogue_json(public=public),
        glossary=_markup.script_json(GLOSSARY),
        saved_shape=panels.saved_shape_json(public=public),
        templates=panels.templates_json(),
        refill_units=panels.refill_units_json(),
        spa_templates=panels.spa_templates_json(),
        generated=dt.datetime.now().strftime("%a %-d %b %Y, %H:%M"),
        alert_html=alert_html, tiles="".join(tiles),
        setup="" if public else setup_card(setup_missing(
            config.volume(CFG), bool(readings or lab or leslies or manual),
            bool(WX) or _wx_configured(), bool(samples))),
        fc_chart=fc_chart, ph_chart=ph_chart, temp_chart=temp_chart,
        rain_chart=rain_chart_html, air_chart=air_chart_html,
        calcium=calcium_html,
        fc_state=fc_state, ph_state=ph_state,
        rows="".join(rowhtml), model=model, fit=FIT_HTML, tables=tables,
        power="" if public else power_block(
            energy(days, samples, rated=config.pump_watts(CFG),
                   cost=config.kwh_cost(CFG)),
            config.pump_watts(CFG), config.kwh_cost(CFG),
            traj=TRAJ,
            # The midpoint of this pool's own band, which knows about the salt
            # cell and the cyanuric acid, rather than a generic 3 ppm.
            fc_target=(TG.get("free_cl") or [None, None, None])[1]),
        nowstrip="" if public else now_strip(samples),
        cmp_html=cmp_html, trend_range=range_bar(),
        actions=acts_block, badge=badge,
        labcharts=labcharts or '<p class="empty">No lab results yet.</p>',
        c_pump=C_PUMP, c_spa=C_SPA, c_sheer=C_SHEER,
        sheer_label=html.escape(_lanes()[2][2]),
        nsamples=len(samples), source=html.escape(CFG.get("_source", "")),
        # ONE MARK, from brand.py. The masthead used to hand-inline the
        # paths, which is how the product came to have two drawings of
        # its own logo that could drift apart.
        mark=_brand.mark(26),
        version=html.escape(version_string()),
        # The role vocabulary and the controls each level may use, from
        # access.py, so the page and the server cannot disagree about either.
        # json.dumps gives a JS literal that cannot carry an unescaped quote
        # into the script -- the selectors are CSS, which is allowed apostrophes.
        pending_gives_up_ms=int(_CMD.PENDING_GIVES_UP_S * 1000),
        role_levels=json.dumps(list(_access.LEVELS)),
        role_operate=json.dumps(_access.ui_selector("operate")),
        role_admin=json.dumps(_access.ui_selector("admin")),
        schedule_js=_schedule_ui.SCRIPT,
        programs_js=_programs_ui.script(),
        scenes_js=_scenes_ui.SCRIPT,
    )
    # Home's sections live in the template itself, so its nav is inserted after
    # the page is assembled rather than around a pre-built string.
    m = re.search(r'<div class="panel" id="tab-home" role="tabpanel"[^>]*>(.*?)</div><!-- /home -->',
                  page, re.S)
    if m:
        body, nav = with_subnav(m.group(1), "home")
        page = page[:m.start(1)] + nav + body + page[m.end(1):]

    # EVERY GATED ROUTE THE SCRIPT CALLS HAS A CONTROL, OR SAYS IT HAS NONE.
    #
    # The page dims what this reader may not use, from access.ROLE_UI. A route
    # that reaches the script without an entry there is a live button for
    # somebody who will be refused when they press it -- which is how the
    # Refresh control, the lab-correction form and the calculator's two Save
    # buttons each stayed enabled for a `view` reader. Checked against the
    # rendered page rather than against a list, so adding a fetch() is what
    # trips it.
    #
    # Both builds, and the check runs on the full page BEFORE the excision: the
    # public build has the private script cut out of it, so running this after
    # would pass by having nothing left to check.
    _called = set(re.findall(r"fetch\(\s*'(/api/[a-z0-9/-]+)'", page))
    _ungoverned = sorted(r for r in _called
                         if r in _access.NEEDS and r not in _access.ROLE_UI)
    if _ungoverned:
        raise ValueError(
            f"the page script calls {_ungoverned}, which access.NEEDS gates, and "
            f"access.ROLE_UI names no control for. A reader below that level "
            f"sees a live control and gets a 403 on press. Add a selector — or "
            f"an empty string, which says deliberately that there is nothing to "
            f"dim.")

    if public:
        # What the page weighed before anything was cut out of it, for the size
        # floor below. Measured here rather than guessed, so the invariant is
        # about THIS render rather than about a number somebody typed in 2026.
        size_before = len(page)
        # Remove the private panels and their tabs outright, then assert they are
        # gone. An assertion rather than a comment because this is the line
        # between "chemistry nerds can look" and "anybody can read my address and
        # turn on my heater", and it should fail loudly rather than drift.
        # Anything marked private is operator detail that happens to sit
        # outside a panel — the config path in the footer, the refresh control
        # that spends API calls. Stripped by class rather than by listing every
        # one, so a future addition is covered by marking it rather than by
        # remembering to update a regex here.
        page = strip_elements(page, r'<span[^>]*\sclass="[^"]*\bpriv\b[^"]*"[^>]*>', "span")
        page = strip_elements(page, r'<div[^>]*\sclass="[^"]*\bpriv\b[^"]*"[^>]*>', "div")
        page = strip_elements(page, r'<div class="refresh-wrap">', "div")
        # Script is stripped by the same principle as markup. A control handler
        # that survives into the public page is dead code rather than a hole —
        # it finds no buttons and returns — but it still reads as an oversight
        # to anybody who views source, and the next one might not be inert.
        page = re.sub(r"/\* priv:start \*/.*?/\* priv:end \*/", "", page, flags=re.S)

        # EVERY TAB IS CLASSIFIED, OR THE BUILD STOPS.
        #
        # The excision below is a DENYLIST: it removes the three tabs named in
        # PRIVATE_TABS and leaves everything else standing. So a tab added to
        # the template is public by default, and is public SILENTLY -- it is in
        # neither tuple, no check here mentions it, and the leak list only
        # catches it if its markup happens to contain a route or an address.
        # That is the wrong default for this project: the entire reason the
        # builds are two files rather than one page with things hidden is that
        # a mistake should "fail by showing too little". A denylist fails by
        # showing too much.
        #
        # Deriving the private set from the tabs that are actually present
        # instead -- everything not declared public -- would close it, but
        # silently in the other direction: a new private tab would vanish from
        # the public page with nobody told it had been classified. So the build
        # refuses to guess. A tab goes in one tuple or the other, deliberately.
        seen = declared_tabs(page)
        unclassified = sorted(seen - set(PUBLIC_TABS) - set(PRIVATE_TABS))
        if unclassified:
            raise ValueError(
                f"tab(s) {unclassified} are in the page and in neither PUBLIC_TABS "
                f"nor PRIVATE_TABS. The public build strips what PRIVATE_TABS "
                f"names and keeps the rest, so an unclassified tab ships to "
                f"anonymous visitors. Add it to one of the two tuples in "
                f"render.py -- whichever is right -- rather than letting the "
                f"default decide.")
        # And the other direction: a tuple naming a tab the page does not have
        # is a rule protecting nothing, which is how a renamed tab becomes an
        # exposure. Checked against the authenticated page, where all of them
        # are still present.
        declared = set(PUBLIC_TABS) | set(PRIVATE_TABS)
        if declared - seen:
            raise ValueError(
                f"PUBLIC_TABS/PRIVATE_TABS name tab(s) {sorted(declared - seen)} "
                f"that are not in the page. If one was renamed, the tuple still "
                f"guards the old spelling and the new one falls through to "
                f"public.")

        # EVERY PANEL IS CUT AT ITS OWN END MARKER, and nothing is cut any
        # other way. There used to be a fallback here that ran to "the next
        # panel or the end of <main>" for the four panels that carried no
        # terminator -- and a lazy match with a lookahead is exactly the
        # pattern that removes one element too many when the markup moves,
        # which is the failure the size check downstream was invented to
        # notice AFTER the fact. All nine panels now carry `<!-- /tab -->`,
        # the delimited form is the only form, and a panel whose marker is
        # missing stops the build instead of being swept up by its neighbour.
        for tab in PRIVATE_TABS:
            page, n = re.subn(
                rf'<div class="panel" id="tab-{tab}".*?</div><!-- /{tab} -->\n?',
                "", page, flags=re.S)
            if n != 1:
                raise ValueError(
                    f"the {tab} panel was matched {n} time(s) by its end marker "
                    f"`<!-- /{tab} -->`. A private panel that cannot be cut "
                    f"exactly is a private panel that ships, or a cut that runs "
                    f"into the next one.")
            page, n = re.subn(rf'<button role="tab" data-tab="{tab}".*?</button>\n?',
                              "", page, flags=re.S)
            if n != 1:
                raise ValueError(
                    f"the {tab} nav button was matched {n} time(s); its panel is "
                    f"gone and the button that reaches it is not.")
        # The generic patterns live here; the household-specific ones come from
        # config.toml, which is not in this repository.
        #
        # The street name used to be on this list, which meant the check that
        # existed to keep the address out of the public page was itself
        # publishing it to everybody who read the source. A guard that has to
        # name the secret cannot live in the open — hence never_publish.
        # Every endpoint that writes, reads a credential, or spends an API call.
        # The markup for these panels was already stripped, but the SCRIPT that
        # drives them was not, and the assertion did not name them — so nine
        # write endpoints sat in the public page, inert but legible to anyone
        # who viewed source. Listing them is what stops that recurring.
        #
        # DERIVED, NOT TYPED. This list was hand-written, and a hand-written
        # list of "every private route" is wrong the moment somebody adds one:
        # /api/export — admin-only, hands out the whole history — was never on
        # it, so a fetch of it in the public script passed the build. The routes
        # are already enumerated, once, in access.NEEDS, which is the file that
        # decides who may call them; taking the list from there means a new
        # route is covered by existing rather than by remembering. A route
        # missing from NEEDS already requires admin, so it fails there instead.
        #
        # A route that is a PREFIX of a public one is matched quoted, so
        # /api/pool-shape cannot match the /api/pool-shape/compute the
        # calculator needs and which stays.
        from . import server as _server
        _private = set(_access.NEEDS) - set(_server.PUBLIC_POST) - {"/api/health"}
        _routes = []
        for r in sorted(_private):
            if any(pub.startswith(r + "/") for pub in _server.PUBLIC_POST):
                _routes.append("'" + re.escape(r) + "'")
            else:
                _routes.append(re.escape(r))
        # The legacy credential FILE PATHS. One of these — ~/.waterguru — shipped
        # in the public build inside a "what to do next" instruction, in the
        # build whose premise is that no token path survives into it. The three
        # are enumerated in vault.SERVICES; taken from there so a fourth service
        # is covered by existing rather than by remembering.
        from . import vault as _vault
        _legacy = [re.escape(str(spec["legacy"]))
                   for spec in _vault.SERVICES.values() if spec.get("legacy")]
        # data-lsi="household" is chemistry.saturation_household()'s marker:
        # this pool's computed saturation index, at this household's water and
        # spa temperatures. Pool chemistry is public and that card sits inside
        # it, so nothing about the tab excision removes it -- the card is not
        # rendered for the public build at all, and this is what says so if
        # that ever stops being true.
        patterns = [r"192\.168\.\d+\.\d+", r"/Users/", r"smtp_credentials",
                    r"agent\.token", r"ctl-circuits", r"ctl-hist",
                    r"priv:start", HOUSEHOLD_LSI_MARK, HOUSEHOLD_FIT_MARK,
                    UPDATE_NOTICE_MARK] + _legacy + _routes
        patterns += [re.escape(str(s)) for s in
                     (CFG.get("site", {}).get("never_publish") or [])]
        # And the other direction. The excision above removes markup and script
        # by pattern, and nothing checked that it stopped where it was meant to:
        # the leak list catches a private thing SURVIVING, and nothing caught
        # public machinery being DESTROYED. A regex that reached one element too
        # far would have taken the calculator with it and still passed every
        # check here, because "the page does not contain a control endpoint" is
        # equally true of a page with nothing on it.
        missing = [m for m in PUBLIC_MUST_SURVIVE if not re.search(m, page)]
        if missing:
            raise ValueError(f"the public build LOST {missing} — the excision took "
                             f"machinery the public page needs; refusing to write it")

        thin = [(pat, n, len(re.findall(pat, page)))
                for pat, n in PUBLIC_MUST_SURVIVE_COUNTS
                if len(re.findall(pat, page)) < n]
        if thin:
            raise ValueError(
                "the public build has been HOLLOWED OUT: " +
                "; ".join(f"{pat} appears {got} times, at least {n} expected"
                          for pat, n, got in thin) +
                ". The tabs are there and their contents are not, which every "
                "other check here reads as success.")

        if len(page) < PUBLIC_MIN_BYTES:
            raise ValueError(
                f"the public build is {len(page):,} bytes, cut from {size_before:,}, "
                f"and the floor is {PUBLIC_MIN_BYTES:,}. The public page is an "
                f"explanation, a chemistry reference, a calculator and a help "
                f"document — none of which grows or shrinks with the pool — so a "
                f"page this small is one the excision took a panel out of. "
                f"Refusing to write it.")

        # A link the public reader cannot follow. Help points at other tabs on
        # purpose -- that was the missing half of "if you do not understand this
        # tab, read Help" -- and _tablink() names a private tab in plain text
        # instead of linking it. That was verified once by hand and then
        # regressed the moment a sentence was added without the helper, which is
        # what an invariant checked by a person rather than by the build always
        # does. Dead tab links now fail the build.
        dead = sorted(set(re.findall(
            r'data-tab-link="(' + "|".join(PRIVATE_TABS) + r')"', page)))
        if dead:
            raise ValueError(
                f"the public build links to private tab(s) {dead} — a reader "
                f"following one lands nowhere. Use help._tablink(..., public), "
                f"which names the tab in plain text instead.")

        # AND PROSE THAT NAMES ONE. The assertion above catches a LINK; six
        # instructions shipped as plain text — "Log it on the Chemicals tab",
        # "Record one on Settings" — telling anonymous readers to use screens
        # that are not in their file. One of them named a credential path.
        # "<Tab> tab" is how an instruction reads, and it is specific enough not
        # to catch the ordinary words: the chemistry prose says "chemicals" and
        # "settings" constantly and means neither screen.
        #
        # Help is exempt: it points at private tabs ON PURPOSE and routes every
        # one through _tablink(), which renders them as plain text with "(needs
        # sign-in — not on this page)" beside them.
        _help_panel = re.search(r'<div class="panel" id="tab-help".*?</div><!-- /help -->',
                                page, re.S)
        _outside_help = (page.replace(_help_panel.group(0), "")
                         if _help_panel else page)
        _named = sorted({m for lbl in ("Control", "Pool control", "Chemicals", "Settings")
                         for m in re.findall(rf"\b{lbl} tab\b", _outside_help)})
        if _named:
            raise ValueError(
                f"the public build tells its reader to use {_named} — screens "
                f"that are not in this file. The diagnosis is public; the "
                f"remedy is not. Gate the sentence on `public`, or route it "
                f"through help._tablink().")

        leaked = [pat for pat in patterns if re.search(pat, page)]
        if leaked:
            raise ValueError(f"the public build still contains {leaked} — refusing to "
                             f"write a page that leaks the house")

        # AND THE ALLOWLIST, because a substring search over the page is only as
        # good as the substrings. `fetch('/api/con' + 'trol')` defeats every
        # pattern above at once, and so does a template literal or a variable —
        # the routes were checked by NAME, and a name is exactly the thing an
        # author can spell differently. So the public page's calls are checked
        # from the other side: every fetch() in it must name a literal string,
        # and that string must be one of the three routes an anonymous visitor
        # is allowed to reach. A computed target is refused whatever it computes
        # to, which is the only way to be sure without running the script.
        allowed = set(_server.PUBLIC_POST) | {"/api/health"}
        for call in re.findall(r"fetch\(\s*([^,)]*)", page):
            call = call.strip()
            lit = re.fullmatch(r"'([^']*)'", call) or re.fullmatch(r'"([^"]*)"', call)
            if not lit:
                raise ValueError(
                    f"the public build calls fetch({call!r}) — a target that is not "
                    f"a plain string literal cannot be checked against the public "
                    f"routes, so it is refused. Wrap the handler in priv:start / "
                    f"priv:end, or call one of {sorted(allowed)} directly.")
            if lit.group(1) not in allowed:
                raise ValueError(
                    f"the public build calls {lit.group(1)}, which is not one of the "
                    f"routes an anonymous visitor may reach ({sorted(allowed)}). "
                    f"Wrap the handler in priv:start / priv:end.")

    # THE NAV ORDER AND THE OPENING TAB, after the excision and before anything
    # measures the page. Both builds go through both calls: the authenticated
    # one is not "the template as written" any more than the public one is, and
    # having one build take the markup's word for it is how the two came to
    # differ by accident rather than by decision.
    page = order_tabs(page, PUBLIC_TABS if public else TAB_ORDER)
    page = set_default_tab(page, PUBLIC_DEFAULT_TAB if public else PRIVATE_DEFAULT_TAB)

    # After the public build's excisions, so no tab points at a panel this file
    # no longer has. Asserted rather than trusted: both of these are invisible
    # on screen, so a regex that silently stopped matching would be found by
    # somebody using a screen reader rather than by anybody rendering the page.
    page, n_status, n_tabs = a11y_wiring(page)
    if not n_status or not n_tabs:
        raise ValueError(
            f"a11y_wiring() tied {n_status} status region(s) and {n_tabs} tab(s) "
            f"to their panels, and both must be non-zero: every form on this page "
            f"reports through a .fmsg span and every panel is reached by a tab. "
            f"Zero means the markup moved and the wiring now matches nothing — "
            f"which shows up only in a screen reader.")
    if not public:
        thin = [(pat, n, len(re.findall(pat, page)))
                for pat, n in PRIVATE_MUST_SURVIVE_COUNTS
                if len(re.findall(pat, page)) < n]
        if thin:
            raise ValueError(
                "the authenticated build has been HOLLOWED OUT: " +
                "; ".join(f"{pat} appears {got} times, at least {n} expected"
                          for pat, n, got in thin) +
                ". Nothing cuts this build on purpose, but a panel that renders "
                "empty empties it just as well.")
    check_page(page, whole_page=True)
    check_svg_styles(page)
    if public:
        # Only the public build: the authenticated one always has a token.
        check_public_is_usable(page)
    out = os.path.join(SITE, out_name or ("index.html" if public else "admin.html"))
    # Atomically. The site directory is served straight off disk by
    # SimpleHTTPRequestHandler, one open() per request, and a render fires on
    # every pushed sample and every write — so a plain open(out, "w") truncated
    # the live page and served whatever had been flushed so far to anybody who
    # asked during the window. A truncated page is worse than a blank one: it
    # renders, with the head and half the body, and looks like the pool.
    # replace_atomically() was already used for six data files; the page, which
    # is the thing people actually read, was the one writer still doing it in
    # place.
    locking.replace_atomically(out, lambda f: f.write(page))
    copy_cards()
    return out, len(page)

# THE PAGE TEMPLATE IS A FILE, poolhound/page/template.html.
#
# It was a 4,700-line """ string in the middle of this module, holding the
# whole page script and its JSON catalogue -- and because it was an ordinary
# Python string, `\n` inside a JavaScript string literal became a real newline
# when Python parsed this file, so it had to be written `\\n`, and so did `\s`
# and `\d` in a regex literal. That broke the entire page script three times.
# In a file of its own the script is written exactly as the browser reads it.
#
# Read once, at import, as the very string it used to be: the move wrote the
# file from the evaluated literal, so every page rendered from it is byte for
# byte what the literal rendered. `@@name@@` placeholders and fill() are
# unchanged. Read as UTF-8 with newline="" so no platform's newline
# translation can change a byte of it. The seams gate scans this file as part
# of render.py, which owns it -- every fact the browser holds is in it.
TEMPLATE_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "page", "template.html")
with open(TEMPLATE_PATH, encoding="utf-8", newline="") as _f:
    TEMPLATE = _f.read()
del _f

if __name__ == "__main__":
    path, size = build()
    print(f"  wrote {path}  ({size/1024:.1f} KB)")
