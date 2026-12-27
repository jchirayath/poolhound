"""The page's SVG charts: line, rain and lab charts, the day strip, the tiles,
and the range bar that switches their window.

Colours come from style.SERIES; never a dual-axis chart.
"""
from . import style
import datetime as dt, html
from .values import MEASURE_NAMES, ago, num, when
from .bands import verdict


# --- series palette (validated; do not recolour without re-running the checker)
# From style.SERIES, which is the one place it is written down. These used to be
# re-typed here, so the CSS and the SVG charts this module draws could disagree
# and nothing would say so — the legend and the line are the same decision.
C_PUMP, C_SPA, C_SHEER = style.SERIES["pump"], style.SERIES["spa"], style.SERIES["sheer"]


# ----------------------------------------------------------------------- charts
_SVG_SEQ = [0]


def name_svg(title, desc):
    """The two elements that give one `svg role="img"` a name, and the tie to them.

    A CHART WAS ANNOUNCED AS ITS OWN AXIS TICKS. With no aria-labelledby the
    accessible name of an svg falls back to its text content, which for these
    charts is every tick, every point tooltip and every last-value label run
    together: measured in a browser, the free-chlorine trend computed a name
    beginning "target 2.90.84.17.3" and continuing through both labs' dated
    readings, and the thirty day strips all computed the SAME 468-character
    string of "Pump — 08:00Pump — 08:15…" with nothing in any of them naming
    its date. Of the twenty charts on the public page, the three named ones
    were the Help diagrams — which already do this correctly — so the pattern
    did not have to be invented, only applied.

    `<desc>` is the sentence a reader gets instead of the picture, so it states
    the SHAPE: how many readings, over what span, between what values. Derived
    from the series each chart was handed rather than written beside it, because
    a hand-written "rising steadily" is a claim that goes stale the next time
    cron renders.

    Returns (attrs, elements). The elements must be the svg's FIRST children:
    an `<svg><title>` that is not first is still announced by some browsers as a
    tooltip for whatever precedes it.
    """
    _SVG_SEQ[0] += 1
    n = _SVG_SEQ[0]
    t, d = f"cx{n}t", f"cx{n}d"
    return (f' aria-labelledby="{t} {d}"',
            f'<title id="{t}">{html.escape(title)}</title>'
            f'<desc id="{d}">{html.escape(desc)}</desc>')


def _span_words(pts):
    """How many readings and over what span, in words — with the honest singular.

    Said once here rather than in each of the three chart builders, so a strip
    and a trend cannot describe the same history two different ways.
    """
    if not pts:
        return "no readings"
    n = len(pts)
    a, b = pts[0][0], pts[-1][0]
    if n == 1 or a.date() == b.date():
        return f"one reading on {a.strftime('%-d %b')}" if n == 1 else \
               f"{n} readings on {a.strftime('%-d %b')}"
    return f"{n} readings from {a.strftime('%-d %b')} to {b.strftime('%-d %b')}"


# The mark each secondary source is drawn with, in order. SHAPE, NOT HUE — the
# reasoning is below where they are drawn, and it is why adding a third source
# here does not touch the palette. Each is a closed path centred on (0,0),
# scaled by r, so one loop draws any of them.
_REF_MARKS = {
    # Leslie's: the hollow diamond this chart has always used.
    "s-les": "M0,-{r} L{r},0 L0,{r} L-{r},0 Z",
    # By hand: a hollow square. Distinguishable from the diamond at 12px even
    # when the two sit on the same pixel, which they do whenever somebody
    # carries a sample in and tests it at home the same day.
    "s-man": "M-{a},-{a} L{a},-{a} L{a},{a} L-{a},{a} Z",
}


# The windows the trend charts offer, newest-first, and how far back each
# reaches. `None` is everything there is.
#
# NO "DAY". The pod reports once a day, so a one-day window is a chart with a
# single point on it and no line — a control that produces an empty frame
# teaches a reader the control is broken. The shortest window that draws a
# shape is a week.
CHART_RANGES = [("week", "Week", dt.timedelta(days=7)),
                ("month", "Month", dt.timedelta(days=31)),
                ("year", "Year", dt.timedelta(days=365)),
                ("all", "All", None)]


def range_bar(default="all", label="Time range"):
    """The control itself, once per section rather than once per chart.

    The two trend charts are, in line_chart()'s own words, "two charts, same x,
    stacked" — so they must share a window. A per-chart control let somebody
    put chlorine on a week and pH on a year, which silently breaks the one
    property that makes reading them together mean anything.
    """
    return (f'<div class="rangebar" role="group" aria-label="{html.escape(label)}">'
            + "".join(
                f'<button type="button" class="rbtn" data-range="{k}" '
                f'aria-pressed="{"true" if k == default else "false"}">'
                f'{html.escape(t)}</button>' for k, t, _ in CHART_RANGES)
            + "</div>")


def ranged_chart(build, default="all"):
    """The same chart at several spans. See range_bar() for the control.

    RENDERED ONCE PER SPAN, SERVER-SIDE, rather than redrawn in the browser.
    line_chart() computes its own scale, ticks, target band and accessible
    description from whatever points it is handed, so a narrower window is a
    filtered call and nothing else — every variant is as correct as the one
    that was there before, including its <desc>, which a client-side rescale
    would have had to reproduce and keep in step.

    The cost is a few kilobytes of duplicated SVG. The alternative was putting
    the series into the page as data and writing a drawing engine in the page
    script, which is a great deal of machinery to own for a control that picks
    between four numbers.

    `build(since)` renders the chart for one window; `since` is a datetime or
    None. Empty windows are dropped rather than offered, so the control never
    presents a span this pool has no readings in.
    """
    now = dt.datetime.now()
    out = []
    for key, text, delta in CHART_RANGES:
        svg = build(now - delta if delta else None)
        # A chart with nothing in it says "No readings collected yet", which is
        # true of a chart and false of a WINDOW: there are readings, just not
        # these. Detected here rather than left to each caller, because the
        # caller that forgets produces a page telling somebody their pool has
        # never been measured.
        if svg is not None and 'class="empty"' in svg:
            svg = None
        if svg is None:
            # EVERY WINDOW IS OFFERED, even an empty one, and it says which
            # window it is. Dropping the button instead would leave the two
            # stacked charts offering different spans, and "No readings
            # collected yet" — what the chart says when it has nothing — is
            # false here: there are readings, just not in the last week.
            svg = (f'<p class="empty">No readings in the last '
                   f'{html.escape(text.lower())}.</p>')
        out.append(f'<div class="rv" data-range="{key}"'
                   f'{"" if key == default else " hidden"}>{svg}</div>')
    return f'<div class="ranged" data-default="{default}">' + "".join(out) + "</div>"


def line_chart(series, band, fmt="{:.1f}", unit="", refs=None, ref_label="",
               title="Trend", extra=(), source="s-pod"):
    """One measure, one axis. Never two scales in one frame — a pH line and an
    FC line share nothing but a clock, and drawing them together invents
    crossings that mean nothing. Two charts, same x, stacked.

    `extra` is any number of further sources, each `(series, label, class)`.
    It used to be exactly one, named `refs`, which is why by-hand results —
    accepted by the entry form, validated, stored and audited — appeared on the
    lab-history charts and on no trend chart at all. Somebody with a test kit
    and no pod could enter a chlorine reading and watch it not be drawn.

    Every drawn element carries its source class, so the page can show and hide
    a source without redrawing anything.
    """
    sources = list(extra)
    if refs:
        sources.insert(0, (refs, ref_label or "second lab", "s-les"))
    W, H = 720, 168
    L, R, T, B = 44, 14, 14, 26
    pts  = [(when(m), v) for m, v in series if when(m) and v is not None]
    # Each secondary source, cleaned the same way and kept apart.
    secs = [(sorted((when(m), v) for m, v in (ser or [])
                    if when(m) and v is not None), lbl, cls)
            for ser, lbl, cls in sources]
    secs = [(p_, lbl, cls) for p_, lbl, cls in secs if p_]
    rpts = [pt for p_, _, _ in secs for pt in p_]
    # The raw measured string each point came from, so a dot can find its OWN
    # row in the tables below rather than opening a dialog that repeats the
    # tooltip and then tells the reader to go and look it up. Kept beside pts
    # rather than inside it: the tuples are unpacked as pairs in six places.
    keys = {when(m): str(m) for m, v in series if when(m) and v is not None}
    if not pts and not rpts:
        return '<p class="empty">No readings collected yet.</p>'
    pts.sort(); rpts.sort()

    # NO BAND IS A STATE, not a missing argument: water and air temperature
    # have no target, and a shaded "acceptable range" invented for them would
    # be a chart asserting an opinion nobody holds.
    ys = [v for _, v in pts] + [v for _, v in rpts] + \
        ([band[0], band[2]] if band else [])
    lo, hi = min(ys), max(ys)
    pad = (hi - lo) * 0.25 or max(abs(hi) * 0.05, 0.5)
    lo, hi = lo - pad, hi + pad

    # The x-range must span BOTH sources, or the photometer points — which are
    # usually older than the pod's — would be drawn outside the frame.
    alltimes = [d.timestamp() for d, _ in pts + rpts]
    t0, t1 = min(alltimes), max(alltimes)
    if t1 - t0 < 3600:
        t0, t1 = t0 - 43200, t1 + 43200

    def X(t): return L + (t.timestamp() - t0) / max(t1 - t0, 1) * (W - L - R)
    def Y(v): return T + (hi - v) / max(hi - lo, 1e-9) * (H - T - B)

    bandw = (f"a target band of {fmt.format(band[0])}{unit} to "
             f"{fmt.format(band[2])}{unit}" if band else "")
    desc = (f"Line chart. {_span_words(pts)}, "
            f"between {fmt.format(min(v for _, v in pts))}{unit} and "
            f"{fmt.format(max(v for _, v in pts))}{unit}"
            + (f", against {bandw}." if band else ". There is no target range.")
            if pts else
            f"Line chart with no readings from the main source"
            + (f"; the target is {bandw[2:]}." if band else "."))
    for p_, lbl, cls in secs:
        shape = "squares" if cls == "s-man" else "diamonds"
        desc += (f" {len(p_)} {lbl} result{'s' if len(p_) != 1 else ''} "
                 f"{'are' if len(p_) != 1 else 'is'} drawn as hollow {shape} on the "
                 f"same axis, never joined to the line.")
    if pts:
        desc += f" The latest is {fmt.format(pts[-1][1])}{unit} on {pts[-1][0].strftime('%-d %b')}."
    lab, names = name_svg(title, desc)
    o = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img"{lab}>', names]
    # Target band first, so data always draws on top of context.
    if band:
        o.append(f'<rect x="{L}" y="{Y(band[2]):.1f}" width="{W-L-R}" '
                 f'height="{max(Y(band[0])-Y(band[2]),1):.1f}" class="band"/>')
        o.append(f'<line x1="{L}" y1="{Y(band[1]):.1f}" x2="{W-R}" y2="{Y(band[1]):.1f}" class="aim"/>')
        o.append(f'<text x="{W-R-2}" y="{Y(band[1])-5:.1f}" class="aim-lbl" text-anchor="end">'
                 f'target {fmt.format(band[1])}</text>')

    for v in (lo + (hi - lo) * f for f in (0, 0.5, 1)):
        o.append(f'<text x="{L-8}" y="{Y(v)+4:.1f}" class="ytick" text-anchor="end">{fmt.format(v)}</text>')

    # Every other source, same measure, same axis. Distinguished by MARK SHAPE
    # rather than hue: hollow marks against the pod's filled circle. Colour is
    # already carrying equipment identity elsewhere on this page, and reusing
    # the spa orange here to mean "Leslie's" would make one hue mean two things.
    # That reasoning is why a THIRD source costs a shape and not a colour.
    for p_, lbl, cls in secs:
        tmpl = _REF_MARKS.get(cls, _REF_MARKS["s-les"])
        for t_, v in p_:
            x, y = X(t_), Y(v)
            d = tmpl.format(r=6, a=4.6)
            o.append(f'<path transform="translate({x:.1f},{y:.1f})" d="{d}" '
                     f'class="refmark {cls}">'
                     f'<title>{html.escape(lbl)} {html.escape(t_.strftime("%-d %b"))} '
                     f'— {html.escape(fmt.format(v))}{html.escape(unit)}</title></path>')

    if len(pts) > 1:
        d = " ".join(f'{"M" if i == 0 else "L"}{X(t):.1f},{Y(v):.1f}' for i, (t, v) in enumerate(pts))
        o.append(f'<path d="{d}" class="line {source}"/>')
    for t, v in pts:
        o.append(f'<circle cx="{X(t):.1f}" cy="{Y(v):.1f}" r="5" class="dot {source}" '
                 f'data-x="{X(t):.1f}" data-y="{Y(v):.1f}" '
                 f'data-key="{html.escape(keys.get(t, ""))}" '
                 f'data-label="{html.escape(t.strftime("%a %-d %b %H:%M"))}" '
                 f'data-value="{html.escape(fmt.format(v) + unit)}"><title>'
                 f'{html.escape(t.strftime("%a %-d %b %H:%M"))} — {html.escape(fmt.format(v))}{html.escape(unit)}'
                 f'</title></circle>')

    if not pts:
        o.append("</svg>"); return "".join(o)
    # The newest point is the one being acted on, so it gets the only label.
    lt, lv = pts[-1]
    anchor = "end" if X(lt) > W - 90 else "start"
    dx = -10 if anchor == "end" else 10
    o.append(f'<text x="{X(lt)+dx:.1f}" y="{Y(lv)-10:.1f}" class="lastlbl" '
             f'text-anchor="{anchor}">{fmt.format(lv)}{unit}</text>')
    span = sorted(pts + rpts)
    o.append(f'<text x="{L}" y="{H-6}" class="xtick">{span[0][0].strftime("%-d %b")}</text>')
    if len(span) > 1:
        o.append(f'<text x="{W-R}" y="{H-6}" class="xtick" text-anchor="end">{span[-1][0].strftime("%-d %b")}</text>')
    o.append("</svg>")
    return "".join(o)


def rain_chart(days, title="Rain each day"):
    """Daily rain as bars, on its own axis. `days` is [(date, inches or None)].

    BARS, NOT A LINE: rain is an amount that fell on a day, and a line joining
    Tuesday's half inch to Thursday's nothing draws rain on the Wednesday that
    had none. A day with no figure draws NO bar and is not a dry day -- absent
    is absent, as weather_by_day() keeps it. Neutral ink rather than a series
    colour: the three series colours already mean pump, spa and sheer.
    """
    W, H = 720, 140
    L, R, T, B = 44, 14, 14, 26
    pts = sorted((d, v) for d, v in days if v is not None)
    if not pts:
        return '<p class="empty">No weather collected yet.</p>'
    hi = max(max(v for _, v in pts), 0.25)
    d0, d1 = pts[0][0], pts[-1][0]
    span = max((d1 - d0).days, 1) + 1
    bw = max((W - L - R) / span * 0.8, 1.2)

    def X(d): return L + ((d - d0).days + 0.5) / span * (W - L - R)
    def Y(v): return T + (hi - v) / hi * (H - T - B)

    wet = [(d, v) for d, v in pts if v >= 0.05]
    total = sum(v for _, v in pts)
    most = max(pts, key=lambda p: p[1])
    desc = (f"Bar chart of daily rain from {d0.strftime('%-d %b %Y')} to "
            f"{d1.strftime('%-d %b %Y')}: {total:.2f} inches in all, on "
            f"{len(wet)} day{'s' if len(wet) != 1 else ''} of at least 0.05 inch"
            + (f"; the wettest was {most[0].strftime('%-d %b')} with "
               f"{most[1]:.2f} inches." if most[1] > 0 else "; none fell."))
    lab, names = name_svg(title, desc)
    o = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img"{lab}>', names]
    for v in (0, hi / 2, hi):
        o.append(f'<text x="{L-8}" y="{Y(v)+4:.1f}" class="ytick" '
                 f'text-anchor="end">{v:.2f}</text>')
    o.append(f'<line x1="{L}" y1="{Y(0):.1f}" x2="{W-R}" y2="{Y(0):.1f}" class="hgrid"/>')
    for d, v in pts:
        if v <= 0:
            continue
        o.append(f'<rect x="{X(d)-bw/2:.1f}" y="{Y(v):.1f}" width="{bw:.1f}" '
                 f'height="{max(Y(0)-Y(v), 0.8):.1f}" class="rainbar">'
                 f'<title>{html.escape(d.strftime("%a %-d %b"))} — {v:.2f} in</title></rect>')
    o.append(f'<text x="{L}" y="{H-6}" class="xtick">{d0.strftime("%-d %b")}</text>')
    o.append(f'<text x="{W-R}" y="{H-6}" class="xtick" text-anchor="end">'
             f'{d1.strftime("%-d %b")}</text>')
    o.append(f'<text x="{L+4}" y="{T+2:.1f}" class="aim-lbl">inches</text>')
    o.append("</svg>")
    return "".join(o)


def calcium_section(rows, f, heat, have_weather, drain_note=""):
    """Home's calcium-and-rain card: the graded finding, then every interval.

    EVERY INTERVAL IS LISTED, the unusable ones too with their reason, because
    a finding that rests on four pairs out of eleven should show the other
    seven rather than let a reader assume there were only four.
    """
    from . import calcium as _ca
    if not have_weather:
        return ('<p class="empty">No weather collected yet. Set the pool\u2019s '
                'postal code on the <a href="#settings" data-tab-link="settings">'
                'Settings</a> tab and rain starts to be recorded.</p>')
    if not rows:
        return ('<p class="empty">Fewer than two calcium results from the same lab, '
                'so there is no interval to look at yet.</p>')
    body = []
    for r in rows:
        air = f"{r['air_max']:.0f}°" if r.get("air_max") is not None else "—"
        body.append(
            "<tr" + ("" if r["use"] else ' class="ca-out"') + ">"
            f"<td>{html.escape(r['start'].strftime('%-d %b'))} → "
            f"{html.escape(r['end'].strftime('%-d %b'))}</td>"
            f"<td>{html.escape(r['src'])}</td>"
            f"<td class=\"num\">{r['days']:.0f}</td>"
            f"<td class=\"num\">{r['ch0']:.0f} → {r['ch1']:.0f}</td>"
            f"<td class=\"num\">{r['dosed']:+.0f}</td>"
            f"<td class=\"num\">{r['net']:+.0f}</td>"
            f"<td class=\"num\">{r['rain']:.2f}</td>"
            f"<td class=\"num\">{(format(r['drained'], 'g') + ' in') if r.get('drained') else '—'}</td>"
            f"<td class=\"num\">{air}</td>"
            f"<td>{('used — the answer rests on it' if r.get('pivotal') else 'used') if r['use'] else html.escape(r['why'])}</td></tr>")
    heat_s = ""
    if heat:
        lean = ("warmer intervals kept more calcium than rain and time explain, "
                "which is what evaporation concentrating it would do"
                if heat["r"] > 0.3 else
                "warmer intervals lost more calcium than rain and time explain"
                if heat["r"] < -0.3 else
                "air temperature shows no clear link to what is left over")
        heat_s = (f'<p class="sub">Temperature: r = {heat["r"]:+.2f} over '
                  f'{heat["n"]} intervals — {lean}. A direction, not a coefficient.</p>')
    drain_s = (f'<p class="sub">{html.escape(drain_note)}</p>' if drain_note else
               '<p class="sub">No drains logged. If water was let out — to stop '
               'an overflow after rain, or to lower the level — mark it under '
               '<i>What was done</i> on Equipment health below, with how many '
               'inches came off, and this section counts the calcium that went '
               'with it.</p>')
    return (f'<p class="ca-find">{html.escape(_ca.sentence(f))}</p>' + heat_s + drain_s +
            '<div class="scroll"><table><caption class="sr">'
            'Calcium between consecutive results from the same lab</caption>'
            '<thead><tr><th scope="col">Between</th><th scope="col">Lab</th>'
            '<th scope="col" class="num">Days</th><th scope="col" class="num">Calcium, ppm</th>'
            '<th scope="col" class="num">Dosed</th><th scope="col" class="num">Net</th>'
            '<th scope="col" class="num">Rain, in</th><th scope="col" class="num">Drained</th>'
            '<th scope="col" class="num">Air high</th>'
            '<th scope="col">In the fit</th></tr></thead><tbody>'
            + "".join(body) + "</tbody></table></div>")


def volume_fit_section(rows, f, bounds, gallons, have_weather):
    """Home's "how much water the doses say" card: the graded finding, each
    measure on its own, the chlorine bound, then every dosed interval.

    EVERY DOSED INTERVAL IS LISTED, the ones left out too with their reason,
    and the readings set aside are counted -- calcium_section()'s rule, for
    the same reason: an answer resting on four intervals should show the
    others rather than let a reader assume there were only four.
    """
    from . import volume_fit as _vf, chemicals as CH
    if not gallons:
        return ('<p class="empty">No pool volume is set, so there is no figure for '
                'the doses to test. Enter one on the <a href="#settings" '
                'data-tab-link="settings">Settings</a> tab, even a rough one.</p>')

    def gal(x):
        return f"{round(x / 100) * 100:,.0f}" if x else "—"

    parts = [f'<p class="ca-find">{html.escape(_vf.sentence(f, gallons))}</p>']
    each = []
    for m, b in f.get("by_measure", {}).items():
        rng = (f" ({gal(b['lo'])}–{gal(b['hi'])})" if b.get("lo") and b.get("hi")
               else "")
        each.append(f"{_vf.LABEL[m]} alone, about {gal(b['gallons'])}{rng} from "
                    f"{b['dosed']} dose{'s' if b['dosed'] != 1 else ''}"
                    + ("" if rng else ", too few to put a range on"))
    if each:
        parts.append(f'<p class="sub">Measure by measure: {html.escape("; ".join(each))}. '
                     'They dilute in the same water, so they should agree; where they '
                     'do not, one lab or one product label is the likelier suspect.</p>')
    cl = [b for b in bounds if b.get("bound")]
    if cl:
        b = cl[-1]
        parts.append(
            '<p class="sub">' + html.escape(
                f"Free chlorine, as a ceiling rather than an estimate: the "
                f"{b['at'].strftime('%-d %b')} {b['chem']} dose should have added "
                f"{b['predicted']:.1f} ppm in {gal(gallons)} gallons, and the pod saw "
                f"{b['v0']:.1f} → {b['v1']:.1f}"
                + (f" against a trend of {b['trend']:+.1f} a day" if b.get("trend") else "")
                + f". Chlorine is used up between readings, never made by a dose, so "
                f"the pool holds at most about {gal(b['bound'])} gallons by this "
                f"measure — less if the sun took a share, which it does.") + '</p>')
    parts.append('<p class="sub">pH is not used: the step from alkalinity to pH is a '
                 'rule of thumb, so a pH response measures the rule as much as the '
                 'water. Acid is counted by what it does to alkalinity.' +
                 ('' if have_weather else ' No weather is collected, so rain is not '
                  'separated from drift.') + '</p>')
    dosed = [r for r in rows if not r.get("reading") and r.get("predicted")]
    undosed = sum(1 for r in rows if not r.get("reading") and r["use"]
                  and not r.get("predicted"))
    aside = [r for r in rows if r.get("reading")]
    if not dosed:
        parts.append('<p class="empty">No logged dose falls between two results from '
                     'the same lab yet.</p>')
        return "".join(parts)
    body = []
    for r in dosed:
        if not r["use"]:
            state = r["why"]
        elif r.get("pivotal"):
            state = "used — the answer rests on it"
        elif r.get("informative"):
            state = "used"
        else:
            state = "used, too small to read alone"
        body.append(
            "<tr" + ("" if r["use"] else ' class="ca-out"') + ">"
            f"<td>{html.escape(r['start'].strftime('%-d %b'))} → "
            f"{html.escape(r['end'].strftime('%-d %b'))}</td>"
            f"<td>{html.escape(_vf.LABEL[r['measure']])}</td>"
            f"<td>{html.escape(r['src'])}</td>"
            f"<td>{html.escape(', '.join(dict.fromkeys(CH.SHORT_NAMES.get(c, c) for c in r['chems'])))}</td>"
            f"<td class=\"num\">{r['v0']:.0f} → {r['v1']:.0f}</td>"
            f"<td class=\"num\">{r['predicted']:+.0f}</td>"
            f"<td class=\"num\">{(format(r['net'], '+.0f')) if 'net' in r else '—'}</td>"
            f"<td class=\"num\">{gal(r.get('implied'))}</td>"
            f"<td>{html.escape(state)}</td></tr>")
    tail = []
    if undosed:
        tail.append(f"{undosed} interval{'s' if undosed != 1 else ''} with no dose "
                    f"measured each measure's own drift"
                    + (" and rain" if have_weather else ""))
    if aside:
        tail.append(f"{len(aside)} result{'s' if len(aside) != 1 else ''} set aside: "
                    + "; ".join(f"{_vf.LABEL[a['measure']]} {a['src']} "
                                f"{a['at'].strftime('%-d %b')}, {a['why']}" for a in aside))
    return ("".join(parts) +
            '<div class="scroll"><table><caption class="sr">'
            'Doses between consecutive results from the same instrument</caption>'
            '<thead><tr><th scope="col">Between</th><th scope="col">Measure</th>'
            '<th scope="col">Instrument</th><th scope="col">Dosed</th>'
            '<th scope="col" class="num">Reading</th>'
            f'<th scope="col" class="num">Expected at {gal(gallons)} gal</th>'
            '<th scope="col" class="num">Seen, less drift</th>'
            '<th scope="col" class="num">Gallons it implies</th>'
            '<th scope="col">In the fit</th></tr></thead><tbody>'
            + "".join(body) + "</tbody></table></div>"
            + (f'<p class="sub">{html.escape(". ".join(tail))}.</p>' if tail else ""))


# Fixed order and fixed style per lab, so a source keeps its identity across
# every panel and never changes appearance because a filter changed the mix.
# WHICH WATERGURU. The vendor sells two instruments and this product reads
# both: the SENSE pod floating in the water, which reports pH and free chlorine
# daily into readings.csv, and the mailed-in sample it analyses in a lab, which
# reports the eight-measure panel into lab.csv. They share a brand and nothing
# else — no measure appears in both files.
#
# The label here was "WaterGuru", and it meant the lab. The Trend charts above
# call the other one "WaterGuru pod, daily". So the page named one vendor two
# ways and left a reader to work out that the WaterGuru on the alkalinity chart
# and the WaterGuru on the chlorine chart were different machines sampling on
# different schedules — which is exactly the distinction those charts exist to
# make visible.
SOURCE_ORDER = ["WaterGuru lab", "Leslie's", "By hand"]


SOURCE_STYLE = {"WaterGuru lab": "s-wg", "Leslie's": "s-les", "By hand": "s-man"}


def lab_chart(measure, points, band, fmt="{:.0f}"):
    """One measure's lab history, small.

    These are small multiples rather than five series on one axis: alkalinity
    near 80, calcium near 250 and salt near 3500 share no scale, and forcing them
    together would either flatten four of them into a line at the bottom or need
    a second axis — which is never the answer.

    Each panel therefore gets its own y-range, and the target band is drawn
    behind the data so the shape of the series is read against where it should
    be rather than against an arbitrary zero.
    """
    W, H, L, R, T, B = 300, 126, 40, 12, 12, 22
    pts = [(when(p["d"]), p["v"], p["src"]) for p in points if when(p["d"])]
    # As in line_chart: the raw measured string, so a point can find its row.
    keys = {when(p["d"]): str(p["d"]) for p in points if when(p["d"])}
    if not pts:
        return (f'<div class="lab-mini"><h3>{html.escape(MEASURE_NAMES.get(measure, measure))}</h3>'
                f'<p class="empty">no readings</p></div>')
    pts.sort()

    ys = [v for _, v, _ in pts] + ([band[0], band[2]] if band else [])
    lo, hi = min(ys), max(ys)
    pad = (hi - lo) * 0.2 or max(abs(hi) * 0.06, 0.5)
    lo, hi = lo - pad, hi + pad
    # A concentration cannot be negative. Padding the range below zero draws an
    # axis label like "-44 ppb", which is not a quantity that exists and makes
    # the reader distrust the panel. The saturation index is the one measure here
    # that genuinely goes negative.
    if measure != "saturation_index":
        lo = max(lo, 0.0)

    t0 = pts[0][0].timestamp(); t1 = pts[-1][0].timestamp()
    if t1 - t0 < 3600: t0, t1 = t0 - 86400, t1 + 86400

    def X(d): return L + (d.timestamp() - t0) / (t1 - t0) * (W - L - R)
    def Y(v): return T + (hi - v) / max(hi - lo, 1e-9) * (H - T - B)

    # The six lab-history panels announced as bare number strings — "5496" then
    # every dated tooltip — which never said WHICH measure they were. The <h3>
    # beside each one carries the name; nothing tied it to the picture. It is
    # repeated into the title here rather than pointed at with aria-labelledby,
    # because the heading is a sibling of the svg and outside it, and a name
    # that depends on an id defined elsewhere in the document is the tie that
    # breaks when a panel is moved.
    mname = MEASURE_NAMES.get(measure, measure)
    srcs = [s for s in SOURCE_ORDER if any(x[2] == s for x in pts)]
    ldesc = (f"Small line chart of {mname.lower()}. {_span_words(pts)}, "
             f"between {fmt.format(min(v for _, v, _ in pts))} and "
             f"{fmt.format(max(v for _, v, _ in pts))}.")
    if band:
        ldesc += f" The target band is {fmt.format(band[0])} to {fmt.format(band[2])}."
    ldesc += (f" One line per source ({', '.join(srcs)}), never one line through both, "
              f"so where they sit apart that gap is the labs disagreeing."
              if len(srcs) > 1 else f" All of it from {srcs[0]}." if srcs else "")
    lab, names = name_svg(f"{mname} — lab history", ldesc)
    o = [f'<svg viewBox="0 0 {W} {H}" class="chart" role="img"{lab}>', names]
    if band:
        o.append(f'<rect x="{L}" y="{Y(band[2]):.1f}" width="{W-L-R}" '
                 f'height="{max(Y(band[0])-Y(band[2]),1):.1f}" class="band"/>')
    for v in (lo, hi):
        o.append(f'<text x="{L-6}" y="{Y(v)+3.5:.1f}" class="ytick" text-anchor="end">{fmt.format(v)}</text>')

    # ONE LINE PER LAB, never a line through both.
    #
    # A single line joining every point implies one instrument watching the pool
    # move. It is two instruments sampling on different days, so a step between
    # consecutive points from different labs may be the pool changing or may be
    # the labs disagreeing — and drawing it as one continuous series silently
    # asserts the first. Each lab therefore gets its own line; where the lines
    # sit apart at the same moment, that separation is the disagreement, drawn
    # rather than hidden.
    for src in SOURCE_ORDER:
        sp = [(a, b) for a, b, s in pts if s == src]
        if not sp: continue
        cls = SOURCE_STYLE[src]
        if len(sp) > 1:
            d = " ".join(f'{"M" if i == 0 else "L"}{X(a):.1f},{Y(b):.1f}'
                         for i, (a, b) in enumerate(sp))
            o.append(f'<path d="{d}" class="labline {cls}"/>')
        for a, b in sp:
            x, y = X(a), Y(b)
            tip = (f'<title>{html.escape(src)} {html.escape(a.strftime("%-d %b"))}'
                   f' — {html.escape(fmt.format(b))}</title>')
            # The shared tip layer keys on .dot and reads these two attributes.
            # They were missing here, so six of the lab-history points rendered
            # the literal string "undefinedundefined" — and they carried
            # tabindex=0, so a keyboard user reached it too. Leslie's points get
            # them as well: on the chart whose entire purpose is comparing two
            # labs, only one lab's points were inspectable.
            dat = (f'data-label="{html.escape(src)} {html.escape(a.strftime("%-d %b"))}" '
                   f'data-key="{html.escape(keys.get(a, ""))}" '
                   f'data-value="{html.escape(fmt.format(b))}"')
            if cls == "s-wg":
                o.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4" class="dot" '
                         f'{dat}>{tip}</circle>')
            else:
                o.append(f'<path d="M{x:.1f},{y-5:.1f} L{x+5:.1f},{y:.1f} L{x:.1f},{y+5:.1f} '
                         f'L{x-5:.1f},{y:.1f} Z" class="refmark dot" {dat}>{tip}</path>')
        # Each lab labels its own latest value, so a panel where they disagree
        # shows both numbers rather than only whichever happens to be newer.
        #
        # The two labs sample within days of each other, so their last points sit
        # close together and their labels collide. Rather than detect the overlap,
        # give each source a fixed side — WaterGuru above its point, Leslie's
        # below — which cannot collide however near the values fall, and stays
        # stable as data arrives instead of jumping when a collision appears.
        la, lv = sp[-1]
        anchor = "end" if X(la) > W - 52 else "start"
        dy = -9 if cls == "s-wg" else 15
        o.append(f'<text x="{X(la) + (-9 if anchor=="end" else 9):.1f}" y="{Y(lv)+dy:.1f}" '
                 f'class="lastlbl sm {cls}" text-anchor="{anchor}">{fmt.format(lv)}</text>')

    o.append(f'<text x="{L}" y="{H-5}" class="xtick">{pts[0][0].strftime("%-d %b")}</text>')
    if len(pts) > 1:
        o.append(f'<text x="{W-R}" y="{H-5}" class="xtick" text-anchor="end">{pts[-1][0].strftime("%-d %b")}</text>')
    o.append("</svg>")

    # No target band means no verdict to give. An "unknown" pill on every
    # untargeted measure is noise pretending to be information. The verdict
    # follows the most recent reading from either lab, matching the tiles.
    pill = ""
    if band:
        st, arrow = verdict(pts[-1][1], band)
        pill = f'<span class="pill p-{st}">{arrow} {st}</span>'
    return (f'<div class="lab-mini"><div class="lm-h">'
            f'<h3>{html.escape(MEASURE_NAMES.get(measure, measure))}</h3>{pill}</div>'
            + "".join(o) + '</div>')


def _lanes():
    """The day strip's three lanes. The third is Aux 2 by whatever name the
    owner gave it in [circuits]; it was typed here as "Sheer descent"."""
    from . import commands as _C
    return [("pump", C_PUMP, "Pump"), ("spa", C_SPA, "Spa"),
            ("sheer", C_SHEER, _C.label_for("Aux_2"))]


def strip(day):
    """A day as 24 hours of equipment, three lanes, 2px apart.

    The 2px gap is not decoration: abutting fills of different hue read as one
    shape, and the whole point of the strip is telling apart 'the pump ran and
    the spa spilled the whole time' from 'the pump ran and the spa did not'."""
    W, LH, GAP, PAD = 640, 9, 2, 2
    H = PAD * 2 + len(_lanes()) * LH + (len(_lanes()) - 1) * GAP
    def X(h): return h / 24 * W

    # THIRTY OF THESE SHARED ONE NAME AND NONE OF THEM CARRIED ITS DATE.
    #
    # Measured: the day strips computed accessible names of 468 to 596
    # characters, every one of them the same run of "Pump — 08:00Pump — 08:15…"
    # point tooltips, so a reader working down the list of days heard the same
    # paragraph thirty times and could not tell which day any of it was. The
    # runtimes are already printed as text beside each strip — that is one of
    # the three non-colour fallbacks bin/contrast checks for — so the desc says
    # the same figures rather than inventing a second account of the day.
    try:
        _d = dt.date.fromisoformat(day["date"])
        when_ = _d.strftime("%A %-d %B")
    except (KeyError, TypeError, ValueError):
        when_ = str(day.get("date", "an unnamed day"))
    h_ = day.get("hours") or {}
    ran = ", ".join(f"{name.lower()} {h_[key]:.1f}h" for key, _c, name in _lanes()
                    if h_.get(key))
    ndoses = len(day.get("chem") or [])
    sdesc = (f"A 24-hour timeline, one lane each for "
             f"{', '.join(n.lower() for _k, _c, n in _lanes())}. "
             + (f"That day: {ran}." if ran else "None of the three ran that day.")
             + (f" {ndoses} dose{'s' if ndoses != 1 else ''} logged, "
                f"marked above the lanes." if ndoses else ""))
    lab, names = name_svg(f"{when_} — what the equipment did", sdesc)
    o = [f'<svg viewBox="0 0 {W} {H}" class="strip" preserveAspectRatio="none" '
         f'role="img"{lab}>', names]
    for h in range(3, 24, 3):
        o.append(f'<line x1="{X(h):.1f}" y1="0" x2="{X(h):.1f}" y2="{H}" class="hgrid"/>')
    for i, (key, colour, name) in enumerate(_lanes()):
        y = PAD + i * (LH + GAP)
        o.append(f'<rect x="0" y="{y}" width="{W}" height="{LH}" class="lane"/>')
        for s in day["segs"]:
            if s["k"] != key: continue
            x, w = X(s["a"]), max(X(s["b"]) - X(s["a"]), 1.5)
            o.append(f'<rect x="{x:.1f}" y="{y}" width="{w:.1f}" height="{LH}" rx="2" '
                     f'fill="{colour}"><title>{name} — {s["t"]}</title></rect>')
    for c in day["chem"]:
        x = X(c["at"])
        o.append(f'<path d="M{x-4:.1f},0 L{x+4:.1f},0 L{x:.1f},6 Z" class="chemmark">'
                 f'<title>{html.escape(c["time"])} — {html.escape(c["amt"])} {html.escape(c["unit"])} '
                 f'{html.escape(c["what"])} @ {html.escape(str(c["pct"]))}%</title></path>')
    o.append("</svg>")
    return "".join(o)


# ----------------------------------------------------------------------- tiles
def tile(label, value, unit, band, note="", fmt="{:.1f}", src="", help="", measure=None):
    v = value["value"] if isinstance(value, dict) else num(value)
    if isinstance(value, dict) and not src:
        src = f"{value['source']} · {ago(value['measured'])}"
        if value.get("raw") is not None:
            # A steadied figure (render.STEADY_MEASURES) says so, and says
            # what the instrument read, rather than disagreeing silently.
            src += (f" · median of its last {value['of']} readings;"
                    f" the newest read {fmt.format(value['raw'])}")
    state, arrow = verdict(v, band, measure)
    shown = fmt.format(v) if v is not None else "—"
    tgt = f"{fmt.format(band[0])}–{fmt.format(band[2])}" if band else ""
    # A term the reader may not know gets its definition attached in place,
    # from GLOSSARY, rather than sending them to another tab to find out what
    # the tile is even measuring.
    lbl = (f'<span data-help="{html.escape(help)}">{html.escape(label)}</span>'
           if help else html.escape(label))
    return (f'<div class="tile s-{state}">'
            f'<div class="tl">{lbl}</div>'
            f'<div class="tv">{shown}<span class="tu">{html.escape(unit)}</span></div>'
            f'<div class="tb"><span class="pill p-{state}">{arrow} {state}</span>'
            f'<span class="tt">target {tgt}</span></div>'
            + (f'<div class="tn">{html.escape(note)}</div>' if note else "")
            + (f'<div class="tsrc">{html.escape(src)}</div>' if src else "")
            + '</div>')
