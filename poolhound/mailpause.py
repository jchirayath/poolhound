"""Pausing email, and the summary of what was held while it was paused.

WHY A PAUSE AND NOT A SWITCH. Turning email off on Settings is a decision that
outlives the reason for it: somebody draining the pool for a week turns it off,
and in October the chlorine is gone and nobody is told. A pause carries its own
end. "Until I resume" exists too, and the page says so for as long as it lasts.

WHAT GETS THROUGH. Critical alarms, and the urgent ones that cost equipment or
safety by morning: a heater firing with no flow, the spa too hot, freezing air
with the pump stopped, a schedule that did not switch something off. A source
going quiet is urgent too and is held -- it is the noise a pause is FOR, when
somebody is working on the Pi. The caller decides; this module only holds.

WHAT HAPPENS TO THE REST. Held, not dropped: each one is written to a small
file in the data directory, and when the pause ends the watchdog sends ONE
email listing them. A pause that silently loses a "the pool heater came on"
is a pause nobody can trust with a week away.

WHERE THE STATE LIVES. `notify.paused_until` and `notify.paused_since` in
config.toml, because the scheduler thread and the watchdog are different
processes and both already read config on every pass. The held list is data,
not configuration, so it is a file beside the CSVs under its own lock.
"""
import datetime as dt, json, os

from . import config, locking

FOREVER = "forever"
# What the page offers, in hours. A week is the longest timed pause; longer
# than that is "until I resume", which says so rather than pretending to end.
DURATIONS = (1, 8, 24, 168)
HELD_FILE = ".mail-held.json"


def _now(now=None):
    """Naive local time, the clock render.when() and the watchdog run on."""
    now = now or dt.datetime.now()
    return now.astimezone().replace(tzinfo=None) if now.tzinfo else now


def _parse(v):
    # render.when owns reading a stored timestamp; written with an offset,
    # read back as naive local.
    from .render import when
    return when(str(v)) if v else None


def _stamp(t):
    """Stored WITH its offset, so the file says what zone it meant."""
    return t.astimezone().isoformat(timespec="minutes")


def state(cfg, now=None):
    """{"paused": bool, "until": local datetime | None, "forever": bool,
    "since": aware datetime | None}. Expired is not paused: nothing needs to
    run at the moment a pause ends, the next reader simply finds it over."""
    n = (cfg or {}).get("notify") or {}
    raw = str(n.get("paused_until") or "").strip()
    since = _parse(n.get("paused_since")) if n.get("paused_since") else None
    if raw == FOREVER:
        return {"paused": True, "until": None, "forever": True, "since": since}
    until = _parse(raw) if raw else None
    live = bool(until and until > _now(now))
    return {"paused": live, "until": until if live else None, "forever": False,
            "since": since}


def paused(cfg, now=None):
    return state(cfg, now)["paused"]


def updates_for(hours=None, forever=False, resume=False, now=None):
    """The config.toml edits for a pause request, as {(section, key): value}.
    Refuses a duration the page does not offer, rather than clamping it: a
    pause someone did not choose is worse than an error."""
    now = _now(now)
    if resume:
        return {("notify", "paused_until"): "", ("notify", "paused_since"): ""}
    if forever:
        until = FOREVER
    elif hours in DURATIONS:
        until = _stamp(now + dt.timedelta(hours=hours))
    else:
        raise ValueError(f"pause for {', '.join(map(str, DURATIONS))} hours, "
                         f"or until resumed")
    return {("notify", "paused_until"): until,
            ("notify", "paused_since"): _stamp(now)}


def describe(st):
    """One line for the page and the emails."""
    if not st["paused"]:
        return "Email is live."
    if st["forever"]:
        return "Email is paused until you resume it."
    return f"Email is paused until {st['until']:%a %-d %b %H:%M}."


# ------------------------------------------------------------- the held list

def _path(cfg):
    return os.path.join(config.data_dir(cfg), HELD_FILE)


def held(cfg):
    try:
        with open(_path(cfg)) as f:
            got = json.load(f)
        return got if isinstance(got, list) else []
    except (OSError, ValueError):
        return []


def hold(cfg, title, severity="info", now=None):
    """Record one email that the pause kept back."""
    item = {"at": _stamp(_now(now)), "title": str(title),
            "severity": severity}
    with locking.exclusive(config.data_dir(cfg), "mail-held"):
        items = held(cfg) + [item]
        locking.replace_atomically(_path(cfg), lambda f: json.dump(items, f, indent=1))
    return item


def flush(cfg, send, now=None):
    """Send the summary of what was held, once, and only when not paused.

    `send(alert) -> (ok, err)`. The list is cleared only on a send that
    happened, so a failed summary is offered again next run. Returns
    (count_summarised, ok, err); (0, True, None) when there is nothing to say.
    """
    if paused(cfg, now):
        return 0, True, None
    with locking.exclusive(config.data_dir(cfg), "mail-held"):
        items = held(cfg)
        if not items:
            return 0, True, None
        ok, err = send(summary(items))
        if ok:
            try:
                os.remove(_path(cfg))
            except OSError:
                pass
    return len(items), ok, err


def summary(items):
    from . import mail
    facts = []
    for i in items:
        t = _parse(i.get("at"))
        facts.append((f"{t:%-d %b %H:%M}" if t else "?", i.get("title", "")))
    n = len(items)
    return mail.Alert(
        subject=f"While email was paused: {n} alert{'s' if n != 1 else ''} held",
        detail=("Email is live again. These were held while it was paused, and "
                "are listed here once rather than resent one by one. The "
                "dashboard has the current state of each."),
        facts=facts, severity="info")
