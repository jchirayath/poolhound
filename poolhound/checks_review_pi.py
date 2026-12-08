"""The Pi's half, reviewed: each case is one finding of the November 2026 review.

Every one of these read green before it was written. The interlocks were
deleted by systemd on every restart while the code that wrote them was
correct; a heater lit by mistake could not be switched off for five minutes;
"everything off" left both heaters enabled and let a scene carry on; the Pi
adopted whatever the server called an automatic off; a scheduled OFF found
late was dropped. Each case below is one of those, or a way its fix could go
wrong while looking right, and each has a breaker in _register() so it is
shown to fail.
"""
import json
import os
import re
import shutil
import socket
import tempfile
import threading
import time

from .selftest import check, skipped


def _tmp():
    return tempfile.mkdtemp(prefix="poolhound-review-pi-")


def _unit():
    """The agent's unit as {section: {key: value}}, or None outside a full tree."""
    from . import config
    from .checks_gates import _parse_unit
    p = os.path.join(config.root(), "deploy", "poolhound-agent.service")
    if not os.path.exists(p):
        return None
    return {sec: dict(kvs) for sec, kvs in _parse_unit(p).items()}


def _read(rel):
    from . import config
    p = os.path.join(config.root(), *rel.split("/"))
    if not os.path.exists(p):
        return None
    with open(p, encoding="utf-8") as f:
        return f.read()


def _refused(fn):
    from . import commands as C
    try:
        fn()
        return False
    except C.Refused:
        return True


# ------------------------------------------------------------------ 1, 18
def t_the_agent_unit_keeps_its_run_directory_across_a_restart():
    """RuntimeDirectoryPreserve defaults to `no`, which deletes /run/poolhound
    on every stop -- so guard.json and activity.json, which exist to survive a
    restart, were wiped by every restart, watchdog kill and deploy."""
    print("\n  review (Pi) — the unit keeps /run/poolhound through a restart")
    u = _unit()
    if u is None:
        skipped("the agent unit keeps its run directory", "deploy/ is not in this tree")
        return
    svc = u.get("Service", {})
    check("the unit has a runtime directory", svc.get("RuntimeDirectory"), "poolhound")
    check("and keeps it through a restart",
          svc.get("RuntimeDirectoryPreserve") in ("restart", "yes"), True)


def t_the_agent_unit_has_a_memory_ceiling():
    print("\n  review (Pi) — the agent cannot take the board's memory with it")
    u = _unit()
    if u is None:
        skipped("the agent unit has a memory ceiling", "deploy/ is not in this tree")
        return
    m = re.fullmatch(r"(\d+)([KMG])", u.get("Service", {}).get("MemoryMax", ""))
    check("MemoryMax is set, in K, M or G", bool(m), True)
    if m:
        mb = int(m.group(1)) * {"K": 1 / 1024, "M": 1, "G": 1024}[m.group(2)]
        check("and is a ceiling, not a starvation diet (64-512 MB)", 64 <= mb <= 512, True)


# ------------------------------------------------------------------ 2
def t_an_off_is_never_held_by_a_cooldown():
    print("\n  review (Pi) — a heater lit by mistake can be switched off at once")
    from . import agent as A, commands as C
    d = _tmp()
    try:
        g = A.Guard(path=os.path.join(d, "guard.json"))
        on = C.validate(C.new_command("heat", "Pool_Heater", 1, "someone"))
        g.check(on)
        g.record(on)
        off = C.validate(C.new_command("heat", "Pool_Heater", 0, "someone"))
        check("the heater switched straight off is allowed", _refused(lambda: g.check(off)), False)
        g.record(off)
        check("the same off sent again is a replay, and refused",
              _refused(lambda: g.check(off)), True)
        again = C.validate(C.new_command("heat", "Pool_Heater", 1, "someone"))
        check("and lighting it again at once is the short cycle, refused",
              _refused(lambda: g.check(again)), True)
        pump_off = C.validate(C.new_command("set", "Filter_Pump", 0, "someone"))
        g.recent = [time.time()] * C.RATE_LIMIT
        check("an off still counts against the rate limit",
              _refused(lambda: g.check(pump_off)), True)
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ 3
def _all_off(guard):
    from . import agent as A, commands as C
    sent = []
    real = A.aq_set
    A.aq_set = lambda device, value, timeout=20: (sent.append((device, value)) or (200, "Ok"))
    try:
        r = A.execute(C.new_command("all_off", by="someone"), guard)
    finally:
        A.aq_set = real
    return r, sent


def t_everything_off_switches_the_heaters_off_before_the_pump():
    print("\n  review (Pi) — everything off disables both heaters, pump last")
    from . import agent as A
    d = _tmp()
    try:
        r, sent = _all_off(A.Guard(path=os.path.join(d, "guard.json")))
        devs = [x[0] for x in sent]
        check("it reports done", r["ok"], True)
        check("both heaters' own switches are sent 0",
              [x for x in sent if x[0] in ("Pool_Heater", "Spa_Heater")],
              [("Pool_Heater", 0), ("Spa_Heater", 0)])
        check("before anything else", devs[:2], ["Pool_Heater", "Spa_Heater"])
        check("and the pump last", devs[-1], "Filter_Pump")
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_the_everything_off_dialog_describes_what_the_agent_does():
    """The Control tab's confirmation names what Everything off switches, in
    the agent's order. It used to be assembled from the switch cards on the
    page: it named salt cell boost, which is never switched off, left out both
    heaters, which go off first, and said the heaters were not changed."""
    print("\n  review (Pi) — the everything-off dialog says what the agent does")
    import html, re
    from . import agent as A, commands as C, panels
    d = _tmp()
    try:
        _r, sent = _all_off(A.Guard(path=os.path.join(d, "guard.json")))
    finally:
        shutil.rmtree(d, ignore_errors=True)
    said = C.all_off_summary()
    head = said.split("\n\n")[0].lower()
    # A name counts only standing alone in the list: "spa" inside "spa heater"
    # is not the spa.
    def at(dev, start=0):
        m = re.compile(r"(?<= )" + re.escape(C.label_for(dev).lower())
                       + r"(?=,| and | first| last)").search(head, start)
        return m.start() if m else -1
    named = [dev for dev, _v in sent]
    pos, missing = 0, []
    for dev in named:
        i = at(dev, pos)
        if i < 0:
            missing.append(dev)
        else:
            pos = i
    check("every device the agent switches off is named, in the agent's order",
          missing, [])
    check("a switch or heater the agent leaves alone is not said to go off",
          [dev for dev in (*C.HEATERS, *C.SWITCHES) if dev not in named and at(dev) >= 0], [])
    m = re.search(r'id="ctl-alloff"\s+data-confirm="([^"]*)"', panels.control_panel())
    check("and the Control tab's button carries those words",
          html.unescape(m.group(1)) if m else None, said)


def t_everything_off_holds_the_pump_in_its_cooldown():
    print("\n  review (Pi) — pump on, everything off, pump on again: refused")
    from . import agent as A, commands as C
    d = _tmp()
    try:
        g = A.Guard(path=os.path.join(d, "guard.json"))
        _all_off(g)
        for dev, action in (("Filter_Pump", "set"), ("Spa", "set"), ("Spa_Heater", "heat")):
            on = C.validate(C.new_command(action, dev, 1, "someone"))
            check(f"{dev} on straight after everything off is refused",
                  _refused(lambda: g.check(on)), True)
        check("an off is still allowed",
              _refused(lambda: g.check(C.validate(C.new_command("set", "Spa", 0, "x")))), False)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def _scene_runner(machine_dir, on_execute):
    """A Runner over a fake panel that records presses; `on_execute(cmd, r)`
    runs inside each press, which is where a test injects an all_off."""
    from . import commands as C, pirunner
    calls, state = [], {"pump": 0, "spa": 0, "spa_heat": 0, "pool_light": 0, "sheer": 0}
    box = {}

    def ex(cmd, guard):
        calls.append((cmd["action"], cmd.get("device"), cmd.get("value")))
        col = C.state_column(cmd.get("device"))
        if col and cmd["action"] in ("set", "heat"):
            state[col] = 1 if cmd.get("value") else 0
        on_execute(cmd, box["r"])
        return {"ok": True, "detail": "ok"}
    r = pirunner.Runner(ex, guard=None, read_sample=lambda: dict(state),
                        log=lambda *a: None, sleep=lambda s: None)
    box["r"] = r
    return r, calls


def t_everything_off_stops_a_scene_part_way():
    print("\n  review (Pi) — a scene half-way through cannot light the spa after everything off")
    from . import scenes as SC
    from .checks_sync import _Machine
    pi = _Machine("pi")
    try:
        with pi:
            def mid(cmd, r):
                if cmd.get("device") == "Filter_Pump" and cmd.get("value") == 1:
                    r.everything_off()        # the app's all_off, arriving now
            r, calls = _scene_runner(pi.dir, mid)
            row, err = SC.save({"name": "Spa", "steps": [
                {"action": "set", "device": "Filter_Pump", "value": 1},
                {"action": "set", "device": "Spa", "value": 1},
                {"action": "heat", "device": "Spa_Heater", "value": 1}]}, "door:pool.html", {})
            check("the scene saved", err, None)
            out = r.run_scene(row["id"], "door:pool.html")
            check("only the pump was pressed", [c[1] for c in calls], ["Filter_Pump"])
            check("and the scene says it stopped", out["ok"], False)
            check("an OFF after everything off still goes through",
                  r.run_command({"id": "a" * 16, "action": "set", "device": "Spa",
                                 "value": 0, "issued": _now()}, epoch=r.epoch - 1)
                  .get("refused"), None)
    finally:
        pi.gone()


def _now():
    import datetime as dt
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


# ------------------------------------------------------------------ 9
def t_the_runner_lock_is_not_held_through_a_sleep():
    print("\n  review (Pi) — a scene's waits do not hold up the command stream")
    from . import commands as C, pirunner
    held = []

    def sleep(_s):
        held.append(r.lock.locked())
    from .checks_sync import _Machine
    state = {"pump": 0}
    pi = _Machine("pi")
    try:
        with pi:
            r = pirunner.Runner(lambda cmd, g: (state.__setitem__("pump", 1) or {"ok": True}),
                                guard=None, read_sample=lambda: dict(state),
                                log=lambda *a: None, sleep=sleep)
            r.run_command(C.new_command("set", "Filter_Pump", 1, "schedule"), verify=True)
    finally:
        pi.gone()
    check("it waited (wake and settle)", len(held) >= 2, True)
    check("and never with the lock held", any(held), False)


# ------------------------------------------------------------------ 10
def t_the_guard_holds_its_own_lock():
    print("\n  review (Pi) — the Guard is safe from two threads")
    from . import agent as A, commands as C
    d = _tmp()
    try:
        g = A.Guard(path=os.path.join(d, "guard.json"))
        entered = []

        class Spy:
            def __enter__(self):
                entered.append(1)

            def __exit__(self, *a):
                return False
        g._lock = Spy()
        cmd = C.validate(C.new_command("set", "Aux_1", 1, "someone"))
        g.check(cmd)
        n = len(entered)
        g.record(cmd)
        check("check() takes the Guard's lock", n >= 1, True)
        check("and so does record()", len(entered) > n, True)
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ 4
def t_an_automatic_off_handed_over_must_be_an_off():
    print("\n  review (Pi) — the server cannot hand the Pi a heater-ON as an auto-off")
    import datetime as dt
    from . import schedule as S
    d = _tmp()
    now = dt.datetime(2026, 11, 13, 20, 0, tzinfo=dt.timezone.utc)
    due = S._iso(now + dt.timedelta(hours=1))
    try:
        evil = {"id": "evil0001", "device": "Pool_Heater", "due": due, "cause": "max-on",
                "cmd": {"action": "heat", "device": "Pool_Heater", "value": 1}}
        odd = {"id": "odd00001", "device": "Spa", "due": due, "cause": "because",
               "cmd": {"action": "set", "device": "Spa", "value": 0}}
        far = {"id": "far00001", "device": "Spa", "cause": "off-after",
               "due": S._iso(now + dt.timedelta(days=3)),
               "cmd": {"action": "set", "device": "Spa", "value": 0}}
        good = {"id": "good0001", "device": "Spa_Heater", "due": due, "cause": "off-after",
                "cmd": {"action": "heat", "device": "Spa_Heater", "value": "0"},
                "extra": "<script>"}
        S.adopt_autooffs([evil, odd, far, good, "not a dict"], data=d, now=now)
        offs = S._load(d, now)["autooffs"]
        check("only the genuine off is adopted", [o["id"] for o in offs], ["good0001"])
        check("rebuilt from the vocabulary, not copied",
              offs[0]["cmd"], {"action": "heat", "device": "Spa_Heater", "value": 0})
        check("with nothing it was not built with", "extra" in offs[0], False)
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_an_automatic_off_that_is_not_an_off_is_never_sent():
    print("\n  review (Pi) — whatever put it in the file, an auto-off that lights something is dropped")
    import datetime as dt
    from . import schedule as S
    from .checks_schedule import _Notes, _Rec, _put
    d = _tmp()
    now = dt.datetime(2026, 11, 13, 20, 0, tzinfo=dt.timezone.utc)
    try:
        _put(d, {"autooffs": [{"id": "bad00001", "device": "Pool_Heater",
                               "cmd": {"action": "heat", "device": "Pool_Heater", "value": 1},
                               "due": S._iso(now), "cause": "max-on", "attempts": 0}]})
        rec = _Rec()
        S.tick(cfg={}, now=now, data=d, issue=rec, notify=_Notes(), samples=[])
        check("nothing was sent", rec.calls, [])
        st = S._load(d, now)
        check("it is gone", st["autooffs"], [])
        check("and reported seriously",
              [(h["outcome"], h["severity"]) for h in st["history"]][:1],
              [("refused", S.SEVERE)])
    finally:
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ 5
def t_execute_sends_what_was_validated():
    print("\n  review (Pi) — what reaches AqualinkD is the validated value, not the raw one")
    from . import agent as A, commands as C
    sent = []
    real = A.aq_set
    d = _tmp()
    try:
        A.aq_set = lambda device, value, timeout=20: (sent.append((device, value)) or (200, "Ok"))
        g = A.Guard(path=os.path.join(d, "guard.json"))
        for dev, raw in (("Pool_Heater", " 90 "), ("Spa_Heater", "1e2"), ("Freeze_Protect", "3_8")):
            A.execute(C.new_command("setpoint", dev, raw, "someone"), g)
        A.execute(C.new_command("set", "Aux_1", True, "someone"), g)
    finally:
        A.aq_set = real
        shutil.rmtree(d, ignore_errors=True)
    check("each value arrives as the integer that was checked",
          [v for _, v in sent], [90, 100, 38, 1])
    check("and as an int, never the string", {type(v) for _, v in sent}, {int})


# ------------------------------------------------------------------ 6
def t_spa_and_pump_take_the_heaters_cooldown_while_it_is_enabled():
    print("\n  review (Pi) — toggling flow under an enabled heater is held like the heater")
    from . import agent as A, commands as C
    on = {"action": "set", "device": "Spa", "value": 1}
    heater = C.SETPOINTS["Spa_Heater"]["cooldown_s"]
    check("the spa's own cooldown when no heater is enabled",
          C.cooldown_for(on), C.SWITCHES["Spa"]["cooldown_s"])
    check("the heater's while one is", C.cooldown_for(on, heating=True), heater)
    check("a light is unaffected",
          C.cooldown_for({"action": "set", "device": "Aux_1", "value": 1}, heating=True),
          C.SWITCHES["Aux_1"]["cooldown_s"])
    d = _tmp()
    try:
        g = A.Guard(path=os.path.join(d, "guard.json"))
        g.last["Filter_Pump"] = time.time() - (C.SWITCHES["Filter_Pump"]["cooldown_s"] + 30)
        pump = C.validate(C.new_command("set", "Filter_Pump", 1, "someone"))
        check("past the pump's own cooldown it may start",
              _refused(lambda: g.check(pump)), False)
        check("but not while a heater is enabled", _refused(lambda: g.check(pump, heating=True)), True)
    finally:
        shutil.rmtree(d, ignore_errors=True)
    devs = lambda st: (lambda path: {"devices": [{"id": "Pool_Heater", "state": st},
                                                 {"id": "Spa_Heater", "state": "off"}]})
    check("the panel's word decides", (A.heater_enabled(devs("on")), A.heater_enabled(devs("off"))),
          (True, False))

    def unreadable(path):
        raise OSError("no panel")
    check("and an unreadable panel is the long cooldown", A.heater_enabled(unreadable), True)


# ------------------------------------------------------------------ 7, 11
def _claim_srv(claims=None):
    from . import agent as A
    prev = A.CLAIM_PORT
    A.CLAIM_PORT = 0
    try:
        return A.claim_server(claims or A.Claims())
    finally:
        A.CLAIM_PORT = prev


def _raw(srv, request, timeout=5):
    t = threading.Thread(target=srv.handle_request, daemon=True)
    t.start()
    s = socket.create_connection(("127.0.0.1", srv.server_address[1]), timeout=timeout)
    try:
        s.sendall(request)
        s.shutdown(socket.SHUT_WR)
        got = b""
        while True:
            chunk = s.recv(4096)
            if not chunk:
                break
            got += chunk
    finally:
        s.close()
    t.join(timeout)
    return int(got.split(b" ", 2)[1]) if got.startswith(b"HTTP/") else None


def _post(path, ctype, body, length=None):
    raw = body.encode()
    return (f"POST {path} HTTP/1.0\r\nHost: 127.0.0.1\r\nContent-Type: {ctype}\r\n"
            f"Content-Length: {len(raw) if length is None else length}\r\n\r\n").encode() + raw


def t_claims_are_bounded():
    print("\n  review (Pi) — a flood of claims cannot grow the agent's memory")
    from . import agent as A
    c = A.Claims(ttl=60)
    for i in range(500):
        c.add("door:pool.html", 1000 + i * 0.01)
    check(f"at most {A.Claims.MAX} are kept", len(c._claims) <= A.Claims.MAX, True)
    c.add("door:pool.html", 5000)
    check("and the expired ones go when a new one arrives", len(c._claims), 1)
    check("the newest still answers", c.take(5001), "door:pool.html")


def t_a_claim_must_be_json():
    print("\n  review (Pi) — a cross-site simple POST cannot claim a door")
    srv = _claim_srv()
    try:
        body = json.dumps({"door": "pool.html"})
        check("text/plain is refused", _raw(srv, _post("/claim", "text/plain", body)), 415)
        check("application/json is noted", _raw(srv, _post("/claim", "application/json", body)), 200)
    finally:
        srv.server_close()


def t_the_local_endpoint_cannot_be_held_open_or_read_to_eof():
    print("\n  review (Pi) — a negative length is refused, and an idle caller times out")
    srv = _claim_srv()
    try:
        check("a connection that sends nothing is dropped after 10 s",
              srv.RequestHandlerClass.timeout, 10)
        body = json.dumps({"door": "pool.html"})
        check("Content-Length -1 on /claim is refused, not read to the end",
              _raw(srv, _post("/claim", "application/json", body, length=-1)), 400)
    finally:
        srv.server_close()


def t_a_local_edit_with_a_negative_length_is_refused():
    print("\n  review (Pi) — poolhound local's edits refuse a negative length too")
    from . import agent as A

    class Runner:
        def edit(self, what, body):
            return {"saw": body}, None
    prev = A.CLAIM_PORT
    A.CLAIM_PORT = 0
    try:
        srv = A.claim_server(A.Claims(), runner=Runner())
    finally:
        A.CLAIM_PORT = prev
    try:
        req = (b"POST /local/scene/delete HTTP/1.0\r\nHost: 127.0.0.1\r\n"
               b"Content-Type: application/json\r\nX-Poolhound-Local: 1\r\n"
               b"Content-Length: -1\r\n\r\n{\"id\":\"abcd\"}")
        check("refused", _raw(srv, req), 400)
    finally:
        srv.server_close()


# ------------------------------------------------------------------ 8
def t_a_watch_that_keeps_failing_says_so_once():
    print("\n  review (Pi) — AqualinkD down: one line, then one when it is back")
    from . import agent as A
    said, n = [], {"i": 0}
    stop = threading.Event()

    def read():
        n["i"] += 1
        if n["i"] > 6:
            stop.set()
            return {}
        raise OSError("connection refused")
    real_log, real_every = A.log, A.WATCH_EVERY
    A.log, A.WATCH_EVERY = said.append, 0
    try:
        A.watcher(server=None, stop=stop, read=read, clock=lambda: 0.0)
    finally:
        A.log, A.WATCH_EVERY = real_log, real_every
    fails = [x for x in said if "watch failed:" in x]
    check("six failures, one line", len(fails), 1)
    check("and one when it recovered", sum("recovered" in x for x in said), 1)


def t_a_runner_that_keeps_failing_says_so_once():
    print("\n  review (Pi) — the Pi's scheduler failing every tick: one line, not one per tick")
    from . import pirunner, schedule as S
    from .checks_sync import _Machine
    said, n = [], {"i": 0}
    pi = _Machine("pi")
    with pi:
        r = pirunner.Runner(lambda c, g: {"ok": True}, guard=None, read_sample=dict,
                            log=said.append, sleep=lambda s: None)
    pi.gone()

    def tick():
        n["i"] += 1
        if n["i"] > 5:
            r.stop.set()
            return []
        raise OSError("AqualinkD is down")
    r.tick = tick
    real = S.TICK_S
    S.TICK_S = 0
    try:
        r.loop()
    finally:
        S.TICK_S = real
    check("five failures, one line", sum("failed" in x for x in said), 1)
    check("and every one still counted for the page", r.health["errors"], 5)
    check("with a line when it recovered", sum("recovered" in x for x in said), 1)


# ------------------------------------------------------------------ 12
def t_a_stream_message_that_is_not_an_object_is_skipped():
    print("\n  review (Pi) — a non-object from the server is skipped, not a reconnect")
    from . import agent as A

    class Server:
        acks = []

        def stream(self):
            yield from (5, "x", [1], None, {"type": "sync"}, {"id": "c1", "action": "resync"})

        def ack(self, cid, result):
            self.acks.append(cid)

    class Runner:
        wake = threading.Event()
        ran = []

        def run_command(self, cmd):
            self.ran.append(cmd["id"])
            return {"ok": True}
    said = []
    real = A.log
    A.log = said.append
    try:
        srv, run, link = Server(), Runner(), {"backoff": 8.0}
        A.serve_stream(srv, run, link)
    finally:
        A.log = real
    check("the real command still ran", run.ran, ["c1"])
    check("and was acknowledged", srv.acks, ["c1"])
    check("the odd ones logged once between them", len(said), 1)
    check("and a real command reset the backoff", link["backoff"], 1.0)


# ------------------------------------------------------------------ 13
def t_an_off_is_not_refused_for_a_clock_that_runs_behind():
    print("\n  review (Pi) — a Pi whose clock is behind still obeys everything off")
    import datetime as dt
    from . import commands as C
    now = dt.datetime(2026, 11, 13, 20, 0, tzinfo=dt.timezone.utc)
    ahead = (now + dt.timedelta(minutes=10)).isoformat()
    old = (now - dt.timedelta(minutes=10)).isoformat()

    def cmd(action, device=None, value=None, issued=ahead):
        return {"id": "a" * 16, "action": action, "device": device, "value": value,
                "issued": issued}
    for c, what in ((cmd("all_off"), "everything off"),
                    (cmd("heat", "Pool_Heater", 0), "a heater off"),
                    (cmd("set", "Filter_Pump", "0"), "the pump off")):
        check(f"{what}, issued ten minutes ahead, is accepted",
              _refused(lambda: C.validate(c, now)), False)
    check("an ON from the future is still refused",
          _refused(lambda: C.validate(cmd("heat", "Pool_Heater", 1), now)), True)
    check("and an OFF from long ago is still expired",
          _refused(lambda: C.validate(cmd("all_off", issued=old), now)), True)


# ------------------------------------------------------------------ 14
def t_a_scheduled_off_found_late_is_still_switched_off():
    print("\n  review (Pi) — a scheduled OFF past its window becomes a retried auto-off")
    import datetime as dt
    from . import schedule as S
    from .checks_schedule import _Notes, _Rec, _get, _put, _sched, _u
    d = _tmp()
    try:
        _put(d, {"schedules": [_sched(device="Spa", value=0, time="19:00")]})
        rec = _Rec()
        late = _u(2026, 10, 10, 4)                  # two hours past 19:00 PDT
        S.tick(cfg={}, now=late, data=d, issue=rec, notify=_Notes(), samples=[])
        st = _get(d, late)
        check("reported missed, seriously",
              (st["history"][0]["outcome"], st["history"][0]["severity"]),
              ("missed", S.SEVERE))
        check("and held as an automatic off to send",
              [(o["device"], o["cause"]) for o in st["autooffs"]], [("Spa", "schedule")])
        S.tick(cfg={}, now=late + dt.timedelta(seconds=S.TICK_S), data=d, issue=rec,
               notify=_Notes(), samples=[])
        check("which the next look sends", [(c["device"], c["value"]) for c in rec.calls],
              [("Spa", 0)])
    finally:
        shutil.rmtree(d, ignore_errors=True)


def t_the_pool_heater_has_a_household_limit():
    print("\n  review (Pi) — a forgotten pool heater is switched off by default")
    from . import schedule as S
    h = S.max_on_hours({})
    check("the pool heater is on the net by default", "Pool_Heater" in h, True)
    check("no longer than the longest 'then off after'",
          0 < h.get("Pool_Heater", 0) <= S.OFF_AFTER_MAX_H, True)
    check("and configurable off like any other",
          "Pool_Heater" in S.max_on_hours({"schedule": {"max_on": {"Pool_Heater": 0}}}), False)
    # Spa mode from the wall panel had no net: an email at four hours, and
    # nothing that acted. The net comes AFTER that notice, so it says when.
    from . import anomaly as A
    warn = A.RULES["long_on"]["params"]["spa"]
    check("spa mode is on the net, after the four-hour notice",
          warn < h.get("Spa", 0) <= S.OFF_AFTER_MAX_H, True)


# ------------------------------------------------------------------ 15, 20
_ASSIGN_HTML = re.compile(r"\.(?:innerHTML|outerHTML)\s*=(?!=)\s*([^;]*);|insertAdjacentHTML|document\.write")


def t_poolhound_local_puts_no_aqualinkd_field_into_markup():
    print("\n  review (Pi) — poolhound local builds text from AqualinkD with textContent only")
    src = _read("deploy/poolhound-local.html")
    if src is None:
        skipped("poolhound local's markup", "deploy/ is not in this tree")
        return
    script = "\n".join(re.findall(r"<script[^>]*>(.*?)</script>", src, re.S))
    script = re.sub(r"//[^\n]*", "", script)
    bad = []
    for m in _ASSIGN_HTML.finditer(script):
        rhs = (m.group(1) or "").strip() if m.lastindex else m.group(0)
        if rhs not in ("''", '""'):
            bad.append(m.group(0)[:60])
    check("no markup is assigned from data (only clearing with '')", bad, [])
    check("and the resync button sends the local header",
          bool(re.search(r"fetch\('/resync'[^)]*X-Poolhound-Local", script, re.S)), True)


# ------------------------------------------------------------------ 16
def t_update_pi_ships_nothing_it_should_not_and_as_root():
    print("\n  review (Pi) — update-pi.sh: no workstation owner, no session state, no env")
    src = _read("deploy/update-pi.sh")
    if src is None:
        skipped("update-pi.sh's rsync", "deploy/ is not in this tree")
        return
    # Two rsyncs of the source, over ssh and on the Pi itself (PI_HOST=local),
    # sharing ONE list of excludes so the two cannot ship different things.
    runs = re.findall(r"\n\s*rsync (.*?)\"\$SRC/\"", src, re.S)
    check("the source is shipped by rsync, over ssh and locally", len(runs), 2)
    m = re.search(r"\nEXCLUDES=\((.*?)\)\n", src, re.S)
    excludes = m.group(1) if m else ""
    for f in ("--no-owner", "--no-group"):
        check(f"every rsync passes {f}", bool(runs) and all(f in r for r in runs), True)
    check("every rsync takes the one exclude list",
          bool(runs) and all('"${EXCLUDES[@]}"' in r for r in runs), True)
    for x in (".claude", "deploy/server.env", "deploy/.env", "deploy/agent.token",
              "REVISION?*"):
        check(f"rsync excludes {x}", f"--exclude '{x}'" in excludes, True)
    check("and does not exclude REVISION itself, which is the stamp",
          "--exclude 'REVISION'" in excludes, False)


def t_update_pi_keeps_only_three_backups():
    print("\n  review (Pi) — update-pi.sh keeps three backups, root-only, pruned without parsing ls")
    src = _read("deploy/update-pi.sh")
    if src is None:
        skipped("update-pi.sh's backups", "deploy/ is not in this tree")
        return
    code = "\n".join(ln for ln in src.split("\n") if not ln.lstrip().startswith("#"))
    # PARSING ls INTO A ROOT rm IS HOW A PLANTED NAME GETS ROOT TO DELETE
    # SOMETHING ELSE. The first version of this fix did it, in /tmp.
    check("no ls output is ever piped into rm or xargs",
          re.findall(r"\bls\b[^\n]*\|[^\n]*\b(?:xargs|rm)\b", code), [])
    check("the tarballs are not written to /tmp", "/tmp/poolhound-pre" in code, False)
    check("they go to a directory created root-only",
          bool(re.search(r"install -d -m 0700 -o root -g root '\$BKDIR'", code)), True)
    check("and the newest three are kept, chosen NUL-safely among root's own files",
          bool(re.search(r"find '\$BKDIR' -maxdepth 1 -type f -user root -name 'poolhound-pre-\*\.tgz'"
                         r" -printf '%T@ %p\\\\0' \| sort -zrn \| tail -zn \+4 \|"
                         r"[^\n]*xargs -0r sudo rm -f --", code)), True)


# ------------------------------------------------------------------ 17
def _hunk_errors(text):
    """Every hunk whose header disagrees with its body, as (line, why)."""
    out = []
    lines = text.split("\n")
    i = 0
    while i < len(lines):
        m = re.match(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@", lines[i])
        if not m:
            i += 1
            continue
        want_old = int(m.group(2) if m.group(2) is not None else 1)
        want_new = int(m.group(4) if m.group(4) is not None else 1)
        old = new = 0
        j = i + 1
        while j < len(lines) and (old < want_old or new < want_new):
            ln = lines[j]
            if ln.startswith("\\"):
                j += 1
                continue
            c = ln[:1]
            if c == "+":
                new += 1
            elif c == "-":
                old += 1
            elif c == " " or ln == "":
                old += 1
                new += 1
            else:
                break
            j += 1
        if (old, new) != (want_old, want_new):
            out.append((i + 1, f"header says -{want_old} +{want_new}, body has -{old} +{new}"))
        nxt = lines[j] if j < len(lines) else ""
        if nxt.startswith(("+", "-")) and not nxt.startswith(("+++", "---")):
            out.append((i + 1, "body runs past what the header counts"))
        i = j
    return out


def t_the_aqualinkd_patch_still_applies_and_publishes_at_the_end():
    print("\n  review (Pi) — pda-programs.patch: hunks agree, a change is reported when it is finished")
    src = _read("deploy/aqualinkd/pda-programs.patch")
    if src is None:
        skipped("the AqualinkD patch", "deploy/ is not in this tree")
        return
    check("every hunk header agrees with its body", _hunk_errors(src), [])
    c = src.split("+++ b/source/pda_programs.c", 1)[-1].split("diff --git", 1)[0]
    check("each request carries a generation", "pp->set.generation = gen;" in c, True)
    check("set_fail decides the outcome without publishing it",
          bool(re.search(r"set_fail[^}]*\.outcome = PROGRAM_SET_FAILED;", c, re.S))
          and not re.search(r"set_fail\([^)]*\)\n\+\{[^}]*\.state = PROGRAM_SET_FAILED", c), True)
    check("the result is published at f_end, for the request this thread ran",
          bool(re.search(r"f_end:\n\+[^\n]*\n(?:\+[^\n]*\n)*?\+  if \(req->generation == gen\)", c)), True)
    check("and nowhere earlier is a request marked OK",
          c.count("req->state = PROGRAM_SET_OK"), 0)


def t_the_programs_json_cannot_write_past_its_buffer():
    print("\n  review (Pi) — build_panel_programs_js clamps after every append")
    src = _read("deploy/aqualinkd/pda-programs.patch")
    if src is None:
        skipped("build_panel_programs_js", "deploy/ is not in this tree")
        return
    body = src.split("+int build_panel_programs_js", 1)[-1].split("\n+}\n", 1)[0]
    check("no bare `len +=` is left in it", re.findall(r"\+\s+len \+= ", body), [])
    check("and the clamp keeps len inside the buffer",
          "if (len > size - 1) len = size - 1;" in src, True)


# ------------------------------------------------------------------ 19
def t_the_runner_reads_its_settings_once_per_change():
    print("\n  review (Pi) — pi_settings.json is read when it changes, not per call")
    from . import pirunner
    from .checks_sync import _Machine
    pi = _Machine("pi")
    reads = []
    real = pirunner._read_json
    try:
        with pi:
            pirunner._write_json(pirunner.SETTINGS, {"circuits": {"Aux_4": "Fountain"}})
            pirunner._read_json = lambda name, default: (reads.append(name) or real(name, default))
            r = pirunner.Runner(lambda c, g: {"ok": True}, guard=None, read_sample=dict,
                                log=lambda *a: None)
            a = r.cfg()
            a["circuits"]["Aux_4"] = "changed by a caller"
            b = r.cfg()
            check("five calls, one read", (r.cfg(), r.cfg(), r.cfg()) and
                  reads.count(pirunner.SETTINGS), 1)
            check("and no caller can change what the next one gets",
                  b["circuits"]["Aux_4"], "Fountain")
            pirunner._write_json(pirunner.SETTINGS, {"circuits": {"Aux_4": "Waterfall"}})
            check("a new file is read again", r.cfg()["circuits"]["Aux_4"], "Waterfall")
    finally:
        pirunner._read_json = real
        pi.gone()


def t_the_watched_columns_are_computed_once():
    print("\n  review (Pi) — state_of() does not re-derive the vocabulary every five seconds")
    from . import agent as A
    real = A.watched_columns

    def boom():
        raise AssertionError("recomputed")
    A.watched_columns = boom
    try:
        got = A.state_of({"pump": 1})
    finally:
        A.watched_columns = real
    check("state_of reads the constant", dict(got).get("pump"), "1")
    check("and the constant is the derivation", A.WATCHED_COLUMNS, real())


def t_one_read_of_the_panel_serves_every_thread():
    print("\n  review (Pi) — /api/devices is read once per couple of seconds, and fresh after a press")
    import urllib.request
    from . import agent as A
    calls = []

    class Resp:
        status = 200

        def __init__(self, url):
            self.url = url

        def read(self, amt=None):
            return json.dumps({"devices": [], "n": len(calls)}).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake(req, timeout=None, **kw):
        url = req if isinstance(req, str) else req.full_url
        calls.append(url)
        return Resp(url)
    real = urllib.request.urlopen
    urllib.request.urlopen = fake
    A._forget_devices()
    try:
        A.aq_get("/api/devices")
        A.aq_get("/api/devices")
        A.aq_get("/api/devices")
        check("three reads inside the window are one request",
              sum(u.endswith("/api/devices") for u in calls), 1)
        A.aq_get("/api/devices", fresh=True)
        check("a resync asks the panel itself", sum(u.endswith("/api/devices") for u in calls), 2)
        A.aq_set("Aux_1", 1)
        A.aq_get("/api/devices")
        check("and a read after a press is of the panel after it",
              sum(u.endswith("/api/devices") for u in calls), 3)
    finally:
        urllib.request.urlopen = real
        A._forget_devices()


# ------------------------------------------------------------------ 20
def t_a_pi_in_another_zone_is_said_at_start():
    print("\n  review (Pi) — AqualinkD's cron in another zone than the pool's is reported")
    import datetime as dt
    from zoneinfo import ZoneInfo
    from . import agent as A, config
    zone = ZoneInfo(config.DEPLOY_TZ)
    same = lambda ts: dt.datetime.fromtimestamp(ts, zone).utcoffset().total_seconds()
    check("the pool's own zone is not reported", A.tz_mismatch(local=same, year=2026), None)
    msg = A.tz_mismatch(local=lambda ts: 0.0, year=2026)
    check("UTC is", bool(msg) and "AqualinkD" in msg, True)


# ------------------------------------------------------------------ breakers
def _live(rel, mod, needle, replacement):
    from .checks_structure import _break_live_code
    return lambda: _break_live_code(rel, mod, needle, replacement)


def _file(rel, needle, replacement):
    from .checks_structure import _break_source_file
    return lambda: _break_source_file(rel, needle, replacement)


def _register():
    from .checks_structure import PROVES, _patch
    from . import schedule as S
    A, R, SCH, CMD = ("poolhound/agent.py", "poolhound.agent"), \
        ("poolhound/pirunner.py", "poolhound.pirunner"), \
        ("poolhound/schedule.py", "poolhound.schedule"), \
        ("poolhound/commands.py", "poolhound.commands")
    PROVES.extend([
        (t_the_agent_unit_keeps_its_run_directory_across_a_restart,
         _file("deploy/poolhound-agent.service", "RuntimeDirectoryPreserve=restart\n", ""),
         "a unit that deletes /run/poolhound, and the interlocks with it, on every restart"),
        (t_the_agent_unit_has_a_memory_ceiling,
         _file("deploy/poolhound-agent.service", "MemoryMax=128M\n", ""),
         "an agent with no memory ceiling on a board shared with AqualinkD"),
        (t_an_off_is_never_held_by_a_cooldown,
         _live(*A, "            if d and not C.is_off(cmd):\n", "            if d:\n"),
         "a heater lit by mistake that cannot be switched off for five minutes"),
        (t_everything_off_switches_the_heaters_off_before_the_pump,
         _live(*A, "        for dev in ALL_OFF_HEATERS + ALL_OFF_SWITCHES:\n",
               "        for dev in ALL_OFF_SWITCHES:\n"),
         "everything off leaving both heaters enabled"),
        (t_the_everything_off_dialog_describes_what_the_agent_does,
         _live(*A, "ALL_OFF_HEATERS = C.ALL_OFF_HEATERS\n", "ALL_OFF_HEATERS = ()\n"),
         "an everything-off dialog naming heaters the agent does not switch off"),
        (t_everything_off_holds_the_pump_in_its_cooldown,
         _live(*A, 'guard.record(cmd, also=ALL_OFF_HEATERS + ALL_OFF_SWITCHES + (C.ALL_OFF_LAST,))',
               "guard.record(cmd)"),
         "the pump started again a second after everything off"),
        (t_everything_off_stops_a_scene_part_way,
         _live(*R, "        return (epoch is not None and self.epoch != epoch\n",
               "        return (False and epoch is not None and self.epoch != epoch\n"),
         "a scene carrying on to light the spa after everything off"),
        (t_the_runner_lock_is_not_held_through_a_sleep,
         _live(*R, "            self.sleep(WAKE_S)\n        sent = False\n",
               "            with self.lock:\n                self.sleep(WAKE_S)\n        sent = False\n"),
         "the runner's lock held through a wait, blocking the command stream"),
        (t_the_guard_holds_its_own_lock,
         _live(*A, "        with self._lock:\n            now = time.time()\n            if cmd[\"id\"] in self.done:",
               "        if True:\n            now = time.time()\n            if cmd[\"id\"] in self.done:"),
         "the Guard checked from one thread while another rewrites it"),
        (t_an_automatic_off_handed_over_must_be_an_off,
         _live(*SCH, "    offs = [c for c in (clean_autooff(o, now) for o in (offs or ())) if c]\n",
               "    offs = [o for o in (offs or ()) if isinstance(o, dict) and o.get(\"id\")]\n"),
         "a heater-ON adopted from the server as an automatic off"),
        (t_an_automatic_off_that_is_not_an_off_is_never_sent,
         _live(*SCH, '            if not C.is_off(o.get("cmd") or {}):\n',
               "            if False:\n"),
         "an automatic off in the file that switches something on, sent"),
        (t_execute_sends_what_was_validated,
         _live(*A, "    cmd = C.validate(cmd)\n    heating", "    C.validate(cmd)\n    heating"),
         "the raw value sent to AqualinkD after the validated one was thrown away"),
        (t_spa_and_pump_take_the_heaters_cooldown_while_it_is_enabled,
         _live(*CMD, '    if heating and cmd.get("action") == "set" and d in HEATER_FLOW:\n',
               "    if False:\n"),
         "the pump cycled under an enabled heater on the pump's own short cooldown"),
        (t_claims_are_bounded,
         _live(*A, "            del self._claims[:-self.MAX]\n", ""),
         "a claim list any LAN caller can grow without limit"),
        (t_a_claim_must_be_json,
         _live(*A, '            if not (self.headers.get("Content-Type") or "").startswith("application/json"):\n'
                   '                return self._reply(415, {"error": "expected application/json"})\n', ""),
         "a cross-site text/plain POST accepted as a claim"),
        (t_the_local_endpoint_cannot_be_held_open_or_read_to_eof,
         _live(*A, "        timeout = 10\n", "        timeout = None\n"),
         "a single-threaded endpoint any caller can hold open"),
        (t_a_local_edit_with_a_negative_length_is_refused,
         _live(*A, "                n = int(self.headers.get(\"Content-Length\") or 0)\n"
                   "                if n < 0:\n                    raise ValueError(\"negative length\")\n"
                   "                if n > 16384:",
               "                n = int(self.headers.get(\"Content-Length\") or 0)\n"
               "                if n > 16384:"),
         "a negative Content-Length read to the end of the connection"),
        (t_a_watch_that_keeps_failing_says_so_once,
         _live(*A, "            down.failed(e)\n",
               "            log(f\"watch failed: {type(e).__name__}: {e}\")\n"),
         "a line in the card's journal every five seconds while AqualinkD is down"),
        (t_a_runner_that_keeps_failing_says_so_once,
         _live(*R, "                if not self._failing:\n                    self._failing = True\n",
               "                if True:\n                    self._failing = True\n"),
         "a line in the card's journal every tick while AqualinkD is down"),
        (t_a_stream_message_that_is_not_an_object_is_skipped,
         _live(*A, "        if not isinstance(cmd, dict):\n            if not link.get(\"odd_warned\"):",
               "        if False:\n            if not link.get(\"odd_warned\"):"),
         "a non-object from the server ending the stream in a reconnect loop"),
        (t_an_off_is_not_refused_for_a_clock_that_runs_behind,
         _live(*CMD, "    if age < -60 and not is_off(cmd):\n", "    if age < -60:\n"),
         "everything off refused because the Pi's clock is behind"),
        (t_a_scheduled_off_found_late_is_still_switched_off,
         _live(*SCH, '                offc = C.off_command(cmd["device"]) if C.is_off(cmd) else None\n',
               "                offc = None\n"),
         "a scheduled OFF dropped as missed, leaving the heater on"),
        (t_the_pool_heater_has_a_household_limit,
         lambda: _patch(S, "DEFAULT_MAX_ON_H", {"Spa_Heater": 3}),
         "a pool heater with no household limit"),
        (t_the_pool_heater_has_a_household_limit,
         lambda: _patch(S, "DEFAULT_MAX_ON_H", {"Spa_Heater": 3, "Pool_Heater": 12}),
         "spa mode left on from the wall panel with nothing to switch it off"),
        (t_poolhound_local_puts_no_aqualinkd_field_into_markup,
         _file("deploy/poolhound-local.html", "    ro.textContent = '';",
               "    ro.innerHTML = '<b>' + state.x + '</b>';"),
         "an AqualinkD field concatenated into innerHTML"),
        (t_update_pi_ships_nothing_it_should_not_and_as_root,
         _file("deploy/update-pi.sh", "rsync -az --no-owner --no-group --delete",
               "rsync -az --delete"),
         "the workstation's uid and gid carried onto the Pi"),
        (t_update_pi_keeps_only_three_backups,
         _file("deploy/update-pi.sh",
               "\"sudo find '$BKDIR' -maxdepth 1 -type f -user root -name 'poolhound-pre-*.tgz' "
               "-printf '%T@ %p\\\\0' | sort -zrn | tail -zn +4 | cut -zd' ' -f2- | xargs -0r sudo rm -f --\"",
               "\"ls -1t /tmp/poolhound-pre-*.tgz 2>/dev/null | tail -n +4 | xargs -r sudo rm -f --\""),
         "root deleting whatever names ls printed in a world-writable /tmp"),
        (t_the_aqualinkd_patch_still_applies_and_publishes_at_the_end,
         _file("deploy/aqualinkd/pda-programs.patch", "+  if (req->generation == gen) {\n",
               "+  if (req->generation == gen) {\n+  /* one line too many */\n"),
         "a hand-edited patch whose hunk no longer matches its header"),
        (t_the_programs_json_cannot_write_past_its_buffer,
         _file("deploy/aqualinkd/pda-programs.patch",
               "+    PP_APPEND(json_str(buffer + len, size - len, p->device));\n",
               "+    len += json_str(buffer + len, size - len, p->device);\n"),
         "an unclamped append that makes size - len negative"),
        (t_the_runner_reads_its_settings_once_per_change,
         _live(*R, "        if self._cfg[0] != key:\n", "        if True:\n"),
         "pi_settings.json re-read on every call"),
        (t_the_watched_columns_are_computed_once,
         _live(*A, "                        for k in WATCHED_COLUMNS))",
               "                        for k in watched_columns()))"),
         "the watched columns derived again on every state_of()"),
        (t_one_read_of_the_panel_serves_every_thread,
         _live(*A, "DEVICES_CACHE_S = 2.0\n", "DEVICES_CACHE_S = 0.0\n"),
         "every thread asking AqualinkD for /api/devices on its own"),
        (t_a_pi_in_another_zone_is_said_at_start,
         _live(*A, "        if ours != theirs:\n", "        if False:\n"),
         "a Pi on UTC running AqualinkD's 19:00 at noon, unremarked"),
    ])


_register()
