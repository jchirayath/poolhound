"""Scenes: several controls in one tap, and every way that could go wrong.

A scene is presses made for somebody, so each case is a press made wrongly:
in an order that starts a heater before its pump, carrying on after a step
was refused, switching the pump off when a spa session ends, or saved in a
shape the agent would refuse at the moment it matters.
"""
import os
import shutil
import tempfile

from ..selftest import check


def _box():
    from .. import config, render
    d = tempfile.mkdtemp(prefix="poolhound-scenes-")
    prev = (os.environ.get("POOLHOUND_DATA"), render.DATA)
    os.environ["POOLHOUND_DATA"] = d
    render.DATA = d
    shutil.copy(os.path.join(config.root(), "config", "config.example.toml"),
                os.path.join(d, "config.toml"))
    return d, prev


def _unbox(d, prev):
    from .. import render
    render.DATA = prev[1]
    if prev[0] is None:
        os.environ.pop("POOLHOUND_DATA", None)
    else:
        os.environ["POOLHOUND_DATA"] = prev[0]
    shutil.rmtree(d, ignore_errors=True)


def t_a_scene_runs_in_the_safe_order_whatever_order_it_was_saved_in():
    print("\n  scenes — pump first, temperature before heater, offs before ons")
    from .. import scenes as SC
    scene, err = SC.clean({"name": "Spa", "steps": [
        {"action": "heat", "device": "Spa_Heater", "value": 1},
        {"action": "setpoint", "device": "Spa_Heater", "value": 102},
        {"action": "set", "device": "Spa", "value": 1},
        {"action": "set", "device": "Aux_1", "value": 0},
        {"action": "set", "device": "Filter_Pump", "value": 1}]})
    check("saved heater-first, it runs pump first",
          [(s["action"], s["device"]) for s in scene["steps"]],
          [("set", "Aux_1"), ("set", "Filter_Pump"), ("set", "Spa"),
           ("setpoint", "Spa_Heater"), ("heat", "Spa_Heater")])
    down, _ = SC.clean({"name": "Down", "steps": [
        {"action": "set", "device": "Filter_Pump", "value": 0},
        {"action": "heat", "device": "Pool_Heater", "value": 0},
        {"action": "set", "device": "Aux_2", "value": 0}]})
    check("switching off: the heater first, the pump last",
          [s["device"] for s in down["steps"]], ["Pool_Heater", "Aux_2", "Filter_Pump"])


def t_a_scene_is_refused_when_it_is_saved_not_when_it_runs():
    print("\n  scenes — what the agent would refuse is refused at the form")
    from .. import scenes as SC
    def why(body):
        return SC.clean(body)[1] or ""
    check("a heater that is not one", "not a heater" in why(
        {"name": "x", "steps": [{"action": "heat", "device": "Spa", "value": 1}]}), True)
    check("a temperature out of range", "accepts" in why(
        {"name": "x", "steps": [{"action": "setpoint", "device": "Spa_Heater", "value": 140}]}), True)
    check("the same control twice", "twice" in why(
        {"name": "x", "steps": [{"action": "set", "device": "Spa", "value": 1},
                                {"action": "set", "device": "Spa", "value": 0}]}), True)
    check("a heater's temperature and its switch are not twice",
          why({"name": "x", "steps": [{"action": "setpoint", "device": "Spa_Heater", "value": 100},
                                      {"action": "heat", "device": "Spa_Heater", "value": 1}]}), "")
    check("an action that is not a press", "each step" in why(
        {"name": "x", "steps": [{"action": "all_off"}]}), True)
    check("no name", "name" in why({"name": " ", "steps": [{"action": "set", "device": "Spa", "value": 1}]}), True)
    check("more steps than a scene holds", "limit" in why(
        {"name": "x", "steps": [{"action": "set", "device": "Spa", "value": 1}] * (SC.STEPS_MAX + 1)}), True)


def t_then_off_after_leaves_the_pump_to_the_panel():
    print("\n  scenes — a spa session ending does not cut short the day's filtering")
    from .. import scenes as SC
    spa = SC.templates()[0]
    check("the spa and its heater are switched off afterwards, the pump is not",
          SC.off_steps(SC.clean(spa)[0]["steps"]), ["Spa", "Spa_Heater"])
    check("so a scene of only the pump has nothing to switch off afterwards",
          "nothing to switch off" in (SC.clean({"name": "p", "off_after_h": 2, "steps": [
              {"action": "set", "device": "Filter_Pump", "value": 1}]})[1] or ""), True)


def t_a_scene_stops_at_the_first_step_refused():
    print("\n  scenes — a refused pump means the heater is never asked")
    from .. import config, scenes as SC, server
    d, prev = _box()
    real = server.command
    pressed = []
    try:
        cfg = config.load()
        row, _ = SC.save(SC.templates()[0], "someone@example.com", cfg)

        def fake(data, cfg, who):
            if data.get("action") == "scene":
                return real(data, cfg, who)
            pressed.append(data["device"])
            if data["device"] == "Spa":
                return {"what": "Spa on", "result": {"ok": False, "refused": "cooldown"}}, None
            return {"what": data["device"], "result": {"ok": True}, "pending": False}, None
        server.command = fake
        r, err = server.run_scene({"action": "scene", "device": row["id"]}, cfg, "someone@example.com")
        check("it pressed the pump, then the spa, and stopped there", pressed, ["Filter_Pump", "Spa"])
        check("and says where, and why", (r["result"]["ok"], "cooldown" in r["result"]["error"]), (False, True))
        pressed.clear()
        server.command = lambda data, cfg, who: (real(data, cfg, who) if data.get("action") == "scene"
                                                else (pressed.append(data["device"]) or
                                                      ({"what": data["device"], "result": {"ok": True}}, None)))
        r, _ = server.run_scene({"action": "scene", "device": row["id"]}, cfg, "someone@example.com")
        check("all the way through when nothing is refused",
              pressed, ["Filter_Pump", "Spa", "Spa_Heater", "Spa_Heater"])
        check("an unknown scene is refused, not run",
              server.run_scene({"device": "nope"}, cfg, "x")[1] is not None, True)
    finally:
        server.command = real
        _unbox(d, prev)


def t_a_scene_can_be_scheduled_and_is_named_by_its_name():
    print("\n  scenes — scheduled like any command, and said in words")
    from .. import config, scenes as SC, schedule as S
    d, prev = _box()
    try:
        cfg = config.load()
        row, _ = SC.save(SC.templates()[3], "someone@example.com", cfg)
        sch, err = S.create({"action": "scene", "device": row["id"], "repeat": "daily",
                             "time": "19:00"}, "someone@example.com", cfg, data=d)
        check("a daily scene is scheduled", (err, S._what(sch)),
              (None, "scene " + SC.templates()[3]["name"]))
        check("a scene carries its own off-after, so a schedule's is refused",
              S.create({"action": "scene", "device": row["id"], "repeat": "daily", "time": "19:00",
                        "off_after_h": 2}, "x", cfg, data=d)[1] is not None, True)
        SC.delete({"id": row["id"]}, "x", cfg)
        check("deleted, the schedule says so rather than guessing",
              S._what(sch), "a scene that has since been deleted")
    finally:
        _unbox(d, prev)


def t_stop_undoes_what_the_scene_switched_on_heaters_first_pump_last():
    print("\n  scenes — Stop: the heater off first, the pump off last, nothing switched on")
    from .. import commands as C, scenes as SC
    spa, _ = SC.clean(SC.templates()[0])
    check("the spa session stops heater, spa, then pump -- the temperature left alone",
          [(s["action"], s["device"], s["value"]) for s in SC.stop_steps(spa["steps"])],
          [("heat", "Spa_Heater", 0), ("set", "Spa", 0), ("set", "Filter_Pump", 0)])
    mixed, _ = SC.clean({"name": "m", "steps": [
        {"action": "set", "device": "Aux_1", "value": 0},
        {"action": "set", "device": "Aux_2", "value": 1},
        {"action": "setpoint", "device": "Pool_Heater", "value": 84}]})
    check("a step that switched something off is not undone into an on",
          [s["device"] for s in SC.stop_steps(mixed["steps"])], ["Aux_2"])
    check("every step Stop sends is an off",
          all(C.is_off(s) for s in SC.stop_steps(spa["steps"])), True)


def t_stop_carries_on_past_a_refusal_but_never_stops_the_pump_under_a_burner():
    print("\n  scenes — Stop holds the pump while a heater it asked to stop is still on")
    from .. import scenes as SC
    spa, _ = SC.clean(SC.templates()[0])
    pressed = []

    def heater_refused(off):
        pressed.append(off["device"])
        return (False, "cooldown") if off["device"] == "Spa_Heater" else (True, None)
    done, failed = SC.run_stop(spa, heater_refused)
    check("the spa still went off, the pump was never asked", pressed, ["Spa_Heater", "Spa"])
    check("and both are reported, the pump with why",
          [(o["device"], w) for o, w in failed],
          [("Spa_Heater", "cooldown"), ("Filter_Pump", SC.HELD)])
    pressed.clear()

    def spa_refused(off):
        pressed.append(off["device"])
        return (False, "busy") if off["device"] == "Spa" else (True, None)
    done, failed = SC.run_stop(spa, spa_refused)
    check("a refused switch that is not a heater does not hold the pump",
          (pressed, [o["device"] for o in done]),
          (["Spa_Heater", "Spa", "Filter_Pump"], ["Spa_Heater", "Filter_Pump"]))


def t_the_server_stops_a_scene_through_the_one_command_path():
    print("\n  scenes — Stop is ordinary offs, through server.command(), audited")
    from .. import config, scenes as SC, server
    d, prev = _box()
    real = server.command
    pressed = []
    try:
        cfg = config.load()
        row, _ = SC.save(SC.templates()[0], "someone@example.com", cfg)
        server.command = lambda data, cfg, who: (
            real(data, cfg, who) if data.get("action") in ("scene", "scene_stop")
            else (pressed.append((data["action"], data["device"], data["value"])) or
                  ({"what": data["device"], "result": {"ok": True}}, None)))
        r, err = server.command({"action": "scene_stop", "device": row["id"]}, cfg,
                                "someone@example.com")
        check("each off sent as its own command, in the safe order", pressed,
              [("heat", "Spa_Heater", 0), ("set", "Spa", 0), ("set", "Filter_Pump", 0)])
        check("and the answer is ok, in a scene's shape",
              (err, r["result"]["ok"], len(r["ran"])), (None, True, 3))
        check("an unknown scene is refused, nothing sent",
              server.stop_scene({"device": "nope"}, cfg, "x")[1] is not None, True)
        off_only, _ = SC.save({"name": "Lights off", "steps": [
            {"action": "set", "device": "Aux_1", "value": 0}]}, "x", cfg)
        check("a scene that switches nothing on has nothing to stop",
              "nothing to stop" in (server.stop_scene({"device": off_only["id"]}, cfg, "x")[1] or ""),
              True)
        check("Stop is not held back by the write budget, as no off is",
              server.exempt_from_write_limit("/api/control", {"action": "scene_stop", "device": "x"}),
              True)
    finally:
        server.command = real
        _unbox(d, prev)


def t_the_pi_stops_a_scene_with_the_same_rule():
    print("\n  scenes — poolhound local's Stop runs on the Pi, by scenes.run_stop")
    from .. import agent, commands as C, config, pirunner, scenes as SC
    d, prev = _box()
    sent = []
    try:
        row, _ = SC.save(SC.templates()[0], "someone@example.com", config.load())

        def execute(cmd, guard):
            sent.append((cmd["action"], cmd["device"], cmd["value"]))
            if cmd["device"] == "Spa_Heater":
                raise C.Refused("cooldown")
            return {"ok": True}
        r = pirunner.Runner(execute, None, lambda: {}, log=lambda *a: None,
                            sleep=lambda s: None)
        out, err = r.edit("scene/stop", {"id": row["id"]})
        check("the heater was refused, the spa went off, the pump was held",
              sent, [("heat", "Spa_Heater", 0), ("set", "Spa", 0)])
        check("and it says so", (err, out["ok"], "left running" in out["error"]),
              (None, False, True))
        check("poolhound local may ask for it", "scene/stop" in agent.LOCAL_EDITS, True)
    finally:
        _unbox(d, prev)


def t_run_turns_into_stop_while_the_panel_reports_the_scene_on():
    print("\n  scenes — one button: Stop while the panel reports the scene on, Run otherwise")
    import datetime as dt
    from .. import scenes as SC, schedule as S
    spa, _ = SC.clean(SC.templates()[0])
    now = dt.datetime(2026, 12, 7, 22, tzinfo=dt.timezone.utc)
    def at(mins_ago, **cols):
        return [(now - dt.timedelta(minutes=mins_ago), {k: str(v) for k, v in cols.items()})]
    all_on = dict(pump=1, spa=1, spa_heat=1)
    check("everything it switches on reads on: running",
          SC.running(spa, at(2, **all_on), now), True)
    check("its own off-after has stopped the spa and heater, the pump runs on: not running",
          SC.running(spa, at(2, pump=1, spa=0, spa_heat=0), now), False)
    check("all off: not running", SC.running(spa, at(2, pump=0, spa=0, spa_heat=0), now), False)
    check("a reading older than the freshness limit says nothing",
          SC.running(spa, at(S.SAMPLE_FRESH_S // 60 + 1, **all_on), now), None)
    check("no reading says nothing", SC.running(spa, [], now), None)
    check("circuits the panel reports no state for say nothing",
          SC.running({"steps": [{"action": "set", "device": "Aux_4", "value": 1}]},
                     at(2, **all_on), now), None)
    check("a scene that only switches things off is never running",
          SC.running({"steps": [{"action": "set", "device": "Aux_1", "value": 0}]},
                     at(2, pool_light=0), now), None)


# ------------------------------------------------------------------ breakers
def _live(rel, needle, replacement):
    from .structure import _break_live_code
    mod = "poolhound." + rel.rsplit("/", 1)[-1][:-3]
    return lambda: _break_live_code(rel, mod, needle, replacement)


def t_poolhound_local_switches_everything_off():
    print("\n  scenes — poolhound local's Everything off is the app's all_off, and stops a scene")
    from .. import agent, pirunner
    d, prev = _box()
    sent = []
    try:
        def execute(cmd, guard):
            sent.append((cmd["action"], cmd["by"]))
            return {"ok": True}
        r = pirunner.Runner(execute, None, lambda: {}, log=lambda *a: None,
                            sleep=lambda s: None)
        epoch = r.epoch
        cmd = r.local_all_off()
        check("it is the app's all_off, by the page's door",
              (cmd["action"], cmd["by"]), ("all_off", pirunner.LOCAL_DOOR))
        check("a scene under way sends no further ON from the moment it is asked",
              r._cancelled({"action": "set", "device": "Spa", "value": 1}, epoch), True)
        check("but an off already under way still goes",
              r._cancelled({"action": "set", "device": "Spa", "value": 0}, epoch), False)
        r.run_command(cmd, cmd["by"])
        check("and it is pressed as one all_off", sent, [("all_off", pirunner.LOCAL_DOOR)])
        check("poolhound local may ask for it", "all_off" in agent.LOCAL_EDITS, True)
        check("with a slot of its own, never the scene's",
              agent._LOCAL_ALL_OFF is not agent._LOCAL_SCENE, True)
    finally:
        _unbox(d, prev)

    # THROUGH THE AGENT'S OWN ROUTE, while a scene holds the scene slot: an
    # off that queued behind the scene it should stop would answer 409 here.
    import threading
    import time
    from .review_pi import _raw
    ran = threading.Event()

    class Runner:
        def local_all_off(self):
            return {"action": "all_off", "device": None, "value": None, "by": pirunner.LOCAL_DOOR}

        def run_command(self, cmd, by=None, **kw):
            ran.set()
            return {"ok": True}
    srv = _fresh(agent, Runner)
    req = (b"POST /local/all_off HTTP/1.0\r\nHost: 127.0.0.1\r\n"
           b"Content-Type: application/json\r\nX-Poolhound-Local: 1\r\n"
           b"Content-Length: 2\r\n\r\n{}")
    agent._LOCAL_SCENE.acquire()
    try:
        check("the agent starts it while a scene is running", _raw(srv, req), 202)
        check("and runs it", ran.wait(5), True)
    finally:
        agent._LOCAL_SCENE.release()
        for _ in range(50):              # the thread gives the slot back
            if agent._LOCAL_ALL_OFF.acquire(blocking=False):
                agent._LOCAL_ALL_OFF.release()
                break
            time.sleep(0.02)
        srv.server_close()
    srv = _fresh(agent, Runner)
    try:
        check("without our header it is refused, as every local edit is",
              _raw(srv, req.replace(b"X-Poolhound-Local: 1\r\n", b"")), 403)
    finally:
        srv.server_close()


def t_poolhound_local_presses_a_circuit_as_the_app_does():
    print("\n  scenes — poolhound local's On/Off goes through the Pi: the Guard, off after, read-back")
    from .. import agent, commands as C, pirunner, schedule as S
    d, prev = _box()
    try:
        r = pirunner.Runner(lambda c, g: {"ok": True}, None, lambda: {},
                            log=lambda *a: None, sleep=lambda s: None)
        cmd, err = r.local_press({"device": "Pool_Heater", "value": 1})
        check("a heater's On is the app's heat, by the page's door",
              (err, cmd["action"], cmd["device"], cmd["value"], cmd["by"]),
              (None, "heat", "Pool_Heater", 1, pirunner.LOCAL_DOOR))
        check("carrying the app's own off after for it",
              cmd.get("off_after_h"), S.auto_off_hours({})["Pool_Heater"])
        cmd, _ = r.local_press({"device": "Aux_1", "value": 0})
        check("an Off carries none", (cmd["action"], "off_after_h" in cmd), ("set", False))
        check("the solar valve is the panel's: pressed at AqualinkD, as before",
              r.local_press({"device": "Extra_Aux", "value": 1}), (None, None))

        class Cooling:
            def check(self, cmd, heating=False):
                raise C.Refused("Pool_Heater was switched 40s ago; wait 260s")
        r.guard = Cooling()
        cmd, err = r.local_press({"device": "Pool_Heater", "value": 1})
        check("the heater's cooldown is said at once, nothing pressed",
              (cmd, "wait" in (err or "")), (None, True))
        check("poolhound local may ask for it", "press" in agent.LOCAL_EDITS, True)
    finally:
        _unbox(d, prev)

    # Through the agent's route: started, the solar valve sent back to the
    # page, and refused without our header.
    from .review_pi import _raw

    class Runner:
        def local_press(self, body):
            if body.get("device") == "Extra_Aux":
                return None, None
            return {"action": "set", "device": body["device"], "value": 1,
                    "by": pirunner.LOCAL_DOOR}, None

        def run_command(self, cmd, by=None, **kw):
            return {"ok": True}

    def req(dev):
        b = ('{"device": "%s", "value": 1}' % dev).encode()
        return (b"POST /local/press HTTP/1.0\r\nHost: 127.0.0.1\r\n"
                b"Content-Type: application/json\r\nX-Poolhound-Local: 1\r\n"
                b"Content-Length: " + str(len(b)).encode() + b"\r\n\r\n" + b)
    for want, raw, label in ((202, req("Aux_1"), "a circuit's press is started"),
                             (422, req("Extra_Aux"), "the solar valve is handed back to the page"),
                             (403, req("Aux_1").replace(b"X-Poolhound-Local: 1\r\n", b""),
                              "without our header it is refused")):
        srv = _fresh(agent, Runner)
        try:
            check(label, _raw(srv, raw), want)
        finally:
            srv.server_close()


def t_an_off_that_did_not_take_is_said_and_tried_again():
    print("\n  scenes — a person's Off that fails on the Pi is an alert and a retried automatic off")
    import datetime as dt
    from .. import access, pirunner, schedule as S
    d, prev = _box()
    try:
        now = dt.datetime(2026, 12, 7, 22, tzinfo=dt.timezone.utc)
        off = {"action": "heat", "device": "Pool_Heater", "value": 0}
        check("a heater's Off from poolhound local that failed is recorded",
              S.failed_off(off, pirunner.LOCAL_DOOR, "HTTP 500", data=d, now=now), True)
        st = S._load(d, now)
        check("as a retried automatic off",
              [(o["device"], o["cause"]) for o in st["autooffs"]], [("Pool_Heater", "press")])
        row = st["history"][0]
        check("and a serious row the server will send",
              (row["severity"], row["alerted"]), (S.SEVERE, False))
        title, _, sev, urgent = S.alert_text(row)
        check("worded as the urgent one", (title.startswith("Not switched off"), urgent),
              (True, True))
        S.failed_off(off, pirunner.LOCAL_DOOR, "again", data=d, now=now)
        check("a second failure adds no second retry",
              len(S._load(d, now)["autooffs"]), 1)
        check("an ON that failed is not an off",
              S.failed_off({"action": "set", "device": "Aux_1", "value": 1}, "x", "e",
                           data=d, now=now), False)
        check("the scheduler's own is left to tick()",
              S.failed_off(off, access.SCHEDULER, "e", data=d, now=now), False)
        S.failed_off({"action": "all_off", "device": None, "value": None},
                     pirunner.LOCAL_DOOR, "could not switch off: Spa, Aux_4",
                     failed=["Spa", "Aux_4"], data=d, now=now)
        check("Everything off retries each circuit it failed that reports a state",
              sorted(o["device"] for o in S._load(d, now)["autooffs"]), ["Pool_Heater", "Spa"])
        check("the retry survives the hand-over between machines",
              S.clean_autooff(S._load(d, now)["autooffs"][0], now) is not None, True)
    finally:
        _unbox(d, prev)

    # Through run_command, the path every Pi press takes.
    d, prev = _box()
    try:
        r = pirunner.Runner(lambda c, g: {"ok": False, "detail": "500 Error"}, None,
                            lambda: {}, log=lambda *a: None, sleep=lambda s: None)
        r.run_command({"id": "x", "action": "set", "device": "Spa", "value": 0,
                       "by": pirunner.LOCAL_DOOR}, pirunner.LOCAL_DOOR)
        st = S._load(None, S.utcnow())
        check("run_command records a failed Off",
              ([o["device"] for o in st["autooffs"]], st["history"][0]["severity"]),
              (["Spa"], S.SEVERE))
        check("and wakes the sync, so the server hears of it", r.wake.is_set(), True)
    finally:
        _unbox(d, prev)


def _fresh(agent, runner_cls):
    port = agent.CLAIM_PORT
    agent.CLAIM_PORT = 0
    try:
        return agent.claim_server(agent.Claims(), runner=runner_cls())
    finally:
        agent.CLAIM_PORT = port


def t_a_scenes_stop_can_be_scheduled_and_is_an_off():
    """"Spa at seven, stopped at nine." A scene's Stop, pressed later.

    It is an OFF in every way the scheduler distinguishes the two: found late
    it is still run (a spa left heating because the server was down at nine is
    the failure this guards), and a stop that did not take leaves its heaters
    and circuits retried as automatic offs until the panel agrees -- never the
    pump, which retried alone could be stopped under a burner whose off also
    failed. Refused at the form for a scene with nothing to stop, and for an
    off-after, which an off cannot have.
    """
    print("\n  scenes — a scene's Stop, scheduled: late is still run, failed is retried")
    from .. import config, pirunner, scenes as SC, schedule as S, commands as C
    from .schedule import _Notes, _Rec, _get, _put, _sched, _u
    d, prev = _box()
    try:
        cfg = config.load()
        spa, _ = SC.save(SC.templates()[0], "someone@example.com", cfg)
        name = SC.templates()[0]["name"]
        sch, err = S.create({"action": "scene_stop", "device": spa["id"], "repeat": "daily",
                             "time": "21:00"}, "someone@example.com", cfg, data=d)
        check("a daily scene stop is scheduled, and named in words",
              (err, sch and sch["action"], S._what(sch or {})),
              (None, "scene_stop", "stop scene " + name))
        check("an off-after is refused: a stop has nothing to switch off after",
              S.create({"action": "scene_stop", "device": spa["id"], "repeat": "daily",
                        "time": "21:00", "off_after_h": 2}, "x", cfg, data=d)[1] is not None, True)
        off_only, _ = SC.save({"name": "Lights off", "steps": [
            {"action": "set", "device": "Aux_1", "value": 0}]}, "x", cfg)
        check("a scene that switches nothing on has nothing to stop",
              "nothing to stop" in (S.create({"action": "scene_stop", "device": off_only["id"],
                                              "repeat": "daily", "time": "21:00"},
                                             "x", cfg, data=d)[1] or ""), True)
        check("it survives the trip to the other machine",
              (S.clean_synced(sch, cfg) or {}).get("action"), "scene_stop")
        check("and is an off to the scheduler, a scene's start is not",
              (S.stops({"action": "scene_stop"}), S.stops({"action": "scene"})), (True, False))

        late = _u(2026, 10, 10, 6)                  # 23:00 PDT, two hours past 21:00
        _put(d, {"schedules": [_sched(action="scene", device=spa["id"], value=None,
                                      time="19:00", id="start1"),
                               _sched(action="scene_stop", device=spa["id"], value=None,
                                      time="21:00", id="stop1")]})
        rec = _Rec()
        S.tick(cfg=cfg, now=late, data=d, issue=rec, notify=_Notes(), samples=[])
        check("found two hours late, the stop is still sent and the start is not",
              [(c["action"], c["device"]) for c in rec.calls], [("scene_stop", spa["id"])])
        hist = {h["ref"]: h for h in _get(d, late)["history"] if h.get("outcome") == "missed"}
        check("and both are reported missed, the stop seriously",
              (hist["stop1"]["severity"], hist["start1"]["severity"]), (S.SEVERE, "info"))

        _put(d, {"schedules": [_sched(action="scene_stop", device=spa["id"], value=None,
                                      time="21:00", id="stop2")]})
        on_time = _u(2026, 10, 10, 4, 0, 30)        # 21:00:30 PDT
        S.tick(cfg=cfg, now=on_time, data=d,
               issue=_Rec(answer={"result": {"ok": False, "error": "not stopped: cooldown"}}),
               notify=_Notes(), samples=[])
        st = _get(d, on_time)
        check("a stop that did not take leaves each off retried -- never the pump",
              sorted(o["device"] for o in st["autooffs"]), ["Spa", "Spa_Heater"])
        check("every retried command is an off",
              all(C.is_off(o["cmd"]) for o in st["autooffs"]), True)

        sent = []

        def execute(cmd, guard):
            sent.append((cmd["action"], cmd["device"], cmd["value"]))
            return {"ok": True}
        r = pirunner.Runner(execute, None, lambda: {}, log=lambda *a: None,
                            sleep=lambda s: None)
        out, err = r.issue({"action": "scene_stop", "device": spa["id"], "value": None},
                           "schedule", cfg)
        check("on the Pi it is the scene's own Stop: heater, spa, then pump",
              (err, sent), (None, [("heat", "Spa_Heater", 0), ("set", "Spa", 0),
                                   ("set", "Filter_Pump", 0)]))
    finally:
        _unbox(d, prev)


def t_a_scenes_time_window_is_made_and_cancelled_as_one():
    """"Every day 7 to 9", saved once from the scene's card.

    The start and the stop stay two schedules -- each keeps its own rules --
    tied by a shared `window` id, never by matching times. Cancelling either
    half removes both: a start left alone lights a spa nobody stops, a stop
    left alone stops one nobody started. The tie survives the trip to the
    other machine, or the Pi would hand back two loose halves.
    """
    print("\n  scenes — a time window: one save, one cancel, both halves")
    from .. import config, scenes as SC, schedule as S
    from .schedule import _get, _u
    d, prev = _box()
    try:
        cfg = config.load()
        spa, _ = SC.save(SC.templates()[0], "someone@example.com", cfg)
        now = _u(2026, 10, 10, 1)
        row, err = S.create({"action": "scene", "device": spa["id"], "repeat": "daily",
                             "time": "19:00", "until": "21:00"}, "a@example.com", cfg,
                            data=d, now=now)
        rows = _get(d, now)["schedules"]
        check("one save makes the start and the stop",
              (err, sorted((r["action"], r["time"]) for r in rows)),
              (None, [("scene", "19:00"), ("scene_stop", "21:00")]))
        check("tied by one window id, not by their times",
              len({r.get("window") for r in rows}) == 1 and bool(rows[0].get("window")), True)
        check("a repeating window that ends before it starts is refused",
              "same day" in (S.create({"action": "scene", "device": spa["id"], "repeat": "daily",
                                       "time": "22:00", "until": "01:00"}, "x", cfg,
                                      data=d, now=now)[1] or ""), True)
        once, _ = S.create({"action": "scene", "device": spa["id"], "repeat": "once",
                            "at": "2026-10-12T22:00", "until": "01:00"}, "x", cfg,
                           data=d, now=now)
        stop = [r for r in _get(d, now)["schedules"]
                if r.get("window") == once["window"] and r["action"] == "scene_stop"][0]
        check("a one-off window may run past midnight: it stops the next morning",
              S._parse(stop["at"]) - S._parse(once["at"]), __import__("datetime").timedelta(hours=3))
        check("the window survives the trip to the other machine",
              (S.clean_synced(rows[1], cfg) or {}).get("window"), rows[1]["window"])
        S.cancel({"id": row["id"]}, "a@example.com", cfg, data=d, now=now)
        left = [r for r in _get(d, now)["schedules"] if r.get("window") == row["window"]]
        check("cancelling the start cancels its stop with it", left, [])
        off_only, _ = SC.save({"name": "Lights off", "steps": [
            {"action": "set", "device": "Aux_1", "value": 0}]}, "x", cfg)
        check("a scene that switches nothing on cannot be given a stop time",
              "nothing to stop" in (S.create({"action": "scene", "device": off_only["id"],
                                              "repeat": "daily", "time": "19:00",
                                              "until": "21:00"}, "x", cfg, data=d,
                                             now=now)[1] or ""), True)
    finally:
        _unbox(d, prev)


def _register():
    from .structure import PROVES
    PROVES.extend([
        (t_a_scenes_time_window_is_made_and_cancelled_as_one,
         _live("poolhound/schedule.py",
               "                for p in partners:\n                    _remove(st, p, now, \"schedule\")\n",
               "                for p in []:\n                    _remove(st, p, now, \"schedule\")\n"),
         "cancelling a window's start leaving its stop behind"),
        (t_a_scenes_time_window_is_made_and_cancelled_as_one,
         _live("poolhound/schedule.py",
               '        out["window"] = win ',
               '        out["windowx"] = win '),
         "a window's tie dropped on the way to the other machine"),
        (t_a_scenes_stop_can_be_scheduled_and_is_an_off,
         _live("poolhound/schedule.py",
               'elif cmd["action"] in ("all_off", "scene_stop"):',
               'elif cmd["action"] in ("all_off",):'),
         "a scene's scheduled Stop dropped as missed when it was found late"),
        (t_a_scenes_stop_can_be_scheduled_and_is_an_off,
         _live("poolhound/schedule.py",
               'if o["device"] != SC.PUMP]',
               'if True]'),
         "a failed scheduled Stop retrying the pump on its own"),
        (t_stop_undoes_what_the_scene_switched_on_heaters_first_pump_last,
         _live("poolhound/scenes.py", "    return sorted(out, key=order_key)\n",
               "    return out\n"),
         "Stop switching the pump off before the heater it was circulating for"),
        (t_stop_carries_on_past_a_refusal_but_never_stops_the_pump_under_a_burner,
         _live("poolhound/scenes.py", 'if off["device"] == PUMP and burner:',
               'if False and burner:'),
         "the pump stopped under a heater whose off was refused"),
        (t_the_server_stops_a_scene_through_the_one_command_path,
         _live("poolhound/server.py",
               'if data.get("action") == "scene_stop":\n        return stop_scene(',
               'if False:\n        return stop_scene('),
         "/api/control no longer reaching Stop"),
        (t_the_pi_stops_a_scene_with_the_same_rule,
         _live("poolhound/pirunner.py", 'elif what == "scene/stop":',
               'elif what == "scene/stop-not":'),
         "poolhound local's Stop answered as no such action"),
        (t_run_turns_into_stop_while_the_panel_reports_the_scene_on,
         _live("poolhound/scenes.py", "    return not any(known)", "    return not all(known)"),
         "a scene called running while half of it was off"),
        (t_poolhound_local_switches_everything_off,
         _live("poolhound/pirunner.py",
               'LOCAL_DOOR))\n        self.everything_off()\n        return cmd',
               'LOCAL_DOOR))\n        return cmd'),
         "poolhound local's Everything off leaving a scene free to light the spa again"),
        (t_poolhound_local_presses_a_circuit_as_the_app_does,
         _live("poolhound/pirunner.py",
               "            if self.guard is not None:\n                self.guard.check(cmd)\n"
               "        except C.Refused as e:\n            return None, str(e)\n"
               "        return cmd, None\n\n    def local_all_off",
               "        except C.Refused as e:\n            return None, str(e)\n"
               "        return cmd, None\n\n    def local_all_off"),
         "a heater pressed from poolhound local past its short-cycling cooldown"),
        (t_an_off_that_did_not_take_is_said_and_tried_again,
         _live("poolhound/pirunner.py",
               '        if not result.get("ok") and not result.get("refused"):',
               '        if False:'),
         "a heater's Off from poolhound local that failed, told to nobody"),
    ])


_register()
