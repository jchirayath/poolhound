"""The Home tab: the masthead's freshness line, the reading tiles, the trend
and weather charts, the day strip, what to do next, the lab cross-check, the
coefficient fit and the data tables.

Built only for the authenticated page. HOME IS NOT IN THE PUBLIC FILE, so the
pieces of it that are expensive or household-specific are not even computed for
the public build: each function here that takes `public` returns its empty
value for it, and checks/review_perf holds that a public render calls none of
Home's strip, charts, power or tables.

EVERY LOADER AND CHART IS REACHED THROUGH `render`, never imported from where it
now lives. render.py re-exports what was split out of it, and the tests swap
`render.NAME` to count or break a call -- a name imported here directly would be
a second binding that the swap never reaches. So this module says `R.rows`,
`R.line_chart`, `R.data_table`, and reads `R.CFG`/`R.POOL`/`R.DATA` at call time,
because render.reload() rebinds them on every build.
"""
import datetime as dt
import html
import json
import os
import sys
from types import SimpleNamespace

from . import config
from . import render as R


def fills(src, sh, public):
    """Every Home placeholder in the template, and what the other tabs reuse.

    Returns (fills, found): `fills` maps each @@name@@ Home owns -- including
    the masthead's freshness line and verdict, which are gated with it -- to
    its markup; `found` is next_actions()'s namespace, whose upkeep and stock
    the Chemicals tab draws too.

    IN THE ORDER THE PAGE HAS ALWAYS DRAWN THEM. Chart ids count up across one
    page (charts.name_svg), so drawing these in another order renumbers every
    chart's title and description ids -- harmless, but a page that is no longer
    byte for byte what the same data drew before.
    """
    from . import equipment as _equipment, anomaly as _anomaly
    samples, readings, lab, leslies, manual, chems = (
        src.samples, src.readings, src.lab, src.leslies, src.manual, src.chems)
    LAB, DAILY, TG, latest, days, WX = (
        sh.LAB, sh.DAILY, sh.TG, sh.latest, sh.days, sh.WX)
    CFG = R.CFG

    labcharts = lab_charts(sh.HIST, TG)
    fc_state, _ = R.verdict((DAILY.get("free_cl") or {}).get("value"), TG["free_cl"])
    ph_state, _ = R.verdict((DAILY.get("ph") or {}).get("value"), TG["ph"])
    overall, overall_word, overall_title = R.verdict_pill(latest)
    age = freshness(samples, latest)
    tiles_ = tiles(LAB, DAILY, TG, sh.SAT)
    fc_chart, ph_chart, temp_chart = trend_charts(readings, leslies, manual, TG, public)
    rain_chart, air_chart = weather_charts(WX, public)
    calcium_html = calcium(sh.HIST, WX, chems, public)
    volume_html = volume_from_doses(sh.HIST, WX, src, public)
    rows = day_rows(days, samples, TG, WX)
    found = next_actions(src, sh, public)
    acts_block, badge = actions_block(found.ACTS)
    out = dict(
        # THE MASTHEAD SAID HOW THE POOL WAS DOING, ON THE PAGE THAT NO LONGER
        # DOES. Moving Home behind the sign-in was a decision about whose
        # readings these are -- and then the header above it went on telling
        # every anonymous visitor "NEEDS ATTENTION" and "last reading 8 days
        # ago", which is the headline of the dashboard that had just been taken
        # away, printed in larger type. Half a privacy change is a privacy
        # change that reads as one.
        #
        # Emitted as whole elements rather than as blanked-out contents, so the
        # public masthead has no empty pill sitting in it waiting to be noticed.
        # AND IT HAS TO READ AS A SENTENCE IN BOTH STATES. "last reading " was
        # a fixed prefix with the age appended, so an install with nothing in
        # it yet said "last reading no reading yet" — the empty case written as
        # if it were the ordinary one with a hole in it. An install with no
        # readings is the first thing a new deployment sees.
        # NO "last reading " PREFIX ANY MORE. The age now names its own source
        # — "panel 2 minutes ago · pod 19 hours ago" — so the prefix would read
        # "last reading panel 2 minutes ago", and the prefix was the half of
        # the sentence doing the misleading: one source, unqualified, standing
        # for the whole product. The empty case still has to read as a
        # sentence, which is why it is a whole alternative rather than this one
        # with a hole in it: an install with nothing in it yet once said "last
        # reading no reading yet".
        freshness=("" if public else
                   f'<span class="age">'
                   f'{html.escape(age) if age else "no readings yet"}'
                   f'</span>'),
        verdict=("" if public else
                 f'<span class="grade {html.escape(overall)}" '
                 f'title="{html.escape(overall_title)}">'
                 f'{html.escape(overall_word)}</span>'),
        cmp_html=lab_comparison(sh.DISAGREE, sh.pair),
        model=model_readiness(readings, days),
        fit=coefficient_fit(src, WX, public),
        tables=data_tables(src, public),
        alert_html=pod_alerts(latest),
        anomalies=_anomaly.section(found.ANOM, CFG, has_samples=bool(samples)),
        equipment=_equipment.section(found.EQUIP, R.name_svg),
        tiles="".join(tiles_),
        setup="" if public else R.setup_card(R.setup_missing(
            config.volume(CFG), bool(readings or lab or leslies or manual),
            bool(WX) or R._wx_configured(), bool(samples))),
        fc_chart=fc_chart, ph_chart=ph_chart, temp_chart=temp_chart,
        rain_chart=rain_chart, air_chart=air_chart,
        calcium=calcium_html,
        volume_fit=volume_html,
        fc_state=fc_state, ph_state=ph_state,
        rows=rows,
        power="" if public else R.power_block(
            R.energy(days, samples, rated=config.pump_watts(CFG),
                     cost=config.kwh_cost(CFG)),
            config.pump_watts(CFG), config.kwh_cost(CFG),
            traj=found.TRAJ,
            # The midpoint of this pool's own band, which knows about the salt
            # cell and the cyanuric acid, rather than a generic 3 ppm.
            fc_target=(TG.get("free_cl") or [None, None, None])[1]),
        nowstrip="" if public else R.now_strip(samples),
        trend_range=R.range_bar(),
        actions=acts_block, badge=badge,
        labcharts=labcharts or '<p class="empty">No lab results yet.</p>',
    )
    return out, found


def lab_charts(HIST, TG):
    """One small chart per lab measure that has a history, as one string."""
    return "".join(
        R.lab_chart(m, HIST[m], TG.get(m), "{:.2f}" if m in ("copper", "iron", "saturation_index") else "{:.0f}")
        for m in ("ta", "ch", "cya", "salt", "phosphates", "copper", "iron",
                  "saturation_index")
        if HIST.get(m))


def freshness(samples, latest):
    """The masthead's "panel 2 minutes ago · pod 19 hours ago", or "".

    "LAST READING" HAD ONE NUMBER AND TWO SOURCES BEHIND IT, AND IT NAMED
    NEITHER.

    This read the newest WaterGuru POD measurement and printed it, unqualified,
    at the top of every authenticated page. The pod is pulled once a day, so a
    perfectly healthy pool says "last reading 19 h ago" — while the Pi's agent
    had delivered a panel sample two minutes earlier.

    MEASURED: the live page said 19 hours against a newest sample of 07:58:23,
    rendered 07:58:26. The owner read it as the agent having stopped, which is
    the only sensible reading of an unqualified nineteen hours on a product
    whose own empty state promises a sample "every fifteen minutes".

    So the line names both, because there are two streams and one figure
    cannot answer for them: the panel every fifteen minutes, the chemistry
    once a day. Printing the fresher of the two would be worse than the bug —
    it would hide a dead agent behind a lab result.

    ago() rather than this function's own arithmetic. It had a second spelling
    of "how old is this" (`f"{hrs:.0f} h ago"`) sitting four lines from the
    loader that owns it, and the two disagreed in wording on every page:
    "19 h ago" in the masthead against "19 hours ago" in the tile below it.
    """
    panel_age = R.ago(R.newest(samples, "ts").get("ts")) if samples else ""
    pod_age = R.ago(latest.get("measured")) if latest.get("measured") else ""
    return " · ".join(p for p in (f"panel {panel_age}" if panel_age else "",
                                  f"pod {pod_age}" if pod_age else "") if p)


def _free_chlorine_note(LAB, DAILY, TG):
    """The free-chlorine tile's note, naming WaterGuru's range where it differs.

    WaterGuru publishes its own acceptable range for free chlorine, and it is
    wider than the one derived here. Where the reading falls between the two,
    the page was saying "high" while the vendor had stopped alerting — which
    reads as the page being broken rather than as two defensible opinions. So
    the vendor's range is put on the tile whenever they disagree.
    """
    cya = LAB.get("cya", {}).get("value")
    fc_note = f"target scales with CYA {cya:.0f}" if cya else "no CYA on file"
    wg_t = R.rows("wg_targets.csv")
    fc_now = (DAILY.get("free_cl") or {}).get("value")
    if wg_t and fc_now is not None:
        try:
            raw = sorted(os.listdir(os.path.join(R.DATA, "raw")))
            wgf = [f for f in raw if f.startswith("wg-")]
            if wgf:
                d = json.load(open(os.path.join(R.DATA, "raw", wgf[-1])))
                for m in d["waterBodies"][0]["measurements"]:
                    if m.get("type") == "FREE_CL":
                        fr = m["cfg"]["floatRanges"]
                        lo, hi = fr["GREEN_MIN"], fr["GREEN_MAX"]
                        if fc_now > TG["free_cl"][2] and fc_now <= hi:
                            fc_note = (f"above the {TG['free_cl'][2]:.1f} this pool needs, "
                                       f"still inside WaterGuru's {lo:g}–{hi:g}")
                        break
        except Exception:
            pass
    return fc_note


def tiles(LAB, DAILY, TG, SAT):
    """The reading row: six measures, and the saturation index when computed.

    SAT is None for the public build. Home is cut out of that page whole, but
    "it is in a panel that gets removed" is the hidden-not-absent argument this
    project refuses everywhere else: the computed index is a fact about this
    household's water, so it never enters that assembly.
    """
    fc_note = _free_chlorine_note(LAB, DAILY, TG)
    out = [
        # No src= override: tile() derives the source and its age from the
        # reconciled entry, so a reading that came from a test kit says so
        # instead of being labelled as the pod's.
        R.tile("Free chlorine", DAILY.get("free_cl"), " ppm", TG["free_cl"], fc_note,
               help="free chlorine", measure="free_cl"),
        R.tile("pH", DAILY.get("ph"), "", TG["ph"],
               "acid lowers, cell and aeration raise", "{:.2f}"),
        R.tile("Salt", LAB.get("salt"), " ppm", TG["salt"], "the cell's raw material", "{:.0f}",
               measure="salt"),
        R.tile("Alkalinity", LAB.get("ta"), " ppm", TG["ta"], "buffers pH swing", "{:.0f}",
               help="alkalinity", measure="ta"),
        R.tile("Cyanuric acid", LAB.get("cya"), " ppm", TG["cya"],
               "UV shield for chlorine — it sets the chlorine target", "{:.0f}",
               help="cya"),
        R.tile("Calcium", LAB.get("ch"), " ppm", TG["ch"], "scale and plaster", "{:.0f}",
               measure="ch"),
    ]
    if SAT is not None:
        out.append(R.saturation_tile(SAT))
    return out


def trend_charts(readings, leslies, manual, TG, public):
    """Free chlorine, pH and water temperature over time: (fc, ph, temp).

    EVERY SOURCE THAT REPORTS THIS MEASURE, not just the two that used to fit.
    The pod is the line; Leslie's and anything typed by hand are marks on the
    same axis, never joined to it. by-hand readings were accepted, validated,
    stored and audited, and drawn nowhere near these two.
    """
    def _trend(measure, band, fmt_, unit_, title_):
        def build(since):
            def take(rowset):
                return [(r.get("measured"), R.num(r.get(measure))) for r in rowset
                        if not since or (R.when(r.get("measured"))
                                         and R.when(r.get("measured")) >= since)]
            pod = take(readings)
            ex = [(take(leslies), "Leslie's", "s-les"),
                  (take(manual), "By hand", "s-man")]
            if not any(v is not None for _, v in pod) and \
               not any(v is not None for ser, _, _ in ex for _, v in ser):
                return None          # nothing in this window; do not offer it
            return R.line_chart(pod, band, fmt_, unit_, title=title_, extra=ex)
        return R.ranged_chart(build)

    fc_chart = "" if public else _trend("free_cl", TG["free_cl"], "{:.1f}", " ppm",
                                       "Free chlorine over time")
    ph_chart = "" if public else _trend("ph", TG["ph"], "{:.2f}", "", "pH over time")
    # WATER TEMPERATURE HAS NO TARGET, so no band: line_chart() draws none
    # rather than an invented comfort range. The pod's own reading, the one
    # it takes with every chlorine and pH test.
    temp_chart = "" if public else _trend("water_temp", None, "{:.0f}", "°F",
                                         "Water temperature over time")
    return fc_chart, ph_chart, temp_chart


def weather_charts(WX, public):
    """Rain and the daily high air temperature: (rain, air).

    From weather.csv, through the one loader the fit reads, so a chart and a
    coefficient cannot disagree about a day. Two frames, never one: inches and
    degrees share nothing but the dates.
    """
    def _wx_days(since):
        out = []
        for k, day in WX.items():
            try:
                d = dt.date.fromisoformat(k)
            except ValueError:
                continue
            if since is None or d >= since.date():
                out.append((d, day))
        return sorted(out, key=lambda p: p[0])

    def _rain(since):
        ds = _wx_days(since)
        return R.rain_chart([(d, day.get("precip_in")) for d, day in ds]) if ds else None

    def _air(since):
        ds = [(dt.datetime.combine(d, dt.time(15)).isoformat(), day.get("air_max_f"))
              for d, day in _wx_days(since) if day.get("air_max_f") is not None]
        return (R.line_chart(ds, None, "{:.0f}", "°F", title="Air temperature, daily high",
                             source="s-air") if ds else None)

    rain_chart_html = "" if public or not WX else R.ranged_chart(_rain)
    air_chart_html = "" if public or not WX else R.ranged_chart(_air)
    return rain_chart_html, air_chart_html


def calcium(HIST, WX, chems, public):
    """Does rain take calcium out: the owner's question, answered with a grade.

    See calcium.py for the model and for why only same-lab pairs count.
    chemicals.effects() is handed in so the dose arithmetic stays in the one
    module that owns it.
    """
    calcium_html = ""
    if not public:
        from . import calcium as _ca
        _drains, _depth = drains_and_depth()
        CA_ROWS = _ca.intervals(HIST.get("ch", []), WX, chems, config.volume(R.CFG),
                                dose_effects, R.when, drains=_drains, depth_ft=_depth)
        CA_FIT = _ca.fit(CA_ROWS)
        CA_HEAT = _ca.heat_link(CA_ROWS)
        calcium_html = R.calcium_section(CA_ROWS, CA_FIT, CA_HEAT, bool(WX),
                                         _ca.drain_note(CA_ROWS, _depth))
    return calcium_html


def dose_effects(chem, amount, unit, pct, gallons):
    """chemicals.effects() for a logged row, whose strength may be blank.

    The shape calcium.py and volume_fit.py take, so the dose arithmetic stays
    in chemicals.py and the blank-strength rule is written once.
    """
    from . import chemicals as CH
    spec = CH.CHEMICALS.get(chem)
    if spec is None:
        return None
    return CH.effects(chem, amount, unit,
                      float(pct) if pct not in (None, "") else spec["default_pct"],
                      gallons)


def drains_and_depth():
    """([(datetime, inches)], average depth in feet or None).

    Drains from the maintenance log, and the depth that makes inches a share
    of the water: the traced shape's average, the one figure the Volume tab
    already shows, then the Settings figure. No trace, no depth, and the
    sections that need one say so.
    """
    from . import equipment as _eqm, pool_shape as _ps
    drains = _eqm.drains(R.rows(_eqm.FILE), R.when)
    depth = None
    try:
        shape = _ps.load()
        if shape and shape.get("points"):
            v, _ = _ps.compute(shape)
            depth = (v or {}).get("average_depth_ft")
    except Exception:                                    # noqa: BLE001
        depth = None             # a shape that will not compute is no depth
    if not depth:
        try:
            depth = float(R.POOL.get("average_depth_ft") or 0) or None
        except (TypeError, ValueError):
            depth = None
    return drains, depth


# The panel's salt as one figure a day (its median), and only from a day the
# panel was heard for at least three hours of fifteen-minute samples.
PANEL_SALT_MIN_SAMPLES = 12


def volume_from_doses(HIST, WX, src, public):
    """How much water the logged doses say is in the pool. See volume_fit.py."""
    if public:
        return ""
    from . import volume_fit as _vf, equipment as _eqm
    series = {m: [dict(p, dated=len(str(p.get("d") or "")) == 10)
                  for p in HIST.get(m, [])] for m in _vf.FIT_MEASURES}
    for day, d in sorted(_eqm._per_day(src.samples, R.when, R.num).items()):
        if d.get("salt") is not None and d["n"] >= PANEL_SALT_MIN_SAMPLES:
            series["salt"].append({"d": day, "v": d["salt"], "src": "Panel",
                                   "dated": True})
    gallons = config.volume(R.CFG)
    drains, depth = drains_and_depth()
    rows = _vf.intervals(series, WX, src.chems, gallons, dose_effects, R.when,
                         drains=drains, depth_ft=depth)
    f = _vf.fit(rows, gallons, bool(WX))
    pod = [(R.when(r.get("measured")), R.num(r.get("free_cl"))) for r in src.readings]
    bounds = _vf.chlorine_bounds(pod, src.chems, gallons, dose_effects, R.when) \
        if gallons else []
    return R.volume_fit_section(rows, f, bounds, gallons, bool(WX))


DAY_WINDOW = 30


def day_rows(days, samples, TG, WX):
    """"What the pool did": one row per day, newest first, as one string.

    Bounded at DAY_WINDOW, and it SAYS SO. This is the same silent truncation
    data_table() exists to prevent — 92 days on file and 30 drawn, with
    nothing on the page admitting the other 62 were there. A reader cannot ask
    for what they cannot see is missing, and the rule was written for the
    tables and never applied to the strip beside them.
    """
    shown_days, total_days = days[:DAY_WINDOW], len(days)

    # WHICH DAYS THE DRILL-DOWN CAN ACTUALLY REACH.
    #
    # Every day row used to be a button labelled "Show the samples for 7
    # September", and clicking it filtered the samples table to that date. But
    # the samples table renders the newest MAX_RENDER rows, which at one sample
    # per fifteen minutes is about four days — so twenty-five of the thirty days
    # offered filtered the table to nothing and landed the reader on "Nothing
    # matches that filter". A control advertised on thirty days worked on five.
    #
    # Raising the cap to cover the window would mean 2,880 sample rows in the
    # page, which is the page-weight problem the cap exists for. So the promise
    # is made to match the reach instead: the days the table holds are buttons,
    # the rest are rows, and the strip says where the line falls. A row that
    # cannot deliver is not a button.
    #
    # Same slice data_table() will render: reversed(samples) capped, which is
    # the last MAX_RENDER rows of the file.
    drillable = {(s.get("ts") or "")[:10] for s in list(reversed(samples))[:R.MAX_RENDER]}
    drillable.discard("")

    rowhtml = []
    for d in shown_days:
        date = dt.date.fromisoformat(d["date"])
        r = d["reading"] or {}
        chips = []
        for key, lbl, f, band in (("free_cl", "FC", "{:.1f}", TG["free_cl"]),
                                  ("ph", "pH", "{:.2f}", TG["ph"])):
            v = R.num(r.get(key))
            st, _ = R.verdict(v, band)
            chips.append(f'<span class="chip c-{st}"><b>{lbl}</b>{f.format(v) if v is not None else "—"}</span>'
                         if v is not None else f'<span class="chip c-none"><b>{lbl}</b>—</span>')
        h = d["hours"]
        can_drill = d["date"] in drillable
        drill_attrs = (f' role="button" aria-label="Show the samples for {date:%-d %B}"'
                       if can_drill else
                       f' aria-label="{date:%-d %B} — its samples are older than '
                       f'the rows in the table below"')
        rowhtml.append(f'''<div class="drow{"" if can_drill else " drow-far"}" data-date="{d["date"]}"{drill_attrs}>
      <div class="dwhen"><span class="dd">{date.strftime("%a")}</span><span class="dm">{date.strftime("%-d %b")}</span></div>
      <div class="dstrip">{R.strip(d)}</div>
      <div class="dmeta">
        <span class="run" title="pump runtime"><i style="background:{R.C_PUMP}"></i>{h["pump"]:.1f}h</span>
        <span class="run" title="spa runtime"><i style="background:{R.C_SPA}"></i>{h["spa"]:.1f}h</span>
        <span class="run" title="sheer descent runtime"><i style="background:{R.C_SHEER}"></i>{h["sheer"]:.1f}h</span>
        <!-- No colour swatch. The series palette is validated as a SET -- three
             colours, checked for contrast on both surfaces and for separation
             under three kinds of colour vision deficiency -- and adding a
             fourth in passing would invalidate that check. Heater hours are
             text, which is also the non-colour channel the other three lanes
             are required to carry anyway. -->
        <span class="run" title="pool heater runtime">heater {h["heat"]:.1f}h</span>
        <!-- by_day() has computed a daily mean water temperature and a daily
             mean salt reading for every day in the history since it was
             written, and NOTHING displayed either. Meanwhile the Salt tile
             showed a lab figure from a different instrument while the cell had
             been measuring salt continuously the whole time. A computed value
             with no reader is how the next person concludes the feature
             exists. -->
        <span class="swg">{" · ".join(x for x in (
            f'cell {d["swg"]:.0f}%' if d["swg"] is not None else "",
            f'water {d["temp"]:.0f}°' if d["temp"] is not None else "",
            f'spa {d["spa_temp"]:.0f}°' if d["spa_temp"] is not None else "",
            f'salt {d["salt"]:.0f}' if d["salt"] is not None else "") if x)}</span>
        <!-- The day's weather, beside what the equipment did that day: the
             causes the fit cannot see from inside the pool. Text only, and
             absent rather than "—" on a day with none, so an install without
             [weather] reads exactly as it did. -->
        {(f'<span class="wx" title="weather that day, Open-Meteo">'
          f'{html.escape(R.weather_line(WX.get(d["date"])))}</span>')
         if R.weather_line(WX.get(d["date"])) else ""}
      </div>
      <div class="dchips">{"".join(chips)}</div>
    </div>''')
    if not rowhtml:
        rowhtml = ['<p class="empty">No equipment samples yet — the sampler writes one every 15 minutes.</p>']
    else:
        say = []
        if total_days > len(shown_days):
            first = dt.date.fromisoformat(days[len(shown_days) - 1]["date"])
            oldest = dt.date.fromisoformat(days[-1]["date"])
            # "and in the tables below" was the second half of this sentence and
            # it was not true: the samples table holds the newest few hundred
            # rows, which is four days, not thirty. The CSV is where the rest is.
            say.append(
                f'Showing the most recent {len(shown_days)} of {total_days} days, '
                f'back to {first:%-d %b}. {total_days - len(shown_days)} earlier '
                f'days — to {oldest:%-d %b} — are on file, in samples.csv.')
        n_drill = sum(1 for d in shown_days if d["date"] in drillable)
        if n_drill and n_drill < len(shown_days):
            edge = dt.date.fromisoformat(
                min(d["date"] for d in shown_days if d["date"] in drillable))
            say.append(
                f'The {n_drill} day{"" if n_drill == 1 else "s"} back to '
                f'{edge:%-d %b} can be opened in the samples table below — that '
                f'is as far back as the {R.MAX_RENDER:,} rendered rows reach. '
                f'Earlier rows are in the CSV rather than in this page, so those '
                f'days are shown here but do not open.')
        # CREDITED WHERE IT IS SHOWN. Open-Meteo's data is CC BY 4.0, which
        # asks for attribution beside the use, and the reader is owed the two
        # facts that qualify every figure: it is for a rounded location, not
        # this garden, and "provisional" is a model's figure the archive has
        # not yet replaced.
        if any(d["date"] in WX for d in shown_days):
            from . import weather as _wx
            say.append(
                f'Weather is Open-Meteo’s (CC BY 4.0) for the pool’s '
                f'location rounded to {_wx.ROUND_DEG:g}°: sun is the '
                f'day’s solar energy, air is the high and low. '
                f'“Provisional” marks a forecast model’s figure '
                f'that the archive has not yet replaced.')
        if say:
            rowhtml.append(f'<p class="dt-note">{" ".join(say)}</p>')
    return "".join(rowhtml)


def next_actions(src, sh, public):
    """What to do next, ranked, and the private findings it is ranked from.

    Returns a namespace: ACTS (the ordered list), and TRAJ, EQUIP, ANOM,
    UPKEEP and STOCK, which other parts of the page draw too. Every private
    finding is None for the public build, so the list that build carries is
    the one it always had.
    """
    samples, readings, lab, leslies, manual, chems = (
        src.samples, src.readings, src.lab, src.leslies, src.manual, src.chems)
    LAB, DAILY, TG, latest, days, SAT, WX = (
        sh.LAB, sh.DAILY, sh.TG, sh.latest, sh.days, sh.SAT, sh.WX)
    CFG, POOL = R.CFG, R.POOL
    when, num = R.when, R.num

    HEALTH = R.collector_health(samples, readings, leslies, src.weather_rows)
    TRAJ = R.trajectory(readings, samples, "free_cl")
    ACTS = R.actions(LAB, latest, TG, chems, HEALTH,
                     config.volume(CFG),
                     float(POOL.get("acid_pct", 31.45)), traj=TRAJ, DAILY=DAILY,
                     public=public, sat=SAT)
    # Equipment health: the filter, the cell, the heater. Private -- it is this
    # household's equipment, and its one control writes. All of it lives in
    # equipment.py; these lines only hand it what the loaders already read.
    from . import equipment as _equipment, audit as _audit, fit as _cellfit
    EQUIP = None if public else _equipment.assess(
        samples, readings, chems, R.rows(_equipment.FILE), _audit.load(CFG),
        dt.datetime.now(), when, num,
        # fit.py's k_prod, window by window: the same estimator as "What
        # moves this pool", so the cell's yield and that table's "chlorine
        # the salt cell makes" cannot disagree about one coefficient.
        fit=lambda r, s: _cellfit.cell_rate(
            r, s, chems,
            [(lab, "WaterGuru lab"), (leslies, "Leslie's"), (manual, "By hand")],
            WX, config.volume(CFG)),
        salt_low=(TG.get("salt") or (None,))[0], cfg=CFG, weather=WX)
    ACTS += _equipment.actions(EQUIP)
    # The WaterGuru cassette, forecast from its own count (cassette.py), and
    # the vendor's dosing advice beside this page's (advice.py). Private: the
    # household's device and the household's water. The pod's own "replace
    # cassette" alert is folded INTO the forecast's item, so the page says one
    # thing about the cassette rather than two; the public build keeps the
    # alert-only item it always had.
    from . import advice as _advice, cassette as _cassette
    POD_FC = None if public else _cassette.forecast(
        R.rows("pod.csv"), dt.datetime.now(), when, num)
    if POD_FC:
        _said = "; ".join(a["consumable"] for a in ACTS if a.get("consumable"))
        ACTS = [a for a in ACTS if not a.get("consumable")] + \
            _cassette.actions(POD_FC, _said)
    if not public:
        _now_t = {k: (DAILY.get(k) or LAB.get(k) or {}).get("measured")
                  for k in set(_advice.MEASURE.values())}
        ACTS += _advice.unmatched(_advice.attach(
            ACTS, _advice.current(R.rows("wg_advice.csv"), _now_t, when)))
    # Anomalies: what is wrong THIS hour -- a heater with no water through it,
    # a spa too hot, a freezing night with the pump stopped. Private, like
    # equipment health. watch.anomaly_inputs() is what bin/watch hands the
    # same detector, so the alert and this list cannot disagree; long_runs is
    # equipment's answer, handed through rather than computed twice.
    from . import anomaly as _anomaly, watch as _watch
    ANOM = None if public else _anomaly.detect(
        samples, dt.datetime.now(), when, num, cfg=CFG,
        long=(EQUIP or {}).get("long"),
        **_watch.anomaly_inputs(CFG, samples))
    _an_acts = _anomaly.actions(ANOM)
    # An open serious anomaly goes FIRST: a heater firing with no water
    # through it outranks any dose, and outranks a volume nobody has set.
    ACTS = ([a for a in _an_acts if a["pri"] == "fix"] + ACTS
            + [a for a in _an_acts if a["pri"] != "fix"])
    # What keeping it balanced takes, by the week and the year. Private: it is
    # this household's consumption, read off this household's record.
    from . import upkeep as _upkeep
    UPKEEP = None if public else _upkeep.estimate(
        days, samples, chems, readings, config.volume(CFG), R.current_ta(),
        float(POOL.get("acid_pct", 31.45)), (TG.get("cya") or (None,) * 3)[1],
        dt.datetime.now(), when, num, prices=R.household_prices())
    # What is on the shelf, and how long it lasts at that rate. Private for the
    # reason the upkeep is: it is this household's cupboard.
    STOCK = None if public else R.stock_now(UPKEEP)
    ACTS += R.stock_actions(STOCK)
    return SimpleNamespace(ACTS=ACTS, TRAJ=TRAJ, EQUIP=EQUIP, ANOM=ANOM,
                           UPKEEP=UPKEEP, STOCK=STOCK)


PRI = {"do": ("Do this", "act-do"), "fix": ("Fix", "act-fix"),
       "watch": ("Keep an eye on", "act-watch")}


def actions_block(ACTS):
    """The ranked list as markup, and the tab's badge: (block, badge).

    The badge counts only what is actionable now. Counting "keep an eye on"
    items too would make the number permanent, and a badge that is always lit
    is a badge nobody reads.
    """
    n_now = len([a for a in ACTS if a["pri"] in ("do", "fix")])
    badge = (f'<span class="badge" aria-label="{n_now} things to do">{n_now}</span>'
             if n_now else "")
    if ACTS:
        # A RANKED LIST OF POURS IS A QUEUE, NOT A TO-DO LIST.
        #
        # The page states its own governing rule twice — one change at a time,
        # give it a week — and then offered two "Do this" cards, each with a
        # dose, with nothing between them saying which comes first or that the
        # second should wait. A reader who is not the author does both on
        # Saturday, and by this page's own argument neither can then be
        # credited with whatever happens. The chemistry tab has the right answer
        # ("Calcium first, then pH") and Home did not carry it.
        #
        # The ordering is already by consequence, so the first item that pours
        # something IS the one to do; every later pour is labelled as next and
        # says what it is waiting on. Items with no dose — a stale collector, a
        # cassette to order, a volume nobody has set — are not water changes and
        # are not queued behind one.
        poured = 0
        rows_ = []
        for a in ACTS:
            tag, cls = PRI[a["pri"]]
            queued = ""
            if a["dose"]:
                poured += 1
                if poured > 1:
                    tag = "Then, once that has settled"
                    queued = ('<p class="a-n">Wait for the change above to finish '
                              'before adding this. Two adjustments in flight at once '
                              'cannot be told apart afterwards, and the usual result '
                              'is overshooting in the other direction.</p>')
            rows_.append(
                f'<li class="{cls}">'
                f'<div class="a-h"><span class="a-tag">{html.escape(tag)}</span>'
                f'<h3>{html.escape(a["title"])}</h3></div>'
                f'<p class="a-d">{a["detail"]}</p>'
                + (f'<p class="a-dose"><b>{html.escape(a["dose"])}</b></p>' if a["dose"] else "")
                # The vendor's second opinion (advice.py), already escaped there.
                + (f'<p class="a-n">{a["vendor"]}</p>' if a.get("vendor") else "")
                + queued
                + (f'<p class="a-n">{html.escape(a["note"])}</p>' if a["note"] else "")
                # Where the number came from and how old it is. Prose that states
                # a figure goes stale; a prescription that states one without
                # saying when it was measured goes stale silently.
                + (f'<p class="a-src">from {html.escape(a["src"])}</p>'
                   if a.get("src") else "")
                + R.action_link(a)
                + '</li>')
        acts_block = f'<ol class="actions">{"".join(rows_)}</ol>'
    else:
        acts_block = ('<div class="card"><p class="empty">Nothing needs doing. Every '
                      'measure is inside its range and every source has reported '
                      'recently.</p></div>')
    return acts_block, badge


def lab_comparison(DISAGREE, pair):
    """Where the two instruments disagree, as a card.

    Ordered by relative gap, because the ordering IS the finding: it says which
    measures actually moved between the two samples and which held steady.
    """
    if DISAGREE:
        cmp_rows = "".join(
            f'<tr><td>{html.escape(R.MEASURE_NAMES.get(d["m"], d["m"]))}</td>'
            f'<td class="n">{d["a"]:g}</td>'
            f'<td class="n">{d["b"]:g}</td>'
            f'<td class="n gap-{"wide" if d["material"] else "ok"}">'
            f'{d["diff"]:+g}<span class="rel">{d["rel"]*100:.0f}%</span></td>'
            f'<td>{"moved, or the labs read differently" if d["material"] else ("too small to read into" if d["rel"] > 0.2 else "steady")}</td>'
            f'</tr>' for d in DISAGREE)
        material = [d for d in DISAGREE if d["material"]]
        gap_days = ""
        d0, d1 = R.when(pair[0][0].get("measured")), R.when(pair[1][0].get("measured"))
        if d0 and d1: gap_days = f"{abs((d1 - d0).days)} days"
        if material:
            names = ", ".join(R.MEASURE_NAMES.get(d["m"], d["m"]).lower() for d in material)
            verdict_line = (f'Over the {gap_days} between them, <b>{html.escape(names)}</b> '
                            f'moved by more than that. Whether the pool changed or the labs '
                            f'differ is not decidable from this table — the chemical log is '
                            f'what settles it, since one dose of acid takes this pool\'s '
                            f'alkalinity down by about that much.')
        else:
            verdict_line = (f'Nothing moved materially in the {gap_days} between them, which '
                            f'is the strongest evidence available that both labs are '
                            f'measuring the same pool.')
        cmp_html = f'''<div class="card">
      <div class="scroll"><table>
        <thead><tr><th>Measure</th>
        <th>{html.escape(pair[0][1])}<br><span class="th2">{html.escape(pair[0][0].get("measured","")[:10])}</span></th>
        <th>{html.escape(pair[1][1])}<br><span class="th2">{html.escape(pair[1][0].get("measured","")[:10])}</span></th>
        <th>Change</th><th></th></tr></thead>
        <tbody>{cmp_rows}</tbody></table></div>
      <p class="sub" style="margin:14px 0 0">Neither column is averaged into the
      other — a mean would erase the only thing this table is for. A gap counts as
      real only when it is both proportionally large and big enough in absolute
      terms to change what you would do; copper at 0.1 against 0.2 is half the
      value and still the same conclusion. {verdict_line}</p>
    </div>'''
    else:
        cmp_html = ('<p class="empty">Only one lab source so far — nothing to '
                    'cross-check against yet.</p>')
    return cmp_html


def model_readiness(readings, days):
    """How much record the fit has to work with, in one sentence.

    WHAT A PAIRED DAY IS, COUNTED ONCE.

    Three things were wrong in one sentence. It counted CSV ROWS, and both
    labs return their whole history on every pull — nine rows for six
    readings, a 50% overstatement, with collect_wg.py carrying a comment
    saying exactly this. It counted READINGS while promising PAIRED DAYS, and
    printed the day count beside them, so the binding constraint was on screen
    and not in the arithmetic. And the countdown ran on the reading count, so
    the page and the Pool chemistry tab stated two different numbers for the
    same quantity.

    A paired day is a day that has BOTH a chemistry reading and equipment
    runtime, which is what fitting a coefficient actually needs. Distinct
    measurement timestamps, the same dedup key the collectors use.
    [:16] is the key chemistry.what_the_data_supports() and trajectory()
    already dedup on, so all three agree on how many readings there are.

    THE COUNTDOWN IS GONE BECAUSE THE FIT EXISTS. This sentence used to end
    "needs about 30 paired days; N more to go. Until then this page is a
    record, not a model" -- a promise about a fit nothing performed. The fit
    now says for itself, per coefficient, how many days it used and what
    would settle the rest, so a second, rounder threshold here would be a
    second answer to the same question.
    """
    n_read = len({(r.get("measured") or "")[:16] for r in readings if r.get("measured")})
    n_days = len(days)
    paired = [d for d in days if d["reading"] and sum(d["hours"].values()) > 0]
    n_pair = len(paired)
    return (f'<p class="sub" style="margin:0 0 12px"><b>{n_read}</b> chemistry '
            f'reading{"s" if n_read != 1 else ""} against <b>{n_days}</b> '
            f'day{"s" if n_days != 1 else ""} of equipment runtime, which pair up '
            f'on <b>{n_pair}</b> day{"s" if n_pair != 1 else ""}.</p>')


def coefficient_fit(src, WX, public):
    """What moves this pool: THEORY.md's coefficient table, fitted.

    Private for the reason the saturation index is: every figure is this
    household's water. Not even computed for the public build -- "it is in a
    panel that gets cut" is the hidden-not-absent argument, and
    HOUSEHOLD_FIT_MARK on the leak list is what says so if that ever stops
    being true.

    A FIT THAT RAISES DOES NOT TAKE THE PAGE WITH IT. It reads every file the
    household has and runs a regression over them, and a render that dies
    takes Pool control with it. The failure is printed where the fit would
    have been, by name, so it is not quiet either.
    """
    samples, readings, lab, leslies, manual, chems = (
        src.samples, src.readings, src.lab, src.leslies, src.manual, src.chems)
    FIT_HTML = ""
    if not public:
        from . import fit as _fit
        try:
            FIT = _fit.analyse(
                samples, readings, manual, chems,
                [(lab, "WaterGuru lab"), (leslies, "Leslie's"), (manual, "By hand")],
                WX, config.volume(R.CFG), float(R.POOL.get("acid_pct", 31.45)))
            FIT_HTML = _fit.block(FIT)
        except Exception as e:                       # noqa: BLE001
            print(f"  the coefficient fit failed: {type(e).__name__}: {e}",
                  file=sys.stderr)
            FIT_HTML = (f'<div class="card" data-fit="household"><p class="empty">'
                        f'The fit could not run on this record '
                        f'({html.escape(type(e).__name__)}). Everything else on '
                        f'this page is unaffected.</p></div>')
    return FIT_HTML


def data_tables(src, public):
    """The raw tables: the non-colour route to every number on Home.

    Only the authenticated build carries download links. The route is gated
    anyway, so a link in the public file would merely be a 401 the reader
    cannot act on — and the public build's rule is that private things are NOT
    IN THE FILE rather than hidden in it.
    """
    samples, readings, lab, leslies, manual = (
        src.samples, src.readings, src.lab, src.leslies, src.manual)

    def src_(name):
        return None if public else name

    return "" if public else (R.data_table("WaterGuru pod readings", readings,
                    ["measured", "free_cl", "ph", "water_temp", "skimmer_flow", "status", "alerts"],
                    source=src_("readings.csv"))
              + R.data_table("WaterGuru lab (mailed-in sample)", lab,
                      # result_at: a mailed result is placed on the day it was
                      # SAMPLED (corrections.py), and the day WaterGuru reported
                      # it is the stamp a correction to it is keyed on.
                      ["measured", "ta", "ch", "cya", "salt", "phosphates",
                       "copper", "iron", "saturation_index", "result_at"],
                      source=src_("lab.csv"))
              + R.data_table("Leslie's in-store tests", leslies,
                      ["measured", "score", "free_cl", "total_cl", "ph", "ta", "ch",
                       "cya", "iron", "copper", "phosphates", "salt", "issues"],
                      source=src_("leslies.csv"))
              # EVERY column the form accepts. Five of the eleven measures it
              # stores -- total_cl, phosphates, copper, iron, saturation_index --
              # were absent here, and the row-detail dialog reads its field names
              # off this header, so it inherited the same blind spot. Somebody
              # who typed a saturation index had no way to confirm it was kept
              # short of the export. data_table already scrolls wide tables.
              + R.data_table("Entered by hand", manual,
                      ["measured", "source", "ph", "free_cl", "total_cl", "ta",
                       "ch", "cya", "salt", "phosphates", "copper", "iron",
                       "saturation_index", "note", "by"], source=src_("manual.csv"),
                      # WHERE THEY WERE RECORDED IS ONLY SAYABLE WHERE THAT
                      # SCREEN EXISTS. This named the Settings tab
                      # unconditionally, and this table is in BOTH builds — so
                      # the public-prose assertion added a few commits ago
                      # refused the render outright the moment manual.csv held
                      # a single row. Recording one hand reading through the UI
                      # broke bin/render, and with it cron's six-hourly render.
                      # Latent only because this household has no manual.csv.
                      #
                      # The assertion was right and the prose was wrong, which
                      # is the direction to prefer — but a build that fails on
                      # ordinary data is still a defect, and this one was found
                      # by two review lanes hitting it while doing other work
                      # rather than by anything here.
                      note=("Test-kit and strip results"
                            + ("" if public else " recorded on the Settings tab")
                            + ". Reconciled with the pod and both labs the same "
                            "way they are with each other: most recent wins per "
                            "measure, never averaged. That now includes pH and "
                            "free chlorine, which used to reach the page only "
                            "from a WaterGuru pod."))
              # The five equipment columns that had no historical view anywhere:
              # not the day strip, not this table, and so not the row detail
              # either. The notifier mails about every heater edge and there was
              # nowhere in the product to look up when the heater ran.
              + R.data_table("AqualinkD controller samples", samples,
                      ["ts", "pump", "pump_rpm", "pump_watts", "swg_pct", "salt_ppm",
                       "pool_temp", "air_temp", "spa", "sheer",
                       "pool_light", "spa_light", "pool_heat", "spa_heat",
                       "solar_valve", "freeze", "pool_set", "spa_set", "freeze_set"],
                      source=src_("samples.csv"),
                      note="One row every fifteen minutes, so this is the table that "
                           "grows. Filtering and sorting act on the rows in the page, "
                           "which is the most recent window rather than the whole file "
                           "— a date older than that is in the CSV, not here. "
                           "Click any row to see it in full; click a day in "
                           "“What the pool did” to jump to that day, if "
                           "that day is one of the ones this window reaches."))


def pod_alerts(latest):
    """The pod's own alert text, quoted as WaterGuru wrote it, or ""."""
    alerts = latest.get("alerts") or ""
    return (f'<div class="alerts" style="margin:14px 0 0">'
            f'<b>WaterGuru, in its own words</b> {html.escape(alerts)}</div>'
            if alerts else "")
