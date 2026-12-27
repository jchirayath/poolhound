"""The read routes: what each GET under /api/ answers.

server.Handler.do_GET decides WHETHER a request reaches one of these -- the
Host check, the agent's two routes, the private page's sign-in gate and the
signed-in redirect all run first -- and ROUTES below decides WHICH. Each
function takes the handler and answers through it, so the guards it calls
(signed_in(), may(), origin_ok()) are the handler's own and cannot drift from
the ones every other route uses.

Anything server.py holds is reached through `_server()`, the module as it is
at the moment of the call: a test that swaps `server.PUBLIC_HOST` must reach
the comparison made here, and a breaker re-imports server.py.
"""
import datetime as dt, os, re, urllib.parse

from . import access, audit, config, switchlog, vault
from . import commands as CMD
from .export import EXPORTABLE, FILE_NEEDS, ROWS_MAX, export_one, export_zip, rows_slice


def _server():
    from . import server
    return server


def _admit(h, route, key="needs"):
    """(cfg, have, None) when this caller may read `route`, else
    (None, None, the refusal) -- `have` being the caller's level.

    The two locks every private read carries. Behind a proxy, an identity the
    proxy vouched for -- "local" reaching a PUBLIC_HOST process means no proxy
    header arrived, which is an anonymous caller, not the owner at the console.
    And the role: access.NEEDS prices each route, and a table that declares a
    permission nothing enforces is worse than no table.
    """
    if _server().PUBLIC_HOST and not h.signed_in():
        return None, None, h._json(401, {"error": "sign-in required"})
    cfg = config.load()
    ok, need, have = h.may(route, cfg)
    if not ok:
        return None, None, h._json(403, {
            "error": f"this needs {need} access and you have {have}",
            key: need, "have": have})
    return cfg, have, None


# ------------------------------------------------------------------ export
EXPORT = "/api/export"


def export(h, route):
    """GET /api/export (everything, zipped) and /api/export/<name> (one file).

    Matched on the RESOLVED path by do_GET, as a prefix, so it is not in
    ROUTES.
    """
    # Somebody's whole pool history. Same gate as the authenticated
    # page: a signed-in person only, and never an anonymous caller on a
    # public host. The Caddy @private list carries these paths too, so
    # this is the second of two locks rather than the only one.
    #
    # AND the role. access.NEEDS says this route is admin, and it said so
    # while nothing consulted it: the authorization check lives in
    # do_POST and the export is a GET, so a `view` account could download
    # every reading, every dose, every settings change and audit.csv
    # itself — the record of who did what. A table that declares a
    # permission nothing enforces is worse than no table, because the
    # next person reads it and believes it.
    #
    # "need", not "needs": this refusal has always spelled it the way
    # do_POST's does, and the page reads both.
    cfg, _have, refused = _admit(h, EXPORT, key="need")
    if cfg is None:
        return refused
    if route == EXPORT:
        blob = export_zip(config.load())
        stamp = dt.datetime.now().strftime("%Y%m%d")
        return h._download(blob, f"poolhound-{stamp}.zip", "application/zip")
    name = route[len(EXPORT + "/"):]
    blob = export_one(name, config.load())
    if blob is None:
        return h._json(404, {"error": "no such export"})
    return h._download(blob, name, "text/csv; charset=utf-8")


# ------------------------------------------------------------------ health
def health(h):
    """GET /api/health: the handshake both builds make before anything else.

    Public by design (checks.gates.PUBLIC_GET says why), so the decision about
    what a stranger is told is made in here rather than by the route table.
    """
    S = _server()
    if not h.origin_ok():
        return h._json(403, {"error": "cross-origin request refused"})
    from . import __version__ as ver
    who = h.whoami()
    # The session token is what unlocks writing, so a public visitor
    # does not get one. The page then renders read-only by itself
    # rather than offering buttons that would be refused.
    # signed_in IS SENT, so the page does not have to re-derive it.
    # This was the SIXTH call site of the sentinel bug and the only one
    # outside Python: the page tested `j.user !== 'local'`, which is
    # true of "anonymous", so every anonymous visitor to the public site
    # had their name rendered as the literal "anonymous" and was shown a
    # SIGN-OUT control -- the exact thing the comment beside that line
    # warns against, "a sign-out shown to somebody who is not signed in
    # is a dead control that makes the page look broken".
    #
    # The fix for the other five was one predicate; shipping its ANSWER
    # rather than its inputs is the same fix, applied across the wire.
    # A seventh sentinel would now change nothing on the page.
    # SAYS WHETHER THE TRUST BOUNDARY IS PROVEN, rather than leaving
    # it to be inferred. False means identity is being accepted on
    # docker network position alone -- see PROXY_SECRET. It is a
    # boolean about configuration, never the secret itself.
    # THE VERSION, THE START TIME AND proxy_auth ARE NOT FOR STRANGERS.
    # They went to every anonymous caller: the exact build to match
    # against an advisory, when the process last restarted, and whether
    # identity is currently believed on network position alone -- which
    # is a description of the weakness, handed to whoever asks. The
    # public page reads none of them. Moved into the private half below.
    body = {"ok": True, "api": 1,
            "user": who, "public": bool(S.PUBLIC_HOST),
            "signed_in": h.signed_in()}
    # THE SAME SENTINEL BUG AS THE REDIRECT, in the one response that
    # hands out the CSRF token. `who != "local"` meant "a person signed
    # in", and the moment whoami() gained a second not-a-person answer
    # every anonymous visitor to the public site was issued a session
    # token AND the private half of this body -- role, whether an agent
    # is connected, what is pending, and the panel's current equipment
    # states, which is operational detail about somebody's home.
    #
    # signed_in() covers both sentinels. Writes were still refused at the
    # proxy throughout, but the token is what makes the Origin/Host pair
    # meaningful and it is not something to hand to anybody who asks.
    if not S.PUBLIC_HOST or h.signed_in():
        body["token"] = S.TOKEN
        body.update({"version": ver, "started": S.STARTED,
                     "proxy_auth": bool(S.PROXY_SECRET)})
        # Answered by the process that actually holds the SSE
        # connections, which is the only one that knows. Withheld from
        # anonymous callers: whether the house is currently reachable is
        # operational detail about somebody's home, not a public stat.
        # So the page can dim what this reader cannot use. The refusal
        # above is the boundary; this is courtesy, and the page is one
        # file for everybody so it has to be asked for at runtime.
        _cfg = config.load()
        # The roles the identity provider presented, read the same
        # way every gate reads them, and RECORDED here -- every open
        # page polls this route -- so a schedule firing with nobody
        # present is judged by what the directory last said
        # (access.remembered). Only for a person: the console and
        # anonymous hold no roles to remember.
        _roles = h.roles()
        if h.signed_in():
            access.remember(who, _roles, _cfg)
        body["role"] = access.role(who, _cfg, _roles)
        body["roles"] = [r for r in _roles
                         if r.strip().lower() in access.role_map(_cfg)]
        body["access_policy"] = access.configured(_cfg)
        body["agents"] = S.QUEUE.agents_connected
        body["agent_revision"] = getattr(S.QUEUE, "agent_revision", None)
        # Why the agent routes are closed, when they are closed for a
        # reason other than nobody having configured a token. Read from
        # the last attempt rather than by asking the credential store
        # again: a failing Key Vault lookup is not cached, and this
        # endpoint is polled every few seconds.
        body["agent_token_error"] = S._agent_token_error[0]
        # WHETHER A ROTATION IS HALF DONE. The step people do not take
        # is the last one — retiring the outgoing token — and until
        # somebody takes it this install is accepting two credentials.
        # Both halves are reported because they are different facts: a
        # second slot exists at all, and the Pi is still presenting it.
        # Never the token or its fingerprint; a deadline and a boolean.
        _prev = vault.agent_token_previous()
        body["agent_token_rotating"] = (
            _prev[1].isoformat() if _prev else None)
        body["agent_on_previous_token"] = bool(S._on_previous_token[0])
        # What has been asked for but not yet seen in a reading...
        body["pending"] = S.pending_devices()
        # ...and what the panel currently says, so the page can correct
        # itself without a full reload. Relying on location.reload() to
        # deliver the confirmed state made the whole mechanism depend on
        # a page load landing and being fresh — and a browser holding
        # the pre-command render would show "waiting" indefinitely with
        # nothing wrong on the server at all.
        body["states"] = S.current_states()
        # Whether the thread that fires schedules and auto-offs is
        # alive, answered by the process that owns it. Nothing inside
        # a process can report the process's absence -- bin/watch
        # reads the file's alive_at for that -- but a thread that died
        # inside a live server is exactly what this can see.
        from . import schedule as _sched
        body["scheduler"] = _sched.health()
        # Whether the pages are current, and the last render that
        # failed. Renders happen on a thread now, after the request
        # that caused them has answered, so this is where a failure
        # that nobody was waiting for is said.
        from . import renderer as _renderer
        body["render"] = _renderer.status()
        # Whether Alexa is being told about changes (voice_events). Same
        # reason as the scheduler's: the reporter is silent when it works and
        # keeps its last failure in memory, so this process is the only one
        # that can say. Counts, times and our own error words; no token.
        from . import voice_events as _ve
        body["alexa_events"] = _ve.health()
    return h._json(200, body)


# -------------------------------------------------------------------- rows
def rows(h):
    """GET /api/rows?file=&since=&until=&limit=: a slice of one history file."""
    # Gated like the export it slices: this is the household's own
    # history, and the whole point is that it reaches further back than
    # the page does.
    _cfg, have, refused = _admit(h, "/api/rows")
    if _cfg is None:
        return refused
    q = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query)
    name = (q.get("file") or [""])[0]
    # The file's own price, on top of the route's. Without this a view
    # account reached audit.csv here that /api/export refuses them.
    need_file = FILE_NEEDS.get(name, "admin")
    if name in EXPORTABLE and not access.allows(have, need_file):
        return h._json(403, {
            "error": f"{name} needs {need_file} access and you have {have}",
            "needs": need_file, "have": have})
    # A PARAMETER THE RESPONSE REPORTS BACK IS ONE THE ROUTE ACCEPTS.
    #
    # `limit` was never read from the query and the response echoed
    # "limit": 500 as though it were the caller's, so ?limit=1 returned
    # 387 rows and said 500. And an unparseable date answered
    # {"matched": 0} — an authoritative "there are no rows" for a
    # question the route never understood, which is worse than an
    # error because the caller believes it.
    since = (q.get("since") or [""])[0][:32]
    until = (q.get("until") or [""])[0][:32]
    for label, v in (("since", since), ("until", until)):
        if v and not re.fullmatch(r"\d{4}-\d{2}(-\d{2}([T ].*)?)?", v):
            return h._json(400, {
                "error": f"{label}={v!r} is not a date. Use YYYY-MM-DD, "
                         f"or a full timestamp."})
    raw_limit = (q.get("limit") or [""])[0]
    limit = ROWS_MAX
    if raw_limit:
        try:
            limit = int(raw_limit)
        except ValueError:
            return h._json(400, {
                "error": f"limit={raw_limit!r} is not a whole number."})
        if limit < 1:
            return h._json(400, {"error": "limit has to be at least 1."})
        limit = min(limit, ROWS_MAX)
    got = rows_slice(name, _cfg, since=since, until=until, limit=limit)
    if got is None:
        return h._json(404, {"error": f"no readable file named {name!r}",
                             "available": sorted(n for n in EXPORTABLE
                                                 if n.endswith(".csv"))})
    return h._json(200, got)


# ------------------------------------------------- the live Control-tab reads
def schedules(h):
    """GET /api/schedules: this server's own scheduler, and what is next due."""
    # LIVE, so fetched: a render happens in a different process and
    # its idea of "next due" is stale the moment it is written.
    _cfg, _have, refused = _admit(h, "/api/schedules")
    if _cfg is None:
        return refused
    from . import schedule as _sched
    return h._json(200, _sched.listing(_cfg))


def notify_pause(h):
    """GET /api/notify-pause: whether email is paused, and until when."""
    # Fetched, because a pause ends on its own and the page was rendered
    # before it did.
    _cfg, _have, refused = _admit(h, "/api/notify-pause")
    if _cfg is None:
        return refused
    return h._json(200, _server().pause_status(_cfg))


def scenes(h):
    """GET /api/scenes: the household's scenes, and which are on."""
    # For the Control tab and the schedule form. Fetched, for the reason
    # everything live is.
    _cfg, _have, refused = _admit(h, "/api/scenes")
    if _cfg is None:
        return refused
    from . import scenes as _SC, schedule as _S
    # The panel's newest reading says which scenes are on. A small
    # tail: only the last row is read, and this is the CIFS share.
    return h._json(200, _SC.listing(_cfg, _S.recent_samples(tail=16 * 1024)))


def panel_schedules(h):
    """GET /api/panel-schedules: the panel's programs and AqualinkD's cron."""
    # As the Pi last pushed them. Fetched for the same reason as the
    # route above; NOT /api/schedules, which is this server's own
    # scheduler.
    _cfg, _have, refused = _admit(h, "/api/panel-schedules")
    if _cfg is None:
        return refused
    from . import programs as _prog
    return h._json(200, _prog.listing(_cfg))


def drain(h):
    """GET /api/drain: is the drain valve open, for how long, how much has gone."""
    # Live, so fetched: a render in another process cannot know the valve
    # moved. A tail of meters.csv, not the history: the share is CIFS.
    _cfg, _have, refused = _admit(h, "/api/drain")
    if _cfg is None:
        return refused
    import os as _os
    from . import config as _config, water as _W
    data = _config.data_dir(_cfg)
    return h._json(200, _W.drain_state(_W._tail(_os.path.join(data, _W.FILE)),
                                       _W.status(data=data)))


def commands(h):
    """GET /api/commands: the Control tab's command history, both halves."""
    S = _server()
    # The control tab's history was BAKED INTO THE RENDER. Cron renders
    # every six hours through `docker compose exec`, which is a
    # different process with an empty queue -- so twice a day the page
    # erased the command history and asserted "Nothing issued yet this
    # session. ... it starts empty after a restart", a restart that had
    # not happened, while the serving process still held the commands.
    # That is the defect README records as fixed for the offline banner
    # and left unfixed for the table beside it.
    #
    # Two halves, because they answer different questions. `session` is
    # this process's ring: what was issued and what the agent said back.
    # `durable` is audit.csv on the share, which survives a restart --
    # and which the page has been pointing readers at while giving them
    # no way to read it. audit.load() had zero callers.
    # The same door /api/export uses: see _admit().
    _cfg, _have, refused = _admit(h, "/api/commands")
    if _cfg is None:
        return refused
    try:
        # dict(r): audit.load() hands out shared, read-only rows, and
        # this list is annotated below.
        durable = [dict(r) for r in audit.load(_cfg, limit=200)
                   if (r.get("action") or "").startswith("control")]
        # The same sentence the session half renders, rebuilt from what
        # the row kept, so the table reads identically before and after
        # a restart. Without it the durable half showed the DEVICE in
        # the command column and the value asked for in the result
        # column, which is not what either column is for.
        for r in durable:
            if r.get("action") == "control" and not r.get("what"):
                # CMD.from_detail, not a split here. This built the
                # value as a STRING, and describe() asks whether it is
                # truthy -- so "0" was true and every switch-OFF in
                # this half of the table rendered as ON, which is the
                # half that survives a restart.
                r["what"] = CMD.describe(
                    CMD.from_detail(r.get("object", ""),
                                    r.get("detail") or ""), _cfg)
    except Exception:
        durable = []
    # AND WHAT WAS SWITCHED WITHOUT US, which is most of it. Derived
    # from the samples rather than from any log, because the panel
    # keeps none — see switchlog.py. Served here rather than rendered
    # for the same reason the two halves above are: a render can happen
    # in a different process from the one serving, and this table has
    # already been erased twice a day once.
    #
    # The whole audit is passed, not `durable`: that list is filtered to
    # 200 rows and sliced to 50 for display, and an attribution that
    # depended on a display limit would credit a person's command to the
    # panel as soon as the table got long enough.
    try:
        # Through the loader cache, like every other reader: this
        # parsed the whole of samples.csv on every request.
        from . import render as _render
        _samples = _render.rows("samples.csv", data=config.data_dir(_cfg))
        # SUMMARISED OVER THE WHOLE RECORD, PAGINATED AFTERWARDS.
        # Built from the sliced list, the sentence read "120 change(s)
        # in the record" when the record held 272 -- the limit reported
        # as the total, which is the truncation that says nothing about
        # itself.
        _audit = audit.load(_cfg, limit=10 ** 6)
        # THE FILTERS ARE APPLIED TO THE WHOLE OF IT, in one place, by
        # a pure function the suite can give a record to. Filtering in
        # the page would have searched whatever slice the page happened
        # to hold and reported a count for the rest.
        q = urllib.parse.parse_qs(urllib.parse.urlparse(h.path).query)
        # The switching derived from the samples is remembered
        # against the identities of the three files it comes from, so
        # a request with nothing new behind it does not walk a year of
        # samples again. The session half is this process's memory and
        # is merged fresh every time.
        from . import csvcache as _cc
        _dd = config.data_dir(_cfg)
        _key = (_cc.identity(os.path.join(_dd, "samples.csv")),
                _cc.identity(audit.path(_cfg)),
                _cc.identity(_cfg.get("_source") or ""))
        act = switchlog.activity(
            _samples, _audit, S.QUEUE.history(200), _cfg, events_key=_key,
            device=(q.get("device") or [""])[0],
            how=(q.get("how") or [""])[0],
            days=(q.get("days") or [""])[0] or None,
            page=(q.get("page") or ["1"])[0],
        )
    except Exception:
        act = {"rows": [], "matched": 0, "total": 0, "page": 1,
               "pages": 1, "per": switchlog.PER_PAGE, "note": "",
               "from": 0, "to": 0}
    return h._json(200, {"session": S.QUEUE.history(20),
                         "held": len(S.QUEUE.history(10 ** 9)),
                         "durable": durable[:50],
                         "durable_total": len(durable),
                         "activity": act})


# THE ROUTE TABLE. Matched against the request path exactly as sent, query
# string removed -- NOT the resolved path the page gate and the export use,
# which is how it has always been: `/api//health` is a 404 here, not health.
# A path added here is live; checks.gates.t_every_get_route_is_classified
# reads this table and refuses one that access.NEEDS has not priced.
ROUTES = {
    "/api/health": health,
    "/api/rows": rows,
    "/api/schedules": schedules,
    "/api/notify-pause": notify_pause,
    "/api/scenes": scenes,
    "/api/panel-schedules": panel_schedules,
    "/api/commands": commands,
    "/api/drain": drain,
}
