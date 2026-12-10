"""When the WaterGuru pod's cassette runs out, from its own record.

The cassette is what does the measuring: one pad per test, and when it is empty
the daily free-chlorine and pH readings stop -- silently, looking exactly like
a pool nobody tested. Until this existed the page learned it was running low
only when the vendor's alert text happened to say "Replace cassette", which is
a few days' warning for a part that has to be ordered.

pod.csv (collect_wg.py) records the pads left each time the count changes.
The forecast is the MEASURED rate since the last refill when there is enough
of it, and the pod's own test schedule (auto_hrs: one test every N hours)
until there is -- said which, because a forecast that does not say what it
rests on cannot be weighed.

Pure, like equipment.py: the caller hands in rows and the loaders' parsing
functions, and nothing here reads a file.
"""
import datetime as dt
import html

# How much history since a refill before its own rate is believed over the
# schedule. Fewer days than this and one manual test, or one missed day, moves
# the rate by more than the schedule could be wrong by.
MIN_DAYS = 5
# When it becomes something to do. Ordering takes days and delivery more; a
# month's notice is the point it is worth seeing, ten days the point it is late.
WATCH_DAYS = 30
DO_DAYS = 10


def _int(v):
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return None


def forecast(rows, now, when, num=None):
    """{left, max, per_day, basis, days_left, runs_out, seen, refilled} or None.

    rows: pod.csv's rows, oldest first. The current cassette is the run of
    rows sharing the newest row's refill stamp; a count that RISES inside that
    run is a new cassette whose stamp did not change, and starts the run again.
    """
    rows = [r for r in rows or [] if _int(r.get("cassette_left")) is not None
            and when(r.get("fetched")) is not None]
    if not rows:
        return None
    last = rows[-1]
    run = []
    for r in rows:
        if r.get("cassette_refilled") != last.get("cassette_refilled"):
            run = []
            continue
        if run and _int(r["cassette_left"]) > _int(run[-1]["cassette_left"]):
            run = []
        run.append(r)
    left = _int(last["cassette_left"])
    cap = _int(last.get("cassette_max"))
    seen = when(last["fetched"])
    first = run[0]
    span = (seen - when(first["fetched"])).total_seconds() / 86400.0
    used = _int(first["cassette_left"]) - left
    per_day, basis = None, None
    if span >= MIN_DAYS and used > 0:
        per_day, basis = used / span, "measured"
    else:
        hrs = _int(last.get("auto_hrs"))
        if hrs and hrs > 0:
            per_day, basis = 24.0 / hrs, "schedule"
    out = {"left": left, "max": cap, "per_day": per_day, "basis": basis,
           "seen": seen, "refilled": when(last.get("cassette_refilled")),
           "span_days": span, "days_left": None, "runs_out": None}
    if per_day:
        days = left / per_day
        out["days_left"] = days
        out["runs_out"] = seen + dt.timedelta(days=days)
    return out


def describe(fc):
    """One sentence: the count, the rate and what it rests on, the date."""
    if not fc:
        return ""
    cap = f" of {fc['max']}" if fc.get("max") else ""
    s = f"{fc['left']}{cap} pads left"
    if fc.get("runs_out") is None:
        return s + "; not enough history yet to say when it runs out."
    if fc["basis"] == "measured":
        rate = (f"at the {fc['per_day']:.1f} a day it has actually used over the "
                f"last {fc['span_days']:.0f} days")
    else:
        n = fc["per_day"]
        rate = (f"at the pod's schedule of {n:g} test{'' if n == 1 else 's'} a day "
                f"(its own rate takes over after {MIN_DAYS} days of use)")
    return (f"{s} — about {fc['days_left']:.0f} days {rate}, so it runs out around "
            f"{fc['runs_out']:%-d %b %Y}.")


def actions(fc, vendor_says=""):
    """Items for Home's "What to do next", in render.actions()'s shape.

    vendor_says is the pod's own "replace cassette" alert, already escaped,
    when it sent one: carried in the item's words, so the page says one thing
    about the cassette rather than two.
    """
    if not fc and not vendor_says:
        return []
    days = (fc or {}).get("days_left")
    late = days is not None and days <= DO_DAYS
    soon = days is not None and days <= WATCH_DAYS
    if not (late or soon or vendor_says):
        return []
    detail = (html.escape(describe(fc)) + " " if fc else "")
    if vendor_says:
        detail += f"The pod itself says: {vendor_says}. "
    detail += ("When it runs out the daily free-chlorine and pH readings on this page "
               "stop — silently, looking exactly like a pool nobody tested.")
    return [dict(pri="do" if (late or vendor_says) else "watch",
                 title="Order a WaterGuru cassette",
                 detail=detail, dose="",
                 src="WaterGuru pod", note="There is no local way to refill one.")]
