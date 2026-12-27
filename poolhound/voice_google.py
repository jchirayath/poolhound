"""Google Home cloud-to-cloud fulfillment: intents in, payloads out.

A TRANSLATION, as voice_alexa.py is: voice.py decides, this says it in
Google's words. Google calls the fulfillment URL directly with the person's
access token as a Bearer header -- no relay -- and expects HTTP 200 with the
request's id for everything except a token it should refresh, which is a 401.

  action.devices.SYNC        every endpoint, as devices with traits
  action.devices.QUERY       their state
  action.devices.EXECUTE     OnOff, ThermostatTemperatureSetpoint,
                             TemperatureRelative, ThermostatSetMode, ActivateScene
  action.devices.DISCONNECT  the person unlinked in the Google Home app: the
                             link is revoked here as well

GOOGLE SPEAKS CELSIUS. Every temperature in a state or a command is Celsius
whatever the person hears; `thermostatTemperatureUnit: "F"` only changes what
the app shows. A setpoint arrives as 38.9 and is rounded to the panel's whole
degree, 102.

THE VOICE PIN is Google's two-factor challenge: an EXECUTE that voice.py
answers `pin_needed` goes back as `challengeNeeded: pinNeeded`, Google asks
for the digits, and sends the command again with `challenge.pin`.

Water chemistry is not offered here. Google's SensorState has no free
chlorine or pH, so the "Pool water" device reports its temperature only.
"""
from . import voice as V, voice_oauth as O

P = "action.devices."
T = P + "traits."


def device(ep):
    """One SYNC device."""
    k = ep["kind"]
    d = {"id": ep["id"], "name": {"name": ep["name"], "defaultNames": [ep["name"]]},
         "willReportState": False, "deviceInfo": {"manufacturer": "poolhound",
                                                  "model": k}}
    if k == "switch":
        d.update(type=P + "types.SWITCH", traits=[T + "OnOff"], attributes={})
    elif k == "heater":
        d.update(type=P + "types.THERMOSTAT", traits=[T + "TemperatureSetting"],
                 attributes={"availableThermostatModes": ["off", "heat"],
                             "thermostatTemperatureUnit": "F",
                             "thermostatTemperatureRange": {
                                 "minThresholdCelsius": V.f_to_c(ep["min"]),
                                 "maxThresholdCelsius": V.f_to_c(ep["max"])}})
    elif k in ("scene", "all_off"):
        d.update(type=P + "types.SCENE", traits=[T + "Scene"],
                 attributes={"sceneReversible": bool(ep.get("reversible"))})
    else:
        d.update(type=P + "types.SENSOR", traits=[T + "TemperatureControl"],
                 attributes={"temperatureRange": {"minThresholdCelsius": 0,
                                                  "maxThresholdCelsius": 50},
                             "temperatureUnitForUX": "F",
                             "queryOnlyTemperatureControl": True})
    return d


def states(ep, st, want=None):
    """The QUERY / EXECUTE state for one endpoint."""
    want = want or {}
    out = {"online": st["online"]}
    k = ep["kind"]
    if k == "switch":
        on = want.get("on", st.get("on"))
        if on is not None:
            out["on"] = bool(on)
    elif k == "heater":
        on = want.get("on", st.get("on"))
        if on is not None:
            out["thermostatMode"] = "heat" if on else "off"
        sp = want.get("setpoint", st.get("setpoint"))
        if sp is not None:
            out["thermostatTemperatureSetpoint"] = V.f_to_c(sp)
        if st.get("water") is not None:
            out["thermostatTemperatureAmbient"] = V.f_to_c(st["water"])
    elif k == "water":
        if st.get("water") is not None:
            out["temperatureAmbientCelsius"] = V.f_to_c(st["water"])
    return out


_ERROR = {
    "offline": "deviceOffline", "busy": "transientError", "refused": "actionNotAvailable",
    "policy": "actionNotAvailable", "denied": "authFailure", "unknown": "deviceNotFound",
    "unsupported": "functionNotSupported", "range": "valueOutOfRange",
    "pin_locked": "tooManyFailedAttempts",
}


def _op(command, params, ep):
    """(op, value) for one execution, or (None, None)."""
    c = command[len(P + "commands."):] if command.startswith(P + "commands.") else ""
    params = params or {}
    if c == "OnOff":
        return ("on" if params.get("on") else "off"), None
    if c == "ThermostatTemperatureSetpoint":
        try:
            return "setpoint", V.c_to_f(params.get("thermostatTemperatureSetpoint"))
        except (TypeError, ValueError):
            return "setpoint", None
    if c == "TemperatureRelative":
        if "thermostatTemperatureRelativeDegree" in params:
            try:
                return "adjust", float(params["thermostatTemperatureRelativeDegree"]) * 9 / 5
            except (TypeError, ValueError):
                return "adjust", None
        try:
            return "adjust", float(params.get("thermostatTemperatureRelativeWeight")) * 2
        except (TypeError, ValueError):
            return "adjust", None
    if c == "ThermostatSetMode":
        return {"heat": ("on", None), "on": ("on", None),
                "off": ("off", None)}.get(str(params.get("thermostatMode")), (None, None))
    if c == "ActivateScene":
        return ("deactivate" if params.get("deactivate") else "activate"), None
    return None, None


def _sync(link, cfg):
    return {"agentUserId": link.get("agent_user") or link["id"],
            "devices": [device(e) for e in V.endpoints(cfg)]}


def _query(inp, cfg):
    snap = V.snapshot()
    out = {}
    for d in ((inp.get("payload") or {}).get("devices") or []):
        did = str((d or {}).get("id") or "")
        ep = V.find(did, cfg)
        if ep is None:
            out[did] = {"online": False, "status": "ERROR", "errorCode": "deviceNotFound"}
            continue
        st = V.state(ep, snap)
        s = states(ep, st)
        s["status"] = "SUCCESS" if st["online"] else "OFFLINE"
        if not st["online"]:
            s["errorCode"] = "deviceOffline"
        out[did] = s
    return {"devices": out}


def _execute(inp, who, cfg):
    results = []
    for group in ((inp.get("payload") or {}).get("commands") or []):
        ids = [str((d or {}).get("id") or "") for d in (group.get("devices") or [])]
        for ex in (group.get("execution") or []):
            pin = (ex.get("challenge") or {}).get("pin")
            for did in ids:
                ep = V.find(did, cfg)
                if ep is None:
                    results.append({"ids": [did], "status": "ERROR",
                                    "errorCode": "deviceNotFound"})
                    continue
                op, value = _op(str(ex.get("command") or ""), ex.get("params"), ep)
                if op is None:
                    results.append({"ids": [did], "status": "ERROR",
                                    "errorCode": "functionNotSupported"})
                    continue
                got = V.execute(who, did, op, value, channel="Google", pin=pin,
                                cfg=cfg, pin_supported=True)
                results.append(_result(did, ep, got))
    return {"commands": results}


def _result(did, ep, got):
    s = got["status"]
    if s == "pin_needed":
        return {"ids": [did], "status": "ERROR", "errorCode": "challengeNeeded",
                "challengeNeeded": {"type": "pinNeeded"}}
    if s == "pin_wrong":
        return {"ids": [did], "status": "ERROR", "errorCode": "challengeNeeded",
                "challengeNeeded": {"type": "challengeFailedPinNeeded"}}
    if s not in ("done", "pending"):
        return {"ids": [did], "status": "OFFLINE" if s == "offline" else "ERROR",
                "errorCode": _ERROR.get(s, "transientError")}
    cmd = got.get("cmd") or {}
    want = {}
    if cmd.get("action") in ("set", "heat"):
        want["on"] = bool(cmd.get("value"))
    elif cmd.get("action") == "setpoint":
        want["setpoint"] = float(cmd["value"])
    out = {"ids": [did], "status": "SUCCESS" if s == "done" else "PENDING"}
    if ep["kind"] not in ("scene", "all_off"):
        out["states"] = states(ep, V.state(ep, V.snapshot()), want)
    return out


def handle(body, link, cfg=None):
    """One fulfillment request, for a person already resolved from their token."""
    req = body.get("requestId") if isinstance(body, dict) else None
    inputs = (body.get("inputs") if isinstance(body, dict) else None) or []
    who = link["who"]
    payload = {}
    for inp in inputs:
        if not isinstance(inp, dict):
            continue
        intent = inp.get("intent")
        if intent == P + "SYNC":
            payload = _sync(link, cfg)
        elif intent == P + "QUERY":
            payload = _query(inp, cfg)
        elif intent == P + "EXECUTE":
            payload = _execute(inp, who, cfg)
        elif intent == P + "DISCONNECT":
            O.revoke(link["id"], cfg, by=who)
            return {}
        else:
            payload = {"errorCode": "notSupported"}
    return {"requestId": str(req or ""), "payload": payload}
