"""Readings, corrections and maintenance entered by a person: what each field
accepts and where it is written.

A bad reading is corrected, never deleted. server.py re-exports every name
here.
"""
from .access import CONSOLE
from . import audit
from . import config
import csv, datetime as dt, os, re
from . import locking
from .settings_write import _s


# ------------------------------------------------------------- manual readings
# A third source, alongside the two collectors.
#
# Until now readings could only ARRIVE: WaterGuru's pod and lab, and Leslie's
# bench photometer. An owner with a drop kit, test strips, or a different store
# could not record a single measurement — the product's central object was the
# one thing they could not author. It is its own file and its own source name
# rather than a row written into leslies.csv, for two reasons: that file is
# rewritten wholesale on every pull and would lose it, and claiming Leslie's
# measured something they did not is exactly the dishonesty the two-labs rule
# exists to prevent.
#
# It reconciles the same way everything else does — most recent wins per
# measure, never averaged — so a fresh kit test correctly overrides a
# three-week-old lab number, which is the entire point of being able to enter it.
MANUAL_FILE = "manual.csv"


MANUAL_COLS = ["measured", "recorded", "by", "source",
               "ph", "free_cl", "total_cl", "ta", "ch", "cya", "salt",
               "phosphates", "copper", "iron", "saturation_index", "note"]


# Plausible ranges. A test kit misread as 730 instead of 73 would otherwise
# become the newest value for alkalinity and drive every dose off it.
MANUAL_RANGE = {"ph": (5.0, 9.5), "free_cl": (0, 30), "total_cl": (0, 30),
                "ta": (0, 400), "ch": (0, 1500), "cya": (0, 300),
                "salt": (0, 10000), "phosphates": (0, 5000),
                "copper": (0, 5), "iron": (0, 5), "saturation_index": (-3, 3)}


def measure_value(field, raw):
    """One measurement as text, or (None, why). The same check wherever it enters.

    TWO DOORS INTO THE SAME NUMBER AND A BOUND ON ONLY ONE OF THEM. A pH of 99
    typed into the by-hand reading form was refused — "outside 5-9.5, which is
    not a reading a pool test produces" — and the identical figure sent as a lab
    CORRECTION was accepted, stored, and applied by the loaders to the row it
    names. Measured: a correction of 999999 on an alkalinity reading rendered a
    chart whose top tick read 1,199,987, and the page had no way to show it was
    wrong because as far as everything downstream is concerned that IS the
    reading now. A correction is not a lesser kind of measurement; it is the one
    that wins.

    Booleans are refused rather than coerced. JSON true walks through float() as
    1.0 and was stored as the string "True" — a value no chart can plot, in a
    column every dose calculation reads, from a request nothing refused.

    A field with no declared range is still required to be a number: the raw
    files carry columns this table does not describe (a Leslie's score, a TDS),
    and a text value in one of them would propagate into the arithmetic as a
    silent zero.
    """
    if isinstance(raw, bool):
        return None, f"{field} has to be a number; true and false are not readings"
    try:
        v = float(raw)
    except (TypeError, ValueError):
        return None, f"{field} has to be a number"
    if v != v or v in (float("inf"), float("-inf")):
        return None, f"{field} has to be a number that can be plotted"
    lo, hi = MANUAL_RANGE.get(field, (None, None))
    if lo is not None and not lo <= v <= hi:
        return None, (f"{field} of {v:g} is outside {lo:g}-{hi:g}, which is not a "
                      f"reading a pool test produces — check the decimal point")
    return f"{v:g}", None


def save_reading(data, cfg, who=CONSOLE):
    """Record one hand-entered test result."""
    from . import render
    label = _s(data.get("source")).strip()[:40] or "Test kit"
    raw_when = _s(data.get("measured")).strip()
    if not raw_when:
        return None, "when was it tested?"
    # render.when() AND render.is_future(), not a private copy of each.
    #
    # This called fromisoformat directly and compared the result against a
    # fresh timedelta(minutes=5). fromisoformat returns an AWARE datetime for
    # anything carrying an offset, and now() is naive, so the comparison raised
    # TypeError — a 500 — for every timestamp with a zone. Including the one
    # this very route hands back on success: {"recorded":
    # "2026-09-17T10:41:00-0700"}. The UI was shielded only by an accident,
    # datetime-local emitting no offset.
    #
    # So the future guard, which the suite records as having been consolidated
    # into ONE place, ran nowhere at all for an offset-bearing timestamp: it
    # raised before it could judge. render.when() normalises all three flavours
    # this product handles and render.is_future() owns the tolerance.
    measured = render.when(raw_when)
    if not measured:
        return None, "that is not a date and time this understands"
    if render.is_future(raw_when):
        return None, "that time is in the future"

    row = {c: "" for c in MANUAL_COLS}
    got = 0
    for key in MANUAL_RANGE:
        raw = data.get(key)
        if raw is None or (not isinstance(raw, bool) and str(raw).strip() == ""):
            continue
        text, err = measure_value(key, raw)
        if err:
            return None, err
        row[key] = text
        got += 1
    if not got:
        return None, "no measurements given — fill in at least one"

    row["measured"] = measured.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    row["recorded"] = dt.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    row["by"], row["source"] = who, label
    row["note"] = _s(data.get("note")).strip()[:200]

    out = os.path.join(config.data_dir(cfg), MANUAL_FILE)
    with locking.exclusive(config.data_dir(cfg), "manual"):
        existing = list(csv.DictReader(open(out))) if os.path.exists(out) else []
        # Same key as the collectors dedup on, so re-submitting a test corrects
        # it rather than recording the same water twice.
        prior = [r for r in existing if r.get("measured") == row["measured"]]
        keep = [r for r in existing if r.get("measured") != row["measured"]]
        replaced = len(existing) - len(keep)
        # A CORRECTION IS NOT A DELETION OF EVERYTHING ELSE.
        #
        # `row` starts blank and only the measures in THIS submission are
        # filled, so re-submitting one corrected number dropped the other four
        # from the row — a five-measure test became a one-measure test, and the
        # response said "replaced" without saying what had gone. The form does
        # not prefill, so the ordinary way to fix a mistyped pH deleted the
        # alkalinity, calcium, CYA and chlorine beside it.
        #
        # The measures carried over are named in the response, so "replaced" is
        # no longer the whole story the caller gets.
        carried = []
        if prior:
            was = prior[-1]
            for key in MANUAL_RANGE:
                if not row.get(key) and was.get(key):
                    row[key] = was[key]
                    carried.append(key)
            # The note is the person's own words about that reading; an empty
            # one in a partial resubmit is not an instruction to erase it.
            if not row.get("note") and was.get("note"):
                row["note"] = was["note"]
        keep.append(row)
        keep.sort(key=lambda r: r.get("measured", ""))
        locking.rewrite_locked(out, MANUAL_COLS, keep)
    audit.record("reading.manual", row["measured"],
                 f"{label}: " + ", ".join(f"{k}={row[k]}" for k in MANUAL_RANGE if row[k]),
                 by=who, cfg=cfg)
    return {"recorded": row["measured"], "measures": got,
            "replaced": bool(replaced), "carried": sorted(carried),
            "source": label}, None


def save_correction(data, cfg, who):
    """Drop or override one lab reading.

    Not a delete. Both labs return their whole history on every pull and the
    collectors dedup on the measurement timestamp, so a row removed from the CSV
    is put back by the next cron run — a fix that appears to work and undoes
    itself overnight. This records the correction instead, and the loaders apply
    it every time they read.
    """
    from . import corrections as CORR
    src = _s(data.get("source")).strip()
    measured = _s(data.get("measured")).strip()
    action = _s(data.get("action")).strip()
    if src not in CORR.SOURCES:
        return None, f"unknown source {src!r}"
    if action not in CORR.ACTIONS:
        return None, "action must be one of " + ", ".join(CORR.ACTIONS)
    # A posting names no reading: the result it belongs to has not arrived.
    if not measured and action != "posted":
        return None, "which reading? a measured timestamp is needed"

    field = _s(data.get("field")).strip()
    value = data.get("value", "")
    if action == "set":
        if not re.fullmatch(r"[a-z_]{1,32}", field):
            return None, "that is not a measurement name"
        # Stored as text because that is what the CSV holds, but it has to BE a
        # number, AND a number this measurement could actually take — the same
        # check the by-hand reading form applies, which is what this route did
        # not do. See measure_value().
        value, err = measure_value(field, value)
        if err:
            return None, err

    try:
        CORR.record(src, measured, action, field, value,
                    _s(data.get("note")).strip(), who, cfg)
    except ValueError as e:
        return None, str(e)
    return {"corrected": src, "measured": measured, "action": action,
            "field": field}, None


def save_maintenance(data, cfg, who):
    """Mark a filter or a salt cell cleaned, the plumbing changed, or the
    WaterGuru pod's batteries replaced.

    equipment.py owns the record -- its columns, its tasks, the lock -- and
    this only reads the request. AUDITED like a dose, because it changes what
    a figure on Home is computed from: a mark resets the baseline the filter
    and the cell are judged against, so "why did the filter warning go away"
    must have an answer that names somebody.
    """
    from . import equipment
    task = _s(data.get("task")).strip()
    ts = _s(data.get("ts")).strip()
    when = None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            when = dt.datetime.strptime(ts, fmt); break
        except ValueError:
            pass
    # Empty is now; filled-in and unreadable is refused, for the reason
    # _log_chemical gives: a silently moved timestamp is worse than a refusal.
    if when is None and ts:
        return None, (f"could not read the time {ts!r} — expected "
                      f"YYYY-MM-DDTHH:MM. Leave it empty to mark it as now.")
    try:
        row = equipment.record(task, cfg, by=who,
                               note=_s(data.get("note")).strip(), at=when,
                               inches=_s(data.get("inches")).strip())
    except ValueError as e:
        return None, str(e)
    audit.record("maintenance", row["task"],
                 equipment.TASKS[row["task"]] + f" at {row['ts']}"
                 + (f", {row['inches']} in" if row.get("inches") else "")
                 + (f" — {row['note']}" if row["note"] else ""),
                 by=who, cfg=cfg, id=row["id"])
    return {"marked": row}, None
