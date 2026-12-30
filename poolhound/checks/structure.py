"""The three structural gates, and the one that checks the others.

These exist because of what one week of review actually found. Roughly a third
of every defect was one fact in two places that had drifted; a fifth was a list
that claimed to be complete and was not; and a sixth was a CHECK that passed
while measuring nothing — which is the one that let the other two survive
unnoticed for as long as they did.
"""

import os
import sys

from ..selftest import FAILURES, SKIPPED, check, skipped
from .. import config, inventory, seams


def t_no_fact_is_held_in_two_places():
    """A seam's fact appears in the module that owns it, and nowhere else.

    The design of this project is a set of sentences — "chemicals.py is the
    only place the dose arithmetic lives", "style.SERIES is the single source"
    — and a sentence cannot detect a second copy. Nine had already appeared:
    two palette colours redrawn in the favicon, the panel's no-flow sentinel
    retyped in the agent, the console identity written as a literal by two
    writers, and three credential paths typed beside the module that owns them.
    """
    print("\n  seams — one fact, one owner")
    found = seams.copies(config.root())
    check(f"no fact is held outside its owning module ({len(found)} found)",
          found, [])
    check("and the table names the seams it claims to",
          len(seams.SEAMS) >= 6, True)


def t_every_inventory_matches_what_exists():
    """A list that claims to be complete is compared with what it claims.

    Ten defects were a hand-kept inventory that had stopped being complete —
    bin/contrast passing three times over a colour it had never measured,
    ROLE_UI naming no control for three gated routes, do_GET's routes never
    listed at all. Both directions: a declaration naming something that no
    longer exists is an entry nobody re-reads, sitting where the next reader
    will trust it.
    """
    print("\n  inventories — the list against the thing")
    for name, missing in inventory.absent():
        skipped(f"inventory: {name}", f"{missing} is not in this tree")
    g = inventory.gaps()
    check(f"every registered inventory matches reality ({len(g)} gap(s))", g, [])
    check("and inventories are actually registered",
          len(inventory.names()) >= 3, True)
    # AND SOMETHING WAS ACTUALLY COMPARED. Every inventory declaring a `needs`
    # that this tree lacks would skip them all and leave the two assertions
    # above passing over an empty comparison, which is the shape of gate this
    # file exists to refuse.
    answered = len(inventory.names()) - len(inventory.absent())
    check(f"and some of them were answerable here ({answered})",
          answered >= 3, True)


# What must make each detector FAIL. The whole point of this file.
#
# A check that cannot be shown to fail has not been shown to check anything,
# and this project has shipped at least nine that could not: selftest and
# contrast with no __main__ (python -m imported them, ran nothing, exited 0);
# a sentinel regex that required whoami() adjacent to the comparison and so
# matched none of the five call sites it was written for; a Caddy check that
# matched literals against a config storing wildcards; ROLE_UI selectors that
# matched no element; a corruption guard sitting below an early return that is
# taken on every ordinary day.
#
# Each entry is (detector, a callable that breaks the world, what it proves).
# The meta-check applies the break, runs the detector, and asserts it noticed.
def _break_a_seam():
    original = list(seams.SEAMS)
    # A pattern that certainly occurs in real code, owned by a module that does
    # not exist — so every module holding it is reported as a copy. The first
    # version of this used a pattern that happened to occur nowhere, so the
    # proof passed by proving nothing, which is precisely the failure this case
    # exists to catch. It caught itself.
    seams.SEAMS.append(("a fact nobody owns", "nosuchmodule.py",
                        r"def [a-z_]+\(", {}))
    return lambda: seams.SEAMS.__setitem__(slice(None), original)


def _break_an_inventory():
    from .. import access
    stolen = dict(access.ROLE_UI)
    access.ROLE_UI.pop(next(iter(access.ROLE_UI)))
    return lambda: (access.ROLE_UI.clear(), access.ROLE_UI.update(stolen))


def _break_the_seam_gate_for(name):
    """Remove one seam so the detector that reads seams.copies() goes quiet.

    Used by the low-severity cases that assert "no copy of this fact exists":
    deleting the seam makes the question unaskable, which is the failure mode
    those cases are really guarding — a fact stops being watched and nobody
    notices, exactly as the clock-skew seam stopped seeing
    `timedelta(minutes=5)`.
    """
    original = list(seams.SEAMS)
    seams.SEAMS[:] = [x for x in seams.SEAMS if x[0] != name]
    return lambda: seams.SEAMS.__setitem__(slice(None), original)


def _require_needle(rel, needle, text):
    """A breaker whose target text is gone is stale, not inapplicable.

    Both helpers below used to return None -- "nothing to break in this
    tree" -- when the needle was missing from a file that IS here. That is
    the answer for a file the tree does not carry, and the wrong one for code
    that moved: when render.py and server.py were split, proofs quietly became
    skips while every detector stayed green, so they proved nothing and said
    only that they had not run. Raising makes the meta-check report the
    breaker as broken, naming the file it still points at.
    """
    if needle not in text:
        raise LookupError(f"{rel} no longer contains the text this breaker "
                          f"rewrites ({needle[:60]!r}); point it at the file "
                          f"that holds it now")


def _break_source_file(rel, needle, replacement):
    """Rewrite one line of a repo file on disk, and put it back.

    For the detectors that read a file rather than a module -- the Dockerfile,
    the Caddyfile, a deploy script. Done on disk because that is what the
    detector reads; restored in a finally by the meta-check.

    NONE WHEN THE FILE IS NOT IN THIS TREE, which is the rule two breakers in
    this file learned the hard way: the image carries no deploy/, so opening
    one unconditionally raised FileNotFoundError inside the image's own build
    gate and failed every build for four days.
    """
    path = os.path.join(config.root(), *rel.split("/"))
    if not os.path.exists(path):
        return None
    original = open(path, encoding="utf-8").read()
    _require_needle(rel, needle, original)
    with open(path, "w", encoding="utf-8") as f:
        f.write(original.replace(needle, replacement, 1))

    def undo():
        with open(path, "w", encoding="utf-8") as f:
            f.write(original)
    return undo


def _break_live_code(rel, module_name, needle, replacement):
    """Rewrite one line of a module and RELOAD it, so the change is in force.

    _break_source_file is for a detector that READS a file -- the Dockerfile,
    the vhost, a deploy script. It is useless against a detector that CALLS a
    function: the module was imported before the rewrite, so the old code
    object is still the one running and the proof reports "did not notice" on
    a breaker that is sitting right there in the file. Eight of them did, on
    the first run of this registry's newest entries.

    importlib.reload mutates the module object in place, so a sibling that did
    `from . import switchlog` sees the new functions through the same binding
    -- and the undo reloads again, which is what puts the real code back for
    every case that runs after this one.

    NONE WHEN THE FILE IS NOT IN THIS TREE, for the reason every breaker here
    carries that clause: the image ships no deploy/ and an unconditional open
    once failed every build for four days.
    """
    import importlib
    import importlib.util       # cache_from_source; `import importlib` alone does not load it
    path = os.path.join(config.root(), *rel.split("/"))
    if not os.path.exists(path):
        return None
    original = open(path, encoding="utf-8").read()
    _require_needle(rel, needle, original)
    mod = importlib.import_module(module_name)

    # AND THE BYTECODE CACHE HAS TO GO WITH IT.
    #
    # reload() trusts a .pyc whose recorded source mtime and SIZE still match
    # the file. Both writes here happen inside one second, and a breaker that
    # swaps two words of equal length -- "on" for "off" -- changes neither. So
    # the break took effect and THE UNDO DID NOT: the module was left broken
    # for every case that ran after it. Measured, and it is the worst possible
    # direction for this helper to fail in, because the damage lands on
    # unrelated detectors and looks like their bug.
    #
    # The seven breakers that happened to change the file's length worked
    # perfectly, which is how a defect like this stays hidden.
    cache = importlib.util.cache_from_source(path)

    # A NAME RE-EXPORTED ELSEWHERE IS A SECOND BINDING. render.py and
    # server.py re-export what was split out of them, so after reloading
    # charts.py, render.line_chart would still be the OLD function and a break
    # in charts.py would never reach a call made from render._build(). Every
    # loaded poolhound module's binding to an object of the old module is
    # moved to its replacement, when breaking and again when putting it back.
    def rebind(old_ns):
        new_ns = vars(mod)
        # Functions and classes only, matched by identity. A constant is never
        # swapped: an int or a string is shared by every module that holds an
        # equal value, so swapping it would rewrite unrelated modules.
        swap = {id(v): new_ns[k] for k, v in old_ns.items()
                if k in new_ns and callable(v)
                and getattr(v, "__module__", None) == mod.__name__}
        for m in list(sys.modules.values()):
            if m is None or m is mod or \
                    not getattr(m, "__name__", "").startswith("poolhound"):
                continue
            for k, v in list(vars(m).items()):
                if id(v) in swap and v is not swap[id(v)]:
                    setattr(m, k, swap[id(v)])

    def write(text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        try:
            os.remove(cache)
        except OSError:
            pass
        importlib.invalidate_caches()
        old_ns = dict(vars(mod))
        importlib.reload(mod)
        rebind(old_ns)

    write(original.replace(needle, replacement, 1))
    return lambda: write(original)


def _break_source_claim(module_name, needle, replacement):
    """Rewrite one line in a module's source so a source-reading check fails.

    Several detectors assert on inspect.getsource(). The honest way to break
    one is to change the source it reads — done in memory, on a copy, and put
    back, so nothing is written to disk.
    """
    import importlib, inspect
    mod = importlib.import_module(f"poolhound.{module_name}")
    real = inspect.getsource
    def fake(obj):
        out = real(obj)
        return out.replace(needle, replacement) if needle in out else out
    inspect.getsource = fake
    return lambda: setattr(inspect, "getsource", real)


PROVES = [
    (t_no_fact_is_held_in_two_places, _break_a_seam,
     "a second copy of a fact"),
    (t_every_inventory_matches_what_exists, _break_an_inventory,
     "an inventory that has lost an entry"),
]


def _let_collectors_run_anywhere():
    """Make the guard wave everything through.

    Behaviour, not source: the detector RUNS each collector and reads its exit
    code, so patching inspect.getsource would break nothing -- which the
    meta-check has now said four separate times today.
    """
    from .. import config
    real = config.refuse_off_deployment
    config.refuse_off_deployment = lambda tool: None
    return lambda: setattr(config, "refuse_off_deployment", real)


def _ignore_the_notify_switch():
    """Make notify() stop honouring the kill switch.

    Breaks BEHAVIOUR, not source: the detector executes notify() rather than
    reading it, so patching inspect.getsource -- which is the right tool for
    the detectors that read source -- broke nothing and the meta-check said so.
    That is the fourth time today it has caught exactly that mistake.
    """
    from .. import watch
    real = watch.notifications_disabled
    watch.notifications_disabled = lambda: False
    return lambda: setattr(watch, "notifications_disabled", real)


def _register_headers():
    """Breakers for the security headers and the per-page policy.

    The first is the edit that reads like hardening and is an outage; the
    second is the allowance the policy used to carry; the third is the CDN
    reference that `default-src 'none'` exists to make impossible.
    """
    from . import assistant as AC
    from .. import assistant as A
    from . import collection as C, vault as V
    from . import gates as G
    from .. import headers as H

    def _make_the_vhost_policy_a_value_not_a_default():
        """Drop Caddy's `?`, so the vhost REPLACES the per-page policy.

        Two characters. The baseline it would replace it with says
        `script-src 'none'`, so every served page would be handed a policy
        refusing its own script — and the diff reads like someone tightening
        the vhost.
        """
        return _break_source_file("deploy/poolhound.caddy",
                                  '\t\t?Content-Security-Policy',
                                  '\t\tContent-Security-Policy')

    def _allow_inline_script_again():
        """Put back `script-src 'unsafe-inline'` — the pre-fix policy.

        Not by deleting the detector's subject but by restoring the exact
        string this project served until the digests went in, which is the
        regression worth proving the detector catches.
        """
        real = H.policy
        H.policy = lambda script_digests=(), style_digests=(): (
            "default-src 'none'; img-src 'self' data: blob:; "
            "style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; "
            "connect-src 'self'; form-action 'none'; base-uri 'none'; "
            "frame-ancestors 'none'")

        def undo():
            H.policy = real
        return undo

    def _put_a_cdn_in_the_built_page():
        """One external script tag in the rendered public build.

        The page would simply stop working — default-src 'none' admits no
        origin — and nothing about the markup or the server would say why.
        NONE WHEN THE PAGES ARE NOT HERE: the deploy image carries no rendered
        pages, and a breaker that opens one unconditionally is how a
        FileNotFoundError once failed every image build for four days.
        """
        from .. import config
        path = os.path.join(config.site_dir(config.load()), "index.html")
        if not os.path.exists(path):
            return None
        original = open(path, encoding="utf-8").read()
        needle = "<script>"
        if needle not in original:
            return None
        with open(path, "w", encoding="utf-8") as f:
            f.write(original.replace(
                needle,
                '<script src="https://cdn.example.com/x.js"></script><script>',
                1))

        def undo():
            with open(path, "w", encoding="utf-8") as f:
                f.write(original)
        return undo

    def _let_a_restart_hand_the_budget_back():
        """Stop persisting the spend — the pre-fix behaviour exactly.

        Not a caricature: this is what assistant.py did until the state file
        went in, and the defect it produced is a ceiling that `docker compose
        up --force-recreate` removes.
        """
        real = A._save
        A._save = lambda: None

        def undo():
            A._save = real
        return undo

    def _let_the_outgoing_token_live_for_ever():
        """Accept a second slot with no deadline — two live credentials.

        ON DISK, NOT ON THE MODULE, because the detector reloads vault.py
        inside its own isolation and a reload puts a monkeypatch straight
        back. _break_source_file is the tool for a detector that re-reads what
        it is testing.
        """
        return _break_source_file(
            "poolhound/vault.py",
            "    if len(parts) < 2:",
            "    if len(parts) == 1:\n"
            # A day, not datetime.max: vault.PREVIOUS_MAX_DAYS now refuses
            # a far deadline, which would hide this breaker behind that one.
            "        return (parts[0], _dt.datetime.now(_dt.timezone.utc)\n"
            "                + _dt.timedelta(days=1)), None\n"
            "    if len(parts) < 2:")

    def _call_a_second_directory_offbox():
        """Stop asking which filesystem the destination is on.

        The defect wearing the fix's clothes: a second directory beside the
        first reads as configured, passes every check that counts tarballs,
        and dies with the host it exists to outlive.
        """
        bk = C.load_backup()
        if bk is None:
            return None
        real = bk._same_device
        bk._same_device = lambda a, b: False

        def undo():
            bk._same_device = real
        return undo

    PROVES.extend([
        (G.t_the_vhost_sends_the_same_headers_the_server_does,
         _make_the_vhost_policy_a_value_not_a_default,
         "a vhost policy that replaces the per-page one instead of defaulting it"),
        (G.t_the_policy_never_allows_inline_script,
         _allow_inline_script_again,
         "script-src 'unsafe-inline' coming back"),
        (G.t_the_rendered_pages_match_the_policy_they_get,
         _put_a_cdn_in_the_built_page,
         "a third party reaching the page that reads this household's data"),
        (AC.t_the_spending_ceiling_survives_a_restart,
         _let_a_restart_hand_the_budget_back,
         "a spending ceiling a container restart hands back"),
        (V.t_a_setting_cannot_rewrite_another_key, _escape_only_the_quote,
         "a settings field that can write a second config key"),
        (V.t_the_agent_token_can_be_rotated_without_an_outage,
         _let_the_outgoing_token_live_for_ever,
         "an outgoing token with no deadline, which is a second permanent secret"),
        (C.t_the_offbox_copy_refuses_a_destination_that_dies_with_the_host,
         _call_a_second_directory_offbox,
         "a second copy on the same disk, which the VM takes with it"),
    ])


def _name_the_deployment_in_a_tracked_file():
    """Write a value from deploy/server.env back into a tracked file.

    THE CLAUSE THE OLD CHECK COULD NOT ENFORCE. Its scanner matched dotted
    hostnames only, so a bare word was invisible: the host's own short name sat
    in three tracked files — CLAUDE.md, deploy/bootstrap-server.sh and
    poolhound/agent.py — under a green line reading "no tracked file names the
    host this is deployed on". _name_a_real_host above proves the dotted half;
    this proves the half that was decorative.

    NONE WHEN THERE IS NO server.env. The image and CI do not carry it, and a
    breaker that cannot break the tree in front of it reports that rather than
    raising — the rule two breakers in this file learned the expensive way.
    """
    from . import lowsev as L
    vals = L._deployment_values()
    if not vals:
        return None
    return _break_source_file(
        "README.md", "<p align=\"center\">",
        "<p align=\"center\"><!-- %s -->" % vals[0])


def _escape_only_the_quote():
    """Put back the escaping that made a settings field a TOML injection.

    Not a caricature: this is exactly what toml_value() did until the payload
    in the detector's docstring was demonstrated against it.
    """
    from .. import server as S
    real = S.toml_value

    def only_the_quote(v):
        if isinstance(v, bool):
            return "true" if v else "false"
        if isinstance(v, int):
            return str(v)
        return '"' + str(v).replace('"', '\\"') + '"'

    S.toml_value = only_the_quote

    def undo():
        S.toml_value = real
    return undo


def _register_lowsev():
    """Breakers for the checks/lowsev detectors, declared rather than exempted.

    The backlog exists so an unproven detector is visible, not so it is
    comfortable. These four were added after the backlog was recorded, so they
    are proven rather than appended to it.
    """
    from . import lowsev as L
    PROVES.extend([
        (L.t_no_collector_runs_off_the_deployment, _let_collectors_run_anywhere,
         "a collector that will run on a workstation again"),
        (L.t_the_suite_cannot_notify_a_person, _ignore_the_notify_switch,
         "the suite being able to raise a real notification again"),
        (L.t_an_undelivered_alarm_is_not_recorded_as_sent,
         lambda: _break_source_claim("watch", "ok = notify(", "notify("),
         "a notify() call whose result nobody reads"),
        (L.t_one_parser_and_one_skew_for_every_write,
         lambda: _break_the_seam_gate_for("the clock-skew tolerance"),
         "the clock-skew seam being removed"),
        (L.t_a_dose_edit_validates_the_field_everything_indexes_on,
         lambda: _break_source_claim("server", "render.is_future(new_ts)", "False"),
         "an edit that stops refusing a future timestamp"),
        (L.t_every_dose_row_carries_its_id,
         lambda: _break_source_claim("server", 'id=row.get("id", "")', "id=''"),
         "a dose row that stops carrying its id"),
        (L.t_the_tree_names_no_real_deployment, _name_a_real_host,
         "a real hostname written back into a tracked file"),
        (L.t_the_tree_names_no_real_deployment,
         _name_the_deployment_in_a_tracked_file,
         "this deployment's own name written back into a tracked file"),
        (L.t_an_unmounted_share_stops_the_container_rather_than_reseeding_it,
         _seed_over_a_lost_share,
         "a lost share being quietly reseeded into a second pool history"),
        (L.t_the_deploy_adds_a_new_setting_to_an_existing_stack,
         _merge_only_on_first_install,
         "a deploy that cannot add a setting to a host that already has one"),
        (L.t_every_consumer_agrees_what_the_default_sign_in_is,
         _disagree_about_the_default_sign_in,
         "two readers falling back to different sign-in mechanisms"),
    ])


def _disagree_about_the_default_sign_in():
    """Put the defaults back out of step, which is how they shipped.

    ON DISK: the detector reads both files, so this rewrites one of them and
    restores it. compose.yml is the one changed because bootstrap-server.sh is
    the file another editor is most likely to be in.
    """
    from .. import config
    p = os.path.join(config.root(), "deploy", "compose.yml")
    # Not in the image, the same as the deploy script below. This is the
    # SECOND breaker to open a deploy/ file unconditionally, and the first
    # one's crash is why nobody saw it: the meta-check called breaker()
    # outside its guard, so the run ended at the earlier of the two and this
    # line was never reached. One crash hid the next.
    if not os.path.exists(p):
        return None
    original = open(p, encoding="utf-8").read()
    assert "auth-${AUTH_MODE:-password}" in original
    with open(p, "w", encoding="utf-8") as f:
        f.write(original.replace("auth-${AUTH_MODE:-password}",
                                 "auth-${AUTH_MODE:-forward}", 1))

    def undo():
        with open(p, "w", encoding="utf-8") as f:
            f.write(original)
    return undo


def _merge_only_on_first_install():
    """Neuter the reconciliation, which is the version that shipped.

    ON DISK, in deploy/bootstrap-server.sh. The first attempt at this patched
    inspect.getsource — and the detector does not read source, it EXTRACTS the
    merge block from that file with a regex and runs it as a subprocess, so
    nothing was broken and the meta-check said so. That is the same mistake,
    in the same direction, that three breakers above already carry a note
    about; it is apparently the easiest one in this file to make.

    `if added:` is what writes the reconciled file back. With it never true,
    the merge runs, reports nothing, and leaves a host missing the setting —
    which is precisely the defect that kept POOLHOUND_REQUIRE_DATA out of the
    container for two days.
    """
    from .. import config
    p = os.path.join(config.root(), "deploy", "bootstrap-server.sh")
    # NOT IN THIS TREE IS NOT A CRASH, and this cost four days of deploys.
    #
    # The deploy image carries poolhound/, bin/, the example config, the
    # crontab and the landing cards -- no deploy/ directory. This breaker
    # opened deploy/bootstrap-server.sh unconditionally, so `undo = breaker()`
    # raised FileNotFoundError inside the image's build gate, which is
    # `python -m poolhound.selftest`. Every image build after that commit
    # failed at that line: the server stayed on the revision before it for
    # four days while `bootstrap-server.sh --check` reported the pages it was
    # serving as the deployed build, correctly, because they were.
    #
    # Returning None is how a breaker says it cannot break this tree. The
    # detector skips here for the same missing file, so the meta-check reports
    # the proof as unprovable -- which is the third outcome this project
    # insists on everywhere else.
    if not os.path.exists(p):
        return None
    original = open(p, encoding="utf-8").read()
    assert "\n    if added:\n" in original, "the merge no longer has an 'if added:'"
    with open(p, "w", encoding="utf-8") as f:
        f.write(original.replace("\n    if added:\n", "\n    if False:\n", 1))

    def undo():
        with open(p, "w", encoding="utf-8") as f:
            f.write(original)
    return undo


def _drop_facts_from_the_plain_part():
    """Make text() stop rendering the facts table.

    BEHAVIOUR, not source: the detector compares what text() and html() each
    contain, so this has to change what one of them returns. The regression it
    stands for is the realistic one -- somebody adds a row to the HTML table
    and does not add it to the plain part, and every person who tests the
    change reads it in HTML.
    """
    from .. import mail
    real = mail.text
    mail.text = lambda a: f"{a.label.upper()}: {a.headline}\n"
    return lambda: setattr(mail, "text", real)


def _rejoin_the_plain_part_the_old_way():
    """Put back the join that never filtered anything.

    `if x is not None` against values that are "" when absent: the exact
    expression that shipped, so the detector is shown against the real defect
    rather than a caricature of it.
    """
    from .. import mail
    real = mail.text
    def old(a):
        return "\n".join(x for x in (
            "", "", a.detail, "",
            f"Dashboard: {a.url}" if a.url else "", "Sent by poolhound.")
            if x is not None)
    mail.text = old
    return lambda: setattr(mail, "text", real)


def _stop_setting_the_date_header():
    """A build that no longer sets Date -- the state this arrived in."""
    from .. import mail
    real = mail.build
    def without(*a, **k):
        msg = real(*a, **k)
        del msg["Date"]
        return msg
    mail.build = without
    return lambda: setattr(mail, "build", real)


def _stop_escaping_interpolations():
    from .. import mail
    real = mail.esc                  # markup.esc, as mail.py imports it
    mail.esc = lambda s: str(s)
    return lambda: setattr(mail, "esc", real)


def _corrupt_the_committed_logo():
    """Point the tree at a docs/ whose PNG is not a PNG.

    Nothing is written to the real docs/: config.root() is redirected at a
    temporary tree for the duration. Deleting the file instead would make the
    detector SKIP, and a skip is not a detector firing.
    """
    import shutil, tempfile
    from .. import config
    d = tempfile.mkdtemp(prefix="poolhound-brand-")
    os.makedirs(os.path.join(d, "docs"))
    with open(os.path.join(d, "docs", "poolhound-mark-email.png"), "wb") as f:
        f.write(b"this is not a png")
    real = config.root
    config.root = lambda: d
    def restore():
        config.root = real
        shutil.rmtree(d, ignore_errors=True)
    return restore


def _render_the_logo_as_inline_svg():
    """The form that renders as nothing at all in Gmail."""
    from .. import mail
    real = mail.html
    mail.html = lambda a: "<html><body><svg width='28'></svg></body></html>"
    return lambda: setattr(mail, "html", real)


def _leak_the_heartbeat_url():
    """Report the exception text, which is where urllib puts the full URL."""
    from .. import watch
    real = watch.heartbeat
    def leaky(cfg, rc, tally, quiet=False):
        from .. import vault
        import urllib.request
        _w, url, _s = vault.credentials_for("heartbeat")
        if not url:
            return False
        try:
            urllib.request.urlopen(url, timeout=5)
        except Exception as e:
            if not quiet:
                print(f"  heartbeat not delivered: {e}")
            return False
        return True
    watch.heartbeat = leaky
    return lambda: setattr(watch, "heartbeat", real)


def _write_the_status_only_to_the_share():
    """A tree whose collect.sh records to the share alone.

    The arrangement that lost 86 skip records: the share was the thing that
    failed, so every record of the failure went with it. Built in a temporary
    directory -- deploy/collect.sh on disk is never touched.
    """
    import shutil, tempfile
    from .. import config
    real = config.root
    d = tempfile.mkdtemp(prefix="poolhound-collect-")
    os.makedirs(os.path.join(d, "deploy"))
    src = os.path.join(real(), "deploy", "collect.sh")
    body = open(src).read() if os.path.exists(src) else "STATUS_DIR=x\n"
    body = body.replace("/var/lib/poolhound/status", "/mnt/poolhound/.collector-status")
    with open(os.path.join(d, "deploy", "collect.sh"), "w") as f:
        f.write(body)
    config.root = lambda: d
    def restore():
        config.root = real
        shutil.rmtree(d, ignore_errors=True)
    return restore


def _register_watchdog():
    """Breakers for the watchdog-durability detectors."""
    from . import lowsev as L
    PROVES.extend([
        (L.t_the_watchdog_says_it_ran_to_something_outside_itself,
         _leak_the_heartbeat_url,
         "a push URL reaching a log through an exception message"),
        (L.t_a_collector_status_survives_the_share_going_away,
         _write_the_status_only_to_the_share,
         "the status record going back to the share alone"),
    ])


def _raise_the_pixel_ceiling():
    """Put the ceiling back above what a bomb produces.

    BEHAVIOUR, not source: the detector builds a real PNG and calls
    prepare_photo, so patching inspect.getsource breaks nothing.
    """
    from .. import pool_shape
    real, ceilings = pool_shape.MAX_PIXELS, dict(pool_shape.PIXEL_CEILINGS)
    pool_shape.MAX_PIXELS = 500_000_000
    pool_shape.PIXEL_CEILINGS.update({k: 500_000_000 for k in ceilings})

    def undo():
        pool_shape.MAX_PIXELS = real
        pool_shape.PIXEL_CEILINGS.update(ceilings)
    return undo


def _register_photo_bomb():
    from . import photo as P
    PROVES.append(
        (P.t_a_decompression_bomb_is_refused_before_it_is_decoded,
         _raise_the_pixel_ceiling,
         "a pixel ceiling that no longer refuses a decompression bomb"))


def _trust_the_header_again():
    """Make whoami() read the identity header without proving the proxy.

    BEHAVIOUR, not source: the detector imports server with the environment
    set and calls whoami(), so patching inspect.getsource breaks nothing. This
    reinstates the version that shipped — the strip list in Caddy, and trust in
    docker network membership for everything that does not traverse it.
    """
    import importlib
    import sys as _sys
    for m in [m for m in _sys.modules if m.startswith("poolhound.server")]:
        del _sys.modules[m]
    S = importlib.import_module("poolhound.server")
    real = S.Handler.whoami

    def leaky(self):
        for h in S.IDENTITY_HEADERS:
            v = (self.headers.get(h) or "").strip()[:120]
            if v:
                return v
        return self._peer_identity()
    S.Handler.whoami = leaky
    return lambda: setattr(S.Handler, "whoami", real)


def _stop_stripping_the_role_header():
    """The vhost as it would be if the role header's strip were forgotten.

    BEHAVIOUR, not source: the detector reads whatever config.caddy_vhost()
    names, so this hands it a copy of the real vhost minus that one line.
    """
    import tempfile
    from .. import config, server
    real = config.caddy_vhost
    path = real()
    if not path:
        return lambda: None
    src = open(path).read()
    line = f"request_header -{server.GROUPS_HEADER}"
    d = tempfile.mkdtemp()
    tmp = os.path.join(d, os.path.basename(path))
    with open(tmp, "w") as f:
        f.write("\n".join(l for l in src.split("\n") if l.strip() != line))
    config.caddy_vhost = lambda: tmp
    return lambda: setattr(config, "caddy_vhost", real)


def _register_identity():
    from . import gates as G
    PROVES.append(
        (G.t_identity_is_not_believed_on_network_position_alone,
         _trust_the_header_again,
         "identity believed on docker network position alone again"))
    PROVES.append(
        (G.t_every_header_the_server_trusts_is_stripped_first,
         _stop_stripping_the_role_header,
         "the provider's role header left forgeable by a client"))


def _let_the_backup_land_on_the_share():
    """Remove the destination guard, which is the defect wearing a fix's clothes.

    BEHAVIOUR, not source: the detector CALLS run() with a destination inside
    the data directory and expects SystemExit, so patching getsource is inert.
    """
    from . import collection as C
    bk = C.load_backup()
    if bk is None:
        return lambda: None
    real = bk.run

    def unguarded(cfg=None, out=None):
        import os as _os
        import tarfile as _t
        dest = out or bk.backup_dir(cfg or {})
        _os.makedirs(dest, exist_ok=True)
        path = _os.path.join(dest, "poolhound-unguarded.tgz")
        with _t.open(path, "w:gz"):
            pass
        return {"path": path, "bytes": 0, "copied": [], "missing": [], "pruned": []}
    bk.run = unguarded
    return lambda: setattr(bk, "run", real)


def _let_the_run_log_stringify_anything():
    """Put back the `str(by or "")[:40]` that wrote a config dict to runs.csv.

    BEHAVIOUR, not source: the detector CALLS record() and reads the row back,
    so patching inspect.getsource is inert. record() reaches _safe_by through
    the module global, which is why the guard is a named function and not four
    inline characters — an inline guard has nowhere for a breaker to stand.

    This only reinstates half the defect; the other half is below.
    """
    from .. import runlog
    real = runlog._safe_by
    runlog._safe_by = lambda by: str(by or "")[:40]
    return lambda: setattr(runlog, "_safe_by", real)


def _let_run_take_by_positionally():
    """Make `Run("backup", cfg)` a working call again, as it was when it shipped.

    The keyword-only marker is the control that turns the original slip into a
    TypeError at the call site. A breaker that only addressed _safe_by would
    leave this half of the detector green no matter what, which is the
    "passed while measuring nothing" failure this gate exists for.
    """
    from .. import runlog
    real = runlog.Run.__init__

    def positional(self, tool, by="cron", cfg=None):
        return real(self, tool, by=by, cfg=cfg)
    runlog.Run.__init__ = positional
    return lambda: setattr(runlog.Run, "__init__", real)


def _register_backup():
    from . import collection as C
    PROVES.extend([
        (C.t_the_backup_lands_somewhere_that_outlives_the_share,
         _let_the_backup_land_on_the_share,
         "a backup that will happily write inside the share it is backing up"),
        (C.t_the_run_log_records_a_name_and_never_an_object,
         _let_the_run_log_stringify_anything,
         "a run-log column that str()s whatever object it is handed"),
        (C.t_the_run_log_records_a_name_and_never_an_object,
         _let_run_take_by_positionally,
         "a config dict landing in `by` through a positional call again"),
    ])


def _register_mail():
    """Breakers for the alert-email detectors."""
    import importlib
    from . import mail as M
    def _show_only_the_pod_readings():
        """The email as it shipped: free chlorine and pH, and nothing from
        the lab that a RED is usually about."""
        from .. import watch
        real = watch.FACTS
        watch.FACTS = real[:2]
        return lambda: setattr(watch, "FACTS", real)

    def _hide_a_runtime_asset():
        """Point one declared asset at a file that is not there.

        The image's own gate is `python -m poolhound.selftest`, so this is the
        check that must go red when a runtime asset is missing -- and the
        first version of this defect went unnoticed precisely because the only
        thing that noticed reported it as a skip.
        """
        from .. import config
        original = dict(config.RUNTIME_ASSETS)
        config.RUNTIME_ASSETS["docs/a-file-that-is-not-there.png"] = (
            "nothing; this exists to prove the check fires")
        def undo():
            config.RUNTIME_ASSETS.clear()
            config.RUNTIME_ASSETS.update(original)
        return undo

    def _stop_copying_the_logo():
        """Remove the COPY line, which is the Dockerfile as it actually
        shipped: cards copied, the email mark not."""
        return _break_source_file("deploy/Dockerfile",
                                  "COPY docs/poolhound-mark-email.png", "# ")

    PROVES.extend([
        (M.t_every_runtime_asset_is_actually_present, _hide_a_runtime_asset,
         "a file the product reads at run time being absent"),
        (M.t_the_image_carries_every_runtime_asset, _stop_copying_the_logo,
         "a runtime asset the Dockerfile does not copy into the image"),
        (M.t_absent_parts_leave_no_hole, _rejoin_the_plain_part_the_old_way,
         "the join that leaves a blank line where nothing was"),
        (M.t_headers_a_relay_will_not_add_for_us, _stop_setting_the_date_header,
         "automated mail going out with no Date"),
        (M.t_html_escapes_what_it_interpolates, _stop_escaping_interpolations,
         "vendor text reaching the markup unescaped"),
        (M.t_the_logo_is_a_real_png_of_the_right_size, _corrupt_the_committed_logo,
         "a committed logo that is not a usable PNG"),
        (M.t_the_multipart_is_the_shape_clients_expect,
         _render_the_logo_as_inline_svg,
         "a logo in a form Gmail renders as nothing"),
        (M.t_both_renderings_carry_every_fact, _drop_facts_from_the_plain_part,
         "a reading that reaches the HTML part and not the plain one"),
        (M.t_the_email_owns_no_palette,
         lambda: _break_source_claim("mail", "def tok(name):",
                                     'def tok(name, fallback="#000000"):'),
         "a colour literal written back into the email template"),
        (M.t_one_copy_of_the_test_message,
         lambda: _break_source_claim(
             "watch", "ok, err = send_email(cfg, mail.test_alert(cfg))",
             'ok, err = send_email(cfg, "This is poolhound checking that it '
             'can reach you")'),
         "a second copy of the test message growing back in watch.py"),
        (M.t_a_chemistry_alarm_names_the_reading_that_is_wrong,
         _show_only_the_pod_readings,
         "a chemistry email carrying only the pod's two numbers again"),
        (M.t_one_reading_is_one_email,
         lambda: _break_live_code(
             "poolhound/watch.py", "poolhound.watch",
             "            ok = notify(title=title, subtitle=",
             "            [notify(title=a[2], message=a[3], cfg=cfg) "
             "for a in ordered[1:]]\n"
             "            ok = notify(title=title, subtitle="),
         "one email per alarm about the same reading"),
        (M.t_waterguru_red_is_not_an_alarm,
         lambda: _break_live_code(
             "poolhound/watch.py", "poolhound.watch",
             "    # WATERGURU'S RED IS NOT AN ALARM HERE.",
             "    if (latest.get('status') or '').upper() == 'RED':\n"
             "        out.append(('status', 'serious', 'WaterGuru is reporting RED', ''))\n"
             "    # WATERGURU'S RED IS NOT AN ALARM HERE."),
         "WaterGuru's RED raising a SERIOUS alarm on its own again"),
        (M.t_the_daily_status_is_two_emails,
         lambda: _break_live_code(
             "poolhound/watch.py", "poolhound.watch",
             '    facts = []\n    t = when(latest.get("measured"))',
             '    facts = [("WaterGuru status", latest.get("status", ""))]\n'
             '    t = when(latest.get("measured"))'),
         "the pod's daily email carrying the vendor's RED again"),
        (M.t_the_daily_email_takes_copper_from_the_newest_test_that_measured_it,
         lambda: _patch(importlib.import_module("poolhound.watch"), "current_lab",
                        lambda lab, les, man=(): importlib.import_module(
                            "poolhound.render").best_lab(
                                ((lab[-1] if lab else {}), "WaterGuru lab"),
                                ((les[-1] if les else {}), "Leslie's"))),
         "the email reading only the newest WaterGuru row again"),
        (M.t_an_out_of_range_email_says_what_to_add,
         lambda: _break_live_code(
             "poolhound/watch.py", "poolhound.watch",
             "            m.todo.append((d[\"dose\"], d[\"more\"]))",
             "            pass"),
         "a dose that no longer sits in the row of the reading it corrects"),
        (M.t_a_low_saturation_index_says_which_reading_to_fix,
         lambda: _break_live_code(
             "poolhound/actions.py", "poolhound.actions",
             "            moved[k] = TG[k][1]",
             "            pass"),
         "an index fix that claims a result it never computed"),
        (M.t_high_copper_is_flagged_with_a_sequestrant,
         lambda: _break_live_code(
             "poolhound/actions.py", "poolhound.actions",
             '    if cu is not None and "copper" in TG and cu > TG["copper"][2]:',
             '    if False:'),
         "high copper that puts nothing on Home"),
        (M.t_the_daily_status_is_sent_once_per_reading,
         lambda: _break_live_code(
             "poolhound/watch.py", "poolhound.watch",
             "        if told.get(key) == day:",
             "        if False:"),
         "the daily status going out on every watchdog run"),
        (M.t_a_pause_holds_alerts_and_sends_one_summary,
         lambda: _break_live_code(
             "poolhound/watch.py", "poolhound.watch",
             "            through_pause = severity == \"critical\"",
             "            through_pause = False"),
         "a pause holding the critical alarm too"),
        (M.t_a_switched_off_group_is_a_choice_not_a_failure,
         lambda: _break_live_code(
             "poolhound/watch.py", "poolhound.watch",
             "    if not wants(cfg, group):",
             "    if False:"),
         "a switched-off group that is still mailed"),
        (M.t_a_failed_summary_is_offered_again,
         lambda: _break_live_code(
             "poolhound/mailpause.py", "poolhound.mailpause",
             "        if ok:\n            try:\n                os.remove",
             "        if True:\n            try:\n                os.remove"),
         "a held list cleared by a summary that never arrived"),
        (M.t_a_pause_is_only_what_the_page_offers,
         lambda: _break_live_code(
             "poolhound/mailpause.py", "poolhound.mailpause",
             "    elif hours in DURATIONS:", "    elif hours:"),
         "a pause for a duration the page never offered"),
        (M.t_a_reading_is_drawn_on_its_range,
         lambda: _break_live_code(
             "poolhound/mail.py", "poolhound.mail",
             "    measures = _measures_html(a.measures)",
             "    measures = \"\""),
         "readings that reach the plain part and are not drawn in the HTML"),
    ])


def _seed_over_a_lost_share():
    """Make seed_config ignore the flag, which is the version that shipped.

    BEHAVIOUR, NOT SOURCE: the detector CALLS seed_config and looks at what
    landed on disk, so patching inspect.getsource breaks nothing — the mistake
    the meta-check has caught more times than any other in this file.
    """
    from .. import config
    real = config.seed_config

    def unguarded(root=None):
        keep = os.environ.pop("POOLHOUND_REQUIRE_DATA", None)
        try:
            return real(root)
        finally:
            if keep is not None:
                os.environ["POOLHOUND_REQUIRE_DATA"] = keep

    config.seed_config = unguarded
    return lambda: setattr(config, "seed_config", real)


def _name_a_real_host():
    """Put a deployment's own hostname into a tracked file, on disk.

    ON DISK, because the detector reads the tracked set with `git ls-files`
    and then opens each file — patching inspect.getsource reaches none of
    that, which the meta-check has said about four other breakers today. The
    file is restored in the undo, and it is a file the suite already writes to
    in other cases rather than a new one.
    """
    from .. import config
    p = os.path.join(config.root(), "config", "config.example.toml")
    original = open(p, encoding="utf-8").read()
    # ASSEMBLED, NOT WRITTEN OUT. Spelled as one literal it is a real hostname
    # sitting in a tracked file, so the detector found it here and failed the
    # ordinary run — the breaker broke the world permanently rather than for
    # the length of the proof. The alternative was exempting this whole file
    # from the scan, which is a worse trade: breakers are exactly where a real
    # host would get pasted.
    fake = "poolhound." + "somebodyshouse" + ".net"
    with open(p, "w", encoding="utf-8") as f:
        f.write(original + f'\n# host = "{fake}"\n')

    def undo():
        with open(p, "w", encoding="utf-8") as f:
            f.write(original)
    return undo




def _register_collection():
    """Breakers for the Collection tab's detectors."""
    from . import collection as C
    from .. import collection, render, runlog

    # THESE BREAK BEHAVIOUR, NOT SOURCE. The first attempt at these four
    # patched inspect.getsource, which is the right tool for a detector that
    # READS source and useless against one that exercises the thing. All four
    # reported "did not fire" and were correct to: the world had not been
    # broken in any way they could see.
    def _stop_recording():
        real = runlog.record
        runlog.record = lambda *a, **k: None
        # Run() calls record() by module attribute, so this reaches both.
        return lambda: setattr(runlog, "record", real)

    def _lose_the_crontab():
        """Make the crontab PRESENT and unreadable, not absent.

        The first version pointed CRON_FILE at a file that does not exist —
        and once the detector learned to say "not checkable here" for a
        stripped build, that became a graceful skip rather than a failure, so
        the breaker stopped breaking anything. The meta-check caught it.

        A schedule that parses to nothing while the file is right there is the
        real defect: the page would show no cadence and nobody would know why.
        """
        real = collection.schedule
        collection.schedule = lambda: {}
        return lambda: setattr(collection, "schedule", real)

    def _summarise_the_oldest():
        real = collection.summary
        def oldest(runs):
            return real(list(reversed(list(runs))))
        collection.summary = oldest
        return lambda: setattr(collection, "summary", real)

    def _poll_the_panel_again():
        """Model the controller as something that runs here, which is the
        defect exactly as it shipped: two cards, both permanently 'never run'."""
        real = collection.TOOLS.copy()
        collection.TOOLS["sample"] = ("Pool controller",
                                      "A reading straight off the panel.")
        def undo():
            collection.TOOLS.clear()
            collection.TOOLS.update(real)
        return undo

    def _make_the_tab_public():
        real_priv, real_pub = render.PRIVATE_TABS, render.PUBLIC_TABS
        render.PRIVATE_TABS = tuple(t for t in real_priv if t != "collection")
        render.PUBLIC_TABS = real_pub + ("collection",)
        def undo():
            render.PRIVATE_TABS = real_priv
            render.PUBLIC_TABS = real_pub
        return undo

    def _weaken_the_clock_pattern():
        """Put the first draft of the clock-time pattern back.

        NOT by removing the seam, which is the easy break and proves only that
        the check reads seams.SEAMS. The first draft required a collector NAME
        on the same line as the time, and MEASURED against the eleven real
        lines it finds seven: it misses both SVG arrow labels, which are the
        two a reader's eye lands on first, the line explaining why the pull is
        timed where it is, and the compact drawing's summary -- because each of
        those is a time and nothing else. A detector that finds most of a
        defect is exactly the shape of gate this file exists to refuse, so that
        is what it must be shown to catch.
        """
        original = list(seams.SEAMS)
        # (?m) and the ^ lookahead, so the name counts wherever on the line it
        # sits. Without them it finds three rather than seven: a lookahead at
        # the match start cannot see a name that PRECEDES the time, which is
        # how all four of the Settings rows were written.
        weak = (r"""(?m)^(?=.*(?:wg-collect|leslies|WaterGuru|Leslie))"""
                r""".*?["'][^"'\n\[\]{}]*(?<![\d:T+-])"""
                r"""(?:[01]?[0-9]|2[0-3]):[0-5][0-9](?![\d:])""")
        seams.SEAMS[:] = [
            (w, o, weak if w == "the collectors' clock times" else pat, e)
            for w, o, pat, e in seams.SEAMS]
        return lambda: seams.SEAMS.__setitem__(slice(None), original)

    def _spend_the_budget_every_hour():
        """Let the floor go, which is the version a dropdown would ship.

        THE FLOOR IS THE ONLY THING between an hourly crontab tick and a vendor
        who asks for two calls a day. The cadence moved off the crontab so it
        could be a setting, and the moment it did, "how often" became a number
        a person types -- so the number has to be refused on the READ path,
        where the call is actually spent, and not only in the form.

        Dropping it to one hour is what the product would do if somebody added
        "every hour" to CHOICES and nothing downstream disagreed: 24 calls a
        day against a budget of 2, silently, on a schedule.
        """
        from .. import cadence
        original = dict(cadence.SOURCES["wg-collect"])
        cadence.SOURCES["wg-collect"]["floor_hours"] = 1
        def undo():
            cadence.SOURCES["wg-collect"].clear()
            cadence.SOURCES["wg-collect"].update(original)
        return undo

    def _let_the_floor_drop_a_change():
        """Make the rate floor DISCARD instead of hold, which is the version
        that looks right and loses data.

        A floor exists so a flapping thermostat cannot write hundreds of rows.
        The obvious implementation returns False and forgets -- and then the
        change it was tidying up is gone, which is strictly worse than the
        noise. This is the same shape as the dose plausibility bound that was
        written in one route and not the other: the guard works, and quietly
        takes a real value with it.
        """
        from .. import agent
        real = agent.ChangeWatch.saw
        def dropping(self, fingerprint, now):
            if (self._last_push is not None
                    and now - self._last_push < self.min_gap):
                self.known = fingerprint        # forgotten, not held
                self._pending = None
                return False
            return real(self, fingerprint, now)
        agent.ChangeWatch.saw = dropping
        return lambda: setattr(agent.ChangeWatch, "saw", real)

    def _trust_the_door_claim():
        """Record whatever the claim says, which is the obvious implementation.

        It arrives from an unauthenticated page on the house LAN. Trusting it
        puts an unverified identity into an append-only audit log -- a record
        that looks authoritative and is not, which is strictly worse than
        having none. The allowlist and the `door:` prefix are the only things
        standing between "which door" and "who", so this removes them.
        """
        from .. import commands as CMD
        real = CMD.door_label
        CMD.door_label = lambda raw: (str(raw).strip() or None)
        return lambda: setattr(CMD, "door_label", real)

    def _name_who_ran_it():
        """Show poolhound local who sent the command, which is one word away.

        `cmd["by"]` is right there and reads like the helpful thing to put in
        an activity list. It is a signed-in identity, and this list is served
        to the whole house LAN with no sign-in at all.
        """
        from .. import agent
        real = agent.record_command

        def leaky(activity, cmd, result):
            activity.add(C_.describe(cmd), f"poolhound app ({cmd.get('by')})",
                         ok=bool(result.get("ok")), device=cmd.get("device"))
        from .. import commands as C_
        agent.record_command = leaky
        return lambda: setattr(agent, "record_command", real)

    PROVES.extend([
        (C.t_the_pool_pages_activity_says_which_way_never_who, _name_who_ran_it,
         "a signed-in identity shown on an unauthenticated LAN page"),
        (C.t_a_door_may_claim_a_change_but_never_an_identity, _trust_the_door_claim,
         "an unverified identity written into the audit log"),
        (C.t_a_panel_change_is_pushed_once_it_has_settled,
         _let_the_floor_drop_a_change,
         "a rate floor that discards a real change instead of holding it"),
        (C.t_a_tick_that_is_not_due_spends_nothing, _spend_the_budget_every_hour,
         "a cadence floor that would let an hourly tick spend the day's budget"),
        (C.t_a_tick_that_is_not_due_spends_nothing,
         lambda: _break_live_code("poolhound/cadence.py", "poolhound.cadence",
                                  "not_yet = last.astimezone(dt.timezone.utc) >= start",
                                  "not_yet = (now_local - last) < dt.timedelta(hours=n) - TICK_SLACK"),
         "a late Refresh that silently cancels the next day's pull"),
        (C.t_no_page_restates_the_collectors_clock, _weaken_the_clock_pattern,
         "a clock-time detector that finds only seven of the eleven"),
        (C.t_every_attempt_is_recorded_whichever_way_it_ends, _stop_recording,
         "an attempt that is not written down"),
        (C.t_the_schedule_is_read_not_restated, _lose_the_crontab,
         "the crontab no longer being read"),
        (C.t_the_summary_agrees_with_the_rows_it_summarises, _summarise_the_oldest,
         "a summary that takes the OLDEST attempt per tool"),
        (C.t_a_source_that_arrives_is_not_judged_on_whether_it_ran,
         _poll_the_panel_again,
         "the controller modelled as something we poll"),
        (C.t_the_collection_tab_is_private, _make_the_tab_public,
         "the tab losing its private classification"),
        (C.t_the_control_banners_do_not_contradict_each_other,
         _bake_the_promise_back,
         "the render claiming a command will be delivered again"),
        (C.t_an_unattributed_dose_says_which_kind_it_is,
         lambda: _collapse_unattributed(),
         "both kinds of blank name rendering the same again"),
    ])


def _bake_the_promise_back():
    """Make control_panel() emit the delivery promise again.

    Patching inspect.getsource was the wrong tool once the detector started
    reading the RENDERED page rather than the source — the breaker stopped
    breaking and the meta-check said so, which is the third time today it has
    caught exactly that.
    """
    from .. import panels
    real = panels.control_panel
    panels.control_panel = lambda *a, **k: (
        real(*a, **k) + "<div>a command will still be delivered</div>")
    return lambda: setattr(panels, "control_panel", real)


def _collapse_unattributed():
    """Put the ambiguous dash back, which is the defect."""
    from .. import panels
    real = panels._unattributed
    panels._unattributed = lambda row: "&ndash;"
    return lambda: setattr(panels, "_unattributed", real)

def _doctored_site(edit):
    """Serve the checks a COPY of the rendered pages with `edit` applied.

    Three of the chrome detectors read index.html and admin.html off disk,
    because the pages this build actually writes are the only honest subject
    for "what does the public page say about the pool". Breaking those means
    breaking a page, and the pages are real files somebody is serving -- so the
    pair is copied to a temporary directory, damaged there, and site_dir() is
    pointed at it for the length of the case.

    POOLHOUND_SITE is set as well as the function patched: config.site_dir()
    consults the environment FIRST, so patching the function alone leaves any
    caller that reads the variable looking at the real directory.
    """
    import os, shutil, tempfile
    from .. import config
    real_dir = config.site_dir()
    tmp = tempfile.mkdtemp(prefix="poolhound-doctored-")
    for name in ("index.html", "admin.html"):
        src = os.path.join(real_dir, name)
        if os.path.exists(src):
            with open(os.path.join(tmp, name), "w") as f:
                f.write(edit(name, open(src).read()))
    real_fn, real_env = config.site_dir, os.environ.get("POOLHOUND_SITE")
    config.site_dir = lambda cfg=None: tmp
    os.environ["POOLHOUND_SITE"] = tmp

    def undo():
        config.site_dir = real_fn
        if real_env is None:
            os.environ.pop("POOLHOUND_SITE", None)
        else:
            os.environ["POOLHOUND_SITE"] = real_env
        shutil.rmtree(tmp, ignore_errors=True)
    return undo


def _drop_the_figures_id_prefix():
    """Put the same drawing on the page twice under one set of ids.

    Behaviour, not source: the detector reads the RENDERED page, so this has to
    change what gets rendered. It makes the prefix a no-op, which is exactly
    what adding the figure to a second panel without one would have done.
    """
    from .. import help as helpdoc
    real = helpdoc._arch_simple
    helpdoc._arch_simple = lambda idp="": real()
    return lambda: setattr(helpdoc, "_arch_simple", real)


def _register_catalogue():
    """Breakers for the branded chemicals and the un-predicted dose."""
    from . import catalogue as B
    from .. import chemicals as C

    def _mis_scale_the_stabiliser():
        """The 35-ppm-per-gallon figure a third-party summary gave, which does
        not agree with the same label's 4-oz-per-ppm."""
        real = C.CHEMICALS["cya_liquid"]["effects"]
        C.CHEMICALS["cya_liquid"]["effects"] = (
            lambda floz, pct, V, ta=90.0: {"cya": floz * 35.0 / (128.0 * V)})
        def undo():
            C.CHEMICALS["cya_liquid"]["effects"] = real
        return undo

    def _let_the_blank_speak_for_itself():
        """Drop the reason, so an unpredicted dose renders as no effect."""
        real = C.CHEMICALS["nophos"].get("no_effect")
        C.CHEMICALS["nophos"]["no_effect"] = ""
        def undo():
            C.CHEMICALS["nophos"]["no_effect"] = real
        return undo

    def _invent_a_phosphate_coefficient():
        """Predict a ppb drop the label does not state — the exact thing this
        entry exists to refuse."""
        real = C.CHEMICALS["nophos"]["effects"]
        C.CHEMICALS["nophos"]["effects"] = (
            lambda floz, pct, V, ta=90.0: {"phosphates": -floz * 125.0 / V})
        def undo():
            C.CHEMICALS["nophos"]["effects"] = real
        return undo

    def _let_one_shelf_name_serve_two():
        """Give "Alkalinity Up" to soda ash as well, which is the mistake this
        guards and the one that cannot be allowed to happen quietly.

        The two chemicals move different measures by different amounts. A
        picker offering the same shelf name for both hands somebody the wrong
        coefficient with full confidence -- the same shape as the stabiliser
        scaled to a figure its own label contradicted.
        """
        from .. import chemicals as CH
        original = dict(CH.SOLD_AS)
        CH.SOLD_AS["soda_ash"] = CH.SOLD_AS["soda_ash"] + ("Alkalinity Up",)
        def undo():
            CH.SOLD_AS.clear()
            CH.SOLD_AS.update(original)
        return undo

    def _take_away_the_shelf_names():
        """Leave the catalogue naming only its chemistry, which is how it
        shipped and why "there is no option to add Alkalinity Up" was a
        reasonable conclusion to reach."""
        from .. import chemicals as CH
        original = dict(CH.SOLD_AS)
        CH.SOLD_AS.clear()
        def undo():
            CH.SOLD_AS.clear()
            CH.SOLD_AS.update(original)
        return undo

    PROVES.extend([
        (B.t_every_chemical_says_what_it_is_sold_as, _let_one_shelf_name_serve_two,
         "one shelf name standing for two different chemicals"),
        (B.t_every_chemical_says_what_it_is_sold_as, _take_away_the_shelf_names,
         "a catalogue that names only its chemistry"),
        (B.t_the_liquid_stabiliser_matches_its_own_label, _mis_scale_the_stabiliser,
         "a stabiliser scaled to a figure its own label contradicts"),
        (B.t_a_dose_with_no_prediction_says_so, _let_the_blank_speak_for_itself,
         "an unpredicted dose rendering as no effect at all"),
        (B.t_every_chemical_can_be_inverted_and_priced,
         _invent_a_phosphate_coefficient,
         "a phosphate coefficient invented from nowhere"),
    ])


def _register_weather():
    """Breakers for the weather collector: each is the defect its case names.

    Every one swaps a module attribute and hands back the swap's undo, so a
    proof leaves the module exactly as it found it.
    """
    import datetime as _dt
    from . import weather as W
    from .. import collection, weather

    def _swap(obj, name, value):
        real = getattr(obj, name)
        setattr(obj, name, value)
        return lambda: setattr(obj, name, real)

    def _store_today_and_tomorrow():
        """Two days late on the cutoff: today's half-day and a forecast in."""
        real = weather.parse
        return _swap(weather, "parse",
                     lambda payload, source, fetched, lat, lon, today:
                     real(payload, source, fetched, lat, lon,
                          today + _dt.timedelta(days=2)))

    def _trust_whatever_unit_arrives():
        return _swap(weather, "DAILY",
                     {k: (c, None, s) for k, (c, _u, s) in weather.DAILY.items()})

    def _send_the_house():
        """Four places: a coordinate that names a garden."""
        return _swap(weather, "ROUND_PLACES", 4)

    def _round_finer_than_the_docs_promise():
        return _swap(weather, "ROUND_DEG", 0.01)

    def _let_the_forecast_outrank_the_archive():
        return _swap(weather, "RANK", {"forecast": 2, "archive": 1})

    def _take_the_hosts_date():
        """The date on a UTC host, which at 07:30Z is the pool's tomorrow."""
        return _swap(weather, "today_local",
                     lambda now=None: (now or _dt.datetime.now(_dt.timezone.utc))
                     .astimezone(_dt.timezone.utc).date())

    def _forget_the_history():
        """Ask the archive for the settling window only, never the backfill."""
        real = weather.archive_window
        return _swap(weather, "archive_window",
                     lambda existing, start, today, settle=weather.SETTLE_DAYS:
                     real(existing, today - _dt.timedelta(days=settle), today, settle))

    def _keep_weather_from_before_the_pool():
        return _swap(weather, "history_start", lambda data: None)

    def _grade_not_set_up_as_never_run():
        return _swap(collection, "_weather_off", lambda: None)

    PROVES.extend([
        (W.t_a_saved_response_parses_into_ended_days_only, _store_today_and_tomorrow,
         "today's half-day and tomorrow's forecast stored as days"),
        (W.t_a_unit_that_is_not_the_one_asked_for_is_refused,
         _trust_whatever_unit_arrives,
         "a Celsius figure stored under a Fahrenheit column"),
        (W.t_only_the_rounded_location_can_leave, _send_the_house,
         "a coordinate precise enough to name the house"),
        (W.t_the_documents_state_the_rounding_the_code_applies,
         _round_finer_than_the_docs_promise,
         "a privacy promise coarser than the rounding applied"),
        (W.t_the_archive_supersedes_and_the_forecast_fills_a_blank,
         _let_the_forecast_outrank_the_archive,
         "a forecast standing in for the archive's observation"),
        (W.t_the_day_is_the_pools_day, _take_the_hosts_date,
         "the host's date taken for the pool's"),
        (W.t_the_archive_is_asked_for_what_is_missing_and_what_may_be_revised,
         _forget_the_history,
         "a backfill that never asks for the history"),
        (W.t_a_run_from_saved_files_writes_the_pools_days_once,
         _keep_weather_from_before_the_pool,
         "weather stored for days before the pool existed"),
        (W.t_an_optional_source_nobody_set_up_is_not_broken,
         _grade_not_set_up_as_never_run,
         "an install that never opted in graded as broken"),
    ])


def _register_assistant():
    """Breakers for the assistant: what it sends, and who may ask."""
    from . import assistant as A
    from .. import assistant, access, render

    def _swap(obj, name, value):
        real = getattr(obj, name)
        setattr(obj, name, value)
        return lambda: setattr(obj, name, real)

    def _put_the_house_in_the_context():
        """Append the config wholesale, which is what "send a summary of the
        pool" becomes the first time somebody reaches for the easy version.

        THE WHOLE CONFIG, not the [site] table. Leaking only [site] made this
        proof depend on the install having one: against the shipped example
        config, where every site fact is commented out, it appended "SITE: {}"
        — a leak of nothing — and the proof reported the detector as failing
        to notice. It was the deploy image's config that exposed it, which is
        the environment the build gate actually runs in.
        """
        real = assistant.context
        def leaky(*a, **k):
            return real(*a, **k) + "\nCONFIG: " + repr(render.CFG)
        assistant.context = leaky
        return lambda: setattr(assistant, "context", real)

    def _ask_without_checking_anything():
        return _swap(assistant, "ask",
                     lambda q, cfg=None, timeout=None: ("sure", None))

    def _open_the_route_to_readers():
        real = dict(access.NEEDS)
        access.NEEDS["/api/ask"] = "view"
        def undo():
            access.NEEDS.clear()
            access.NEEDS.update(real)
        return undo

    def _hard_code_the_provider():
        return _swap(assistant, "DEFAULTS",
                     {k: v for k, v in assistant.DEFAULTS.items()
                      if k != "base_url"})

    def _one_sentence_for_every_status():
        """Put the message that shipped back: one line for all of them.

        "the provider answered N. Check the key and the model name." It was
        shown for a 429 caused by an exhausted credit balance, where the key
        and the model were both correct and neither could have produced that
        code. A detector that passes against this string is a detector that
        would have let the real defect through.
        """
        return _swap(assistant, "http_error",
                     lambda status, code=None:
                     f"the provider answered {status}. "
                     f"Check the key and the model name.")

    def _echo_the_providers_message():
        """Read error.message, which is the body rule this guards.

        The provider can quote the request back, and the request is this
        pool's volume, readings and doses. The shape allowlist is what stops
        it; this removes the allowlist.
        """
        import json as _json
        def leaky(e):
            try:
                err = (_json.loads(e.read().decode("utf-8", "replace"))
                       .get("error") or {})
            except Exception:                            # noqa: BLE001
                return None
            return err.get("code") or err.get("type") or err.get("message")
        return _swap(assistant, "_provider_code", leaky)

    PROVES.extend([
        (A.t_a_provider_error_names_what_the_reader_can_change,
         _one_sentence_for_every_status,
         "one sentence of advice for every provider status"),
        (A.t_a_provider_error_never_carries_the_body,
         _echo_the_providers_message,
         "the provider's message, and the request in it, reaching the page"),
        (A.t_the_context_carries_pool_chemistry_and_nothing_else,
         _put_the_house_in_the_context,
         "the house getting into what is sent to a provider"),
        (A.t_asking_refuses_before_it_spends_anything, _ask_without_checking_anything,
         "an assistant that spends without checking anything first"),
        (A.t_the_tab_is_private_and_the_route_is_gated, _open_the_route_to_readers,
         "the route opened to anybody who can read the private tabs"),
        (A.t_the_provider_is_configured_not_compiled_in, _hard_code_the_provider,
         "the endpoint stopping being a setting"),
    ])


def _register_charts():
    """Breakers for the trend charts' sources and time window."""
    from . import charts as G
    from .. import render

    def _swap(obj, name, value):
        real = getattr(obj, name)
        setattr(obj, name, value)
        return lambda: setattr(obj, name, real)

    def _drop_the_extra_sources():
        """Back to one secondary series, which is where by-hand went missing."""
        real = render.line_chart
        render.line_chart = lambda *a, **k: real(
            *a, **{kk: vv for kk, vv in k.items() if kk != "extra"})
        return lambda: setattr(render, "line_chart", real)

    def _offer_one_window():
        return _swap(render, "CHART_RANGES", [("all", "All", None)])

    def _let_an_empty_window_claim_there_is_nothing():
        """Stop recognising the chart's own empty output, so a window with no
        readings tells the reader their pool has never been measured."""
        real = render.ranged_chart
        def passthrough(build, default="all"):
            import datetime as _dt
            now = _dt.datetime.now()
            out = []
            for key, _t, delta in render.CHART_RANGES:
                svg = build(now - delta if delta else None) or ""
                out.append(f'<div class="rv" data-range="{key}"'
                           f'{"" if key == default else " hidden"}>{svg}</div>')
            return '<div class="ranged">' + "".join(out) + "</div>"
        render.ranged_chart = passthrough
        return lambda: setattr(render, "ranged_chart", real)

    def _give_every_chart_its_own_bar():
        """Put the window control back inside each chart, which let somebody
        put chlorine on a week and pH on a year — two charts drawn to be read
        against a shared x axis, showing different spans of time."""
        real = render.ranged_chart
        render.ranged_chart = lambda build, default="all": (
            render.range_bar(default) + real(build, default))
        return lambda: setattr(render, "ranged_chart", real)

    PROVES.extend([
        (G.t_the_control_is_one_per_section_not_one_per_chart,
         _give_every_chart_its_own_bar,
         "a window control per chart, so the stacked pair can disagree"),
        (G.t_every_source_is_drawn_with_its_own_mark, _drop_the_extra_sources,
         "a chart that draws only one secondary source"),
        (G.t_the_window_offers_every_span_and_shows_one,
         _let_an_empty_window_claim_there_is_nothing,
         "an empty window claiming the pool has never been measured"),
        (G.t_no_window_is_offered_that_the_declaration_does_not_name,
         _offer_one_window,
         "the declared spans reduced behind the control's back"),
    ])


def _register_photo():
    """Breakers for the photo tracer's camera metadata."""
    from . import photo as P
    from .. import pool_shape as ps

    def _swap(obj, name, value):
        real = getattr(obj, name)
        setattr(obj, name, value)
        return lambda: setattr(obj, name, real)

    def _stop_reading_the_maker_note():
        """Back to where production actually was: the basics, and no tilt."""
        return _swap(ps, "apple_acceleration", lambda mn: None)

    def _trust_the_maker_note():
        """Return a vector for anything at all, which is the failure that
        matters here — a wrong tilt skews every distance off the photograph,
        silently, where a missing one asks the reader for it."""
        return _swap(ps, "apple_acceleration", lambda mn: (0.0, -0.5, -0.86))

    def _read_the_roll_in_the_handsets_frame():
        """Ignore the orientation, which is what this did before.

        Every orientation resolves to the portrait frame again, so a landscape
        photograph comes back ninety degrees out.
        """
        real = ps.tilt_from_gravity
        ps.tilt_from_gravity = lambda gx, gy, gz, orientation=6: real(
            gx, gy, gz, orientation=6)
        return lambda: setattr(ps, "tilt_from_gravity", real)

    def _read_metadata_off_the_conversion():
        """Make the upload itself unreadable, so only a derivative is left.

        Pillow is the one reader, so blanking it for the upload leaves only
        the converted copy, which carries nothing through the conversion.
        """
        real_p = ps._exif_via_pillow
        ps._exif_via_pillow = lambda path: ({} if path.endswith("in.bin")
                                            else real_p(path))

        def undo():
            ps._exif_via_pillow = real_p
        return undo

    def _lose_the_size_again():
        """Reinstate `getexif() or {}`, which cost a photograph without EXIF
        its own width."""
        real = ps._exif_via_pillow
        ps._exif_via_pillow = lambda path: (real(path) if _has_exif(path) else {})
        return lambda: setattr(ps, "_exif_via_pillow", real)

    def _has_exif(path):
        try:
            from PIL import Image
            with Image.open(path) as im:
                return bool(im.getexif())
        except Exception:
            return False

    PROVES.extend([
        (P.t_the_camera_tilt_is_read_without_a_host_binary,
         _stop_reading_the_maker_note,
         "a server that cannot read the camera tilt"),
        (P.t_a_hostile_maker_note_is_refused_not_guessed, _trust_the_maker_note,
         "a parser that returns a tilt for bytes it did not understand"),
        (P.t_the_camera_fields_are_read_from_the_original,
         _read_metadata_off_the_conversion,
         "the camera fields read off a copy that carries none"),
        (P.t_the_roll_is_measured_in_the_pictures_axes,
         _read_the_roll_in_the_handsets_frame,
         "the roll read in the handset's frame instead of the picture's"),
        (P.t_a_landscape_photo_resolves_to_a_ground_plane,
         _read_the_roll_in_the_handsets_frame,
         "a landscape photo whose ground plane will not solve"),
        (P.t_a_photo_with_no_maker_note_degrades_rather_than_breaks,
         _lose_the_size_again,
         "a photograph without metadata losing its own width"),
    ])


def _register_chrome():
    """Breakers for the page chrome: the masthead, the tab bar, the stylesheet.

    Every one of these puts back a defect that was actually in this working
    tree an hour ago, which is the only kind of breaker worth having: a
    detector proves it fires against the thing it was written for.
    """
    from . import chrome as K, a11y as A
    from .. import render, info, brand

    def _swap(obj, name, value):
        real = getattr(obj, name)
        setattr(obj, name, value)
        return lambda: setattr(obj, name, real)

    def _rename_a_tab_behind_the_documents_back():
        """Change the live tuple and leave the prose saying what it used to.

        This is how documentation actually goes wrong: nobody edits the
        document, somebody edits the code, and the two drift with nothing
        breaking. README carried "seven tabs" for a while after there were
        nine, and the review harness told reviewers to check all seven.
        """
        return _swap(render, "PUBLIC_TABS",
                     tuple("renamed" if t == "volume" else t
                           for t in render.PUBLIC_TABS))

    def _stop_writing_the_default():
        return _swap(render, "set_default_tab", lambda page, tab: page)

    def _stop_ordering():
        return _swap(render, "order_tabs", lambda page, order: page)

    def _lose_the_divider():
        # The group then starts at the first button, so no rule is drawn --
        # right for the public build and wrong for the authenticated one.
        return _swap(render, "TAB_GROUP_START", "home")

    def _put_the_literal_fallback_back():
        return _swap(render, "TEMPLATE", render.TEMPLATE.replace(
            "show(location.hash.slice(1) || FIRST, false);",
            "show(location.hash.slice(1) || 'home', false);"))

    def _unclassify_the_landing_page():
        return _swap(render, "PUBLIC_TABS",
                     tuple(t for t in render.PUBLIC_TABS if t != "info"))

    def _publish_the_verdict():
        return _doctored_site(lambda name, page: (
            page.replace("</header>", '<span class="grade ok">OK</span></header>')
            if name == "index.html" else page))

    def _wear_an_undefined_class():
        return _doctored_site(lambda name, page: page.replace(
            '<main id="main">', '<main id="main"><p class="nosuchrule">x</p>', 1))

    def _unscope_the_diagram_rules():
        return _doctored_site(lambda name, page: page.replace("svg .lbl{", ".lbl{"))

    def _describe_only_the_chemistry():
        """The defect, exactly: the landing page keeps one purpose of three.

        This is what the page shipped with, and what the masthead shipped with
        before that -- the same cut made twice, a week apart, because the three
        were prose rather than a list.
        """
        return _swap(info, "PURPOSE", [info.PURPOSE[1]])

    def _name_a_figure_that_is_not_there():
        return _swap(info, "FIGURES", list(info.FIGURES) + [
            ("no-such-card.png", "Ghost", None, "a" * 50, "a caption")])

    def _redraw_the_favicon_by_hand():
        return _swap(render, "_favicon_href",
                     lambda: "data:image/svg+xml," + brand.favicon_svg())

    def _drop_the_privacy_link():
        """The footer losing a link to one of the three statements -- here the
        one an anonymous visitor most needs to reach before signing in."""
        from .. import policies
        real = policies.footer_links
        return _swap(policies, "footer_links", lambda: real().rsplit(" · ", 1)[0])

    PROVES.extend([
        (A.t_no_two_elements_answer_to_the_same_id, _drop_the_figures_id_prefix,
         "one drawing shown twice under a single set of ids"),
        (K.t_the_site_document_states_the_tabs_the_code_has,
         _rename_a_tab_behind_the_documents_back,
         "a document still printing a tab list the code has moved on from"),
        (K.t_the_default_tab_is_written_not_inherited, _stop_writing_the_default,
         "a build that takes the markup's word for which tab opens"),
        (K.t_the_nav_order_is_data_and_disagreement_stops_the_build, _stop_ordering,
         "a nav laid out in whatever order the template happened to hold"),
        (K.t_the_group_divider_follows_the_order_it_divides, _lose_the_divider,
         "the divider between the two groups going missing"),
        (K.t_the_script_takes_its_default_from_the_page,
         _put_the_literal_fallback_back,
         "the tab router naming a tab as a literal again"),
        (K.t_the_two_builds_open_where_they_were_told_to,
         _unclassify_the_landing_page,
         "the landing page losing its public classification"),
        (K.t_the_public_masthead_does_not_report_on_this_pool,
         _publish_the_verdict,
         "this pool's verdict back on the anonymous page"),
        (K.t_the_favicon_is_one_attribute, _redraw_the_favicon_by_hand,
         "a favicon URL whose quotes end the attribute early"),
        (K.t_the_policy_links_land_on_their_sections, _drop_the_privacy_link,
         "a footer that no longer links to the privacy statement"),
        (K.t_a_class_the_page_wears_has_a_rule, _wear_an_undefined_class,
         "a component asking for styling that does not exist"),
        (K.t_a_drawing_does_not_style_the_page_around_it,
         _unscope_the_diagram_rules,
         "a diagram's class rules applying to the whole document"),
        (K.t_the_page_and_the_masthead_describe_the_same_product,
         _describe_only_the_chemistry,
         "a landing page that names one purpose of three"),
        (K.t_every_figure_the_landing_page_names_exists,
         _name_a_figure_that_is_not_there,
         "a caption describing a picture that is not there"),
    ])


_register_collection()
def _let_a_restart_clear_the_interlocks():
    """Stop persisting the Guard, which is how the agent shipped.

    BEHAVIOUR, not source: the detector builds a second Guard over the same
    path and asks what it refuses, so patching inspect.getsource is inert.
    This is the exact state the product was in — STATE_DIR created at startup
    and never written to — so the breaker is the defect, not a caricature of
    it.
    """
    from .. import agent
    real = agent.Guard._save
    agent.Guard._save = lambda self: None
    return lambda: setattr(agent.Guard, "_save", real)


def _make_unreadable_state_fatal():
    """Let a corrupt state file propagate, taking the sampler down with it.

    The agent is what reads the panel. Protecting a cooldown by refusing to
    start trades the pool's only sampler for it, which is the wrong way round.
    """
    from .. import agent
    real = agent.Guard._load

    def strict(self):
        import json as _json
        try:
            f = open(self.path, encoding="utf-8")
        except FileNotFoundError:
            return
        with f:
            saved = _json.load(f)                    # raises on a corrupt file
        self.done = saved.get("done") or {}
    agent.Guard._load = strict
    return lambda: setattr(agent.Guard, "_load", real)


def _make_an_unwritable_state_fatal():
    """Let a failed write fail the command that already ran.

    By the time _save() is reached the panel has been told. Reporting that as
    a failed command is a lie about physical state, which is the one thing the
    control path must not do.
    """
    from .. import agent
    real = agent.Guard._save

    def strict(self):
        import json as _json
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(self.path, "w", encoding="utf-8") as f:
            _json.dump({"done": self.done, "last": self.last,
                        "recent": self.recent}, f)
    agent.Guard._save = strict
    return lambda: setattr(agent.Guard, "_save", real)


def _put_the_lab_s_words_back_into_innerHTML():
    """Restore the concatenation that shipped.

    SOURCE, because this detector reads render.TEMPLATE — the page script is
    a string, so the string is the thing under test and patching it is the
    honest break. This is the exact line that was there.
    """
    from .. import render
    real = render.TEMPLATE
    broken = real.replace(
        "d.appendChild(document.createTextNode(' ' + x.message + ' '));",
        "d.innerHTML = d.innerHTML + ' ' + x.message + ' ';", 1)
    if broken == real:
        return lambda: None
    render.TEMPLATE = broken
    return lambda: setattr(render, "TEMPLATE", real)


def _let_the_server_stop_reporting_vendor_text():
    """Make the message a fixed string, so the threat model check measures
    nothing. If this does not go red, that detector is decoration."""
    return _break_source_claim("server", "out[-1].strip()", '"ran"')


def _stop_counting_a_source_that_never_ran():
    """Put the attention set back to what both copies of it said."""
    from .. import collection
    real = collection.NEEDS_ATTENTION
    collection.NEEDS_ATTENTION = ("failed", "late")
    return lambda: setattr(collection, "NEEDS_ATTENTION", real)


def _grade_a_skip_as_working():
    """Return the green pill for a skip, which is what _state did."""
    from .. import collection
    real = collection._state

    def lenient(row, sched, did=None):
        state, text = real(row, sched, did)
        return ("ok", text) if state == "skipped" else (state, text)
    collection._state = lenient
    return lambda: setattr(collection, "_state", real)


def _measure_lateness_from_the_last_attempt():
    """Judge freshness on any row, skip or not — the forty-hour blindness."""
    from .. import collection
    real = collection._state

    def from_any_attempt(row, sched, did=None):
        return real(row, sched, row if did is None else row)
    collection._state = from_any_attempt
    return lambda: setattr(collection, "_state", real)


def _blank_every_triple_quoted_run_again():
    """Put back the regex that could not tell a docstring from TEMPLATE.

    BEHAVIOUR, not source: the detector CALLS _code_only, so patching
    inspect.getsource is inert. This is verbatim what the function did.
    """
    import re as _re
    from .. import seams
    real = seams._code_only

    def blind(text):
        def blank(m):
            return _re.sub(r"[^\n]", " ", m.group(0))
        body = _re.sub(r'"""(?:.|\n)*?"""', blank, text)
        body = _re.sub(r"'''(?:.|\n)*?'''", blank, body)
        out = []
        for line in body.split("\n"):
            out.append("" if line.lstrip().startswith("#")
                       else line.split("  # ")[0])
        return "\n".join(out)
    seams._code_only = blind
    return lambda: setattr(seams, "_code_only", real)


def _put_a_backtick_back_inside_the_heredoc():
    """Reinstate the seventh instance, in the place it actually occurred.

    SOURCE, on disk and restored: the detector reads deploy/*.sh off the
    filesystem, so the file is the thing under test. This is the exact text
    that shipped from 2026-09-26 and printed three "command not found" lines
    on a real deploy ten days later.
    """
    return _break_source_file(
        "deploy/bootstrap-server.sh",
        '"""KEY: value names',
        '"""`KEY: value` names')


def _put_the_startlimit_keys_back_in_service():
    """Exactly where they were, where systemd ignores them."""
    return _break_source_file(
        "deploy/poolhound-agent.service",
        "Restart=always\nRestartSec=10\n",
        "Restart=always\nRestartSec=10\nStartLimitIntervalSec=300\n")


def _order_the_agent_behind_the_target_that_wants_it():
    """The shape that produced the cycle, in our own unit this time.

    aqualinkd's bug was `After=multi-user.target` on a unit that is
    `WantedBy=multi-user.target`. Writing it here is the same mistake and must
    be caught here.
    """
    return _break_source_file(
        "deploy/poolhound-agent.service",
        "After=network-online.target\n",
        "After=network-online.target multi-user.target\n")


def _ignore_the_rate_unit():
    """Treat every rate as per-gallon, which is the defect the unit prevents.

    BEHAVIOUR, not source: the detector CALLS refill_cost. A field labelled
    "rate per gallon" with a bill's per-CCF figure typed into it is wrong by
    748x, and this is that code.
    """
    from .. import pool_shape
    real = pool_shape.refill_cost
    pool_shape.refill_cost = lambda gallons, rate, unit="gal": (
        None if not (float(gallons or 0) > 0) else float(gallons) * float(rate or 0))
    return lambda: setattr(pool_shape, "refill_cost", real)


def _retype_the_ccf_conversion():
    """Hardcode 748 in the page script instead of exporting it.

    SOURCE, because the detector reads render.TEMPLATE -- the page script is a
    string, so the string is the thing under test.
    """
    from .. import render
    real = render.TEMPLATE
    marker = "var UNITS = [];"
    if marker not in real:
        return lambda: None
    render.TEMPLATE = real.replace(
        marker, "var UNITS = [{key:'ccf',label:'per CCF',gallons:748}];", 1)
    return lambda: setattr(render, "TEMPLATE", real)


def _ping_the_watchdog_on_a_timer():
    """Make the ping prove a thread ran, which is the worthless version.

    BEHAVIOUR: link_age() is what the detector reads, so a version that always
    answers "fresh" is exactly the watchdog that kept a DNS-stuck agent alive
    for eight minutes.
    """
    from .. import agent
    real = agent.link_age
    agent.link_age = lambda: 0.0
    return lambda: setattr(agent, "link_age", real)


def _let_the_stale_threshold_catch_a_quiet_night():
    """Drop LINK_STALE_S below a healthy gap, so an idle pool looks dead."""
    from .. import agent
    real = agent.LINK_STALE_S
    agent.LINK_STALE_S = 60
    return lambda: setattr(agent, "LINK_STALE_S", real)


def _make_sd_notify_raise():
    """Let a failed notification reach the caller.

    The agent pings from a thread in the control path; an exception there is a
    watchdog taking down the pool's only sampler by failing to report on it.
    """
    from .. import agent
    real = agent.sd_notify

    def strict(state):
        addr = os.environ.get("NOTIFY_SOCKET")
        if not addr:
            raise RuntimeError("no NOTIFY_SOCKET")
        import socket as _s
        with _s.socket(_s.AF_UNIX, _s.SOCK_DGRAM) as k:
            k.connect(addr)
            k.sendall(state.encode())
        return True
    agent.sd_notify = strict
    return lambda: setattr(agent, "sd_notify", real)


def _block_the_notify_socket_in_the_sandbox():
    """Take AF_UNIX back out of RestrictAddressFamilies.

    This is the unit exactly as it was first deployed: WatchdogSec set, the
    notify socket forbidden, and the agent killed every two minutes for a
    silence it could do nothing about.
    """
    return _break_source_file(
        "deploy/poolhound-agent.service",
        "RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX",
        "RestrictAddressFamilies=AF_INET AF_INET6")


def _drop_notifyaccess_from_the_unit():
    """Ship WatchdogSec without NotifyAccess, which is the reboot loop.

    NotifyAccess defaults to `none` for every Type but notify, so WATCHDOG=1
    is received and discarded while systemd kills the agent every WatchdogSec
    for never having pinged.
    """
    return _break_source_file("deploy/poolhound-agent.service",
                              "NotifyAccess=main\n", "")


def _register_agent_watchdog():
    """Breakers for the agent's systemd watchdog.

    NOT _register_watchdog: that name is already taken by the breakers for
    bin/watch's own durability, and defining it twice silently replaced the
    first -- so two lowsev detectors quietly lost their breakers. The gate
    caught it, which is the gate working.
    """
    from . import agent as A
    PROVES.extend([
        (A.t_the_watchdog_ping_means_the_link_is_alive,
         _ping_the_watchdog_on_a_timer,
         "a watchdog ping that proves a thread ran and nothing else"),
        (A.t_the_watchdog_ping_means_the_link_is_alive,
         _let_the_stale_threshold_catch_a_quiet_night,
         "a staleness threshold an idle pool would trip"),
        (A.t_notifying_systemd_never_takes_the_agent_down,
         _make_sd_notify_raise,
         "a failed notification raising into the control path"),
        (A.t_the_unit_and_the_agent_agree_about_the_watchdog,
         _drop_notifyaccess_from_the_unit,
         "WatchdogSec shipped without NotifyAccess, which kills a healthy agent"),
        (A.t_the_unit_and_the_agent_agree_about_the_watchdog,
         _block_the_notify_socket_in_the_sandbox,
         "a sandbox that forbids the socket the watchdog ping needs"),
    ])


def _register_refill():
    from . import photo as P
    PROVES.extend([
        (P.t_a_refill_cost_reads_the_bill_the_way_it_is_written,
         _ignore_the_rate_unit,
         "a per-CCF bill figure costed as though it were per gallon"),
        (P.t_the_page_gets_the_rate_units_from_the_one_place_that_defines_them,
         _retype_the_ccf_conversion,
         "the CCF conversion retyped in the page script"),
    ])


def _register_heredocs():
    from . import gates as G
    PROVES.extend([
        (G.t_a_systemd_unit_says_what_it_means,
         _put_the_startlimit_keys_back_in_service,
         "a [Unit] key in [Service], which systemd ignores"),
        (G.t_a_systemd_unit_says_what_it_means,
         _order_the_agent_behind_the_target_that_wants_it,
         "a unit ordered after the target that wants it"),
    ])
    PROVES.append(
        (G.t_no_heredoc_runs_the_deploy_on_the_wrong_machine,
         _put_a_backtick_back_inside_the_heredoc,
         "a heredoc running commands on the machine launching the deploy"))


def _register_seam_visibility():
    PROVES.append(
        (t_the_seam_gate_can_see_the_page_script,
         _blank_every_triple_quoted_run_again,
         "the gate blind to every triple-quoted string again"))


def _register_collection_states():
    from . import collection as C
    PROVES.extend([
        (C.t_a_source_that_never_ran_is_not_a_source_that_is_fine,
         _stop_counting_a_source_that_never_ran,
         "a source that has never run counted as fine again"),
        (C.t_a_skip_is_not_a_success, _grade_a_skip_as_working,
         "a skipped run wearing the green 'working' pill again"),
        (C.t_a_wall_of_skips_is_not_freshness,
         _measure_lateness_from_the_last_attempt,
         "a wall of skips holding the staleness clock fresh again"),
    ])


def _register_refresh():
    from . import collection as C
    PROVES.extend([
        (C.t_what_a_lab_said_is_never_markup,
         _put_the_lab_s_words_back_into_innerHTML,
         "a lab's error text concatenated into innerHTML again"),
        (C.t_the_message_the_page_shows_is_the_one_a_lab_can_write,
         _let_the_server_stop_reporting_vendor_text,
         "the page no longer showing the collector's own output"),
    ])


def _register_agent():
    from . import agent as A
    PROVES.extend([
        (A.t_an_interlock_survives_the_agent_restarting,
         _let_a_restart_clear_the_interlocks,
         "a deploy restart clearing the gas heater's cooldown again"),
        (A.t_the_agent_still_starts_when_its_state_is_unreadable,
         _make_unreadable_state_fatal,
         "a corrupt state file stopping the pool's only sampler"),
        (A.t_the_agent_still_starts_when_its_state_is_unreadable,
         _make_an_unwritable_state_fatal,
         "a failed write reported as a failed command"),
    ])


_register_headers()
_register_lowsev()
_register_mail()
_register_backup()
_register_identity()
_register_photo_bomb()
_register_agent()
_register_refresh()
_register_collection_states()
_register_watchdog()
_register_chrome()
_register_photo()
_register_charts()
_register_assistant()
_register_catalogue()
_register_weather()


# THE DETECTORS THAT DO NOT YET DECLARE A BREAKER, named.
#
# The mechanism reached two of seventy-three when CLAUDE.md claimed it reached
# every one. Widening it found thirty in the checks/* modules with no declared
# breaker — and writing thirty perfunctory breakers to turn the number green
# would be the same dishonesty in the other direction.
#
# So the backlog is written down and may only SHRINK: a detector added without
# a breaker fails immediately, and one removed from this set can never come
# back. That is the pattern the section-icon ceiling already uses, and it is
# the truthful version of "every detector proves it fires" until the set is
# empty.
UNPROVEN_TODAY = {
    "checks.a11y.t_charts_are_not_announced_as_their_own_tick_labels",
    "checks.a11y.t_control_names_come_from_the_device_vocabulary",
    "checks.a11y.t_section_icon_fallback_is_a_measured_number",
    "checks.a11y.t_status_messages_and_tabs_are_wired",
    "checks.a11y.t_the_attention_dot_is_not_colour_alone",
    "checks.gates.t_role_ui_selectors_name_real_elements",
    "checks.gates.t_the_collector_roster_is_declared_by_cron",
    "checks.gates.t_the_public_routes_are_not_gated",
    "checks.gates.t_the_suite_notices_itself_shrinking",
    "checks.gates.t_the_tab_dots_are_inventoried",
    "checks.lowsev.t_a_dead_link_is_noticed_in_seconds",
    "checks.lowsev.t_a_partial_resubmit_keeps_what_it_did_not_mention",
    "checks.lowsev.t_a_sentinel_is_not_a_measurement",
    "checks.lowsev.t_never_configured_is_not_broken",
    "checks.lowsev.t_one_pending_window",
    "checks.lowsev.t_rows_honours_the_parameters_it_reports",
    "checks.lowsev.t_the_agent_token_fingerprint_has_a_caller",
    "checks.lowsev.t_the_command_log_pairs_its_durable_rows",
    "checks.render_data.t_a_dose_is_addressable_by_id_everywhere_it_is_written",
    "checks.render_data.t_a_hand_entered_reading_does_not_break_the_render",
    "checks.vault.t_a_correction_is_held_to_the_readings_range",
    "checks.vault.t_a_write_handler_always_answers",
    "checks.vault.t_agent_token_is_inside_the_isolation",
    "checks.vault.t_agent_token_separates_absent_from_unreachable",
    "checks.vault.t_credential_file_is_the_key_the_readers_use",
    "checks.vault.t_ids_are_backfilled_not_invented_twice",
    "checks.vault.t_two_doses_in_one_minute_stay_editable",
    "checks.vault.t_vault_accepts_the_re_entry_it_instructs",
    "checks.vault.t_vault_put_keeps_a_password_it_is_not_given",
}


def t_every_detector_proves_it_fires():
    """Each detector is pointed at the defect it exists to catch, and must fail.

    THIS IS THE GATE THE OTHER GATES NEEDED. Nine checks in this project have
    passed while measuring nothing, and each was found by accident, usually
    while something else was being fixed. A green line is evidence only if the
    same code can be shown to go red.

    Run by breaking the world, calling the detector, and asserting it appended
    a failure — then putting the world back and discarding the failure it was
    asked to produce, so a proof never fails the run it is proving.
    """
    print("\n  detectors — each one proves it fires")
    for detector, breaker, what in PROVES:
        before, skips_before = len(FAILURES), len(SKIPPED)
        # A BREAKER IS NOT ALLOWED TO END THE RUN. It used to be called outside
        # this guard, so one that raised took the whole suite with it and
        # nothing after it ran at all -- including the other eleven checks/*
        # modules. MEASURED: _merge_only_on_first_install opened a deploy
        # script that is not in the image, and the resulting FileNotFoundError
        # failed every image build for four days at the Dockerfile's own gate.
        # A proof that cannot run is reported, loudly, in its own line; it is
        # not a reason to stop asking the remaining questions.
        try:
            undo = breaker()
        except Exception as e:                  # noqa: BLE001
            check(f"proof: {detector.__name__} has a breaker that runs "
                  f"({type(e).__name__}: {e})", False, True)
            continue
        # None means the breaker has said it cannot break THIS tree -- the
        # input is not here. Distinct from a breaker that ran and changed
        # nothing, which is the failure the loop below reports.
        if undo is None:
            skipped(f"proof: {detector.__name__} notices {what}",
                    "the breaker has nothing to break in this tree")
            continue
        try:
            # Silenced: the detector prints its own ok/FAIL lines, and a proof
            # that prints a FAIL it deliberately caused makes a green run look
            # red to anybody reading the log.
            import contextlib, io
            fired = False
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    detector()
                except Exception:               # noqa: BLE001
                    # Raising IS noticing — a detector that blows up on a
                    # broken world has detected it, even if ungracefully. It
                    # counts, and the suite carries on rather than dying at the
                    # proof. (A detector that raises is still worth tidying:
                    # this caught one indexing rows()[0] on an empty list.)
                    fired = True
            fired = fired or len(FAILURES) > before
            # A DETECTOR THAT COULD NOT RUN HAS NOT DECLINED TO FIRE. In the
            # deploy image there are no rendered pages, no README and no
            # deploy scripts, so five detectors here had nothing to look at —
            # and their proofs reported "did not notice", which reads as a
            # broken gate rather than an absent input. It is the same
            # distinction the runner now keeps everywhere else.
            unanswerable = len(SKIPPED) > skips_before
        finally:
            undo()
            del FAILURES[before:]          # the failure was requested, not real
            del SKIPPED[skips_before:]
        if unanswerable and not fired:
            skipped(f"proof: {detector.__name__} notices {what}",
                    "the detector has nothing to look at in this tree")
            continue
        check(f"{detector.__name__} notices {what}", fired, True)


# The scan below must never again be satisfied by finding nothing. On
# 2026-12-10 it was: the case modules had moved from poolhound/checks_*.py to
# poolhound/checks/*.py, the scan still asked for the old names, and it printed
# "(0 in the named backlog)" and passed for every new detector anybody wrote.
# These floors are well under today's counts (40-odd modules, 500-odd cases)
# and far above zero, so a scan that has lost its directory says so.
SCAN_FLOOR_MODULES = 20
SCAN_FLOOR_DETECTORS = 200


def _detectors_without_breakers():
    """(unproven names, modules scanned, detectors seen) over every checks/*.py.

    PROVES is a registry other modules extend, so a detector there declares
    its breaker the same way. Cases in selftest.py itself are exempt for now
    and NAMED as such rather than quietly uncounted: that file predates this
    mechanism by seventy cases, and an exemption somebody can see is a
    different thing from a gap nobody measured.
    """
    import importlib, pkgutil
    from .. import checks as _checks_pkg
    unproven, modules, seen = [], 0, 0
    # IMPORT EVERY CASE MODULE BEFORE READING PROVES. Many modules register
    # their breakers as they are imported, so a `proven` set taken first knew
    # only what happened to be imported already: run alone, this reported 157
    # detectors without a breaker where the full suite, which has imported
    # everything, reported 29. An answer that depends on what ran before it is
    # not an answer.
    mods = [importlib.import_module(f"poolhound.checks.{m.name}")
            for m in sorted(pkgutil.iter_modules(_checks_pkg.__path__),
                            key=lambda x: x.name)
            if not m.ispkg]
    proven = {d for d, _, _ in PROVES}
    for mod in mods:
        m_name = mod.__name__.rsplit(".", 1)[1]
        modules += 1
        for k, v in vars(mod).items():
            if not (k.startswith("t_") and callable(v)
                    and getattr(v, "__module__", None) == mod.__name__):
                continue
            seen += 1
            if (k != "t_every_detector_proves_it_fires"
                    and v not in proven
                    and not getattr(v, "_no_breaker_because", None)):
                unproven.append(f"checks.{m_name}.{k}")
    return unproven, modules, seen


def t_no_detector_arrives_without_a_breaker():
    """Every detector in every checks/*.py declares its breaker, or is named.

    This walked globals() once, so it covered the two detectors in this file
    and said nothing about the other seventy-one while CLAUDE.md claimed
    "every detector proves it fires". Widened, it then went blind a second
    time when the case modules moved into poolhound/checks/ and the scan kept
    asking for poolhound/checks_*.py -- zero modules, zero detectors, green.

    The backlog (UNPROVEN_TODAY) may only shrink: a detector added without a
    breaker fails here at once, and a name that has gained a breaker must
    leave the set, so the set stays a true list rather than decoration.
    """
    print("\n  detectors — none arrives without a breaker")
    unproven, modules, seen = _detectors_without_breakers()
    check(f"the scan reached the case modules ({modules} modules, {seen} detectors)",
          modules >= SCAN_FLOOR_MODULES and seen >= SCAN_FLOOR_DETECTORS, True)
    fresh = sorted(set(unproven) - UNPROVEN_TODAY)
    check(f"no NEW detector arrives without a breaker "
          f"({len(unproven)} in the named backlog)", fresh, [])
    stale = sorted(UNPROVEN_TODAY - set(unproven))
    check("every name in the backlog is still a detector without a breaker "
          "(one that gained a breaker, or went, leaves the set)", stale, [])


def _add_a_detector_with_no_breaker():
    """A new case in a checks/ module, declaring nothing -- the defect itself."""
    from . import a11y as _target
    def t_a_detector_nobody_proved():
        check("this checks nothing at all", True, True)
    t_a_detector_nobody_proved.__module__ = _target.__name__
    _target.t_a_detector_nobody_proved = t_a_detector_nobody_proved
    def undo():
        del _target.t_a_detector_nobody_proved
    return undo


def _lose_the_case_modules_again():
    """The scan asks for a directory that holds nothing, as it did for months."""
    global _detectors_without_breakers
    real = _detectors_without_breakers
    _detectors_without_breakers = lambda: ([], 0, 0)
    def undo():
        global _detectors_without_breakers
        _detectors_without_breakers = real
    return undo


def _register_breaker_backlog():
    PROVES.extend([
        (t_no_detector_arrives_without_a_breaker,
         _add_a_detector_with_no_breaker,
         "a new detector with no breaker"),
        (t_no_detector_arrives_without_a_breaker,
         _lose_the_case_modules_again,
         "a scan that finds no case modules at all"),
    ])


_register_breaker_backlog()


def t_the_seam_gate_can_see_the_page_script():
    """The gate must look at the code, not only at a third of it.

    MEASURED. _code_only blanked every triple-quoted run in the file, so the
    gate was blind to 59.2% of the package: 78% of render.py, 99.5% of
    style.py. render.TEMPLATE is a \"\"\" string carrying the whole page script
    and its JSON catalogue, so every fact the BROWSER holds was invisible —
    while seams.py's own docstring names "five call sites ... plus a sixth in
    the page script" as a reason this file exists. The gate could not have
    found the copy it was written for.

    It found three the moment it could look: the series palette, retyped as
    JS fallbacks in render.TEMPLATE, in the one place bin/contrast cannot
    measure and a screenshot cannot show.

    A docstring is a bare string EXPRESSION; TEMPLATE is a string ASSIGNED to
    a name, and the parser knows the difference.
    """
    from .. import seams, render
    print("\n  seams — the gate can see inside the page script")

    src = (
        'MARKER_ASSIGNED = """\n'
        'the series palette #2a78d6 lives here\n'
        '"""\n'
        'def f():\n'
        '    """A docstring naming #2a78d6, which is prose."""\n'
        '    return 1  # a trailing comment naming #2a78d6\n'
    )
    seen = seams._code_only(src)
    check("an assigned triple-quoted string stays visible",
          "#2a78d6" in seen.split("def f()")[0], True)
    check("a docstring is blanked", seen.count("#2a78d6"), 1)
    check("and so is a trailing comment",
          "trailing comment" in seen, False)

    # OFFSETS, which is the whole reason it blanks rather than deletes.
    check("the text keeps its length", len(seen), len(src))
    check("and its line count", seen.count("\n"), src.count("\n"))

    # ast reports columns in UTF-8 BYTES and tokenize in CHARACTERS; a line
    # with an em dash disagreed and the file came out longer than it went in.
    uni = 'X = """keep — this"""\ndef g():\n    """drop — that"""\n'
    got = seams._code_only(uni)
    check("a non-ASCII line does not shift the offsets", len(got), len(uni))

    # AND THE REAL FILE, not just a fixture. The page script is in
    # poolhound/page/template.html now, which the gate reads as render.py.
    vis = "".join(body for _, label, body in seams.texts(config.root())
                  if label == "page/template.html")
    check("render.py's page script is visible to the gate",
          "getElementById" in vis, True)


def _move_the_container_to_another_timezone():
    """Point the Dockerfile's TZ somewhere other than the pool.

    The honest break: a container running on a different offset is not a
    cosmetic difference. best_lab() would weigh a Leslie's local date against
    a WaterGuru UTC instant in the wrong frame and could quote a stale
    alkalinity with nothing on screen looking wrong.

    On disk, because the detector reads the file; None when deploy/ is not in
    this tree, which is the rule that cost four days of image builds.

    The zone is read from config rather than typed, because typing it here
    made this breaker the second copy and the detector it proves caught that
    immediately — which is the gate working on the file written to test it.
    """
    return _break_source_file("deploy/Dockerfile",
                              f"TZ={config.DEPLOY_TZ}", "TZ=Etc/UTC")


def _register_deploy_timezone():
    from . import gates as G
    PROVES.append(
        (G.t_the_deployment_pins_the_pools_timezone,
         _move_the_container_to_another_timezone,
         "a container pinned to a zone the pool is not in"))


def _grade_a_stale_server_green():
    """Demote "behind origin/main" from a failure to a warning.

    The honest break: this is --check as it was on 2026-09-28, printing a line
    about the drift — or not — and exiting 0 over a server three commits behind.
    """
    return _break_source_file(
        "deploy/rev-freshness.sh",
        'behind*)  fail "BEHIND — $WHAT ($short) is ${r#behind } commit(s) behind origin/main',
        'behind*)  warn "BEHIND — $WHAT ($short) is ${r#behind } commit(s) behind origin/main')


def _hand_the_revision_to_git_unvalidated():
    """Accept anything as a hash, so a string read off the server reaches git."""
    return _break_source_file("deploy/rev-freshness.sh",
                              "re_hex='^([0-9a-f]{7,40})(-dirty)?$'",
                              "re_hex='^(.+)()$'")


def _register_deploy_freshness():
    from . import gates as G
    PROVES.extend([
        (G.t_a_deployed_revision_is_graded_against_main,
         _grade_a_stale_server_green,
         "a server behind origin/main graded as current"),
        (G.t_a_deployed_revision_is_graded_against_main,
         _hand_the_revision_to_git_unvalidated,
         "a REVISION off the server handed to git unvalidated"),
    ])


def _pin_the_demo_pool_ahead_of_the_clock():
    """Put the demo pool's clock a day into the future.

    The honest break: every freshness panel in every screenshot grades the
    generator instead of the pool, and the landing page's Home card carries
    two red "a clock is wrong somewhere" advisories — which is what it did.

    A DAY AHEAD, not the original `NOW = _PIN`. The defect was that 14:12 today
    is in the future until 14:12, so restoring it literally would give a
    breaker that breaks before lunch and passes after it: the detector would
    read green every afternoon while proving nothing, which is the same trap
    the detector itself exists to close.
    """
    return _break_source_file(
        "bin/demo-data",
        "NOW = _PIN if _PIN <= dt.datetime.now() else _PIN - dt.timedelta(days=1)",
        "NOW = _PIN + dt.timedelta(days=1)")


def _register_demo_clock():
    from . import gates as G
    PROVES.append(
        (G.t_the_demo_pool_is_never_dated_in_the_future,
         _pin_the_demo_pool_ahead_of_the_clock,
         "a demo pool stamped after the clock that reads it"))


# ------------------------------------------------- the switch log, whose cases
#                                                   mostly assert an ABSENCE
#
# Four of these assert that nothing was emitted — no event from a blank
# reading, none from a re-pushed row, none from a circuit the panel does not
# report. A function that returned [] for every input on earth would pass all
# four, which is precisely the shape the proof mechanism exists to catch, so
# each one names the edit that must break it.
def _read_a_blank_reading_as_off():
    """Treat an absent reading as a reported "off".

    The honest break: every gap in the sample record grows a switch-off at the
    start of it and a switch-on at the end, and the log fills with switching
    that never happened at the one time the pool was least observed.
    """
    return _break_live_code(
        "poolhound/switchlog.py",
        "poolhound.switchlog",
        'if a not in ("0", "1") or b not in ("0", "1") or a == b:',
        "if a == b:")


def _walk_the_samples_in_file_order():
    """Stop sorting the samples before walking them.

    The honest break: the agent re-pushes after a reconnect, so an older row
    lands after a newer one, and every circuit that changed in between reads
    as having changed twice — once forwards and once back. A no-op key rather
    than a deleted line, because `sort` is stable and that is what reading the
    file in order actually means.
    """
    return _break_live_code("poolhound/switchlog.py",
        "poolhound.switchlog",
                              'rows.sort(key=lambda r: _at(r["ts"]))',
                              "rows.sort(key=lambda r: 0)")


def _skip_the_unreported_circuits_by_name():
    """Fall back to the device id when SWITCHES gives no column.

    The honest break: Aux_4 and Aux_5 are declared with `column: None` because
    the panel reports nothing about them. Invent a column and the derivation
    reads a field that is never present — silently, as "" on every row, so the
    log says those circuits have never once been touched.
    """
    return _break_live_code(
        "poolhound/switchlog.py",
        "poolhound.switchlog",
        'cols = [(dev, spec["column"]) for dev, spec in commands.SWITCHES.items()\n'
        '            if spec.get("column")]',
        'cols = [(dev, spec.get("column") or dev)\n'
        '            for dev, spec in commands.SWITCHES.items()]')


def _forget_the_margin_before_the_window():
    """Credit only a command issued strictly inside the sample gap.

    The honest break: a command issued seconds before the earlier sample is
    still that command — the panel acts in about a second and the next sample
    is what catches it. Without the margin the log reports a person's own
    action back to them as somebody else's.
    """
    return _break_live_code("poolhound/switchlog.py",
        "poolhound.switchlog",
                              "MARGIN_S = 120", "MARGIN_S = 0")


def _sort_the_switch_log_oldest_first():
    """Reverse the ordering the limit is applied to.

    The honest break: `limit` then keeps the oldest events, so a pool with
    years behind it opens its Control tab on the year it was installed — and
    the table still looks full, which is why nobody would notice.
    """
    return _break_live_code(
        "poolhound/switchlog.py",
        "poolhound.switchlog",
        'out.sort(key=lambda e: e["_order"], reverse=True)',
        'out.sort(key=lambda e: e["_order"])')


def _count_the_summary_from_the_drawn_rows():
    """Report nothing as having come through poolhound.

    The honest break: the summary is the one figure that says how much of this
    pool's switching the product is actually responsible for. Hard-coded to
    zero it reads as "none of it", on a deployment where the answer matters
    enough that it is the reason this panel was rewritten.
    """
    return _break_live_code("poolhound/switchlog.py",
        "poolhound.switchlog",
                              'mine = sum(1 for r in rows '
                              'if r.get("how") == "poolhound")',
                              "mine = 0")


def _let_a_bad_stamp_become_the_epoch():
    """Parse an unreadable timestamp as 1970 instead of refusing it.

    The honest break: the unplaceable row joins the record at the beginning of
    time, so the first real sample after it reads as a change from whatever
    that row happened to hold — one corrupt field inventing an event, with
    nothing on the page admitting the row was unreadable.
    """
    return _break_live_code(
        "poolhound/switchlog.py",
        "poolhound.switchlog",
        "    return _WHEN(str(s or \"\").strip())",
        "    return _WHEN(str(s or \"\").strip()) or dt.datetime(1970, 1, 1)")


def _call_an_acknowledgement_a_command():
    """Count control.ack rows as commands.

    The honest break: `control.ack` is the agent reporting back on a command
    already in the list, so one person's one press is credited twice — and the
    ack arrives about a second after the panel agreed, which is well inside the
    window, so it is the copy that wins.
    """
    return _break_live_code(
        "poolhound/switchlog.py",
        "poolhound.switchlog",
        'if (r.get("action") or "") != "control":',
        'if not (r.get("action") or "").startswith("control"):')


def _report_a_switch_on_as_a_switch_off():
    """Invert the word an event carries.

    The honest break: the log says the spa heater went off at the moment it
    came on. Every number on the page would still be right and the one word a
    reader actually acts on would be wrong, which is the direction this
    project has already shipped once — a confirmation dialog warning about the
    opposite of the button pressed.
    """
    return _break_live_code("poolhound/switchlog.py",
        "poolhound.switchlog",
                              '"word": "on" if b == "1" else "off",',
                              '"word": "off" if b == "1" else "on",')


def _read_a_stored_value_as_a_string():
    """Hand describe() the raw text after the "=" again.

    The honest break: the string "0" is truthy, so every switch-OFF in the
    half of the log that survives a restart reads as ON. It was like this, and
    the session half being correct is what hid it.
    """
    return _break_live_code(
        "poolhound/commands.py", "poolhound.commands",
        '            try:\n                value = int(raw)',
        '            try:\n                value = str(raw)')


def _filter_the_page_instead_of_the_record():
    """Paginate first, then filter.

    The honest break: the filter searches the fifty rows this page happens to
    hold and reports a count for the hundreds it did not look at. A filter that
    quietly searches part of the record is worse than no filter, and this is
    the reason the merge is in Python at all.
    """
    return _break_live_code(
        "poolhound/switchlog.py", "poolhound.switchlog",
        "    total = len(rows)\n    keep = rows",
        "    total = len(rows)\n    keep = rows[:per]")


def _believe_a_filter_value_nothing_can_hold():
    """Apply `device` and `how` without checking them against the vocabulary.

    The honest break: `?device=nonsense` filters every row away, and the page
    says no circuit has ever changed state -- about a pool that has been
    running all week. A query string must not be able to make that claim.
    """
    return _break_live_code(
        "poolhound/switchlog.py", "poolhound.switchlog",
        '    device = device if device in known else ""\n'
        '    how = how if how in HOWS else ""',
        "    device, how = device, how")


def _trust_the_page_number():
    """Stop clamping the page.

    The honest break: page=0 slices from -per and hands back the LAST page
    while reporting itself as the first; a page past the end returns nothing,
    which reads as an empty record rather than a page that does not exist.
    """
    return _break_live_code(
        "poolhound/switchlog.py", "poolhound.switchlog",
        "    page = min(max(1, _int(page, 1) or 1), pages)",
        "    page = _int(page, 1)")


def _draw_a_command_from_both_sides():
    """List the witnessed change as well as the command that caused it.

    The honest break: one person's one press appears twice, a minute apart, as
    if they had pressed it again -- on the log somebody would read to work out
    whether a heater had been double-started.
    """
    return _break_live_code(
        "poolhound/switchlog.py", "poolhound.switchlog",
        "        if e[\"exact\"]:\n            # Already above",
        "        if False:\n            # Already above")


def _throw_away_the_doors_claim():
    """Stop reading the panel.change rows.

    The honest break: the product's own record of WHICH local route switched
    something is discarded, and the panel reverts to telling the reader the
    origins cannot be told apart — while six rows saying otherwise sit in the
    audit log. That was the state this detector was written for.
    """
    return _break_live_code(
        "poolhound/switchlog.py", "poolhound.switchlog",
        '        if (r.get("action") or "") != "panel.change":',
        '        if True:')


def _register_switchlog():
    from . import switchlog as W
    PROVES.extend([
        (W.t_a_blank_reading_is_not_off, _read_a_blank_reading_as_off,
         "an absent reading counted as an off one"),
        (W.t_rows_out_of_order_do_not_invent_switching,
         _walk_the_samples_in_file_order,
         "a re-pushed row read as two changes"),
        (W.t_a_circuit_the_panel_does_not_report_is_skipped_by_its_column,
         _skip_the_unreported_circuits_by_name,
         "a column invented for a circuit the panel does not report"),
        (W.t_a_poolhound_command_is_credited_to_the_person_who_sent_it,
         _forget_the_margin_before_the_window,
         "a command credited to the panel for arriving a minute early"),
        (W.t_the_limit_keeps_the_newest_and_the_page_says_how_many,
         _sort_the_switch_log_oldest_first,
         "a limit that keeps the oldest events"),
        (W.t_the_summary_counts_both_origins,
         _count_the_summary_from_the_drawn_rows,
         "a summary that credits poolhound with none of it"),
        (W.t_a_malformed_stamp_does_not_take_the_tab_down,
         _let_a_bad_stamp_become_the_epoch,
         "an unreadable stamp joining the record at the epoch"),
        # The ack case lives in the attribution detector, which is therefore
        # registered twice: PROVES pairs are tested independently, and one
        # detector can be the proof of more than one property.
        (W.t_a_poolhound_command_is_credited_to_the_person_who_sent_it,
         _call_an_acknowledgement_a_command,
         "an acknowledgement counted as a second command"),
        (W.t_a_change_between_two_samples_is_one_event,
         _report_a_switch_on_as_a_switch_off,
         "a change reported in the wrong direction"),
        (W.t_a_stored_switch_off_does_not_read_as_an_on,
         _read_a_stored_value_as_a_string,
         "a stored switch-off that rebuilds as an on"),
        (W.t_a_filter_searches_the_whole_record_not_a_page,
         _filter_the_page_instead_of_the_record,
         "a filter that searches one page and counts the record"),
        (W.t_a_filter_value_nothing_can_hold_is_not_applied,
         _believe_a_filter_value_nothing_can_hold,
         "a query string that can empty the record"),
        (W.t_the_page_number_is_clamped_at_both_ends,
         _trust_the_page_number,
         "a page number taken from a URL unclamped"),
        (W.t_a_command_appears_once_not_twice,
         _draw_a_command_from_both_sides,
         "one press listed twice, from both sides"),
        (W.t_a_door_that_claims_a_change_is_named,
         _throw_away_the_doors_claim,
         "a door's own claim thrown away"),
    ])


# ------------------------------------------------------------------- upkeep
#
# Each breaker is the plausible wrong version of one line of upkeep.py: a
# wrong acid figure is a wrong amount of the chemical that damages plaster,
# so every way the balance could quietly drift has to be shown to be caught.
def _upkeep(needle, replacement):
    return lambda: _break_live_code("poolhound/upkeep.py", "poolhound.upkeep",
                                    needle, replacement)


def _price_nophos_by_the_pound():
    """Name a liquid's price per pound -- every dose of it then costs 128 times
    what a gallon-priced box would say, with nothing on the page looking off."""
    from .. import config
    real = config.PRICE_SETTINGS["nophos"]
    config.PRICE_SETTINGS["nophos"] = "nophos_per_lb"
    def undo():
        config.PRICE_SETTINGS["nophos"] = real
    return undo


def _register_upkeep():
    from . import upkeep as K, assistant as A
    PROVES.extend([
        (A.t_the_targets_it_sends_are_this_pools,
         lambda: _break_live_code(
             "poolhound/render.py", "poolhound.render",
             'tg = targets(lab, (CFG.get("pool")',
             'tg = targets(CFG, (CFG.get("pool")'),
         "the config handed to targets() as if it were lab results"),
        (K.t_the_ledger_hands_the_page_numbers_it_only_has_to_add,
         _upkeep('qty = base / 128.0 if unit == "gal" else base', "qty = base"),
         "fluid ounces summed as if they were gallons"),
        (K.t_the_ledger_hands_the_page_numbers_it_only_has_to_add,
         _upkeep('"cost": round(qty * p["price"], 6) if p else None})',
                 '"cost": round(qty * p["price"], 2) if p else None})'),
         "each dose rounded to the cent before the month sums them"),
        (K.t_an_unreadable_dose_is_counted_not_dropped,
         _upkeep("        if base is None:\n            skipped += 1\n            continue",
                 "        if base is None:\n            continue"),
         "an unreadable dose dropped without a word"),
        (K.t_every_chemical_can_be_priced_and_named, _price_nophos_by_the_pound,
         "a liquid's price setting named per pound"),
        (K.t_a_cost_says_whose_price_it_used,
         _upkeep("    if own:\n        return {\"price\": own",
                 "    if False:\n        return {\"price\": own"),
         "the household's own price ignored for the reference"),
        (K.t_a_reference_acid_price_is_for_its_own_strength,
         _upkeep('if "pct" in ref and abs(ref["pct"] - pct) > 0.01:',
                 "if False:"),
         "a 31.45% price applied to 14.5% acid"),
        (K.t_the_total_keeps_a_bound_out_of_the_sum,
         _upkeep('out["cost_year"] = sum(r["cost_year"] for r in rows\n'
                 '                           if r.get("cost_year") is not None)',
                 'out["cost_year"] = sum((r.get("cost_year") or r.get("cost_hi") or 0)\n'
                 '                           for r in rows)'),
         "an upper bound added into the year's total as if it were spent"),
        (K.t_a_price_setting_is_accepted_cleared_and_refused,
         lambda: _break_live_code(
             "poolhound/settings_write.py", "poolhound.settings_write",
             "(float(v) if 0 < float(v) < 1000 else None))\n"
             "       for name in config.PRICE_SETTINGS.values()},",
             "(float(v) if 0 <= float(v) < 1000 else None))\n"
             "       for name in config.PRICE_SETTINGS.values()},"),
         "a price of zero accepted"),
        (K.t_acid_is_what_went_in_when_ph_ends_where_it_started,
         _upkeep('inside = [d for d in days if lo_d < d["date"] <= hi_d]',
                 'inside = [d for d in days if lo_d <= d["date"] <= hi_d]'),
         "the first reading's own day counted as pump hours after it"),
        (K.t_a_net_rise_is_priced_as_the_acid_it_would_have_taken,
         _upkeep("demand = acid_in + rise / -per_floz", "demand = acid_in"),
         "a pool that ended higher than it started, costed as if it had not"),
        (K.t_an_outage_is_a_hole_not_a_pump_that_was_off,
         _upkeep('return cov.get(day["date"], 0) >= WHOLE_DAY_SAMPLES',
                 'return cov.get(day["date"], 0) >= 0'),
         "an agent outage read as a pump that was off"),
        (K.t_a_reading_too_soon_after_a_dose_does_not_end_the_balance,
         _upkeep("t - a < dt.timedelta(hours=SETTLE_H)]",
                 "t - a < dt.timedelta(hours=0)]"),
         "a reading two hours after a dose taken as the pool"),
        (K.t_too_little_record_says_why_instead_of_guessing,
         _upkeep("if len(acids) < 2:", "if len(acids) < 1:"),
         "a balance drawn from a single dose"),
        (K.t_acid_strength_is_normalised_before_it_is_added,
         _upkeep("return base * pct / ref_pct", "return base"),
         "a 14.5% dose counted as if it were 31.45%"),
        (K.t_salt_with_no_trend_is_a_bound_not_a_figure,
         _upkeep('"measured": lo > 0,', '"measured": True,'),
         "scatter reported as a measured loss"),
        (K.t_a_real_decline_is_measured,
         _upkeep("loss, lo, hi = -b, max(-b - 2 * se, 0.0), max(-b + 2 * se, 0.0)",
                 "loss, lo, hi = b, max(b - 2 * se, 0.0), max(b + 2 * se, 0.0)"),
         "a falling salt line read the wrong way up"),
        (K.t_a_bag_of_salt_is_not_the_pool_gaining_salt,
         _upkeep('before = sum(ppm for on, ppm in added if on < d["date"])',
                 "before = 0"),
         "a logged bag of salt read as the pool gaining salt"),
        (K.t_what_follows_from_the_acid_and_the_salt,
         _upkeep('ta_wk = -CH.effects("acid", wk, "floz", acid_pct, gallons, ta)["ta"]',
                 'ta_wk = -CH.effects("acid", wk / 7, "floz", acid_pct, gallons, ta)["ta"]'),
         "a day's alkalinity loss quoted as a week's"),
    ])


# -------------------------------------------------------------------- stock
#
# Each breaker is the plausible wrong version of one line of stock.py: a
# shelf figure that drifts is a jug that runs out on a Saturday, and one that
# goes negative is a page telling somebody they own minus a gallon of acid.
def _stock(needle, replacement):
    return lambda: _break_live_code("poolhound/stock.py", "poolhound.stock",
                                    needle, replacement)


def _forget_stock_is_history():
    """Drop stock.csv from the history list -- the nightly tarball then leaves
    out the one record of what was bought, and seed_config() would call a
    directory holding only it an empty one."""
    from .. import config
    real = config.HISTORY_FILES
    config.HISTORY_FILES = tuple(f for f in real if f != "stock.csv")
    def undo():
        config.HISTORY_FILES = real
    return undo


def _register_stock():
    from . import stock as K
    PROVES.extend([
        (K.t_on_hand_is_the_count_plus_purchases_minus_doses,
         _stock("used_after = lambda t: t > t0", "used_after = lambda t: t >= t0"),
         "a dose stamped the minute of the count taken off it twice"),
        (K.t_without_a_count_the_first_purchase_is_the_baseline,
         _stock("used_after = lambda t: t >= t0", "used_after = lambda t: True"),
         "a dose from before anything was recorded charged to the shelf"),
        (K.t_units_convert_and_a_solid_is_never_a_volume,
         _stock('ok, why = CH.plausible_stock(chem, amount, unit, zero_ok=kind == "stocktake")',
                'ok, why = True, ""'),
         "a gallon of salt accepted as stock"),
        (K.t_a_negative_stock_asks_for_a_count,
         _stock('if h["base"] < -1e-6:\n            e["state"] = "overdrawn"',
                'if False:\n            e["state"] = "overdrawn"'),
         "a record showing more used than bought read as an empty shelf"),
        (K.t_without_a_rate_it_says_so_and_falls_back_to_the_doses,
         _stock("amounts = [_base(d, num) for _, d in ds[:-1]]",
                "amounts = [_base(d, num) for _, d in ds]"),
         "the newest dose charged to an interval that has not happened"),
        (K.t_a_bound_gives_at_least_and_is_never_low,
         _stock('("low" if r["kind"] != "bounded" and e["weeks"] < low_weeks',
                '("low" if e["weeks"] < low_weeks'),
         "a ceiling on the rate read as a shelf running low"),
        (K.t_weaker_acid_on_the_shelf_goes_faster,
         _stock("per_day *= acid_pct / stock_pct", "per_day *= 1.0"),
         "half-strength acid assumed to last as long as full"),
        (K.t_a_purchase_price_fills_a_gap_and_settings_wins,
         _stock("        if own:\n            out[chem] = own\n            continue",
                "        if False:\n            out[chem] = own\n            continue"),
         "a receipt overriding the price somebody typed in Settings"),
        (K.t_low_stock_is_the_last_thing_on_home,
         _stock('HOME_PRI = "watch"', 'HOME_PRI = "do"'),
         "a shopping list lighting Home's badge"),
        (K.t_stock_is_history_and_is_backed_up, _forget_stock_is_history,
         "stock.csv left out of the history the backup takes"),
        (K.t_the_routes_write_edit_and_remove_one_row,
         lambda: _break_live_code(
             "poolhound/doses.py", "poolhound.doses",
             "[row if r is target else r for r in rows])\n"
             "    audit.record(\"stock.edit\"",
             "rows + [row])\n"
             "    audit.record(\"stock.edit\""),
         "an edit appended as a second row instead of made in place"),
        (K.t_bin_chem_records_stock_and_refuses_a_solid_by_volume,
         lambda: _break_source_file(
             "poolhound/chem.py",
             "    if why:\n        usage(why)\n    row.update({\"by\": access.CONSOLE",
             "    if False:\n        usage(why)\n    row.update({\"by\": access.CONSOLE"),
         "bin/chem writing whatever the validator refused"),
    ])


# ---------------------------------------------------------- saturation index
#
# Each breaker is the plausible wrong version of one line: the unit slip, the
# flat rule of thumb, the guessed default, the probe read with no water moving
# past it, and the household figure computed for the page anonymous visitors
# get. Every one of them would still print a confident index.
def _register_saturation():
    from . import saturation as S

    def chem(needle, replacement):
        return lambda: _break_live_code("poolhound/chemicals.py",
                                        "poolhound.chemicals", needle, replacement)

    def rend(needle, replacement, module="render"):
        # render.py was split; a breaker names the module that holds its text
        return lambda: _break_live_code(f"poolhound/{module}.py",
                                        f"poolhound.{module}", needle, replacement)

    PROVES.extend([
        (S.t_the_index_matches_the_handbooks_worked_examples,
         chem("b = -13.12 * _math.log10(temp_c + 273.0) + 34.55",
              "b = -13.12 * _math.log10(temp_f + 273.0) + 34.55"),
         "a Fahrenheit reading put through the formula as Celsius"),
        (S.t_the_stabiliser_correction_is_taylors_table,
         chem("return cya * CYA_TO_CACO3 / (1.0 + 10.0 ** (CYA_PKA - ph))",
              "return cya / 3.0"),
         "the flat third-of-the-CYA rule of thumb"),
        (S.t_a_missing_reading_is_named_not_guessed,
         rend("missing = [w for k, w in SAT_REQUIRED if ins[k] is None]",
              "missing = []", module="saturation"),
         "a missing calcium reading passed over in silence"),
        (S.t_a_temperature_without_flow_is_not_the_waters,
         rend("t = num(_c.flow_reading(s, col))", "t = num(s.get(col))",
              module="saturation"),
         "the pipe's temperature read as the water's with the pump off"),
        (S.t_the_oldest_reading_bounds_the_index,
         rend("k, e = min(used, key=", "k, e = max(used, key=",
              module="saturation"),
         "the freshest input reported as the one that bounds the index"),
        (S.t_home_ranks_the_index_where_it_changes_the_advice,
         rend("if ca_card is None and s_now is not None and s_now < LO:",
              "if False:", module="actions"),
         "aggressive water with calcium in band left off Home"),
        (S.t_home_shows_the_index_as_a_tile,
         rend('if lsi is None or abs(lab["value"] - lsi) >= LAB_INDEX_SHOWN_FROM:',
              "if False:"),
         "a lab index that disagrees with ours left off the tile"),
        (S.t_the_public_build_carries_no_household_index,
         lambda: _break_live_code(
             "poolhound/chemistry.py", "poolhound.chemistry",
             "SAT = None if public else current_saturation()",
             "SAT = current_saturation()"),
         "this household's index computed for the public page"),
        (S.t_the_assistant_is_sent_the_index_as_a_fixed_field,
         lambda: _break_live_code(
             "poolhound/assistant.py", "poolhound.assistant",
             '    a("SATURATION INDEX (Langelier',
             '    _ = ("SATURATION INDEX (Langelier'),
         "the index left out of what the model is told"),
    ])


# ------------------------------------------------------------ the coefficient fit
#
# Each breaker is the plausible wrong version of one line of fit.py, and every
# one of them still prints a confident table. That is the whole danger of a
# fit: the broken one looks exactly like the working one.
def _register_fit():
    from . import fit as F
    from .. import fit

    def code(needle, replacement, rel="poolhound/fit.py", mod="poolhound.fit"):
        return lambda: _break_live_code(rel, mod, needle, replacement)

    def _sun_from_midnight():
        """Spread the sun from midnight: the night before a reading gets some."""
        real = fit.SUN_FROM_H
        fit.SUN_FROM_H = 0.0
        return lambda: setattr(fit, "SUN_FROM_H", real)

    def _never_merge():
        """Fit two collinear terms separately and print whatever splits out."""
        real = fit.COND_MAX, fit.CORR_MAX
        fit.COND_MAX, fit.CORR_MAX = float("inf"), 2.0

        def undo():
            fit.COND_MAX, fit.CORR_MAX = real
        return undo

    PROVES.extend([
        (F.t_daylight_is_split_where_the_sun_is, _sun_from_midnight,
         "sun credited to the night"),
        (F.t_the_fit_recovers_the_coefficients_it_was_planted_with,
         code('v = {"prod": lambda: r["swg_h"],',
              'v = {"prod": lambda: r["pump_h"],'),
         "production fitted per pump hour, ignoring the dial"),
        (F.t_the_fit_recovers_the_coefficients_it_was_planted_with,
         code("y=(v1 - v0) - poured, poured=poured))",
              "y=(v1 - v0), poured=poured))"),
         "a jug of chlorine credited to the cell"),
        (F.t_the_acid_response_is_recovered,
         code('got = o["ph_after"] - o["ph_before"] - drift',
              'got = o["ph_after"] - o["ph_before"]'),
         "the day's own pH rise left inside the acid's response"),
        (F.t_a_fixed_dial_reports_cell_and_spillover_together, _never_merge,
         "two inseparable terms printed as two figures"),
        (F.t_a_coefficient_not_clear_of_zero_is_not_measured,
         code('        clear = lo > 0 or hi < 0\n'
              '        right = (t["sign"] == 0 or (t["sign"] > 0 and lo > 0)\n'
              '                 or (t["sign"] < 0 and hi < 0))',
              '        clear = right = True'),
         "an interval across zero printed as a measurement"),
        (F.t_too_little_record_says_how_much_more,
         code("    if n < MIN_DAYS:", "    if n < 0:"),
         "a fit drawn from ten days"),
        (F.t_an_outage_is_left_out_not_read_as_a_pump_that_was_off,
         code('if x["cover"] < COVER_MIN or', 'if x["cover"] < 0 or'),
         "an agent outage read as a pump that was off"),
        (F.t_a_stretch_with_acid_in_it_is_not_in_the_ph_fit,
         code('            if measure == "ph":', '            if False:'),
         "acid subtracted as a prediction THEORY.md says is wrong"),
        (F.t_the_assistant_is_sent_the_fit_as_a_fixed_section,
         code('out.extend(fit.context_lines(res) if res else ["  not available"])',
              'out.extend(["  not available"])',
              "poolhound/assistant.py", "poolhound.assistant"),
         "the fit left out of what the model is told"),
        (F.t_the_public_build_carries_no_household_fit,
         code("            FIT_HTML = _fit.block(FIT)", '            FIT_HTML = ""',
              "poolhound/home.py", "poolhound.home"),
         "the fit missing from the build that should carry it"),
    ])


_register_fit()
_register_saturation()
_register_upkeep()
_register_stock()
_register_seam_visibility()
_register_heredocs()
_register_refill()
_register_agent_watchdog()
_register_deploy_timezone()
_register_deploy_freshness()
_register_demo_clock()
_register_switchlog()


def _patch(obj, name, value):
    """Replace one attribute for the length of a proof, and put it back."""
    real = getattr(obj, name)
    setattr(obj, name, value)
    return lambda: setattr(obj, name, real)


def _sched_live(needle, replacement):
    return lambda: _break_live_code("poolhound/schedule.py", "poolhound.schedule",
                                    needle, replacement)


def _register_schedule():
    """Breakers for the scheduler: each one is a way a deferred command can
    light a heater for nobody, or leave one burning, while every case passes."""
    from . import schedule as K
    from .. import schedule as S, commands as C
    PROVES.extend([
        (K.t_off_means_an_ordinary_command,
         lambda: _patch(C, "_HEATER_OFF", {**C._HEATER_OFF, "Spa_Heater": {
             "action": "set", "device": "Spa_Heater", "value": 0}}),
         "a heater 'off' the agent would refuse"),
        (K.t_spring_forward_runs_once_and_late_by_the_gap,
         _sched_live("tzinfo=zone or tz(), fold=0)", "tzinfo=zone or tz(), fold=1)"),
         "a time that does not exist resolved on the new offset"),
        (K.t_fall_back_runs_once_not_twice,
         _sched_live("tzinfo=zone or tz(), fold=0)", "tzinfo=zone or tz(), fold=1)"),
         "the second of two 01:30s chosen"),
        (K.t_an_on_missed_while_down_is_never_run_late,
         lambda: _patch(S, "GRACE_S", 10 ** 9),
         "an ON run hours late"),
        (K.t_a_scheduled_off_missed_is_serious,
         _sched_live('sev = SEVERE if stops(cmd) else "info"', 'sev = "info"'),
         "a missed OFF graded as ordinary"),
        (K.t_a_schedule_is_withdrawn_when_its_author_loses_operate,
         _sched_live('authority = authority or (lambda who: access.may(who, "/api/schedule", cfg))',
                     'authority = authority or (lambda who: (True, "", ""))'),
         "a schedule firing on the authority of somebody since demoted"),
        (K.t_inside_the_grace_window_it_runs_and_says_how_late,
         lambda: _patch(S, "GRACE_S", 0),
         "a few minutes late treated as missed"),
        (K.t_off_after_is_arranged_replaced_and_retired,
         _sched_live('or (on and o.get("device") == cmd["device"])', "or False"),
         "a second ON leaving the first deadline standing"),
        (K.t_an_auto_off_fires_as_auto_off_and_stands_down_if_already_off,
         lambda: _patch(S, "panel_agrees", lambda *a, **k: None),
         "an off sent to something the panel already reports off"),
        (K.t_the_max_on_net_catches_a_press_poolhound_never_saw,
         lambda: _patch(S, "max_on_hours", lambda cfg=None: {}),
         "a household limit that never acts"),
        (K.t_no_agent_means_missed_and_an_alert_not_silence,
         lambda: _patch(S, "send_alerts", lambda rows, cfg, notify=None: []),
         "an undelivered off nobody is told about"),
        (K.t_schedules_survive_a_restart,
         lambda: _patch(S, "_save", lambda data, st: None),
         "a schedule kept only in memory"),
        (K.t_a_stamp_from_the_future_is_not_believed,
         _sched_live("if d is None or d > horizon:", "if d is None:"),
         "an auto-off a backwards clock pushed into next year"),
        (K.t_a_command_goes_one_way_whoever_sends_it,
         lambda: _break_source_claim("schedule", "server.command(",
                                     "server.issue_control("),
         "a scheduler with a command path of its own"),
    ])


_register_schedule()


def _prog_live(needle, replacement):
    return lambda: _break_live_code("poolhound/programs.py", "poolhound.programs",
                                    needle, replacement)


def _register_programs():
    """Breakers for the panel-programs report: each one is a way the Control
    tab could show a tidy, wrong account of what the pool does by itself."""
    from . import programs as K
    from .. import programs as P
    real_snapshot = P.snapshot
    PROVES.extend([
        (K.t_a_programs_answer_keeps_devices_with_none,
         _prog_live("        if of is None or pgm is None:\n",
                    "        if not of or pgm is None:\n"),
         "a device with no program dropped, as though the panel had not listed it"),
        (K.t_a_stock_aqualinkd_still_reports_its_schedules,
         lambda: _patch(P, "snapshot", lambda pr, pe, sr, se, now=None: real_snapshot(
             pr, pe, sr if pr is not None else None, se or pe, now)),
         "a stock AqualinkD's 404 taking the cron schedules down with it"),
        (K.t_a_cron_line_is_described_or_refused,
         _prog_live('_URL = re.compile(r"^/api/[A-Za-z0-9_]{1,32}/set$")',
                    '_URL = re.compile(r"^/api/.*")'),
         "a cron line carrying a shell command passed through as a schedule"),
        (K.t_a_pushed_snapshot_is_rebuilt_not_trusted,
         lambda: _patch(P, "validate", lambda body: (body, None)
                        if isinstance(body, dict) and body.get("version") == 1
                        else (None, "refused")),
         "a pushed snapshot stored as it arrived"),
        (K.t_the_snapshot_round_trips_through_the_data_directory,
         _prog_live('"stale": now - got > STALE_S', '"stale": False'),
         "a Pi that stopped reporting shown as current"),
        (K.t_the_reporter_refreshes_late_and_pushes_anyway,
         lambda: _break_live_code(
             "poolhound/agent.py", "poolhound.agent",
             "due = (now - started >= first_refresh if last_refresh is None",
             "due = (True if last_refresh is None"),
         "a panel walk started the moment the agent starts, before anything is pushed"),
    ])
    from .. import commands as C, agent as A
    PROVES.extend([
        (K.t_a_program_change_is_shaped_by_the_vocabulary,
         lambda: _patch(C, "program_times", lambda value: (0, 1)),
         "any string accepted as a program's times"),
        (K.t_the_server_refuses_what_aqualinkd_would,
         _prog_live('    if have[0]["of"] > 1:\n', '    if False:\n'),
         "a device with several programs offered for a change nobody has mapped"),
        (K.t_the_agent_acks_at_once_and_follows_the_panel,
         lambda: _break_live_code(
             "poolhound/agent.py", "poolhound.agent",
             '    if not 200 <= status < 300:\n        return {"ok": False, "error": f"AqualinkD refused it',
             '    if False:\n        return {"ok": False, "error": f"AqualinkD refused it'),
         "AqualinkD's refusal reported to the page as a change under way"),
        (K.t_a_change_is_followed_to_the_panels_answer,
         lambda: _patch(A, "PROGRAM_FOLLOW_S", 0),
         "a change reported before the panel has answered"),
    ])
    PROVES.append(
        (K.t_equipment_scheduled_in_both_places_is_called_out,
         _prog_live('        if p and s.get("enabled"):', '        if False:'),
         "equipment switched by both schedules shown with no warning"))


_register_programs()


def _register_heaters():
    """Breakers for the heater fixes: each puts back a way the heaters looked
    controllable from this side and were not, or were too controllable."""
    from . import heaters as K
    from .. import commands as C, agent as A
    PROVES.extend([
        (K.t_a_heater_is_switched_by_heat_and_nothing_else_is,
         lambda: _patch(C, "HEATERS", C.HEATERS + ("Spa",)),
         "the spa accepted as a heater"),
        (K.t_a_temperature_goes_to_aqualinkds_setpoint_route,
         lambda: _patch(A, "SETPOINT_ROUTE", {}),
         "a heater temperature sent to the on/off route, which refuses it"),
        (K.t_a_heaters_temperature_and_switch_keep_separate_cooldowns,
         lambda: _patch(C, "cooldown_key", lambda cmd: cmd.get("device")),
         "setting the temperature blocking the heater from being switched on"),
        (K.t_a_heaters_automatic_off_is_confirmed_by_the_panel,
         lambda: _break_live_code("poolhound/schedule.py", "poolhound.schedule",
                                  'if cmd.get("action") in ("set", "heat"):',
                                  'if cmd.get("action") in ("set",):'),
         "a heater's automatic off that can never be confirmed, and so never ends"),
    ])


_register_heaters()


def _register_pump_speed():
    """Breakers for pump speed: each puts back a way the speed could be set on
    a panel that ignores it while answering 200, or could read wrongly."""
    from . import pumpspeed as K
    from .. import commands as C
    PROVES.extend([
        (K.t_pump_speed_is_shown_not_set_on_a_pda_panel,
         lambda: _patch(C, "SETPOINTS", {
             k: ({kk: vv for kk, vv in v.items() if kk != "read_only"} if k == "Filter_Pump/RPM" else v)
             for k, v in C.SETPOINTS.items()}),
         "the pump speed offered as settable again, on a panel that ignores it"),
        (K.t_the_agent_refuses_pump_speed_before_aqualinkd_hears_it,
         lambda: _break_live_code("poolhound/commands.py", "poolhound.commands",
                                  'if spec.get("read_only"):', "if False:"),
         "a read-only setpoint passed to AqualinkD, which answers 200 and does nothing"),
        (K.t_a_stopped_pump_is_not_a_speed,
         lambda: _break_live_code("poolhound/commands.py", "poolhound.commands",
                                  "if float(raw) == 0:", "if float(raw) == -1:"),
         "a stopped pump's 0 read as a speed"),
        (K.t_pump_speed_is_measured_not_watched,
         lambda: _break_live_code("poolhound/agent.py", "poolhound.agent",
                                  'if not sp.get("measured"):', "if True:"),
         "every speed step the panel makes recorded as an event"),
        (K.t_pump_speed_is_not_offered_to_schedules_or_scenes,
         lambda: _break_live_code("poolhound/schedule_ui.py", "poolhound.schedule_ui",
                                  'if spec.get("read_only"):', "if False:"),
         "a schedule form offering a speed the panel will not take"),
        (K.t_poolhound_local_cannot_set_pump_speed_either,
         lambda: _break_live_code("poolhound/commands.py", "poolhound.commands",
                                  'if spec.get("read_only"):', "if False:"),
         "poolhound local's Set reaching a panel that ignores it"),
        (K.t_the_card_says_where_the_pump_is,
         lambda: _break_live_code("poolhound/page/template.html", "poolhound.render",
                                  "if (window.paintControls) window.paintControls(j);",
                                  "/* repaint dropped */"),
         "cards painted once at load, so the speed never follows the pump"),
        (K.t_poolhound_local_shows_the_speed_and_offers_no_set,
         lambda: (lambda real: _patch(K, "_local_page", lambda: (real() or None) and real().replace(
             "f.hidden = !sp || !!sp.read_only;", "f.hidden = !sp;")))(K._local_page),
         "poolhound local offering a Set the panel will ignore"),
    ])


_register_pump_speed()


def _register_local_page():
    """Breakers for poolhound local's salt cell Set and its reload."""
    from . import local_page as K, pumpspeed as P

    def page_with(needle, replacement):
        real = P._local_page
        return _patch(K, "_local_page",
                      lambda: (real() or None) and real().replace(needle, replacement))
    PROVES.extend([
        (K.t_poolhound_local_sets_the_salt_cell_through_the_agent,
         lambda: page_with("device: 'SWG/Percent'", "device: 'SWG/Percent_'"),
         "poolhound local's salt cell Set sent under a device id the agent does not know"),
        (K.t_poolhound_local_sets_the_salt_cell_through_the_agent,
         lambda: page_with("want !== 0 || window.confirm(", "true || window.confirm("),
         "the salt cell switched to 0% without asking"),
        (K.t_poolhound_local_reloads_but_never_mid_task,
         lambda: page_with("if (setting > 0) return false;", ""),
         "the page reloading itself while a press waits on its read-back"),
        (K.t_poolhound_local_offers_every_setpoint_and_the_apps_names,
         lambda: page_with("device: 'Spa_Heater'", "device: 'Spa_Heater_gone'"),
         "poolhound local missing a setpoint the app can set"),
        (K.t_poolhound_local_offers_every_setpoint_and_the_apps_names,
         lambda: page_with('id="freeze-set"', 'id="freeze-go"'),
         "a setpoint on poolhound local with no Set to press"),
        (K.t_poolhound_local_offers_every_setpoint_and_the_apps_names,
         lambda: page_with("var meta = circuitName(id, dev);", "var meta = NAMES[id] || { name: dev.name };"),
         "poolhound local's tiles back on its own typed-in circuit names"),
    ])


_register_local_page()


def _scene_live(needle, replacement):
    return lambda: _break_live_code("poolhound/scenes.py", "poolhound.scenes", needle, replacement)


def _register_scenes():
    """Breakers for scenes: each is a press made wrongly on somebody's behalf."""
    from . import scenes as K
    PROVES.extend([
        (K.t_a_scene_runs_in_the_safe_order_whatever_order_it_was_saved_in,
         _scene_live("    steps.sort(key=order_key)\n", "    pass\n"),
         "a scene run in the order it was typed, heater before pump"),
        (K.t_a_scene_is_refused_when_it_is_saved_not_when_it_runs,
         _scene_live("        if key in seen:\n", "        if False:\n"),
         "the same control saved twice in one scene"),
        (K.t_then_off_after_leaves_the_pump_to_the_panel,
         _scene_live(' and st["device"] != PUMP', ''),
         "a spa session's end switching the filter pump off"),
        (K.t_a_scene_stops_at_the_first_step_refused,
         lambda: _break_live_code("poolhound/server.py", "poolhound.server",
                                  "        if why:\n            audit.record(\"scene\"",
                                  "        if False:\n            audit.record(\"scene\""),
         "a scene that carries on to the heater after its pump was refused"),
        (K.t_a_scene_can_be_scheduled_and_is_named_by_its_name,
         lambda: _break_live_code("poolhound/schedule.py", "poolhound.schedule",
                                  'return f"{verb} {sc[\'name\']}" if sc else "a scene that has since been deleted"',
                                  'return C.describe(cmd)'),
         "a scheduled scene listed as a bare id"),
    ])


_register_scenes()


def _register_cron():
    """Breakers for saving AqualinkD's schedules: a file cron runs as root."""
    from . import cron as K

    def live(path, mod, needle, replacement):
        return lambda: _break_live_code(path, mod, needle, replacement)
    PROVES.extend([
        (K.t_a_schedule_is_rebuilt_from_known_parts_never_passed_through,
         live("poolhound/commands.py", "poolhound.commands",
              '    if str(e.get("value")) not in ("0", "1"):\n',
              '    if False:\n'),
         "a typed value carried into a line cron runs as root"),
        (K.t_a_cron_line_may_switch_a_heater_off_but_never_on,
         live("poolhound/commands.py", "poolhound.commands",
              '    if dev in HEATERS and value == "1":\n', '    if False:\n'),
         "a cron line that lights a gas heater with nobody watching"),
        (K.t_a_save_is_refused_when_the_list_changed_since_the_page_read_it,
         live("poolhound/agent.py", "poolhound.agent",
              '    if C.cron_fingerprint(have) != cmd["value"]["expect"]:\n',
              '    if False:\n'),
         "somebody's edit in AqualinkD wiped by a save from an older page"),
        (K.t_a_save_sends_the_rebuilt_list_and_checks_what_landed,
         live("poolhound/agent.py", "poolhound.agent",
              '    if C.cron_fingerprint(now_have) != C.cron_fingerprint(want):\n',
              '    if False:\n'),
         "a save reported done that AqualinkD did not keep"),
        (K.t_a_list_it_cannot_show_in_full_is_never_rewritten,
         live("poolhound/programs.py", "poolhound.programs",
              "max(0, len(allof) - MAX_SCHEDULES)", "0"),
         "schedules past the cap deleted by a save that never showed them"),
        (K.t_the_server_refuses_a_stale_save_before_it_is_queued,
         live("poolhound/server.py", "poolhound.server",
              '        why = _prog.check_cron(data.get("value"), cfg)\n',
              '        why = None\n'),
         "a stale save queued for the Pi instead of refused at the form"),
    ])


_register_cron()


def _register_sync():
    """Breakers for poolhound local and poolhound kept in step."""
    from . import sync as K

    def live(path, mod, needle, replacement):
        return lambda: _break_live_code(path, mod, needle, replacement)
    PROVES.extend([
        (K.t_the_later_update_wins_and_a_deletion_stays_deleted,
         live("poolhound/syncdefs.py", "poolhound.syncdefs",
              "            when, is_del, row = options[-1]\n",
              "            when, is_del, row = options[0]\n"),
         "an older copy overwriting a newer one"),
        (K.t_a_change_on_either_page_reaches_the_other,
         live("poolhound/pirunner.py", "poolhound.pirunner",
              "        changed = SY.install(merged, self.cfg())\n",
              "        changed = False\n"),
         "the server's changes never reaching the Pi"),
        (K.t_the_pi_writes_its_card_only_when_something_changed,
         live("poolhound/schedule.py", "poolhound.schedule",
              "        if alive or _fp(st) != before:\n",
              "        if True:\n"),
         "the SD card written on every tick"),
        (K.t_the_pi_runs_a_schedule_once_and_records_its_automatic_off,
         live("poolhound/pirunner.py", "poolhound.pirunner",
              '                S.note_command(cmd, by or cmd.get("by") or "", cmd.get("off_after_h"), self.cfg())\n',
              "                pass\n"),
         "a spa switched on by the Pi with no automatic off to follow"),
        (K.t_once_the_pi_runs_them_the_server_never_fires_one,
         live("poolhound/schedule.py", "poolhound.schedule",
              "    if pi_runs(data, now):\n", "    if False:\n"),
         "a schedule fired by both the server and the Pi"),
        (K.t_a_press_the_panel_ignored_is_not_reported_as_done,
         live("poolhound/pirunner.py", "poolhound.pirunner",
              "            if self._took(cmd) is False:\n", "            if False:\n"),
         "a scheduled press reported done on AqualinkD's word while the panel slept"),
        (K.t_a_scene_presses_a_light_the_panel_dropped_once_more,
         live("poolhound/pirunner.py", "poolhound.pirunner",
              '            if not r.get("ok") and r.get("unchanged") and _retry_once(st):\n',
              '            if False:\n'),
         "a scene cut short by one light press the PD-6 dropped"),
        (K.t_a_page_rebound_to_the_pi_cannot_edit_its_schedules,
         live("poolhound/agent.py", "poolhound.agent",
              "    if not h:\n        return False\n", "    return True\n"),
         "a site rebound to the Pi's address saving a heater schedule"),
        (K.t_a_heater_sent_but_not_yet_seen_still_gets_its_automatic_off,
         live("poolhound/pirunner.py", "poolhound.pirunner",
              '        if sent and cmd.get("action") in ("set", "setpoint", "heat"):\n',
              '        if result.get("ok") and cmd.get("action") in ("set", "setpoint", "heat"):\n'),
         "a heater that lit late with no automatic off to follow"),
        (K.t_a_runner_that_just_started_is_not_reported_dead,
         live("poolhound/schedule.py", "poolhound.schedule",
              ' or _parse((r or {}).get("started"))', ''),
         "every restart of the Pi shown as a dead scheduler for half an hour"),
        (K.t_an_edit_on_the_website_tells_the_pi_at_once,
         live("poolhound/routes_write.py", "poolhound.routes_write",
              "    _server().QUEUE.nudge()          # the Pi holds the scenes too: sync now\n",
              "    pass\n"),
         "a scene changed on the website waiting for the Pi's next restart"),
        (K.t_a_nudge_reaches_the_agent_as_a_sync_not_a_command,
         live("poolhound/queue_.py", "poolhound.queue_",
              '                    q.put_nowait({"type": "sync"})\n', "                    pass\n"),
         "a nudge that never reaches the agent"),
        (K.t_poolhound_local_never_shows_who,
         live("poolhound/pirunner.py", "poolhound.pirunner",
              '                row["by"] = _door(row.get("by"))\n', "                pass\n"),
         "a signed-in address shown to the house network"),
    ])


_register_sync()


def _register_route_inventories():
    """Breakers for the two route inventories: a route nobody priced.

    The routes are declared in tables (routes_read.ROUTES, routes_write.WRITES
    and .ANSWERS), so the defect each inventory exists for -- the measured
    `/api/all-rows`, live and unauthenticated with every gate green -- is one
    line added to a table and to nothing else. Each is also proved against an
    arm written straight into the dispatcher, the way every route used to be
    declared, and the write inventory against finding nothing at all, which is
    what it did, silently, from the day _dispatch_write was split out of
    do_POST until the day it was given a floor.
    """
    from . import gates as G
    from .. import selftest as T

    def unpriced(table_of, path):
        def breaker():
            table = table_of()
            table[path] = next(iter(table.values()))
            return lambda: table.pop(path, None)
        return breaker

    def emptied():
        from .. import routes_write as W
        real = (dict(W.WRITES), dict(W.ANSWERS))
        W.WRITES.clear()
        W.ANSWERS.clear()

        def undo():
            W.WRITES.update(real[0])
            W.ANSWERS.update(real[1])
        return undo

    def reads():
        from .. import routes_read
        return routes_read.ROUTES

    def writes():
        from .. import routes_write
        return routes_write.WRITES

    PROVES.extend([
        (G.t_every_get_route_is_classified,
         unpriced(reads, "/api/all-rows"),
         "a read route added to the route table and to nothing else"),
        (G.t_every_get_route_is_classified,
         lambda: _break_source_claim(
             "server", "        answer = routes_read.ROUTES.get(",
             '        if self.path == "/api/all-rows":\n'
             '            return self._json(200, {})\n'
             "        answer = routes_read.ROUTES.get("),
         "a read route written straight into do_GET"),
        (T.t_access,
         unpriced(writes, "/api/wipe"),
         "a write route added to the route table and to nothing else"),
        (T.t_access,
         lambda: _break_source_claim(
             "server", "        answer = routes_write.ANSWERS.get(route)",
             '        if route == "/api/wipe":\n'
             '            return self._json(200, {})\n'
             "        answer = routes_write.ANSWERS.get(route)"),
         "a write route written straight into _dispatch_write"),
        (T.t_access, emptied,
         "a write-route inventory that finds nothing and passes"),
    ])


_register_route_inventories()


def _register_agent_stream_auth():
    from . import gates as G
    PROVES.append(
        (G.t_agent_ok_is_never_read_as_a_boolean,
         lambda: _break_source_file("poolhound/server.py",
                                    "        ok, unavailable = self.agent_ok()\n        if not ok:\n",
                                    "        ok, unavailable = True, False\n        if not self.agent_ok():\n"),
         "the agent's command stream open to anybody, as it was"))


_register_agent_stream_auth()


def _register_wguru():
    """The cassette and the vendor's advice: each detector shown to go red.

    BEHAVIOUR, not source: each breaker replaces the function the case calls
    with the version that shipped the defect it guards against.
    """
    from . import wguru as G
    from .. import advice as A, cassette as C, collect_wg as W

    def battery_is_the_cassette():
        # Take the first refillable, whatever it is -- the battery comes first.
        return _patch(W, "_cassette", lambda p: ((p or {}).get("refillables") or [{}])[0])

    def schedule_for_ever():
        real = C.forecast

        def never_measured(rows, now, when, num=None):
            out = real(rows, now, when, num)
            if out and out["basis"] == "measured":
                out.update(basis="schedule", per_day=1.0,
                           days_left=out["left"] / 1.0)
            return out
        return _patch(C, "forecast", never_measured)

    def stale_advice_is_current():
        def any_time(rows, measured_now, when):
            best = {}
            for r in rows or []:
                k = A.MEASURE.get(str(r.get("source") or "").upper())
                if k:
                    best[k] = r
            return best
        return _patch(A, "current", any_time)

    PROVES.extend([
        (G.t_the_collector_keeps_the_cassette_and_the_advice, battery_is_the_cassette,
         "the battery's percentage recorded as the cassette's pads"),
        (G.t_the_cassette_forecast_says_what_it_rests_on, schedule_for_ever,
         "a forecast that never learns the cassette's own rate"),
        (G.t_vendor_advice_is_a_second_opinion_about_the_current_reading,
         stale_advice_is_current,
         "yesterday's advice shown beside today's reading"),
    ])


_register_wguru()


def _patch_item(d, k, v):
    """Replace one dict entry for the length of a proof, and put it back."""
    real = d[k]
    d[k] = v
    return lambda: d.__setitem__(k, real)


def _register_weather_home():
    """Calcium and rain, the postal code, the weather charts: each shown to go red."""
    # render and server are imported INSIDE each breaker: other cases reload
    # them, and a module captured here at import would be patched in a copy
    # the case no longer calls.
    from . import weather_home as H
    from .. import calcium as CA
    from .. import weather as WX

    def pair_across_labs():
        real = CA.intervals

        def one_series(points, *a, **k):
            return real([dict(p, src="") for p in points], *a, **k)
        return _patch(CA, "intervals", one_series)

    def fit_from_three():
        return _patch(CA, "MIN_INTERVALS", 2)

    def trust_the_standard_error():
        # The fit as first shipped: graded by t alone, no interval left out.
        def by_t_alone(rows):
            use = [r for r in rows if r["use"]]
            got = CA._solve(use)
            if len(got) == 2:
                return {"n": len(use), "a": None, "b": None, "se_a": None,
                        "se_b": None, "pivot": None, "without": None,
                        "grade": got[0], "why": got[1]}
            a, b, se_a, se_b, t = got
            return {"n": len(use), "a": a, "b": b, "se_a": se_a, "se_b": se_b,
                    "pivot": None, "without": None, "grade": CA._grade(t),
                    "why": f"rain term {t:.1f} standard errors from zero"}
        return _patch(CA, "fit", by_t_alone)

    def clamp_the_depth():
        import importlib
        server = importlib.import_module("poolhound.server")
        sec, key, _ = server.SETTABLE["average_depth_ft"]
        clamped = (sec, key, lambda v: server.CLEAR if str(v).strip() == ""
                   else min(max(float(v), 1.0), 15.0))
        return _patch_item(server.SETTABLE, "average_depth_ft", clamped)

    def drains_add_up():
        # Each drain taken as a share of the ORIGINAL water, so two drains add
        # -- which overstates every second drain, and past 100% invents water.
        def additive(inches, depth_ft):
            if not depth_ft or depth_ft <= 0:
                return None
            return min(sum(i / 12.0 / depth_ft for i in inches), 1.0)
        return _patch(CA, "drained_share", additive)

    def first_result_wins():
        def first(payload, postal, country):
            r = ((payload or {}).get("results") or [None])[0]
            return (WX.rounded(r["latitude"]), WX.rounded(r["longitude"]),
                    r.get("name", "")) if r else None
        return _patch(WX, "pick_place", first)

    def store_the_code_unlooked():
        import importlib
        server = importlib.import_module("poolhound.server")

        class Unasked:
            POSTAL_RE, COUNTRY_RE = WX.POSTAL_RE, WX.COUNTRY_RE

            @staticmethod
            def geocode(postal, country, timeout=10, opener=None):
                return 0.0, 0.0, ""
        return _patch(server, "weather", Unasked)

    def a_band_for_everything():
        import importlib
        render = importlib.import_module("poolhound.render")
        real = render.line_chart

        def banded(series, band, *a, **k):
            return real(series, band or (0, 50, 100), *a, **k)
        return _patch(render, "line_chart", banded)

    PROVES.extend([
        (H.t_calcium_and_rain_are_fitted_from_same_lab_intervals, pair_across_labs,
         "consecutive results paired across two labs that disagree"),
        (H.t_calcium_says_not_yet_rather_than_a_slope, fit_from_three,
         "a slope printed from three intervals"),
        (H.t_one_extreme_interval_cannot_make_the_rain_term_measured,
         trust_the_standard_error,
         "one lab result's leverage reported as a measured rain effect"),
        (H.t_the_average_depth_setting_takes_feet_and_nothing_else, clamp_the_depth,
         "a depth of half a foot clamped to one and reported as saved"),
        (H.t_a_logged_drain_is_counted_as_water_replaced, drains_add_up,
         "two drains added instead of compounded"),
        (H.t_a_postal_code_only_moves_the_pool_to_the_place_that_holds_it,
         first_result_wins, "the geocoder's first fuzzy match taken as the place"),
        (H.t_a_postal_code_in_settings_sets_the_weather_location,
         store_the_code_unlooked, "a postal code saved without asking where it is"),
        (H.t_temperature_and_rain_charts_draw_no_invented_target,
         a_band_for_everything, "a target band drawn for temperature"),
    ])


_register_weather_home()


def _register_volume_fit():
    """The volume the doses measure: each rule shown to go red without it."""
    from . import volume_fit as H
    from .. import volume_fit as VF

    def pair_across_labs():
        real = VF.intervals

        def one_series(series, *a, **k):
            return real({m: [dict(p, src="") for p in pts]
                         for m, pts in series.items()}, *a, **k)
        return _patch(VF, "intervals", one_series)

    def ignore_rain():
        real = VF._columns

        def dry(use, have_weather):
            return real(use, False)
        return _patch(VF, "_columns", dry)

    def no_settling():
        return _patch(VF, "SETTLE_DEFAULT_H", 0)

    def trust_a_bare_date():
        real = VF.intervals

        def timed(series, *a, **k):
            return real({m: [dict(p, dated=False) for p in pts]
                         for m, pts in series.items()}, *a, **k)
        return _patch(VF, "intervals", timed)

    def count_intervals_as_doses():
        return _patch(VF, "MIN_DOSED", 1)

    def trust_the_interval():
        return _patch(VF, "PIVOT_SHARE", float("inf"))

    def credit_the_trend_to_the_dose():
        real = VF.chlorine_bounds

        def flat(pod, *a, **k):
            return real(pod, *a, **dict(k, trend_days=0))
        return _patch(VF, "chlorine_bounds", flat)

    PROVES.extend([
        (H.t_the_doses_measure_a_volume_the_settings_got_wrong, pair_across_labs,
         "consecutive results paired across two labs that disagree"),
        (H.t_the_doses_measure_a_volume_the_settings_got_wrong, ignore_rain,
         "rain in a dosed week credited to the dose"),
        (H.t_a_reading_taken_while_a_dose_mixes_is_set_aside, no_settling,
         "a reading of the dose's plume taken as the pool"),
        (H.t_a_result_with_only_a_date_cannot_be_ordered_against_a_dose,
         trust_a_bare_date, "a date-only result ordered against a same-day dose"),
        (H.t_two_doses_are_not_an_answer, count_intervals_as_doses,
         "a volume printed from two doses"),
        (H.t_one_wild_result_cannot_set_the_volume, trust_the_interval,
         "one result's leverage reported as a measured volume"),
        (H.t_chlorine_gives_a_ceiling_not_an_estimate, credit_the_trend_to_the_dose,
         "a falling chlorine trend left in the shock's rise"),
    ])


_register_volume_fit()


def _register_deploy_ease():
    """Roles from the shell and the setup card: each shown to go red."""
    import importlib
    from . import deploy_ease as D
    from .. import grant as G

    def forget_the_owner():
        real = G.plan

        def no_keep(access_section, name, role, ensure_admin=None, configured=False):
            return real(access_section, name, role, None, configured)
        return _patch(G, "plan", no_keep)

    def lists_written_as_text():
        # edit_toml() lives in settings_write.py and calls toml_value() there
        sw = importlib.import_module("poolhound.settings_write")
        real = sw.toml_value

        def as_text(v):
            return real(str(v)) if isinstance(v, (list, tuple)) else real(v)
        return _patch(sw, "toml_value", as_text)

    def volume_never_missing():
        render = importlib.import_module("poolhound.render")
        real = render.setup_missing

        def keep_quiet(gallons, *a):
            return real(gallons or 1, *a)
        return _patch(render, "setup_missing", keep_quiet)

    PROVES.extend([
        (D.t_a_role_from_the_shell_never_locks_the_owner_out, forget_the_owner,
         "the first grant demoting the owner who ran it"),
        (D.t_grant_writes_the_config_and_nothing_else, lists_written_as_text,
         "a list of names written as one quoted string"),
        (D.t_a_fresh_install_says_what_is_missing, volume_never_missing,
         "a dashboard with no volume that does not say so"),
    ])


_register_deploy_ease()


def _register_offsite():
    """The off-site pull for anyone's server: each rule shown to go red."""
    from . import offsite as O

    def pull(needle, replacement):
        return lambda: _break_source_file("deploy/pull-backup.sh", needle, replacement)

    def serve(needle, replacement):
        return lambda: _break_source_file("deploy/backup-serve.sh", needle, replacement)

    def inst(needle, replacement):
        return lambda: _break_source_file("deploy/install.sh", needle, replacement)

    PROVES.extend([
        (O.t_an_offsite_copy_must_hold_a_pool_and_never_shrink,
         pull('has_member "$prev_inside" "$WANT_INSIDE" && strict=1', ":"),
         "a pool that had samples.csv accepted without it"),
        (O.t_an_offsite_copy_must_hold_a_pool_and_never_shrink,
         pull('    check="$GROWS_ONLY"', '    check=""'),
         "a shrunken history accepted when there is no samples.csv"),
        (O.t_an_offsite_copy_must_hold_a_pool_and_never_shrink,
         pull('[ -n "$held" ] || {', '[ -n "$held" ] || [ -n "$inside" ] || {'),
         "a tarball with no history in it accepted as a copy"),
        (O.t_the_pulls_history_list_is_the_configs,
         pull(' manual.csv stock.csv"', ' manual.csv"'),
         "the pull's history list drifted from config.HISTORY_FILES"),
        (O.t_the_backup_key_can_list_fetch_and_ack_and_nothing_else,
         serve('[ -f "$f" ] && [ ! -L "$f" ] || refuse', '[ -f "$f" ] || refuse'),
         "the backup key handed a symlink's target"),
        (O.t_the_backup_key_can_list_fetch_and_ack_and_nothing_else,
         serve("  poolhound-[0-9][0-9][0-9][0-9][0-9][0-9][0-9][0-9]-"
               "[0-9][0-9][0-9][0-9][0-9][0-9].tgz) ;;",
               "  poolhound-*.tgz) ;;"),
         "the backup key fetching a name bin/backup never wrote"),
        (O.t_the_backup_key_can_list_fetch_and_ack_and_nothing_else,
         serve('  *) refuse "not a request this key may make" ;;',
               '  *) exec sh -c "$req" ;;'),
         "the backup key running whatever it is sent"),
        (O.t_install_check_says_when_the_last_offsite_copy_was_taken,
         inst('[[ "$name" =~ ^poolhound-[0-9]{8}-[0-9]{6}\\.tgz$ ]] || return 1',
              '[[ -n "$name" ]] || return 1'),
         "the backup user's words believed as a pull"),
        (O.t_install_check_says_when_the_last_offsite_copy_was_taken,
         inst("if (( age > OFFSITE_STALE_H )); then", "if false; then"),
         "an off-site copy that stopped arriving graded ok"),
        (O.t_the_backup_key_line_is_pinned_and_takes_no_options_of_its_own,
         inst("(\\ ([A-Za-z0-9@._+:-]{1,100}))?$ ]]", "(\\ (.*))?$ ]]"),
         "a key comment that can carry options of its own"),
        (O.t_the_pulls_schedule_carries_nothing_a_scheduler_would_parse,
         pull('[[ "$PULL_FROM" =~ ^([A-Za-z0-9._-]+@)?[A-Za-z0-9][A-Za-z0-9.-]*$ ]]',
              '[[ -n "$PULL_FROM" ]]'),
         "an ssh option accepted as the server's address"),
        (O.t_the_pulls_schedule_carries_nothing_a_scheduler_would_parse,
         pull("SAFE_PATH='^[A-Za-z0-9._/@+-]+$'", "SAFE_PATH='.'"),
         "a path with a space or a % written into a crontab"),
    ])


_register_offsite()


def _register_updates():
    """The update notice: each way it could lie or leak, shown to go red."""
    import re as _re
    from . import updates as K
    from .. import policies, updates as U

    def dirty_counts_as_a_release():
        # The -dirty suffix matched and then ignored.
        return _patch(U, "DESCRIBE_RE", _re.compile(
            r"^(?P<tag>v\d{1,6}\.\d{1,6}\.\d{1,6})"
            r"(?:-(?P<ahead>\d+)-g[0-9a-f]{4,40})?(?P<dirty>)(?:-dirty)?$"))

    def any_github_link():
        return _patch(U, "release_url_ok",
                      lambda url, repo: str(url or "").startswith("https://github.com/"))

    def a_default_repository():
        return _patch(U, "settings", lambda cfg=None: ("someone/poolhound", ""))

    def forget_on_failure():
        return _patch(U, "load", lambda cfg=None: {})

    def follow_anywhere():
        return _patch(U, "API_HOST", "evil.example.com")

    def notice_in_the_public_footer():
        real = policies.footer_links
        return _patch(policies, "footer_links", lambda *a, **k: real(*a, **k) + (
            '<p class="sub" data-update="notice">poolhound v9.0.0</p>'))

    def mark_nothing():
        import importlib
        render = importlib.import_module("poolhound.render")
        return _patch(render, "UPDATE_NOTICE_MARK", r"data-update-never-matches")

    PROVES.extend([
        (K.t_newer_is_claimed_only_when_it_can_be_decided, dirty_counts_as_a_release,
         "a build with uncommitted changes compared as if it were a release"),
        (K.t_the_release_link_is_this_repositorys_on_github_only, any_github_link,
         "another repository's page put in the href"),
        (K.t_an_install_nobody_configured_asks_nobody, a_default_repository,
         "a repository asked about by an install nobody configured"),
        (K.t_a_failed_check_keeps_the_last_answer, forget_on_failure,
         "one unreachable morning erasing a known update"),
        (K.t_a_redirect_to_another_host_is_refused, follow_anywhere,
         "a redirect followed off api.github.com"),
        (K.t_the_update_notice_is_on_the_private_build_only, notice_in_the_public_footer,
         "the notice on the anonymous page"),
        (K.t_a_notice_that_reaches_the_public_build_is_refused, mark_nothing,
         "a leak list that no longer names the notice"),
        (K.t_only_a_public_checkout_ever_sets_the_repository,
         lambda: _break_source_file("config/config.example.toml",
                                    '# repo  = "owner/poolhound"',
                                    'repo  = "owner/poolhound"'),
         "a repository shipped in the example config"),
    ])


_register_updates()


def _register_not_due_yet():
    """A collector a deploy just added: excused only while its slot is ahead."""
    from . import review_deploy as R
    real = R._shell_function

    def with_body(fn):
        return lambda body, name: fn(real(body, name)) if name == "not_due_yet" \
            else real(body, name)

    def excuse_everything():
        return _patch(R, "_shell_function",
                      with_body(lambda src: "not_due_yet() { return 0; }\n"))

    def read_hours_as_octal():
        return _patch(R, "_shell_function",
                      with_body(lambda src: src.replace("10#$h", "$h").replace("10#$m", "$m")))

    PROVES.extend([
        (R.t_a_collector_not_yet_due_is_not_absent, excuse_everything,
         "every silent collector excused as not due yet"),
        (R.t_a_collector_not_yet_due_is_not_absent, read_hours_as_octal,
         "a 09 hour in the crontab read as bad octal"),
    ])


_register_not_due_yet()


def _register_lab_times():
    """A lab result under its own time, and a reader that looks past blanks."""
    import importlib
    from . import wguru as K
    from .. import collect_wg as W

    def stamp_everything_with_the_lab_time():
        real = W.lab_rows

        def one_time(wb, meas, fetched):
            return real({"labResultsTime": wb.get("labResultsTime")},
                        {t: {k: v for k, v in x.items() if k != "measureTime"}
                         for t, x in meas.items()}, fetched)
        return _patch(W, "lab_rows", one_time)

    def read_only_the_newest_row():
        render = importlib.import_module("poolhound.render")
        real = render.best_lab

        def newest_only(*sources, measures=None):
            return real(*[((s[-1] if s else {}) if isinstance(s, list) else s, n)
                          for s, n in sources], measures=measures)
        return _patch(render, "best_lab", newest_only)

    def no_steady_measures():
        render = importlib.import_module("poolhound.render")
        return _patch(render, "STEADY_MEASURES", {})

    def steady_across_sources():
        render = importlib.import_module("poolhound.render")
        real = render._steady

        def pooled(rows_, m, n):
            return real(rows_ + [{"measured": "2026-12-27", m: "90"}] * 3, m, n)
        return _patch(render, "_steady", pooled)

    PROVES.extend([
        (K.t_a_pod_misread_does_not_move_the_stabiliser, no_steady_measures,
         "stabiliser read from the newest reading alone, so a misread sets the target"),
        (K.t_a_pod_misread_does_not_move_the_stabiliser, steady_across_sources,
         "a median that pools readings it was not given"),
        (K.t_a_lab_result_is_kept_under_its_own_time, stamp_everything_with_the_lab_time,
         "new pod-tested results dated by the old lab time, and so dropped"),
        (K.t_a_lab_result_is_kept_under_its_own_time, read_only_the_newest_row,
         "a newest row with blanks hiding the salt measured before it"),
    ])


_register_lab_times()


def _register_mailed_sample_dates():
    """A mailed result on its sample day, and a sample date that is checked."""
    from . import wguru as K
    from .. import corrections as CORR

    def date_by_the_report_again():
        return _patch(CORR, "_dated", lambda r, sampled: r)

    def ignore_the_postings():
        return _patch(CORR, "postings", lambda cfg=None: [])

    def claim_the_newest_posting():
        # Newest posting first: the second result takes the first's day.
        def unsorted(results, explicit, posted):
            free = sorted(posted, reverse=True)
            for day in explicit.values():
                if day in free:
                    free.remove(day)
            paired = {}
            for r in sorted(r for r in results if r not in explicit):
                t = CORR._when(r)
                for day in free:
                    if day <= t.date().isoformat():
                        paired[r] = day; free.remove(day); break
            return paired, free
        return _patch(CORR, "pair_postings", unsorted)

    def believe_any_sample_date():
        return _patch(CORR, "check_sample_date", lambda value, result_at: (value, None))

    PROVES.extend([
        (K.t_a_mailed_result_is_placed_on_the_day_it_was_sampled, date_by_the_report_again,
         "a mailed result dated by when the lab reported it, outranking the pod"),
        (K.t_a_mailed_result_is_placed_on_the_day_it_was_sampled, believe_any_sample_date,
         "a sample date after its own result, or a year out, accepted"),
        (K.t_a_posted_sample_dates_the_result_it_becomes, ignore_the_postings,
         "a posted sample forgotten, so its result is dated on an estimate"),
        (K.t_a_posted_sample_dates_the_result_it_becomes, claim_the_newest_posting,
         "two samples in flight, each result dated by the other's posting"),
    ])


_register_mailed_sample_dates()


def _register_type_scale():
    from . import gates as G
    PROVES.append(
        (G.t_every_font_size_is_on_the_type_scale,
         lambda: _break_source_file("poolhound/style.py",
                                    "button, input, select, textarea { font-family:inherit; }\n",
                                    "button, input, select, textarea { font-family:inherit; }\n"
                                    ".drift { font-size:14px; }\n"),
         "a half-pixel-off size slipped back into the stylesheet"))


_register_type_scale()
