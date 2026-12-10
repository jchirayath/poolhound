"""WaterGuru's own dosing advice, beside this page's.

WaterGuru sends, with every out-of-range reading, what it would add: "Add 1.3
cups of 31.45% concentration muriatic acid". collect_wg.py records it in
wg_advice.csv. This shows it as a SECOND OPINION and nothing more:

  * Never recomputed. The vendor's amount is carried as the vendor stated it;
    the only arithmetic is converting its unit to the one this page doses in,
    through chemicals.to_base(), so the two figures can be read side by side.
    The dose arithmetic lives in chemicals.py and nowhere else.
  * Never averaged with ours, and neither is called wrong. WaterGuru works
    from its own targets; this page's are set for a salt pool. Two answers
    that differ are data, the same rule as two labs that differ.
  * Only CURRENT advice. A row is shown only while the reading it was given
    for is still the newest one of that analyte: advice about yesterday's pH
    is not advice about today's.

Pure: the caller hands in rows, the current measurement times and the
loaders' parser; nothing here reads a file.
"""
import html

# The vendor's analyte codes, mapped to the keys this page's actions use.
MEASURE = {"PH": "ph", "FREE_CL": "free_cl", "TA": "ta", "CH": "ch",
           "SALT": "salt", "CYA": "cya"}
# The vendor's chemical codes this page knows, and the vendor's unit codes.
# Anything not listed is still shown, in the vendor's own sentence, just
# without the conversion.
CHEMICAL = {"ACID_MURIATIC": "acid"}
UNIT = {"CUP": "cup", "FLOZ": "floz", "FL_OZ": "floz", "OZ": "oz", "QT": "qt",
        "QUART": "qt", "GAL": "gal", "GALLON": "gal", "LB": "lb", "KG": "kg",
        "G": "g"}


def current(rows, measured_now, when):
    """{measure key: newest advice row} for advice about a reading still current.

    measured_now: {measure key: the newest measurement time of that analyte},
    as the loaders have it. A row whose time is not that one is about a
    reading that has since been replaced, and is left out.
    """
    best = {}
    for r in rows or []:
        key = MEASURE.get(str(r.get("source") or "").upper())
        if not key:
            continue
        t = when(r.get("measured"))
        now_t = when(measured_now.get(key))
        if t is None or now_t is None or abs((t - now_t).total_seconds()) > 60:
            continue
        if key not in best or t > when(best[key]["measured"]):
            best[key] = r
    return best


def sentence(r):
    """The vendor's advice as one escaped sentence, with this page's unit beside it."""
    from . import chemicals as CH
    summary = str(r.get("summary") or "").strip()
    try:
        amt = float(r.get("amount"))
    except (TypeError, ValueError):
        amt = None
    chem = CHEMICAL.get(str(r.get("chemical") or "").upper())
    unit = UNIT.get(str(r.get("unit") or "").upper())
    conv = ""
    if amt is not None and chem and unit:
        base = CH.to_base(chem, amt, unit)
        phase = CH.CHEMICALS[chem]["phase"]
        if base is not None and unit not in ("floz", "lb"):
            conv = (f" (about {base:.0f} fl oz)" if phase == "liquid"
                    else f" (about {base:.1f} lb)")
    text = summary or (f"add {r.get('amount')} {r.get('unit')} of "
                       f"{r.get('chemical')}")
    return f"WaterGuru suggests: {html.escape(text)}{html.escape(conv)}"


def attach(acts, advice_now):
    """Put each current piece of advice on this page's action for the same measure.

    Returns the advice that matched no action, for unmatched().
    """
    left = dict(advice_now)
    for a in acts:
        k = a.get("measure")
        if k and k in left:
            a["vendor"] = sentence(left.pop(k))
    return left


def unmatched(left):
    """Advice for a measure this page does not currently ask to dose.

    Listed to keep an eye on, never queued as a pour: this page's targets do
    not call for it, and a dose nobody here would prescribe is not put in the
    line of things to add.
    """
    out = []
    for k, r in sorted(left.items()):
        out.append(dict(pri="watch", title="WaterGuru suggests a dose this page does not",
            detail=(sentence(r) + ". This page's own targets do not call for a dose "
                    "of this right now. WaterGuru works from its own targets, so the "
                    "two can differ; neither is averaged into the other."),
            dose="", src="WaterGuru pod", note=""))
    return out
