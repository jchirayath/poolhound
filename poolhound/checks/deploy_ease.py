"""Making a stranger's install usable: roles from the shell, a setup card,
and the Pi saying what its AqualinkD cannot do.

Each case is one of the "now what?" moments found reading DEPLOY.md as a
newcomer: a role that could only be set by editing a file inside a Docker
volume, a dashboard that computed no dose and did not say why, and a panel
feature that silently did nothing on a stock AqualinkD.
"""
import os
import tempfile

from ..selftest import check


def t_a_role_from_the_shell_never_locks_the_owner_out():
    from .. import grant as G
    print("\n  grant — roles from the server's shell")
    up, notes = G.plan({}, "kirti", "operate", ensure_admin="owner", configured=False)
    check("the first grant lists the owner as admin in the same write",
          (up.get("admins"), up.get("operators")), (["owner"], ["kirti"]))
    check("and says why", bool(notes) and "owner" in notes[0], True)
    try:
        G.plan({}, "kirti", "operate", configured=False)
        refused = False
    except ValueError:
        refused = True
    check("without an admin to keep, turning the policy on is refused", refused, True)
    a = {"admins": ["owner"], "operators": ["Kirti"]}
    up, _ = G.plan(a, "kirti", "admin", configured=True)
    check("a name moves between lists, matched without case",
          (up.get("admins"), up.get("operators")), (["owner", "kirti"], []))
    try:
        G.plan({"admins": ["owner"]}, "OWNER", "view", configured=True)
        refused = False
    except ValueError:
        refused = True
    check("demoting the last admin is refused", refused, True)
    try:
        G.plan({}, 'x"\nevil = 1', "admin", configured=False)
        refused = False
    except ValueError:
        refused = True
    check("a name that could break out of the list is refused", refused, True)


def t_grant_writes_the_config_and_nothing_else():
    from .. import config, grant as G, server
    d = tempfile.mkdtemp()
    path = os.path.join(d, "config.toml")
    with open(path, "w") as f:
        f.write('[pool]\nvolume_gallons = 20000\n\n[access]\ndefault = "view"\n'
                '\n[access.roles]\n"abc" = "admin"\n')
    saved = {k: os.environ.get(k) for k in ("POOLHOUND_CONFIG", "POOLHOUND_DATA")}
    os.environ["POOLHOUND_CONFIG"] = path
    os.environ.pop("POOLHOUND_DATA", None)
    import contextlib, io
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            rc = G.main(["owner", "admin"])
            rc2 = G.main(["kirti", "operate"])
        cfg = server.tomllib.load(open(path, "rb"))
        check("both grants succeed", (rc, rc2), (0, 0))
        check("the lists are written into [access]",
              (cfg["access"]["admins"], cfg["access"]["operators"]),
              (["owner"], ["kirti"]))
        check("and the role map beside them is untouched",
              cfg["access"]["roles"], {"abc": "admin"})
        check("as is the rest of the file", cfg["pool"]["volume_gallons"], 20000)
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        config.load.cache_clear() if hasattr(config.load, "cache_clear") else None


def t_a_fresh_install_says_what_is_missing():
    from .. import render
    print("\n  setup card — a fresh install says what it still needs")
    fresh = render.setup_missing(None, False, False, False)
    check("a fresh install lists volume, readings, location and the controller",
          [w for w, _, _ in fresh],
          ["Pool volume", "Readings", "Where the pool is", "Pool controller (optional)"])
    check("the card names why the volume matters",
          "dose" in render.setup_card(fresh), True)
    check("a set-up pool shows no card at all",
          render.setup_card(render.setup_missing(20000, True, True, True)), "")
    check("a server with no Pi still asks for nothing it needs",
          [w for w, _, _ in render.setup_missing(20000, True, True, False)],
          ["Pool controller (optional)"])
