"""Spoken answers: "what is the pH", "is the pump running", "start Party".

The platform-neutral half of asking poolhound something by voice. An adapter
(voice_ask.py for Alexa's custom skill) turns a request into one of three
questions -- a READING, a device's STATUS, a SUMMARY -- or a scene to run, and
speaks the sentence this module returns. Nothing here knows Amazon's shapes.

EVERY FIGURE IS ONE THE PAGE ALREADY SHOWS. Chemistry comes from
render.current_chemistry(), the reconciliation the AI assistant reads; panel
state from voice.snapshot(), which takes it where /api/health does; water
temperature through commands.flow_reading(), so a probe reading the equipment
pad with the pump off is never spoken as the pool. Nothing is recomputed,
and each figure is said with where it came from and how old it is, because
"pH 7.6" from a test three weeks ago is a different answer from this
morning's.

A READING NEEDS ONLY `view`, as on the Home tab; running a scene goes through
voice.execute(), with operate, the heater rule and the command path.
"""
import re

from . import commands as CMD
from . import voice as V

# What can be asked for, by the id the interaction model's READING slot
# resolves to. `kind` says where the figure lives; `unit` is how it is said.
READINGS = {
    "pool_temp": {"kind": "temp", "col": "pool_temp", "water": "the pool"},
    "spa_temp":  {"kind": "temp", "col": "spa_temp", "water": "the spa"},
    "free_cl":   {"kind": "daily", "unit": "parts per million"},
    "ph":        {"kind": "daily", "unit": ""},
    "salt":      {"kind": "lab", "unit": "parts per million"},
    "ta":        {"kind": "lab", "unit": "parts per million"},
    "cya":       {"kind": "lab", "unit": "parts per million"},
    "ch":        {"kind": "lab", "unit": "parts per million"},
}


# ------------------------------------------------------------------ wording
def _n(v):
    """A number as it is said: 7.6, 3.4, 78 -- never 78.0."""
    if v is None:
        return ""
    f = float(v)
    return f"{f:.0f}" if f == int(f) and abs(f) >= 10 else f"{f:.1f}".rstrip("0").rstrip(".")


def _ago(iso):
    from . import values
    a = values.ago(iso)
    return a.replace(" min ago", " minutes ago") if a else ""


def _since(age_s):
    if age_s is None:
        return "a long time"
    m = age_s / 60
    if m < 2:
        return "a minute"
    if m < 90:
        return f"{m:.0f} minutes"
    h = m / 60
    return f"{h:.0f} hours" if h < 36 else f"{h / 24:.0f} days"


def _name(m):
    from . import values
    return values.MEASURE_NAMES.get(m, m)


def _norm(s):
    return " ".join(re.findall(r"[a-z0-9]+", str(s or "").lower()))


def chemistry():
    """(daily, lab, targets), or three empty dicts when nothing can be read."""
    from . import render
    try:
        return render.current_chemistry()
    except Exception:                                   # noqa: BLE001
        return {}, {}, {}


def _last_temp(col):
    """(when, degF) of the newest sample in which `col` was the water's."""
    from . import render, saturation
    try:
        temps = saturation._water_temps(render.rows("samples.csv"), col)
    except Exception:                                   # noqa: BLE001
        return None
    return max(temps, key=lambda t: t[0]) if temps else None


# ------------------------------------------------------------------ readings
NOT_OFFERED = "This poolhound does not offer its readings to voice assistants."


def readings_offered(cfg=None):
    """The same switch the smart-home side obeys: the water endpoint is
    offered, which `[voice] readings = false` and a `devices` list without
    it both withdraw. A question is a second door to the same figures."""
    return V.find(V.WATER_ID, cfg) is not None


# WHAT A PERSON SAYS, for the case the model did not resolve it to an id.
# Alexa sends the words it heard and, when they matched a slot value or one
# of its synonyms, the value's id as well; with no match it sends the words
# alone, and an unknown id used to fall straight to "I can tell you ..." --
# an answer to a question nobody asked. The interaction model's values and
# synonyms are held to this table by a check, in both directions, so the two
# cannot drift into a word one of them knows and the other does not.
SPOKEN = {
    "pool_temp": ("temperature", "pool temperature", "water temperature", "temp",
                  "pool temp"),
    "spa_temp": ("spa temperature", "hot tub temperature", "spa temp"),
    "free_cl": ("free chlorine", "chlorine", "f c", "fc", "chlorine level"),
    "ph": ("p h", "ph", "p.h."),
    "salt": ("salt", "salinity", "salt level"),
    "ta": ("alkalinity", "total alkalinity", "t a", "ta"),
    "cya": ("stabilizer", "stabiliser", "cyanuric acid", "c y a", "conditioner"),
    "ch": ("calcium", "calcium hardness", "hardness"),
}


def reading_id(said):
    """An id, or the words a person said -> the reading's id, or "".

    Compared without spaces or punctuation, so "pH", "p h", "P.H." and "ph"
    are one word, as are "FC" and "f c"."""
    s = str(said or "").strip()
    if s in READINGS:
        return s
    flat = "".join(re.findall(r"[a-z0-9]+", s.lower()))
    for rid, words in SPOKEN.items():
        if flat in {"".join(re.findall(r"[a-z0-9]+", w)) for w in words}:
            return rid
    return ""


def reading(rid, snap=None, chem=None, cfg=None):
    """One reading, as a sentence."""
    if not readings_offered(cfg):
        return NOT_OFFERED
    rid = reading_id(rid) or rid
    spec = READINGS.get(rid)
    if spec is None:
        return ("I can tell you the pool or spa temperature, free chlorine, pH, "
                "salt, alkalinity, stabiliser or calcium.")
    snap = snap if snap is not None else V.snapshot()
    if spec["kind"] == "temp":
        return _temperature(spec, snap)
    daily, lab, tg = chem if chem is not None else chemistry()
    e = (daily if spec["kind"] == "daily" else lab).get(rid) or {}
    v = e.get("value")
    name = _name(rid)
    if v is None:
        return f"poolhound has no {name.lower()} reading on file."
    out = f"{name} is {_n(v)}{' ' + spec['unit'] if spec['unit'] else ''}"
    src, when = e.get("source"), _ago(e.get("measured"))
    if src or when:
        out += ", from " + " ".join(x for x in (src, when) if x)
    out += "."
    band = (tg or {}).get(rid)
    if band:
        out += f" The target is {_n(band[0])} to {_n(band[2])}."
    if rid == "salt":
        cell = _num(CMD.flow_reading((snap or {}).get("row") or {}, "salt_ppm"))
        if cell is not None and snap.get("online"):
            out += f" The salt cell reads {_n(cell)} now."
    return out


def _num(v):
    return V._num(v)


def _temperature(spec, snap):
    row = (snap or {}).get("row") or {}
    t = _num(CMD.flow_reading(row, spec["col"])) if snap.get("online") else None
    if t is not None:
        return f"{spec['water'].capitalize()} is {_n(t)} degrees."
    last = _last_temp(spec["col"])
    lead = ("The pump is off, so the water is not being read"
            if snap.get("online") else
            f"poolhound has not heard from the panel for {_since(snap.get('age_s'))}")
    if last is None:
        return f"{lead}, and there is no earlier reading of {spec['water']}."
    return (f"{lead}. When it was last read, "
            f"{_ago(last[0].isoformat()) or 'earlier'}, {spec['water']} was "
            f"{_n(last[1])} degrees.").replace("  ", " ")


# ------------------------------------------------------------------ status
def device(spoken, cfg=None):
    """The switch or heater endpoint `spoken` names, or None."""
    eps = [e for e in V.endpoints(cfg) if e["kind"] in ("switch", "heater")]
    return _match(spoken, eps)


def scene(spoken, cfg=None):
    """The scene (or the all-off) endpoint `spoken` names, or None."""
    eps = [e for e in V.endpoints(cfg) if e["kind"] in ("scene", "all_off")]
    return _match(spoken, eps)


def _match(spoken, eps):
    """By id (a slot the model resolved), then name, then the most words shared.

    A spoken name is never close to its label by accident -- "spa" and "spa
    light" share a word -- so a tie is no match rather than a guess, and a
    word like "the" or "theme" counts for nothing."""
    s = str(spoken or "").strip()
    if not s:
        return None
    for e in eps:
        if s in (e["id"], e.get("device")):
            return e
    want = _norm(s)
    for e in eps:
        if _norm(e["name"]) == want:
            return e
    filler = {"the", "a", "my", "pool", "theme", "scene", "mode", "on", "off", "please"}
    words = set(want.split()) - filler or set(want.split())
    best, score, tie = None, 0, False
    for e in eps:
        have = set(_norm(e["name"]).split())
        n = len(words & have)
        if n > score:
            best, score, tie = e, n, False
        elif n == score and n:
            tie = True
    return None if tie or not score else best


def status(spoken, snap=None, cfg=None):
    """"Is the pump running": one device's state, as a sentence."""
    ep = device(spoken, cfg)
    if ep is None:
        return f"poolhound has no device called {spoken}." if spoken else \
            "Which device? For example, the pool pump or the spa."
    snap = snap if snap is not None else V.snapshot()
    return _state_sentence(ep, snap)


def _state_sentence(ep, snap):
    st = V.state(ep, snap)
    name = ep["name"]
    waiting = (snap.get("waiting") or {}).get(ep["device"])
    lead = ""
    if not st["online"]:
        lead = (f"poolhound has not heard from the panel for {_since(st['age_s'])}. "
                f"When it last did, ")
    if st["on"] is None:
        out = f"{lead}the panel has not said whether {name} is on."
        return out[0].upper() + out[1:]
    word = "on" if st["on"] else "off"
    if ep["kind"] == "heater":
        word = "enabled" if st["on"] else "off"
        sp = st.get("setpoint")
        out = f"{lead}{name} was {word}" if lead else f"{name} is {word}"
        out += f", set to {_n(sp)} degrees." if sp is not None else "."
    else:
        out = f"{lead}{name} was {word}." if lead else f"{name} is {word}."
    if waiting:
        out += (f" It was just asked to turn {waiting}; the panel has not "
                f"confirmed it yet.") if waiting in ("on", "off") else \
            f" It was just asked for {waiting} degrees; the panel has not confirmed it yet."
    return out[0].upper() + out[1:]


# ------------------------------------------------------------------ summary
SUMMARY_DEVICES = ("Filter_Pump", "Spa")


def summary(snap=None, chem=None, cfg=None):
    """"How's the pool": the temperature, chlorine and pH, and what is running."""
    snap = snap if snap is not None else V.snapshot()
    parts = []
    offered = readings_offered(cfg)
    daily, lab, tg = (chem if chem is not None else chemistry()) if offered else ({}, {}, {})
    if offered:
        parts.append(reading("pool_temp", snap, (daily, lab, tg), cfg))
    fc, ph = (daily.get("free_cl") or {}), (daily.get("ph") or {})
    if fc.get("value") is not None or ph.get("value") is not None:
        bits = []
        if fc.get("value") is not None:
            bits.append(f"free chlorine {_n(fc['value'])}")
        if ph.get("value") is not None:
            bits.append(f"pH {_n(ph['value'])}")
        src = fc.get("source") or ph.get("source")
        when = _ago(fc.get("measured") or ph.get("measured"))
        line = " and ".join(bits)
        parts.append(line[0].upper() + line[1:]
                     + (f", from {' '.join(x for x in (src, when) if x)}" if src or when else "")
                     + ".")
    eps = {e.get("device"): e for e in V.endpoints(cfg) if e["kind"] == "switch"}
    for dev in SUMMARY_DEVICES:
        if dev in eps:
            parts.append(_state_sentence(eps[dev], snap))
    return " ".join(parts) or NOT_OFFERED


# ------------------------------------------------------------------ scenes
def run_scene(who, spoken, stop=False, cfg=None, channel="Alexa"):
    """Start (or stop) the scene `spoken` names: through voice.execute()."""
    ep = scene(spoken, cfg)
    if ep is None:
        names = [e["name"] for e in V.endpoints(cfg) if e["kind"] == "scene"]
        return (f"poolhound has no scene called {spoken}. "
                + (f"The scenes are: {', '.join(names)}." if names else
                   "No scene is offered to a voice."))
    if stop and not ep.get("reversible"):
        return f"{ep['name']} has nothing to stop."
    got = V.execute(who, ep["id"], "deactivate" if stop else "activate",
                    channel=channel, cfg=cfg)
    return spoken_outcome(got, ep["name"], stop)


def spoken_outcome(got, name, stop=False):
    st, msg = got.get("status"), got.get("message") or ""
    verb = "Stopping" if stop else "Starting"
    if st == "done":
        return f"{verb} {name}."
    if st == "pending":
        return f"{name} has been sent to the panel; it has not confirmed it yet."
    if st == "offline":
        return "poolhound cannot reach the panel right now, so nothing was changed."
    if st == "busy":
        return "Too many commands just now. Try again in a minute."
    if st == "denied":
        return "Your poolhound account cannot switch the pool."
    if st == "policy":
        return f"{name} would light a heater, which this poolhound does not allow by voice."
    return f"{name} was not run: {msg}." if msg else f"{name} was not run."
