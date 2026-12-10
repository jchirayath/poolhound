"""Parsing and phrasing single values: numbers, timestamps and how old a reading is.

Pure functions with no state but a parse memo. render.py re-exports every name
here, so `render.when` and `render.num` remain the names the rest of the
package uses.
"""
import datetime as dt, time

# Bound once: num() runs about a million times a render, and an import
# statement inside it was a fifth of its cost. commands.py imports nothing of
# ours, so this cannot be circular.
from .commands import NO_READING as _NO_READING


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
