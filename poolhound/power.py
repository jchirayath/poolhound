"""What the equipment did each day: run spans, daily totals, energy and cost,
and the Power card built from them.
"""
import datetime as dt
from .values import num, when
from .charts import tile


# ------------------------------------------------------------------ day rollup
SEG_MAX = dt.timedelta(minutes=20)   # a sample covers at most this much time


def sample_spans(samples):
    """(when, span, sample) for every sample, oldest first: the time it stands for.

    THE ONE PLACE A SAMPLE BECOMES TIME. by_day() folds these into calendar
    days and fit.py folds them into the stretch between two readings; if each
    worked out spans for itself, the day strip and the coefficient fit could
    disagree about how long the pump ran — which is the one number both of
    them rest on. A sample stands for the quarter-hour after it, capped at
    SEG_MAX, so an outage is a gap and not hours of fictional pumping.
    """
    S = [(when(s.get("ts")), s) for s in samples]
    S = sorted([p for p in S if p[0]], key=lambda p: p[0])
    for i, (t, s) in enumerate(S):
        nxt = S[i + 1][0] if i + 1 < len(S) else None
        span = min(nxt - t, SEG_MAX) if nxt else SEG_MAX
        if span.total_seconds() <= 0:
            continue
        yield t, span, s


def by_day(samples, chems, readings):
    """Fold the 15-minute sample stream into one record per calendar day.

    Runtime is accumulated from the interval each sample REPRESENTS, capped at
    SEG_MAX: the sampler fires every 15 minutes, so a sample stands for the
    quarter-hour after it, but if the Mac was asleep or the Pi unreachable the
    next sample may be hours later and must not be counted as hours of pump
    runtime. Capping turns an outage into a visible gap instead of a fiction."""
    days = {}

    def slot(d):
        return days.setdefault(d, {
            # heat: gas heating is the most expensive thing this pool can do,
            # the notifier mails about every one of its edges, and there was
            # nowhere in the product to look up when it ran or for how long.
            "date": d, "segs": [],
            "hours": {"pump": 0.0, "spa": 0.0, "sheer": 0.0, "heat": 0.0},
            "swg": [], "temp": [], "salt": [], "spa_temp": [],
            "chem": [], "reading": None,
        })

    for t, span, s in sample_spans(samples):
        d = slot(t.date().isoformat())

        for key, col in (("pump", "pump"), ("spa", "spa"), ("sheer", "sheer"),
                         ("heat", "pool_heat")):
            if s.get(col) == "1":
                d["hours"][key] += span.total_seconds() / 3600.0
                # Store as fractional hours-of-day so the strip can place it.
                start = t.hour + t.minute / 60 + t.second / 3600
                d["segs"].append({"k": key, "a": start,
                                  "b": min(24.0, start + span.total_seconds() / 3600.0),
                                  "t": t.strftime("%H:%M")})
        for key, col in (("swg", "swg_pct"), ("temp", "pool_temp"),
                         ("salt", "salt_ppm"), ("spa_temp", "spa_temp")):
            v = num(s.get(col))
            if v is not None: d[key].append(v)

    for c in chems:
        t = when(c.get("ts"))
        if not t: continue
        d = slot(t.date().isoformat())
        d["chem"].append({"at": t.hour + t.minute / 60, "time": t.strftime("%H:%M"),
                          "what": c.get("chemical", ""), "amt": c.get("amount", ""),
                          "unit": c.get("unit", ""), "pct": c.get("pct", ""),
                          "note": c.get("note", "")})

    for r in readings:
        t = when(r.get("measured"))
        if not t: continue
        slot(t.date().isoformat())["reading"] = r

    for d in days.values():
        d["segs"].sort(key=lambda s: s["a"])
        for k in ("swg", "temp", "salt", "spa_temp"):
            d[k] = round(sum(d[k]) / len(d[k]), 1) if d[k] else None
    return [days[k] for k in sorted(days, reverse=True)]


def power_block(e, rated, cost, traj=None, fc_target=None):
    """The Power and runtime card.

    Says what it knows and, when it knows nothing, says why and what would fix
    it -- rather than rendering an empty chart or a zero. The advice at the end
    reuses the free-chlorine fit that already exists instead of introducing a
    second model of the same pool: the salt cell only makes chlorine while the
    pump runs, so production scales with runtime and the equilibrium the fit
    reports is the equilibrium AT THE RUNTIME IT OBSERVED. That assumption is
    stated on the page, because it is the whole basis of the suggestion.
    """
    hrs = e["hours_per_day"]
    out = []

    if not e["any"]:
        hrs = e["hours_per_day_window"]
        why = ("the pump has never reported its wattage to the controller"
               if not e["ever_reported_watts"] else
               "no wattage has been reported recently")
        out.append(
            '<div class="card"><p class="empty" style="margin:0">'
            + (f'The pump ran <b>{hrs:.1f} h a day</b> on average over these days. '
               if hrs else 'No pump runtime has been recorded yet. ')
            + f'There is no energy figure because {why}, and no pump rating has '
              'been entered. Put the rating from the pump\'s label into Settings '
              'and the hours above become kilowatt-hours \u2014 an estimate, and '
              'labelled as one.</p></div>')
        return "".join(out)

    lab = {"measured": "measured at the pump",
           "rated": "estimated from the rating you entered, not measured",
           "mixed": "part measured, part estimated from the rating"}[e["basis"]]
    kpd, ctot = e["kwh_per_day"], e["cost_total"]

    # The same tile object the water measures use — .tl/.tv/.tu, which is what
    # the stylesheet actually defines. The first spelling of this invented
    # .k/.v classes that exist nowhere, so the label and the value ran together
    # as "Pump runtime5.8 h" with no type hierarchy at all.
    def tile(label, value, unit, cls=""):
        return (f'<div class="tile{cls}"><div class="tl">{label}</div>'
                f'<div class="tv">{value}<span class="tu">{unit}</span></div></div>')

    tiles = [tile("Pump runtime", f"{hrs:.1f}", "h/day"),
             tile("Energy", f"{kpd:.1f}", "kWh/day")]
    if cost:
        # class="priv": runtime and kilowatt-hours are facts about the pool's
        # equipment, but what it COSTS is a fact about the household's bill, and
        # the public/private split in this product is drawn on exactly that line
        # — is this about the POOL or about the HOUSE. The build strips it from
        # index.html by class, along with the money in the advice below.
        tiles.append(tile("Cost", f"{kpd * cost:,.2f}", "/day", cls=" priv"))
    # Say what the figures cover. Without this the card averaged over the days
    # it had watts for and presented the result as though it described the whole
    # window -- and on this install the pump only started reporting wattage
    # recently, so every window for weeks is the partial case.
    kd, wd = e.get("known_days") or 0, e.get("window_days") or 0
    covers = (f'Both figures cover the <b>{kd} of {wd} days</b> the pump reported '
              f'its wattage, so they can be read against each other. '
              if kd and wd and kd != wd else
              f'Both figures cover all {wd} days shown. ' if wd else "")
    out.append('<div class="card"><div class="tiles">' + "".join(tiles) + "</div>"
               f'<p class="sub" style="margin:10px 0 0">Energy is {lab}. {covers}'
               f'Runtime is measured from the samples, with any gap in sampling '
               f'left as a gap rather than counted as running.</p></div>')

    # What the runtime could be, from the model that already exists.
    if traj and fc_target and traj.get("equilibrium_adjusted") and traj.get("pump_recent_h"):
        eq, now_h = traj["equilibrium_adjusted"], traj["pump_recent_h"]
        if eq > 0 and now_h > 0 and hrs:
            # TWO RUNTIMES, AND THE SAVING IS MEASURED AGAINST THE ONE ON SCREEN.
            #
            # `hrs` is the tile's figure: the mean over the days this card
            # covers, from by_day(), which caps each sample's interval so an
            # outage reads as a gap. `now_h` is the trajectory's: ONE day, the
            # day of the last reading, counted as a flat 0.25 h per sample with
            # the pump on. They are different quantities and the card printed
            # both, six lines apart, as though they were the same one — 5.1 h/day
            # in the tile and "the 6.50 h this pool has been running" below it.
            #
            # Worse, the saving was 6.50 - want_h: a difference against a SINGLE
            # DAY, presented as a per-day saving and priced as one, which
            # overstated the headline benefit of the section about six-fold. The
            # runtime that would hold the target is a schedule and stands on its
            # own; what changing to it SAVES has to be measured from the runtime
            # this pool actually averages, which is the number beside it.
            want_h = now_h * (fc_target / eq)
            delta = hrs - want_h
            saved = (e["kwh_per_day"] / hrs * delta)
            # Named, so the two never read as one number contradicting itself.
            basis = (f'The fit is built on the <b>{now_h:.2f} h</b> the pump ran on '
                     f'the most recent day with a reading; the saving above is '
                     f'measured from the <b>{hrs:.1f} h a day</b> it has averaged '
                     f'over the days this card covers. '
                     if abs(now_h - hrs) > 0.05 else "")
            if delta > 0.25:
                # Wrapped whole, em dash included, so stripping it from the
                # public build leaves a complete sentence rather than a dangling
                # "— about a day".
                money = (f'<span class="priv"> \u2014 about '
                         f'<b>{saved * cost:,.2f} a day</b></span>' if cost else "")
                out.append(
                    f'<div class="card" style="margin-top:12px"><p style="margin:0">'
                    f'<b>There is runtime to give back.</b> Free chlorine is settling '
                    f'towards <b>{eq:.1f} ppm</b> at the runtime this pool has been '
                    f'keeping, against a target of <b>{fc_target:.1f}</b>. The '
                    f'cell only makes chlorine while the pump runs, so if production '
                    f'scales with runtime, about <b>{want_h:.2f} h</b> would hold the '
                    f'target \u2014 roughly <b>{delta:.2f} h a day</b> less than the '
                    f'<b>{hrs:.1f} h</b> above, <b>{saved:.1f} kWh</b>{money}.</p>'
                    f'<p class="sub" style="margin:8px 0 0">{basis}Change one thing at a time '
                    f'and give it a week: the pool takes days to settle, and a second '
                    f'change landing on an unfinished one leaves neither creditable. '
                    f'Filtration and skimming also need runtime, and this figure knows '
                    f'only about chlorine.</p></div>')
            elif delta < -0.25:
                out.append(
                    f'<div class="card" style="margin-top:12px"><p style="margin:0">'
                    f'<b>Runtime is short for the chlorine this pool needs.</b> Free '
                    f'chlorine settles towards <b>{eq:.1f} ppm</b> at the runtime this '
                    f'pool has been keeping, below the <b>{fc_target:.1f}</b> target. On '
                    f'the same assumption about <b>{want_h:.2f} h</b> would hold it '
                    f'\u2014 <b>{-delta:.2f} h a day</b> more than the <b>{hrs:.1f} h</b> '
                    f'above \u2014 or raise the cell output instead, which costs less '
                    f'than the extra pumping.</p>'
                    + (f'<p class="sub" style="margin:8px 0 0">{basis}</p>' if basis else "")
                    + '</div>')

    return "".join(out)


def energy(days, samples, rated=None, cost=None):
    """What the pump cost to run, per day, and what that figure rests on.

    THE FIGURE HAS TO NAME ITS BASIS

    There are two very different numbers here and conflating them would be the
    same defect as quoting a dose against a volume nobody set. A MEASURED figure
    multiplies real runtime by watts the panel actually reported. An ESTIMATED
    one multiplies real runtime by a rating somebody typed off the pump's label,
    which is its draw at full speed and is wrong by however much a variable
    speed pump is throttled. Both are useful; presenting the second as the first
    is not.

    So every day carries its own basis, and a day with no watts and no rating
    gets hours and no energy at all rather than a plausible-looking zero.

    Runtime comes from by_day(), which caps each sample's interval so an outage
    reads as a gap instead of hours the pump did not run.
    """
    # Mean draw while the pump was actually running, per day. Samples taken with
    # the pump off are excluded rather than averaged in: they are real readings
    # of a stopped pump and would drag the mean toward zero, understating the
    # energy of the hours it did run.
    watts = {}
    for smp in samples:
        t = when(smp.get("ts"))
        if not t or str(smp.get("pump", "")).strip() not in ("1", "1.0"):
            continue
        w = num(smp.get("pump_watts"))
        if w is None or w <= 0:
            continue
        watts.setdefault(t.date().isoformat(), []).append(w)

    out, total_kwh, measured_days, rated_days = [], 0.0, 0, 0
    for d in days:
        hrs = d["hours"]["pump"]
        ws = watts.get(d["date"]) or []
        if ws:
            mean_w, basis = sum(ws) / len(ws), "measured"
            # A day the pump never ran contributes no energy whichever number it
            # would have used, so it must not colour the basis: one idle day
            # falling through to the rating made a fully measured week report
            # itself as "part estimated".
            if hrs > 0: measured_days += 1
        elif rated:
            mean_w, basis = float(rated), "rated"
            if hrs > 0: rated_days += 1
        else:
            out.append({"date": d["date"], "hours": hrs, "kwh": None,
                        "watts": None, "basis": None, "cost": None, "n": 0})
            continue
        kwh = mean_w / 1000.0 * hrs
        total_kwh += kwh
        out.append({"date": d["date"], "hours": hrs, "kwh": kwh, "watts": mean_w,
                    "basis": basis, "n": len(ws),
                    "cost": (kwh * cost) if cost else None})

    known = [e for e in out if e["kwh"] is not None]
    # THE TWO TILES MUST SHARE A DENOMINATOR.
    #
    # kwh_per_day averaged over the days that HAVE a figure; hours_per_day
    # averaged over EVERY day in the window. Printed side by side with the same
    # "/day" unit, over a window where the pump only recently began reporting
    # watts, that is two answers to two different questions wearing one label:
    # with five of six days unmeasured the card asserted a pool pump averaging
    # 55 W and called it "measured at the pump". The savings advice divides one
    # by the other, so the money figure inherited the mismatch.
    #
    # A day with no energy figure is UNKNOWN, not zero, so it cannot simply join
    # the average. Both figures are therefore taken over the days that have one,
    # and the card says how many days that is. The full-window runtime is kept
    # separately for the no-energy case, which is the only honest use for it.
    hrs_known = ([e["hours"] for e in known] or None)
    return {
        "days": out,
        "any": bool(known),
        "known_days": len(known),
        "window_days": len(out),
        # "measured" only when every day that has a figure got it from a
        # reading. One rated day in the set makes the total an estimate, and the
        # page says so rather than averaging the two kinds of number silently.
        "basis": ("measured" if measured_days and not rated_days else
                  "rated" if rated_days and not measured_days else
                  "mixed" if measured_days and rated_days else None),
        "measured_days": measured_days, "rated_days": rated_days,
        "kwh_total": total_kwh if known else None,
        "kwh_per_day": (total_kwh / len(known)) if known else None,
        "cost_total": (total_kwh * cost) if (known and cost) else None,
        # Over the SAME days the energy figure covers, so kwh/hrs is a real
        # mean draw and the two tiles can be read against each other.
        "hours_per_day": (sum(hrs_known) / len(hrs_known)) if hrs_known else
                         ((sum(e["hours"] for e in out) / len(out)) if out else None),
        # Over the whole window. Only for the case where there is no energy
        # figure at all and runtime is the only thing that can be said.
        "hours_per_day_window": (sum(e["hours"] for e in out) / len(out)) if out else None,
        "ever_reported_watts": bool(watts),
    }
