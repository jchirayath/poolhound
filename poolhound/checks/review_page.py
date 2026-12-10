"""The page review: what the two builds carry, and what the page script does.

Each case is a finding from a review of the rendered pages, written down so it
cannot come back. The behaviour in the browser -- the token refreshed after a
restart, a failed poll kept, the pending clocks, the tab dots, the roving
tab stop, the disclosure, the blob URLs -- is DRIVEN by bin/drive, which is the
proof; the source cases here are the net that fails a commit before anybody
has to open a browser to notice.

The two-build cases render a FIXTURE pool into a throwaway directory, with
figures chosen to be findable: a calcium of 437, a salt of 3,367, a lab date of
2026-10-17 and a volume of 23,456 gallons. The authenticated build is asserted
to carry them -- otherwise "the public build does not" would pass on a fixture
that never reached the page at all.
"""
import json
import os
import re
import shutil
import tempfile

from ..selftest import check

# ---------------------------------------------------------------- the fixture
CH_VALUE, SALT_VALUE, LAB_DAY, GALLONS = "437", "3367", "2026-10-17", 23456
SHAPE_EXTRA = "owner-only-key-0f3a"
_PAGES = {}


def _fixture(root):
    """Data, config and a saved shape for one household that does not exist."""
    import csv
    from .. import leslies
    data = os.path.join(root, "data")
    os.makedirs(data)
    with open(os.path.join(data, "leslies.csv"), "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=leslies.COLS)
        w.writeheader()
        w.writerow({"measured": LAB_DAY, "fetched": LAB_DAY + "T12:00:00-0700",
                    "free_cl": "2.4", "ph": "7.62", "ta": "83", "ch": CH_VALUE,
                    "cya": "52", "salt": SALT_VALUE, "sanitizer": "salt"})
    # A saved outline whose text would end the <script> it is embedded in, and
    # a key nobody but the owner should be shown.
    with open(os.path.join(data, "pool_shape.json"), "w") as f:
        json.dump({"points": [[0, 0], [400, 0], [400, 200], [0, 200]],
                   "ft_per_px": 0.1, "saved": "2026-10-01T10:00:00-0700",
                   "note": "</script><b>not markup</b>", "secret": SHAPE_EXTRA}, f)
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    with open(os.path.join(here, "config", "config.example.toml"), encoding="utf-8") as f:
        cfg = f.read()
    cfg = cfg.replace("[pool]\n", f"[pool]\nvolume_gallons = {GALLONS}\n", 1)
    with open(os.path.join(root, "config.toml"), "w", encoding="utf-8") as f:
        f.write(cfg)
    return data


def _render_both():
    """{name: page} for both builds of the fixture, or {name: exception}."""
    if _PAGES:
        return _PAGES
    from .. import render
    keys = ("POOLHOUND_SITE", "POOLHOUND_DATA", "POOLHOUND_CONFIG")
    prev = {k: os.environ.get(k) for k in keys}
    root = tempfile.mkdtemp(prefix="poolhound-review-")
    try:
        data = _fixture(root)
        site = os.path.join(root, "site")
        os.makedirs(site)
        os.environ.update(POOLHOUND_SITE=site, POOLHOUND_DATA=data,
                          POOLHOUND_CONFIG=os.path.join(root, "config.toml"))
        for name in ("admin.html", "index.html"):
            try:
                render.build(public=(name == "index.html"))
                with open(os.path.join(site, name), encoding="utf-8") as f:
                    _PAGES[name] = f.read()
            except Exception as e:                      # noqa: BLE001
                _PAGES[name] = e
    finally:
        for k, v in prev.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        render.reload()
        from .. import chemistry, panels
        chemistry.reload()
        panels.reload()
        shutil.rmtree(root, ignore_errors=True)
    return _PAGES


def _fresh():
    """Forget the cached pages, so a breaker's damage is what gets rendered."""
    _PAGES.clear()


# --------------------------------------------------------------------- cases
def t_each_build_has_exactly_one_inline_script_and_the_policy_hashes_no_more():
    """The CSP allowed every inline script in the served file.

    headers.csp_for_text() hashed every executable <script> it found, so a
    second one -- injected, or grown by the template -- was allowed by being
    there. The served side now hashes none when it finds more than one, and
    check_page() refuses to write a build that does not carry exactly one.
    """
    from .. import headers, render
    print("\n  the page review — one inline script, one hash")
    one = "<html><script>var a = 1;</script></html>"
    two = one.replace("</html>", "<script>var b = 2;</script></html>")
    check("one inline script is hashed into the policy",
          "'sha256-" in headers.csp_for_text(one).split("script-src ")[1].split(";")[0],
          True)
    pol = headers.csp_for_text(two)
    check("two inline scripts get no script hash at all",
          ("'sha256-" in pol.split("script-src ")[1].split(";")[0],
           "script-src 'none'" in pol), (False, True))
    refused = []
    for why, page in (("two scripts", two), ("no script", "<html></html>")):
        try:
            render.check_page(page, whole_page=True)
        except ValueError:
            refused.append(why)
    check("a build with two, or none, is refused by check_page",
          refused, ["two scripts", "no script"])
    pages = _render_both()
    for name, page in pages.items():
        if isinstance(page, Exception):
            check(f"{name} renders", f"{type(page).__name__}: {page}", "rendered")
            continue
        n = len(headers.digests(page)[0])
        check(f"{name} carries exactly one executable inline script", n, 1)


def t_the_saved_shape_cannot_end_its_script_and_is_not_on_the_public_page():
    """A saved outline holding `</script>` stopped both builds rendering.

    It was embedded with json.dumps and no `</` escape, and the same block --
    with every key the save had kept -- was filled into the public build too.
    """
    from .. import markup, panels, pool_shape
    print("\n  the page review — the saved pool shape")
    real = pool_shape.load
    shape = {"points": [[0, 0], [1, 0], [1, 1]], "note": "</script>x",
             "secret": SHAPE_EXTRA}
    pool_shape.load = lambda cfg=None: dict(shape)
    try:
        auth = panels.saved_shape_json()
        pub = panels.saved_shape_json(public=True)
    finally:
        pool_shape.load = real
    check("the authenticated block cannot close its <script>", "</" in auth, False)
    check("and still parses to the same outline", json.loads(auth), shape)
    check("the public build gets null, not the owner's outline", pub, "null")
    check("script_json escapes every </", markup.script_json({"a": "</b></c>"}),
          '{"a": "<\\/b><\\/c>"}')
    pages = _render_both()
    for name in ("admin.html", "index.html"):
        check(f"{name} renders with that outline saved",
              not isinstance(pages[name], Exception), True)
    if not isinstance(pages.get("index.html"), Exception):
        check("and the public page does not carry the owner's key",
              SHAPE_EXTRA in pages["index.html"], False)
    if not isinstance(pages.get("admin.html"), Exception):
        check("while the authenticated page does (so the fixture reached it)",
              SHAPE_EXTRA in pages["admin.html"], True)


def t_the_public_build_carries_no_reading_date_or_volume_of_this_pool():
    """The public Pool chemistry tab published this household's lab values.

    "Leslie's 2026-11-07", "this pool's measured 300", an alkalinity of 76 and
    18,400 gallons in the catalogue -- on the page served to anybody. The
    reference material stays public; it is computed for the reference pool.
    """
    print("\n  the page review — this household's numbers stay private")
    pages = _render_both()
    pub, auth = pages.get("index.html"), pages.get("admin.html")
    if isinstance(pub, Exception) or isinstance(auth, Exception):
        check("both builds render", repr(pub if isinstance(pub, Exception) else auth),
              "rendered")
        return
    marks = {"the lab's calcium": rf"\b{CH_VALUE}\b",
             "the lab's salt": rf"\b3,?367\b",
             "the lab date": rf"{LAB_DAY}|\b17 Oct\b",
             "the volume": rf"\b23,?456\b"}
    check("the authenticated page carries every fixture figure (else this "
          "proves nothing)",
          sorted(k for k, p in marks.items() if not re.search(p, auth)), [])
    check("the public page carries none of them",
          sorted(k for k, p in marks.items() if re.search(p, pub)), [])
    cat = re.search(r'<script id="catalogue" type="application/json">(.*?)</script>',
                    pub, re.S)
    got = json.loads(cat.group(1)) if cat else {}
    from ..chemistry import REFERENCE_GALLONS, REFERENCE_POOL
    check("the public catalogue is the reference pool's",
          (got.get("gallons"), got.get("alkalinity"), got.get("gallons_known")),
          (REFERENCE_GALLONS, REFERENCE_POOL["ta"], False))


def t_the_public_build_does_not_compute_the_private_panels():
    """Half the public render was spent on panels the excision then threw away.

    Collection, Ask and the Collection badge were computed in full for the
    public build. A public render must not call them at all.
    """
    from .. import assistant, collection, panels, render
    print("\n  the page review — the public build skips the private panels")
    called = []
    held = {}

    def spy(mod, name):
        real = getattr(mod, name)
        held[(mod, name)] = real

        def f(*a, **k):
            called.append(name)
            return real(*a, **k)
        setattr(mod, name, f)
    for mod, name in ((collection, "panel"), (assistant, "panel"),
                      (render, "_collection_badge"), (panels, "control_panel"),
                      (panels, "settings_panel"), (panels, "chemicals_panel")):
        spy(mod, name)
    _fresh()
    try:
        keys = ("POOLHOUND_SITE", "POOLHOUND_DATA", "POOLHOUND_CONFIG")
        prev = {k: os.environ.get(k) for k in keys}
        root = tempfile.mkdtemp(prefix="poolhound-review-")
        try:
            data = _fixture(root)
            site = os.path.join(root, "site")
            os.makedirs(site)
            os.environ.update(POOLHOUND_SITE=site, POOLHOUND_DATA=data,
                              POOLHOUND_CONFIG=os.path.join(root, "config.toml"))
            render.build(public=True)
        finally:
            for k, v in prev.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            render.reload()
            shutil.rmtree(root, ignore_errors=True)
    finally:
        for (mod, name), real in held.items():
            setattr(mod, name, real)
    check("no private panel is computed for the public build", sorted(called), [])


def t_the_sign_out_notice_is_built_as_text():
    """The sign-out notice put [site] host into innerHTML and an href.

    And for a host under a two-part public suffix it named the suffix itself.
    The hosts below are joined at run time: written out, the British ones
    would be real hostnames in a tracked file, which this repository refuses.
    """
    from .. import render
    print("\n  the page review — the sign-out notice")
    block = render.TEMPLATE[render.TEMPLATE.index("the signed-out notice"):]
    block = block[:block.index("})();")]
    check("the notice is built with DOM calls, not innerHTML",
          ("innerHTML" in block, "createTextNode" in block), (False, True))
    check("and the host is URL-encoded where the link is assembled",
          "encodeURIComponent('https://' + HOST" in block, True)
    j = ".".join
    cases = {j(["pool", "example", "com"]): j(["example", "com"]),
             j(["pool", "example", "co", "uk"]): j(["example", "co", "uk"]),
             j(["pool", "co", "uk"]): j(["pool", "co", "uk"]),
             j(["example", "com"]): j(["example", "com"]),
             "192.0.2.10": "192.0.2.10",
             "": ""}
    check("the domain named is never a public suffix",
          {h: render._signout_domain(h) for h in cases}, cases)


def t_one_escaping_helper_and_no_dead_copy_of_newest():
    """Four esc() helpers disagreed about None; panels._last was a wrong newest()."""
    from .. import chemistry, markup, panels, scenes_ui, schedule_ui, seams
    print("\n  the page review — one escaping helper")
    check("every page module escapes with markup.esc",
          [m.__name__ for m in (panels, chemistry, scenes_ui, schedule_ui)
           if getattr(m, "esc", None) is not markup.esc], [])
    check("None is absent, a number is its digits, a quote is escaped",
          (markup.esc(None), markup.esc(3), markup.esc('"<')), ("", "3", "&quot;&lt;"))
    seam = [s for s in seams.SEAMS if s[1] == "markup.py"
            and re.search(s[2], "def esc(v):\n")]
    check("seams.py refuses a fifth definition", len(seam), 1)
    check("panels._last is gone", hasattr(panels, "_last"), False)


# What a source edit puts back. Each is (what it was, where, a pattern that
# finds the old spelling, whether it must be ABSENT).
_SCRIPT_RULES = [
    ("the page asks /api/health in one place", "render",
     r"fetch\('/api/health'", 1),
    ("a stale-token write is retried with a fresh token", "render",
     r"/bad token/\.test", 1),
    ("checkAgent no longer settles false on any error", "render",
     r"\.catch\(function \(\) \{ settle\(false\); \}\)", 0),
    ("each pending device keeps its own start time", "render",
     r"function loop\(t0\)", 0),
    ("chosen photographs' object URLs are revoked", "render",
     r"URL\.revokeObjectURL\(", 1),
    ("the tab dots follow the panels", "render",
     r"new MutationObserver\(soon\)", 1),
    ("only the selected tab is a tab stop", "render",
     r"b\.tabIndex = on \? 0 : -1", 1),
    ("the identity control is not a menu", "render",
     r'role="menu"|role="menuitem"', 0),
    ("a header cell is not also a button", "render",
     r'role="columnheader button"', 0),
    ("the schedule countdown rests while hidden", "schedule_ui",
     r"setInterval\(function \(\) \{\n    if \(document\.hidden\) return;", 1),
    ("'every minute' is measured from the last load", "programs_ui",
     r"Date\.now\(\) % 60000", 0),
    ("no role redraw re-armed by every draw", "programs_ui",
     r"roleTries", 0),
    ("nor in scenes", "scenes_ui", r"roleTries", 0),
]


def _script_of(name):
    from .. import programs_ui, render, scenes_ui, schedule_ui
    return {"render": render.TEMPLATE, "schedule_ui": schedule_ui.SCRIPT,
            "programs_ui": programs_ui.script(), "scenes_ui": scenes_ui.SCRIPT}[name]


def t_the_page_script_keeps_the_review_fixes():
    """The source half of what bin/drive proves in a browser."""
    print("\n  the page review — the page script")
    wrong = []
    for what, mod, pat, want in _SCRIPT_RULES:
        n = len(re.findall(pat, _script_of(mod)))
        if (want and n != want) or (not want and n):
            wrong.append(f"{what} ({mod}: {n} match(es) of {pat!r})")
    check("every page-script fix is still in place", wrong, [])


# ------------------------------------------------------------------ breakers
def _live(rel, mod, needle, replacement):
    from .structure import _break_live_code

    def brk():
        _fresh()
        undo = _break_live_code(rel, mod, needle, replacement)
        if undo is None:
            return None

        def both():
            undo()
            _fresh()
        return both
    return brk


def _patch(obj, name, value):
    def brk():
        real = getattr(obj, name, None)
        had = hasattr(obj, name)
        setattr(obj, name, value)

        def undo():
            if had:
                setattr(obj, name, real)
            else:
                delattr(obj, name)
        return undo
    return brk


def _template(old, new):
    """Edit render.TEMPLATE in memory -- what the page-script cases read."""
    def brk():
        from .. import render
        real = render.TEMPLATE
        if old not in real:
            return None
        render.TEMPLATE = real.replace(old, new, 1)
        return lambda: setattr(render, "TEMPLATE", real)
    return brk


def _drop_seam(name):
    def brk():
        from .structure import _break_the_seam_gate_for
        return _break_the_seam_gate_for(name)
    return brk


def t_the_public_pages_describe_this_install_not_the_authors():
    """The privacy page and the Guide say where THIS install keeps its data.

    Both were written about the reference install and said so of every one:
    a server set up with deploy/install.sh served a privacy page reading "hosted
    on Microsoft Azure" and a Guide that drew Entra sign-in and Key Vault.
    POOLHOUND_KEYVAULT is set exactly where Key Vault is in use.
    """
    print("\n  page — the public pages describe this install, not the author's")
    from .. import policies, help as helpdoc
    prev = os.environ.pop("POOLHOUND_KEYVAULT", None)
    try:
        own_priv, own_guide = policies.panel(public=True), helpdoc.help_panel(public=True)
        os.environ["POOLHOUND_KEYVAULT"] = "poolhound-selftest-vault"
        az_priv, az_guide = policies.panel(public=True), helpdoc.help_panel(public=True)
    finally:
        os.environ.pop("POOLHOUND_KEYVAULT", None)
        if prev is not None:
            os.environ["POOLHOUND_KEYVAULT"] = prev
    check("a self-hosted install's privacy page names its own server, not Azure",
          ("hosted on Microsoft Azure" in own_priv, "own server" in own_priv), (False, True))
    check("and the Azure one says Azure",
          ("hosted on Microsoft Azure" in az_priv, "own server" in az_priv), (True, False))
    check("the Guide's summary drawing follows the deployment",
          ("Entra ID — sign-in for the private half" in own_guide,
           "a password — sign-in for the private half" in own_guide,
           "Entra ID — sign-in for the private half" in az_guide),
          (False, True, True))
    from .. import config
    check("the backups the privacy page states are the ones bin/backup keeps",
          all(f"{n} " in own_priv for n in (config.BACKUP_KEEP_DAYS,
                                           config.BACKUP_KEEP_WEEKS,
                                           config.BACKUP_KEEP_MONTHS)), True)


def _always_on_azure():
    from .. import vault
    real = vault.keyvault_name
    vault.keyvault_name = lambda: "poolhound-selftest-vault"
    return lambda: setattr(vault, "keyvault_name", real)


def t_the_masthead_verdict_names_the_pod_and_expires():
    """The pill is WaterGuru's verdict. It said "all good" with no source, and
    went on saying it in green for a pod that had stopped reporting."""
    from .. import render
    print("\n  the masthead — the verdict names the pod, and goes grey when old")
    now = render.dt.datetime(2026, 7, 10, 12, 0)
    fresh = {"status": "GREEN", "measured": "2026-07-10T08:00:00"}
    old = {"status": "GREEN", "measured": "2026-07-03T08:00:00"}
    cls, word, title = render.verdict_pill(fresh, now=now)
    check("a fresh verdict keeps its colour and names the pod",
          (cls, word), ("green", "pod: all good"))
    check("and its title says whose verdict it is", "WaterGuru" in title, True)
    cls, word, _t = render.verdict_pill(old, now=now)
    check("a week-old verdict is grey, not green", cls, "unknown")
    check("and gives the reading's age instead of 'all good'",
          (word.startswith("pod reading "), "good" in word), (True, False))
    check("'OK' is worded like GREEN",
          render.verdict_pill({"status": "ok", "measured": fresh["measured"]}, now=now)[:2],
          ("ok", "pod: all good"))
    check("no reading at all says so",
          render.verdict_pill({}, now=now)[:2], ("unknown", "no reading"))


def t_each_thing_to_do_next_links_to_where_it_is_done():
    """Home's list said what to do and left the reader to find where."""
    from .. import render, anomaly
    print("\n  Home — each item in What to do next links to where it is done")
    link = lambda a: re.findall(r'data-tab-link="([a-z]+)"', render.action_link(a))
    check("a dose goes to Chemicals, where it is logged",
          link({"dose": "12 fl oz of acid"}), ["chemicals"])
    check("an item that names its tab goes there",
          link({"dose": "", "go": ("volume", "Work it out")}), ["volume"])
    check("an item with nowhere to go has no link", link({"dose": ""}), [])
    check("a tab that does not exist is not linked",
          link({"dose": "", "go": ("nowhere", "x")}), [])
    occ = lambda rule: {"open": True, "severity": "serious", "rule": rule,
                        "title": "t", "detail": "d",
                        "as_of": render.dt.datetime(2026, 7, 10, 8, 0)}
    acts = anomaly.actions([occ("long_on"), occ("sensor_stuck")])
    check("a circuit left on links to Control; a stuck sensor does not",
          [link(a) for a in acts], [["control"], []])


def t_a_lab_with_no_login_is_not_set_up_not_broken():
    """A fresh install opened Collection on five alarms, two of them for lab
    accounts it does not have."""
    from .. import collection, render
    print("\n  Collection — a lab with no login saved is 'not set up', not an alarm")
    real = render._source_configured
    try:
        render._source_configured = lambda key: False
        cards = {c["tool"]: c for c in collection.summary([])}
        render._source_configured = lambda key: None
        unknown = {c["tool"]: c for c in collection.summary([])}
    finally:
        render._source_configured = real
    check("WaterGuru and Leslie's, with no login, are not set up",
          (cards["wg-collect"]["state"], cards["leslies"]["state"]), ("off", "off"))
    check("and so not among the sources that need attention",
          [t for t in ("wg-collect", "leslies")
           if cards[t]["state"] in collection.NEEDS_ATTENTION], [])
    check("a job that needs no login and has never run still says so",
          cards["watch"]["state"], "never")
    check("and a store that cannot be read is not taken for 'no login'",
          unknown["wg-collect"]["state"], "never")


def t_a_fresh_install_does_not_name_its_circuits_after_this_one():
    """Aux 1-3 shipped as "Pool light", "Sheer descent" and "Spa light", so
    every install's Control tab described the author's wiring."""
    from .. import commands as C
    print("\n  Control — Aux 1-3 are named by the owner, not by the code")
    fresh = C.catalogue({})["switches"]
    named = C.catalogue({"circuits": {"Aux_1": "Pool light", "Aux_2": "Sheer descent",
                                      "Aux_3": "Spa light"}})["switches"]
    aux = ("Aux_1", "Aux_2", "Aux_3")
    check("an install with no [circuits] calls them Aux 1, 2 and 3",
          [fresh[d]["label"] for d in aux], ["Aux 1", "Aux 2", "Aux 3"])
    check("and each card says how to name it",
          [("[circuits]" in (fresh[d]["why"] or ""), fresh[d]["named"]) for d in aux],
          [(True, False)] * 3)
    check("the note does not say 'either' with nothing before it",
          fresh["Aux_1"]["why"].startswith("The panel does not say what it switches,"), True)
    check("named in [circuits], they carry the owner's names and no note",
          [(named[d]["label"], named[d]["why"], named[d]["named"]) for d in aux],
          [("Pool light", None, True), ("Sheer descent", None, True), ("Spa light", None, True)])


def _register():
    from .structure import PROVES, _break_live_code
    from .. import scenes_ui
    PROVES.extend([
        (t_a_fresh_install_does_not_name_its_circuits_after_this_one,
         lambda: _break_live_code("poolhound/commands.py", "poolhound.commands",
                                  '{"label": "Aux 1",', '{"label": "Pool light",'),
         "every install's Aux 1 called the author's pool light"),
        (t_a_lab_with_no_login_is_not_set_up_not_broken,
         lambda: _break_live_code("poolhound/collection.py", "poolhound.collection",
                                  "        if state == \"never\":\n            off = _login_off",
                                  "        if False:\n            off = _login_off"),
         "a fresh install told its lab accounts need attention"),
        (t_each_thing_to_do_next_links_to_where_it_is_done,
         lambda: _break_live_code("poolhound/actions.py", "poolhound.actions",
                                  "    if not go or go[0] not in TAB_ORDER:\n",
                                  "    if True:\n"),
         "a What to do next item with nothing to press"),
        (t_the_masthead_verdict_names_the_pod_and_expires,
         lambda: _break_live_code(
             "poolhound/render.py", "poolhound.render",
             "(now or dt.datetime.now()) - measured > STALE_AFTER[\"waterguru\"]",
             "False"),
         "a week-old pod verdict still saying 'all good' in green"),
        (t_the_public_pages_describe_this_install_not_the_authors, _always_on_azure,
         "every install's public pages describing the author's Azure setup"),
        (t_each_build_has_exactly_one_inline_script_and_the_policy_hashes_no_more,
         _live("poolhound/headers.py", "poolhound.headers",
               "policy(scripts if len(scripts) <= 1 else (), styles)",
               "policy(scripts, styles)"),
         "a policy that hashes a second inline script"),
        (t_each_build_has_exactly_one_inline_script_and_the_policy_hashes_no_more,
         _live("poolhound/pagecheck.py", "poolhound.pagecheck",
               "if len(scripts) > 1 or (whole_page and len(scripts) != 1):",
               "if False:"),
         "check_page writing a page with two inline scripts"),
        (t_the_saved_shape_cannot_end_its_script_and_is_not_on_the_public_page,
         _live("poolhound/panels.py", "poolhound.panels",
               'return script_json(s) if s and s.get("points") else "null"',
               'return __import__("json").dumps(s) if s and s.get("points") else "null"'),
         "a saved shape embedded without the </ escape"),
        (t_the_saved_shape_cannot_end_its_script_and_is_not_on_the_public_page,
         _live("poolhound/panels.py", "poolhound.panels",
               '    if public:\n        return "null"\n    s = pool_shape.load()',
               '    s = pool_shape.load()'),
         "the owner's outline filled into the public build"),
        (t_the_public_build_carries_no_reading_date_or_volume_of_this_pool,
         _live("poolhound/chemistry.py", "poolhound.chemistry",
               "    if not public:\n        return _panel(False)",
               "    if True:\n        return _panel(False)"),
         "the public Pool chemistry tab reading this household's labs"),
        (t_the_public_build_does_not_compute_the_private_panels,
         _live("poolhound/render.py", "poolhound.render",
               'collection_badge="" if public else _collection_badge(),',
               'collection_badge=_collection_badge(),'),
         "a private panel computed and thrown away"),
        (t_the_sign_out_notice_is_built_as_text,
         _template("  var SCOPE = @@signout_scope@@,",
                   "  el.innerHTML = '';\n  var SCOPE = @@signout_scope@@,"),
         "config text going into innerHTML"),
        (t_the_sign_out_notice_is_built_as_text,
         _live("poolhound/render.py", "poolhound.render",
               "    return host if looks_like_suffix else \".\".join(rest)",
               "    return \".\".join(labels[-2:])"),
         "a public suffix named as the domain"),
        (t_one_escaping_helper_and_no_dead_copy_of_newest,
         _patch(scenes_ui, "esc", lambda s: str(s)),
         "a page module escaping its own way"),
        (t_one_escaping_helper_and_no_dead_copy_of_newest,
         _drop_seam("escaping a value into the page"),
         "the escaping seam dropped from seams.py"),
        (t_the_page_script_keeps_the_review_fixes,
         _template("b.tabIndex = on ? 0 : -1;", "b.tabIndex = 0;"),
         "every tab put back in the Tab order"),
        (t_the_page_script_keeps_the_review_fixes,
         _template("  function loop() {\n", "  function loop(t0) {\n"),
         "one start time for every pending device"),
    ])


_register()
