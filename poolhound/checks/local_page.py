"""poolhound local: the salt cell's Set, and reloading the page.

The salt cell's output (SWG/Percent) was already a setpoint in the app, its
scenes and its schedules, and the agent's POST /poollocal/setpoint took any
setpoint that is not read-only. What poolhound local lacked was the box and
the Set. It now has them, through the same setter as the pump speed, so the
two cannot drift.

Reload is the page, not the panel (Refresh re-reads the panel). Saved to a
phone's home screen the page has no browser reload, so a new pool.html never
showed until the app was killed. It reloads itself when it has been away an
hour or on screen twelve, and never while it is in the middle of something.
"""
import os
import re

from .pumpspeed import _local_page
from ..selftest import check, skipped


def t_poolhound_local_sets_the_salt_cell_through_the_agent():
    print("\n  poolhound local — the salt cell's output has a Set, through the agent")
    from .. import commands as C
    page = _local_page()
    if page is None:
        skipped("poolhound local sets the salt cell", "deploy/ is not in this tree")
        return
    sp = C.SETPOINTS.get("SWG/Percent") or {}
    check("the salt cell is a settable setpoint the agent will take",
          (bool(sp), bool(sp.get("read_only"))), (True, False))
    check("the page has its box and its Set",
          ('id="swg-form"' in page, 'id="swg-val"' in page, 'id="swg-set"' in page), (True, True, True))
    check("and sends it to the agent under its own device id, not straight to AqualinkD",
          ("device: 'SWG/Percent'" in page, "post('setpoint', {device: o.device, value: want})" in page),
          (True, True))
    check("one setter for the pump speed and the salt cell, so they cannot drift",
          ("function setSpeed(" in page, "function setSettable(" in page), (False, True))
    check("0% is asked about first, because it makes no chlorine",
          "want !== 0 || window.confirm(" in page, True)
    check("its form follows the agent's catalogue, read-only included",
          "paintSettables();" in page and "f.hidden = !sp || !!sp.read_only;" in page, True)


def t_poolhound_local_offers_every_setpoint_and_the_apps_names():
    print("\n  poolhound local — every setpoint the app has, and the app's circuit names")
    from .. import commands as C
    page = _local_page()
    if page is None:
        skipped("poolhound local's setpoints and names", "deploy/ is not in this tree")
        return
    block = page.split("var SETTABLE = {", 1)[-1].split("\n  };", 1)[0]
    on_page = set(re.findall(r"device: '([^']+)'", block))
    # Read-only ones too: the page says why there is no Set, as the app does.
    check("a box for every setpoint in the shared vocabulary, and nothing else",
          sorted(on_page), sorted(C.SETPOINTS))
    check("each with its form, box and Set",
          [k for k in re.findall(r"^    (\w+): \{?", block, re.M)
           if not all(f'id="{k}-{p}"' in page for p in ("form", "val", "set"))], [])
    check("circuit tiles take the app's names ([circuits]) through the agent's catalogue",
          ("function circuitName(" in page, "NAMES[id] || { name: dev.name }" in page,
           "'Sheer Descent'" in page), (True, False, False))


def t_poolhound_local_reloads_but_never_mid_task():
    print("\n  poolhound local — Reload page, by hand and by itself, never mid-task")
    page = _local_page()
    if page is None:
        skipped("poolhound local reloads", "deploy/ is not in this tree")
        return
    check("a Reload page button beside Refresh, and it reloads the page",
          ('id="reload"' in page, "location.reload();" in page), (True, True))
    check("it reloads itself after an hour away and twelve on screen",
          ("AWAY_MS = 60 * 60 * 1000" in page, "STALE_MS = 12 * 60 * 60 * 1000" in page), (True, True))
    check("and only when idle",
          "function autoReload(why) {\n    if (!idle()) return;" in page, True)
    check("idle means no press waiting, no switch busy, no form open, nothing typed",
          ("if (setting > 0) return false;" in page,
           "if (document.querySelector('details.form[open]')) return false;" in page,
           "a.tagName === 'INPUT'" in page),
          (True, True, True))


# WHAT MAY DIFFER between the page checked here and the page the Pi serves:
# the household's own names for it, line for line, and the note at the top of
# this copy saying what it is. Nothing else -- every other line is code.
# @@PI@@ is the Pi's own name, read from the installed copy's <title> rather
# than written here: this repository is publishable and the Pi's hostname is a
# fact about one household.
LOCAL_PAGE_BRANDING = (
    ("<title>poolhound local — pool &amp; spa</title>", "<title>Pool — @@PI@@</title>"),
    ('  <div class="mark"><b>poolhound</b><span> local · jandy pda-6</span></div>',
     '  <div class="mark"><b>pool</b><span> / jandy pda-6</span></div>'),
    ('  <a class="back" href="/">← home</a>', '  <a class="back" href="/">← @@PI@@</a>'),
    ('<footer><div class="wrap">poolhound local · commands sent by device ID</div></footer>',
     '<footer><div class="wrap">@@PI@@ · pool control · commands sent by device ID</div></footer>'),
)
_PI_TITLE = re.compile(r"<title>Pool — ([^<]{1,64})</title>")


def _installed_page():
    """The Pi's configuration repository's copy (its caddy/site/pool.html is
    what its provisioning puts on the Pi): POOLHOUND_INSTALLED_LOCAL_PAGE, or
    the one checkout beside this one that holds such a file. None if neither."""
    named = os.environ.get("POOLHOUND_INSTALLED_LOCAL_PAGE")
    if named:
        return os.path.expanduser(named)
    import glob
    found = sorted(glob.glob(os.path.expanduser("~/code/*/caddy/site/pool.html")))
    return found[0] if len(found) == 1 else None


def _as_installed(reference, pi="@@PI@@"):
    """The reference page with the installed copy's branding, and without the
    note that says what the reference copy is."""
    lines = reference.split("\n")
    if "  WHAT THIS FILE IS." in "\n".join(lines):
        start = next(i for i, l in enumerate(lines) if l.startswith("  WHAT THIS FILE IS."))
        end = next(i for i in range(start, len(lines)) if not lines[i].strip())
        del lines[start:end + 1]
    mapping = {a: b.replace("@@PI@@", pi) for a, b in LOCAL_PAGE_BRANDING}
    return "\n".join(mapping.get(l, l) for l in lines)


def t_the_pi_serves_the_page_these_checks_read():
    """Every check of poolhound local reads deploy/poolhound-local.html; the Pi
    serves its configuration repository's caddy/site/pool.html, and each is changed by hand in its
    own repository. They agreed when this was written -- but a fix that landed
    in one and not the other would pass every check here while the Pi went on
    serving the page without it. Compared line for line, with only the
    branding above allowed to differ."""
    import difflib
    from .. import config
    ref = os.path.join(config.root(), "deploy", "poolhound-local.html")
    inst = _installed_page()
    if not os.path.exists(ref):
        skipped("the Pi's copy of poolhound local", "deploy/ is not in this tree")
        return
    if not inst or not os.path.exists(inst):
        skipped("the Pi's copy of poolhound local",
                "no installed copy found (set POOLHOUND_INSTALLED_LOCAL_PAGE)")
        return
    with open(inst, encoding="utf-8") as f:
        installed = f.read()
    m = _PI_TITLE.search(installed)
    with open(ref, encoding="utf-8") as f:
        want = _as_installed(f.read(), m.group(1) if m else "@@PI@@").split("\n")
    got = installed.split("\n")
    drift = [l for l in difflib.unified_diff(want, got, "reference, branded", "installed",
                                             n=0, lineterm="")
             if l[:1] in "+-" and not l.startswith(("+++", "---"))][:6]
    check("the installed page is the reference page, branding apart", drift, [])


def _break_the_reference_page():
    """A change to the reference page that the installed copy never got."""
    from .structure import _break_source_file
    return _break_source_file("deploy/poolhound-local.html", "function setSettable(",
                              "function setSettableChanged(")


def _register():
    from .structure import PROVES
    PROVES.append((t_the_pi_serves_the_page_these_checks_read, _break_the_reference_page,
                   "a fix to the reference page the Pi's copy never got"))


_register()
