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
from . import chemicals as _chemicals
from . import csvcache as _csvcache
from . import access as _access
from . import schedule_ui as _schedule_ui
from . import programs_ui as _programs_ui
from . import scenes_ui as _scenes_ui
from . import brand as _brand
from .icons import icon, icon_for
from . import help as helpdoc

# These lived in this file until it was split for readability. Each is
# re-exported so `render.NAME` keeps working for every caller, and so a test
# that swaps `render.NAME` still reaches the call made from inside it.
from .values import (  # noqa: F401
    CLOCK_SKEW, MEASURE_NAMES, ago, is_future, newest,
    num, stamp, tested, when,
)
from .bands import (  # noqa: F401
    targets, verdict,
)
from .saturation import (  # noqa: F401
    LSI_WINDOW_DAYS, SAT_NAMES, saturation, saturation_sources,
)
from .charts import (  # noqa: F401
    CHART_RANGES, C_PUMP, C_SHEER, C_SPA, _SVG_SEQ,
    _lanes, calcium_section, lab_chart, line_chart, name_svg,
    rain_chart, range_bar, ranged_chart, strip, tile,
)
from .power import (  # noqa: F401
    SEG_MAX, by_day, energy, power_block, sample_spans,
)
from .actions import (  # noqa: F401
    action_link, actions, stock_actions,
)
from .pagecheck import (  # noqa: F401
    a11y_wiring, check_page, check_public_is_usable, check_svg_styles, declared_tabs,
    order_tabs, section_icon_coverage, set_default_tab, strip_elements, with_subnav,
)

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


# How far a lab's own index may sit from ours before the tile names it. The
# labs report two decimals and work from their own pH and an assumed
# temperature, so a few hundredths apart is the same answer said twice.
LAB_INDEX_SHOWN_FROM = 0.05


def saturation_tile(sat):
    """Home's saturation-index tile, beside the readings it is built from.

    The figure is this page's own (saturation.py), at the water's temperature
    NOW, because that is the index the plaster is living with: a lab works
    from the sample it was posted, at a temperature it assumes. When the
    newest lab index says something different it is named under the figure,
    the way the free-chlorine tile names WaterGuru's range -- two labs
    disagreeing is data, and neither is called wrong.
    """
    now = sat.get("now") or {}
    lsi = (now.get("result") or {}).get("lsi")
    lo, hi = _chemicals.LSI_BALANCED
    if sat.get("missing"):
        note = "needs " + " and ".join(sat["missing"])
    elif lsi is None:
        note = "needs a water temperature from the panel"
    else:
        note = "below takes calcium from plaster, above scales"
    labs = sorted(sat.get("reported") or [],
                  key=lambda r: when(r.get("measured")) or dt.datetime.min)
    if labs:
        lab = labs[-1]
        if lsi is None or abs(lab["value"] - lsi) >= LAB_INDEX_SHOWN_FROM:
            note += f"; {lab['source']} said {lab['value']:+.2f}, {lab['age']}"
    src = ""
    if lsi is not None:
        src = f"computed at the water's {now['temp_f']:.0f}°F · {now.get('age', '')}"
        oldest = sat.get("oldest")
        if oldest:
            src += (f" · oldest input {oldest['name']}, "
                    f"{tested(oldest.get('measured')) or oldest.get('age', '')}")
    return tile("Saturation index", lsi, "", (lo, (lo + hi) / 2, hi), note,
                "{:+.2f}", src=src.strip(" ·"), help="saturation index")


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

    # Not even computed for the public build. Home is cut out of that page
    # whole, but "it is in a panel that gets removed" is the hidden-not-absent
    # argument this project refuses everywhere else: the computed index is a
    # fact about this household's water, so it never enters that assembly.
    SAT = None if public else current_saturation(samples)
    if SAT is not None:
        tiles.append(saturation_tile(SAT))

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
