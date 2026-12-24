"""Overrides for readings that are wrong, applied every time they are read.

WHY NOT JUST DELETE THE ROW

Because it comes back. Both labs return their WHOLE history on every pull and
the collectors dedup on the measurement timestamp, so a row deleted from the CSV
is re-added by the next cron run — the fix would appear to work and quietly undo
itself overnight.

WHY NOT EDIT THE ROW IN PLACE

Because the CSV is a record of what the lab said, and a record you can silently
rewrite is not one. A bad reading is a real event: the sample was fouled, the
pod misread, somebody tested the spa instead of the pool. Keeping the original
and layering a correction over it means the page can show the corrected figure
while the raw response in data/raw/ still says what actually arrived.

So this is an append-only list of corrections keyed by (source, measured), and
the loaders apply it on the way past. Two kinds:

    drop   ignore this reading entirely
    set    replace one field's value

A correction carries who made it and why, because in six months "why is the
alkalinity on 21 August different from the lab report?" is a question somebody
will ask, and the answer should be on the page rather than in a memory.

AND A THIRD KIND, WHICH IS NOT A JUDGEMENT THAT ANYTHING WAS WRONG

    sampled    the day the water in a MAILED WaterGuru result was taken

WaterGuru's API dates a mailed-in result by `labResultsTime`, when the lab
REPORTED it, and the payload carries no sample date at all. The water is posted
and the answer comes back days later. MEASURED 2026-12-23: a result reported
that afternoon was a sample taken on the 18th, the day after a Leslie's test,
and because it was stored as the 23rd it outranked that morning's pod reading
in best_lab() ("most recent wins") and showed alkalinity 91 as current when the
pool was about 78. Every reader -- the tiles, the targets, the dose-response
pairing, the volume fit -- placed it five days late, on the wrong side of a
dose of acid.

So apply() re-dates every mailed row: to the day the owner recorded, or, when
nothing is recorded, to an ESTIMATE MAIL_LAG_DAYS before the result, marked as
such. The original stamp is kept in `result_at` and stays the key everything
here is indexed by, because it is what the collector dedups on and what the
raw response says. A cassette row (the pod's own daily alkalinity, calcium and
stabiliser) is dated by its own measureTime and is left alone.

    posted     "I put a sample in the post on this day", before any result

Recorded with no `measured`, because the result it belongs to does not exist
yet. When results arrive, each mailed result without a `sampled` of its own
takes the EARLIEST posting not yet claimed that is no later than its result
and within MAIL_LAG_MAX_DAYS of it -- samples come back in the order they went
out. A `sampled` date recorded on a result claims a posting of the same day, so
saying it twice does not leave a phantom posting for the next result. A posting
nothing has claimed is shown as waiting for its result.
"""

import csv, datetime as dt, os, re

from . import config
from . import locking
from .values import when as _when

# What only the mailed-in lab reports. The pod's cassette measures alkalinity,
# calcium and stabiliser on its own clock; salt, phosphates, copper and iron
# arrive only in a mailed result, so a row carrying any of them is one.
MAILED_ONLY = ("salt", "phosphates", "copper", "iron")

# Days between taking a sample and WaterGuru reporting it, used only when the
# owner has not said. One measurement so far: sampled 18 Dec, reported 23 Dec.
MAIL_LAG_DAYS = 5

# How far before its result a recorded sample date may sit. A posted sample is
# days old, not months; anything further back is a typo for another year.
MAIL_LAG_MAX_DAYS = 45

def is_mailed(row):
    """Is this lab.csv row a mailed-in result rather than the pod's cassette?"""
    return any((row.get(c) or "").strip() for c in MAILED_ONLY)

def estimate_sampled(result_at):
    """The day a mailed result was probably taken, as a bare local date."""
    t = _when(result_at)
    if t is None:
        return ""
    return (t - dt.timedelta(days=MAIL_LAG_DAYS)).strftime("%Y-%m-%d")

def check_sample_date(value, result_at):
    """(the date, None) or (None, why not) for an owner's sample date."""
    v = (value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return None, "the sample date has to be a date, like 2026-12-18"
    try:
        d = dt.date.fromisoformat(v)
    except ValueError:
        return None, f"{v} is not a date"
    t = _when(result_at)
    if t is None:
        return None, "that result has no readable time"
    if d > t.date():
        return None, (f"the sample cannot be taken after its result came back "
                      f"({t.date().isoformat()})")
    if (t.date() - d).days > MAIL_LAG_MAX_DAYS:
        return None, (f"{v} is more than {MAIL_LAG_MAX_DAYS} days before the result "
                      f"({t.date().isoformat()}); check the year")
    return v, None

def check_posted_date(value, today=None):
    """(the date, None) or (None, why not) for the day a sample was posted."""
    v = (value or "").strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
        return None, "the day it was posted has to be a date, like 2026-12-24"
    try:
        d = dt.date.fromisoformat(v)
    except ValueError:
        return None, f"{v} is not a date"
    today = today or dt.date.today()
    if d > today:
        return None, "a sample cannot be posted on a day that has not happened yet"
    if (today - d).days > MAIL_LAG_MAX_DAYS:
        return None, f"{v} is more than {MAIL_LAG_MAX_DAYS} days ago; check the year"
    return v, None

def pair_postings(results, explicit, posted):
    """({result stamp: posted day}, [postings nothing has claimed]).

    `results` are the mailed results' own stamps, `explicit` {stamp: sampled
    day} for those with a recorded date, `posted` the posting days. See the
    module's docstring for the rule."""
    free = sorted(posted)
    for day in explicit.values():
        if day in free:
            free.remove(day)
    paired = {}
    timed = sorted((t, r) for r in results
                   if r not in explicit and (t := _when(r)) is not None)
    for t, r in timed:
        for day in free:
            d = dt.date.fromisoformat(day)
            if d <= t.date() and (t.date() - d).days <= MAIL_LAG_MAX_DAYS:
                paired[r] = day
                free.remove(day)
                break
    return paired, free

FILE = "corrections.csv"
COLS = ["at", "by", "source", "measured", "field", "action", "value", "note"]
SOURCES = {"lab": "WaterGuru lab", "leslies": "Leslie's", "readings": "WaterGuru pod",
           "manual": "Entered by hand"}

ACTIONS = ("drop", "set", "keep", "sampled", "posted")

def path(cfg=None):
    return os.path.join(config.data_dir(cfg), FILE)

def load(cfg=None):
    p = path(cfg)
    if not os.path.exists(p):
        return []
    with open(p, newline="") as f:
        return [r for r in csv.DictReader(f) if r.get("source")]

# Which file each source is stored in. corrections.py cannot import render --
# render imports this -- and the pairing is one line either way, so it is written
# out rather than reached for. render.CORRECTABLE is the same pairing inverted;
# if a fifth source is ever added, both want it.
SOURCE_FILE = {"lab": "lab.csv", "leslies": "leslies.csv",
               "readings": "readings.csv", "manual": "manual.csv"}

def targets(source, cfg=None):
    """Every `measured` value this source actually holds.

    Used to refuse a correction that names a row nothing has. Read raw, NOT
    through render.rows(): that applies corrections, so a row already dropped
    would look absent and a second correction about it -- a `keep` to undo the
    drop -- would be refused as pointing at nothing. The question here is
    whether the reading was ever collected, not whether it currently survives.
    """
    f = SOURCE_FILE.get(source)
    if not f:
        return set()
    p = os.path.join(config.data_dir(cfg), f)
    if not os.path.exists(p):
        return set()
    with open(p, newline="") as fh:
        return {(r.get("measured") or "").strip()
                for r in csv.DictReader(fh) if (r.get("measured") or "").strip()}

def _raw_rows(source, cfg=None):
    """This source's rows as the file holds them. Raw for targets()'s reason."""
    f = SOURCE_FILE.get(source)
    p = os.path.join(config.data_dir(cfg), f) if f else ""
    if not p or not os.path.exists(p):
        return []
    with open(p, newline="") as fh:
        return list(csv.DictReader(fh))

def postings(cfg=None):
    """Every day a sample was recorded as posted, oldest first, once each."""
    return sorted({c.get("value") or "" for c in load(cfg)
                   if c.get("source") == "lab" and c.get("action") == "posted"} - {""})

def waiting(cfg=None):
    """Postings no mailed result has claimed yet: samples still with the lab."""
    rows = [r for r in _raw_rows("lab", cfg) if is_mailed(r)]
    corr = for_source("lab", cfg)
    mailed = [r.get("measured", "") for r in rows]
    explicit = {m: corr[m]["sampled"] for m in mailed if m in corr and corr[m]["sampled"]}
    return pair_postings(mailed, explicit, postings(cfg))[1]

def columns(source, cfg=None):
    """Every column this source's file actually has.

    The sibling of targets(). Read raw for the same reason: the question is what
    the file is shaped like, not what survives correction.
    """
    f = SOURCE_FILE.get(source)
    if not f:
        return []
    p = os.path.join(config.data_dir(cfg), f)
    if not os.path.exists(p):
        return []
    with open(p, newline="") as fh:
        try:
            return [c.strip() for c in next(csv.reader(fh))]
        except StopIteration:
            return []

def record(source, measured, action, field="", value="", note="", by="", cfg=None):
    """Append one correction. Never rewrites, never removes.

    Superseding is how a mistake here is undone: a later correction for the same
    (source, measured, field) wins, and `action="keep"` cancels an earlier drop.
    That keeps the history of what was decided, which is the point of the file.
    """
    if source not in SOURCES:
        raise ValueError(f"unknown source {source!r}")
    if action not in ACTIONS:
        raise ValueError(f"unknown action {action!r}")
    if action == "set" and not field:
        raise ValueError("a field is needed to set a value")
    # A correction naming a row that does not exist used to be written, reported
    # as recorded, and listed back on the page -- while changing nothing, ever.
    # It is the owner's only remedy for a bad reading, so a typo in the timestamp
    # silently costing them the fix is the worst possible failure for it.
    measured = (measured or "").strip()
    if action == "posted":
        if source != "lab":
            raise ValueError("only a WaterGuru sample is posted to a lab")
        value, err = check_posted_date(str(value))
        if err:
            raise ValueError(err)
        return _append(source, "", "", action, value, note, by, cfg)
    have = targets(source, cfg)
    if not have:
        # AN UNREADABLE SOURCE DISABLED THE CHECK ENTIRELY. The guard was
        # `if have and measured not in have`, so an empty set -- a missing file,
        # or one whose `measured` column cannot be read, which is what a
        # spreadsheet's UTF-8 BOM produces -- accepted every correction and
        # recorded it permanently while matching nothing.
        raise ValueError(
            f"no {SOURCES[source]} readings can be read, so there is nothing to "
            f"correct. Check the file exists and its header is intact.")
    if measured not in have:
        raise ValueError(
            f"no {SOURCES[source]} reading is recorded at {measured!r}. "
            f"The timestamp has to match the row exactly, as it appears in the "
            f"table.")
    # AND THE SIBLING CHECK ON THE FIELD, which was never written. The timestamp
    # got this treatment because "a correction naming a row that does not exist
    # used to be written, reported as recorded, and listed back on the page --
    # while changing nothing, ever". A correction naming a COLUMN that does not
    # exist did exactly the same thing, and the form invites it: "Which
    # measurement" is free text with no list of valid names, and the page calls
    # the measurement "Alkalinity" everywhere while the column is `ta`.
    #
    # Worse than a no-op: apply() sets _corrected from the field name, so the
    # page MARKED the reading as corrected while still showing the old value.
    if action == "set":
        cols = columns(source, cfg)
        if cols and field not in cols:
            usable = [c for c in cols if c not in ("measured", "source")]
            raise ValueError(
                f"{SOURCES[source]} has no measurement called {field!r}. "
                f"Use one of: {', '.join(sorted(usable))}.")
    # A sample date belongs to a mailed result and to nothing else: on a cassette
    # row it would move the pod's own dated reading, and on Leslie's the test IS
    # the sample. Checked against the raw row, like the timestamp above.
    if action == "sampled":
        if source != "lab":
            raise ValueError("only a mailed WaterGuru result has a separate sample date")
        row = next((r for r in _raw_rows(source, cfg)
                    if (r.get("measured") or "").strip() == measured), None)
        if row is None or not is_mailed(row):
            raise ValueError(
                f"the WaterGuru reading at {measured!r} is the pod's own test, not "
                f"a mailed-in result, so it was taken when it says")
        value, err = check_sample_date(str(value), measured)
        if err:
            raise ValueError(err)
        field = ""
    # Lock, migrate, append -- the one call every writer of a shared CSV takes.
    # This was a bare append. corrections.csv is append-only and grows for the
    # life of the pool: it is the permanent record of which readings the owner
    # judged wrong and why, and the loaders apply it on EVERY render. A dropped
    # row here silently resurrects a bad lab result on the public page.
    return _append(source, measured, field, action, value, note, by, cfg)

def _append(source, measured, field, action, value, note, by, cfg):
    p = path(cfg)
    locking.append_row(config.data_dir(cfg), "corrections", p, COLS,
                       {"at": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                        "by": (by or "")[:120], "source": source,
                        "measured": measured, "field": field, "action": action,
                        "value": str(value)[:60], "note": (note or "")[:300]})
    return True

def for_source(source, cfg=None):
    """The corrections that still stand, as {measured: {...}}.

    Later entries win, so the file is walked in order and each one overwrites
    what came before it for the same key.
    """
    out = {}
    for c in load(cfg):
        if c.get("source") != source:
            continue
        key = c.get("measured", "")
        slot = out.setdefault(key, {"drop": False, "fields": {}, "notes": [],
                                    "sampled": ""})
        if c["action"] == "drop":
            slot["drop"] = True
        elif c["action"] == "keep":
            slot["drop"] = False
        elif c["action"] == "set":
            slot["fields"][c["field"]] = c["value"]
        elif c["action"] == "sampled":
            slot["sampled"] = c.get("value") or ""
        if c.get("note"):
            slot["notes"].append(c["note"])
    return out

def apply(rows, source, cfg=None):
    """Rows with corrections applied. The originals are not touched.

    A corrected row is MARKED, not silently changed: `_corrected` lists the
    fields that were overridden so the page can say so. A figure that quietly
    disagrees with the lab report somebody is holding is worse than no
    correction at all.
    """
    corr = for_source(source, cfg)
    if not corr and source != "lab":
        return rows
    paired = {}
    if source == "lab":
        mailed = [r.get("measured", "") for r in rows if is_mailed(r)]
        explicit = {m: corr[m]["sampled"] for m in mailed
                    if m in corr and corr[m]["sampled"]}
        paired, _ = pair_postings(mailed, explicit, postings(cfg))
    out = []
    for r in rows:
        c = corr.get(r.get("measured", ""))
        if c and c["drop"]:
            continue
        if c and c["fields"]:
            r = dict(r, **c["fields"])
            r["_corrected"] = ", ".join(sorted(c["fields"]))
            if c["notes"]:
                r["_correction_note"] = "; ".join(c["notes"])
        if source == "lab":
            if (c or {}).get("sampled"):
                r = _dated(r, c["sampled"], "logged")
            else:
                r = _dated(r, paired.get(r.get("measured", ""), ""), "posted")
        out.append(r)
    if source == "lab":
        out = _in_time_order(out)
    return out

def _dated(r, sampled, how="logged"):
    """A lab row placed on the day its water was taken. See the module's
    docstring. A cassette row is returned as it came."""
    if not is_mailed(r):
        return r
    result_at = r.get("measured", "")
    if sampled:
        day = sampled
    else:
        day, how = estimate_sampled(result_at), "estimated"
    if not day:
        return r
    return dict(r, measured=day, result_at=result_at, sample_dated=how)

def _in_time_order(rows):
    """Re-dating moves a mailed row back past the cassette rows filed after
    it, and every chart and table reads these in order. Stable; a row whose
    time cannot be read keeps its place at the end rather than jumping."""
    keyed = [(_when(r.get("measured") or ""), i, r) for i, r in enumerate(rows)]
    good = sorted((k for k in keyed if k[0] is not None), key=lambda k: (k[0], k[1]))
    return [r for _, _, r in good] + [r for t, _, r in keyed if t is None]
