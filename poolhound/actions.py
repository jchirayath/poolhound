"""What to do next: the Home page's ordered list of actions, derived from the
current readings, the targets and the stock on hand.
"""
import html, re
from .values import num, tested
from .saturation import saturation_sources
from .bands import verdict


# ---------------------------------------------------------------------- actions
def actions(LAB, latest, TG, chems, health, gallons, acid_pct, traj=None,
            DAILY=None, public=False, sat=None):
    """Turn the state of the water into a ranked list of things to do.

    A dashboard that only reports leaves the reader to do the chemistry, which
    is the work this project exists to remove. Each item therefore carries the
    dose, computed for this pool, not just the observation.

    Ordering is by consequence, not by how far a number sits outside its band.
    Aggressive water dissolves plaster continuously and permanently; a high pH
    is a loss of sanitiser effectiveness that reverses the moment it is
    corrected. Sorting by percentage-out-of-range would put them the wrong way
    round.
    """
    from . import chemicals as CH
    out = []

    def liquid(floz):
        """A liquid dose in both units the jug and the measuring cup carry:
        "48 fl oz (0.38 gal)". Quarts were dropped -- nothing on a muriatic
        acid or bleach label is marked in them."""
        return f"{floz:.0f} fl oz ({floz/128:.2f} gal)"

    def dose(chem, target_effect, key):
        """How much of `chem` produces `target_effect` on `key`, in whole units
        someone can actually pour.

        Through chemicals.amount_for, and WITH the measured alkalinity. These
        cards carry the most prominent dose figure in the product — "Bring pH
        down: 48 fl oz (0.38 gal)" is what somebody acts on — and they were computing it at
        the 90 default like the copy in chemistry.py was.
        """
        # No volume, no dose. Every figure here multiplies through `gallons`,
        # so an install that has not been told how big the pool is must get no
        # number rather than a number about a notional 15,000-gallon pool. The
        # caller turns a None into an absent dose line, not into the string
        # "None".
        if gallons is None:
            return None
        c = CH.CHEMICALS[chem]
        base = CH.amount_for(chem, key, target_effect, gallons,
                             c["default_pct"], ta_now)
        if base is None:
            return None
        if c["phase"] == "liquid":
            return liquid(base)
        return f"{base:.1f} lb" if base >= 1 else f"{base*16:.0f} oz"

    def dose_line(chem, target_effect, key, of):
        """The whole "45 fl oz (0.35 gal) of 31.45% muriatic acid" line, or nothing at all.

        Every call site used to interpolate dose() into an f-string, so a dose
        that could not be computed rendered as the literal text "None of 77%
        calcium chloride" on the most prominent card in the product. An absent
        dose is an empty string, which the cards already handle — two of them
        pass dose="" deliberately.
        """
        amt = dose(chem, target_effect, key)
        return f"{amt} of {of}" if amt else ""

    ch  = LAB.get("ch", {}).get("value")
    ta  = LAB.get("ta", {}).get("value")
    ta_now = ta if ta else 90.0          # what the acid figures scale against
    cya = LAB.get("cya", {}).get("value")
    salt = LAB.get("salt", {}).get("value")
    # From the reconciliation, not from the pod alone. Reading `latest` here is
    # what left "What to do next" with no acid dose and no chlorine dose on an
    # install whose owner had typed both numbers in by hand that morning.
    DAILY = DAILY or {}
    ph  = (DAILY.get("ph") or {}).get("value")
    fc  = (DAILY.get("free_cl") or {}).get("value")
    if ph is None: ph = num(latest.get("ph"))
    if fc is None: fc = num(latest.get("free_cl"))

    def prov(*keys):
        """Which reading an item rests on, and how old it is.

        render.py:211's own docstring says "a reader scanning tiles sees values,
        not dates" — the tiles were given provenance for exactly that reason and
        the action cards, which are the things somebody actually acts on, were
        not. The top card can prescribe 19 lb of calcium chloride off a lab
        result three weeks old, and STALE_AFTER for Leslie's is 75 days, so no
        warning fires for another seven weeks.
        """
        bits = []
        for k in keys:
            e = LAB.get(k) or {}
            if e.get("measured"):
                age = tested(e["measured"])       # tested() takes the ISO string
                bits.append(f"{e.get('source', 'lab')} {age}".strip())
        return " · ".join(dict.fromkeys(bits))

    def prov_pod(*also):
        """Provenance for an item resting on the pod reading (pH, free chlorine),
        plus any lab measures it is judged against."""
        # Name the source that actually supplied the number. This said
        # "WaterGuru pod" unconditionally, so an action resting on a test-kit
        # reading was attributed to a pod the install may not even have.
        e = (DAILY.get("free_cl") or DAILY.get("ph") or {})
        raw = e.get("measured") or latest.get("measured") or latest.get("fetched") or ""
        src = e.get("source") or "WaterGuru pod"
        age = tested(raw)
        bits = [f"{src} {age}".strip()] if age else []
        extra = prov(*also)
        if extra:
            bits.append(extra)
        return " · ".join(bits)

    # THE SATURATION INDEX, computed at the water's own temperature. It is the
    # quantity the calcium item below is really about -- "water short of
    # calcium takes it from the plaster" is a statement about the index -- so
    # where it is known it is what decides, and where it is not the cards say
    # what they always said. sat is current_saturation()'s report.
    sat = sat or {}
    s_now = ((sat.get("now") or {}).get("result") or {}).get("lsi")
    s_temp = (sat.get("now") or {}).get("temp_f")
    s_cold = ((sat.get("coldest") or {}).get("result") or {}).get("lsi")
    s_spa = ((sat.get("spa") or {}).get("result") or {}).get("lsi")
    LO, HI = CH.LSI_BALANCED

    def lsi_at_ph(target_ph):
        """The index at today's water temperature if pH were `target_ph`."""
        if s_now is None:
            return None
        ins = sat["inputs"]
        r = CH.saturation_index(target_ph, s_temp, ins["ch"]["value"],
                                ins["ta"]["value"],
                                ins["cya"]["value"] if ins.get("cya") else None,
                                sat.get("tds"))
        return r["lsi"] if r else None

    # 1. Calcium. Low calcium is the only item here that does permanent damage.
    ca_card = None
    if ch is not None and ch < TG["ch"][0]:
        need = TG["ch"][1] - ch
        ca_card = dict(pri="do", measure="ch", title="Raise calcium hardness",
            detail=f"{ch:.0f} ppm against a target of {TG['ch'][0]:.0f}–{TG['ch'][2]:.0f}. "
                   f"Water short of calcium takes it from the plaster and the grout, and "
                   f"that damage does not reverse when the number is fixed.",
            dose=dose_line('calcium', need, 'ch', '77% calcium chloride'), chem='calcium',
            src=prov("ch"),
            note="Dissolve in a bucket first — it gets hot. Re-test in a week.")
        if s_now is not None:
            ca_card["detail"] += (
                f" Computed at the water's {s_temp:.0f}°F, the saturation index is "
                f"<b>{s_now:+.2f}</b>"
                + (" — aggressive, so that is happening now." if s_now < LO else
                   f", inside the balanced band for the moment — but it is calcium "
                   f"that holds it there, not pH." ))
            ca_card["src"] = saturation_sources(sat)
        out.append(ca_card)

    # 1b. THE INDEX ITSELF IS AGGRESSIVE, with calcium inside its band. Same
    # consequence as item 1 -- plaster dissolving, permanently -- so it sits
    # beside it, above anything that reverses when corrected. It carries no
    # dose of its own: which lever to pull depends on which term is low, and
    # the cards for pH and alkalinity below already carry those doses.
    if ca_card is None and s_now is not None and s_now < LO:
        terms = []
        if ph is not None and ph < TG["ph"][0]:
            terms.append(f"pH {ph:.2f} is under its band")
        if ta is not None and ta < TG["ta"][0]:
            terms.append(f"alkalinity {ta:.0f} is under its band")
        if ch is not None and ch < TG["ch"][1]:
            terms.append(f"calcium {ch:.0f} is below the {TG['ch'][1]:.0f} aimed for")
        out.append(dict(pri="do", title="The water is aggressive to plaster",
            detail=(f"The saturation index, computed from these readings at the water's "
                    f"{s_temp:.0f}°F, is <b>{s_now:+.2f}</b> — below {LO:+.1f}, where "
                    f"water takes calcium out of plaster and grout rather than "
                    f"leaving it there. "
                    + ("It is low because " + "; ".join(terms) + "."
                       if terms else
                       "No single reading is out of its band; it is their "
                       "combination at this temperature.")),
            dose="", src=saturation_sources(sat),
            note=("Calcium is the lever that stays put; pH is the one that drifts "
                  "back. Raise whichever term above is low, and re-test.")))

    # 2. pH. Costs sanitiser effectiveness every hour it sits high.
    if ph is not None and ph > TG["ph"][2]:
        need = ph - TG["ph"][1]
        floz = (None if gallons is None else
                CH.amount_for("acid", "ph", -need, gallons, acid_pct, ta_now))
        if floz is None:
            amt = ""
        else:
            amt = liquid(abs(floz))
        # WHERE THE ACID LANDS THE INDEX. Lowering pH lowers the saturation
        # index one-for-one, and on a pool whose calcium is only just holding
        # it up the dose this card prescribes is the one that tips the water
        # aggressive. The dose does not change -- chlorine still needs it --
        # but the reader is told what it costs, and what makes room for it.
        lands = lsi_at_ph(TG["ph"][1])
        cost = ""
        if lands is not None and lands < LO:
            cost = (f" At {TG['ph'][1]:.1f} and the water's {s_temp:.0f}°F the saturation "
                    f"index would be <b>{lands:+.2f}</b> — aggressive to plaster — so "
                    f"this pool cannot hold that pH without more calcium to make room.")
        out.append(dict(pri="do", measure="ph", title="Bring pH down",
            src=prov_pod() if not cost else prov_pod() + " · " + saturation_sources(sat),
            detail=f"{ph:.2f} against a target of {TG['ph'][1]:.1f}. At this pH only about "
                   f"{hocl_fraction(ph):.0f}% of the free chlorine is in the active form, "
                   f"against {hocl_fraction(7.4):.0f}% at 7.4 — the same chlorine, mostly "
                   f"switched off." + cost,
            dose=f"{amt} of {acid_pct:g}% muriatic acid" if amt else "", chem='acid',
            note="Pour slowly over a return with the pump running, never into the skimmer."
                 + ("" if public else " Log it on the Chemicals tab.")))
    elif ph is not None and ph < TG["ph"][0]:
        # "Makes the water aggressive" was asserted with nothing consulted. It
        # is a claim about the saturation index, and where the index is known
        # the card says what it actually is -- including when the calcium is
        # holding it up and the claim would have been false.
        if s_now is None:
            low_says = "Low pH with this pool's calcium makes the water aggressive to plaster."
        elif s_now < LO:
            low_says = (f"At the water's {s_temp:.0f}°F that puts the saturation index at "
                        f"<b>{s_now:+.2f}</b> — aggressive to plaster.")
        else:
            low_says = (f"At the water's {s_temp:.0f}°F the saturation index is still "
                        f"{s_now:+.2f}, inside the balanced band — the calcium is "
                        f"holding it up, so the plaster is not paying for this yet.")
        out.append(dict(pri="watch", measure="ph", title="pH is below target",
            src=prov_pod() if s_now is None else saturation_sources(sat),
            detail=f"{ph:.2f} against {TG['ph'][0]:.1f}–{TG['ph'][2]:.1f}. " + low_says,
            dose="", note="Aerate rather than dose — the spillover raises pH on its own."))

    # 3. Free chlorine, judged against CYA rather than a fixed band.
    if fc is not None and fc < TG["free_cl"][0]:
        need = TG["free_cl"][1] - fc
        out.append(dict(pri="do", measure="free_cl", title="Free chlorine is low",
            src=prov_pod("cya"),
            detail=f"{fc:.1f} ppm against {TG['free_cl'][0]:.1f}–{TG['free_cl'][2]:.1f}, "
                   f"which is set by cyanuric acid at {cya:.0f} ppm." if cya else
                   f"{fc:.1f} ppm against {TG['free_cl'][0]:.1f}–{TG['free_cl'][2]:.1f}.",
            dose=dose_line('chlorine', need, 'free_cl', '12.5% liquid chlorine'),
            chem='chlorine',
            note="Or raise the cell output — the lasting fix is the dial, not the jug."))
    elif fc is not None and fc > TG["free_cl"][2]:
        st, _ = verdict(fc, TG["free_cl"], "free_cl")
        if st == "high":
            out.append(dict(pri="do", title="Free chlorine is too high",
            src=prov_pod("cya"),
                detail=f"{fc:.1f} ppm, far above the {TG['free_cl'][2]:.1f} this pool needs "
                       f"at cyanuric acid {cya:.0f}. At this level it bleaches swimwear and "
                       f"liners." if cya else f"{fc:.1f} ppm.",
                dose="", note="Turn the cell right down and let it fall before swimming."))
        else:
            detail = (f"{fc:.1f} ppm against a target ceiling of {TG['free_cl'][2]:.1f}. "
                      f"Nothing is going wrong — this is surplus, not excess, and the only "
                      f"cost is a cell working harder than it has to.")
            note = "Turn the cell down a step and re-read in two days."
            if traj and traj["equilibrium_adjusted"] < fc - 0.15:
                soon = next((v for d, v in traj["project"] if d == 4), None)
                inband = next((d for d, v in traj["project"]
                               if v <= TG["free_cl"][2]), None)
                detail += (f" It is already falling towards about "
                           f"<b>{traj['equilibrium_adjusted']:.1f} ppm</b> at the current "
                           f"runtime, losing {traj['k']*100:.0f}% of the gap each day"
                           + (f", so roughly {soon:.1f} in four days" if soon else "")
                           + (f" and inside the band within about {inband} days"
                              if inband else "") + ".")
                note = ("Wait rather than adjust again. A second change now lands on top of "
                        "one that has not finished, and then neither can be credited with "
                        "what happened — the usual result is overshooting the other way.")
                if traj.get("pump_ratio") and abs(traj["pump_ratio"] - 1) > 0.2:
                    note += (f" Note the pump has been running "
                             f"{traj['pump_recent_h']:.1f} h against an average of "
                             f"{traj['pump_avg_h']:.1f} h over these readings; runtime moves "
                             f"chlorine production more than the dial does, so settle that "
                             f"first.")
            out.append(dict(pri="watch", title="More chlorine than the pool needs",
            src=prov_pod("cya"),
                detail=detail, dose="", note=note))

    # 4. Alkalinity and salt, both slow and both cheap to correct.
    if ta is not None and ta < TG["ta"][0]:
        out.append(dict(pri="watch", measure="ta", title="Alkalinity is low",
            src=prov("ta"),
            detail=f"{ta:.0f} ppm against {TG['ta'][0]:.0f}–{TG['ta'][2]:.0f}. Low alkalinity "
                   f"does not slow the pH climb so much as make it erratic.",
            dose=dose_line('bicarb', TG['ta'][1] - ta, 'ta', 'sodium bicarbonate'),
            chem='bicarb',
            note=""))
    if salt is not None and salt < TG["salt"][0]:
        out.append(dict(pri="watch", measure="salt", title="Salt is low",
            src=prov("salt"),
            detail=f"{salt:.0f} ppm against {TG['salt'][0]:.0f}–{TG['salt'][2]:.0f}. Below "
                   f"range the cell throttles back or stops.",
            dose=dose_line('salt', TG['salt'][1] - salt, 'salt', 'pool salt'),
            chem='salt',
            note="Brush it off the floor and run the pump a day before re-testing."))

    # 4a. Copper. A "watch", not a "do": the sequestrant that prevents the
    # stain does not lower the reading, so the card cannot clear on the dose
    # and a "do" would stand at the top of the list for weeks over something
    # already handled. It is said; it does not shout. The dose is the bottle's starting rate
    # for this volume (chemicals.label_dose) -- a sequestrant has no predicted
    # effect on the reading, so amount_for() rightly has nothing to invert.
    cu = LAB.get("copper", {}).get("value")
    if cu is not None and "copper" in TG and cu > TG["copper"][2]:
        floz = CH.label_dose("sequestrant", gallons)
        out.append(dict(pri="watch", measure="copper", title="Copper is high",
            src=prov("copper"),
            detail=f"{cu:.2f} ppm against a ceiling of {TG['copper'][2]:.1f}. Above it "
                   f"copper plates out as blue-green or dark stains, worst when pH "
                   f"rises. A salt pool has no copper of its own: the usual sources "
                   f"are a gas heater's copper exchanger dissolving in water with low "
                   f"pH or alkalinity, or a copper-based algaecide.",
            dose=(f"{liquid(floz)} of metal sequestrant (the usual starting dose — "
                  f"follow the bottle)" if floz else ""),
            chem="sequestrant",
            note="Keep pH at 7.4 or above so the source stops, and re-test copper in "
                 "two to three weeks. A sequestrant holds the copper, it does not "
                 "lower the reading — draining or a metal-absorbing pad does that."))

    # 4b. The index somewhere other than today's pool. Watch items: nothing is
    # being damaged at this moment, and each names the temperature it is
    # about, because the same water is balanced at one and not at another.
    if s_now is not None and s_now > HI:
        out.append(dict(pri="watch", title="The water is inclined to scale",
            detail=(f"The saturation index at the water's {s_temp:.0f}°F is "
                    f"<b>{s_now:+.2f}</b>, above {HI:+.1f}. Scale forms first on the "
                    f"salt cell plates, where it cuts chlorine output, and on the "
                    f"hottest surface the water touches."),
            dose="", src=saturation_sources(sat),
            note="pH is the lever: nothing but replacing water takes calcium out."))
    elif (s_spa is not None and s_spa > HI and (s_now is None or s_now <= HI)):
        sp = sat["spa"]
        out.append(dict(pri="watch", title="The heated spa is inclined to scale",
            detail=(f"The same water at the spa's {sp['temp_f']:.0f}°F "
                    f"{'setpoint' if sp['kind'] == 'setpoint' else 'reading'} gives a "
                    f"saturation index of <b>{s_spa:+.2f}</b>, above {HI:+.1f}. Warm "
                    f"water holds less calcium carbonate, and it comes out of solution "
                    f"on the heater's exchanger first — the most expensive surface "
                    f"in the system to descale."
                    + ("" if sp.get("shares") is True else
                       " This assumes the spa shares the pool's water; if it is "
                       "filled separately, these readings are not its readings.")),
            dose="", src=saturation_sources(sat),
            note="Holding pH at the low end of its band is what buys the spa room."))
    if s_cold is not None and s_now is not None and s_cold < LO <= s_now:
        cd = sat["coldest"]
        out.append(dict(pri="watch", title="Cold water turns this pool aggressive",
            detail=(f"Balanced at the water's {s_temp:.0f}°F, but at {cd['temp_f']:.0f}°F — "
                    f"the coldest the water has been in the last {cd['days']} days, "
                    f"{cd['age']} — the same readings give <b>{s_cold:+.2f}</b>. "
                    f"Colder water holds more calcium carbonate before it is "
                    f"saturated, so it goes looking for some in the plaster; winter is "
                    f"when this happens, and colder nights will push it further."),
            dose="", src=saturation_sources(sat),
            note="Raise calcium before the cold rather than pH during it."))

    # 5. WHAT THE POD IS COMPLAINING ABOUT, IN THIS PAGE'S OWN VOICE.
    #
    # The vendor's alert string was printed raw as the first thing on Home: 450
    # characters in which eight of ten clauses were the same complaint restated
    # per analyte ("Total Alkalinity measurement outdated", "Calcium Hardness
    # measurement outdated", …), two were things this page says far better
    # twenty lines below with the actual numbers, and exactly one — "Replace
    # Cassette soon" — was a dated, money-costing action with a consumable
    # behind it. That one never reached "What to do next" at all, so the only
    # item on the page with a part to buy was the one the action list ignored.
    #
    # Undifferentiated vendor text placed above the thing that replaces it is
    # the product arguing against itself. Parsed here: the consumable becomes an
    # action, the N "outdated" clauses collapse into one action naming them, and
    # a clause that merely restates a measure this page already judges is
    # dropped, because the tile beside it carries the number and the target.
    # The raw string still ships, below the actions, in the pod's own words.
    # ESCAPED AT THE BOUNDARY. `detail` is interpolated into the page WITHOUT
    # escaping, on purpose -- the author-written details carry <b> and friends --
    # so every clause of this string is untrusted text arriving at a sink that
    # trusts its input. It comes off a vendor API into readings.csv and then
    # straight onto the PUBLIC page: an alerts value of
    # `Replace cassette <img src=x onerror=...>` rendered as live markup, which
    # was demonstrated before this line existed. Escaping here rather than at
    # the sink keeps the deliberate markup in the hand-written details working.
    alert_clauses = [html.escape(a.strip()) for a in
                     str(latest.get("alerts") or "").split(";") if a.strip()]
    stale_measures, consumables, other_alerts = [], [], []
    # The measures this page states with a number, a target and a verdict.
    JUDGED = ("free chlorine", "ph", "total alkalinity", "alkalinity",
              "calcium hardness", "cyanuric acid", "salt", "saturation index",
              "phosphates", "copper", "iron")
    for a in alert_clauses:
        low = a.lower()
        if "outdated" in low:
            m = re.match(r"(.*?)\s+measurement outdated", a, re.I)
            stale_measures.append((m.group(1) if m else a).strip())
        elif "cassette" in low or "cartridge" in low or "replace" in low:
            consumables.append(a)
        elif any(low.startswith(j) for j in JUDGED):
            continue                    # the tiles say this with the number
        else:
            other_alerts.append(a)

    if consumables:
        out.append(dict(pri="do", title="The pod wants a new cassette",
            detail="The WaterGuru pod says: " + "; ".join(consumables) +
                   ". The cassette is what does the measuring, so when it runs "
                   "out the daily free-chlorine and pH readings on this page "
                   "stop — silently, looking exactly like a pool nobody tested.",
            dose="", src=prov_pod(), consumable="; ".join(consumables),
            note="Order it before it expires; there is no local way to refill one."))

    if stale_measures:
        n = len(stale_measures)
        out.append(dict(pri="watch",
            title=f"{n} lab measure{'' if n == 1 else 's'} the pod calls out of date",
            detail=f"The pod reports {', '.join(stale_measures).lower()} as measured "
                   f"too long ago to rely on. These are the ones no daily sensor "
                   f"covers — they come from a posted sample or a carried-in one — "
                   f"so they go stale unless somebody sends water somewhere.",
            dose="", src=prov_pod(),
            note="Post a WaterGuru sample, or carry one to Leslie's; either updates "
                 "all of them at once."))

    for a in other_alerts:
        out.append(dict(pri="watch", title="The pod reports something else",
            detail=f"WaterGuru says: {a}. It is carried through rather than "
                   f"interpreted, because this page has no reading behind it.",
            dose="", src=prov_pod(), note=""))

    # THE DIAGNOSIS IS PUBLIC; THE REMEDY IS NOT.
    #
    # h["fix"] is operator guidance — "Check the pod has battery and signal, and
    # that ~/.waterguru is valid", "the address on Settings is right". It was
    # rendered into the PUBLIC build, where the reader has no Settings tab, no
    # pod and no shell. Six such instructions shipped on a cold install, and one
    # of them printed a credential FILE PATH into the build whose whole premise
    # is that token paths do not survive into it.
    #
    # The build's existing dead-link assertion only catches `data-tab-link=` in
    # markup, so prose naming a private tab in plain text sailed past it. The
    # leak list now carries the credential paths too, so the specific half
    # cannot recur silently.
    for h in health:
        if h["state"] in ("warn", "missing"):
            out.append(dict(pri="fix", title=f"{h['label']} {h['text']}",
                detail="Stale data looks exactly like current data on a dashboard, so this "
                       "is worth fixing before reading anything above as today's pool.",
                dose="", note="" if public else h["fix"],
                go=("collection", "See it on Collection")))

    if gallons is None:
        out.insert(0, dict(pri="fix", title="Nobody has said how big this pool is",
            detail="Every dose figure multiplies through the volume, so the items below "
                   "report what the water is doing but cannot say how much of anything to "
                   "add. This is the one number no sensor can supply.",
            dose="", src="",
            note=("Work it out on the Volume tab."
                  if public else
                  "Set it in Settings, or work it out on the Volume tab."),
            go=("volume", "Work it out on Volume")))

    if not chems:
        out.append(dict(pri="watch", title="No chemical additions logged yet",
            detail="Every dose recorded is a change the model can attribute; every dose "
                   "missing is noise it has to absorb. This is the one input no sensor "
                   "can supply.",
            dose="", note=("" if public else
                           "Log one on the Chemicals tab, or with bin/chem."),
            go=("chemicals", "Log a dose")))
    return out


def action_link(a):
    """Where to act on one of Home's items, as a link to the tab that does it.

    The list said what to do and left the reader to find where: "log it on
    the Chemicals tab" in grey, with nothing to press. An item names its tab
    in `go`; one that pours something goes to Chemicals, where the dose is
    logged once it is in. An item with nowhere to go gets no link.
    """
    from .render import TAB_ORDER          # render owns the tab tuples
    go = a.get("go") or (("chemicals", "Log the dose once it is in")
                         if a.get("dose") else None)
    if not go or go[0] not in TAB_ORDER:
        return ""
    tab, text = go
    return (f'<p class="a-go"><a href="#{tab}" data-tab-link="{tab}">'
            f'{html.escape(text)} &rarr;</a></p>')


def stock_actions(summary):
    """Home's items for a shelf running low, LAST and as "keep an eye on".

    Last because Home is ordered by consequence and a jug to buy is the least
    consequential thing on it: nothing is wrong with the water. At
    stock.HOME_PRI, which says why. And with no dose, so the queue above does
    not take it for a water change and tell it to wait.
    """
    from . import stock as _stock
    out = []
    for e in _stock.needs_buying(summary or []):
        title, detail = _stock.action_text(e)
        out.append(dict(pri=_stock.HOME_PRI, title=title, detail=html.escape(detail),
                        dose="", src="",
                        note=("Record what you buy, or a count of what is on "
                              "the shelf, on the Chemicals tab."),
                        go=("chemicals", "Open Chemicals")))
    return out


def saturation_fix(sat, TG):
    """What brings an aggressive index back, and where it would land.

    None unless the index at today's water temperature is known and below
    the balanced band. Otherwise a dict: `lsi` and `temp_f` now, `terms` --
    each input below its own band, as (key, name, value, target) -- and
    `lands`, the index with every one of those moved to its target, at the
    same temperature. No terms means it is the temperature alone.

    The levers are the inputs, never the index: nothing is poured "into the
    saturation index", so the honest advice names which reading is holding
    it down and what fixing that reading buys.
    """
    from . import chemicals as CH
    sat = sat or {}
    now = sat.get("now") or {}
    lsi = (now.get("result") or {}).get("lsi")
    LO, _ = CH.LSI_BALANCED
    if lsi is None or lsi >= LO:
        return None
    ins = sat["inputs"]
    val = {k: (ins.get(k) or {}).get("value") for k in ("ph", "ch", "ta", "cya")}
    names = {"ta": "alkalinity", "ch": "calcium", "ph": "pH"}
    terms, moved = [], dict(val)
    for k in ("ta", "ch", "ph"):
        if val[k] is not None and k in TG and val[k] < TG[k][0]:
            terms.append((k, names[k], val[k], TG[k][1]))
            moved[k] = TG[k][1]
    def at(m):
        r = CH.saturation_index(m["ph"], now["temp_f"], m["ch"], m["ta"],
                                m["cya"], sat.get("tds"))
        return r["lsi"] if r else None
    lands = at(moved) if terms else None
    # Where calcium at the TOP of its band would take it, on top of the
    # fixes above: the one remaining lever that does not drift back, offered
    # only with the figure it would actually reach.
    ch_top = ch_lands = None
    if val["ch"] is not None and "ch" in TG and moved["ch"] < TG["ch"][2]:
        ch_top = TG["ch"][2]
        ch_lands = at(dict(moved, ch=ch_top))
    return dict(lsi=lsi, temp_f=now["temp_f"], terms=terms, lands=lands,
                ch_top=ch_top, ch_lands=ch_lands)


def hocl_fraction(ph):
    """Percentage of free chlorine present as hypochlorous acid — the form that
    actually sanitises. The reason pH matters more than the chlorine number."""
    table = {7.0: 75, 7.2: 63, 7.4: 52, 7.5: 50, 7.6: 40, 7.8: 30, 8.0: 22}
    ks = sorted(table)
    p = min(max(ph, ks[0]), ks[-1])
    for a, b in zip(ks, ks[1:]):
        if a <= p <= b:
            return table[a] + (table[b] - table[a]) * (p - a) / (b - a)
    return table[ks[-1]]
