"""Who may do what, once the proxy has said who they are.

WHAT THIS IS FOR

poolhound had authentication and no authorization. Every write route asked only
"is there an identity?" — so anyone the proxy admitted got the whole product,
including the heaters and the credential store. That is fine when the proxy
admits exactly the household. It stops being fine the moment it does not: a
shared oauth2-proxy in front of several apps, an Entra group that grows, a guest
added for one afternoon. The proxy decides who gets in; nothing decided what
they could do once inside.

THE DEFAULT IS TODAY'S BEHAVIOUR, DELIBERATELY

An install that says nothing about access keeps working exactly as it did:
everybody who gets past the proxy is an admin. Shipping a default-deny would
lock owners out of their own pool on upgrade, which is a worse failure than the
one being fixed and would be discovered at the worst moment.

But "no policy" is a state, not a silence — `configured()` reports it and
Settings says so on the page, the same way an unset pool volume is reported
rather than defaulted. Once a policy IS set, an unlisted person drops to the
lowest level rather than inheriting the old default, because at that point
somebody has thought about it and an omission is more likely to be an omission
than an invitation.

THREE LEVELS, AND WHY NOT MORE

  view     read the private tabs; change nothing
  operate  switch equipment, log doses, record readings, fix a bad reading
  admin    everything, plus settings, credentials and the export

The split that matters is between "can act on the pool" and "can change what the
product knows and how it reaches the outside". A guest may be trusted to turn
the spa on and not to edit the SMTP password or download the household's whole
history. Finer grain than that would be configuration nobody will get right.

THIS IS NOT THE BOUNDARY BY ITSELF

The page is one file for all authenticated users — it cannot be rendered per
person, because a render serves everybody. So the page ASKS its role from
/api/health and dims what the reader cannot use, and the server refuses anyway.
The refusal is the boundary; the dimming is courtesy. Same rule as the two
builds: client-side hiding is not a boundary.
"""

# THE TWO ANSWERS THAT ARE NOT A PERSON, named once.
#
# "local" is a loopback console — being on the machine is the authentication.
# "anonymous" is a request from off-box that carried no identity. Five call
# sites once spelled the first of these as a literal and compared against it
# directly; adding the second caused an outage and a 90-minute token leak,
# because a literal cannot be extended. server.signed_in() is the predicate;
# these are the values it is built from, and the writers that stamp a row with
# "who did this" need the same spelling.
CONSOLE = "local"
ANONYMOUS = "anonymous"

# THE TWO ANSWERS THAT ARE A MACHINE ACTING ON A PERSON'S EARLIER DECISION.
# schedule.py issues commands through the same path a button press takes, and
# the audit's `by` column has to say it was not a person pressing anything at
# that moment -- "alice@example.com started the spa heater at 19:00" is false
# when alice scheduled it at noon. The schedule's own record keeps who created
# it. Named here because this is where the other non-people are named, and a
# row's `by` is read against all of them.
SCHEDULER = "schedule"
AUTO_OFF = "auto-off"
MACHINES = (SCHEDULER, AUTO_OFF)

LEVELS = ("view", "operate", "admin")
_RANK = {name: i for i, name in enumerate(LEVELS)}

# What each write route costs. A route absent from here needs `admin`, so a new
# endpoint is locked down until somebody says otherwise rather than open until
# somebody remembers — the direction that fails safe.
NEEDS = {
    "/api/control":          "operate",
    "/api/chemical":         "operate",
    "/api/chemical/edit":    "operate",
    "/api/chemical/delete":  "operate",
    # What was bought and what is on the shelf: the same household record as
    # a dose, and the same person who logs one should be able to say they
    # bought the acid they poured.
    "/api/chemical/stock":        "operate",
    "/api/chemical/stock/edit":   "operate",
    "/api/chemical/stock/delete": "operate",
    "/api/reading":          "operate",
    "/api/lab-correction":   "operate",
    "/api/pool-shape":       "operate",
    "/api/refresh":          "operate",
    # "The filter was cleaned" restarts the baseline the Equipment health
    # section judges the pump against -- a change to what a figure is
    # computed from, like a lab correction, so it sits with that.
    "/api/maintenance":      "operate",
    # Asking the assistant spends somebody's money at a provider and sends this
    # pool's readings out of the house. `view` is the floor for reading the
    # private tabs; this does more than read, so it sits with the others that
    # act.
    "/api/ask":              "operate",
    # A schedule is a deferred press of the same buttons, so it costs what a
    # press costs. Cancelling one is the same level: anybody who could have
    # pressed the button may decide it should not be pressed after all.
    "/api/schedule":         "operate",
    "/api/schedule/delete":  "operate",
    # A scene is presses made together: saving one decides what a single tap
    # will do, so it costs what a press costs.
    "/api/scene":            "operate",
    "/api/scene/delete":     "operate",

    # Read routes that are not the whole history. The command log names who
    # started the spa heater, which anybody who can see the control tab can
    # already watch happen.
    "/api/commands":         "view",
    # A date-bounded slice of one CSV. Same data the export hands out whole, so
    # the same floor: anybody who may read the private tabs may page through
    # them.
    "/api/rows":             "view",
    # What is due, what ran and what was missed. Anybody who can see the
    # controls can see what is going to happen to them -- the threat model's
    # answer to "somebody with operate schedules the heater for 03:00" is that
    # everybody else can see it on the list.
    "/api/schedules":        "view",
    "/api/scenes":           "view",
    # The panel's own programs and AqualinkD's schedules, as the Pi read them.
    "/api/panel-schedules":  "view",
    # Whether the drain valve is open and how much has gone: what the Control
    # tab's drain card shows, to anybody who can see the card.
    "/api/drain":            "view",
    # LINKING A VOICE ASSISTANT (routes_voice). A person approves Alexa or
    # Google speaking for them; the link carries no level of its own, and
    # every spoken command asks role() again. OPERATE, not view: a speaker in
    # somebody's kitchen speaks for whoever is in the room, so only the people
    # trusted to switch the pool may put one there -- the household's owner
    # and its operators. A viewer who could link would add nothing they could
    # not read on Home, and one more microphone.
    # Its other routes are token-authenticated and are not a person's, so they
    # are not in this table, exactly as /api/agent/* is not -- and nor is
    # /oauth/authorize, which only hands the request on to this one.
    "/oauth/link":           "operate",

    "/api/settings":         "admin",
    "/api/credential":       "admin",
    "/api/credential/import": "admin",
    "/api/notify-test":      "admin",
    "/api/notify-pause":     "admin",
    "/api/export":           "admin",
}


# WHICH CONTROLS CALL WHICH ROUTE.
#
# The page dims what this reader cannot use. It did that from two CSS selector
# strings hand-written inside the page script, and a hand-written list of
# "every control that writes" is wrong the moment somebody adds one — exactly
# the mistake the public build's leak list already learned, and fixed by
# deriving itself from NEEDS. This is the same fix for the same shape of bug.
#
# Three routes were missing, and each was missing in the direction that reads
# as a broken product rather than as a permission:
#
#   /api/refresh         the Refresh control spends WaterGuru API calls. A
#                        `view` reader could press it and got an unexplained
#                        403 from a button that looked live.
#   /api/lab-correction   "this reading is wrong" is a change to what every
#                        chart and every target is computed from.
#   /api/pool-shape      the calculator's two Save buttons, which set the
#                        volume every dose in the product is figured against.
#
# Keyed by the route so the map and NEEDS are checked against each other:
# render.py raises if a gated route the page script fetches has no entry here.
# A route with genuinely no control gets an empty string, which is a decision
# rather than an omission.
ROLE_UI = {
    "/api/control":          "#tab-control button, #tab-control input, #tab-control select",
    "/api/chemical":         "#chem-form button, #chem-form input, #chem-form select",
    "/api/chemical/edit":    "#chem-form button, #chem-form input, #chem-form select",
    "/api/chemical/delete":  "[data-del]",
    "/api/chemical/stock":        "#stock-form button, #stock-form input, #stock-form select",
    "/api/chemical/stock/edit":   "#stock-form button, #stock-form input, #stock-form select",
    "/api/chemical/stock/delete": "[data-stock-del]",
    "/api/reading":          "#reading-form button, #reading-form input, #reading-form select",
    "/api/lab-correction":   "#set-corrections button, #set-corrections input, #set-corrections select",
    "/api/pool-shape":       "#shape-save, #design-save",
    "/api/refresh":          ".refresh-wrap button",
    "/api/maintenance":      "#maint-form button, #maint-form input, #maint-form select",
    "/api/ask":              "#ask-form button, #ask-form input, #ask-form textarea",
    "/api/schedule":         "#sched-form button, #sched-form input, #sched-form select",
    # The Cancel buttons are drawn by the page script from /api/schedules, so
    # there is nothing in the rendered markup for a selector to find -- and the
    # check that every selector here matches the page is right to refuse one
    # that cannot. The script dims each button it draws from the same RANK
    # the role check uses; the server refuses regardless.
    "/api/schedule/delete":  "",
    "/api/scene":            "",
    "/api/scene/delete":     "",
    "/api/settings":         "#settings-form button, #settings-form input, #settings-form select",
    "/api/notify-test":      "#notify-form button, #notify-form input, #notify-form select",
    "/api/notify-pause":     "#notify-pause button",
    "/api/credential":       ".cred button, .cred input, .cred select",
    "/api/credential/import": ".cred button, .cred input, .cred select",
    # Read routes. The page reads them to DRAW itself, so there is no control to
    # dim -- a `view` reader is meant to see the command log and page the tables.
    "/api/commands":         "",
    "/api/rows":             "",
    "/api/schedules":        "",
    "/api/scenes":           "",
    "/api/panel-schedules":  "",
    "/api/drain":            "",
    # A page of its own, reached from the Alexa or Google Home app; nothing on
    # either build calls it.
    "/oauth/link":           "",
    # The download links are anchors, and an anchor has no .disabled -- setting
    # it is a silent no-op, which is how a view-only reader kept a working
    # "download the whole history" link. They are hidden instead, by the page
    # script, and selected by class rather than by href: naming the route in the
    # shared page script puts its literal path into the PUBLIC build, which the
    # leak assertion refuses. Hence the empty string and this paragraph.
    "/api/export":           "",
}


def ui_selector(level, needs=None, ui=None):
    """The controls that call a route needing exactly `level`.

    Returned as one CSS selector list, deduplicated: two routes can share a
    form (#chem-form serves /api/chemical and its /edit sibling) and a selector
    repeated in a querySelectorAll list is harmless but reads as a mistake.
    """
    needs = NEEDS if needs is None else needs
    ui = ROLE_UI if ui is None else ui
    out = []
    for route in sorted(needs):
        if needs[route] != level:
            continue
        for sel in (ui.get(route) or "").split(","):
            sel = sel.strip()
            if sel and sel not in out:
                out.append(sel)
    return ", ".join(out)


def _cfg_section(cfg):
    return (cfg or {}).get("access") or {}


def configured(cfg=None):
    """Has anybody actually written an access policy?

    True when at least one person is named, OR when `default` is set.

    `default` USED TO BE IGNORED, WHICH INVERTED IT. A section holding nothing
    but `default = "view"` was read as "no policy at all", and no policy means
    everybody the proxy admits is an admin — so an owner who wrote exactly the
    key that says "contain everyone who is not named" got maximum privilege for
    everyone, and Settings told them "No access policy is set" without ever
    mentioning that the key they had written was being discarded.

    The lock-everybody-out risk that reasoning was defending against does not
    exist: role() returns admin for the `local` sentinel unconditionally, and
    whoever can write config.toml already has the host or the share. A person
    who can set this key can unset it.
    """
    a = _cfg_section(cfg)
    return (any(a.get(k) for k in ("admins", "operators", "viewers"))
            or bool(role_map(cfg))
            or bool(str(a.get("default") or "").strip()))


# ------------------------------------------------------------ provider roles
#
# TWO WAYS TO SAY WHO HOLDS WHAT, AND A PERSON GETS THE HIGHER.
#
# The address lists above are typed into config.toml. An identity provider can
# say the same thing as a GROUP carried in the sign-in token, and oauth2-proxy
# with `--set-xauthrequest` hands them over as X-Auth-Request-Groups. Under
# Entra ID and oauth2-proxy's default claim those are security groups by
# object id; with `--oidc-groups-claim=roles`, the app's App roles by value.
# Both are called "roles" here. `[access.roles]` maps each to a level:
#
#   [access.roles]
#   "<object id of Poolhound Admins>"    = "admin"
#   "<object id of Poolhound Operators>" = "operate"
#
# Both are supported by design and neither replaces the other: the list is how
# an install without a provider says anything at all, and how an owner keeps a
# way in that does not depend on a directory. A person named in the list AND
# holding a role gets whichever level is higher -- never the lower, because a
# role being withheld is not the same statement as the list demoting someone.
#
# The header is believed exactly as far as the identity headers are, and no
# further: server.roles() reads it only for a request whoami() has already
# accepted as proxied, and the vhost strips it from every client first.

# Bounds on what a header may carry. Generous for a household, and a ceiling
# on what a misbehaving proxy can make the server parse or remember.
MAX_ROLES = 32
MAX_ROLE_LEN = 64


def role_map(cfg=None):
    """{role value, lowercased: level} from `[access] roles`, invalid entries dropped.

    Lowercased because a role value typed into a config file should not have
    to match the directory's capitalisation, any more than an address does.
    A level that is not one of LEVELS is dropped rather than guessed at.
    """
    raw = _cfg_section(cfg).get("roles") or {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for k, v in raw.items():
        k, v = str(k).strip().lower(), str(v).strip().lower()
        if k and v in _RANK:
            out[k] = v
    return out


def parse_roles(values):
    """Header values -> a sorted tuple of role values, bounded.

    oauth2-proxy joins several groups with commas, and a proxy may equally
    send the header more than once; both shapes arrive here as a list of
    strings and come out the same.
    """
    out = set()
    for v in values or ():
        for part in str(v).split(","):
            part = part.strip()
            if part and len(part) <= MAX_ROLE_LEN:
                out.add(part)
            if len(out) >= MAX_ROLES:
                return tuple(sorted(out))
    return tuple(sorted(out))


def _role_level(roles, cfg):
    """The highest level any of `roles` maps to, or None."""
    m = role_map(cfg)
    best = None
    for r in roles or ():
        lvl = m.get(str(r).strip().lower())
        if lvl and (best is None or _RANK[lvl] > _RANK[best]):
            best = lvl
    return best


# WHAT THE PROVIDER LAST SAID, FOR THE DECISIONS MADE WITH NOBODY PRESENT.
#
# A role arrives on a request. A schedule fires with nobody signed in, and
# schedule.tick()/look() re-ask "may whoever made this still make it?" at
# every firing -- which, for a person whose only standing is a role, would
# answer "view" and withdraw every schedule they ever made. So the server
# records the roles each person last presented (server.py, on /api/health,
# which every open page polls) and role() falls back to that record when it
# is not handed a request's own.
#
# Only roles that map to a level are kept: a directory's group ids mean
# nothing here and would only grow the file. A change is written; an
# unchanged answer is not, so a poll does not rewrite the share every minute.
#
# THE HONEST LIMIT: the record is as fresh as the person's last visit. Remove
# someone's role in the directory and their schedules are withdrawn the next
# time they open the page -- not before, because nothing here can ask the
# directory on its own. To withdraw at once, take them out of the address list
# AND the role, then delete the schedules on the Control tab.
#
# AND SO IT EXPIRES. Without a lifetime, somebody removed from the directory
# who simply never came back kept a standing instruction to light the heater
# for ever -- a fail-open on exactly the person the removal was aimed at. A
# record older than `[access] roles_remembered_days` (default 30, several of
# oauth2-proxy's default seven-day sessions) is no record: their role-only
# schedules are withdrawn and alerted, as for somebody dropped from the list.
# Anybody who uses the page renews it on every visit. A restored backup
# carries its stamps, so restoring does not refresh anybody.
ROLES_SEEN = "access-roles.json"
ROLES_REMEMBERED_DAYS = 30


def remembered_days(cfg=None):
    """How long a recorded role stands without a visit, in days (1..365)."""
    try:
        n = int(_cfg_section(cfg).get("roles_remembered_days") or ROLES_REMEMBERED_DAYS)
    except (TypeError, ValueError):
        n = ROLES_REMEMBERED_DAYS
    return min(max(n, 1), 365)


def _seen_path(cfg):
    import os
    from . import config
    return os.path.join(config.data_dir(cfg), ROLES_SEEN)


def remembered(who, cfg=None, now=None):
    """The roles `who` last presented, or () -- never raises.

    () as well when the record is older than remembered_days(), unstamped, or
    stamped in the future (wall clock read across restarts: a future stamp is
    dropped rather than believed, as the assistant's budget does).
    """
    if not role_map(cfg):
        return ()
    import datetime as dt, json
    try:
        with open(_seen_path(cfg)) as f:
            rec = (json.load(f) or {}).get(str(who or "").strip().lower()) or {}
        at = dt.datetime.fromisoformat(str(rec.get("at")))
        if at.tzinfo is None:
            return ()
        age = (now or dt.datetime.now(dt.timezone.utc)) - at
        if age < dt.timedelta(0) or age > dt.timedelta(days=remembered_days(cfg)):
            return ()
        return parse_roles(rec.get("roles") or ())
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return ()


def remember(who, roles, cfg=None, now=None):
    """Record the mapped roles a signed-in person presented. True if written.

    Called only for a person (never the console, anonymous or a machine), and
    only when a role map is configured: an install without one has nothing to
    remember, and writing a file it never reads would be noise on the share.
    Failure to write is swallowed -- a page load must not fail because the
    record could not be kept -- and costs nothing worse than a stale record.
    """
    who = str(who or "").strip()
    m = role_map(cfg)
    if not m or not who or who in (CONSOLE, ANONYMOUS) or who in MACHINES:
        return False
    keep = sorted({r for r in (roles or ()) if str(r).strip().lower() in m})
    import datetime as dt, json, os
    from . import config, locking
    try:
        data = config.data_dir(cfg)
        path = _seen_path(cfg)
        with locking.exclusive(data, "access-roles"):
            try:
                with open(path) as f:
                    rec = json.load(f) or {}
                if not isinstance(rec, dict):
                    rec = {}
            except (OSError, ValueError):
                rec = {}
            key = who.lower()
            old = rec.get(key)
            now = now or dt.datetime.now(dt.timezone.utc)
            if isinstance(old, dict) and sorted(old.get("roles") or []) == keep:
                # Unchanged: renewed at most daily, so the lifetime counts from
                # the last visit without a poll rewriting the share each minute.
                try:
                    if dt.timedelta(0) <= now - dt.datetime.fromisoformat(
                            str(old.get("at"))) < dt.timedelta(days=1):
                        return False
                except (TypeError, ValueError):
                    pass
            elif not keep and key not in rec:
                return False
            rec[key] = {"roles": keep, "at": now.isoformat(timespec="seconds")}
            locking.replace_atomically(path, lambda f: json.dump(rec, f, indent=1,
                                                                 sort_keys=True))
        return True
    except Exception:
        return False


def _listed(a, key, who):
    """Case-insensitive membership. Identity providers are inconsistent about
    the case of an address and nobody typing a policy should have to guess."""
    vals = a.get(key) or []
    if isinstance(vals, str):
        vals = [vals]
    return who.lower() in {str(v).strip().lower() for v in vals if str(v).strip()}


def role(who, cfg=None, roles=None):
    """The level this identity holds.

    `roles` is what the identity provider said on THIS request (server.roles());
    None means "not asked on a request" -- a schedule firing -- and falls back
    to what this person last presented (remembered()). An empty tuple means the
    request carried none, and is believed: it is how a withdrawn role takes
    effect for the person who is actually here.

    `local` is always admin: that is the loopback case with no proxy in front,
    where being on the machine IS the authentication — the same reasoning
    whoami() already documents. A policy cannot demote it, because the person
    holding the shell can edit the policy anyway, and pretending otherwise would
    be security theatre in the one place the product is honest about not having
    a boundary.
    """
    who = (who or "").strip()
    # ONLY the literal loopback sentinel is admin by default. This used to read
    # `if not who or who == "local"`, so an identity that was PRESENT but empty
    # was promoted to administrator: a header value of a single 0x0B byte
    # survives the HTTP parser, strips to "", is not "local" so it passes the
    # signed-in gate, and then landed here and got everything. The audit then
    # recorded it as `local` — the trail positively asserting the change was made
    # at the console by the owner.
    #
    # An identity that is present and empty is a MALFORMED identity, not an
    # absent one, and it gets the lowest level a policy allows.
    if who == "local":
        return "admin"
    # A request from off-box carrying no identity. Never admin: whoami() used to
    # call this "local" too, which handed the console's privileges to anybody a
    # proxy forwarded without an identity header.
    if who == "anonymous":
        return "view"
    # A machine name arriving as an IDENTITY is somebody spelling one, not the
    # scheduler -- which never comes in through the front door. Never more
    # than view, whatever a policy's default says.
    if who in MACHINES:
        return "view"
    if not who:
        a = _cfg_section(cfg)
        if not configured(cfg):
            return "admin"          # no policy at all: unchanged behaviour
        return "view"
    a = _cfg_section(cfg)
    if not configured(cfg):
        return "admin"                      # no policy: as it always behaved
    if _listed(a, "admins", who):    listed = "admin"
    elif _listed(a, "operators", who): listed = "operate"
    elif _listed(a, "viewers", who):   listed = "view"
    else:
        fallback = str(a.get("default") or "view").strip().lower()
        listed = fallback if fallback in _RANK else "view"
    granted = _role_level(remembered(who, cfg) if roles is None else roles, cfg)
    if granted and _RANK[granted] > _RANK[listed]:
        return granted
    return listed


def standing(who, cfg=None):
    """role(), for a person who is NOT HERE -- or None if nothing names them.

    A voice link speaks for somebody long after they approved it, from a
    company's server rather than a signed-in page. role() gives an unlisted
    person the policy's `default`, which is right for somebody standing in
    front of the page (the proxy just admitted them) and wrong for a link:
    somebody deleted from the directory but never from a long-lived link
    would keep that default for as long as the link lasts. So under a policy,
    a link stands only for a person the policy NAMES or who holds a mapped
    role they presented within remembered_days(). With no policy at all the
    product's rule is unchanged: everyone the proxy admits is an admin.
    """
    who = (who or "").strip()
    if not who or who in (CONSOLE, ANONYMOUS) or who in MACHINES:
        return None
    if not configured(cfg):
        return role(who, cfg)
    a = _cfg_section(cfg)
    named = any(_listed(a, k, who) for k in ("admins", "operators", "viewers"))
    if not named and not _role_level(remembered(who, cfg), cfg):
        return None
    return role(who, cfg)


def allows(have, need):
    return _RANK.get(have, -1) >= _RANK.get(need, len(LEVELS))


def may(who, route, cfg=None, roles=None):
    """(allowed, needed_level, held_level) for one write route."""
    need = NEEDS.get(route, "admin")
    have = role(who, cfg, roles)
    return allows(have, need), need, have


# WHAT ONE ACTION ON /api/control COSTS, where it is more than the route's
# `operate`. Opening the pool's drain empties water that has to be bought
# back and re-balanced, and the household decided on 2026-12-22 that only an
# admin may do it. Checked by routes_write.control() after the route's own
# check, so an action missing from here costs what the route costs.
ACTION_NEEDS = {"drain": "admin"}


def may_action(who, action, cfg=None, roles=None):
    """(allowed, needed_level, held_level) for one /api/control action."""
    need = ACTION_NEEDS.get(action, NEEDS["/api/control"])
    have = role(who, cfg, roles)
    return allows(have, need), need, have
