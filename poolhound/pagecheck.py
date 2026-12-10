"""Structural edits and checks on a rendered page: tab order and the opening
tab, sub-navigation, cutting elements out of the public build, and the
assertions every build must pass before it is written.
"""
import html, json, os, re, sys
from . import style
from .icons import icon, icon_for


def check_public_is_usable(page):
    """The public build must not ship a feature the public cannot operate.

    The Pool Volume Calculator is one of the four public tabs and the headline
    reason to visit the site. Every one of its buttons was inside a `.factions`
    row, and `body.no-api .factions .btn { display:none }` hid the lot whenever
    the page had no write token -- which on the public deployment is every
    visitor. So the calculator rendered as a form with no way to submit it,
    beside a note reading "Start it with bin/serve": an instruction addressed to
    a developer and shown to the public. It was invisible to every check the
    project had, because the markup was present and correct; only a browser on
    the real site could see it, and .click() on a display:none button reports
    success.

    So the rule is asserted here instead: a button that drives a route this
    product deliberately leaves public must carry `pure`, and `pure` must be
    exempt from the no-api rule.
    """
    from . import style
    css = style.CSS
    if "body.no-api .factions .btn:not(.pure)" not in css:
        raise ValueError(
            "the no-api rule no longer exempts .pure buttons, so the public "
            "volume calculator is hidden from the public again")
    for bid in ("design-calc", "shape-calc", "spa-calc"):
        m = re.search(r'<button[^>]*id="' + bid + r'"[^>]*>', page)
        if not m:
            continue                      # not in this build, which is fine
        if "pure" not in m.group(0).split("id=")[0]:
            raise ValueError(
                f"{bid} drives a public, pure route but is not marked `pure`, so "
                f"body.no-api hides it from every anonymous visitor")


def section_icon_coverage(page):
    """Which rendered `<h2>`s got an icon chosen for them, and which took the default.

    `icons.SECTION_ICONS` is a hand-maintained list of heading substrings, and
    `icon_for()` answers "list" for anything it does not recognise — so a
    heading that matches nothing and a heading deliberately given the list glyph
    are indistinguishable from the outside, and the miss is silent. Measured
    against the pages this build writes: 23 of 45 headings on the authenticated
    page and 14 of 30 on the public one match no key at all, which is not a
    fallback rate anybody chose.

    The table is READ here, never copied: a second list of substrings beside
    the first is the exact defect this project keeps finding. This returns the
    measurement so a check can pin it and say the number out loud, instead of
    the rate being a thing nobody has ever looked at.

    Returns (matched, uncovered_titles).
    """
    from .icons import SECTION_ICONS
    titles = [re.sub(r"<[^>]+>", "", m.group(1)).strip()
              for m in re.finditer(r"<h2>(.*?)</h2>", page, re.S)]
    uncovered = [t for t in titles
                 if not any(k in t.lower() for k, _ in SECTION_ICONS)]
    return len(titles) - len(uncovered), uncovered


def a11y_wiring(page):
    """Two ties that assistive technology needs and a reader never sees.

    DERIVED FROM THE RENDERED PAGE, not maintained beside it. Both of these are
    the shape of defect this project keeps finding — one fact spelled in two
    places — so neither is a list. The tabs are found by the role they already
    carry and matched to panels by the id convention the page already uses, and
    the status regions are found by the class the page already gives them.
    Applied after the public build has cut its private panels out, so nothing
    points at an element that is no longer in the file.

    1. STATUS MESSAGES WERE WATCHED BY NOTHING. Measured in a browser on both
       builds: `[aria-live], [role=status], [role=alert], output` matched ZERO
       elements. Every form on the page reports through a `.fmsg` span — the
       text that says "logged — reloading", "saved as the pool volume", or why a
       write was refused — and each one was written into the DOM with nothing to
       announce it, so a screen-reader user pressed a button that starts a gas
       heater or records a dose and got silence either way. A .fmsg that never
       changes announces nothing, which is why this can be applied to all of
       them rather than to a chosen few.

    2. THE TABS NAMED NO PANEL. role=tablist/tab/tabpanel were all present and
       the arrow keys worked, but no tab carried aria-controls and no panel
       carried aria-labelledby, so the relationship a screen reader uses to move
       from a tab to its content — and to say which section the content belongs
       to — was absent on all seven.

    Returns (page, statuses, tabs_tied) so the build can assert it did something.
    """
    n_status = 0
    def _status(m):
        nonlocal n_status
        el = m.group(0)
        if re.search(r'\brole\s*=\s*"', el):
            return el
        n_status += 1
        return el[: len(m.group(1)) + 1] + ' role="status"' + el[len(m.group(1)) + 1:]
    page = re.sub(r'<(span|div|p)\b(?=[^>]*\bclass="[^"]*\bfmsg\b[^"]*")[^>]*>',
                  _status, page)

    # The tab buttons, however their attributes are ordered — the same lesson
    # declared_tabs() records: attribute order is not something an author thinks
    # about, so it must not be something a rule depends on.
    tied = []
    def _tab(m):
        el = m.group(0)
        if not re.search(r'\brole\s*=\s*"tab"', el):
            return el
        t = re.search(r'\bdata-tab\s*=\s*"([a-z0-9_-]+)"', el)
        if not t or f'id="tab-{t.group(1)}"' not in page:
            return el          # a tab whose panel this build cut out
        tied.append(t.group(1))
        return el[:7] + f' id="tabbtn-{t.group(1)}" aria-controls="tab-{t.group(1)}"' + el[7:]
    page = re.sub(r'<button\b[^>]*>', _tab, page)
    for t in tied:
        page = re.sub(rf'(<div class="panel" id="tab-{t}")',
                      rf'\1 aria-labelledby="tabbtn-{t}"', page, count=1)
    return page, n_status, len(tied)


def check_svg_styles(page):
    """A tag-like token inside an SVG <style> discards every rule after it.

    An SVG <style> is FOREIGN CONTENT, not raw text like an HTML one: the parser
    ends the element at the first `<`, so a stray angle bracket -- in a comment,
    even -- silently throws away the rest of the stylesheet. It happened here:
    the word `<text>` inside a CSS comment took every .lbl/.ttl/.sm/.bx rule with
    it and the whole wiring diagram fell back to black on white, while the page
    rendered and looked entirely plausible. Exactly the class of failure this
    build step exists to catch, and it was invisible to every check we had.
    """
    for m in re.finditer(r"<svg\b.*?</svg>", page, re.S):
        for st in re.finditer(r"<style>(.*?)</style>", m.group(0), re.S):
            bad = re.search(r"<[a-zA-Z/!]", st.group(1))
            if bad:
                near = st.group(1)[max(0, bad.start() - 40): bad.start() + 40]
                raise ValueError(
                    "a tag-like token inside an SVG <style> ends the style "
                    "element and discards every rule after it: "
                    f"...{near.strip()}...")


def order_tabs(page, order):
    """Lay the nav out in `order`, and refuse if the two disagree.

    THE NAV ORDER IS DATA, NOT MARKUP. The buttons used to sit in the template
    in one fixed sequence and the public build simply deleted some of them,
    which meant the public order was whatever was left over -- Poolhound info
    third, on the page whose entire job is to be the first thing read.

    Refuses on a mismatch in either direction rather than silently dropping or
    appending: a button the order does not name would vanish from the page
    while remaining in the file, and an order naming a button that is not there
    is a rule protecting nothing. Both are the failure this project keeps
    finding, and both are cheap to detect here because the set is tiny.
    """
    m = re.search(r'(<nav class="tabs"[^>]*>)(.*?)(</nav>)', page, re.S)
    if not m:
        raise ValueError("no tab nav in the page to order")
    buttons = {}
    for b in re.finditer(r'<button role="tab" data-tab="(?P<t>[a-z]+)".*?</button>',
                         m.group(2), re.S):
        buttons[b.group("t")] = b.group(0)
    if set(buttons) != set(order):
        raise ValueError(
            f"the nav has tab button(s) {sorted(set(buttons) - set(order))} that "
            f"the order does not name, and the order names "
            f"{sorted(set(order) - set(buttons))} that the nav does not have. "
            f"A button missing from the order would be dropped from the page "
            f"without being removed from the build.")
    # THE DIVIDER, DRAWN FROM THE ORDER RATHER THAN WRITTEN INTO THE MARKUP.
    # The nav has two groups — the screens that operate the pool, then the ones
    # that explain it — and which button starts the second depends entirely on
    # this tuple. A class hand-placed in the template would be a second copy of
    # that decision, and it would be wrong on the public build, where the
    # group-start button is the FIRST button and a divider before it would be a
    # line hanging off the left edge of the bar.
    #
    # aria-hidden and not a tab: a tablist whose children are not all tabs is a
    # tablist an assistive technology may report wrongly, and removing it from
    # the accessibility tree entirely is what keeps that true.
    from .render import TAB_GROUP_START    # render owns the tab tuples
    out = []
    for i, t in enumerate(order):
        if t == TAB_GROUP_START and i:
            out.append('<span class="tabsep" aria-hidden="true"></span>')
        out.append(buttons[t])
    return page[:m.start(2)] + "\n  " + "\n  ".join(out) + "\n" + page[m.end(2):]


def set_default_tab(page, tab):
    """Open the page on `tab`: one selected button, one visible panel, matched.

    WRITTEN, NOT ASSUMED. The template can only carry one default, and there
    are two builds that want different ones -- so the public build used to
    inherit whatever the authenticated markup said and was only correct by
    coincidence. Worse, the coincidence was about to break: the tab the markup
    selected is now one the public build cuts out, which would have left a page
    with no selected tab and every panel hidden. Blank, valid, and serving.

    Every button and every panel is rewritten from this one argument, so the
    two cannot disagree, and the result is asserted below rather than trusted.
    """
    def button(m):
        want = "true" if m.group("t") == tab else "false"
        return re.sub(r'aria-selected="(?:true|false)"',
                      f'aria-selected="{want}"', m.group(0))

    page = re.sub(r'<button role="tab" data-tab="(?P<t>[a-z]+)".*?</button>',
                  button, page, flags=re.S)

    def panel(m):
        t, attrs = m.group("t"), re.sub(r"\s+hidden\b", "", m.group("attrs"))
        return f'<div class="panel" id="tab-{t}"{attrs}{"" if t == tab else " hidden"}>'

    page = re.sub(r'<div class="panel" id="tab-(?P<t>[a-z]+)"(?P<attrs>[^>]*?)>',
                  panel, page)

    selected = re.findall(
        r'<button role="tab" data-tab="([a-z]+)"[^>]*aria-selected="true"', page)
    shown = re.findall(r'<div class="panel" id="tab-([a-z]+)"(?![^>]*\shidden)', page)
    if selected != [tab] or shown != [tab]:
        raise ValueError(
            f"default tab {tab!r}: the page ended up with selected={selected} "
            f"and visible={shown}. Exactly one of each, and the same one, or "
            f"the page opens blank or opens on two things at once.")
    return page


def declared_tabs(html):
    """The data-tab value of every element carrying role="tab"."""
    out = set()
    for m in re.finditer(r'<button\b[^>]*>', html):
        el = m.group(0)
        if not re.search(r'\brole\s*=\s*"tab"', el):
            continue
        t = re.search(r'\bdata-tab\s*=\s*"([a-z0-9_-]+)"', el)
        if t:
            out.add(t.group(1))
    return out


def check_page(page, whole_page=False):
    """Refuse to write a page whose scripts or embedded data are broken.

    Both halves of this have already failed in practice. An apostrophe in "the
    water's resistance" ended a JavaScript string literal and took the entire
    script with it — tabs, forms, theme, everything — while the page still
    rendered and still looked correct in a screenshot. The failure is invisible
    unless the console is open, which is exactly the kind of thing a build step
    should catch instead of a person.

    JSON is checked always, because that needs nothing but the standard library.
    JavaScript is checked when node is installed — and the server's image now installs
    it, because for as long as it did not, the syntax check this docstring
    describes had never once run on the machine that renders the page after every
    sample, every write and every six hours from cron. It was exercised only on a
    laptop. A missing node is still not a hard error, because a released copy
    must be able to render without a JavaScript toolchain, but it is no longer
    SILENT: rendering without the check is a fact worth one line on stderr.
    """
    # ONE PASS OVER EVERY SCRIPT ELEMENT, BRANCHING ON ITS PARSED ATTRIBUTES.
    #
    # Both halves of this used to spell the JSON block as `id` before `type`,
    # including the "blocks not validated" guard that existed to catch a block
    # the pattern missed — so a block written `type="application/json" id="x"`
    # was invisible to the JSON check, invisible to the guard, and excluded from
    # the JavaScript check as well, which is every half of this function at once.
    # Attribute ORDER is not something an author thinks about, so it must not be
    # something the gate depends on. Nothing here matches a fixed spelling any
    # more: the attributes are read, and the branch is taken from what they say.
    #
    # Ids may contain hyphens — saved-shape, pool-templates, spa-templates — and
    # an earlier \w+ matched none of those, so the validator covered exactly the
    # two blocks that cannot vary and skipped the one built from the owner's own
    # data.
    ids, scripts, unchecked, odd = [], [], [], []
    for m in re.finditer(r"<script\b([^>]*)>(.*?)</script>", page, re.S):
        attrs, body = m.group(1), m.group(2)
        mt = re.search(r'\btype\s*=\s*"([^"]*)"', attrs)
        mi = re.search(r'\bid\s*=\s*"([^"]*)"', attrs)
        typ = (mt.group(1).strip().lower() if mt else "")
        sid = mi.group(1) if mi else "(no id)"
        if "src=" in attrs:
            unchecked.append(attrs.strip())
        elif typ == "application/json":
            ids.append(sid)
            try:
                json.loads(body)
            except json.JSONDecodeError as e:
                raise ValueError(f"embedded JSON '{sid}' is not valid: {e}") from None
        elif typ in ("", "text/javascript", "module"):
            scripts.append(body)
        else:
            # Not "fine" — unrecognised. A type this function does not know how
            # to check is a block nothing checks, which is the failure the whole
            # function exists to prevent.
            odd.append(f'{sid} (type="{typ}")')
    # Opening tags too, not only complete elements: a src= script that never
    # closes matches no element and would slip past the loop above.
    unchecked += [a.strip() for a in re.findall(r"<script\b([^>]*)>", page)
                  if "src=" in a and a.strip() not in unchecked]
    if odd:
        raise ValueError(
            f"script block(s) {odd} carry a type this gate does not know how to "
            f"validate, so nothing checked them. Add a branch for it here, or "
            f"use application/json.")
    if unchecked:
        raise ValueError(
            f"script tag(s) loading external source were not syntax checked: "
            f"{unchecked}. This page ships its own JavaScript; a src= here is "
            f"either a mistake or a dependency nothing validates.")
    # ONE EXECUTABLE INLINE SCRIPT PER BUILD. headers.csp_for_text() hashes
    # what it finds in the served file, so a second executable block would be
    # allowed by the policy simply by being there. The served side refuses to
    # hash more than one; this is the side that stops such a page being
    # written. A fragment (the selftest's) may carry none; a build may not.
    if len(scripts) > 1 or (whole_page and len(scripts) != 1):
        raise ValueError(
            f"the page carries {len(scripts)} executable inline <script> "
            f"element(s); each build must carry exactly one, because the "
            f"page's security policy allows whatever inline script it hashes. "
            f"Move the code into the one script, or make a data block "
            f"type=\"application/json\".")

    try:
        import shutil, subprocess, tempfile
        if not shutil.which("node"):
            print("  note: node not installed — inline JavaScript was NOT syntax "
                  "checked", file=sys.stderr)
            return
        for i, src in enumerate(scripts):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as f:
                f.write(src); path = f.name
            try:
                r = subprocess.run(["node", "--check", path],
                                   capture_output=True, text=True, timeout=15)
                if r.returncode != 0:
                    # The WHOLE message. node --check puts only `path:line` on
                    # its first line and the caret and the actual "SyntaxError:
                    # Unexpected identifier" on the next few, so keeping line one
                    # threw away the half that says what is wrong. The temp path
                    # is meaningless to a reader, so it is stripped out.
                    # Both spellings: macOS resolves /tmp to /private/tmp, so
                    # node reports a path that is not the string we opened, and
                    # a plain replace left "/private<inline script 0>".
                    hide = f"<inline script {i}>"
                    detail = r.stderr.strip()
                    for form in {path, os.path.realpath(path)}:
                        detail = detail.replace(form, hide)
                    detail = detail.strip()
                    raise ValueError(
                        f"inline script {i} has a syntax error:\n{detail}")
            finally:
                os.unlink(path)
    except subprocess.TimeoutExpired:
        # TimeoutExpired IS a SubprocessError, so the clause below swallowed it
        # and the build reported success having checked nothing. A node that
        # hangs is not the same fact as a node that is absent.
        print("  note: node --check timed out — inline JavaScript was NOT fully "
              "syntax checked", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as e:
        # Only "node could not be run" is expected here. Say which.
        print(f"  note: could not run node --check ({type(e).__name__}) — inline "
              f"JavaScript was NOT syntax checked", file=sys.stderr)


def strip_elements(page, opening_re, tag="div"):
    """Remove an element and everything inside it, counting nesting.

    A regex cannot do this, and the one that used to try got it wrong in the
    worst way: `<div class="refresh-wrap">.*?</div>\\s*</div>` stops at the
    SECOND closing tag, but that element nests three deep, so one `</div>` was
    left behind on every public build. A stray close tag does not look like an
    error — it silently reparents everything after it, which is how the header
    ended up with its controls dumped onto a line of their own below the page.

    Counting opens and closes is the only way to be right, and being right here
    matters more than usual: this is the function that decides what an anonymous
    visitor is allowed to see.
    """
    out, pos = [], 0
    for m in re.finditer(opening_re, page):
        if m.start() < pos:
            continue                       # inside something already removed
        out.append(page[pos:m.start()])
        depth, i = 1, m.end()
        open_tag, close_tag = f"<{tag}", f"</{tag}>"
        while depth and i < len(page):
            no = page.find(open_tag, i)
            nc = page.find(close_tag, i)
            if nc == -1:
                i = len(page); break       # unbalanced input: drop the rest
            if no != -1 and no < nc:
                depth += 1; i = no + len(open_tag)
            else:
                depth -= 1; i = nc + len(close_tag)
        pos = i
    out.append(page[pos:])
    return "".join(out)


def with_subnav(panel_html, panel_id):
    """Build a jump-list for a panel from the sections it actually contains.

    Derived rather than declared. A hand-written list of links is a second copy
    of the page structure, and the failure mode is silent: someone renames a
    section, the nav keeps pointing at the old anchor, and nothing complains.
    Reading the headings out of the rendered panel means the nav cannot describe
    a page that does not exist.

    Sections without an id get one from their heading, because an anchor nobody
    remembered to add is the commonest reason a jump-list has a dead entry.
    """
    out, items = [], []
    pos = 0
    for m in re.finditer(r'<section(?P<attrs>[^>]*)>\s*<h2>(?P<title>.*?)</h2>',
                         panel_html, re.S):
        attrs, title = m.group("attrs"), re.sub(r"<[^>]+>", "", m.group("title")).strip()
        sid = re.search(r'id="([^"]+)"', attrs)
        if sid:
            sid, new_attrs = sid.group(1), attrs
        else:
            sid = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40]
            sid = f"{panel_id}-{sid}"
            new_attrs = f' id="{sid}"' + attrs
        out.append(panel_html[pos:m.start()])
        out.append(f'<section{new_attrs}><h2>{icon(icon_for(title), 17, "h-ico")}'
                   f'<span>{title}</span></h2>')
        pos = m.end()
        items.append((sid, title))
    out.append(panel_html[pos:])
    body = "".join(out)
    if len(items) < 2:
        return body, ""
    links = "".join(
        f'<a href="#{sid}" data-jump="{sid}">{icon(icon_for(title), 14)}'
        f'<span data-label="{html.escape(title, quote=True)}">'
        f'{html.escape(title)}</span></a>' for sid, title in items)
    return body, f'<nav class="subnav" aria-label="Sections">{links}</nav>'
