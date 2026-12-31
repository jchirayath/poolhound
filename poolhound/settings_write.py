"""Writing Settings: what each setting accepts, why a value is refused, and the
TOML editor that changes config.toml one line at a time without losing the
rest of the file.

server.py re-exports every name here.
"""
import math, os, re
from . import config
from . import weather
from . import locking
import tomllib


def _s(v):
    """Whatever arrived, as text. JSON is not a form.

    `(data.get("chemical") or "").strip()` reads as careful and is not: it
    handles None and handles nothing else, because JSON carries numbers,
    booleans, lists and objects where a form carries only strings. A body of
    {"chemical": 5} reached `.strip()` on an int and raised AttributeError out
    of the handler — measured across a sweep of type-confusion probes, 11 of 14
    closed the connection with no HTTP status at all.

    So every untrusted field is read through this, and a wrong TYPE becomes the
    ordinary wrong-VALUE refusal the route already knows how to give: 5 becomes
    "5" and comes back as "unknown chemical '5'", which is both true and
    actionable. Lists and objects stringify into something no validator accepts,
    which is the correct outcome for them too.
    """
    return "" if v is None else str(v)


def _num(v):
    """A JSON number, or None. `true` is not 1 here.

    The sibling of _s() and the same argument: float(True) is 1.0, so a body
    carrying a boolean where an amount belongs logged one fluid ounce of acid
    rather than being refused. A measurement or a dose is a number somebody
    wrote down; a boolean never was one.
    """
    if v is None or isinstance(v, bool):
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _bool(v):
    """Checkboxes arrive as true/false, "true"/"false", or "on"/absent."""
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "on")


def _addr(v, allow_blank=False):
    v = (v or "").strip()
    if not v:
        return "" if allow_blank else None
    # Not a full RFC check — just enough that a typo does not become a config
    # value that fails silently at the moment an alarm needs to go out.
    return v if re.fullmatch(r"[^@\s]{1,64}@[A-Za-z0-9._-]{1,253}\.[A-Za-z]{2,24}", v) else None


def _addrs(v):
    """One or more addresses, comma- or space-separated.

    Every address must be valid or the whole field is rejected. Dropping the bad
    one and keeping the rest would be friendlier right up to the moment an alarm
    goes to two people instead of three and nobody knows why — a typo in a
    notification list has to be visible at the moment it is typed, because its
    consequence only shows up when something has already gone wrong.
    """
    v = (v or "").strip()
    if not v:
        return ""
    parts = [p for p in re.split(r"[,;\s]+", v) if p]
    out, seen = [], set()
    for p in parts:
        if not _addr(p):
            return None
        if p.lower() not in seen:
            seen.add(p.lower()); out.append(p)
    return ", ".join(out)


# Every key a save is allowed to touch: (section, key, coercion).
def _cadence_hours(tool, v):
    """An interval in hours, refused outside the bounds its source declares.

    REFUSED, NOT CLAMPED. volume_gallons was clamped once -- max(100, ...) --
    so a typed 0 was written as 100 and reported as saved, which is a save that
    returns a different number from the one submitted. A cadence is the same
    shape of value: somebody would set "every hour", be told it saved, and
    believe the product was doing it.
    """
    from . import cadence
    src = cadence.SOURCES.get(tool)
    if src is None:
        return None
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if src["floor_hours"] <= n <= cadence.CEILING_HOURS else None


def _cadence_hour(v):
    """An hour of the day, 0-23, in UTC. Blank clears it back to the default."""
    if str(v).strip() == "":
        return CLEAR
    try:
        n = int(float(v))
    except (TypeError, ValueError):
        return None
    return n if 0 <= n <= 23 else None


def _voice_policy(platform, v):
    from . import voice
    v = str(v or "").strip().lower()
    return v if v in voice.PLATFORM_POLICIES[platform] else None


SETTABLE = {
    # Refused outside the range, not clamped into it. max(100.0, float(v)) meant
    # a typed 0 or a pasted -5000 was WRITTEN AS 100 and reported as saved: the
    # save returned a different number from the one submitted, for the single
    # value every dose figure multiplies through. Every other numeric key in
    # this table already refuses; this one rewrote the owner's input.
    # And blank clears it — "I do not know" has to be expressible for the value
    # whose whole docstring argues that not-set is a state.
    "volume_gallons":   ("pool", "volume_gallons", lambda v: _bounded(v, 100, 500000)),
    "volume_estimated": ("pool", "volume_estimated", lambda v: bool(v) and v != "false"),
    "sanitiser":        ("pool", "sanitiser",
                         lambda v: v if v in ("salt_cell", "liquid", "tablet") else None),
    "acid_pct":         ("pool", "acid_pct", lambda v: float(v) if 0 < float(v) <= 100 else None),
    "spa_shares_water": ("pool", "spa_shares_water", _bool),
    # The pump's RATED draw, off its label -- not a measurement. Blank clears it,
    # because "I do not know" has to be expressible: the alternative is that a
    # number typed once can never be withdrawn and every later energy figure
    # rests on it.
    # The assistant's endpoint. The KEY is not here and must never be: it goes
    # through /api/credential into the vault, like every other secret. These
    # two are an address and a model name, which are settings and not secrets.
    # THE ASSISTANT'S ENDPOINT IS WHERE THIS POOL'S READINGS AND THE API KEY
    # BOTH GO, so it is the one setting whose shape is worth insisting on. An
    # arbitrary endpoint is deliberate — "a model on your own network is a
    # base_url change and nothing leaves at all" — but an arbitrary STRING is
    # not the same freedom: it was accepting anything that survived .strip(),
    # including text with no scheme and nothing resembling a host.
    # And plain http only to this machine or the local network: see
    # assistant.endpoint_problem, which ask() applies again on every call.
    "ai_base_url":      ("ai", "base_url", lambda v: _ai_url(v)),
    "ai_model":         ("ai", "model", lambda v: _token(v, 128)),
    # The pool's AVERAGE depth, for when no shape has been traced: it is what
    # turns a drain's inches into the share of water replaced. A traced shape
    # wins over it (render.py), because a trace measured what this guesses.
    "average_depth_ft": ("pool", "average_depth_ft",
                         lambda v: CLEAR if str(v).strip() == "" else
                         (float(v) if 1 <= float(v) <= 15 else None)),
    "pump_watts":       ("pool", "pump_watts",
                         lambda v: CLEAR if str(v).strip() == "" else
                         (float(v) if 0 < float(v) <= 10000 else None)),
    # WHERE THE POOL IS, as a person knows it. Stored as typed, and turned into
    # the [weather] latitude and longitude by save_settings(), which asks the
    # weather source's own geocoder -- see weather.geocode() for what is sent
    # and what is kept. Blank clears the code and leaves the coordinates alone:
    # withdrawing the convenience is not the same request as stopping weather.
    "weather_postal":   ("weather", "postal_code",
                         lambda v: CLEAR if str(v).strip() == "" else
                         (str(v).strip().upper()
                          if weather.POSTAL_RE.match(str(v).strip()) else None)),
    "weather_country":  ("weather", "country",
                         lambda v: (str(v).strip().upper() or "US")
                         if weather.COUNTRY_RE.match(str(v).strip().upper() or "US")
                         else None),
    # Whether bin/updates asks GitHub for the newest release. Only a switch:
    # the repository it asks about is written by deploy/install.sh from the
    # checkout's origin, never through this endpoint, because a page that could
    # set it could point the daily request anywhere.
    "updates_check":    ("updates", "check", _bool),
    # WHETHER A VOICE MAY LIGHT A HEATER, per platform (voice.heater_on_policy).
    # Only the choices that platform can honour: "pin" on Alexa would be read
    # as refuse, so offering it would be a setting that saves and does not do
    # what it says. The PIN itself is a credential (vault "voicepin"), never a
    # setting.
    **{f"voice_heater_{p}": ("voice", f"heater_on_{p}",
                             lambda v, p=p: _voice_policy(p, v))
       for p in ("alexa", "google")},
    "kwh_cost":         ("power", "kwh_cost",
                         lambda v: CLEAR if str(v).strip() == "" else
                         (float(v) if 0 < float(v) < 100 else None)),
    # What this household pays per gallon or pound, for the upkeep table's cost
    # column. Blank clears, and a cleared price falls back to the labelled
    # retail reference rather than to nothing -- the page says which it used.
    # The setting names are config.PRICE_SETTINGS's, so the reader and this
    # writer cannot spell them differently.
    **{name: ("prices", name,
              lambda v: CLEAR if str(v).strip() == "" else
              (float(v) if 0 < float(v) < 1000 else None))
       for name in config.PRICE_SETTINGS.values()},
    # BLANK CLEARS THESE. "This host does not poll the controller, the Pi pushes
    # to it" is the true statement on the server, and the only way to say it is to
    # empty the box -- which was refused as "invalid: aqualink_host" and, because
    # a save is all-or-nothing and the browser posts the whole form, took four
    # unrelated legitimate edits down with it.

    # HOW OFTEN EACH LAB IS PULLED. The only setting in this table that spends
    # somebody else's quota, so it is the only one whose bound is a promise
    # rather than a sanity check: WaterGuru asks for no more than two calls a
    # day, and twelve hours is the shortest interval that honours the second.
    #
    # REFUSED HERE AND CLAMPED THERE, on purpose. This is the writing path and
    # it says no; cadence.every_hours() is the reading path and it clamps,
    # because a config.toml edited by hand on the share never came through this
    # endpoint at all. The floor lives in cadence.SOURCES either way -- one
    # number, read by both, rather than a dropdown that agrees with a validator
    # until somebody edits one of them.
    "wg_every_hours":  ("collection", "waterguru_every_hours",
                        lambda v: _cadence_hours("wg-collect", v)),
    "wg_hour_utc":     ("collection", "waterguru_hour_utc", _cadence_hour),
    "le_every_hours":  ("collection", "leslies_every_hours",
                        lambda v: _cadence_hours("leslies", v)),
    "le_hour_utc":     ("collection", "leslies_hour_utc", _cadence_hour),

    # Notifications. Every one of these is a switch or an address; the SMTP
    # password is deliberately absent, because it lives in its own file and this
    # endpoint has no business accepting one.
    "n_email":       ("notify", "email",      _bool),
    "n_collectors":  ("notify", "collectors", _bool),
    "n_chemistry":   ("notify", "chemistry",  _bool),
    "n_daily":       ("notify", "daily",      _bool),
    "n_anomalies":   ("notify", "anomalies",  _bool),
    "n_schedules":   ("notify", "schedules",  _bool),
    "n_filter":      ("notify", "filter",     _bool),
    "n_stock":       ("notify", "stock",      _bool),
    "n_drain":       ("notify", "drain",      _bool),
    "n_pool_heat":   ("notify", "pool_heat",  _bool),
    "n_spa_heat":    ("notify", "spa_heat",   _bool),
    "n_spa":         ("notify", "spa",        _bool),
    "n_freeze":      ("notify", "freeze",     _bool),
    "n_email_to":    ("notify", "email_to",   _addrs),
    "n_email_from":  ("notify", "email_from", lambda v: _addr(v, allow_blank=True)),
    # Blank clears, for the same reason: email is off by default, and an install
    # that has turned it off again has to be able to say so.
    "n_smtp_host":   ("notify", "smtp_host",  lambda v: _host(v)),
    "n_smtp_port":   ("notify", "smtp_port",  lambda v: _port(v)),
    "n_smtp_tls":    ("notify", "smtp_tls",   _bool),
    "n_smtp_credentials": ("notify", "smtp_credentials",
                           lambda v: CLEAR if str(v or "").strip() == "" else
                           (v if re.fullmatch(r"[~/][\w./~-]{0,255}", v) else None)),
    "n_email_min_severity": ("notify", "email_min_severity",
                             lambda v: v if v in ("info", "serious", "critical") else None),
    # How long anything may run -- a scene, a light, the spa -- before it is
    # an alert. anomaly.RULES["left_on"]; blank goes back to its default, 0
    # stops it. A column set in [anomaly.left_on] by hand still overrides it.
    "n_running_hours": ("anomaly.left_on", "hours", lambda v: _running_hours(v)),
}


def _running_hours(v):
    """0 (off), or 1 to 72 hours; CLEAR for blank; None meaning refuse."""
    got = _bounded(v, 0, 72)
    return got if got in (CLEAR, 0.0) or (got or 0) >= 1 else None


def _host(v):
    """A hostname or IP, CLEAR for blank, None meaning refuse."""
    s = str(v or "").strip()
    if s == "":
        return CLEAR
    return s if re.fullmatch(r"[A-Za-z0-9._-]{1,253}", s) else None


def _port(v):
    """A TCP port, CLEAR for blank, None meaning refuse."""
    s = str(v or "").strip()
    if s == "":
        return CLEAR
    try:
        n = int(s)
    except ValueError:
        return None
    return n if 1 <= n <= 65535 else None


# WHAT WOULD HAVE BEEN ACCEPTED, in the voice the reading form already uses.
#
# Every Settings refusal was the literal string "invalid: " plus the field name.
# Two forms on the same tab held opposite standards: Record-a-reading refuses
# with "ta of 730 is outside 0-400, which is not a reading a pool test produces
# — check the decimal point", and Settings said "invalid: n_smtp_port" and
# stopped. The owner was told a field was wrong and nothing about what would be
# right — and because a save is all-or-nothing, the rest of their edits went
# with it, so they could not even find the offending one by elimination.
WHY = {
    "voice_heater_alexa": "Alexa can refuse or allow lighting a heater; it has "
                          "no PIN prompt for a switch or a thermostat",
    "voice_heater_google": "Google can refuse, ask for the voice PIN, or allow "
                           "lighting a heater",
    "volume_gallons": "the pool volume must be between 100 and 500,000 gallons "
                      "(leave it empty if you do not know it)",
    "sanitiser": "the sanitiser must be one of salt_cell, liquid or tablet, and "
                 "cannot be left empty — the targets depend on it",
    "acid_pct": "the acid strength must be a percentage above 0 and at most 100 "
                "(muriatic ships at 31.45 and at 14.5), and cannot be left empty "
                "— every dose figure is computed through it",
    "pump_watts": "the pump's rated draw must be between 1 and 10,000 watts "
                  "(leave it empty if you do not know it)",
    "average_depth_ft": "the average depth must be between 1 and 15 feet "
                        "(leave it empty if a shape is traced or you do not know)",
    "weather_postal": "the postal code is 2 to 10 letters, digits, spaces or "
                      "hyphens (leave it empty to keep the location as it is)",
    "weather_country": "the country is a two-letter code, such as US",
    "kwh_cost": "the electricity price must be above 0 and under 100 per kWh "
                "(leave it empty if you do not know it)",
    **{name: "a chemical price must be above 0 and under 1,000 per gallon or "
             "pound (leave it empty to use the typical retail price)"
       for name in config.PRICE_SETTINGS.values()},
    "n_email_to": "every address in the alert list must be a real address — one "
                  "typo is refused rather than silently dropped, because an "
                  "alarm going to two people instead of three shows up only "
                  "once something has already gone wrong",
    # "leave it empty" was only true WITH a stored credential. Without one there
    # is no username to borrow and the old code invented a From on this author's
    # domain; it now refuses, so the help has to say when the field is required.
    "n_email_from": "that is not an email address (it may be left empty only "
                    "when a sign-in is stored, whose username is then used)",
    "n_smtp_host": "the SMTP server must be a hostname or IP address "
                   "(leave it empty to switch outgoing mail off)",
    "n_smtp_port": "the SMTP port must be between 1 and 65535 "
                   "(leave it empty to switch outgoing mail off)",
    "n_smtp_credentials": "that must be a path beginning with ~ or / "
                          "(leave it empty to use the vault instead)",
    "n_email_min_severity": "the alert threshold must be info, serious or critical",
    "ai_base_url": "the assistant's endpoint must be an https URL, or plain http "
                   "only to this machine or the local network — the API key "
                   "goes with every question",
}


def _bounded(v, lo, hi):
    """A number inside [lo, hi], CLEAR for blank, or None meaning refuse."""
    s = str(v).strip()
    if s == "":
        return CLEAR
    f = float(s)                      # ValueError here is caught by save_settings
    if not math.isfinite(f) or not (lo <= f <= hi):
        return None
    return f


# A sentinel for "this key was not present", because None IS a value a config
# can legitimately hold and `dict.get(k)` cannot tell the two apart.
def _url(v):
    """An http(s) URL, or None — which save_settings reads as invalid.

    Blank is allowed and clears the setting; the assistant then reports itself
    unconfigured, which is the honest state of an install that has not chosen
    a provider.
    """
    u = _s(v).strip()
    if not u:
        return ""
    if not re.match(r"^https?://[A-Za-z0-9._~-]+(:\d{1,5})?(/[^\s\"\\]*)?$", u):
        return None
    return u


def _ai_url(v):
    """_url(), and also a place the API key may be sent."""
    u = _url(v)
    if not u:
        return u
    from . import assistant
    return None if assistant.endpoint_problem(u) else u


def _token(v, limit):
    """A model name: letters, digits and the punctuation providers actually use."""
    t = _s(v).strip()
    if not t:
        return ""
    return t if re.match(rf"^[A-Za-z0-9._:/-]{{1,{limit}}}$", t) else None


_MISSING = object()


def toml_value(v):
    if isinstance(v, bool):  return "true" if v else "false"
    # A list of names, for [access] written by poolhound.grant. Each element
    # goes through the string path below, so the escaping is the same one.
    if isinstance(v, (list, tuple)):
        return "[" + ", ".join(toml_value(str(x)) for x in v) + "]"
    if isinstance(v, (int,)): return str(v)
    if isinstance(v, float):
        if not math.isfinite(v):
            raise ValueError(f"refusing to write a non-finite value to config: {v!r}")
        # repr-grade, so a value round-trips. "%g" is six significant digits, so
        # 1234567 was silently stored as 1.23457e+06 and read back as 1234570
        # while the response echoed the exact number the owner typed.
        return repr(int(v)) if v.is_integer() else repr(v)
    # ESCAPED IN THE RIGHT ORDER, AND CONTROL CHARACTERS REFUSED.
    #
    # This escaped the quote and nothing else, which made it a TOML INJECTION:
    # a value ending in a backslash closes the string early, because the
    # backslash the writer emits pairs with the one it is escaping and the
    # following quote terminates. DEMONSTRATED, not theorised —
    #
    #   ai_model = "a\\"
    #   evil_injected = 1
    #   #"
    #
    # parses cleanly and lands `evil_injected` in the config. A newline in the
    # value starts a new line in the file, and a trailing `#` comments out the
    # closing quote this function appends.
    #
    # WHY THAT MATTERS MORE THAN "/api/settings NEEDS ADMIN". config.toml holds
    # things the product deliberately does not expose: `[access]` is "not
    # editable through the UI on purpose", and `[paths]` decides where the
    # history lives. A settings field that can write arbitrary keys is a way
    # around both of those, which is exactly the kind of boundary this file is
    # otherwise careful about.
    #
    # The backslash goes FIRST — escaping the quote first would then double the
    # backslash it just introduced.
    out = (str(v).replace("\\", "\\\\").replace('"', '\\"')
           .replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t"))
    # Anything still unprintable cannot be escaped into a basic string, and a
    # setting has no business carrying one.
    if re.search(r"[\x00-\x1f\x7f]", out):
        raise ValueError("refusing to write a control character to config")
    return '"' + out + '"'


# "I do not know" has to be expressible. Without this a number typed once could
# never be withdrawn: save_settings treats None as INVALID, so a blank field was
# an error rather than an erasure, and every later figure went on resting on a
# value its owner had tried to take back. Only the optional keys accept it.
CLEAR = object()


def edit_toml(path, updates):
    """Rewrite `key = value` in place, per section, preserving everything else.

    Serialised: this reads the whole file, edits lines and writes it back, so two
    overlapping saves — two browser tabs, or a save landing while another key is
    written — could lose an update or interleave into a config.toml that no
    longer parses. An unparseable config is not a small failure: config.load()
    runs per connection, so the site stops answering entirely, and the file is on
    the share where a container rebuild will not replace it.

    Sections are tracked as the file is walked so `host` under [aqualink] is not
    confused with a `host` that might one day exist elsewhere. A key that is not
    present in its section is appended to that section rather than to the end of
    the file, where it would silently land in whatever section came last.
    """
    with locking.exclusive(os.path.dirname(os.path.abspath(path)) or ".", "config"):
        return _edit_toml(path, updates)


DROP = object()          # marks a line to remove rather than rewrite


def _edit_toml(path, updates):
    lines = open(path).read().split("\n")
    section, seen = "", set()
    for i, line in enumerate(lines):
        m = re.match(r"\s*\[([^\]]+)\]", line)
        if m:
            section = m.group(1).strip()
            continue
        m = re.match(r"(\s*)([A-Za-z_][A-Za-z0-9_]*)(\s*=\s*)(.*)$", line)
        if not m:
            continue
        key = m.group(2)
        if (section, key) in updates:
            val = updates[(section, key)]
            # Keep any trailing comment: it is usually the reason for the value.
            comment = ""
            cm = re.search(r"(\s+#.*)$", m.group(4))
            if cm: comment = cm.group(1)
            lines[i] = (DROP if val is CLEAR else
                        f"{m.group(1)}{key}{m.group(3)}{toml_value(val)}{comment}")
            seen.add((section, key))

    for (sec, key), val in updates.items():
        # Clearing a key that is not there is already done.
        if (sec, key) in seen or val is CLEAR:
            continue
        try:
            at = next(i for i, l in enumerate(lines) if re.match(rf"\s*\[{re.escape(sec)}\]", l))
        except StopIteration:
            lines += [f"", f"[{sec}]", f"{key} = {toml_value(val)}"]
            continue
        end = at + 1
        while end < len(lines) and not re.match(r"\s*\[", lines[end]):
            end += 1
        lines.insert(end, f"{key} = {toml_value(val)}")

    # Written via a UNIQUELY named temporary file and renamed, so an interrupted
    # save cannot leave a half-written config that no collector can parse — and
    # two overlapping saves cannot interleave into one shared ".tmp" and rename
    # the result over the real file. That produced a config.toml that would not
    # parse, which takes the whole site down (config.load() runs per connection)
    # and survives a container rebuild, because the file is on the share.
    lines = [l for l in lines if l is not DROP]
    body = "\n".join(lines)

    # PARSE WHAT IS ABOUT TO BE WRITTEN, AND COMPARE IT TO WHAT WAS ASKED FOR.
    #
    # The escaping in toml_value() is the specific fix; this is the general one,
    # and it is the half that will still hold when somebody finds the next way
    # to smuggle a delimiter through. A settings save may change exactly the
    # keys it was given — a value that alters any OTHER key, or adds one, or
    # makes the file unparseable, is refused before it reaches the disk.
    #
    # config.toml holds `[access]`, which this product says is "not editable
    # through the UI on purpose", and `[paths]`, which decides where an
    # irreplaceable history lives. Neither is a thing a text field should be
    # able to reach, and until this check existed one could.
    try:
        after = tomllib.loads(body)
    except Exception as e:                                    # noqa: BLE001
        raise ValueError(
            f"refusing to write a config.toml that will not parse ({e}). "
            f"No setting is worth a file no collector can read.")
    before = {}
    try:
        with open(path, "rb") as f:
            before = tomllib.load(f)
    except Exception:                                         # noqa: BLE001
        before = {}

    def _flat(d, pre=()):
        out = {}
        for k, v in (d or {}).items():
            out.update(_flat(v, pre + (k,)) if isinstance(v, dict)
                       else {pre + (k,): v})
        return out

    asked = {(sec, key) for (sec, key) in updates}
    changed = set()
    fb, fa = _flat(before), _flat(after)
    for k in set(fb) | set(fa):
        if fb.get(k, _MISSING) != fa.get(k, _MISSING):
            # The section as a header spells it -- "anomaly.left_on" for a
            # nested table -- because that is how `updates` names it.
            changed.add((".".join(k[:-1]), k[-1]) if len(k) >= 2 else k)
    stray = sorted(changed - asked)
    if stray:
        raise ValueError(
            f"refusing this save: it would also change "
            f"{', '.join('.'.join(k) for k in stray)}, which it was not asked "
            f"to touch. A setting that can rewrite another key is a way around "
            f"every boundary config.toml holds.")

    locking.replace_atomically(path, lambda f: f.write(body))
