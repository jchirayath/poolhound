"""The dose and stock logs behind the Chemicals tab: logging, finding, editing
and deleting a dose, and the same for stock on the shelf.

A logged dose is edited in place: it is our record of something we did, and
nothing will put a wrong amount back. server.py re-exports every name here.
"""
from .access import CONSOLE
from . import chemicals as CH
from . import config
from . import locking
from . import audit
import csv, datetime as dt, os
from . import stock as STOCK
from .settings_write import _num, _s


# Defined in chemicals.py, which bin/chem also imports. It was declared here and
# declared AGAIN, six columns long, in chem.py -- so whichever of the two
# writers created chemicals.csv decided its header and the other corrupted every
# row it appended. Two writers of one file cannot each hold their own opinion of
# its shape.
CHEM_COLS = CH.CHEM_COLS


def log_chemical(data, cfg, who=CONSOLE):
    """Serialised against the other chemicals.csv writers. See locking.py.

    Logging appends while editing and deleting rewrite the whole file, so an
    append landing inside a rewrite was dropped: the browser was shown "logged"
    and the estimated effect, and the row was not there afterwards. Nine
    concurrent logs, six rows. The lock covers the read AND the write, because
    it is the gap between them that loses the row.
    """
    with locking.exclusive(config.data_dir(cfg), "chemicals"):
        return _log_chemical(data, cfg, who)


def _log_chemical(data, cfg, who=CONSOLE):
    from . import render
    chem = _s(data.get("chemical")).strip()
    if chem not in CH.CHEMICALS:
        return None, f"unknown chemical {chem!r}"
    amount = _num(data.get("amount"))
    if amount is None:
        return None, "amount is not a number"
    if not (amount > 0) or amount != amount or amount in (float("inf"),):
        return None, "amount must be greater than zero"
    unit = _s(data.get("unit")).strip()
    if unit not in CH.units_for(chem):
        return None, f"{unit!r} is not a unit for a {CH.CHEMICALS[chem]['phase']}"
    # The same bound the EDIT route applies. It used to live only there, so this
    # route accepted 5,000 gal of acid and reported -202,511 ppm of alkalinity as
    # an estimate -- and then refused to let anybody edit the row it had just
    # written, because the bound on the way back in was stricter than the one on
    # the way out. chemicals.py owns dose arithmetic, so it owns this too.
    ok, why = CH.plausible_amount(chem, amount, unit)
    if not ok:
        return None, why
    pct = _num(data.get("pct"))
    if pct is None:
        return None, "strength is not a number"
    if not (0 < pct <= 100):
        return None, "strength must be between 0 and 100"

    ts = _s(data.get("ts")).strip()
    when = None
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            when = dt.datetime.strptime(ts, fmt); break
        except ValueError:
            pass
    # An EMPTY field means "log this now", which is the ordinary case and right.
    # A field that was filled in and could not be parsed is a different thing
    # entirely, and it used to land here as `or now()`: the dose was written at
    # the wrong time and reported as a success, in the one log the whole fitting
    # premise rests on. Silently moving somebody's timestamp is worse than
    # refusing it, because nothing downstream can tell it happened.
    if when is None and ts:
        return None, (f"could not read the time {ts!r} — expected "
                      f"YYYY-MM-DDTHH:MM. Leave it empty to log it as now.")
    when = when or dt.datetime.now()
    # A dose cannot have been added in the future; accepting one would put an
    # effect before its cause in every join the model does.
    if when > dt.datetime.now() + render.CLOCK_SKEW:
        return None, "that time is in the future"

    row = {"ts": when.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z"),
           "chemical": chem, "amount": f"{amount:g}", "unit": unit,
           "pct": f"{pct:g}", "note": _s(data.get("note")).strip()[:200],
           "by": who, "id": CH.new_id()}

    # Migrate, then append -- log_chemical already holds the chemicals lock, so
    # this is append_LOCKED and not append_row. locking.exclusive() is NOT
    # re-entrant (flock is per open file description), and a comment here used
    # to claim it was; taking it again would have blocked for the full fifteen
    # seconds and then blamed a second writer that does not exist.
    # This used to be a bare append, so every install whose chemicals.csv
    # predates the `by` column got a 7-field row under a 6-field header on the
    # very next dose: the API answered 200 with the estimated effect, the page
    # showed the dose, and the attribution fell into an unnamed overflow column.
    out = os.path.join(config.data_dir(cfg), "chemicals.csv")
    locking.append_locked(out, CHEM_COLS, row)

    # A HISTORY THAT RECORDS DELETIONS AND NOT CREATIONS IS HALF A HISTORY.
    # dose.edit and dose.delete both wrote an audit row and dose.log did not, so
    # the trail could show a dose being removed with no record of it ever having
    # been added — and chemicals.csv's own `by` column is the only other source.
    # The id in the id COLUMN. dose.log passed none at all, so every dose row
    # ever written had it empty, while dose.edit and dose.delete smuggled it
    # into `object` as "ts [id]" — three spellings for one fact, and audit.py's
    # own comment says the column exists precisely so `object` is not
    # overloaded. Two doses logged in the same second were addressable in
    # chemicals.csv and byte-identical in the permanent record.
    audit.record("dose.log", row["ts"],
                 f"{row['amount']} {row['unit']} {row['chemical']} @ {row['pct']}%"
                 + (f" — {row['note']}" if row["note"] else ""),
                 by=who, cfg=cfg, id=row.get("id", ""))

    # Through config.volume(), which answers None when nobody has said how big
    # the pool is. This reached past it into the raw config and defaulted to
    # 15,000, so an unconfigured install was handed an estimated effect on a
    # notional pool and the page presented it as a fact about the reader's.
    gal = config.volume(cfg)
    return {"logged": row,
            # Returned so the caller that just logged it can address it without
            # a second lookup -- the one identity of this row, not its minute.
            "id": row["id"],
            "effects": CH.effects(chem, amount, unit, pct, gal) if gal else None,
            "gallons_known": gal is not None}, None


def find_dose(rows, data, cfg):
    """The one row an edit or a delete names, or (None, why).

    THE CALLER MUST HOLD THE CHEMICALS LOCK. ensure_ids() may write, and the
    read that chose the row and the write that changes it have to be one
    operation for the same reason logging does.

    `id` first and `ts` still accepted: the page addresses rows by timestamp
    today and an install is not re-rendered by this change. A ts that names one
    row is as good an answer as an id; a ts that names several is the defect
    this exists to end, and it now refuses with the ids rather than with
    nothing, so there is a way out of it from the same screen.

    Returns (row, None) or (None, message).
    """
    from . import render
    ident = _s(data.get("id")).strip()
    if ident:
        hit = [r for r in rows if (r.get("id") or "").strip() == ident]
        if not hit:
            return None, "no entry with that id"
        if len(hit) > 1:                      # ensure_ids makes this unreachable
            return None, f"{len(hit)} entries share that id"
        return hit[0], None
    ts = _s(data.get("ts")).strip()
    if not ts:
        return None, "no timestamp given"
    hit = [r for r in rows if r.get("ts") == ts]
    if not hit:
        return None, "no entry with that timestamp"
    if len(hit) > 1:
        return None, (
            f"{len(hit)} entries share that timestamp. The dose form records to "
            f"the minute, so this is two doses logged in the same one — say which "
            f"by its id: "
            + ", ".join(f"{(r.get('id') or '?')} ({r.get('amount','')} "
                        f"{r.get('unit','')} {r.get('chemical','')})" for r in hit))
    return hit[0], None


def delete_chemical(data, cfg, who=CONSOLE):
    """Serialised against the other chemicals.csv writers. See locking.py.

    Logging appends while editing and deleting rewrite the whole file, so an
    append landing inside a rewrite was dropped: the browser was shown "logged"
    and the estimated effect, and the row was not there afterwards. Nine
    concurrent logs, six rows. The lock covers the read AND the write, because
    it is the gap between them that loses the row.
    """
    with locking.exclusive(config.data_dir(cfg), "chemicals"):
        return _delete_chemical(data, cfg, who)


def _delete_chemical(data, cfg, who=CONSOLE):
    """Remove one logged dose, identified by its own id.

    A log you can only append to is a log that permanently carries its own
    typos, and a fabricated 24 fl oz of acid is worse for the fit than no row at
    all — the model would attribute a real pH change to a dose that never
    happened. So this exists, it matches on the row's id rather than on a row
    index (indices shift as rows are added) or on its timestamp (two doses in
    one minute share one), and it refuses to run if the match is not exactly one
    row.
    """
    out = os.path.join(config.data_dir(cfg), "chemicals.csv")
    if not os.path.exists(out):
        return None, "nothing logged yet"
    rows = list(csv.DictReader(open(out)))
    # Before the match, so the ids a refusal names are the ids on disk. A row
    # written before the column existed, or by bin/chem, has none until here.
    if CH.ensure_ids(rows):
        locking.rewrite_locked(out, CHEM_COLS, rows)
    gone, why = find_dose(rows, data, cfg)
    if why:
        return None, why
    ts = gone.get("ts", "")
    keep = [r for r in rows if r is not gone]
    # Migrate, then rewrite -- one call, so an unknown column on disk refuses
    # here exactly as it does when a dose is appended. This rebuilt the file
    # from CHEM_COLS alone and silently deleted anything else.
    locking.rewrite_locked(out, CHEM_COLS, keep)
    audit.record("dose.delete", ts,
                 f"{gone.get('amount','')} {gone.get('unit','')} "
                 f"{gone.get('chemical','')}".strip(),
                 by=who, cfg=cfg, id=gone.get("id", ""))
    return {"deleted": ts, "id": gone.get("id", ""),
            "remaining": len(keep)}, None


def _stock_path(cfg):
    return os.path.join(config.data_dir(cfg), STOCK.FILE)


def log_stock(data, cfg, who=CONSOLE):
    from . import render
    with locking.exclusive(config.data_dir(cfg), "stock"):
        row, why = STOCK.validate(data, dt.datetime.now(), render.when, render.CLOCK_SKEW)
        if why:
            return None, why
        row.update({"by": who, "id": CH.new_id()})
        locking.append_locked(_stock_path(cfg), STOCK.COLS, row)
    audit.record(f"stock.{row['kind']}", row["ts"], STOCK.describe(row),
                 by=who, cfg=cfg, id=row["id"])
    return {"logged": row, "id": row["id"]}, None


def edit_stock(data, cfg, who=CONSOLE):
    from . import render
    out = _stock_path(cfg)
    with locking.exclusive(config.data_dir(cfg), "stock"):
        if not os.path.exists(out):
            return None, "nothing recorded yet"
        rows = list(csv.DictReader(open(out, newline="")))
        if CH.ensure_ids(rows):
            locking.rewrite_locked(out, STOCK.COLS, rows)
        target, why = find_dose(rows, data, cfg)
        if why:
            return None, why
        # `ts` in the body names the row (find_dose's fallback); a new time
        # arrives as new_ts, the way the dose edit takes it.
        body = {k: v for k, v in data.items() if k not in ("ts", "id")}
        if data.get("new_ts"):
            body["ts"] = data["new_ts"]
        row, why = STOCK.validate(body, dt.datetime.now(), render.when, render.CLOCK_SKEW, target)
        if why:
            return None, why
        row["by"] = who
        locking.rewrite_locked(out, STOCK.COLS,
                               [row if r is target else r for r in rows])
    audit.record("stock.edit", target.get("ts", ""), STOCK.describe(row),
                 by=who, cfg=cfg, id=row.get("id", ""))
    return {"edited": row["ts"], "id": row.get("id", "")}, None


def delete_stock(data, cfg, who=CONSOLE):
    out = _stock_path(cfg)
    with locking.exclusive(config.data_dir(cfg), "stock"):
        if not os.path.exists(out):
            return None, "nothing recorded yet"
        rows = list(csv.DictReader(open(out, newline="")))
        if CH.ensure_ids(rows):
            locking.rewrite_locked(out, STOCK.COLS, rows)
        gone, why = find_dose(rows, data, cfg)
        if why:
            return None, why
        keep = [r for r in rows if r is not gone]
        locking.rewrite_locked(out, STOCK.COLS, keep)
    audit.record("stock.delete", gone.get("ts", ""), STOCK.describe(gone),
                 by=who, cfg=cfg, id=gone.get("id", ""))
    return {"deleted": gone.get("ts", ""), "id": gone.get("id", ""),
            "remaining": len(keep)}, None


def edit_chemical(data, cfg, who=CONSOLE):
    """Serialised against the other chemicals.csv writers. See locking.py.

    Logging appends while editing and deleting rewrite the whole file, so an
    append landing inside a rewrite was dropped: the browser was shown "logged"
    and the estimated effect, and the row was not there afterwards. Nine
    concurrent logs, six rows. The lock covers the read AND the write, because
    it is the gap between them that loses the row.
    """
    with locking.exclusive(config.data_dir(cfg), "chemicals"):
        return _edit_chemical(data, cfg, who)


def _edit_chemical(data, cfg, who=CONSOLE):
    """Change one logged dose in place, identified by its own id.

    Editable rather than corrected-over, unlike a lab result: this row is OUR
    record of something we did, not somebody else's measurement being
    re-delivered on every pull. Nothing will put back a wrong amount, so there
    is nothing to layer over.

    The whole row is rewritten from validated fields rather than patched, so a
    partially-applied edit is not a state this can reach — and it runs through
    the same catalogue checks as logging a new one, because an edit that could
    write a unit the CLI would refuse is a second, weaker validator.
    """
    from . import render
    out = os.path.join(config.data_dir(cfg), "chemicals.csv")
    if not os.path.exists(out):
        return None, "nothing logged yet"

    rows = list(csv.DictReader(open(out)))
    if CH.ensure_ids(rows):
        locking.rewrite_locked(out, CHEM_COLS, rows)
    target, why = find_dose(rows, data, cfg)
    if why:
        return None, why
    ts = target.get("ts", "")

    row = dict(target)
    chem = _s(data.get("chemical") or row.get("chemical")).strip()
    if chem not in CH.CHEMICALS:
        return None, f"unknown chemical {chem!r}"
    unit = _s(data.get("unit") or row.get("unit")).strip()
    if unit not in CH.units_for(chem):
        return None, f"{unit!r} is not a unit for a {CH.CHEMICALS[chem]['phase']}"
    amount = _num(data.get("amount", row.get("amount")))
    pct = _num(data.get("pct", row.get("pct")))
    if amount is None or pct is None:
        return None, "amount and strength have to be numbers"
    ok, why = CH.plausible_amount(chem, amount, unit)
    if not ok:
        return None, why
    if not (0 < pct <= 100):
        return None, "strength is a percentage"

    # A COLLIDING TIMESTAMP IS NO LONGER A COLLIDING IDENTITY. The refusal
    # below used to be load-bearing -- moving one dose onto another's minute
    # made both unaddressable forever -- and it is now a courtesy: the rows keep
    # their own ids either way. Kept because two doses in one minute are almost
    # always the double-click rather than the intention, and saying so while it
    # can still be undone is worth more than quietly allowing it.
    # THE ONE FIELD THIS ROUTE DID NOT CHECK WAS THE ONE EVERYTHING INDEXES ON.
    #
    # chemical, unit, amount and pct are all validated above, and note is
    # capped — and new_ts went in unparsed, unbounded and uncapped. Measured:
    # "not-a-time" stored verbatim, 400 characters stored verbatim, an empty
    # string leaving a dose with no timestamp at all, and a date in 2030
    # accepted through the form.
    #
    # That last one is not cosmetic. dose_response pairs each dose with the
    # reading that followed it, so a dose moved into the future drops out of
    # the fit silently: this pool's MEASURED acid coefficient — the number the
    # whole product exists to produce — went from 120 fl oz per 0.1 pH to 80,
    # with the operator told only "edited".
    #
    # render.when() is the one parser and render.is_future() the one tolerance,
    # and the row is stored in the single canonical spelling so an ordinary
    # amount-only edit cannot leave two timestamp formats in one file.
    new_ts = _s(data.get("new_ts") or ts).strip()[:40]
    when_new = render.when(new_ts)
    if not when_new:
        return None, "that is not a date and time this understands"
    if render.is_future(new_ts):
        return None, "that time is in the future"
    new_ts = when_new.astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    if new_ts != ts and any(r.get("ts") == new_ts for r in rows):
        return None, "another entry already has that timestamp"

    row.update({"ts": new_ts, "chemical": chem, "amount": f"{amount:g}",
                "unit": unit, "pct": f"{pct:g}",
                "note": _s(data.get("note", row.get("note")))[:200],
                "by": who})

    # By identity, not by timestamp. `r.get("ts") == ts` rewrote EVERY row
    # sharing the minute with the edited one -- so on the pair of rows this
    # change exists to make addressable, one edit would have overwritten both
    # with the same values.
    locking.rewrite_locked(out, CHEM_COLS,
                           [row if r is target else r for r in rows])
    audit.record("dose.edit", ts,
                 (f"-> {new_ts} " if new_ts != ts else "") +
                 f"{amount:g} {unit} {chem} @ {pct:g}%",
                 by=who, cfg=cfg, id=row.get("id", ""))
    gal = config.volume(cfg)
    return {"edited": new_ts, "id": row.get("id", ""), "chemical": chem,
            "effects": CH.effects(chem, amount, unit, pct, gal) if gal else None,
            "gallons_known": gal is not None}, None
