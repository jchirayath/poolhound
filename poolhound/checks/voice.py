"""Alexa and Google: every way a spoken command could do what a press may not.

A voice assistant is a third door to the panel, opened by a company's servers
on a person's behalf. So each case is a door left open: a heater lit by voice
that the household did not allow, a command that skipped the one path every
press takes, a person removed from the policy still switching the pool, a code
handed out twice or to a return address nobody configured, a Google token
accepted as an Alexa one, a vhost that gated the platforms out or left the
consent page open. Every case drives the code, and the breakers at the foot
put each defect back to show the case notices.
"""
import base64
import contextlib
import datetime as dt
import importlib.util
import io
import json
import re
import os
import shutil
import tempfile
import time
import urllib.parse

from ..selftest import check, skipped

ALEXA_ID, ALEXA_SECRET = "alexa-client", "alexa-secret-0123456789"
GOOGLE_ID, GOOGLE_SECRET = "google-client", "google-secret-0123456789"
VENDOR, PROJECT = "M2ABCDEF", "poolhound-test"
ALEXA_BACK = f"https://pitangui.amazon.com/api/skill/link/{VENDOR}"
GOOGLE_BACK = f"https://oauth-redirect.googleusercontent.com/r/{PROJECT}"
OWNER, KID = "owner@pool.example", "kid@pool.example"


def _cfg(**voice):
    v = {"enabled": True, "alexa_vendor_id": VENDOR, "google_project_id": PROJECT}
    v.update(voice)
    return {"voice": v, "paths": {"data": "data", "site": "site"},
            "access": {"admins": [OWNER], "viewers": [KID]}}


@contextlib.contextmanager
def _patched(obj, **attrs):
    real = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in real.items():
            setattr(obj, k, v)


class _Queue:
    def __init__(self, n=1):
        self.agents_connected = n


@contextlib.contextmanager
def _world(cfg=None, agents=1, result=None, err=None, snap=None, pin="2468"):
    """A data directory, two clients, a panel, and a recorder for commands."""
    from .. import config, render, renderer, server, voice as V, voice_oauth as O
    d = tempfile.mkdtemp(prefix="poolhound-voice-")
    prev = (os.environ.get("POOLHOUND_DATA"), render.DATA)
    os.environ["POOLHOUND_DATA"] = d
    render.DATA = d
    shutil.copy(os.path.join(config.root(), "config", "config.example.toml"),
                os.path.join(d, "config.toml"))
    sent = []

    def command(data, c, who):
        sent.append((dict(data), who))
        if err:
            return None, err
        return {"id": "c0ffee00-0000-4000-8000-000000000000", "what": "x",
                "result": ({"ok": True} if result is None
                           else None if result == "pending" else result)}, None

    creds = {"alexa": (ALEXA_ID, ALEXA_SECRET), "google": (GOOGLE_ID, GOOGLE_SECRET)}
    snap = snap or {"row": {"ts": "x", "pump": "1", "pool_temp": "78", "spa_temp": "99"},
                    "states": {"Filter_Pump": "on", "Spa": "off", "Pool_Heater": "off",
                               "Spa_Heater": "off",
                               "setpoints": {"Pool_Heater": "80", "Spa_Heater": "100"}},
                    "age_s": 30.0, "online": agents > 0, "pending": {},
                    "daily": {"free_cl": {"value": 3.4, "measured": "2026-12-24"},
                              "ph": {"value": 7.6, "measured": "2026-12-24"}}}
    V._pin_misses.clear()
    try:
        with _patched(server, command=command, QUEUE=_Queue(agents),
                      rate_ok=lambda who="-": True), \
                _patched(O, client_credentials=lambda c: creds.get(c, (None, None))), \
                _patched(V, snapshot=lambda now=None: snap, _pin=lambda: pin), \
                _patched(renderer, request=lambda urgent=False: 0):
            # NO REAL RENDER. execute() asks for one after every command, and
            # the site directory is not isolated here, only the data: run in
            # the image build, that render wrote root-owned 0600 pages into
            # /site and every fresh install served 404 (selftest.main now
            # checks that no case writes the real site).
            yield {"cfg": cfg if cfg is not None else _cfg(), "sent": sent, "dir": d}
    finally:
        render.DATA = prev[1]
        if prev[0] is None:
            os.environ.pop("POOLHOUND_DATA", None)
        else:
            os.environ["POOLHOUND_DATA"] = prev[0]
        shutil.rmtree(d, ignore_errors=True)


def _link(w, client="alexa", who=OWNER):
    """Link `who` through the real code path; returns (access, refresh)."""
    from .. import voice_oauth as O
    cid = ALEXA_ID if client == "alexa" else GOOGLE_ID
    back = ALEXA_BACK if client == "alexa" else GOOGLE_BACK
    ctx, why = O.authorize_request({"response_type": "code", "client_id": cid,
                                    "redirect_uri": back, "state": "s1"}, w["cfg"])
    assert why is None, why
    code = O.issue_code(who, ctx)
    secret = ALEXA_SECRET if client == "alexa" else GOOGLE_SECRET
    st, body = O.exchange({"grant_type": "authorization_code", "code": code,
                           "redirect_uri": back, "client_id": cid,
                           "client_secret": secret}, None, w["cfg"])
    assert st == 200, body
    return body["access_token"], body["refresh_token"]


def _directive(ns, name, token, eid=None, payload=None):
    d = {"header": {"namespace": ns, "name": name, "payloadVersion": "3",
                    "messageId": "m1", "correlationToken": "corr-1"},
         "payload": payload or {}}
    if eid:
        d["endpoint"] = {"endpointId": eid, "scope": {"type": "BearerToken", "token": token}}
    else:
        d["payload"] = dict(d["payload"], scope={"type": "BearerToken", "token": token})
    return {"directive": d}


# ------------------------------------------------------------------- cases
def t_a_voice_is_offered_only_what_a_voice_should_reach():
    print("\n  voice — the drain, boost, freeze and unnamed circuits are never offered")
    from .. import voice as V
    with _world() as w:
        ids = [e["id"] for e in V.endpoints(w["cfg"])]
        check("the pump, the spa and both heaters are offered",
              {"switch-Filter_Pump", "switch-Spa", "heater-Pool_Heater",
               "heater-Spa_Heater"} <= set(ids), True)
        check("everything off and the water are offered",
              {"all-off", "water"} <= set(ids), True)
        check("nothing the household made admin-only or deliberate is offered",
              [i for i in ids if any(x in i for x in ("Drain", "Boost", "SWG", "Freeze",
                                                      "RPM"))], [])
        check("an Aux circuit nobody named is not offered",
              [i for i in ids if "Aux" in i], [])
        named = dict(w["cfg"], circuits={"Aux_1": "Pool light"})
        eps = {e["id"]: e for e in V.endpoints(named)}
        check("a named one is, by the owner's name",
              (eps.get("switch-Aux_1") or {}).get("name"), "Pool light")
        from .. import scenes as SC
        boost, _ = SC.save({"name": "Boost", "steps": [
            {"action": "set", "device": "SWG/Boost", "value": 1}]}, OWNER, w["cfg"])
        freeze, _ = SC.save({"name": "Cold", "steps": [
            {"action": "setpoint", "device": "Freeze_Protect", "value": 40}]}, OWNER, w["cfg"])
        fine, _ = SC.save({"name": "Swim", "steps": [
            {"action": "set", "device": "Filter_Pump", "value": 1}]}, OWNER, w["cfg"])
        ids = [e["id"] for e in V.endpoints(w["cfg"])]
        check("a scene reaching what a voice may not is not offered",
              [f"scene-{x['id']}" in ids for x in (boost, freeze, fine)], [False, False, True])
        check("and cannot be run by its id either",
              V.execute(OWNER, f"scene-{boost['id']}", "activate", cfg=w["cfg"])["status"],
              "unknown")
        only = _cfg(devices=["switch-Spa"])
        check("[voice] devices narrows the list",
              [e["id"] for e in V.endpoints(only)], ["switch-Spa"])


def t_a_heater_lit_by_voice_needs_the_households_say_so():
    print("\n  voice — a heater lit by voice: refused by default, a PIN on Google, never on Alexa")
    from .. import voice as V
    with _world() as w:
        got = V.execute(OWNER, "heater-Spa_Heater", "on", channel="Alexa", cfg=w["cfg"])
        check("refused by default", got["status"], "policy")
        check("and nothing was sent", w["sent"], [])
        got = V.execute(OWNER, "heater-Spa_Heater", "off", channel="Alexa", cfg=w["cfg"])
        check("an OFF is never subject to it", got["status"], "done")
        check("and it went as a heat 0",
              w["sent"][-1][0], {"action": "heat", "device": "Spa_Heater", "value": 0})

    with _world(cfg=_cfg(heater_on="pin")) as w:
        c = w["cfg"]
        check("pin: Alexa, which has no PIN, refuses",
              V.execute(OWNER, "heater-Spa_Heater", "on", cfg=c)["status"], "policy")
        check("pin: Google is asked for one",
              V.execute(OWNER, "heater-Spa_Heater", "on", cfg=c,
                        pin_supported=True)["status"], "pin_needed")
        check("pin: a wrong one is refused",
              V.execute(OWNER, "heater-Spa_Heater", "on", pin="0000", cfg=c,
                        pin_supported=True)["status"], "pin_wrong")
        check("nothing has been sent yet", w["sent"], [])
        check("pin: the right one lights it",
              V.execute(OWNER, "heater-Spa_Heater", "on", pin="2468", cfg=c,
                        pin_supported=True)["status"], "done")
        for _ in range(V.PIN_TRIES):
            V.execute(OWNER, "heater-Spa_Heater", "on", pin="1", cfg=c, pin_supported=True)
        check("pin: guessing locks it",
              V.execute(OWNER, "heater-Spa_Heater", "on", pin="2468", cfg=c,
                        pin_supported=True)["status"], "pin_locked")

    # PER PLATFORM, from the Settings tab: Alexa allow, Google pin.
    both = _cfg(heater_on_alexa="allow", heater_on_google="pin")
    check("each platform reads its own choice",
          (V.heater_on_policy(both, "alexa"), V.heater_on_policy(both, "google")),
          ("allow", "pin"))
    check("pin written for Alexa by hand is refuse, which is all it could mean there",
          V.heater_on_policy(_cfg(heater_on_alexa="pin"), "alexa"), "refuse")
    check("unset, a platform falls back to the shared heater_on, then to refuse",
          (V.heater_on_policy(_cfg(heater_on="allow"), "google"),
           V.heater_on_policy(_cfg(), "google")), ("allow", "refuse"))
    with _world(cfg=both) as w:
        c = w["cfg"]
        check("Alexa allowed lights it with no PIN",
              V.execute(OWNER, "heater-Spa_Heater", "on", channel="Alexa", cfg=c)["status"],
              "done")
        check("Google on pin still asks",
              V.execute(OWNER, "heater-Spa_Heater", "on", channel="Google", cfg=c,
                        pin_supported=True)["status"], "pin_needed")
    with _world(cfg=_cfg(heater_on_google="pin"), pin=None) as w:
        check("pin with no PIN stored refuses, and says where to set one",
              "Settings" in V.execute(OWNER, "heater-Spa_Heater", "on", channel="Google",
                                      cfg=w["cfg"], pin_supported=True)["message"], True)
    check("a voice PIN is four to twelve digits",
          [V.pin_ok(x) for x in ("2468", "123", "12ab", "1234567890123", "", None)],
          [True, False, False, False, False, False])

    # And the Settings tab can set exactly the choices each platform honours.
    from .. import settings_write as SW, server as S
    co = {k: SW.SETTABLE[k][2] for k in ("voice_heater_alexa", "voice_heater_google")}
    check("Settings accepts allow for Alexa and pin for Google, and refuses pin for Alexa",
          (co["voice_heater_alexa"]("allow"), co["voice_heater_google"]("pin"),
           co["voice_heater_alexa"]("pin"), co["voice_heater_google"]("yes")),
          ("allow", "pin", None, None))
    check("a PIN that is not digits is refused before it is stored",
          S.save_credential({"service": "voicepin", "username": "pin",
                             "password": "12ab"}, w["cfg"]),
          (None, "a voice PIN is four to twelve digits"))

    with _world(cfg=_cfg(heater_on="allow")) as w:
        check("allow: lit", V.execute(OWNER, "heater-Pool_Heater", "on",
                                      cfg=w["cfg"])["status"], "done")

    hot = {"row": {"ts": "x", "pump": "1"}, "age_s": 30.0, "online": True, "daily": {},
           "pending": {},
           "states": {"Filter_Pump": "off", "Spa": "off", "Pool_Heater": "off",
                      "Spa_Heater": "on", "setpoints": {"Spa_Heater": "100"}}}
    with _world(snap=hot) as w:
        c = w["cfg"]
        for eid, op, val, what in (("switch-Spa", "on", None, "spa mode on"),
                                   ("switch-Filter_Pump", "on", None, "the pump on"),
                                   ("heater-Spa_Heater", "setpoint", 104, "a raised temperature")):
            check(f"with a heater enabled, {what} lights it and is refused",
                  V.execute(OWNER, eid, op, val, cfg=c)["status"], "policy")
        check("and nothing was sent", w["sent"], [])
        check("lowering it is not lighting it",
              V.execute(OWNER, "heater-Spa_Heater", "setpoint", 90, cfg=c)["status"], "done")
        check("nor is switching spa mode off",
              V.execute(OWNER, "switch-Spa", "off", cfg=c)["status"], "done")
        from .. import scenes as SC
        sc, _ = SC.save({"name": "Soak", "steps": [
            {"action": "set", "device": "Spa", "value": 1}]}, OWNER, c)
        check("a scene that only starts spa mode, with the heater enabled, lights it",
              V.execute(OWNER, f"scene-{sc['id']}", "activate", cfg=c)["status"], "policy")

    cold = {"row": {"ts": "x", "pump": "0"}, "daily": {}, "pending": {},
            "states": {"Filter_Pump": "off", "Spa": "off", "Pool_Heater": "off",
                       "Spa_Heater": "off", "setpoints": {"Spa_Heater": "100"}}}
    for what, snap in (("a reading older than STALE_S", dict(cold, age_s=V.STALE_S + 1,
                                                             online=False)),
                       ("a heat-on the panel has not confirmed",
                        dict(cold, age_s=30.0, online=True, pending={"Spa_Heater": "on"})),
                       ("a queue that could not be read",
                        dict(cold, age_s=30.0, online=True, pending=None))):
        with _world(snap=snap) as w:
            check(f"'off' is not believed from {what}: spa mode on is refused",
                  V.execute(OWNER, "switch-Spa", "on", cfg=w["cfg"])["status"], "policy")
            check(f"and from {what}, the current setpoint is unknown, so any is a raise",
                  V.lights_a_heater({"action": "setpoint", "device": "Spa_Heater",
                                     "value": 90}, w["cfg"], snap), True)
    with _world(snap=dict(cold, age_s=30.0, online=True)) as w:
        check("from a current reading with nothing pending, 'off' is believed",
              V.execute(OWNER, "switch-Spa", "on", cfg=w["cfg"])["status"], "done")

    # unsettled_heaters(): the log against the reading, with no give-up window.
    T0 = V.PROCESS_START + 7200

    def at(t):
        return dt.datetime.fromtimestamp(t).astimezone().isoformat(timespec="seconds")

    def rd(t, spa="off", sp="100"):
        return {"_ts": at(t), "Spa_Heater": spa, "Pool_Heater": "off",
                "setpoints": {"Spa_Heater": sp, "Pool_Heater": "80"}}

    def ent(t, action="heat", value=1, ok=None, dev="Spa_Heater", refused=False):
        e = {"at": at(t), "cmd": {"action": action, "device": dev, "value": value}}
        if ok is not None:
            e["result"] = {"ok": ok}
        if refused:
            e["result"] = {"ok": False, "refused": "cooldown"}
        return e

    def U(log, states, full=None):
        return V.unsettled_heaters(log, states, full=full, now=T0)
    check("an unanswered heat-on, an hour old, is still unsettled -- no give-up window",
          U([ent(T0 - 3600)], rd(T0 - 3700)), {"Spa_Heater"})
    check("a refused command after an accepted heat-on does not hide it",
          U([ent(T0 - 5, "setpoint", 90, refused=True), ent(T0 - 10, ok=True)], rd(T0 - 60)),
          {"Spa_Heater"})
    check("a refused heat-on changed nothing, and is skipped",
          U([ent(T0 - 10, refused=True)], rd(T0 - 60)), set())
    check("a FAILED heat-on may have acted halfway, and is not",
          U([ent(T0 - 10, ok=False)], rd(T0 - 60)), {"Spa_Heater"})
    check("SETTLED_S is wider than the clock skew the codebase tolerates",
          V.SETTLED_S > V._SKEW.total_seconds(), True)
    check("a reading inside the skew of a command, disagreeing, does not settle it",
          U([ent(T0 - 400, ok=True)], rd(T0 - 400 + 300, spa="off")), {"Spa_Heater"})
    check("a reading stamped beyond the skew into the future settles nothing",
          U([], rd(T0 + V._SKEW.total_seconds() + 60)), None)
    check("a reading just after that agrees with it settles it",
          U([ent(T0 - 10, ok=True)], rd(T0 - 9, spa="on")), set())
    check("a reading just after that disagrees does not -- the clocks differ",
          U([ent(T0 - 10, ok=True)], rd(T0 - 9, spa="off")), {"Spa_Heater"})
    check("a reading SETTLED_S later is the panel's word either way",
          U([ent(T0 - 400, ok=True)], rd(T0 - 400 + V.SETTLED_S, spa="off")), set())
    check("a setpoint settles when the panel reports the number",
          U([ent(T0 - 10, "setpoint", 104, ok=True)], rd(T0 - 9, sp="104.0")), set())
    check("an unreadable log, or a reading too soon after this process began, "
          "settles nothing",
          (U(None, rd(T0)), U([], rd(V.PROCESS_START + V.SETTLED_S - 1))), (None, None))
    check("a full log whose oldest entry is inside SETTLED_S of the reading cannot vouch",
          U([ent(T0 - 100, "heat", 0, ok=True, dev="Pool_Heater")] * 3, rd(T0 - 60), full=3),
          None)
    check("a full log whose oldest entry is well before the reading can",
          U([ent(T0 - 3000, "heat", 0, ok=True, dev="Pool_Heater")] * 3, rd(T0 - 60), full=3),
          set())

    with _world() as w:
        from .. import scenes as SC
        sc, err = SC.save({"name": "Spa night", "steps": [
            {"action": "set", "device": "Spa", "value": 1},
            {"action": "heat", "device": "Spa_Heater", "value": 1}]}, OWNER, w["cfg"])
        check("a scene saves", err, None)
        got = V.execute(OWNER, f"scene-{sc['id']}", "activate", cfg=w["cfg"])
        check("a scene that lights a heater counts as lighting it", got["status"], "policy")
        check("and none of its steps ran", w["sent"], [])


def t_every_spoken_command_takes_the_one_command_path():
    print("\n  voice — every command is server.command(), as the person who linked")
    from .. import voice as V
    with _world() as w:
        got = V.execute(OWNER, "switch-Spa", "on", channel="Google", cfg=w["cfg"])
        check("a switch is a set, through server.command, as the person",
              w["sent"], [({"action": "set", "device": "Spa", "value": 1}, OWNER)])
        check("done", got["status"], "done")
        V.execute(OWNER, "heater-Pool_Heater", "adjust", 2, cfg=w["cfg"])
        check("an adjustment is the panel's setpoint plus the step",
              w["sent"][-1][0], {"action": "setpoint", "device": "Pool_Heater", "value": 82})
        n = len(w["sent"])
        got = V.execute(OWNER, "heater-Pool_Heater", "setpoint", 120, cfg=w["cfg"])
        check("a temperature out of range is refused before it is sent",
              (got["status"], got.get("max"), len(w["sent"])), ("range", 104, n))
        V.execute(OWNER, "all-off", "activate", cfg=w["cfg"])
        check("everything off is all_off", w["sent"][-1][0], {"action": "all_off"})
        got = V.execute(KID, "switch-Spa", "on", cfg=w["cfg"])
        check("a viewer is told no, and nothing is sent",
              (got["status"], len(w["sent"])), ("denied", n + 1))
        stranger = "stranger@pool.example"
        check("somebody the policy does not name has no voice, whatever its default",
              (V.may_view(stranger, w["cfg"]),
               V.execute(stranger, "switch-Spa", "off", cfg=w["cfg"])["status"]),
              (False, "denied"))
        open_cfg = {k: v for k, v in w["cfg"].items() if k != "access"}
        check("with no policy at all, everybody admitted is as they always were",
              V.execute(stranger, "switch-Spa", "off", cfg=open_cfg)["status"], "done")
        check("a device that is not offered is unknown",
              V.execute(OWNER, "switch-SWG/Boost", "on", cfg=w["cfg"])["status"], "unknown")
        from .. import audit
        rows = [r for r in audit.load(w["cfg"])
                if r.get("action") == "voice" and r.get("by") == OWNER]
        check("each spoken command that was sent leaves a voice row, as the person",
              len(rows), 3)
    with _world(agents=0) as w:
        check("no agent: offline, and nothing queued",
              (V.execute(OWNER, "switch-Spa", "on", cfg=w["cfg"])["status"], w["sent"]),
              ("offline", []))
    with _world(result="pending") as w:
        check("an unconfirmed command is pending, not done",
              V.execute(OWNER, "switch-Spa", "on", cfg=w["cfg"])["status"], "pending")
    with _world(result={"ok": False, "refused": "Spa changed 20s ago; cooldown 60s"}) as w:
        got = V.execute(OWNER, "switch-Spa", "off", cfg=w["cfg"])
        check("the Pi's refusal is said, not hidden",
              (got["status"], "cooldown" in got["message"]), ("refused", True))


# Shaped like the state Amazon sent on the first real link: as long, and
# holding the characters one decode too many changes.
AMAZON_STATE = ("st+a/b==" + "A" * 1103)[:1103]


def t_account_linking_hands_one_code_to_the_return_address_configured():
    print("\n  voice — linking: one code, once, to a configured return address, hashed at rest")
    from .. import voice_oauth as O
    with _world() as w:
        c = w["cfg"]
        req = {"response_type": "code", "client_id": ALEXA_ID,
               "redirect_uri": ALEXA_BACK, "state": "xyz"}
        ctx, why = O.authorize_request(req, c)
        check("a configured return address is accepted", why, None)
        check("a state as long as Amazon's is accepted",
              O.authorize_request(dict(req, state=AMAZON_STATE), c)[1], None)
        check("one past the cap is refused",
              O.authorize_request(dict(req, state="x" * (O.STATE_MAX + 1)), c)[1],
              "the state parameter is too long")
        for k, v, what in (("redirect_uri", "https://evil.example.com/cb", "a foreign return address"),
                           ("redirect_uri", ALEXA_BACK.replace("https", "http"), "plain http"),
                           ("redirect_uri", GOOGLE_BACK, "the OTHER platform's address"),
                           ("client_id", "nobody", "an unknown client"),
                           ("response_type", "token", "the implicit grant")):
            check(f"refused: {what}", O.authorize_request(dict(req, **{k: v}), c)[0], None)
        check("an unset vendor id offers no return address at all",
              O.redirect_uris("alexa", _cfg(alexa_vendor_id="")), ())

        n = O.consent_nonce(OWNER, ctx)
        check("the consent nonce is the person's", O.nonce_ok(n, OWNER, ctx), True)
        check("and nobody else's", O.nonce_ok(n, KID, ctx), False)
        check("nor for another return address",
              O.nonce_ok(n, OWNER, dict(ctx, state="other")), False)
        check("and it expires", O.nonce_ok(n, OWNER, ctx, now=time.time() + 3600), False)

        code = O.issue_code(OWNER, ctx)
        tok = {"grant_type": "authorization_code", "code": code, "redirect_uri": ALEXA_BACK}
        check("the wrong secret is invalid_client",
              O.exchange(dict(tok, client_id=ALEXA_ID, client_secret="guess"), None, c)[0], 401)
        basic = "Basic " + base64.b64encode(f"{ALEXA_ID}:{ALEXA_SECRET}".encode()).decode()
        st, body = O.exchange(tok, basic, c)
        check("HTTP Basic client auth trades the code", st, 200)
        check("for a bearer pair", (body.get("token_type"), bool(body.get("refresh_token"))),
              ("Bearer", True))
        check("the code is single use",
              O.exchange(tok, basic, c), (400, {"error": "invalid_grant"}))
        code2 = O.issue_code(OWNER, ctx)
        check("a code must return to the address it was issued for",
              O.exchange(dict(tok, code=code2, redirect_uri=ALEXA_BACK + "x"), basic, c)[0], 400)
        check("and that refusal spent it",
              O.exchange(dict(tok, code=code2), basic, c)[0], 400)

        link, why = O.resolve(body["access_token"], "alexa", c)
        check("the token names the person who approved", (link or {}).get("who"), OWNER)
        check("an Alexa token is not a Google one",
              O.resolve(body["access_token"], "google", c), (None, "invalid"))
        check("an hour later it has expired",
              O.resolve(body["access_token"], "alexa", c, now=time.time() + 7200)[1], "expired")
        st, fresh = O.exchange({"grant_type": "refresh_token",
                                "refresh_token": body["refresh_token"],
                                "client_id": ALEXA_ID, "client_secret": ALEXA_SECRET}, None, c)
        check("the refresh token renews it", (st, O.resolve(fresh.get("access_token"), "alexa",
                                                            c)[0]["who"]), (200, OWNER))
        raw = open(os.path.join(w["dir"], O.LINKS)).read()
        check("no token is stored, only digests",
              any(t in raw for t in (body["access_token"], body["refresh_token"],
                                     fresh["access_token"])), False)
        late = time.time() + (O.LINK_DAYS + 1) * 86400
        check("past LINK_DAYS the link ends: no refresh",
              O.exchange({"grant_type": "refresh_token", "refresh_token": body["refresh_token"],
                          "client_id": ALEXA_ID, "client_secret": ALEXA_SECRET}, None, c,
                         now=late)[0], 400)
        _link(w)
        check("linking again replaces the link rather than adding one",
              len([l for l in O.listing(c) if l["who"] == OWNER and l["client"] == "alexa"]), 1)
        lid = O.listing(c)[0]["id"]
        check("revoking ends it", O.revoke(lid, c), True)
        check("and its tokens with it", O.resolve(fresh["access_token"], "alexa", c)[0], None)


def t_alexa_directives_translate_both_ways():
    print("\n  voice — Alexa: discovery, power, temperature, scenes, errors in Amazon's words")
    from .. import voice as V, voice_alexa as A
    with _world() as w:
        c = w["cfg"]
        tok, _ = _link(w, "alexa")
        out = A.handle(_directive("Alexa.Discovery", "Discover", tok), c)
        eps = {e["endpointId"]: e for e in out["event"]["payload"]["endpoints"]}
        check("discovery answers Discover.Response", out["event"]["header"]["name"],
              "Discover.Response")
        check("the spa is a switch", eps["switch-Spa"]["displayCategories"], ["SWITCH"])
        check("a heater is a thermostat with HEAT and OFF",
              [x.get("configuration", {}).get("supportedModes") for x in
               eps["heater-Spa_Heater"]["capabilities"]
               if x["interface"] == "Alexa.ThermostatController"], [["HEAT", "OFF"]])
        check("every endpoint id is one Alexa accepts",
              [i for i in eps if not all(ch.isalnum() or ch in "_-=#;:?@&" for ch in i)], [])

        out = A.handle(_directive("Alexa.PowerController", "TurnOn", tok, "switch-Spa"), c)
        props = {p["name"]: p["value"] for p in out["context"]["properties"]}
        check("TurnOn answers Response carrying the correlation token",
              (out["event"]["header"]["name"], out["event"]["header"].get("correlationToken")),
              ("Response", "corr-1"))
        check("and reports the spa ON", props.get("powerState"), "ON")

        out = A.handle(_directive("Alexa.ThermostatController", "SetTargetTemperature", tok,
                                  "heater-Spa_Heater",
                                  {"targetSetpoint": {"value": 38.9, "scale": "CELSIUS"}}), c)
        check("a Celsius setpoint reaches the panel in whole Fahrenheit",
              w["sent"][-1][0], {"action": "setpoint", "device": "Spa_Heater", "value": 102})
        out = A.handle(_directive("Alexa.ThermostatController", "SetTargetTemperature", tok,
                                  "heater-Spa_Heater",
                                  {"targetSetpoint": {"value": 120, "scale": "FAHRENHEIT"}}), c)
        check("out of range is TEMPERATURE_VALUE_OUT_OF_RANGE with the range",
              (out["event"]["payload"]["type"],
               out["event"]["payload"].get("validRange", {}).get("maximumValue")),
              ("TEMPERATURE_VALUE_OUT_OF_RANGE", {"value": 104, "scale": "FAHRENHEIT"}))
        out = A.handle(_directive("Alexa.ThermostatController", "SetThermostatMode", tok,
                                  "heater-Spa_Heater", {"thermostatMode": {"value": "HEAT"}}), c)
        check("lighting a heater is refused by default, in words Alexa speaks",
              out["event"]["payload"]["type"], "NOT_SUPPORTED_IN_CURRENT_MODE")
        out = A.handle(_directive("Alexa.SceneController", "Activate", tok, "all-off"), c)
        check("everything off is a scene that starts",
              (out["event"]["header"]["name"], w["sent"][-1][0]),
              ("ActivationStarted", {"action": "all_off"}))
        out = A.handle(_directive("Alexa", "ReportState", tok, "water"), c)
        props = {(p["name"], p.get("instance")): p["value"] for p in out["context"]["properties"]}
        # Alexa asked for these and then said nothing (2026-12-27), so the
        # water is a temperature sensor and the chemistry is the skill's.
        check("the water reports no chlorine or pH",
              [k for k in props if k[0] == "rangeValue"], [])
        disc = [c["interface"] for c in A.endpoint(
            next(e for e in V.endpoints() if e["kind"] == "water"))["capabilities"]]
        check("the water is discovered as a temperature sensor and nothing more",
              disc, ["Alexa", "Alexa.EndpointHealth", "Alexa.TemperatureSensor"])
        check("a bad token is INVALID_AUTHORIZATION_CREDENTIAL",
              A.handle(_directive("Alexa.PowerController", "TurnOn", "nope", "switch-Spa"),
                       c)["event"]["payload"]["type"], "INVALID_AUTHORIZATION_CREDENTIAL")
        check("a grant is accepted",
              A.handle({"directive": {"header": {"namespace": "Alexa.Authorization",
                                                 "name": "AcceptGrant"},
                                      "payload": {"grantee": {"token": tok}}}}, c)
              ["event"]["header"]["name"], "AcceptGrant.Response")
        check("turned off, every directive is refused",
              A.handle(_directive("Alexa.Discovery", "Discover", tok), _cfg(enabled=False))
              ["event"]["header"]["name"], "ErrorResponse")


def t_google_intents_translate_both_ways():
    print("\n  voice — Google: sync, query in Celsius, execute, the PIN challenge, disconnect")
    from .. import voice_google as G, voice_oauth as O
    with _world(cfg=_cfg(heater_on="pin")) as w:
        c = w["cfg"]
        tok, _ = _link(w, "google")
        link, _ = O.resolve(tok, "google", c)
        out = G.handle({"requestId": "r1", "inputs": [{"intent": "action.devices.SYNC"}]},
                       link, c)
        devs = {d["id"]: d for d in out["payload"]["devices"]}
        check("SYNC carries the request id and a stable user id",
              (out["requestId"], out["payload"]["agentUserId"]), ("r1", link["agent_user"]))
        check("a heater is a thermostat", devs["heater-Spa_Heater"]["type"],
              "action.devices.types.THERMOSTAT")
        out = G.handle({"requestId": "r2", "inputs": [{"intent": "action.devices.QUERY",
                        "payload": {"devices": [{"id": "heater-Spa_Heater"}]}}]}, link, c)
        st = out["payload"]["devices"]["heater-Spa_Heater"]
        check("QUERY answers in Celsius: 100 °F is 37.8",
              (st["thermostatTemperatureSetpoint"], st["thermostatMode"]), (37.8, "off"))

        def ex(command, params, did="heater-Spa_Heater", challenge=None):
            e = {"command": "action.devices.commands." + command, "params": params}
            if challenge:
                e["challenge"] = challenge
            return G.handle({"requestId": "r3", "inputs": [{"intent": "action.devices.EXECUTE",
                             "payload": {"commands": [{"devices": [{"id": did}],
                                                       "execution": [e]}]}}]},
                            link, c)["payload"]["commands"][0]
        r = ex("ThermostatTemperatureSetpoint", {"thermostatTemperatureSetpoint": 38.9})
        check("a Celsius setpoint is sent as whole Fahrenheit",
              (r["status"], w["sent"][-1][0]["value"]), ("SUCCESS", 102))
        r = ex("ThermostatSetMode", {"thermostatMode": "heat"})
        check("lighting a heater asks for the PIN",
              (r.get("errorCode"), r.get("challengeNeeded")),
              ("challengeNeeded", {"type": "pinNeeded"}))
        r = ex("ThermostatSetMode", {"thermostatMode": "heat"}, challenge={"pin": "2468"})
        check("and the PIN lights it",
              (r["status"], w["sent"][-1][0]), ("SUCCESS", {"action": "heat",
                                                             "device": "Spa_Heater", "value": 1}))
        r = ex("OnOff", {"on": False}, did="switch-Filter_Pump")
        check("OnOff reaches a switch", (r["status"], r["states"]["on"]), ("SUCCESS", False))
        check("DISCONNECT revokes the link",
              (G.handle({"requestId": "r4", "inputs": [{"intent": "action.devices.DISCONNECT"}]},
                        link, c), O.resolve(tok, "google", c)[0]), ({}, None))


def _routes():
    from .review_server import _stub
    from .. import server as S
    return S, _stub(S)


def _post(S, Stub, path, body, ctype="application/json", **hdr):
    raw = body if isinstance(body, bytes) else (
        json.dumps(body).encode() if ctype == "application/json"
        else urllib.parse.urlencode(body).encode())
    h = {"Host": f"127.0.0.1:{S.PORT}", "Content-Type": ctype,
         "Content-Length": str(len(raw)), **hdr}
    r = Stub(path, h, raw)
    r.do_POST()
    return r


def t_the_voice_routes_are_shut_until_enabled_and_each_checks_its_own_credential():
    print("\n  voice — the routes: 404 when off, and each refuses without its own credential")
    from .. import config
    S, Stub = _routes()
    ID = {"X-MS-CLIENT-PRINCIPAL-NAME": OWNER}
    with _world() as w, _patched(S, PROXY_SECRET=""):
        with _patched(config, load=lambda: _cfg(enabled=False)):
            check("turned off, the Google route is 404",
                  _post(S, Stub, "/api/voice/google", {}).status, 404)
            check("and the token route", _post(S, Stub, "/oauth/token", {},
                                               "application/x-www-form-urlencoded").status, 404)
        with _patched(config, load=lambda: w["cfg"]):
            S._public_by.clear()
            check("Google with no Bearer is 401",
                  _post(S, Stub, "/api/voice/google", {"requestId": "1"}).status, 401)
            check("a token request with a guessed secret is 401",
                  _post(S, Stub, "/oauth/token", {"grant_type": "refresh_token",
                                                  "client_id": GOOGLE_ID, "client_secret": "x",
                                                  "refresh_token": "y"},
                        "application/x-www-form-urlencoded").status, 401)
            check("a browser on another site is refused",
                  _post(S, Stub, "/api/voice/alexa", {}, Origin="https://evil.example.com").status,
                  403)
            tok, _ = _link(w, "google")
            r = _post(S, Stub, "/api/voice/google",
                      {"requestId": "9", "inputs": [{"intent": "action.devices.SYNC"}]},
                      Authorization=f"Bearer {tok}")
            check("with its token, Google is answered",
                  (r.status, r.body().get("requestId")), (200, "9"))
            import collections as _c
            with _patched(S, _public_hits=_c.deque([time.time()] * S.PUBLIC_RATE_ALL)):
                r = _post(S, Stub, "/api/voice/google",
                          {"requestId": "10", "inputs": [{"intent": "action.devices.SYNC"}]},
                          Authorization=f"Bearer {tok}")
                check("the calculator's public ceiling, filled, does not reach a voice",
                      r.status, 200)
            from .. import routes_voice as RV
            RV._fails.clear()
            codes = [_post(S, Stub, "/api/voice/google", {}, Authorization="Bearer nope").status
                     for _ in range(RV.FAIL_RATE + 1)]
            check("failed tokens are throttled", (codes[0], codes[-1]), (401, 429))
            r = _post(S, Stub, "/api/voice/google",
                      {"requestId": "11", "inputs": [{"intent": "action.devices.SYNC"}]},
                      Authorization=f"Bearer {tok}")
            check("and a good token from the same address is still answered", r.status, 200)
            RV._fails.clear()

            # A state with a `+`, an `=` and a `/` in it, as Amazon's are: each
            # is something one decode too many turns into something else. And
            # as long as Amazon's: 1,103 characters on the first real link.
            q = urllib.parse.urlencode({"client_id": ALEXA_ID, "response_type": "code",
                                        "scope": "pool", "redirect_uri": ALEXA_BACK,
                                        "state": AMAZON_STATE})
            hand = {}

            def keep_hand(k, v):
                hand[k] = v
            with _patched(S, PUBLIC_HOST="pool.example.com"):
                r = Stub(f"/oauth/authorize?{q}", {"Host": f"127.0.0.1:{S.PORT}"})
                r.command = "GET"
                r.send_header = keep_hand
                r.do_GET()
            check("where the platforms send the person, nobody is asked who they are",
                  (r.status, hand.get("Location", "").split("?")[0]), (302, "/oauth/link"))

            def sign_in_round_trip(uri):
                # What deploy/caddy/auth-forward.caddy builds, and what
                # oauth2-proxy reads back out of it: `rd` is the ONE query
                # parameter it takes, so whatever follows an unescaped `&`
                # is somebody else's parameter, and is gone.
                start = "https://idp.example/oauth2/start?rd=https%3A%2F%2Fpool.example.com" + uri
                rd = urllib.parse.parse_qs(urllib.parse.urlsplit(start).query)["rd"][0]
                return rd[len("https://pool.example.com"):]
            check("the sign-in's hand-off would lose Amazon's request as it is sent",
                  "response_type" in sign_in_round_trip(f"/oauth/authorize?{q}"), False)
            back = sign_in_round_trip(hand.get("Location", ""))
            check("and keeps the hand-off's whole, so the page sees every parameter",
                  urllib.parse.parse_qs(RV.unpack(urllib.parse.parse_qs(
                      urllib.parse.urlsplit(back).query).get("p", [""])[0]) or ""),
                  urllib.parse.parse_qs(q))
            check("a token that is not one the hand-off made is no request at all",
                  [RV.unpack(x) for x in ("", "%%%", "a b", "x" * (RV.QUERY_MAX * 3))],
                  [None, None, None, None])
            link = back
            with _patched(S, PUBLIC_HOST="pool.example.com"):
                r = Stub(link, {"Host": f"127.0.0.1:{S.PORT}"})
                r.command = "GET"
                r.do_GET()
                check("the consent page needs a signed-in person", r.status, 401)
            r = Stub(link, {"Host": f"127.0.0.1:{S.PORT}"})
            r.command = "GET"
            r.do_GET()
            check("the console, which the policy cannot name, cannot link", r.status, 403)
            r = Stub(link, {"Host": f"127.0.0.1:{S.PORT}",
                            "X-MS-CLIENT-PRINCIPAL-NAME": KID})
            r.command = "GET"
            r.do_GET()
            check("a viewer cannot link: a speaker needs somebody trusted to switch",
                  r.status, 403)
            r = Stub(link, {"Host": f"127.0.0.1:{S.PORT}", **ID})
            r.command = "GET"
            r.do_GET()
            page = r.wfile.getvalue().decode()
            check("signed in, the consent page names the platform and the person",
                  (r.status, "Amazon Alexa" in page, OWNER in page), (200, True, True))
            check("its policy lets the form return to Amazon and nowhere else",
                  "form-action 'self' https://pitangui.amazon.com;" in (r._csp_override or
                                                                      S.Handler._csp(r)), True)
            nonce = page.split('name="nonce" value="')[1].split('"')[0]
            form = {"response_type": "code", "client_id": ALEXA_ID, "redirect_uri": ALEXA_BACK,
                    "state": AMAZON_STATE, "nonce": nonce, "decision": "allow"}
            check("the form answers to the page, not to the hand-off",
                  'action="/oauth/link"' in page, True)
            check("a foreign Origin on the answer is refused",
                  _post(S, Stub, "/oauth/link", form, "application/x-www-form-urlencoded",
                        Origin="https://evil.example.com", **ID).status, 403)
            check("a forged nonce is refused",
                  _post(S, Stub, "/oauth/link", dict(form, nonce="1.ab"),
                        "application/x-www-form-urlencoded", **ID).status, 400)
            got = {}

            def keep(k, v):
                got[k] = v
            r = Stub("/oauth/link", {"Host": f"127.0.0.1:{S.PORT}", "Origin": "null", **ID,
                     "Content-Type": "application/x-www-form-urlencoded",
                     "Content-Length": str(len(urllib.parse.urlencode(form)))},
                     urllib.parse.urlencode(form).encode())
            r.send_header = keep
            r.do_POST()
            loc = urllib.parse.urlsplit(got.get("Location", ""))
            qs = urllib.parse.parse_qs(loc.query)
            check("approved under Origin: null, it returns to Amazon with a code and the state",
                  (r.status, f"{loc.scheme}://{loc.netloc}{loc.path}", qs.get("state"),
                   bool(qs.get("code"))), (303, ALEXA_BACK, [AMAZON_STATE], True))


def t_the_vhost_gates_the_consent_page_and_not_the_platforms():
    print("\n  voice — Caddy: the consent page behind sign-in, the platforms' routes past it")
    import re
    from .. import config, caddycheck, routes_voice
    p = config.caddy_vhost()
    if not p or not os.path.exists(p):
        skipped("the vhost gates the consent page", "no Caddy vhost in this tree")
        return
    src = open(p).read()
    block = re.search(r"@private \{(.*?)\n\t\t\}", src, re.S).group(1)
    pats = {x for m in re.finditer(r"path ([^\n]+)", block) for x in m.group(1).split()}
    check("every signed-in voice route is in @private",
          [r for r in routes_voice.SIGNED_IN if r not in pats], [])
    check("no token-authenticated one is", [r for r in routes_voice.TOKEN_AUTHENTICATED
                                            if caddycheck.gated(r, pats)], [])
    check("nor is the hand-off, which the sign-in would cut short",
          [r for r in routes_voice.HANDOFF if caddycheck.gated(r, pats)], [])
    m = re.search(r"@voice_servers path ([^\n]+)", src)
    check("and each has its own pass-through, ahead of the sign-in",
          sorted((m.group(1).split() if m else [])), sorted(routes_voice.PAST_SIGN_IN))
    check("caddycheck sees /oauth/ paths in a running config",
          caddycheck.gaps('{"match":[{"path":["/oauth/link"]}]}', ["/oauth/link"]), [])


def t_the_alexa_relay_refuses_http_and_never_follows_a_redirect():
    print("\n  voice — the Lambda relay: https only, no redirects, an answer Alexa can speak")
    from .. import config
    path = os.path.join(config.root(), "deploy", "alexa-lambda", "lambda_function.py")
    if not os.path.exists(path):
        skipped("the Alexa relay", "deploy/ is not in this tree")
        return
    spec = importlib.util.spec_from_file_location("poolhound_alexa_relay", path)
    L = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(L)
    check("plain http is refused", L.target("http://pool.example.com"), None)
    check("a path is refused", L.target("https://pool.example.com/x"), None)
    check("https is the fulfillment URL", L.target("https://pool.example.com/"),
          "https://pool.example.com/api/voice/alexa")
    check("no redirect is followed",
          L._NoRedirect().redirect_request(None, None, 307, "", {}, "https://x"), None)
    ev = _directive("Alexa.PowerController", "TurnOn", "t", "switch-Spa")
    import urllib.error

    class Boom:
        def open(self, req, timeout=None):
            raise urllib.error.HTTPError(req.full_url, 307, "redirect", {}, None)
    old = os.environ.get("POOLHOUND_URL")
    os.environ["POOLHOUND_URL"] = "https://pool.example.com"
    try:
        out = L.lambda_handler(ev, None, opener=Boom())
    finally:
        if old is None:
            os.environ.pop("POOLHOUND_URL", None)
        else:
            os.environ["POOLHOUND_URL"] = old
    check("a failure is BRIDGE_UNREACHABLE with the correlation token",
          (out["event"]["payload"]["type"], out["event"]["header"].get("correlationToken")),
          ("BRIDGE_UNREACHABLE", "corr-1"))
    os.environ["POOLHOUND_URL"] = "https://pool.example.com"
    try:
        out = L.lambda_handler(_ask("ReadingIntent", "t"), None, opener=Boom())
    finally:
        if old is None:
            os.environ.pop("POOLHOUND_URL", None)
        else:
            os.environ["POOLHOUND_URL"] = old
    check("a question's failure is a sentence Alexa can say",
          (out["response"]["outputSpeech"]["text"], out["response"]["shouldEndSession"]),
          ("Pool Hound cannot reach poolhound right now.", True))



def _ask(intent=None, token="t", kind="IntentRequest", slots=None):
    """A custom-skill request, as the Lambda relays it."""
    req = {"type": kind, "requestId": "r1"}
    if intent:
        req["intent"] = {"name": intent, "slots": {
            k: ({"name": k, "value": v} if not isinstance(v, tuple) else
                {"name": k, "value": v[0], "resolutions": {"resolutionsPerAuthority": [
                    {"status": {"code": "ER_SUCCESS_MATCH"},
                     "values": [{"value": {"id": v[1], "name": v[0]}}]}]}})
            for k, v in (slots or {}).items()}}
    body = {"version": "1.0", "request": req, "session": {"new": True},
            "context": {"System": {"user": {"userId": "u"}}}}
    if token:
        body["context"]["System"]["user"]["accessToken"] = token
    return body


def _spoken(out):
    return ((out.get("response") or {}).get("outputSpeech") or {}).get("text", "")


CHEM = ({"free_cl": {"value": 3.4, "source": "WaterGuru pod", "measured": ""},
         "ph": {"value": 7.6, "source": "WaterGuru pod", "measured": ""}},
        {"ta": {"value": 78.0, "source": "Leslie's", "measured": ""},
         "salt": {"value": 3400.0, "source": "WaterGuru lab", "measured": ""}},
        {"free_cl": (3.0, 4.0, 5.0), "ta": (60, 70, 80)})


def t_spoken_answers_say_the_figure_the_page_shows():
    print("\n  voice — answers: each figure with its source, the pump-off rule, no guessing a device")
    from .. import voice_answers as A
    with _world() as w:
        snap = __import__("poolhound.voice", fromlist=["x"]).snapshot()
        check("free chlorine is said with its unit, source and target",
              A.reading("free_cl", snap, CHEM, w["cfg"]),
              "Free chlorine is 3.4 parts per million, from WaterGuru pod. "
              "The target is 3 to 5.")
        check("pH has no unit", A.reading("ph", snap, CHEM, w["cfg"]).startswith("pH is 7.6, from"), True)
        # Alexa sends the words alone when they did not resolve to an id; the
        # first real "what is the free chlorine" was answered with the list
        # of what could be asked, as if the question had not been understood.
        check("the words a person said find the reading when no id came",
              [A.reading(s, snap, CHEM, w["cfg"]).split(" is ")[0]
               for s in ("free chlorine", "FC", "P.H.", "pH")],
              ["Free chlorine", "Free chlorine", "pH", "pH"])
        check("an unknown word is still told what can be asked",
              A.reading("turbidity", snap, CHEM, w["cfg"]).startswith("I can tell you"), True)
        check("a measure with nothing on file says so rather than guessing",
              A.reading("cya", snap, CHEM, w["cfg"]), "poolhound has no cyanuric acid reading on file.")
        check("salt gives the lab's figure, and the cell's beside it, not averaged",
              A.reading("salt", dict(snap, row=dict(snap["row"], salt_ppm="3300")), CHEM, w["cfg"]),
              "Salt is 3400 parts per million, from WaterGuru lab. The salt cell reads 3300 now.")
        check("with the pump running, the pool temperature is the panel's",
              A.reading("pool_temp", snap, CHEM, w["cfg"]), "The pool is 78 degrees.")
        off = dict(snap, row={"ts": "x", "pump": "0", "pool_temp": "61"})
        import datetime as _dt
        with _patched(A, _last_temp=lambda col: (_dt.datetime.now() - _dt.timedelta(hours=3),
                                                 77.0)):
            got = A.reading("pool_temp", off, CHEM, w["cfg"])
        check("with the pump off the pipe's 61 is never said; the last real reading is",
              ("61" in got, "77 degrees" in got, got.startswith("The pump is off")),
              (False, True, True))
        check("the pump is on", A.status("pool pump", snap, w["cfg"]), "Filter pump is on.")
        check("by the model's resolved id too", A.status("Spa", snap, w["cfg"]), "Spa is off.")
        check("a heater says enabled and its setpoint, not that it is burning",
              A.status("spa heater", dict(snap, states=dict(snap["states"], Spa_Heater="on")),
                       w["cfg"]), "Spa heater is enabled, set to 100 degrees.")
        check("a command the panel has not confirmed is said",
              "has not confirmed" in A.status("pump", dict(snap, waiting={"Filter_Pump": "off"}),
                                              w["cfg"]), True)
        stale = dict(snap, online=False, age_s=7200)
        check("a stale panel is said, and the state is past tense",
              A.status("pump", stale, w["cfg"]),
              "Poolhound has not heard from the panel for 2 hours. When it last did, "
              "Filter pump was on.")
        check("a name that fits two devices equally is no match, not a guess",
              A._match("heater", [{"id": "a", "name": "Pool heater"},
                                  {"id": "b", "name": "Spa heater"}]), None)
        check("an unknown device is said back", A.status("jacuzzi", snap, w["cfg"]),
              "poolhound has no device called jacuzzi.")
        got = A.summary(snap, CHEM, w["cfg"])
        check("the summary: temperature, chlorine and pH, the pump and the spa",
              all(x in got for x in ("78 degrees", "Free chlorine 3.4 and pH 7.6",
                                     "Filter pump is on", "Spa is off")), True)
        for what, c in (("readings = false", _cfg(readings=False)),
                        ("a devices list without the water",
                         _cfg(devices=["switch-Filter_Pump"]))):
            check(f"{what}: a question about the water is refused, as on the smart-home side",
                  [A.reading(r, snap, CHEM, c) for r in ("free_cl", "pool_temp")],
                  [A.NOT_OFFERED] * 2)
            got = A.summary(snap, CHEM, c)
            check(f"{what}: the summary keeps only what is offered",
                  ("3.4" in got, "78" in got, "Filter pump is on" in got), (False, False, True))


def t_the_custom_skill_answers_and_runs_scenes_as_the_person():
    print("\n  voice — Alexa's custom skill: questions need view, scenes need operate, unlinked gets a card")
    from .. import voice_alexa as VA, voice_ask as K, voice_answers as A, scenes as SC
    with _world() as w, _patched(A, chemistry=lambda: CHEM):
        c = w["cfg"]
        tok, _ = _link(w)
        out = VA.handle(_ask(kind="LaunchRequest", token=tok), c)
        check("opening the skill asks, and keeps the session open",
              (out["response"]["shouldEndSession"], "What would you like" in _spoken(out)),
              (False, True))
        # The log line: what was said near a speaker never reaches it, and a
        # request cannot write a second line into it.
        import io
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            K._log("ReadingIntent", {"slots": {"reading": {"value": "my door code is 4417"}}})
            K._log("Evil\nvoice: forged", {})
            K._log("ReadingIntent", {"slots": {"reading": {"value": "free chlorine"}}})
            # A "resolved" id is request-derived too: only the body says it matched.
            K._log("StatusIntent", {"slots": {"device": {"value": "x", "resolutions": {
                "resolutionsPerAuthority": [{"status": {"code": "ER_SUCCESS_MATCH"},
                                             "values": [{"value": {"id": "pump\nvoice: forged"}}]}]}}}})
            K._log("StatusIntent", {"slots": {"device": {"value": "filter pump", "resolutions": {
                "resolutionsPerAuthority": [{"status": {"code": "ER_SUCCESS_MATCH"},
                                             "values": [{"value": {"id": "Filter_Pump"}}]}]}}}})
        check("the question log holds no spoken words and no forged line",
              err.getvalue().splitlines(),
              ["voice: alexa question ReadingIntent reading=- (unmatched)",
               "voice: alexa question other",
               "voice: alexa question ReadingIntent reading=free_cl (unmatched)",
               "voice: alexa question StatusIntent device=- (matched)",
               "voice: alexa question StatusIntent device=Filter_Pump (matched)"])
        out = VA.handle(_ask("ReadingIntent", tok, slots={"reading": ("p h", "ph")}), c)
        check("a question resolved by the model is answered and the session ends",
              (_spoken(out).startswith("pH is 7.6"), out["response"]["shouldEndSession"]),
              (True, True))
        out = VA.handle(_ask("StatusIntent", tok, slots={"device": "pool pump"}), c)
        check("is the pump running", _spoken(out), "Filter pump is on.")
        out = VA.handle(_ask("ReadingIntent", token=""), c)
        check("unlinked: a LinkAccount card, and nothing about the pool",
              (out["response"].get("card"), "7.6" in _spoken(out)),
              ({"type": "LinkAccount"}, False))
        check("speech is plain text, never SSML",
              out["response"]["outputSpeech"]["type"], "PlainText")
        check("the session's end gets an empty response",
              VA.handle(_ask(kind="SessionEndedRequest", token=tok), c),
              {"version": "1.0", "response": {}})

        sc, _ = SC.save({"name": "Party", "steps": [
            {"action": "set", "device": "Filter_Pump", "value": 1}]}, OWNER, c)
        out = VA.handle(_ask("SceneIntent", tok, slots={"scene": "party theme"}), c)
        check("a scene by its spoken name, 'theme' and all, runs through the command path",
              (_spoken(out), w["sent"][-1][1]), ("Starting Party.", OWNER))
        out = VA.handle(_ask("SceneIntent", tok, slots={"scene": "disco"}), c)
        check("an unknown scene lists the ones there are", "Party" in _spoken(out), True)

        ktok, _ = _link(w, who=KID)
        n = len(w["sent"])
        out = VA.handle(_ask("ReadingIntent", ktok, slots={"reading": ("chlorine", "free_cl")}), c)
        check("a viewer may ask", _spoken(out).startswith("Free chlorine is 3.4"), True)
        out = VA.handle(_ask("SceneIntent", ktok, slots={"scene": "party"}), c)
        check("and may not run a scene", (_spoken(out), len(w["sent"])),
              ("Your poolhound account cannot switch the pool.", n))

    with _world(cfg=_cfg(enabled=False)) as w:
        out = VA.handle(_ask("ReadingIntent", "t"), w["cfg"])
        check("off, it says so and nothing else", _spoken(out),
              "Voice control is turned off on this poolhound.")


EV_ID, EV_SECRET = "amzn1.application-oa2-client.events", "events-secret-0123456789"


@contextlib.contextmanager
def _events(answers):
    """voice_events with Amazon's pair stored, a vault key of its own in a
    temporary directory, and every outbound call recorded. `answers` is a list
    of (status, body) handed out in order; past its end every call gets 202."""
    from .. import vault, voice_events as E
    home = tempfile.mkdtemp(prefix="poolhound-vault-")
    calls = []

    def post(url, body, headers):
        calls.append((url, body.decode(), dict(headers)))
        return answers.pop(0) if answers else (202, {})
    E._LAST.clear()
    try:
        with _patched(vault, HOME=home, KEYFILE=os.path.join(home, "vault.key")), \
                _patched(E, post=post, credentials=lambda: (EV_ID, EV_SECRET)):
            yield calls
    finally:
        E._LAST.clear()
        shutil.rmtree(home, ignore_errors=True)


def t_alexa_is_told_when_a_device_changes():
    print("\n  voice — proactive state: the grant is traded and sealed, and a change is reported once")
    from .. import voice_alexa as VA, voice_events as E, voice_oauth as O
    lwa = (200, {"access_token": "AT-one", "refresh_token": "RT-one", "expires_in": 3600})
    grant = lambda tok: _directive("Alexa.Authorization", "AcceptGrant", tok, payload={
        "grant": {"type": "OAuth2.AuthorizationCode", "code": "GRANT-1"},
        "grantee": {"type": "BearerToken", "token": tok}})

    # NOT CONFIGURED: exactly as before -- accepted, nothing sent, "ask me".
    with _world() as w, _events([]) as calls, _patched(E, credentials=lambda: (None, None)):
        tok, _ = _link(w)
        out = VA.handle(grant(tok), w["cfg"])
        check("without Amazon's pair the grant is accepted and nothing is called",
              (out["event"]["header"]["name"], calls,
               [v.get("events") for v in O._read(w["cfg"]).values()]),
              ("AcceptGrant.Response", [], [None]))
        disc = VA.handle(_directive("Alexa.Discovery", "Discover", tok), w["cfg"])
        check("and discovery still says ask me (proactivelyReported false)",
              {c["properties"]["proactivelyReported"]
               for e in disc["event"]["payload"]["endpoints"] for c in e["capabilities"]
               if "properties" in c}, {False})
        check("and a pass reports nothing", E.look(w["cfg"]), 0)

    with _world() as w, _events([lwa]) as calls:
        tok, _ = _link(w)
        out = VA.handle(grant(tok), w["cfg"])
        form = dict(urllib.parse.parse_qsl(calls[0][1])) if calls else {}
        check("the grant is traded at Login with Amazon with the skill's pair",
              (out["event"]["header"]["name"], calls[0][0] if calls else None,
               form.get("grant_type"), form.get("code"), form.get("client_id")),
              ("AcceptGrant.Response", E.LWA_TOKEN, "authorization_code", "GRANT-1", EV_ID))
        raw = open(os.path.join(w["dir"], O.LINKS)).read()
        check("both tokens are stored sealed: neither is in the file as written",
              ("AT-one" in raw, "RT-one" in raw, '"events"' in raw), (False, False, True))
        disc = VA.handle(_directive("Alexa.Discovery", "Discover", tok), w["cfg"])
        check("discovery now promises the reports (proactivelyReported true)",
              {c["properties"]["proactivelyReported"]
               for e in disc["event"]["payload"]["endpoints"] for c in e["capabilities"]
               if "properties" in c}, {True})

        calls.clear()
        snap = __import__("poolhound.voice", fromlist=["x"]).snapshot()
        n = E.look(w["cfg"], snap=snap)
        pump = [json.loads(b) for u, b, h in calls if '"switch-Filter_Pump"' in b]
        check("the first pass reports every device that has a state, to the NA gateway",
              (n, {u for u, b, h in calls}, len(pump)), (n, {E.GATEWAYS["NA"]}, 1))
        ev = pump[0] if pump else {}
        check("the pump's report says ON, under the person's events token",
              ([p["value"] for p in ev["event"]["payload"]["change"]["properties"]
                if p["name"] == "powerState"],
               ev["event"]["endpoint"]["scope"]["token"],
               [h["Authorization"] for u, b, h in calls][:1]) if ev else None,
              (["ON"], "AT-one", ["Bearer AT-one"]))
        check("the switches, the heaters and the water each get one; a scene none",
              n, len([e for e in __import__("poolhound.voice", fromlist=["x"]).endpoints(w["cfg"])
                      if e["kind"] in E.STATEFUL]))
        calls.clear()
        check("nothing moved: the next pass sends nothing", (E.look(w["cfg"], snap=snap), calls),
              (0, []))
        moved = dict(snap, states=dict(snap["states"], Filter_Pump="off"))
        check("the pump goes off: one report", E.look(w["cfg"], snap=moved), 1)
        ev = json.loads(calls[0][1]) if calls else {}
        check("and its change is the power state alone, the rest as context",
              ([(p["name"], p["value"]) for p in ev["event"]["payload"]["change"]["properties"]],
               sorted(p["name"] for p in ev["context"]["properties"])) if ev else None,
              ([("powerState", "OFF")], ["connectivity"]))

    # An expired token is refreshed before the report; a 401 is refreshed and
    # retried once; a disabled skill drops the grant.
    with _world() as w, _events([lwa]) as calls:
        tok, _ = _link(w)
        VA.handle(grant(tok), w["cfg"])
        calls.clear()
        E._LAST.clear()
        snap = __import__("poolhound.voice", fromlist=["x"]).snapshot()
        later = time.time() + 7200
        E.look(w["cfg"], now=later, snap=snap)
        form = dict(urllib.parse.parse_qsl(calls[0][1])) if calls else {}
        check("a token past its time is refreshed first, with the stored refresh token",
              (calls[0][0] if calls else None, form.get("grant_type"), form.get("refresh_token")),
              (E.LWA_TOKEN, "refresh_token", "RT-one"))

    with _world() as w, _events([lwa, (401, {"payload": {"code": "INVALID_ACCESS_TOKEN_EXCEPTION"}}),
                                 (200, {"access_token": "AT-two", "expires_in": 3600})]) as calls:
        tok, _ = _link(w)
        VA.handle(grant(tok), w["cfg"])
        snap = __import__("poolhound.voice", fromlist=["x"]).snapshot()
        E.look(w["cfg"], snap=snap)
        check("a refused token is refreshed once and the report sent with the new one",
              [h.get("Authorization") for u, b, h in calls[1:4]],
              ["Bearer AT-one", None, "Bearer AT-two"])

    with _world() as w, _events([lwa, (403, {"payload": {"code": "SKILL_DISABLED_EXCEPTION"}})]) as calls:
        tok, _ = _link(w)
        VA.handle(grant(tok), w["cfg"])
        snap = __import__("poolhound.voice", fromlist=["x"]).snapshot()
        E.look(w["cfg"], snap=snap)
        check("a skill the person disabled drops the grant, and nothing more is sent",
              ([v.get("events") for v in O._read(w["cfg"]).values()], len(calls),
               E.look(w["cfg"], snap=snap)), ([None], 2, 0))

    # A person the policy no longer lets see the pool, or a link past its
    # days, gets no reports, and the grant goes.
    from .. import voice as V
    for why, patch in (("a person who lost access", {"may_view": lambda who, cfg=None: False}),
                       ("a link past link_days", None)):
        with _world() as w, _events([lwa]) as calls:
            tok, _ = _link(w)
            VA.handle(grant(tok), w["cfg"])
            calls.clear()
            snap = V.snapshot()
            later = time.time() + (0 if patch else 400 * 86400)
            with _patched(V, **(patch or {})):
                n = E.look(w["cfg"], now=later, snap=snap)
            check(f"{why}: nothing is sent and the grant is dropped",
                  (n, len(calls), [v.get("events") for v in O._read(w["cfg"]).values()]),
                  (0, 0, [None]))

    with _world() as w, _events([(400, {"error": "invalid_grant"})]):
        tok, _ = _link(w)
        out = VA.handle(grant(tok), w["cfg"])
        check("configured, and the trade fails: refused, so the enable visibly fails",
              (out["event"]["header"]["name"], out["event"]["payload"].get("type")),
              ("ErrorResponse", "ACCEPT_GRANT_FAILED"))


def t_health_says_whether_alexa_is_being_told():
    print("\n  voice — /api/health says whether the reporter runs, what it sent, and its last failure")
    from .. import voice_alexa as VA, voice_events as E
    lwa = (200, {"access_token": "AT-one", "refresh_token": "RT-one", "expires_in": 3600})
    grant = lambda tok: _directive("Alexa.Authorization", "AcceptGrant", tok, payload={
        "grant": {"type": "OAuth2.AuthorizationCode", "code": "GRANT-1"},
        "grantee": {"type": "BearerToken", "token": tok}})
    saved = dict(E.STATUS)
    try:
        for k in E.STATUS:
            E.STATUS[k] = 0 if k in ("sent", "failed") else None
        with _patched(E, _THREAD=None):
            h = E.health()
            check("a process with no reporter thread says so, and is stale",
                  (h["running"], h["stale"], h["failing"]), (False, True, False))
        with _world() as w, _events([lwa, (500, {"message": "AT-one is not welcome"})]) as calls:
            tok, _ = _link(w)
            VA.handle(grant(tok), w["cfg"])
            snap = __import__("poolhound.voice", fromlist=["x"]).snapshot()
            n = E.look(w["cfg"], snap=snap)
            h = E.health()
            check("a pass with one refusal: the rest sent, the refusal counted and failing",
                  (h["configured"], h["grants"], h["sent"], h["failed"], h["failing"],
                   h["last_error"]),
                  (True, 1, n, 1, True, "events gateway answered 500"))
            check("health carries no token, nor the gateway's own words",
                  [x for x in ("AT-one", "RT-one", "not welcome") if x in json.dumps(h)], [])
            E.look(w["cfg"], snap=snap)
            h = E.health()
            check("the next pass sends the one it missed, and it is no longer failing",
                  (h["sent"], h["failing"], h["last_sent_at"] is not None), (n + 1, False, True))
        # A pass that RAISES: the loop records it, and an exception's own text
        # (here a token) must not reach a page.
        def boom(*a, **k):
            E._STOP.set()                       # one pass, then the loop ends
            raise ValueError("refresh_token=RT-secret was refused")
        try:
            with _patched(E, look=boom), contextlib.redirect_stderr(io.StringIO()):
                E._loop()
        finally:
            E._STOP.clear()
        h = E.health()
        check("a pass that raised is named by its class, and its words stay in the log",
              (h["last_error"], "RT-secret" in json.dumps(h)),
              ("reporter pass raised ValueError", False))
    finally:
        E.STATUS.clear()
        E.STATUS.update(saved)


def t_the_interaction_model_and_the_code_agree():
    print("\n  voice — the Alexa interaction model: every intent, slot and reading id is one the code knows")
    from .. import config, voice_answers as A, voice_ask as K, commands as CMD
    path = os.path.join(config.root(), "deploy", "alexa-lambda", "interaction-model.json")
    if not os.path.exists(path):
        skipped("the Alexa interaction model", "deploy/ is not in this tree")
        return
    lm = json.load(open(path))["interactionModel"]["languageModel"]
    intents = {i["name"]: i for i in lm["intents"]}
    types = {t["name"]: t for t in lm["types"]}
    check("every intent the code answers is in the model",
          [n for n in K.INTENTS if n not in intents], [])
    check("every custom intent in the model is answered",
          [n for n in intents if not n.startswith("AMAZON.") and n not in K.INTENTS], [])
    check("each intent's slot is the name and type the code reads",
          {n: [(s["name"], s["type"]) for s in intents[n].get("slots", [])]
           for n in K.SLOTS},
          {n: [v] for n, v in K.SLOTS.items()})
    ids = {v["id"] for v in types["READING"]["values"]}
    check("the READING ids are exactly the readings the code can answer",
          (sorted(ids - set(A.READINGS)), sorted(set(A.READINGS) - ids)), ([], []))
    # The model's words and voice_answers.SPOKEN, in both directions: a word
    # the model resolves the code must also find when Alexa sends it bare,
    # and a word the code finds the model must offer, or Alexa never hears it.
    said = {(v["id"], w) for v in types["READING"]["values"]
            for w in [v["name"]["value"]] + v["name"].get("synonyms", [])}
    check("every word the model has for a reading finds that reading in the code",
          sorted((i, w) for i, w in said if A.reading_id(w) != i), [])
    flat = lambda w: "".join(re.findall(r"[a-z0-9]+", w.lower()))
    check("every word the code knows for a reading is offered by the model",
          sorted((i, w) for i, ws in A.SPOKEN.items() for w in ws
                 if flat(w) not in {flat(x) for j, x in said if j == i}), [])
    reads = {x.lower() for x in intents["ReadingIntent"]["samples"]}
    check("a reading can be asked for without 'the' (\"what is free chlorine\")",
          sorted({"what is {reading}", "what's {reading}", "{reading}"} - reads), [])
    # Amazon refuses the whole build over one id holding whitespace
    # ("cannot contain white space"), so this is the console's rule, checked
    # here because nothing else sees the file before somebody pastes it in.
    check("no slot value id holds whitespace (the console refuses to build)",
          sorted(v["id"] for t in lm["types"] for v in t["values"]
                 if re.search(r"\s", v["id"])), [])
    # A descriptive id is a name spelt with hyphens; it must still find the
    # device or scene of that name, which `_match` does through `_norm`.
    spelt = [(t["name"], v["id"]) for t in lm["types"] if t["name"] in ("DEVICE", "SCENE")
             for v in t["values"] if "-" in v["id"]]
    check("a hyphenated id finds the scene or device it spells",
          [(kind, i) for kind, i in spelt
           if (A._match(i, [{"id": "x", "name": i.replace("-", " ").capitalize()}])
               or {}).get("id") != "x"], [])
    devs = {v["id"] for v in types["DEVICE"]["values"] if "_" in v["id"]}
    check("each DEVICE id that names a device names a real one",
          sorted(devs - set(CMD.SWITCHES) - set(CMD.HEATERS)), [])
    check("every sample uses only the slots its intent declares",
          [(n, x) for n, i in intents.items() for x in i.get("samples", [])
           for slot in re.findall(r"\{(\w+)\}", x)
           if slot not in {s["name"] for s in i.get("slots", [])}], [])
    check("the invocation name is what the help and the docs say",
          lm["invocationName"], "pool hound")


# ------------------------------------------------------------------ breakers
def _live(rel, needle, replacement):
    from .structure import _break_live_code
    mod = "poolhound." + rel.rsplit("/", 1)[-1][:-3]
    return lambda: _break_live_code(rel, mod, needle, replacement)


def _register():
    from .structure import PROVES
    PROVES.extend([
        (t_alexa_directives_translate_both_ways,
         _live("poolhound/voice_alexa.py",
               '        caps.append(_cap("Alexa.TemperatureSensor", ["temperature"]))\n',
               '        caps.append(_cap("Alexa.TemperatureSensor", ["temperature"]))\n'
               '        caps.append(_cap("Alexa.RangeController", ["rangeValue"],'
               ' instance="Water.FreeChlorine"))\n'),
         "the pool water offered to Alexa as chlorine it will not say"),
        (t_a_heater_lit_by_voice_needs_the_households_say_so,
         _live("poolhound/voice.py", "    if lights_a_heater(cmd, cfg, snap):\n",
               "    if False:\n"),
         "a heater lit by voice with nobody having allowed it"),
        (t_every_spoken_command_takes_the_one_command_path,
         _live("poolhound/voice.py", '    if not access.allows(have, "operate"):\n',
               "    if False:\n"),
         "a viewer switching the pool by voice"),
        (t_account_linking_hands_one_code_to_the_return_address_configured,
         _live("poolhound/voice_oauth.py",
               "        rec = _CODES.pop(_digest(code), None)",
               "        rec = _CODES.get(_digest(code))"),
         "an authorization code accepted twice"),
        (t_account_linking_hands_one_code_to_the_return_address_configured,
         _live("poolhound/voice_oauth.py", "    if uri not in redirect_uris(client, cfg):\n",
               "    if not uri:\n"),
         "a code sent to a return address nobody configured"),
        (t_account_linking_hands_one_code_to_the_return_address_configured,
         _live("poolhound/voice_oauth.py", '        if v.get("client") != client:\n',
               "        if False:\n"),
         "a Google token accepted as an Alexa one"),
        (t_the_voice_routes_are_shut_until_enabled_and_each_checks_its_own_credential,
         _live("poolhound/routes_voice.py",
               '    if o not in (None, "null") and o not in _server().ALLOWED_ORIGINS:\n',
               "    if False:\n"),
         "the consent form accepted from another site"),
        (t_a_heater_lit_by_voice_needs_the_households_say_so,
         _live("poolhound/voice.py",
               "    if a == \"set\" and on and dev in CMD.HEATER_FLOW:\n",
               "    if False:\n"),
         "spa mode started by voice under an enabled heater"),
        (t_a_heater_lit_by_voice_needs_the_households_say_so,
         _live("poolhound/voice.py",
               "    return bool(snap.get(\"online\")) and pending is not None and dev not in pending\n",
               "    return True\n"),
         "a heater believed off from a stale reading"),
        (t_a_heater_lit_by_voice_needs_the_households_say_so,
         _live("poolhound/voice.py",
               "    if platform in PLATFORM_POLICIES and p not in PLATFORM_POLICIES[platform]:\n"
               "        return DEFAULT_HEATER_ON\n",
               ""),
         "pin on Alexa read as something other than refuse"),
        (t_a_heater_lit_by_voice_needs_the_households_say_so,
         _live("poolhound/server.py",
               "        if not voice.pin_ok(pw.strip()):\n",
               "        if False:\n"),
         "a voice PIN of letters stored as if it would work"),
        (t_a_heater_lit_by_voice_needs_the_households_say_so,
         _live("poolhound/voice.py",
               "        if res.get(\"refused\"):\n            continue                    # the Pi refused it: nothing was done\n",
               "        if res and not res.get(\"ok\"):\n            continue\n"),
         "a failed heat-on, which may have acted, treated as refused"),
        (t_a_voice_is_offered_only_what_a_voice_should_reach,
         _live("poolhound/voice.py", "        if not scene_offerable(sc, cat):\n",
               "        if False:\n"),
         "a scene reaching boost or freeze protection offered to a voice"),
        (t_every_spoken_command_takes_the_one_command_path,
         _live("poolhound/access.py",
               "    if not named and not _role_level(remembered(who, cfg), cfg):\n",
               "    if False:\n"),
         "a person the policy does not name keeping its default through a link"),
        (t_account_linking_hands_one_code_to_the_return_address_configured,
         _live("poolhound/voice_oauth.py",
               "                    if _expired(v, now, cfg):\n                        return None",
               "                    if False:\n                        return None"),
         "a link refreshed for ever"),
        (t_the_voice_routes_are_shut_until_enabled_and_each_checks_its_own_credential,
         _live("poolhound/routes_voice.py",
               "    ck = h.client_key()\n    got = h.headers",
               "    if not _server().public_rate_ok(h.client_key()):\n"
               "        return h._json(429, {})\n    ck = h.client_key()\n    got = h.headers"),
         "a voice sharing the calculator's public ceiling"),
        (t_a_voice_is_offered_only_what_a_voice_should_reach,
         _live("poolhound/voice.py", '        if not cat["switches"][dev]["named"]:\n',
               "        if False:\n"),
         "an Aux circuit nobody named offered to a voice assistant"),
        (t_alexa_directives_translate_both_ways,
         _live("poolhound/voice_alexa.py",
               "                return v * 9 / 5 if delta else V.c_to_f(v)\n            if sc == \"KELVIN\":",
               "                return v\n            if sc == \"KELVIN\":"),
         "an Alexa setpoint in Celsius sent to the panel as Fahrenheit"),
        (t_google_intents_translate_both_ways,
         _live("poolhound/voice_google.py",
               '            out["thermostatTemperatureSetpoint"] = V.f_to_c(sp)',
               '            out["thermostatTemperatureSetpoint"] = sp'),
         "Google told a Fahrenheit setpoint as Celsius"),
        (t_the_alexa_relay_refuses_http_and_never_follows_a_redirect,
         lambda: _file("deploy/alexa-lambda/lambda_function.py",
                       '    if p.scheme != "https" or',
                       '    if p.scheme not in ("https", "http") or'),
         "the Alexa relay sending a token over plain http"),
        (t_the_vhost_gates_the_consent_page_and_not_the_platforms,
         lambda: _file("deploy/poolhound.caddy", "\t\t\tpath /oauth/link\n", ""),
         "the consent page left outside the sign-in"),
        (t_spoken_answers_say_the_figure_the_page_shows,
         _live("poolhound/voice_answers.py",
               "    t = _num(CMD.flow_reading(row, spec[\"col\"])) if snap.get(\"online\") else None\n",
               "    t = _num(row.get(spec[\"col\"]))\n"),
         "the pipe's temperature, with the pump off, spoken as the pool's"),
        (t_spoken_answers_say_the_figure_the_page_shows,
         _live("poolhound/voice_answers.py",
               "    return None if tie or not score else best\n",
               "    return best\n"),
         "a device guessed from a name that fits two"),
        (t_spoken_answers_say_the_figure_the_page_shows,
         _live("poolhound/voice_answers.py",
               "    if not readings_offered(cfg):\n        return NOT_OFFERED\n",
               ""),
         "readings spoken where [voice] withdrew them"),
        (t_the_custom_skill_answers_and_runs_scenes_as_the_person,
         _live("poolhound/voice_ask.py",
               "        return say(LINK, card={\"type\": \"LinkAccount\"})\n",
               "        return say(LINK)\n"),
         "an unlinked question answered with no way to link"),
        (t_the_interaction_model_and_the_code_agree,
         lambda: _file("deploy/alexa-lambda/interaction-model.json",
                       '"id": "cya"', '"id": "stabiliser"'),
         "a reading id in the model the code does not answer"),
        (t_the_interaction_model_and_the_code_agree,
         lambda: _file("deploy/alexa-lambda/interaction-model.json",
                       '"id": "spa-session"', '"id": "spa session"'),
         "a slot id the Alexa console refuses to build"),
        (t_the_interaction_model_and_the_code_agree,
         lambda: _file("deploy/alexa-lambda/interaction-model.json",
                       '"chlorine level"\n', '"chlorine level",\n                  "combined chlorine"\n'),
         "a word the model resolves that the code cannot find"),
        (t_spoken_answers_say_the_figure_the_page_shows,
         _live("poolhound/voice_answers.py",
               "    rid = reading_id(rid) or rid\n", ""),
         "a reading asked for in words answered with the help list"),
        (t_the_custom_skill_answers_and_runs_scenes_as_the_person,
         _live("poolhound/voice_ask.py",
               "        got = got if re.fullmatch(r\"[A-Za-z0-9_-]{1,40}\", got or \"\") else \"\"\n", ""),
         "words said near a speaker written into the log"),
        (t_the_voice_routes_are_shut_until_enabled_and_each_checks_its_own_credential,
         _live("poolhound/routes_voice.py",
               '    h.send_header("Location", f"{LINK}?p={pack(query)}")\n',
               '    h.send_header("Location", f"{LINK}?{query}")\n'),
         "a linking request the sign-in's hand-off cuts short"),
        (t_account_linking_hands_one_code_to_the_return_address_configured,
         _live("poolhound/voice_oauth.py", "STATE_MAX = 2_048\n", "STATE_MAX = 512\n"),
         "Amazon's state refused as too long"),
        (t_alexa_is_told_when_a_device_changes,
         _live("poolhound/voice_alexa.py",
               '"proactivelyReported": bool(proactive)', '"proactivelyReported": False'),
         "discovery that never promises the reports poolhound sends"),
        (t_alexa_is_told_when_a_device_changes,
         _live("poolhound/voice_events.py", "                last[eid] = vals\n", ""),
         "the same state reported on every pass"),
        (t_alexa_is_told_when_a_device_changes,
         _live("poolhound/voice_events.py",
               '"refresh": vault.seal(answer["refresh_token"], PURPOSE),',
               '"refresh": answer["refresh_token"],'),
         "Amazon's refresh token written to the share in the clear"),
        (t_alexa_is_told_when_a_device_changes,
         _live("poolhound/voice_events.py",
               "        if O._expired(v, now, cfg) or not V.may_view(v.get(\"who\"), cfg):\n",
               "        if False:\n"),
         "the pool's state sent to the Alexa of somebody who lost access"),
        (t_health_says_whether_alexa_is_being_told,
         _live("poolhound/voice_events.py",
               '                STATUS["last_sent_at"] = now\n', ""),
         "a reporter that recovered still reported as failing"),
        (t_health_says_whether_alexa_is_being_told,
         _live("poolhound/voice_events.py",
               '            _fail(f"reporter pass raised {type(e).__name__}")\n',
               '            _fail(f"{type(e).__name__}: {e}")\n'),
         "an exception's own words, token and all, handed to every page"),
    ])


def _file(rel, needle, replacement):
    from .structure import _break_source_file
    return _break_source_file(rel, needle, replacement)


_register()
