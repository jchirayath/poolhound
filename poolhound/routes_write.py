"""The write routes: what each POST does once server.Handler.do_POST admits it.

do_POST runs every check before any of these is called -- Host, Origin, the
session token (or, for the two public routes, their own rate limit), the
signed-in identity, access.may(), the body's size, deadline and shape, and the
per-person write budget. Nothing here repeats a check and nothing here may be
reached without them: the tables below are read by Handler._dispatch_write
alone.

TWO TABLES, BECAUSE A WRITE AND AN ANSWER END DIFFERENTLY.
  WRITES   change something a page shows -- a CSV, config.toml, or at least a
           row in audit.csv, which the private build's audit panel renders. The
           handler returns (result, err); _dispatch_write answers 400 on err
           and otherwise re-renders both builds before answering 200.
  ANSWERS  change nothing a page shows (the calculator, the assistant, scenes,
           schedules) and answer for themselves, without a render. A public
           route that rendered would rebuild both pages for every anonymous
           press.

Anything server.py holds is reached through `_server()`, the module as it is
at the moment of the call, so a test that swaps `server.command` or
`server.log_chemical` reaches the call made here.
"""
from . import audit


def _server():
    from . import server
    return server


# ---------------------------------------------------------------- doses
def chemical(h, data, cfg):
    """POST /api/chemical: log a dose."""
    return _server().log_chemical(data, cfg, h.whoami())


def chemical_edit(h, data, cfg):
    """POST /api/chemical/edit: correct a logged dose, in place."""
    return _server().edit_chemical(data, cfg, h.whoami())


def chemical_delete(h, data, cfg):
    """POST /api/chemical/delete."""
    return _server().delete_chemical(data, cfg, h.whoami())


# Under /api/chemical/ on purpose: the vhost's private matcher already
# carries /api/chemical/*, so these are gated at the proxy by the line
# that gates the dose routes rather than by one somebody must remember.
def stock(h, data, cfg):
    """POST /api/chemical/stock: record chemical bought."""
    return _server().log_stock(data, cfg, h.whoami())


def stock_edit(h, data, cfg):
    """POST /api/chemical/stock/edit."""
    return _server().edit_stock(data, cfg, h.whoami())


def stock_delete(h, data, cfg):
    """POST /api/chemical/stock/delete."""
    return _server().delete_stock(data, cfg, h.whoami())


# ---------------------------------------------------------------- volume
def pool_shape_save(h, data, cfg):
    """POST /api/pool-shape: SAVE a shape as this pool's volume. Gated."""
    return _server().save_pool_shape(data, cfg, h.whoami())


def pool_shape_compute(h, data, cfg):
    """POST /api/pool-shape/compute: the public calculator. Pure."""
    # ANSWERED HERE, NOT RENDERED. This fell through to the re-render
    # at the bottom, so every anonymous calculator press -- 30 a minute
    # per client, from anyone -- rebuilt BOTH pages from every CSV. It
    # changes nothing a page shows; it is a pure function.
    result, err = _server().compute_pool_shape(data, cfg)
    return h._json(400 if err else 200, {"error": err} if err else result)


# ---------------------------------------------------------- notifications
def notify_test(h, data, cfg):
    """POST /api/notify-test: send a test alert."""
    return _server().send_test_notification(data, cfg, h.whoami())


def notify_pause(h, data, cfg):
    """POST /api/notify-pause: pause or resume email."""
    return _server().pause_email(data, cfg, h.whoami())


def refresh(h, data, cfg):
    """POST /api/refresh: run collectors now."""
    return _server().refresh_sources(data, cfg, h.whoami())


# ------------------------------------------------------------ credentials
def credential(h, data, cfg):
    """POST /api/credential: store or forget one service's credential."""
    S = _server()
    result, err = S.save_credential(data, cfg)
    if not err:
        audit.record("credential",
                     S._s(data.get("service"))[:40],
                     "forgotten" if data.get("forget") else "set",
                     by=h.whoami(), cfg=cfg)
    return result, err


def credential_import(h, data, cfg):
    """POST /api/credential/import."""
    return _server().import_credentials(data, cfg, h.whoami())


# ---------------------------------------------------------------- control
def control(h, data, cfg):
    """POST /api/control: one press on the panel."""
    # command() issues AND audits -- the one path a schedule takes too.
    # Keys starting "_" are the server's own (a scene's off-after);
    # a request does not get to set them.
    data = {k: v for k, v in data.items() if not str(k).startswith("_")}
    # An action can cost more than the route: the drain is admin only.
    from . import access
    ok, need, have = access.may_action(h.whoami(), data.get("action"), cfg, h.roles())
    if not ok:
        return None, f"this needs {need} access and you have {have}"
    return _server().command(data, cfg, h.whoami())


def scene_save(h, data, cfg):
    """POST /api/scene: save a scene."""
    return _scene(h, "/api/scene", data, cfg)


def scene_delete(h, data, cfg):
    """POST /api/scene/delete."""
    return _scene(h, "/api/scene/delete", data, cfg)


def _scene(h, route, data, cfg):
    from . import scenes as _SC
    fn = _SC.save if route == "/api/scene" else _SC.delete
    result, err = fn(data, h.whoami(), cfg)
    if err:
        return h._json(400, {"error": err})
    audit.record(route.replace("/api/", "").replace("/", "."),
                 (result or {}).get("name") or (result or {}).get("id", ""),
                 (_SC.describe(result, cfg)[:360] if route == "/api/scene"
                  else "deleted"),
                 by=h.whoami(), cfg=cfg, id=(result or {}).get("id", ""))
    _server().QUEUE.nudge()          # the Pi holds the scenes too: sync now
    return h._json(200, result)


def schedule_create(h, data, cfg):
    """POST /api/schedule: arrange a command for later."""
    return _schedule_change(h, "/api/schedule", data, cfg)


def schedule_cancel(h, data, cfg):
    """POST /api/schedule/delete."""
    return _schedule_change(h, "/api/schedule/delete", data, cfg)


def _schedule_change(h, route, data, cfg):
    from . import schedule as _schedule
    fn =_schedule.create if route == "/api/schedule" else _schedule.cancel
    result, err = fn(data, h.whoami(), cfg)
    if err:
        return h._json(400, {"error": err})
    # Who arranged for the pool to be told something later, on
    # the same durable record as who told it something now.
    audit.record(route.replace("/api/", "").replace("/", "."),
                 (result or {}).get("device") or (result or {}).get("id", ""),
                 (f"{result.get('action')}={result.get('value')} "
                  f"{_schedule.describe_when(result)}"
                  if route == "/api/schedule" else "cancelled"),
                 by=h.whoami(), cfg=cfg, id=(result or {}).get("id", ""))
    _server().QUEUE.nudge()          # the Pi runs the schedules: sync now
    # Nothing on the rendered page depends on a schedule, and a
    # render is the slow part of a write: answered now.
    return h._json(200, result)


# --------------------------------------------------------------- readings
def reading(h, data, cfg):
    """POST /api/reading: a hand-entered test."""
    return _server().save_reading(data, cfg, h.whoami())


def lab_correction(h, data, cfg):
    """POST /api/lab-correction: correct a lab reading, never delete it."""
    return _server().save_correction(data, cfg, h.whoami())


def maintenance(h, data, cfg):
    """POST /api/maintenance."""
    return _server().save_maintenance(data, cfg, h.whoami())


def ask(h, data, cfg):
    """POST /api/ask: one question to the assistant. Spends money."""
    # The provider call blocks for as long as the model takes, on a
    # threaded server whose other handlers are short. That is acceptable
    # here and nowhere else: this is one request, made by a person who
    # pressed a button and is watching a spinner, and assistant.ask()
    # carries its own timeout so the thread cannot be held for ever.
    from . import assistant
    answer, err = assistant.ask(_server()._s(data.get("question")), cfg)
    # Nothing on either page depends on a question, and the render is
    # the slow part of a write: answered now.
    if err:
        return h._json(400, {"error": err})
    return h._json(200, {"answer": answer,
                         "left": assistant.budget_left()})


# --------------------------------------------------------------- settings
def settings(h, data, cfg):
    """POST /api/settings: the keys settings_write.SETTABLE allows."""
    result, err = _server().save_settings(data, cfg)
    if not err:
        # WITH THE VALUES. Every other audited action records what it
        # did; settings recorded only which keys were touched, so the
        # pool volume -- "the input every dose calculation multiplies
        # through" -- could go from 12,800 to 5,000 and the permanent
        # record said "volume_gallons". Six months later, when the doses
        # stopped working, the audit could not say what it had been. The
        # saved map holds no secrets by construction: a credential is
        # not a SETTABLE key.
        _saved = (result or {}).get("saved", {})
        audit.record("settings", ",".join(sorted(_saved)),
                     ", ".join(f"{k}={v}" for k, v in sorted(_saved.items())),
                     by=h.whoami(), cfg=cfg)
    return result, err


# THE ROUTE TABLES. A path added to either is live behind every check in
# do_POST; t_access in selftest reads both and refuses one access.NEEDS has
# not priced. The photo upload is not here: its body is a different size and
# is bounded differently, so do_POST hands it to Handler._post_photo itself.
WRITES = {
    "/api/chemical": chemical,
    "/api/chemical/edit": chemical_edit,
    "/api/chemical/delete": chemical_delete,
    "/api/chemical/stock": stock,
    "/api/chemical/stock/edit": stock_edit,
    "/api/chemical/stock/delete": stock_delete,
    "/api/pool-shape": pool_shape_save,
    "/api/notify-test": notify_test,
    "/api/notify-pause": notify_pause,
    "/api/refresh": refresh,
    "/api/credential": credential,
    "/api/credential/import": credential_import,
    "/api/control": control,
    "/api/reading": reading,
    "/api/lab-correction": lab_correction,
    "/api/maintenance": maintenance,
    "/api/settings": settings,
}

ANSWERS = {
    "/api/pool-shape/compute": pool_shape_compute,
    "/api/scene": scene_save,
    "/api/scene/delete": scene_delete,
    "/api/schedule": schedule_create,
    "/api/schedule/delete": schedule_cancel,
    "/api/ask": ask,
}
