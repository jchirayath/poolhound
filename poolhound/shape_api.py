"""The Volume tab's two routes: computing a volume from an outline (public,
pure) and saving a pool shape (gated). The arithmetic is pool_shape.py's.

server.py re-exports every name here.
"""
from .access import CONSOLE
from . import pool_shape
import datetime as dt, math
from . import audit
from .settings_write import edit_toml


def compute_pool_shape(data, cfg):
    """Work out the volume and show the reasoning, without adopting it.

    Calculating and committing were the same action, which meant the only way to
    see how a number was arrived at was to already be using it. That is backwards
    for a figure every dose calculation multiplies through — you want to look at
    the breakdown, disagree with a depth, and try again before anything changes.
    """
    data = clean_shape(data)
    err = _validate_shape(data)
    if err:
        return None, err
    result, e2 = pool_shape.compute(data)
    if e2:
        return None, e2
    out = {k: v for k, v in result.items() if k != "shape"}
    out["shape_summary"] = result.get("shape")
    out["saved"] = False
    return out, None


# THE FIELDS A POOL SHAPE HAS, and what each one is. save_pool_shape stored
# `dict(data)` -- whatever the browser posted, any key, any size, any type --
# into pool_shape.json, which the private page reads back and renders. A record
# that is shown later is kept to what the tracer and the stock-design form
# actually send, typed, and nothing else.
_SHAPE_NUM = ("shallow_ft", "deep_ft", "lobe_near_ft", "lobe_far_ft", "uniform_ft",
              "flat_shallow", "flat_deep", "ledge_sqft", "ledge_depth_ft",
              "ft_per_px", "length_ft", "width_ft", "spa_gallons", "preview_gallons")


_SHAPE_CAMERA = ("img_w", "img_h", "focal35", "height_ft", "tilt_deg", "roll_deg")


_SHAPE_SPA_NUM = ("depth_ft", "bench_width_ft", "bench_depth_ft", "step_sqft",
                  "step_depth_ft")


_SHAPE_MODELS = ("linear", "lobes", "constant")


def _shape_num(v):
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return v if math.isfinite(v) and abs(v) <= 1e7 else None


def _shape_points(v, most):
    """A list of at most `most` [x, y] number pairs, or None."""
    if not isinstance(v, list) or len(v) > most:
        return None
    out = []
    for p in v:
        if not isinstance(p, (list, tuple)) or len(p) != 2:
            return None
        x, y = _shape_num(p[0]), _shape_num(p[1])
        if x is None or y is None:
            return None
        out.append([x, y])
    return out


def clean_shape(data):
    """Only the known keys of a pool shape, each of its own type.

    Unknown keys are dropped and so is a known key of the wrong type -- the
    browser sends null for an empty number field, which must not refuse the
    save. A malformed outline is left out and then refused by _validate_shape
    for lacking one, so the caller still gets the reason.
    """
    if not isinstance(data, dict):
        return {}
    out = {}
    for k in _SHAPE_NUM:
        n = _shape_num(data.get(k))
        if n is not None:
            out[k] = n
    if isinstance(data.get("flip"), bool):
        out["flip"] = data["flip"]
    if data.get("model") in _SHAPE_MODELS:
        out["model"] = data["model"]
    t = data.get("template")
    if t not in (None, "", False):
        # Kept as given when it is text, so _validate_shape names the unknown
        # design; anything else is refused there as not a design at all.
        out["template"] = t[:64] if isinstance(t, str) else f"<{type(t).__name__}>"
    pts = _shape_points(data.get("points"), 500)
    if pts is not None:
        out["points"] = pts
    elif "points" in data:
        out["points"] = "invalid"
    r = data.get("rectify")
    if isinstance(r, dict):
        src, dst = _shape_points(r.get("src"), 4), _shape_points(r.get("dst"), 4)
        if src and dst:
            out["rectify"] = {"src": src, "dst": dst}
    c = data.get("camera")
    if isinstance(c, dict):
        cam = {k: _shape_num(c.get(k)) for k in _SHAPE_CAMERA}
        out["camera"] = {k: v for k, v in cam.items() if v is not None}
    s = data.get("spa")
    if isinstance(s, dict):
        spa = {k: _shape_num(s.get(k)) for k in _SHAPE_SPA_NUM}
        spa = {k: v for k, v in spa.items() if v is not None}
        sp = _shape_points(s.get("points"), 500)
        if sp is not None:
            spa["points"] = sp
        if isinstance(s.get("unit_feet"), bool):
            spa["unit_feet"] = s["unit_feet"]
        out["spa"] = spa
    return out


def _validate_shape(data):
    """Store a traced outline and adopt the volume it implies.

    The browser previews the same figure live so it moves as the outline is
    dragged, but the number written here is recomputed from the raw inputs on
    this side, and that is the one that counts. A preview and a stored value
    that quietly disagree is the sort of bug found months later by someone
    wondering why the dashboard reports a figure the tool never showed them —
    so the two are compared and the difference is returned rather than hidden.

    The inputs are kept alongside the answer so the outline can be reopened and
    adjusted. Redoing the whole trace to move one point would guarantee it never
    gets refined.
    """
    # Two ways in: a traced outline, or a stock design plus dimensions. The
    # validation has to know that, or the design route is rejected for lacking
    # points it was never going to have.
    if data.get("template"):
        from . import templates as TPL
        if data["template"] not in TPL.TEMPLATES:
            return f"unknown design {data['template']!r}"
        for k in ("length_ft", "width_ft"):
            v = data.get(k)
            if not isinstance(v, (int, float)) or not (0 < v <= 200):
                return f"{k.replace('_ft','')} must be between 0 and 200 feet"
    else:
        pts = data.get("points")
        if not isinstance(pts, list) or len(pts) > 500:
            return "expected a list of at most 500 traced points"
        for p in pts:
            if (not isinstance(p, (list, tuple)) or len(p) != 2
                    or not all(isinstance(c, (int, float)) for c in p)):
                return "each point must be a pair of numbers"
    return None


def save_pool_shape(data, cfg, who=CONSOLE):
    # Cleaned BEFORE it is computed, so the stored inputs and the computed
    # answer are the same record. preview_gallons is a question about this
    # request, not part of the pool, and is not stored.
    data = clean_shape(data)
    err = _validate_shape(data)
    if err:
        return None, err
    result, err = pool_shape.compute(data)
    if err:
        return None, err

    record = {k: v for k, v in data.items() if k != "preview_gallons"}
    record["computed"] = result
    record["saved"] = dt.datetime.now().strftime("%Y-%m-%dT%H:%M:%S%z")
    pool_shape.save(record, cfg)

    # Pool and spa are kept as separate figures, and whether the total includes
    # the spa is a plumbing question rather than a geometric one: a spa that
    # spills over continuously shares one body of water with the pool and every
    # dose is diluted by both, while one isolated behind a valve is a second
    # pool that happens to be nearby. Storing them apart means that decision can
    # be changed later without re-tracing anything.
    spa_gal = round((result.get("spa") or {}).get("gallons", 0))
    pool_gal = round(result.get("pool_only_gallons", result["gallons"]))
    shares = bool(cfg.get("pool", {}).get("spa_shares_water", True))
    gal = combined_volume(pool_gal, spa_gal, shares)
    # WHO RE-TRACED THE POOL. This route rewrites volume_gallons — the number
    # every dose calculation multiplies through — and recorded nothing at all,
    # so a figure that had moved could not be attributed to anybody, while a
    # settings save that changed the same key was audited. It took no `who`
    # either: the dispatch handed self.whoami() to chemical, control, reading,
    # lab-correction and settings, and to nothing else.
    was = num_or_none((cfg.get("pool") or {}).get("volume_gallons"))
    audit.record("pool_shape", "pool.volume_gallons",
                 f"{'' if was is None else f'{was:g} -> '}{gal:g} gal "
                 f"(pool {pool_gal:g} + spa {spa_gal:g}, "
                 f"{'shared' if shares else 'spa isolated'})",
                 by=who, cfg=cfg)
    edit_toml(cfg["_source"], {("pool", "volume_gallons"): gal,
                               ("pool", "pool_only_gallons"): pool_gal,
                               ("pool", "spa_gallons"): spa_gal,
                               # Traced from a photograph with one measured
                               # distance is still an estimate — a good one, but
                               # the pages should keep saying so until the acid
                               # response measures the volume directly.
                               ("pool", "volume_estimated"): True})
    # Return the whole analysis, not a summary of it. The page has a verdict
    # block built to explain the classification, the pool/spa split, the bench,
    # the comparison against length x width and where the uncertainty comes from
    # — and a trimmed response left it with nothing to say, which is a subtler
    # version of computing the thing and throwing it away.
    out = {k: v for k, v in result.items() if k != "shape"}
    out["shape_summary"] = result.get("shape")
    out["saved_volume_gallons"] = gal
    out["saved_pool_gallons"] = pool_gal
    out["saved_spa_gallons"] = spa_gal
    out["spa_shares_water"] = shares
    preview = data.get("preview_gallons")
    if isinstance(preview, (int, float)) and preview > 0:
        drift = abs(preview - result["gallons"]) / result["gallons"] * 100
        if drift > 1.0:
            out["preview_disagreed_pct"] = round(drift, 1)
    return out, None


def combined_volume(pool_gal, spa_gal, shares):
    """Which body of water a dose is measured against.

    One expression, two callers. It lived only inside save_pool_shape, so the
    Settings checkbox -- whose own label promises "the figures stay separate
    either way, so this can change later without re-tracing anything" -- wrote
    spa_shares_water to config.toml and recomputed NOTHING. Unticking it left
    the combined pool+spa figure in place and every dose on Chemicals and Pool
    chemistry kept multiplying through hundreds of gallons the product had just
    been told were behind a valve, while the save reported success.
    """
    return (pool_gal or 0) + (spa_gal or 0) if shares else (pool_gal or 0)


def num_or_none(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None
