"""Target bands for each measure, and the verdict a reading earns against them.

targets() knows the pool is on a salt cell rather than handing out a generic
band. render.py re-exports both.
"""
import re
from .values import num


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
        # Copper has no floor and no aim: a pool wants none. The ceiling is
        # where staining starts -- about 0.3 ppm on plaster, and lower where
        # the pH runs high, because copper comes out of solution as pH rises.
        # A salt pool has no copper of its own, so a reading over it is
        # something dissolving (a heater's exchanger) or something added (a
        # copper algaecide), and the band exists to say so before the stain.
        "copper":  (0.0, 0.0, 0.3),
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
