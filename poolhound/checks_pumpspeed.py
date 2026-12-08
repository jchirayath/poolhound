"""The filter pump's speed: shown, not set, on this PDA panel.

pump_rpm was read-only until 2026-11-11, became a setpoint that day, and was
made read-only again the same night when it was driven for real: AqualinkD
answered the RPM route with 200, logged "Can only change pump RPM with an
extended device id", and the pump stayed at 2500. A PDA panel offers no
extended device id (Help's danger box records the 0x41 attempt). So the speed
is in the vocabulary for READING -- its card, its unit, its value in
/api/health -- and every way of setting it is refused or not offered. Each
case below is one of those, or a way the reading could still go wrong.
"""
import datetime as dt
import os
import shutil
import tempfile

from .selftest import check, skipped

DEV = "Filter_Pump/RPM"


def _refused(C, *args):
    try:
        C.validate(C.new_command(*args))
        return False
    except C.Refused:
        return True


def t_pump_speed_is_shown_not_set_on_a_pda_panel():
    print("\n  pump speed — in the vocabulary to be read, refused to be set")
    from . import commands as C
    check("a speed in AqualinkD's own range is refused",
          _refused(C, "setpoint", DEV, 2500, "someone"), True)
    try:
        C.validate(C.new_command("setpoint", DEV, 2500, "someone"))
        why = ""
    except C.Refused as e:
        why = str(e)
    check("and the refusal says why, not just no", "extended device id" in why, True)
    sp = C.catalogue()["setpoints"].get(DEV) or {}
    check("the catalogue still carries it, in RPM, marked read-only",
          (sp.get("unit"), bool(sp.get("read_only"))), (" RPM", True))
    check("an audit row from before still reads as a sentence",
          C.describe(C.from_detail(DEV, "setpoint=2500")), "Pump speed to 2500")


def t_the_agent_refuses_pump_speed_before_aqualinkd_hears_it():
    print("\n  pump speed — the Pi refuses it before AqualinkD can answer 200 to it")
    from . import agent as A, commands as C
    sent = []
    real = A.aq_set
    d = tempfile.mkdtemp(prefix="poolhound-rpm-")
    cmd = {"id": "ab" * 8, "action": "setpoint", "device": DEV, "value": 2500,
           "by": "someone", "issued": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+00:00")}
    try:
        A.aq_set = lambda device, value, timeout=20: (sent.append((device, value)) or (200, "Ok"))
        try:
            A.execute(cmd, A.Guard(path=os.path.join(d, "guard.json")))
            refused = False
        except C.Refused:
            refused = True
    finally:
        A.aq_set = real
        shutil.rmtree(d, ignore_errors=True)
    check("refused by the agent", refused, True)
    check("and nothing reached AqualinkD", sent, [])


def t_a_stopped_pump_is_not_a_speed():
    print("\n  pump speed — the 0 a stopped pump reports is not a speed")
    from . import commands as C
    check("0.0 reads as no reading", C.setpoint_value(DEV, {"pump_rpm": "0.0"}), "")
    check("the latched speed of a pump that is off is shown",
          C.setpoint_value(DEV, {"pump": "0", "pump_rpm": "2800.0"}), "2800.0")
    check("other setpoints keep their 0",
          C.setpoint_value("SWG/Percent", {"swg_pct": "0"}), "0")


def t_pump_speed_is_measured_not_watched():
    print("\n  pump speed — a speed the panel changes by itself is not an event")
    from . import agent as A
    check("pump_rpm is not watched as panel state", "pump_rpm" in A.watched_columns(), False)
    check("it stays a measurement", "pump_rpm" in A.MEASURED_COLUMNS, True)
    check("the other setpoints are still watched", "swg_pct" in A.watched_columns(), True)


def t_pump_speed_is_not_offered_to_schedules_or_scenes():
    print("\n  pump speed — not offered where it would be set later, by nobody watching")
    from . import scenes as SC, schedule as S, schedule_ui as UI, scenes_ui as SUI
    from .checks_sync import _Machine
    check("the app's schedule form does not offer it",
          any(c[0] == f"setpoint|{DEV}" for c in UI._choices({})), False)
    check("nor its scene editor", f'data-device="{DEV}"' in SUI._rows({}), False)
    _, err = SC.clean({"name": "x", "steps": [
        {"action": "set", "device": "Filter_Pump", "value": 1},
        {"action": "setpoint", "device": DEV, "value": 2200}]})
    check("a scene saved with it anyway is refused at the form", bool(err), True)
    m = _Machine("rpm-sched")
    try:
        with m:
            _, err = S.create({"action": "setpoint", "device": DEV, "value": 2200,
                               "repeat": "daily", "time": "07:00"}, "door:pool.html", {})
            check("and so is a schedule", bool(err), True)
    finally:
        m.gone()


def t_poolhound_local_cannot_set_pump_speed_either():
    print("\n  pump speed — poolhound local's Set is refused at the Pi, nothing pressed")
    from .checks_sync import _Machine, _runner
    m = _Machine("rpm-local")
    try:
        with m:
            r, calls = _runner()
            cmd, err = r.local_setpoint({"device": DEV, "value": 2400})
            check("refused at once", (cmd, bool(err)), (None, True))
            check("and nothing was pressed", calls, [])
    finally:
        m.gone()


def t_the_card_says_where_the_pump_is():
    print("\n  pump speed — the card shows the current speed, and no Set")
    import re
    from . import panels, render
    real = panels.rows
    recent = dt.datetime.now().astimezone().strftime("%Y-%m-%dT%H:%M:%S%z")
    panels.rows = lambda name, *a, **k: (
        [{"ts": recent, "pump": "1", "pump_rpm": "2500.0"}] if name == "samples.csv"
        else real(name, *a, **k))
    try:
        built = panels.control_panel()
    finally:
        panels.rows = real
    m = re.search(r'<div class="ctl set" data-device="Filter_Pump/RPM".*?(?=<div class="ctl |\Z)',
                  built, re.S)
    card = m.group(0) if m else ""
    check("printed as a speed, not a raw reading",
          ("now 2500 RPM" in card, "now 2500.0" in card), (True, False))
    check("the card carries its unit for the live repaint", 'data-unit=" RPM"' in card, True)
    check("no box and no Set, and it says why",
          ("ctl-setpoint" in card, "ctl-val" in card, "Shown, not set" in card),
          (False, False, True))
    check("and the 20 s health poll repaints the cards, not only a pending press",
          "if (window.paintControls) window.paintControls(j);" in render.TEMPLATE, True)


def _local_page():
    """The page, or None where deploy/ is not in the tree -- the image carries
    no deploy/, and an absent page is "not here", never an empty one."""
    from . import config
    p = os.path.join(config.root(), "deploy", "poolhound-local.html")
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return f.read()


def t_poolhound_local_shows_the_speed_and_offers_no_set():
    print("\n  pump speed — poolhound local: the reading, the reason, no Set")
    page = _local_page()
    if page is None:
        skipped("poolhound local shows the speed read-only", "deploy/ is not in this tree")
        return
    check("its Set form is hidden for a read-only setpoint, and the reason shown",
          ("f.hidden = !sp || !!sp.read_only;" in page, 'id="speed-ro"' in page), (True, True))
    check("and hidden means hidden: .frm's display:grid outranked the attribute",
          "[hidden]{display:none!important}" in page, True)
    check("its schedule form skips a read-only setpoint",
          "indexOf(dev) >= 0 || cat.setpoints[dev].read_only) return;" in page, True)
    check("and so does its scene editor", "if (sp.read_only) return;" in page, True)
    check("the speed is still read from the panel",
          "cell(host, 'pump speed'" in page, True)
