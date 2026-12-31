"""The Pi's routes: what each POST under /api/agent/ does with what it sent.

server.Handler._post_agent authenticates the agent's Bearer token and reads a
bounded JSON object before any of these runs; the agent has no page to load a
session token from, so neither the Origin pair nor an identity applies.
The agent's two GETs -- the command stream and the pod read -- are on the
Handler itself, because each holds or refuses the connection before any route
is chosen.

Each handler returns (result, err): err answers 400 with that sentence, and
otherwise result answers 200. Anything server.py holds is reached through
`_server()`, the module as it is at the moment of the call.
"""
import re

from . import audit, config


def _server():
    from . import server
    return server


def sample(h, body):
    """POST /api/agent/sample: one reading of the panel."""
    # ingest_sample marks the pages dirty on a stored sample only;
    # renderer.py renders them. This used to render here as well,
    # so every stored sample rendered admin.html twice.
    return _server().ingest_sample(body, config.load())


def note(h, body):
    """POST /api/agent/note: a change made at the panel, not by us."""
    return _server().record_panel_change(body, config.load())


def sync(h, body):
    """POST /api/agent/sync: scenes and schedules, kept in step with the Pi."""
    # The Pi runs them. Only when something changed
    # (docs/LOCAL-AND-SYNC.md).
    from . import sync as _sync
    return _sync.exchange(body, config.load())


def schedules(h, body):
    """POST /api/agent/schedules: both kinds of equipment schedule."""
    # As the Pi read them. A snapshot, replaced whole each time, so it is
    # a JSON file and not a CSV: nothing here is history.
    from . import programs as _prog
    return _prog.ingest(body, config.load())


def meter(h, body):
    """POST /api/agent/meter: the water meters and the drain valve, as read."""
    # Off Home Assistant on the Pi (docs/WATER-METERS.md). Nothing here
    # renders: Phase 1 stores, and nothing on either page reads meters.csv yet.
    from . import water
    cfg = config.load()
    res, err = water.ingest(body, cfg)
    if res is not None:
        res["local_drain_min"] = _rain_allowance(cfg)
        # The drain opening or shutting, by email, now rather than at the
        # watchdog's next run -- on a thread, so a slow relay never holds the
        # Pi's push.
        import threading
        threading.Thread(target=water.tell_drain, args=(cfg,), daemon=True,
                         name="poolhound-drain-email").start()
    return res, err


def _rain_allowance(cfg):
    """water.rain_allowance_min() over the stored rain; 0 if it cannot be read.

    Never fails the push: the readings are already stored, and 0 leaves the
    Pi on its own floor, the cautious direction."""
    from . import pool_shape, render as R, water
    try:
        sg = water.suggestion(R.rows("weather.csv"), R.rows(water.FILE), cfg,
                              pool_shape.load(cfg))
        return water.rain_allowance_min(sg)
    except Exception:                                    # noqa: BLE001
        return 0


def ack(h, body):
    """POST /api/agent/ack: what the agent did with one command."""
    # AN ACK NAMES A COMMAND, OR IT IS NOT AN ACK.
    #
    # Nothing was validated: an absent id became "", a JSON null
    # became the literal string "None", and an id that was never
    # issued was accepted — each one writing a PERMANENT
    # control.ack row to audit.csv on the share, and each rendered
    # in the Pool control log as a command whose name is blank or
    # the word "None". The queue forgets on restart; audit.csv does
    # not.
    cmd_id = str(body.get("id") or "")[:64]
    if not re.fullmatch(r"[0-9a-fA-F-]{8,64}", cmd_id):
        return None, "an ack needs the id of the command it answers"
    outcome = {k: v for k, v in body.items() if k != "id"}
    # An id this process never issued is not refused — the server may
    # have restarted since, and the agent is right to report what it
    # did — but it must not be written to the permanent record as a
    # command, because nothing can ever pair it with one.
    S = _server()
    known = S.QUEUE.knows(cmd_id)
    S.QUEUE.ack(cmd_id, outcome)
    # THE OTHER HALF OF A CONTROL ROW. "control" is recorded when a
    # command is issued and the answer was kept only in this
    # process's ring, which a restart or a second process empties --
    # so the durable trail said the spa heater had been ASKED for
    # and never whether the panel did it. One row per command, not
    # per sample: /api/agent/sample fires every fifteen minutes and
    # auditing that would be 35,000 rows a year of "a reading
    # arrived", which is what samples.csv already is.
    if known:
        audit.record("control.ack", cmd_id,
                     ", ".join(f"{k}={v}" for k, v in sorted(outcome.items()))[:400]
                     or "no result reported",
                     by="agent", cfg=config.load(), id=cmd_id)
    return {"ok": True}, None


# THE ROUTE TABLE. Not in access.NEEDS, which is a table about PEOPLE: these
# are authenticated by the agent's token, and the vhost routes /api/agent/*
# past the sign-in on purpose.
ROUTES = {
    "/api/agent/sample": sample,
    "/api/agent/note": note,
    "/api/agent/sync": sync,
    "/api/agent/schedules": schedules,
    "/api/agent/ack": ack,
    "/api/agent/meter": meter,
}
