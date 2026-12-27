"""Alexa Smart Home (payload version 3): directives in, events out.

A TRANSLATION, NOTHING MORE. What is offered, what state it is in and whether
a command is allowed are voice.py's answers; this file says them in Amazon's
words. Amazon delivers a Smart Home skill's directives to an AWS Lambda
function and nowhere else, so deploy/alexa-lambda/ forwards each one here
unchanged and returns what this answers. The Lambda holds no secret: the
person's access token travels inside the directive, and this is where it is
checked.

  Alexa.Discovery      Discover                      every endpoint
  Alexa.Authorization  AcceptGrant                   traded for an events token (voice_events.py)
  Alexa                ReportState                   StateReport
  Alexa.PowerController TurnOn / TurnOff             switches and heaters
  Alexa.ThermostatController SetTargetTemperature,
                       AdjustTargetTemperature,
                       SetThermostatMode             heaters
  Alexa.SceneController Activate / Deactivate        scenes and "everything off"

The water's free chlorine and pH are offered as two read-only RangeController
instances on the "Pool water" endpoint beside its TemperatureSensor, so "Alexa,
what is the pool water's chlorine" can be answered. Neither is a unit Alexa
knows, so no unitOfMeasure is claimed.
"""
import datetime as dt
import uuid

from . import voice as V, voice_oauth as O

PAYLOAD_VERSION = "3"
MANUFACTURER = "poolhound"
FC_INSTANCE, PH_INSTANCE = "Water.FreeChlorine", "Water.pH"


def _iso(t=None):
    t = t or dt.datetime.now(dt.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def _header(namespace, name, correlation=None):
    h = {"namespace": namespace, "name": name, "payloadVersion": PAYLOAD_VERSION,
         "messageId": str(uuid.uuid4())}
    if correlation:
        h["correlationToken"] = correlation
    return h


def _cap_(interface, props=None, proactive=False, **extra):
    c = {"type": "AlexaInterface", "interface": interface, "version": "3"}
    if props is not None:
        # PROACTIVE ONLY WHEN IT IS TRUE. Saying it obliges poolhound to send
        # ChangeReports, so it is said only where voice_events can (`proactive`
        # is voice_events.configured()); otherwise "ask me", as before.
        c["properties"] = {"supported": [{"name": p} for p in props],
                           "proactivelyReported": bool(proactive), "retrievable": True}
    c.update(extra)
    return c


_cap = _cap_


def _friendly(*names):
    return {"friendlyNames": [{"@type": "text", "value": {"text": n, "locale": "en-US"}}
                              for n in names]}


def endpoint(ep, proactive=False):
    """One Discover.Response endpoint."""
    def _cap(interface, props=None, **extra):
        return _cap_(interface, props, proactive, **extra)
    caps = [_cap("Alexa"), _cap("Alexa.EndpointHealth", ["connectivity"])]
    k = ep["kind"]
    if k == "switch":
        cats = ["SWITCH"]
        caps.append(_cap("Alexa.PowerController", ["powerState"]))
    elif k == "heater":
        cats = ["THERMOSTAT"]
        caps += [_cap("Alexa.PowerController", ["powerState"]),
                 _cap("Alexa.ThermostatController", ["targetSetpoint", "thermostatMode"],
                      configuration={"supportedModes": ["HEAT", "OFF"],
                                     "supportsScheduling": False}),
                 _cap("Alexa.TemperatureSensor", ["temperature"])]
    elif k in ("scene", "all_off"):
        cats = ["SCENE_TRIGGER"]
        caps = [_cap("Alexa"),
                _cap("Alexa.SceneController",
                     supportsDeactivation=bool(ep.get("reversible")))]
    else:                                                # water
        cats = ["TEMPERATURE_SENSOR"]
        caps.append(_cap("Alexa.TemperatureSensor", ["temperature"]))
        for inst, names, hi in ((FC_INSTANCE, ("chlorine", "free chlorine"), 20),
                                (PH_INSTANCE, ("pH", "P H"), 14)):
            c = _cap("Alexa.RangeController", ["rangeValue"], instance=inst,
                     capabilityResources=_friendly(*names),
                     configuration={"supportedRange": {"minimumValue": 0,
                                                       "maximumValue": hi,
                                                       "precision": 0.1}})
            c["properties"]["nonControllable"] = True
            caps.append(c)
    return {"endpointId": ep["id"], "manufacturerName": MANUFACTURER,
            "friendlyName": ep["name"],
            "description": f"{ep['name']}, through poolhound",
            "displayCategories": cats, "capabilities": caps}


def _prop(namespace, name, value, age_s, instance=None):
    p = {"namespace": namespace, "name": name, "value": value,
         "timeOfSample": _iso(),
         "uncertaintyInMilliseconds": int((age_s or 0) * 1000)}
    if instance:
        p["instance"] = instance
    return p


def _temp(f):
    return {"value": round(f, 1), "scale": "FAHRENHEIT"}


def properties(ep, st, want=None):
    """The context properties for one endpoint. `want` overrides a value the
    panel has not confirmed yet -- what was asked -- with a wide uncertainty."""
    age = st.get("age_s")
    out = [_prop("Alexa.EndpointHealth", "connectivity",
                 {"value": "OK" if st["online"] else "UNREACHABLE"}, 0)]
    want = want or {}
    k = ep["kind"]
    if k in ("switch", "heater"):
        on = want.get("on", st.get("on"))
        if on is not None:
            out.append(_prop("Alexa.PowerController", "powerState",
                             "ON" if on else "OFF", 60 if "on" in want else age))
    if k == "heater":
        on = want.get("on", st.get("on"))
        if on is not None:
            out.append(_prop("Alexa.ThermostatController", "thermostatMode",
                             "HEAT" if on else "OFF", 60 if "on" in want else age))
        sp = want.get("setpoint", st.get("setpoint"))
        if sp is not None:
            out.append(_prop("Alexa.ThermostatController", "targetSetpoint",
                             _temp(sp), 60 if "setpoint" in want else age))
    if k in ("heater", "water") and st.get("water") is not None:
        out.append(_prop("Alexa.TemperatureSensor", "temperature", _temp(st["water"]), age))
    if k == "water":
        for inst, key in ((FC_INSTANCE, "free_cl"), (PH_INSTANCE, "ph")):
            if st.get(key) is not None:
                out.append(_prop("Alexa.RangeController", "rangeValue", st[key], age,
                                 instance=inst))
    return out


# ------------------------------------------------------------------ errors
_ERROR = {
    "offline": "ENDPOINT_UNREACHABLE", "busy": "RATE_LIMIT_EXCEEDED",
    "refused": "NOT_SUPPORTED_IN_CURRENT_MODE", "policy": "NOT_SUPPORTED_IN_CURRENT_MODE",
    "pin_needed": "NOT_SUPPORTED_IN_CURRENT_MODE", "pin_wrong": "NOT_SUPPORTED_IN_CURRENT_MODE",
    "pin_locked": "TOO_MANY_FAILED_ATTEMPTS", "denied": "INSUFFICIENT_PERMISSIONS",
    "unknown": "NO_SUCH_ENDPOINT", "unsupported": "INVALID_DIRECTIVE",
    "range": "VALUE_OUT_OF_RANGE",
}


def error(kind, message, correlation=None, endpoint_id=None, extra=None):
    ev = {"header": _header("Alexa", "ErrorResponse", correlation),
          "payload": {"type": kind, "message": str(message)[:400], **(extra or {})}}
    if endpoint_id:
        ev["endpoint"] = {"endpointId": endpoint_id}
    return {"event": ev}


def _from_outcome(got, ep, correlation):
    kind = _ERROR.get(got["status"], "INTERNAL_ERROR")
    extra = {}
    if kind == "NOT_SUPPORTED_IN_CURRENT_MODE":
        extra["currentDeviceMode"] = "OTHER"
    if got["status"] == "range" and "min" in got:
        if ep["kind"] == "heater":
            kind = "TEMPERATURE_VALUE_OUT_OF_RANGE"
            extra["validRange"] = {"minimumValue": _temp(got["min"]),
                                   "maximumValue": _temp(got["max"])}
        else:
            extra["validRange"] = {"minimumValue": got["min"], "maximumValue": got["max"]}
    return error(kind, got["message"] or got["status"], correlation, ep["id"], extra)


# ------------------------------------------------------------------ tokens
def token_of(directive):
    """Where this directive carries the person's access token."""
    ep = directive.get("endpoint") or {}
    pl = directive.get("payload") or {}
    for scope in (ep.get("scope"), pl.get("scope"), pl.get("grantee")):
        if isinstance(scope, dict) and scope.get("token"):
            return str(scope["token"])
    return ""


# ------------------------------------------------------------------ handling
def _op(namespace, name, payload, ep):
    """(op, value) for one directive, or (None, None)."""
    if namespace == "Alexa.PowerController":
        return {"TurnOn": ("on", None), "TurnOff": ("off", None)}.get(name, (None, None))
    if namespace == "Alexa.SceneController":
        return {"Activate": ("activate", None),
                "Deactivate": ("deactivate", None)}.get(name, (None, None))
    if namespace == "Alexa.ThermostatController":
        def deg(t, delta=False):
            v = float((t or {}).get("value"))
            sc = str((t or {}).get("scale") or "FAHRENHEIT").upper()
            if sc == "CELSIUS":
                return v * 9 / 5 if delta else V.c_to_f(v)
            if sc == "KELVIN":
                return v * 9 / 5 if delta else V.c_to_f(v - 273.15)
            return v
        try:
            if name == "SetTargetTemperature":
                return "setpoint", deg(payload.get("targetSetpoint"))
            if name == "AdjustTargetTemperature":
                return "adjust", deg(payload.get("targetSetpointDelta"), delta=True)
        except (TypeError, ValueError):
            return "setpoint", None
        if name == "SetThermostatMode":
            mode = str(((payload.get("thermostatMode") or {}).get("value") or "")).upper()
            return {"HEAT": ("on", None), "OFF": ("off", None)}.get(mode, (None, None))
    return None, None


def handle(body, cfg=None, now=None, resolved=None):
    """One directive -> one event. Always a dict, for the Lambda to return.

    `resolved` is (link, why) when the route already looked the token up.
    A custom-skill request (`request`, not `directive`) is voice_ask's."""
    from . import voice_ask
    if voice_ask.is_custom(body):
        return voice_ask.handle(body, cfg, now, resolved)
    d = (body or {}).get("directive") if isinstance(body, dict) else None
    if not isinstance(d, dict):
        return error("INVALID_DIRECTIVE", "not an Alexa directive")
    h = d.get("header") or {}
    ns, name, corr = h.get("namespace"), h.get("name"), h.get("correlationToken")
    eid = (d.get("endpoint") or {}).get("endpointId")
    if not V.enabled(cfg):
        return error("INVALID_AUTHORIZATION_CREDENTIAL",
                     "voice control is turned off on this poolhound", corr, eid)
    link, why = resolved if resolved is not None else O.resolve(token_of(d), "alexa", cfg, now)
    if link is None:
        return error("EXPIRED_AUTHORIZATION_CREDENTIAL" if why == "expired"
                     else "INVALID_AUTHORIZATION_CREDENTIAL",
                     "this link is not valid; link the skill again", corr, eid)
    who = link["who"]
    if not V.may_view(who, cfg):
        return error("INVALID_AUTHORIZATION_CREDENTIAL",
                     f"{who} no longer has access to poolhound", corr, eid)

    if ns == "Alexa.Discovery" and name == "Discover":
        from . import voice_events
        pro = voice_events.configured(cfg)
        return {"event": {"header": _header("Alexa.Discovery", "Discover.Response"),
                          "payload": {"endpoints": [endpoint(e, pro)
                                                    for e in V.endpoints(cfg)]}}}
    if ns == "Alexa.Authorization" and name == "AcceptGrant":
        from . import voice_events
        grant = (d.get("payload") or {}).get("grant") or {}
        why = voice_events.accept_grant(link, grant.get("code"), cfg, now)
        if why:
            return {"event": {"header": _header("Alexa.Authorization", "ErrorResponse"),
                              "payload": {"type": "ACCEPT_GRANT_FAILED",
                                          "message": f"poolhound could not accept the grant: {why}"}}}
        return {"event": {"header": _header("Alexa.Authorization", "AcceptGrant.Response"),
                          "payload": {}}}

    ep = V.find(eid, cfg)
    if ep is None:
        return error("NO_SUCH_ENDPOINT", "poolhound offers no such device", corr, eid)

    if ns == "Alexa" and name == "ReportState":
        st = V.state(ep, V.snapshot())
        return {"event": {"header": _header("Alexa", "StateReport", corr),
                          "endpoint": {"endpointId": eid}, "payload": {}},
                "context": {"properties": properties(ep, st)}}

    op, value = _op(ns, name, d.get("payload") or {}, ep)
    if op is None:
        return error("INVALID_DIRECTIVE", f"{ns}.{name} is not something poolhound does",
                     corr, eid)
    got = V.execute(who, eid, op, value, channel="Alexa", cfg=cfg, pin_supported=False)
    if got["status"] not in ("done", "pending"):
        return _from_outcome(got, ep, corr)

    if ep["kind"] in ("scene", "all_off"):
        started = "ActivationStarted" if op == "activate" else "DeactivationStarted"
        return {"event": {"header": _header("Alexa.SceneController", started, corr),
                          "endpoint": {"endpointId": eid},
                          "payload": {"cause": {"type": "VOICE_INTERACTION"},
                                      "timestamp": _iso()}},
                "context": {}}
    cmd = got.get("cmd") or {}
    want = {}
    if cmd.get("action") in ("set", "heat"):
        want["on"] = bool(cmd.get("value"))
    elif cmd.get("action") == "setpoint":
        want["setpoint"] = float(cmd["value"])
    st = V.state(ep, V.snapshot())
    return {"event": {"header": _header("Alexa", "Response", corr),
                      "endpoint": {"endpointId": eid}, "payload": {}},
            "context": {"properties": properties(ep, st, want)}}
