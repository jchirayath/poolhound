#!/usr/bin/env python3
"""Daily WaterGuru pull -> data/readings.csv (+ raw JSON kept verbatim).

TWO DIFFERENT CADENCES IN ONE RESPONSE, AND THEY MUST NOT BE CONFLATED
  The SENSE pod measures FREE_CL, PH and SKIMMER_FLOW in the water, daily.
  Everything else — TA, CH, CYA, SALT, PHOSPHATES, COPPER, IRON,
  SATURATION_INDEX — is laboratory analysis of a sample posted to WaterGuru, so
  it arrives whenever a sample was last sent, currently four weeks old. Writing
  a stale CYA into today's row as if measured today would silently fabricate a
  time series, so each value is stored with the timestamp it was actually
  measured at, and the lab values go to their own file.

  CYA matters more than its update rate suggests: it sets how much UV protection
  the chlorine has, so it is the main confounder in any FC-loss model. It has to
  be carried as a slow-moving input, not ignored.

The raw response is always saved. The upstream project asks for no more than
one or two calls a day, so a parser bug must never cost a re-fetch.
"""
import csv, json, os, sys, time

from . import config
from . import locking

DATA = config.data_dir()

DAILY = {"FREE_CL": "free_cl", "PH": "ph", "SKIMMER_FLOW": "skimmer_flow"}
LAB = {"TA": "ta", "CH": "ch", "CYA": "cya", "SALT": "salt",
       "PHOSPHATES": "phosphates", "COPPER": "copper", "IRON": "iron",
       "SATURATION_INDEX": "saturation_index"}

# THE POD'S CONSUMABLE, AND THE VENDOR'S OWN ADVICE. Both were in every response
# and both were dropped: the cassette was known only when WaterGuru's alert text
# happened to say "Replace cassette", and its dosing advice not at all. Each
# goes to its own file because each has its own cadence -- the cassette count
# changes once per test, the advice once per out-of-range measurement -- and
# because the raw JSON is not backed up and these are.
#
# pod.csv: one row when the cassette's state changes (dedup on the values,
# like wg_targets.csv). auto_hrs is the pod's own test interval, which is the
# forecast's fallback rate until there is history since the last refill.
POD = "pod.csv"
POD_COLS = ["fetched", "cassette_left", "cassette_max", "cassette_refilled", "auto_hrs"]
# wg_advice.csv: one row per (measurement, analyte) the vendor advised a dose
# for, keyed on both so a second pull of the same reading writes nothing.
ADVICE = "wg_advice.csv"
ADVICE_COLS = ["id", "measured", "source", "condition", "chemical", "amount",
               "unit", "pct", "summary", "fetched"]


def _cassette(pod_entry):
    """The cassette refillable of one pods[] entry, or {}.

    Found by its unit (pads) or its label rather than a type code: the
    battery's type is BATT, and the cassette's has never been seen spelled.
    """
    for x in (pod_entry or {}).get("refillables") or []:
        if not isinstance(x, dict):
            continue
        if str(x.get("unit") or "").lower() == "pad" or \
                "cassette" in str(x.get("label") or "").lower():
            return x
    return {}


def pod_row(d, fetched):
    """The pod row for one response, or None when it carries no cassette."""
    wb = ((d or {}).get("waterBodies") or [{}])[0] or {}
    pods = wb.get("pods") or []
    p = pods[0] if pods and isinstance(pods[0], dict) else {}
    c = _cassette(p)
    if not c or c.get("amountLeft") in (None, ""):
        return None
    return {"fetched": fetched,
            "cassette_left": str(c.get("amountLeft")),
            "cassette_max": str(c.get("maxAmount") or ""),
            "cassette_refilled": str(c.get("refillTime") or ""),
            "auto_hrs": str((p.get("pod") or {}).get("measAutoHrs") or "")}


def advice_rows(d, fetched):
    """The vendor's add-a-chemical advice, one row per measurement and analyte.

    Taken from measurements[].alerts[], which carry the measurement's own time;
    the water body's top-level alerts repeat the same advice without it. Only
    the addChemical kind: a battery or cassette "advice" is a purchase, and
    the cassette has its own file. The summary is the vendor's sentence,
    carried as text and escaped wherever it is shown.
    """
    wb = ((d or {}).get("waterBodies") or [{}])[0] or {}
    out = []
    for m in wb.get("measurements") or []:
        if not isinstance(m, dict):
            continue
        for a in m.get("alerts") or []:
            act = ((a or {}).get("advice") or {}).get("action") or {}
            add = act.get("addChemical") if isinstance(act, dict) else None
            if not isinstance(add, dict):
                continue
            vol = add.get("asVolume") or add.get("asWeight") or {}
            amt = (vol.get("amount") or {}).get("floatVal")
            pct = (vol.get("concentrationPct") or {}).get("floatVal")
            measured = str(m.get("measureTime") or "")
            source = str(a.get("source") or m.get("type") or "")
            if not measured or not source:
                continue
            out.append({"id": f"{measured}|{source}", "measured": measured,
                        "source": source, "condition": str(a.get("condition") or ""),
                        "chemical": str(add.get("chemical") or ""),
                        "amount": "" if amt is None else str(amt),
                        "unit": str(vol.get("unit") or ""),
                        "pct": "" if pct is None else str(pct),
                        "summary": str(act.get("summary") or "")[:300],
                        "fetched": fetched})
    return out


def _append_if_changed(data, name, path, cols, row):
    """Append `row` unless it matches the last row on every column but fetched.

    Read-decide-append inside the lock, for the same reason append_if_new is.
    """
    with locking.exclusive(data, name):
        if os.path.exists(path):
            with open(path, newline="") as f:
                rows = list(csv.DictReader(f))
            if rows and all(str(rows[-1].get(c, "")) == str(row.get(c, ""))
                            for c in cols if c != "fetched"):
                return False
        locking.append_locked(path, cols, row)
        return True


def record_pod_and_advice(d, fetched, data=None):
    """(pod row written?, advice rows written) for one response."""
    data = data or DATA
    wrote_pod = False
    row = pod_row(d, fetched)
    if row:
        wrote_pod = _append_if_changed(data, "pod", os.path.join(data, POD), POD_COLS, row)
    n = 0
    for r in advice_rows(d, fetched):
        n += bool(locking.append_if_new(data, "wg_advice", os.path.join(data, ADVICE),
                                        ADVICE_COLS, r, "id"))
    return wrote_pod, n


def backfill(raw_dir=None, data=None):
    """Fill pod.csv and wg_advice.csv from every saved response, oldest first.

    Touches ONLY those two files: replaying old responses through main() would
    append old vendor targets after the current ones. `fetched` is the file
    name's stamp (local time, as collect_wg writes it), so the cassette's
    history is dated when it was seen, not when it was backfilled. Safe to run
    twice -- both writers dedup.
    """
    import datetime as dt, glob, re
    from zoneinfo import ZoneInfo
    data = data or DATA
    raw_dir = raw_dir or os.path.join(data, "raw")
    zone = ZoneInfo(config.DEPLOY_TZ)
    pods = adv = files = 0
    # pod.csv dedups against its LAST row only, so replaying a response older
    # than that row would append the old count after the new one. Anything no
    # newer than what is already recorded is skipped for the cassette (its
    # advice still dedups on its own key).
    seen_until = None
    pod_path = os.path.join(data, POD)
    if os.path.exists(pod_path):
        with open(pod_path, newline="") as f:
            prior = list(csv.DictReader(f))
        if prior:
            try:
                seen_until = dt.datetime.strptime(prior[-1]["fetched"], "%Y-%m-%dT%H:%M:%S%z")
            except (KeyError, ValueError):
                seen_until = None
    for path in sorted(glob.glob(os.path.join(raw_dir, "wg-*.json"))):
        m = re.search(r"wg-(\d{8})-(\d{4})\.json$", path)
        if not m:
            continue
        try:
            with open(path) as f:
                d = json.load(f)
        except (OSError, ValueError):
            continue
        t = dt.datetime.strptime(m[1] + m[2], "%Y%m%d%H%M").replace(tzinfo=zone)
        stamp = t.strftime("%Y-%m-%dT%H:%M:%S%z")
        if seen_until is not None and t <= seen_until:
            p = False
            a = sum(bool(locking.append_if_new(data, "wg_advice", os.path.join(data, ADVICE),
                                               ADVICE_COLS, r, "id"))
                    for r in advice_rows(d, stamp))
        else:
            p, a = record_pod_and_advice(d, stamp, data)
        files += 1; pods += p; adv += a
    return files, pods, adv

def val(m):
    for k in ("floatValue", "intValue"):
        if k in m: return m[k]
    return m.get("value")


def lab_rows(wb, meas, fetched):
    """One lab.csv row per measurement time, each holding only what was
    measured then (main() says why, with the day it was found). A measure
    with no time of its own falls back to labResultsTime, as every row did."""
    lab_time = wb.get("labResultsTime") or meas.get("CYA", {}).get("measureTime", "")
    by_time = {}
    for t, col in LAB.items():
        if t not in meas:
            continue
        stamp = str(meas[t].get("measureTime") or lab_time or "")
        if stamp:
            by_time.setdefault(stamp, {})[col] = val(meas[t])
    out = []
    for stamp in sorted(by_time):
        row = {"measured": stamp, "fetched": fetched}
        for col in LAB.values():
            row[col] = by_time[stamp].get(col, "")
        out.append(row)
    return out


def append(path, row, cols):
    """One row, under the lock, after migrating the header.

    This was a bare append. Three collectors and the agent ingest write into the
    same data directory on the same schedule -- cron fires this at 14:00 while
    the Pi pushes a sample every fifteen minutes and every browser write renders
    -- so "nobody else is writing right now" was an assumption, not a fact. And
    without the migration step, adding a column to COLS here would have written
    long rows under a short header, which is the corruption locking.py exists to
    refuse.

    The lock is named for the file, so readings.csv, lab.csv and wg_targets.csv
    serialise independently rather than blocking each other.
    """
    name = os.path.splitext(os.path.basename(path))[0]
    locking.append_row(os.path.dirname(path) or ".", name, path, cols, row)

def main():
    if "--backfill" in sys.argv:
        files, pods, adv = backfill()
        print(f"  backfill: {files} saved responses read; {pods} cassette row(s), "
              f"{adv} advice row(s) written")
        return 0
    # --from-file lets the parser be developed and re-run against a saved
    # response. The API is rate-limited to once or twice a day, so a parser
    # change must never require spending a call to test it.
    if "--from-file" in sys.argv:
        src = sys.argv[sys.argv.index("--from-file") + 1]
        d = json.load(open(src))
        print(f"  (offline, from {os.path.basename(src)})")
    else:
        from . import waterguru
        d = waterguru.fetch()
        os.makedirs(os.path.join(DATA, "raw"), exist_ok=True)
        raw = os.path.join(DATA, "raw", "wg-%s.json" % time.strftime("%Y%m%d-%H%M"))
        json.dump(d, open(raw, "w"), indent=2); os.chmod(raw, 0o600)

    wb = d["waterBodies"][0]
    meas = {m["type"]: m for m in wb.get("measurements", [])}

    daily = {"fetched": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
             "measured": wb.get("latestMeasureTime", ""),
             "water_temp": wb.get("waterTemp", ""),
             "status": wb.get("status", ""),
             "alerts": "; ".join(a.get("text", "") for a in wb.get("alerts", []))}
    for t, col in DAILY.items():
        daily[col] = val(meas[t]) if t in meas else ""
    cols = ["fetched", "measured", "free_cl", "ph", "water_temp",
            "skimmer_flow", "status", "alerts"]
    # Deduped on the measurement timestamp, exactly as the lab rows eleven lines
    # below already were. Without it a second pull the same day — a manual run, a
    # Refresh press, a cron retry — appended the same pod measurement again. The
    # household's own file carries the 2026-09-08 reading twice because of it,
    # and everything that counts rows (including "Model readiness", which decides
    # when there is enough data to fit the coefficients) counted it twice.
    # THE DEDUP READ MUST BE INSIDE THE LOCK. This read the file, decided, and
    # then called an append that took the lock — so the lock covered the write
    # and not the decision, and two runs both found the timestamp absent and
    # both wrote it. /api/refresh spawns this as a subprocess while cron fires
    # the same collector at 14:00. Measured before the change: 12 of 12
    # concurrent pairs duplicated one measurement.
    readings_path = os.path.join(DATA, "readings.csv")
    wrote_reading = bool(daily["measured"]) and locking.append_if_new(
        DATA, "readings", readings_path, cols, daily, "measured")

    # Lab values, written only when the measurement timestamp is one we have not
    # already recorded — otherwise a daily cron would repeat month-old lab work.
    lab_path = os.path.join(DATA, "lab.csv")
    lab_cols = ["measured", "fetched"] + list(LAB.values())
    # labResultsTime is the payload's own name for when the lab ran. Deriving it
    # from CYA's measureTime worked only because CYA happens to be a lab measure;
    # if WaterGuru ever moves CYA to the pod, that would start dating lab rows by
    # a daily reading and silently create one lab row per day.
    #
    # AND ONE ROW PER MEASUREMENT TIME, each holding only what was measured
    # then. MEASURED 2026-12-09: a new cassette tested alkalinity, calcium,
    # stabiliser and the saturation index at the pod (22:55Z) while salt,
    # phosphates, copper and iron still dated from the 24 Oct mailed sample.
    # Every lab row was dated by labResultsTime -- 24 Oct -- so the new results
    # read as that row again and were dropped as already recorded. Stamping
    # salt with the new time instead would fabricate a fresh salt reading,
    # which the docstring above forbids. best_lab() reads all rows, newest per
    # measure, so a row with blanks hides nothing.
    wrote = []
    for lab in lab_rows(wb, meas, daily["fetched"]):
        # Same read-inside-the-lock as the pod row above.
        if locking.append_if_new(DATA, "lab", lab_path, lab_cols, lab, "measured"):
            wrote.append(lab["measured"][:10])
    wrote_lab = bool(wrote)

    # WaterGuru publishes the targets it judges this pool against. They are a
    # third opinion alongside our computed bands and Leslie's stated salt range,
    # and they are free — already in a response we have paid for. Recorded only
    # when they change, because they change about never.
    tgt_path = os.path.join(DATA, "wg_targets.csv")
    tgt_cols = ["fetched", "free_cl", "ph", "ta", "ch", "cya", "salt", "flow", "sanitizer"]
    tgt = {"fetched": daily["fetched"],
           "free_cl": wb.get("freeClTargetEffective", ""),
           "ph": wb.get("phTargetEffective", ""),
           "ta": wb.get("taTargetEffective", ""),
           "ch": wb.get("chTargetEffective", ""),
           "cya": wb.get("cyaTargetEffective", ""),
           "salt": wb.get("saltTargetEffective", ""),
           "flow": wb.get("flowGpmTargetEffective", ""),
           "sanitizer": wb.get("sanitizerType", "")}
    # Also read-decide-append, so also inside the lock. This one dedups on the
    # VALUES rather than a timestamp -- the vendor's targets only change when
    # they change -- so it cannot use append_if_new and takes the lock itself.
    with locking.exclusive(DATA, "wg_targets"):
        def same_as_last(path, row, cols):
            if not os.path.exists(path): return False
            rows = list(csv.DictReader(open(path)))
            if not rows: return False
            return all(str(rows[-1].get(c, "")) == str(row.get(c, ""))
                       for c in cols if c != "fetched")
        if not same_as_last(tgt_path, tgt, tgt_cols):
            locking.append_locked(tgt_path, tgt_cols, tgt)

    wrote_pod, n_adv = record_pod_and_advice(d, daily["fetched"])

    body = wb.get("waterBody", {})
    print(f"  measured {daily['measured'][:16]}  FC {daily['free_cl']}  pH {daily['ph']}  "
          f"temp {daily['water_temp']}F  status {daily['status']}")
    if daily["alerts"]: print(f"  alerts: {daily['alerts']}")
    print(f"  pod row: {'written' if wrote_reading else 'already recorded'}")
    print(f"  lab row: {'written (' + ', '.join(wrote) + ')' if wrote_lab else 'already recorded'}")
    print(f"  cassette row: {'written' if wrote_pod else 'unchanged'} · "
          f"vendor advice: {n_adv} new")
    print(f"  vendor targets: FC {tgt['free_cl']} · pH {tgt['ph']} · TA {tgt['ta']} · "
          f"CH {tgt['ch']} · CYA {tgt['cya']} · salt {tgt['salt']}")
    print(f"  pool: {body.get('sizeGallons')} gal · {body.get('userCl')} · "
          f"acid {body.get('userAcidMuriaticPct')}%")
    return 0




if __name__ == "__main__":
    sys.exit(main())
