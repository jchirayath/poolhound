#!/usr/bin/env python3
"""What may be asked of the pool, and on what terms.

WHY THIS IS ONE FILE USED BY BOTH ENDS
  the server builds commands and the agent on the Pi executes them. If each carried
  its own idea of what is legal they would drift, and the drift would be
  discovered the first time the server sent something the agent had never heard of —
  or worse, the first time the agent accepted something the server should never have
  been able to construct.

THE AGENT IS THE AUTHORITY, NOT the server
  the server is the internet-facing machine, sitting behind Entra. That is good
  authentication for people and no defence at all if the host itself is taken.
  AqualinkD has no password: anything that can reach port 8000 can run the
  equipment. So the rule is that the agent validates every command against this
  file before touching the panel, and the server's approval is necessary but never
  sufficient. A compromised the server gets the vocabulary below and nothing else —
  no arbitrary URLs, no other hosts, no devices not named here.

THE FOUR RULES THAT ARE NOT ABOUT AUTHENTICATION
  Expiry. A command queued while the link was down must not fire on
  reconnection. "Turn on the spa heater", delivered four hours late to an empty
  house, is the exact failure this whole design exists to avoid.

  Idempotency. Every command carries an id and the agent remembers what it has
  run. A dropped acknowledgement causes the server to resend; without this that
  becomes a second execution.

  Cooldown. Gas heaters are damaged by short cycling, and a UI that is laggy
  invites people to press twice. Per-device cooldowns are enforced here rather
  than hoped for in the interface.

  Rate. A bounded number of commands a minute, so a stuck client or a hostile
  one cannot sit there toggling a contactor.
"""
import datetime as dt, re, uuid

# Every device the agent will act on, with the values it will accept. Anything
# absent is read-only by construction — including the temperature sensors, the
# salt reading, and Extra_Aux, which on this panel drives the solar valve and is
# not something a person should be flipping from a phone.
SWITCHES = {
    "Filter_Pump": {"label": "Filter pump",   "cooldown_s": 120, "column": "pump",
                    "why": "Short cycling a pump motor shortens its life."},
    "Spa":         {"label": "Spa",           "cooldown_s": 60, "column": "spa"},
    # NAMED BY THE OWNER, NOT BY THIS FILE. These three shipped labelled
    # "Pool light", "Sheer descent" and "Spa light" -- what they are on the
    # author's panel -- so every other install's Control tab described wiring it
    # does not have. The defaults are the panel's own names for the circuits;
    # what each one switches comes from [circuits] in config.toml, and until
    # it does the card says so. (The columns keep their historical names: they
    # are the samples.csv header, and a header is not a label.)
    "Aux_1":       {"label": "Aux 1",         "cooldown_s": 5,  "column": "pool_light",
                    "nameable": True},
    "Aux_2":       {"label": "Aux 2",         "cooldown_s": 15, "column": "sheer",
                    "nameable": True},
    "Aux_3":       {"label": "Aux 3",         "cooldown_s": 5,  "column": "spa_light",
                    "nameable": True},
    # No column: the panel reports nothing about these, so their state can only
    # ever read "no reading" and a command to them is confirmed by the next
    # sample arriving rather than by the sample agreeing. Stated here rather
    # than left as an absence in four separate lookup tables.
    #
    # `nameable` is the other half of that. Every other control on the tab
    # carries a sentence about consequence -- "short cycling a pump motor
    # shortens its life", "the most expensive thing the pool can do" -- and
    # these two carried nothing at all, on a product whose stated hazard is that
    # the pool is a physical system. An owner who is not the author was offered
    # two buttons called "Aux 4" and "Aux 5" with no state and no description
    # and no way to find out, and had to decide whether one of them starts a
    # waterfall or a booster pump running dry. The panel genuinely does not name
    # them, so the name has to come from the person who wired them: [circuits]
    # in config.toml, read by _labels() below. Until it does, the card says so.
    "Aux_4":       {"label": "Aux 4",         "cooldown_s": 15, "column": None,
                    "nameable": True,
                    "why": "This panel reports no state for this circuit, so "
                           "poolhound cannot confirm afterwards what it did — "
                           "only that the command was delivered."},
    "Aux_5":       {"label": "Aux 5",         "cooldown_s": 15, "column": None,
                    "nameable": True,
                    "why": "This panel reports no state for this circuit, so "
                           "poolhound cannot confirm afterwards what it did — "
                           "only that the command was delivered."},
    "SWG/Boost":   {"label": "Salt cell boost", "cooldown_s": 300, "column": None,
                    "why": "Boost runs the cell hard; it is not a toggle."},
}

# `column` is the ON-OFF state column; `value_column` is where the setpoint
# VALUE lands. They are different questions -- "is the heater running" and "what
# is it set to" -- and only the first had an answer.
# THE DOORS TO THIS PANEL THAT CAN SAY SO.
#
# Six things can change this panel -- AqualinkD's own UI, poolhound local
# (the optional page on the Pi), aquapda_sim, aqmanager, the Jandy wall remote, the panel's
# keypad and
# its internal schedules -- and the panel reports only the RESULT. The agent
# watches for that result, so every one of them is captured as a change. Which
# one it came through is a separate claim, and only a door that is wired to say
# so can make it.
#
# AN ALLOWLIST, AND A PREFIX, BECAUSE THE CLAIM IS NOT PROVED. It arrives from
# an unauthenticated page on the house LAN, so anything on that network can
# make it. That is tolerable for "which door" and NOT for "which person": a
# claim of `somebody@example.com` would put an identity nothing verified into an
# append-only audit log, and an audit you cannot trust is worse than none
# because it gets believed. So a door must be named here to be recorded at all,
# and what gets written is `door:<name>` -- a string that cannot be mistaken
# for somebody's identity, whatever the claim said.
DOORS = {
    # The key is what the page sends, so it stays "pool.html" whatever the page
    # is called: renaming it here would refuse every claim the live page makes.
    "pool.html": "poolhound local, the optional page on the Pi",
}


def door_label(raw):
    """`door:<name>` for a door we know, or None. Never an identity."""
    name = str(raw or "").strip()
    return f"door:{name}" if name in DOORS else None


SETPOINTS = {
    "Pool_Heater":   {"label": "Pool heater",  "min": 60, "max": 104, "cooldown_s": 300,
                      "column": "pool_heat", "value_column": "pool_set",
                      "why": "Gas heaters are damaged by short cycling, and this is "
                             "the most expensive thing the pool can do."},
    "Spa_Heater":    {"label": "Spa heater",   "min": 60, "max": 104, "cooldown_s": 300,
                      "column": "spa_heat", "value_column": "spa_set",
                      "why": "As the pool heater, and the spa reaches temperature fast "
                             "enough that repeated adjustment is rarely warranted."},
    # 34-42, not 55-65. The panel reports freeze_set = 34.0 on every sample that
    # carries it (read off /mnt/poolhound/samples.csv on the server, 14 of the last
    # 400 rows -- the rest predate the column). 55-65 was a number chosen rather
    # than read, and it refused the one value this setpoint is ever observed
    # holding: the card rendered "now 34" inside an input whose min was 55, so
    # the browser marked the field invalid on load and pressing Set was refused
    # by poolhound's own validator, in a message that blamed the operator. 42 is
    # the top of the Jandy freeze-protection range; the panel is the authority
    # and t_setpoint_ranges_admit_the_panel now checks it against real samples.
    #
    # column is "freeze", not None. The agent has been writing that column all
    # along and watch.py mails the owner when it changes -- while the one card
    # devoted to freeze protection was painted "unknown" forever and the device
    # was absent from /api/health, because this line said the panel was silent
    # about it. Two halves of the product disagreeing about whether a fact is
    # knowable, with the control tab the half that was wrong.
    "Freeze_Protect": {"label": "Freeze protection", "min": 34, "max": 42,
                      "cooldown_s": 300, "column": "freeze", "value_column": "freeze_set",
                      "why": "Freeze protection is what stops the plumbing splitting. "
                             "Raising it runs the pump on cold nights; lowering it is "
                             "a decision worth making deliberately, once."},
    # `default` fills the box only when the cell reports nothing (no flow):
    # a reading, when there is one, is what the box starts from.
    "SWG/Percent":   {"label": "Salt cell output", "min": 0, "max": 100, "cooldown_s": 600,
                      "column": None, "value_column": "swg_pct", "unit": "%", "default": 10,
                      "why": "Chlorine takes days to find its new level after a change. "
                             "Adjusting again before it settles means neither change can "
                             "be attributed afterwards."},
    # THE FILTER PUMP'S SPEED. The device id is AqualinkD's own route, as
    # SWG/Percent's is: PUT /api/Filter_Pump/RPM/set with value=<rpm>. 600-3450
    # is AqualinkD's PUMP_RPM_MIN/MAX for a Jandy ePump, and the daemon refuses
    # outside it anyway.
    #
    # pump_rpm IS A MEASUREMENT AS WELL AS A SETTING, and three keys say so.
    # `measured`: it moves without anybody commanding it -- 3000 while priming,
    # then the program's speed -- so the agent's change watcher leaves it in
    # MEASURED_COLUMNS rather than recording every step as an event.
    # `zero_means_stopped`: the panel reports 0.0 for a stopped pump (1,105 of
    # 5,573 samples to 2026-11-10), and 0 is not a speed anybody set; read as
    # one, it would show "now 0" and make every range check fail. It LATCHES
    # otherwise -- 2800 with the pump off in 2,449 of those samples -- which
    # is the speed the pump will run at, so that is shown as the setting.
    "Filter_Pump/RPM": {"label": "Pump speed", "min": 600, "max": 3450, "cooldown_s": 60,
                        "column": None, "value_column": "pump_rpm", "unit": " RPM",
                        "measured": True, "zero_means_stopped": True, "icon": "gauge",
                        "unreported": "speed not reported",
           # MEASURED 2026-11-11 on this panel: AqualinkD 3.1.0 logged "Can only
           # change pump RPM with an extended device id" and answered 200 anyway.
           # It sets RPM only over OneTouch / iAqualink Touch, and on a PDA panel
           # it greys extended_device_id out. Shown, not set, until a panel that
           # takes it; clearing this one key turns the control back on everywhere.
           "read_only": "AqualinkD changes the pump's speed only over an extended device id "
                        "(OneTouch or iAqualink Touch), which a PDA panel does not offer — "
                        "it refuses the change while answering as if it had worked",
                        "why": "Draw goes roughly as the cube of speed: 10% faster costs "
                               "about a third more power. Equipment health compares the "
                               "pump's watts at one fixed speed, so frequent changes thin "
                               "that comparison."},
}


def setpoint_value(device, row):
    """What `row` says `device` is set to, as the sample's string, or "".

    One rule for the four readers -- the health endpoint, the control card,
    the scheduler's read-back and the range check -- so a 0 RPM from a stopped
    pump cannot read as a setting in one of them and not another.
    """
    spec = SETPOINTS.get(device) or {}
    raw = str((row or {}).get(spec.get("value_column") or "", "") or "").strip()
    if raw and spec.get("zero_means_stopped"):
        try:
            if float(raw) == 0:
                return ""
        except ValueError:
            pass
    return raw

ACTIONS = ("set", "setpoint", "all_off", "resync", "program", "heat", "cron", "drain")

# THE POOL'S DRAIN VALVE, which is not on the panel. A valve timer on its own
# gateway, reached by the Pi through Home Assistant (havalve.py), and opened
# for a number of MINUTES: `value` is how long, and 0 shuts it. The valve's
# own run timer is set to that length BEFORE it is opened, so the valve closes
# itself on time with the Pi, Home Assistant and the server all gone -- the
# agent never opens it without that timer read back first.
#
# DRAIN_MAX_MIN IS A STORM'S WORTH, NOT A SAFE ONE. It was 110, kept under a
# two-hour drain-open alarm, and a storm on 2026-12-29 needed a press every
# 110 minutes with the critical alarm firing regardless. The time was never
# the risk: a valve that does not shut is, and the alarm now asks THAT -- is
# it open past the run it was asked for (water.problems, OVERRUN_MIN) -- with
# this ceiling as the backstop for a run whose length nobody knows. The
# valve's own timer takes up to 86400 s, so 480 minutes is ours, not its.
DRAIN_DEVICE = "Drain_Valve"
DRAIN_LABEL = "Pool drain"
DRAIN_MAX_MIN = 480
# What the Minutes box starts at, on both pages, when nothing better is known
# (the portal prefers the rain-based suggestion when it has one). Not the
# ceiling: an eight-hour drain should be asked for, never the default.
DRAIN_DEFAULT_MIN = 110
DRAIN_COOLDOWN_S = 30

# THE HEATERS' OWN SWITCH. A heater is two things on this panel, and the PDA's
# home screen shows both: its temperature (a setpoint, above) and whether it is
# enabled at all -- POOL HEATER / SPA HEATER, on or off. Until 2026-10-10 this
# vocabulary had only the first, and assumed the spa heater simply follows spa
# mode; 2,538 samples since September never once show a heater on, so that was
# never observed, and the panel's separate switch says otherwise. `heat` is the
# switch: 1 or 0, sent to AqualinkD's on/off route for the heater. It has the
# heater's cooldown, kept apart from the temperature's (cooldown_key), so
# "set the spa to 102, then heater on" is not refused as short-cycling.
HEATERS = ("Pool_Heater", "Spa_Heater")

# EVERYTHING OFF, IN THE ORDER THAT LEAVES NOTHING STRANDED. The heaters'
# own switches first: switching off the pump under an enabled heater stops the
# burner by losing flow, and leaves it enabled to light again the moment
# anything runs the pump -- a schedule, the wall panel, a scene still part-way
# through. Then every circuit; the pump last, because stopping it first
# strands anything still running. The agent runs this order and the Control
# tab's confirmation reads it (all_off_summary), so the dialog cannot describe
# a different sequence from the one that happens.
ALL_OFF_HEATERS = HEATERS
ALL_OFF_SWITCHES = ("Spa", "Aux_1", "Aux_2", "Aux_3", "Aux_4", "Aux_5")
ALL_OFF_LAST = "Filter_Pump"

# A CHANGE TO ONE OF THE PANEL'S OWN PROGRAMS: its ON and OFF times, in 24-hour
# HHMM, as "1040-1555". The device is named as the panel's PROGRAM list names
# it ("SOLAR HEAT"), which is not this vocabulary's device ids -- the programs
# belong to the panel, and there is no switch to map them onto. So the agent
# checks only the SHAPE here; whether that device has a program this code may
# change is checked by the server against the Pi's last report
# (programs.check_change) and again by AqualinkD, which refuses anything it
# has not seen work. See docs/JANDY-PROGRAMS.md.
PROGRAM_DEVICE = re.compile(r"[A-Z0-9][A-Z0-9 ]{0,15}")
PROGRAM_COOLDOWN_S = 180      # a panel walk takes about a minute; one at a time


def program_times(value):
    """"1040-1555" -> (640, 955) minutes after midnight, or None."""
    m = re.fullmatch(r"([01][0-9]|2[0-3])([0-5][0-9])-([01][0-9]|2[0-3])([0-5][0-9])",
                     str(value or ""))
    if not m:
        return None
    on = int(m.group(1)) * 60 + int(m.group(2))
    off = int(m.group(3)) * 60 + int(m.group(4))
    return None if on == off else (on, off)


def clock_words(minutes):
    """640 -> "10:40 AM", as the panel writes it."""
    h, m = divmod(int(minutes) % 1440, 60)
    return f"{h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def clock_minutes(words):
    """"10:40 AM" -> 640, the reverse of clock_words(); None for anything else."""
    m = re.fullmatch(r"\s*(1[0-2]|0?[1-9]):([0-5][0-9])\s*([AP])M\s*", str(words or ""),
                     re.IGNORECASE)
    if not m:
        return None
    h = int(m.group(1)) % 12 + (12 if m.group(3).upper() == "P" else 0)
    return h * 60 + int(m.group(2))

# AQUALINKD'S OWN SCHEDULES, REPLACED AS A WHOLE. AqualinkD keeps them as cron
# lines in /etc/cron.d/aqualinkd and has one way to change them: send the
# complete list, and it rewrites the file. So a `cron` command carries every
# entry the Pi should have afterwards, plus `expect` -- the fingerprint of the
# list the page was editing -- and the agent refuses it if the Pi's list is no
# longer that one, rather than overwrite somebody else's edit.
#
# THESE FIELDS BECOME A LINE CRON RUNS AS ROOT. AqualinkD writes them
# unescaped into `root curl ... <url> -d value=<value>`, and copies each into
# a 20-byte buffer (40 for the url) without checking the length. So nothing
# typed is passed through: the time is two integers, the days one of a fixed
# set of shapes, the url is BUILT here from a device this vocabulary knows,
# and the value is 0 or 1.
#
# A HEATER MAY ONLY BE SWITCHED OFF here. A cron line fires with nothing
# watching: no authority check, no confirmation, no switch-off afterwards.
# Lighting a gas heater belongs to this server's scheduler, which has all
# three. See README.md, "The panel's own programs".
CRON_MAX = 32
# Every switch but the salt cell's boost, whose id has a slash in it -- not a
# url this code can read back -- and which runs for a fixed time by itself.
CRON_DEVICES = tuple([d for d in SWITCHES if "/" not in d] + list(HEATERS))
CRON_DAYS = ("*", "1-5", "0,6")             # every day, weekdays, weekends


def _cron_days(v):
    v = str(v if v is not None else "").strip()
    if v in CRON_DAYS:
        return v
    if re.fullmatch(r"[0-6](,[0-6]){0,6}", v):
        days = sorted(set(v.split(",")))
        if len(days) == len(v.split(",")):
            return ",".join(days)
    return None


def cron_entry(e):
    """One schedule entry, rebuilt from scratch in the shape AqualinkD stores,
    or Refused. `device` and `value` may be given in place of `url`."""
    if not isinstance(e, dict):
        raise Refused("each schedule must be an object")
    dev = e.get("device")
    if dev is None:
        m = re.fullmatch(r"/api/([A-Za-z0-9_]{1,24})/set", str(e.get("url") or ""))
        dev = m.group(1) if m else None
    if dev not in CRON_DEVICES:
        raise Refused(f"{dev!r} is not a switch AqualinkD's schedules may press")
    if str(e.get("value")) not in ("0", "1"):
        raise Refused("a schedule switches something on (1) or off (0)")
    value = str(e.get("value"))
    if dev in HEATERS and value == "1":
        raise Refused("AqualinkD's schedules may switch a heater off, never on: "
                      "use poolhound's own schedule, which checks before it "
                      "lights a heater and switches it off afterwards")
    try:
        hour, minute = int(str(e.get("hour"))), int(str(e.get("min")))
    except ValueError:
        raise Refused("a schedule's time is an hour 0-23 and a minute 0-59")
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise Refused("a schedule's time is an hour 0-23 and a minute 0-59")
    days = _cron_days(e.get("dayw"))
    if days is None:
        raise Refused("a schedule's days are every day, weekdays, weekends, "
                      "or a list of days 0 (Sunday) to 6")
    if str(e.get("daym", "*")) != "*" or str(e.get("month", "*")) != "*":
        raise Refused("a schedule runs on days of the week, every month")
    enabled = e.get("enabled", True) in (True, 1, "1", "true")
    return {"enabled": enabled, "min": str(minute), "hour": str(hour), "daym": "*",
            "month": "*", "dayw": days, "url": f"/api/{dev}/set", "value": value}


def cron_fingerprint(entries):
    """A short fingerprint of a list of schedules, as read back from
    AqualinkD, so two copies of the same list agree whatever produced them.
    Order counts: it is the order AqualinkD keeps them in."""
    import hashlib, json
    rows = [[bool(s.get("enabled")) if not isinstance(s.get("enabled"), str)
             else s.get("enabled") in ("1", "true"),
             *(str(s.get(k, "")) for k in ("min", "hour", "daym", "month", "dayw",
                                            "url", "value"))]
            for s in entries]
    return hashlib.sha256(json.dumps(rows).encode()).hexdigest()[:16]

# WHAT "OFF" MEANS FOR EACH DEVICE, for the scheduler's auto-off and its
# safety net (schedule.py). A switch is off at 0, and so is a heater: its own
# switch, `heat` 0 -- the panel's POOL HEATER / SPA HEATER, the thing that
# actually stops the burner. (Until 2026-10-10 a heater had no switch here, so
# "off" was the spa switched off, or the pool heater asked for its minimum --
# both stand-ins for this, and the first rested on an assumption the samples
# never showed. The temperature is left where the household put it.)
#
# Freeze protection and the cell output have no "off" on purpose: lowering
# freeze protection automatically is the opposite of a safety measure, and the
# cell output is not something that is "left on". SWG/Boost runs for a fixed
# period and stops by itself.
_HEATER_OFF = {d: {"action": "heat", "device": d, "value": 0} for d in HEATERS}
_NO_OFF = {"SWG/Boost"}


def off_command(device):
    """The ordinary command that switches `device` off, or None if it has none.

    A fresh dict each time, so a caller that stamps an id or a `by` onto it
    cannot change what the next caller gets.
    """
    if device in SWITCHES and device not in _NO_OFF:
        return {"action": "set", "device": device, "value": 0}
    if device in _HEATER_OFF:
        return dict(_HEATER_OFF[device])
    return None


def is_off(cmd):
    """Does this command switch something OFF?

    The scheduler treats the two directions differently, and the difference is
    the whole safety argument: an ON delivered hours late lights a gas heater
    nobody is there to use, while an OFF delivered late is still the right
    thing to have happened. Asked of the command, not of the device, because
    one device can be sent either.
    """
    a = (cmd or {}).get("action")
    if a == "all_off":
        return True
    if a == "drain":
        return cmd.get("value") in (0, "0")
    if a in ("set", "heat"):
        return (cmd.get("value") in (0, "0", False))
    # A temperature is never an off: a heater is stopped by its own switch,
    # `heat` 0, and a setpoint change leaves it as it was.
    return False

# What the owner calls each circuit, when the panel cannot say.
#
# DISPLAY ONLY, and deliberately so. The vocabulary above -- which device ids
# exist, what values they take, what they cost -- is the thing the server and the
# agent must not disagree about, and it stays hard-coded here for exactly that
# reason. A name is not part of it: renaming Aux_4 to "Booster pump" changes
# what the card says and changes nothing about what is accepted, so the two ends
# can hold different config files and still be unable to drift.
#
# The sanitising is not decoration. This string is rendered into the control
# card, into the audit line and into the JSON catalogue the browser parses, so
# it is length-capped and stripped of the characters that would let a config
# file reach into any of the three.
LABEL_MAX = 32
_LABELS = None

def _labels(cfg=None):
    """{device: name} from the config's [circuits] table, or {} if there is none.

    Wrapped in the same guard help.py uses: config.load() exits the process when
    there is no config at all, which is correct for a collector being run by
    hand and wrong for a display helper on the Pi, where a missing config must
    degrade to the built-in labels rather than take the agent down mid-command.
    """
    global _LABELS
    own = cfg is None          # did we go and find the config ourselves?
    if own:
        if _LABELS is not None:
            return _LABELS
        try:
            from . import config
            cfg = config.load()
        except SystemExit:     # no config file anywhere; not this module's problem
            cfg = {}
        except Exception:      # unreadable or malformed; the loaders report it
            cfg = {}
    out = {}
    for dev, raw in (cfg.get("circuits") or {}).items():
        if dev not in SWITCHES and dev not in SETPOINTS:
            continue
        name = re.sub(r"[\x00-\x1f<>&\"']", "", str(raw)).strip()[:LABEL_MAX]
        if name:
            out[dev] = name
    if own:
        _LABELS = out          # cached only when it is the process-wide config
    return out

def label_for(device, cfg=None):
    """What to call `device` on a page or in a log line."""
    spec = SWITCHES.get(device) or SETPOINTS.get(device) or {}
    return _labels(cfg).get(device) or spec.get("label") or str(device)

def _and(names):
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def all_off_summary(cfg=None):
    """The confirmation the Control tab shows before Everything off: what goes
    off, in the order the agent switches it, and what is left alone."""
    lab = lambda d: label_for(d, cfg).lower()
    done = set(ALL_OFF_HEATERS + ALL_OFF_SWITCHES + (ALL_OFF_LAST,))
    kept = [lab(d) + (" temperature" if d in HEATERS else "") for d in SETPOINTS]
    kept += [lab(d) for d in SWITCHES if d not in done]
    return (f"This turns off the {_and(lab(d) for d in ALL_OFF_HEATERS)} first, "
            f"then the {_and(lab(d) for d in ALL_OFF_SWITCHES)}, and the "
            f"{lab(ALL_OFF_LAST)} last, so nothing is left running without "
            f"circulation.\n\nThe {_and(kept)} settings are left as they are."
            "\n\nTurn everything off?")


# Appended to `why` for a circuit the panel does not name and the owner has not
# either. It names the file and the section, because "ask whoever administers
# this install" is not an answer when the reader IS that person.
UNNAMED_NOTE = (" The panel does not say what it switches either, and poolhound "
                "will not guess — name it under [circuits] in config.toml "
                "({device} = \"what it switches\") and this card will say so.")

# A command older than this is refused rather than run late.
MAX_AGE_S = 300
# Ceiling on how much can be asked of the panel at once, whoever is asking.
RATE_LIMIT, RATE_WINDOW_S = 12, 60

class Refused(Exception):
    """Raised with a reason fit to show a person and to write to the log."""

def new_command(action, device=None, value=None, by=None, off_after_h=None):
    """Construct one. Used by the server and by the Pi's own scheduler; the
    agent never trusts the result."""
    cmd = {
        "id": str(uuid.uuid4()),
        "issued": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "action": action, "device": device, "value": value,
        "by": (by or "unknown")[:120],
    }
    if off_after_h not in (None, "", 0, "0"):
        cmd["off_after_h"] = off_after_h
    return cmd

def _age_seconds(issued, now=None):
    try:
        t = dt.datetime.fromisoformat(str(issued).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        raise Refused("the command has no usable timestamp")
    if t.tzinfo is None:
        t = t.replace(tzinfo=dt.timezone.utc)
    now = now or dt.datetime.now(dt.timezone.utc)
    return (now - t).total_seconds()

# "Then switch it off after" riding on a command, in hours. Here rather than in
# schedule.py because the command now carries it to the Pi, which arranges the
# automatic off (docs/LOCAL-AND-SYNC.md), and both ends check it here.
OFF_AFTER_CHOICES = (0.5, 1, 2, 3, 4, 6, 8, 12)


def validate(cmd, now=None):
    """validate_shape(), and the optional `off_after_h` a press may carry:
    one of OFF_AFTER_CHOICES, on a set, heat or setpoint. Whether that device
    offers it is the scheduler's question (schedule.check_off_after), asked
    by whichever machine records the automatic off."""
    out = validate_shape(cmd, now)
    raw = cmd.get("off_after_h") if isinstance(cmd, dict) else None
    if raw not in (None, "", 0, "0"):
        if out["action"] not in ("set", "heat", "setpoint"):
            raise Refused("only a switch, a heater or a temperature can be switched off afterwards")
        try:
            h = float(raw)
        except (TypeError, ValueError):
            raise Refused("off_after_h must be a number of hours")
        if h not in OFF_AFTER_CHOICES:
            raise Refused("off after must be one of "
                          + ", ".join(f"{c:g}" for c in OFF_AFTER_CHOICES) + " hours")
        out["off_after_h"] = h
    return out


def validate_shape(cmd, now=None):
    """Check one command. Returns a normalised copy or raises Refused.

    Deliberately strict about shape as well as content. A command is a small
    fixed structure and anything that does not match it is a bug or an attack,
    neither of which should reach the panel.
    """
    if not isinstance(cmd, dict):
        raise Refused("a command must be an object")

    cid = str(cmd.get("id") or "")
    if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", cid):
        raise Refused("missing or malformed command id")

    action = cmd.get("action")
    if action not in ACTIONS:
        raise Refused(f"unknown action {action!r}")

    age = _age_seconds(cmd.get("issued"), now)
    if age > MAX_AGE_S:
        raise Refused(f"expired — issued {age/60:.0f} minutes ago, and a command that "
                      f"waited that long should be re-issued deliberately rather than "
                      f"run late")
    # AN OFF IS NEVER REFUSED FOR A CLOCK. A Pi whose clock runs behind the
    # server's sees every command as issued in the future, and refusing on
    # that refused "everything off" and every heater-off with it -- the one
    # class of command whose late or early arrival is still the right thing to
    # have happened. Expiry above still applies (an OFF from long ago is a
    # resend, not a request), and so does the Guard's replay check by id.
    if age < -60 and not is_off(cmd):
        raise Refused("issued in the future; clocks disagree by more than a minute")

    out = {"id": cid, "action": action, "issued": cmd.get("issued"),
           "by": str(cmd.get("by") or "unknown")[:120]}

    if action in ("all_off", "resync"):
        return out

    if action == "cron":
        v = cmd.get("value")
        if not isinstance(v, dict) or not re.fullmatch(r"[0-9a-f]{16}", str(v.get("expect") or "")):
            raise Refused("a schedules change carries the list it replaces (expect) "
                          "and the new list (schedules)")
        sch = v.get("schedules")
        if not isinstance(sch, list) or len(sch) > CRON_MAX:
            raise Refused(f"AqualinkD's schedules are a list of at most {CRON_MAX}")
        rows = [cron_entry(e) for e in sch]
        if len({cron_fingerprint([r]) for r in rows}) != len(rows):
            raise Refused("the same schedule is in the list twice")
        out["value"] = {"expect": v["expect"], "schedules": rows}
        return out

    device = cmd.get("device")
    if action == "drain":
        if device != DRAIN_DEVICE:
            raise Refused(f"{device!r} is not the drain valve")
        raw = cmd.get("value")
        if isinstance(raw, bool) or not isinstance(raw, (int, float, str)):
            raise Refused("the drain takes a number of minutes, or 0 to close it")
        try:
            m = float(raw)
        except ValueError:
            raise Refused("the drain takes a number of minutes, or 0 to close it")
        if m != int(m) or not 0 <= m <= DRAIN_MAX_MIN:
            raise Refused(f"the drain opens for 1 to {DRAIN_MAX_MIN} whole minutes, "
                          f"or 0 to close it")
        out["device"] = device
        out["value"] = int(m)
        return out

    if action == "heat":
        if device not in HEATERS:
            raise Refused(f"{device!r} is not a heater this agent will switch")
        if cmd.get("value") not in (0, 1, "0", "1", True, False):
            raise Refused("a heater is switched with 0 or 1")
        out["device"] = device
        out["value"] = 1 if cmd.get("value") in (1, "1", True) else 0
        return out

    if action == "program":
        if not isinstance(device, str) or not PROGRAM_DEVICE.fullmatch(device):
            raise Refused(f"{device!r} is not a device on the panel's PROGRAM list")
        if program_times(cmd.get("value")) is None:
            raise Refused("a program change takes ON-OFF as 24-hour HHMM-HHMM, "
                          "two different times")
        out["device"] = device
        out["value"] = str(cmd.get("value"))
        return out

    if action == "set":
        if device not in SWITCHES:
            raise Refused(f"{device!r} is not a switch this agent will operate")
        if cmd.get("value") not in (0, 1, "0", "1", True, False):
            raise Refused("a switch takes 0 or 1")
        out["device"] = device
        out["value"] = 1 if cmd.get("value") in (1, "1", True) else 0
        return out

    if device not in SETPOINTS:
        raise Refused(f"{device!r} is not a setpoint this agent will change")
    spec = SETPOINTS[device]
    if spec.get("read_only"):
        raise Refused(f"{spec['label']} is shown, not set, on this panel: {spec['read_only']}")
    try:
        v = int(float(cmd.get("value")))
    except (TypeError, ValueError):
        raise Refused("a setpoint takes a number")
    if not (spec["min"] <= v <= spec["max"]):
        raise Refused(f"{spec['label']} accepts {spec['min']}–{spec['max']}, not {v}")
    out["device"] = device
    out["value"] = v
    return out

# WHAT LIGHTS A HEATER WITHOUT BEING ONE. An enabled heater fires when water
# flows past it, and on this panel that is the filter pump running or spa mode
# switching the valves. So while a heater is enabled, toggling either cycles
# the burner as surely as the heater's own switch would, and gets the heater's
# cooldown -- an ON only: an OFF is never held (Guard.check).
HEATER_FLOW = ("Filter_Pump", "Spa")


def cooldown_for(cmd, heating=False):
    """How long `cmd`'s device is held after it last changed. `heating` is the
    panel's latest word on whether a heater is enabled (HEATER_FLOW)."""
    d = cmd.get("device")
    if heating and cmd.get("action") == "set" and d in HEATER_FLOW:
        return max(SWITCHES[d]["cooldown_s"],
                   max(SETPOINTS[h]["cooldown_s"] for h in HEATERS))
    if cmd.get("action") == "all_off":
        return 30
    if cmd.get("action") == "drain":
        return DRAIN_COOLDOWN_S
    if cmd.get("action") == "resync":
        return 60
    if cmd.get("action") == "program":
        return PROGRAM_COOLDOWN_S
    if cmd.get("action") == "heat":
        return SETPOINTS[d]["cooldown_s"] if d in SETPOINTS else 300
    return (SWITCHES.get(d) or SETPOINTS.get(d) or {}).get("cooldown_s", 10)

def cooldown_key(cmd):
    """What a cooldown is counted against: the device, except that a heater's
    TEMPERATURE and its ON/OFF are two clocks. Short-cycling is about the
    burner starting and stopping, which is `heat`; a setpoint changed and then
    the heater switched on a minute later is the ordinary way to start it."""
    d = cmd.get("device")
    return f"{d}:setpoint" if cmd.get("action") == "setpoint" and d in HEATERS else d


def describe(cmd, cfg=None):
    """One line, for an audit entry and for the page. Must not be reversible into
    anything the reader could not already see.

    Uses the owner's name for the circuit where there is one, so the audit log
    reads "Booster pump on" rather than "Aux 4 on" — a record of something done
    to a physical system is worth being able to read a year later.
    """
    a = cmd.get("action")
    if a == "all_off":
        return "turn everything off"
    if a == "resync":
        return "resync the panel"
    if a == "cron":
        # The audit keeps the count only (server.command); the list itself is
        # read back off the Pi and reported with the schedules.
        v = cmd.get("value")
        n = len(v.get("schedules") or []) if isinstance(v, dict) else v
        return (f"save AqualinkD's schedules ({n} in all)" if isinstance(n, int)
                else "save AqualinkD's schedules")
    d = cmd.get("device")
    if a == "program":
        t = program_times(cmd.get("value"))
        return (f"{d} program to on {clock_words(t[0])}, off {clock_words(t[1])}"
                if t else f"{d} program change")
    if a == "drain":
        try:
            m = int(cmd.get("value"))
        except (TypeError, ValueError):
            return f"{DRAIN_LABEL} change"
        return (f"{DRAIN_LABEL} closed" if m == 0
                else f"{DRAIN_LABEL} open for {m} min")
    label = label_for(d, cfg)
    if a in ("set", "heat"):
        return f"{label} {'on' if cmd.get('value') else 'off'}"
    if cmd.get("value") is None:
        # An action with no value -- the rest of them are named above, so this
        # is a new one, and "Filter pump to None" is not a sentence.
        return f"{label} {a}" if a else label
    return f"{label} to {cmd.get('value')}"


def from_detail(device, detail, cfg=None):
    """Rebuild the command that a stored audit `detail` came from.

    audit.csv keeps a command as `object` (the device) and `detail` -- the
    action, and the value after an "=" when there is one: "set=1", "set=0",
    "setpoint=88", "all_off". Turning that back into the dict describe() takes
    was done inline in server.py as `detail.split("=", 1)[1]`, which hands over
    a STRING -- and describe() asks `if cmd.get("value")`, where the string
    "0" is TRUE.

    SO EVERY SWITCH-OFF IN THE DURABLE LOG RENDERED AS ON. Measured:
    `set=0` produced "Filter pump on". The session half of the table was
    unaffected because it keeps the original command object with a real 0 in
    it, so the row was right until a restart and then quietly inverted -- and
    a restart is the exact state the durable half exists for.

    It lives here because this is where the vocabulary lives: `describe()` is
    the one sentence a command is written as, and the inverse of it has no
    business being a line of the HTTP layer.
    """
    action, eq, raw = str(detail or "").partition("=")
    value = None
    if eq and raw != "":
        if raw.lower() in ("true", "false"):
            value = raw.lower() == "true"
        else:
            try:
                value = int(raw)
            except ValueError:
                try:
                    value = float(raw)
                except ValueError:
                    value = raw
    return {"device": device, "action": action, "value": value}

def catalogue(cfg=None):
    """What the server may offer, so the page cannot present a control the agent
    would refuse.

    `label` and `why` are resolved here rather than read straight off SWITCHES,
    because a circuit the panel does not name has two different honest cards:
    one that says what the owner called it, and one that admits nobody has said.
    Resolving it in the catalogue keeps that decision in the shared vocabulary
    instead of in the page, where a second copy would go stale.
    """
    def _sw(dev, spec):
        named = _labels(cfg).get(dev)
        why = spec.get("why")
        if spec.get("nameable") and not named:
            # "either" answers a sentence about what the panel does not report;
            # a circuit it does report has no such sentence before it.
            note = UNNAMED_NOTE if why else UNNAMED_NOTE.replace(" either", "").lstrip()
            why = (why or "") + note.replace("{device}", dev)
        return {"label": named or spec["label"], "cooldown_s": spec["cooldown_s"],
                "why": why or None, "named": bool(named) or not spec.get("nameable")}

    return {
        "switches": {k: _sw(k, v) for k, v in SWITCHES.items()},
        # value_column travels with the rest: the page reads the CURRENT setpoint
        # through it, and a projection that dropped it silently is why three of
        # the four cards said "setpoint not reported" even once the columns
        # existed and the samples carried them.
        "setpoints": {k: {"label": label_for(k, cfg), "min": v["min"], "max": v["max"],
                          "cooldown_s": v["cooldown_s"], "why": v.get("why"),
                          "value_column": v.get("value_column"),
                          "unit": v.get("unit", "°F"), "icon": v.get("icon", "thermo"),
                          "unreported": v.get("unreported", "setpoint not reported"),
                          "read_only": v.get("read_only") or None,
                          "default": v.get("default")}
                      for k, v in SETPOINTS.items()},
        "actions": list(ACTIONS), "heaters": list(HEATERS), "max_age_s": MAX_AGE_S,
        "drain": {"device": DRAIN_DEVICE, "label": DRAIN_LABEL,
                  "max_min": DRAIN_MAX_MIN, "default_min": DRAIN_DEFAULT_MIN,
                  "cooldown_s": DRAIN_COOLDOWN_S},
        "rate_limit": RATE_LIMIT, "rate_window_s": RATE_WINDOW_S,
    }

# Device -> the samples.csv column that reports its state, and the inverse.
#
# This mapping existed FIVE times — twice in server.py forty lines apart, once
# in agent.py on the Pi, once in panels.py and inverted once in render.py — and
# render.py's comment claimed "this is the only place the two meet". Two of
# those copies are on different machines and are released separately, which is
# the exact shape of drift commands.py exists to prevent: the server and the agent
# already validate the vocabulary against this module, and the column is simply
# the other half of the same vocabulary.
#
# A device with column None reports no state at all. That is a fact about the
# panel, not a gap in the table, so it is written down rather than left to be
# inferred from a missing key.
STATE_COLUMN = {d: spec.get("column") for d, spec in
                list(SWITCHES.items()) + list(SETPOINTS.items())}
COLUMN_DEVICE = {col: d for d, col in STATE_COLUMN.items() if col}

def state_column(device):
    """The samples.csv column reporting `device`, or None if the panel is silent."""
    return STATE_COLUMN.get(device)


# --------------------------------------------------- readings that need flow
# Sensors that sit in the plumbing and only mean anything while water is moving
# past them. Both collectors -- the Pi's agent and bin/sample -- pass their
# finished row through drop_stale_flow_readings() before it is written.
#
# The panel's "I cannot measure that right now" answer, as a value rather than
# as a number typed wherever it is needed. agent.py held its own copy and so
# could have drifted from the rule below that interprets it.
# How long a commanded change stays "waiting" before the page and the server
# both stop expecting the panel to agree.
#
# ONE NUMBER, BECAUSE THERE WERE TWO. The server gave up after 240 seconds and
# the page's own watch ran for 20 minutes, so for sixteen minutes the tab that
# SENT a command said it was still waiting while every other view — a second
# browser, a reload, anything reading `pending` from /api/health — showed
# nothing outstanding. Two screens, one pool, opposite answers.
PENDING_GIVES_UP_S = 240

NO_READING = -999

# WHY THIS IS NOT JUST THE -999 RULE
#   AqualinkD answers -999 for Temperature/Pool and Temperature/Spa when the
#   pump is off, and num()/val() already drop that sentinel. SWG/PPM does NOT.
#   It keeps answering the last figure the cell measured, unchanged, for as long
#   as the pump stays off -- 3500 held from 22:00 to 09:53 the next morning, then
#   3400 from 16:13 to 09:47, bit-identical across every sample in between. The
#   docs asserted the sentinel covered "the SWG and water temperature" alike; it
#   covers the temperature and not the salt.
#
#   So 131 of the first 189 salt readings ever stored were the same latched
#   number written down again, indistinguishable in the CSV from 131 fresh
#   measurements. render.by_day() averages the salt column over every row in a
#   day, which meant the daily figure was mostly a weighted vote for whatever
#   the cell happened to read at the moment the pump shut off, and the apparent
#   stability of the series was an artefact of counting one reading many times
#   (all rows sd 79 ppm; live readings only, 153).
#
#   A latched value is not a wrong reading to be corrected later -- it is not a
#   reading at all, and the place to refuse it is the collector, before it
#   becomes history. This is the same judgement the -999 sentinel already gets.
FLOW_DEPENDENT = ("salt_ppm", "pool_temp", "spa_temp")

def drop_stale_flow_readings(row, pump_col="pump"):
    """Blank the flow-dependent readings in `row` when the pump is not running.

    Returns the same dict, mutated. Only the panel's own pump state decides;
    a row that does not say whether the pump ran is left alone, because
    guessing is how a real reading gets thrown away.
    """
    if not pump_stopped(row, pump_col):
        return row
    for col in FLOW_DEPENDENT:
        if col in row:
            row[col] = ""
    return row

def pump_stopped(row, pump_col="pump"):
    """The rule above, as a question: does this row say the pump was off?

    For a READER that wants one flow-dependent figure from a row it may not
    change -- render.rows() hands out shared rows -- without copying the whole
    row to blank it. `flow_reading()` is the same rule applied to one cell.
    """
    return str(row.get(pump_col, "")).strip() == "0"

def flow_reading(row, col, pump_col="pump"):
    """`row[col]`, or "" where drop_stale_flow_readings() would have blanked it."""
    if col in FLOW_DEPENDENT and col in row and pump_stopped(row, pump_col):
        return ""
    return row.get(col)
