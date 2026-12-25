"""The alert email: that it carries the facts, and that it owns no palette.

Every case here is a defect this feature shipped with or was one edit away
from. The email was plain text assembled at the call site, and adding a second
rendering is exactly the moment those become visible:

  * the body joined its parts with a filter testing `is not None` against
    values that are `""` when absent, so an alert with no subtitle and no link
    opened with two blank lines and carried a gap where the link was not;
  * it signed off `Sent by poolhound on {os.uname().nodename}` -- somebody's
    laptop on a workstation, a fresh random container id on the server;
  * the subject was `("[poolhound] " if not urgent else "[poolhound] ")`, a
    ternary whose branches are the same string, so the urgent marking somebody
    intended has never been applied;
  * `Date`, `Message-ID` and `Auto-Submitted` were all absent, because
    EmailMessage does not add them and send_message does not either;
  * the "can poolhound reach you" message existed TWICE, and the two copies
    had already drifted over how they describe the sender.

Discovered by selftest.cases() because the file is named checks/*.py.
"""
import os
import re

from ..selftest import check, in_deploy_tz, skipped


def _alert(**kw):
    from .. import mail
    base = dict(subject="Free chlorine is low", headline="Free chlorine is low",
                detail="Free chlorine 0.4 ppm is below the 1.9 floor.",
                facts=[("Free chlorine", "0.4 ppm"), ("pH", "7.9")],
                url="https://poolhound.example.com/#home", severity="critical")
    base.update(kw)
    return mail.Alert(**base)


def t_both_renderings_carry_every_fact():
    """The plain part is not an afterthought, and a check has to say so.

    This is the property that makes two renderings safe: a reader whose client
    refuses HTML must not be missing the reading the alert is ABOUT. Nothing
    structural prevents someone adding a row to the HTML table and not to
    text(), and the failure would be invisible to anyone reading in HTML --
    which is everyone who tests it.
    """
    from .. import mail
    print("\n  mail — the text part carries what the HTML part does")
    a = _alert()
    t, h = mail.text(a), mail.html(a)
    for k, v in a.facts:
        check(f"text carries {k!r}", k in t and v in t, True)
        check(f"html carries {k!r}", k in h and v in h, True)
    check("text carries the headline", a.headline in t, True)
    check("text carries the link", a.url in t, True)
    check("text names the severity in words", "CRITICAL" in t, True)
    # The word, not only the colour -- the same rule the equipment cards keep.
    check("html names the severity in words", "Critical" in h, True)


def t_absent_parts_leave_no_hole():
    """An alert with no detail, no facts and no link is not four blank lines."""
    from .. import mail
    print("\n  mail — nothing optional leaves a gap behind it")
    t = mail.text(mail.Alert(subject="Back within safe limits", severity="info"))
    check("no blank line opens the body", t.startswith("FOR INFORMATION:"), True)
    check("no run of three newlines anywhere", "\n\n\n" in t, False)
    check("and no dangling Dashboard label", "Dashboard:" in t, False)
    # The failure this replaces: `if x is not None` never filtered "".
    joined = "\n".join(x for x in ("", "", "m", "", "", "f") if x is not None)
    check("the old filter would have kept every empty string",
          joined.count("\n\n"), 2)


def t_the_email_owns_no_palette():
    """Every colour comes from style.CSS. No literal may live here.

    `tok()` used to take a per-call fallback -- `tok("ink", "#16202b")` -- and
    each one was a second copy of the value it stood in for, in the one place
    guaranteed not to be read while things work. They also hid a parse bug:
    the selector search matched the stylesheet's opening COMMENT, every
    fallback fired, and the severity chip rendered as a black pill with black
    text on it.

    Comments are blanked before looking, because this project writes its
    comments as the history of what went wrong and they legitimately quote the
    colours that were rejected.
    """
    import inspect
    from .. import mail, seams
    print("\n  mail — the palette is style.CSS's, and there is no second copy")
    # inspect.getsource, not open(): checks/structure breaks source-reading
    # detectors by patching it, and a detector it cannot break is a detector
    # nothing has shown to fire.
    code = seams._code_only(inspect.getsource(mail))
    check("no hex colour literal in mail.py's code",
          sorted(set(re.findall(r"#[0-9a-fA-F]{3,8}\b", code))), [])
    missing = [n for n in mail.NEEDED if n not in mail.TOKENS]
    check(f"style.CSS defines every token the email asks for "
          f"({len(mail.NEEDED)} asked, {len(mail.TOKENS)} defined)", missing, [])
    # The parse must find the LIGHT block, not one of the dark ones.
    check("the palette parsed is the light one", mail.TOKENS.get("panel"), "#ffffff")
    check("and not the dark one", mail.TOKENS.get("bg") == "#0f151c", False)


def t_headers_a_relay_will_not_add_for_us():
    """Date, Message-ID and Auto-Submitted, and the subject that was dead code."""
    from .. import mail
    print("\n  mail — the headers automated mail has to carry")
    msg = mail.build(_alert(urgent=True), "poolhound@pool.example.com",
                     ["someone@example.com"])
    for h in ("Date", "Message-ID", "Auto-Submitted"):
        check(f"{h} is set", bool(msg.get(h)), True)
    check("Auto-Submitted says auto-generated", msg.get("Auto-Submitted"),
          "auto-generated")
    check("Message-ID uses the sender's domain",
          msg.get("Message-ID").endswith("@pool.example.com>"), True)
    check("an urgent alert is marked urgent", msg.get("Importance"), "High")
    # The ternary whose branches were identical.
    check("a critical subject is distinguishable from an ordinary one",
          msg["Subject"] != mail.build(_alert(severity="info"),
                                       "p@e.example.com", ["a@b.example.com"])["Subject"],
          True)
    check("and still starts with the tag people filter on",
          msg["Subject"].startswith("[poolhound] "), True)


def t_the_multipart_is_the_shape_clients_expect():
    """text/plain FIRST, html second, and the logo related to the html."""
    from .. import mail
    print("\n  mail — multipart/alternative, plain first, logo by cid")
    msg = mail.build(_alert(), "poolhound@pool.example.com", ["a@b.example.com"])
    types = [p.get_content_type() for p in msg.walk()]
    check("the message is multipart/alternative", types[0], "multipart/alternative")
    check("plain comes before html", types.index("text/plain") <
          types.index("text/html"), True)
    if "image/png" not in types:
        skipped("the logo rides on the html part",
                "docs/poolhound-mark-email.png is not in this tree")
        return
    check("the logo is related to the html, not attached to the message",
          "multipart/related" in types, True)
    html = [p for p in msg.walk() if p.get_content_type() == "text/html"][0]
    check("and the html references it by cid",
          f"cid:{mail.LOGO_CID}" in html.get_content(), True)
    # A `data:` URI or an <svg> would render as nothing in Gmail.
    check("no data: URI image", "src=\"data:" in html.get_content(), False)
    check("no inline svg", "<svg" in html.get_content(), False)


def t_the_logo_is_a_real_png_of_the_right_size():
    from .. import brand
    from .. import config
    print("\n  mail — the committed logo")
    path = os.path.join(config.root(), "docs", "poolhound-mark-email.png")
    if not os.path.exists(path):
        skipped("the email logo is a valid PNG", "docs/ is not in this tree")
        return
    with open(path, "rb") as f:
        data = f.read()
    dims = brand.png_dimensions(data)
    check("it is a PNG", dims is not None, True)
    want = brand.RASTER_PX * 2          # rendered at 2x so 28px is crisp
    check(f"it is {want}x{want} (2x of RASTER_PX)", dims, (want, want))
    check("and small enough to attach to every alert", len(data) < 60000, True)


def t_html_escapes_what_it_interpolates():
    """A reading is vendor text and the subject is ours; both get escaped."""
    from .. import mail
    print("\n  mail — nothing interpolated reaches the markup raw")
    a = _alert(headline='pH <script>alert("x")</script> high',
               detail="a & b", facts=[("Pod status", "<b>RED</b>")])
    h = mail.html(a)
    check("the script tag is escaped", "<script>" in h, False)
    check("and shows as text", "&lt;script&gt;" in h, True)
    check("the ampersand is escaped", "a &amp; b" in h, True)
    check("vendor markup in a reading is escaped", "&lt;b&gt;RED&lt;/b&gt;" in h, True)


def t_one_copy_of_the_test_message():
    """Two copies had already drifted over how they name the sender."""
    import importlib, inspect
    print("\n  mail — the test message has one owner")
    for name in ("watch", "server"):
        src = inspect.getsource(importlib.import_module(f"poolhound.{name}"))
        check(f"{name}.py does not spell out a test body",
              "This is poolhound checking that it can reach you" in src, False)
        check(f"{name}.py calls mail.test_alert", "mail.test_alert" in src, True)
    from .. import mail
    a = mail.test_alert({"notify": {"smtp_host": "smtp.example.com",
                                    "smtp_port": 25, "smtp_tls": False}})
    labels = [k for k, _ in a.facts]
    check("it states the resolved sender", "Sending as" in labels, True)
    check("it states the relay", "Relay" in labels, True)
    # The drift itself: one copy described the sender as "the SMTP username".
    check("and never describes it as 'the SMTP username'",
          "the SMTP username" in mail.text(a), False)


def t_every_runtime_asset_is_actually_present():
    """A file the product READS is a fault wherever it is missing.

    MEASURED: every alert email since the move to the server went out with no
    logo. mail.send() reads docs/poolhound-mark-email.png and, not finding it,
    sends the rest rather than failing -- correct behaviour, and exactly why
    nothing ever said so. The Dockerfile copied docs/screenshots/cards/ and not
    that file, so it was never in the image.

    AND A CHECK DID SAY SOMETHING, in the one wording that reads as harmless.
    The multipart case above calls skipped(..., "docs/poolhound-mark-email.png
    is not in this tree"), which is right for a stripped checkout and means
    "this product cannot send a logo" in the image build. One sentence, two
    facts, and the louder one invisible.

    SO THIS DOES NOT SKIP. It is the image build's own gate -- `python -m
    poolhound.selftest` in the Dockerfile -- and a missing runtime asset must
    fail it rather than be reported as an absent document.
    """
    from .. import config
    print("\n  assets — every file the product reads at run time is here")
    missing = config.missing_runtime_assets()
    check(f"no declared runtime asset is missing ({len(missing)} absent)",
          missing, [])
    check("and some are actually declared",
          len(config.RUNTIME_ASSETS) >= 4, True)
    # EACH ONE NAMES ITS CONSEQUENCE, so a failure above says what breaks
    # rather than only which file is gone.
    check("every asset says what reads it",
          [r for r, why in config.RUNTIME_ASSETS.items() if not why], [])


def t_the_image_carries_every_runtime_asset():
    """What the code reads at run time, against what the Dockerfile copies.

    The other direction, and the one that catches the mistake at the moment it
    is made rather than after an image is built: a new asset added to
    RUNTIME_ASSETS and not to the Dockerfile is a product that works on a
    workstation and is quietly broken in production, which is this defect
    exactly.
    """
    import os
    import re
    from .. import config
    print("\n  assets — the image carries what the code reads")

    dockerfile = os.path.join(config.root(), "deploy", "Dockerfile")
    if not os.path.exists(dockerfile):
        # NOT A FAILURE AND NOT A PASS. deploy/ is not in the image, so this
        # comparison genuinely cannot be made there -- unlike the one above,
        # which can and must.
        skipped("runtime assets against the Dockerfile",
                "deploy/Dockerfile is not in this tree")
        return
    with open(dockerfile, encoding="utf-8") as f:
        copied = [m.group(1).rstrip("/") for m in
                  re.finditer(r"^COPY\s+(\S+)\s", f.read(), re.M)]
    check("the Dockerfile was parsed", len(copied) >= 4, True)
    uncopied = sorted(
        rel for rel in config.RUNTIME_ASSETS
        # A directory copied wholesale covers the paths beneath it.
        if not any(rel == c or rel.startswith(c + "/") or c.startswith(rel + "/")
                   for c in copied))
    check(f"every runtime asset is COPYed into the image ({len(uncopied)} not)",
          uncopied, [])


def _red_reading():
    """The reading that prompted this: RED from WaterGuru with the pod's two
    numbers fine, and the reasons only in the lab measures."""
    latest = {"free_cl": "4.7", "ph": "7.6", "status": "RED",
              "alerts": "Total Alkalinity low; Calcium Hardness low; "
                        "Saturation index very low"}
    lab = {"ta": {"value": 48.0, "source": "WaterGuru", "measured": "2026-10-03"},
           "ch": {"value": 180.0, "source": "WaterGuru", "measured": "2026-10-03"},
           "cya": {"value": 50.0, "source": "WaterGuru", "measured": "2026-10-03"},
           "salt": {"value": 2400.0, "source": "WaterGuru", "measured": "2026-10-03"},
           "saturation_index": {"value": -0.8, "source": "WaterGuru",
                                "measured": "2026-10-03"}}
    return latest, lab


def t_a_chemistry_alarm_names_the_reading_that_is_wrong():
    """SERIOUS above three numbers that were all fine.

    MEASURED: "WaterGuru is reporting RED" arrived with free chlorine 4.7, pH
    7.6 and the status -- and the vendor's reasons were alkalinity, calcium and
    the saturation index, none of which the email showed. Every measure now
    travels with its band and a verdict that leads the row.
    """
    from .. import watch
    from ..render import targets
    print("\n  watch — the chemistry email shows every reading and its range")
    latest, lab = _red_reading()
    facts, off = watch.chemistry_facts(latest, lab, targets(lab, "salt_cell"))
    rows = dict(facts)
    for name in ("Free chlorine", "pH", "Alkalinity", "Calcium", "Cyanuric acid",
                 "Salt", "Saturation index"):
        check(f"it carries {name}", name in rows, True)
    check("each measure states its target",
          all("target" in v for k, v in facts), True)
    check("the fine one says so first", rows["pH"].startswith("OK"), True)
    check("the low one says so first", rows["Alkalinity"].startswith("LOW"), True)
    check("a lab value carries its date", "3 Oct" in rows["Calcium"], True)
    check("and the ones outside their band are named",
          off, ["Alkalinity (low)", "Calcium (low)", "Salt (low)",
                "Saturation index (low)"])


def t_one_reading_is_one_email():
    """Two alarms about one reading were two emails.

    High pH and low salt each sent their own message, with its own headline
    and the same readings. They are now one, and both alarms are recorded as
    told by it -- so neither comes back as "new" on the next run.
    """
    from .. import watch
    print("\n  watch — one chemistry email per run, however many alarms")
    latest, lab = _red_reading()
    latest = dict(latest, ph="8.1")
    sent, state = [], {}
    files = {"readings.csv": [dict(latest, measured="2026-10-16T09:00:00-0700")],
             "lab.csv": [], "leslies.csv": [], "samples.csv": []}
    saved = {n: getattr(watch, n) for n in
             ("rows", "current_lab", "collector_health", "notify", "load_state",
              "save_state", "_watch_schedule", "_watch_anomalies")}
    try:
        watch.rows = lambda name: files.get(name, [])
        watch.current_lab = lambda *a, **k: lab
        watch.collector_health = lambda *a: []
        watch.notify = lambda **k: sent.append(k) or True
        watch.load_state = lambda cfg: state
        watch.save_state = lambda cfg, st: None
        watch._watch_schedule = watch._watch_anomalies = lambda *a, **k: (0, 0, 0)
        cfg = {"notify": {"filter": False}, "pool": {"sanitiser": "salt_cell"}}
        import datetime as dt
        now = dt.datetime(2026, 10, 16, 9, 30)
        rc, tally = watch._run(cfg, now, True, False)
        check("two alarms are one email", len(sent), 1)
        k = sent[0] if sent else {}
        check("its headline counts the rest",
              k.get("title", "").endswith(", and 1 more"), True)
        check("it carries both alarms",
              all(w in k.get("message", "") for w in ("Salt is", "pH is")), True)
        check("both are recorded as told",
              sorted(r["last_notified"] is not None
                     for r in state["chemistry"].values()), [True, True])
        sent.clear()
        watch._run(cfg, now + dt.timedelta(minutes=30), True, False)
        check("and the next run says nothing new", len(sent), 0)
        files["readings.csv"] = [{"measured": "2026-10-17T09:00:00-0700",
                                  "free_cl": "4.0", "ph": "7.5", "status": "GREEN"}]
        watch._run(cfg, now + dt.timedelta(hours=1), True, False)
        check("recovery is one email too", len(sent), 1)
        check("and names what recovered",
              "No longer in alarm: pH" in (sent[0].get("message", "") if sent else ""),
              True)
    finally:
        for n, f in saved.items():
            setattr(watch, n, f)


def t_waterguru_red_is_not_an_alarm():
    """SERIOUS every day over a status the pool did not earn.

    MEASURED: WaterGuru sat at RED from 30 Sep over alkalinity 45 and calcium
    from its own lab test, while Leslie's measured alkalinity 86 on 10 Oct, and
    free chlorine 4.7 and pH 7.6 were both fine. The vendor's roll-up is now
    reported in the daily lab email and is never an alarm on its own.
    """
    from .. import watch
    from ..render import targets
    print("\n  watch — WaterGuru's RED alone raises no alarm")
    latest = {"free_cl": "4.7", "ph": "7.6", "status": "RED",
              "alerts": "Total Alkalinity low; Calcium Hardness low"}
    lab = {"salt": {"value": 3690.0, "source": "Leslie's", "measured": "2026-10-10"},
           "cya": {"value": 38.0, "source": "Leslie's", "measured": "2026-10-10"}}
    check("a RED reading with every measure fine raises nothing",
          watch.chemistry_alarms(latest, lab, targets(lab, "salt_cell")), [])


def _daily_files():
    """A RED reading whose lab half comes from a WaterGuru test that a newer
    Leslie's test has overtaken -- the shape of the mail that prompted this."""
    return {
        "readings.csv": [{"measured": "2026-10-15T19:32:03Z", "free_cl": "4.7",
                          "ph": "7.6", "water_temp": "66", "status": "RED",
                          "alerts": "Total Alkalinity low; Calcium Hardness low"}],
        "lab.csv": [{"measured": "2026-09-30T21:23:52Z", "ta": "45", "ch": "292",
                     "cya": "35", "salt": "3838"}],
        "leslies.csv": [{"measured": "2026-10-10", "ta": "86", "ch": "291",
                         "cya": "38", "salt": "3690",
                         "sanitizer": "Salt 3000-4000"}],
    }


def _run_daily(files, state, outcome=True):
    """_daily_status against fixture files, with the SMTP send captured."""
    from .. import watch
    import datetime as dt
    sent = []
    saved = {n: getattr(watch, n) for n in
             ("rows", "send_email", "notifications_disabled")}
    try:
        watch.rows = lambda name: files.get(name, [])
        watch.send_email = lambda cfg, a: (sent.append(a) or (outcome, None))
        watch.notifications_disabled = lambda: False
        cfg = {"notify": {"email": True}, "pool": {"sanitiser": "salt_cell"}}
        # The email dates a lab test by the day it was at the POOL: 21:23Z on
        # 30 Sep is 1 Oct anywhere east of UTC+2:37, and the fixture's dates
        # and its naive `now` are both the pool's wall clock.
        with in_deploy_tz():
            tally = watch._daily_status(cfg, dt.datetime(2026, 10, 16, 17, 30),
                                        state, True)
    finally:
        for n, f in saved.items():
            setattr(watch, n, f)
    return sent, tally


def t_the_daily_status_is_two_emails():
    """One email for what the pod measured today, one for the lab results.

    The RED alarm mixed the two: a SERIOUS headline about the lab test above
    the pod's free chlorine and pH, with no band and no date for anything. The
    pod email carries only free chlorine and pH; the lab email carries every
    lab measure with its band, source and date, and WaterGuru's status with
    the test it was judged on.
    """
    print("\n  watch — the daily status splits the pod from the lab")
    sent, _ = _run_daily(_daily_files(), {})
    check("two emails", len(sent), 2)
    if len(sent) != 2:
        return
    water, lab = (dict(a.rows()) for a in sent)
    check("the pod email carries free chlorine and pH",
          ["Free chlorine", "pH"], [k for k in water if k in ("Free chlorine", "pH")])
    check("each with its band", all("target" in water[k]
                                    for k in ("Free chlorine", "pH")), True)
    check("and nothing from the lab, or the vendor's status",
          [k for k in water if k in ("Alkalinity", "Calcium", "WaterGuru status")], [])
    check("the lab email carries alkalinity from the newer test",
          lab.get("Alkalinity", "").startswith("OK · 86 ppm"), True)
    check("dated and attributed", "Leslie's, 10 Oct" in lab.get("Alkalinity", ""),
          True)
    check("WaterGuru's status is there with its reasons",
          lab.get("WaterGuru status", "").startswith("RED · Total Alkalinity low"),
          True)
    check("and the test it was judged on, with that test's number",
          "lab test of 30 Sep (alkalinity 45" in sent[1].detail, True)
    check("neither is SERIOUS when nothing is out of range",
          [a.severity for a in sent], ["info", "info"])


def t_the_daily_email_takes_copper_from_the_newest_test_that_measured_it():
    """The newest WaterGuru row is usually the pod's cassette, which carries
    alkalinity, calcium and stabiliser and no copper. The email read only that
    row, so copper fell through to an older Leslie's test: 0.5 from 17 Dec in
    the mail, under a mailed WaterGuru result of 18 Dec reading 0.1 -- while
    the page, which reads every row, said 0.1.
    """
    print("\n  watch — the lab email's copper is the newest test of copper")
    files = _daily_files()
    files["lab.csv"] = [
        {"measured": "2026-10-12T21:11:18Z", "ta": "91", "ch": "306",
         "cya": "35", "salt": "3829", "copper": "0.1"},
        {"measured": "2026-10-14T19:49:00Z", "ta": "64", "ch": "331",
         "cya": "45"}]
    files["leslies.csv"][0]["copper"] = "0.5"
    sent, _ = _run_daily(files, {})
    lab = dict(sent[1].rows()) if len(sent) == 2 else {}
    cu = lab.get("Copper", "")
    check("copper is WaterGuru's 0.1", "0.1 ppm" in cu, True)
    check("dated to its test, not Leslie's", "WaterGuru lab, 12 Oct" in cu, True)
    check("and alkalinity is still the pod's newer 64",
          "64 ppm" in lab.get("Alkalinity", ""), True)


def t_an_out_of_range_email_says_what_to_add():
    """A SERIOUS lab email said alkalinity was low and stopped there, leaving
    the reader to open the dashboard for the dose. The dose now follows the
    summary -- from actions(), the figure Home shows -- and only for the
    measures that email is about, and not at all without a volume.
    """
    print("\n  watch — an out-of-range email carries the dose")
    from .. import watch, actions as A
    from ..render import targets
    LAB = {"ta": {"value": 55.0, "source": "WaterGuru",
                  "measured": "2026-12-14T08:00:00+00:00"},
           "ch": {"value": 300.0, "source": "WaterGuru",
                  "measured": "2026-12-14T08:00:00+00:00"}}
    latest = {"ph": "8.0", "free_cl": "3.0", "measured": "2026-12-14T08:00:00+00:00"}
    TG = targets(LAB, "salt", "")
    lab_todo = watch.dose_guidance(latest, LAB, TG, 20000, 31.45, watch.LAB_DOSES)
    flat = lambda ds: [d["dose"] + " " + d["more"] for d in ds]
    want = next(a for a in A.actions(LAB, latest, TG, [], [], 20000, 31.45)
                if a.get("measure") == "ta")["dose"]
    check("low alkalinity gets the dose Home shows",
          [l for l in flat(lab_todo) if want in l and "bicarbonate" in l] != [], True)
    bic = next((l for l in flat(lab_todo) if "bicarbonate" in l), "")
    check("with the names it is sold under, from the catalogue",
          all(n in bic for n in ("Alkalinity Up", "baking soda", "Home Depot")), True)
    check("and the chemistry's own name is not repeated as a shelf name",
          bic.count("sodium bicarbonate"), 1)
    check("and the lab email prescribes no acid for today's pH",
          any("muriatic" in l for l in flat(lab_todo)), False)
    pod_todo = watch.dose_guidance(latest, LAB, TG, 20000, 31.45, watch.POD_DOSES)
    check("the water email prescribes acid for pH 8.0",
          any("muriatic" in l for l in flat(pod_todo)), True)
    check("no volume, no dose",
          watch.dose_guidance(latest, LAB, TG, None, 31.45), [])
    a = watch.lab_status(latest, LAB, {}, TG, None, lab_todo)
    ta_row = next(m for m in a.measures if m.name == "Alkalinity")
    check("the dose sits in the alkalinity row, with the problem",
          [t[0] for t in ta_row.todo], [d["dose"] for d in lab_todo])
    check("and only there", [m.name for m in a.measures if m.todo], ["Alkalinity"])
    from .. import mail
    txt = mail.text(a).splitlines()
    i = next(n for n, l in enumerate(txt) if l.strip().startswith("Alkalinity"))
    check("the plain part prints it under that row",
          "What to do: " + lab_todo[0]["dose"] in txt[i + 1], True)
    page = mail.html(a)
    check("the HTML draws it inside the row, before the next reading",
          page.index("Alkalinity") < page.index("What to do")
          < page.index("Calcium"), True)
    check("a dose with no row of its own is still said, as a paragraph",
          watch.attach_doses([], lab_todo)[0].startswith("Alkalinity is low: Add"),
          True)


def t_high_copper_is_flagged_with_a_sequestrant():
    """Copper read 0.5 ppm in three Leslie's tests in a row and nothing in the
    product said a word: it had no band, so no verdict, no row in the lab
    email and no card on Home. It is judged against a 0.3 ceiling now, and
    the remedy is a sequestrant at the bottle's starting rate -- with no
    predicted change to the reading, because a sequestrant makes none.
    """
    print("\n  watch — high copper is flagged, with a sequestrant")
    from .. import watch, actions as A, chemicals as CH
    from ..render import targets
    at = "2026-12-17T08:00:00+00:00"
    LAB = {"copper": {"value": 0.5, "source": "Leslie's", "measured": at},
           "ta": {"value": 80.0, "source": "Leslie's", "measured": at},
           "ch": {"value": 350.0, "source": "Leslie's", "measured": at}}
    latest = {"ph": "7.5", "free_cl": "4.0", "measured": at}
    TG = targets(LAB, "salt", "")
    card = next((a for a in A.actions(LAB, latest, TG, [], [], 20000, 31.45)
                 if a.get("measure") == "copper"), None)
    check("0.5 ppm copper puts a card on Home", card is not None, True)
    check("a thing to watch, not to do: the dose does not clear the reading",
          (card or {}).get("pri"), "watch")
    check("dosed at the label rate: a quart per 10,000 gal is 64 fl oz in 20,000",
          "64 fl oz" in (card or {}).get("dose", ""), True)
    check("a sequestrant predicts no change to the reading",
          CH.effects("sequestrant", 1, "qt", 100, 20000), {})
    check("and says why", bool(CH.CHEMICALS["sequestrant"].get("no_effect")), True)
    todo = watch.dose_guidance(latest, LAB, TG, 20000, 31.45, watch.LAB_DOSES)
    a = watch.lab_status(latest, LAB, {}, TG, None, todo)
    row = next((m for m in a.measures if m.name == "Copper"), None)
    check("the lab email carries a Copper row", row is not None, True)
    check("graded high", getattr(row, "state", None), "high")
    check("with the sequestrant in that row",
          any("sequestrant" in t[0] for t in getattr(row, "todo", [])), True)
    check("and the subject says so", "Copper (high)" in a.subject, True)
    check("but copper alone does not make the email serious", a.severity, "info")
    LAB["ta"]["value"] = 40.0
    check("alkalinity out as well still does",
          watch.lab_status(latest, LAB, {}, TG, None, todo).severity, "serious")
    LAB["ta"]["value"] = 80.0
    LAB["copper"]["value"] = 0.2
    check("0.2 ppm is inside the band: no card",
          [x for x in A.actions(LAB, latest, TG, [], [], 20000, 31.45)
           if x.get("measure") == "copper"], [])
    check("no volume, no dose",
          CH.label_dose("sequestrant", None), None)


def t_a_low_saturation_index_says_which_reading_to_fix():
    """The Saturation index row said LOW and nothing else: nothing is poured
    into an index, so no dose matched it. It now names the input holding it
    down and where fixing that would land it, at today's water temperature.
    """
    print("\n  watch — a low saturation index names its lever")
    from .. import watch, chemicals as CH
    from ..render import targets
    m = "2026-12-14T08:00:00+00:00"
    LAB = {k: {"value": v, "source": "WaterGuru", "measured": m}
           for k, v in (("ta", 52.0), ("ch", 361.0), ("cya", 54.0),
                        ("saturation_index", -0.5))}
    TG = targets(LAB, "salt", "")
    ins = {"ph": {"value": 7.7}, "ch": {"value": 361.0}, "ta": {"value": 52.0},
           "cya": {"value": 54.0}}
    now = CH.saturation_index(7.7, 47.0, 361.0, 52.0, 54.0, 3400)["lsi"]
    sat = {"now": {"temp_f": 47.0, "result": {"lsi": now}}, "inputs": ins,
           "tds": 3400}
    g = watch.saturation_guidance(TG, sat)
    check("one item, for the saturation index row",
          [d["measure"] for d in g], ["saturation_index"])
    if not g:
        return
    check("it names alkalinity, the input below its band",
          g[0]["dose"], f"Raise alkalinity to {TG['ta'][1]:.0f} ppm.")
    lands = CH.saturation_index(7.7, 47.0, 361.0, TG["ta"][1], 54.0, 3400)["lsi"]
    check("and where that lands the index, computed, not asserted",
          f"about {lands:+.2f}" in g[0]["more"], True)
    # The live case: a salt pool aiming alkalinity at 75, in 49°F water,
    # where fixing alkalinity still leaves the index just short.
    TG75 = dict(TG, ta=(60.0, 75.0, 120.0))
    s49 = dict(sat, now={"temp_f": 49.0, "result": {
        "lsi": CH.saturation_index(7.7, 49.0, 361.0, 52.0, 54.0, 3400)["lsi"]}})
    short = CH.saturation_index(7.7, 49.0, 361.0, 75.0, 54.0, 3400)["lsi"]
    check("the fixture is the short case", short < CH.LSI_BALANCED[0], True)
    more = watch.saturation_guidance(TG75, s49)[0]["more"]
    check("still short: the cold is named, and calcium offered, not ordered",
          "recovers as the water warms" in more
          and "only draining takes calcium back out" in more
          and "raise calcium as well" not in more, True)
    check("and warns off acid while alkalinity is low",
          "Don't add acid" in g[0]["more"], True)
    a = watch.lab_status({}, LAB, {}, TG, None, g)
    check("it sits in the Saturation index row",
          [m.name for m in a.measures if m.todo], ["Saturation index"])
    warm = dict(sat, now={"temp_f": 85.0, "result": {"lsi": 0.0}})
    check("a balanced index says nothing", watch.saturation_guidance(TG, warm), [])
    cold = {"now": {"temp_f": 40.0, "result": {"lsi": -0.4}}, "tds": 3400,
            "inputs": dict(ins, ta={"value": 100.0})}
    check("cold alone is said to be the cold",
          "cold water" in watch.saturation_guidance(TG, cold)[0]["dose"], True)


def t_the_daily_status_is_sent_once_per_reading():
    """Twice an hour is not daily.

    The watchdog runs every thirty minutes; the pair goes out on the first run
    after a reading and not again until the next one. A send that failed is
    offered again, for the reason every branch in watch.py gives.
    """
    print("\n  watch — the daily status goes once per reading, and retries")
    files, state = _daily_files(), {}
    _, tally = _run_daily(files, state, outcome=False)
    check("an undelivered pair is counted undelivered", tally, (2, 0, 2))
    again, _ = _run_daily(files, state)
    check("and offered again", len(again), 2)
    quiet, _ = _run_daily(files, state)
    check("but once delivered, not again for the same reading", len(quiet), 0)
    files["readings.csv"] = [dict(files["readings.csv"][0],
                                  measured="2026-10-16T19:32:03Z")]
    nxt, _ = _run_daily(files, state)
    check("and the next reading brings the next pair", len(nxt), 2)


def _paused_cfg(tmp, until):
    return {"notify": {"email": True, "email_min_severity": "info",
                       "paused_until": until,
                       "paused_since": "2026-10-16T12:00-07:00"},
            "paths": {"data": tmp}}


def _with_tmp_data(fn):
    """Run fn(tmp) with POOLHOUND_DATA pointed at a scratch directory, and the
    SMTP send captured rather than made."""
    import os, tempfile
    from .. import watch
    sent = []
    old_env = os.environ.get("POOLHOUND_DATA")
    saved = {n: getattr(watch, n) for n in ("send_email", "notifications_disabled")}
    with tempfile.TemporaryDirectory() as tmp:
        os.environ["POOLHOUND_DATA"] = tmp
        watch.send_email = lambda cfg, a, urgent=None: (sent.append(a) or (True, None))
        watch.notifications_disabled = lambda: False
        try:
            fn(tmp, sent)
        finally:
            for n, f in saved.items():
                setattr(watch, n, f)
            if old_env is None:
                os.environ.pop("POOLHOUND_DATA", None)
            else:
                os.environ["POOLHOUND_DATA"] = old_env


def t_a_pause_holds_alerts_and_sends_one_summary():
    """Asked for: pause email for a while, like the PetDoor's quiet hours --
    but a pause that loses a week of alerts is one nobody can trust, so what
    it holds is listed in one email when it ends, and the alarms that cost
    equipment or safety by morning get through regardless."""
    from .. import watch, mailpause
    print("\n  mail — a pause holds alerts, lets critical through, and summarises")

    def body(tmp, sent):
        cfg = _paused_cfg(tmp, mailpause.FOREVER)
        ok = watch.notify(title="WaterGuru has stopped", message="m", cfg=cfg,
                          severity="serious", urgent=True)
        check("a held alert counts as handled, not as a failed send", ok, True)
        check("and is not mailed", len(sent), 0)
        check("it is on the held list",
              [i["title"] for i in mailpause.held(cfg)], ["WaterGuru has stopped"])
        watch.notify(title="Free chlorine is 0.2 ppm", message="m", cfg=cfg,
                     severity="critical")
        check("a critical alarm still sends", [a.subject for a in sent],
              ["Free chlorine is 0.2 ppm"])
        watch.notify(title="Spa is too hot", message="m", cfg=cfg,
                     severity="serious", through_pause=True)
        check("so does one its caller says must get through", len(sent), 2)
        sent.clear()
        n, ok, _ = mailpause.flush(cfg, lambda a: (sent.append(a) or (True, None)))
        check("no summary while still paused", (n, len(sent)), (0, 0))
        cfg = _paused_cfg(tmp, "2020-01-01T00:00-08:00")      # long over
        check("a pause in the past is over", mailpause.paused(cfg), False)
        n, ok, _ = mailpause.flush(cfg, lambda a: (sent.append(a) or (True, None)))
        check("once over, ONE summary", (n, len(sent)), (1, 1))
        check("naming what was held",
              [v for _, v in sent[0].facts] if sent else [], ["WaterGuru has stopped"])
        check("and the list is cleared", mailpause.held(cfg), [])
    _with_tmp_data(body)


def t_a_failed_summary_is_offered_again():
    """The held list is cleared only by a summary that was delivered."""
    from .. import mailpause
    print("\n  mail — an undelivered summary keeps the held list")

    def body(tmp, sent):
        cfg = _paused_cfg(tmp, "")
        mailpause.hold(cfg, "Pool heater came on")
        mailpause.flush(cfg, lambda a: (False, "relay refused"))
        check("still held after a failed send",
              [i["title"] for i in mailpause.held(cfg)], ["Pool heater came on"])
    _with_tmp_data(body)


def t_a_pause_is_only_what_the_page_offers():
    """1, 8, 24 or 168 hours, or until resumed -- a duration nobody chose is
    refused rather than clamped into one they did not."""
    from .. import mailpause
    import datetime as dt
    print("\n  mail — pause durations")
    now = dt.datetime(2026, 10, 16, 12, 0)
    u = mailpause.updates_for(hours=8, now=now)
    t = mailpause._parse(u[("notify", "paused_until")])
    check("eight hours is eight hours", t, now + dt.timedelta(hours=8))
    check("until resumed is its own word",
          mailpause.updates_for(forever=True, now=now)[("notify", "paused_until")],
          mailpause.FOREVER)
    check("resume clears both",
          set(mailpause.updates_for(resume=True).values()), {""})
    try:
        mailpause.updates_for(hours=5, now=now)
        refused = False
    except ValueError:
        refused = True
    check("five hours is refused", refused, True)


def t_a_switched_off_group_is_a_choice_not_a_failure():
    """Settings > What is worth telling you about. "A source stops reporting"
    was a checkbox that nothing read; every group is now one notify() honours,
    and an unwanted alert is handled -- not retried every run as undelivered."""
    from .. import watch
    print("\n  mail — a group switched off sends nothing and fails nothing")

    def body(tmp, sent):
        cfg = {"notify": {"email": True, "email_min_severity": "info",
                          "collectors": False},
               "paths": {"data": tmp}}
        ok = watch.notify(title="WaterGuru has stopped", message="m", cfg=cfg,
                          severity="serious", group="collectors")
        check("handled", ok, True)
        check("and not sent", len(sent), 0)
        watch.notify(title="Spa heater came on", message="m", cfg=cfg,
                     severity="info", group="anomalies")
        check("another group still sends", len(sent), 1)
    _with_tmp_data(body)


def t_a_reading_is_drawn_on_its_range():
    """Asked for: colours, and the range shown with the value.

    Each reading in the HTML part is its value, a verdict pill coloured by
    the verdict, and a bar of its range with a marker where the value sits --
    while the plain part keeps the sentence, so a client with no HTML loses
    nothing but the drawing.
    """
    from .. import mail
    print("\n  mail — a reading is drawn on its range, in colour")
    a = mail.Alert(subject="Lab results", measures=[
        mail.Measure("Alkalinity", 45, " ppm", "low", (60, 90), "WaterGuru, 30 Sep"),
        mail.Measure("Calcium", 291, " ppm", "ok", (250, 450), "Leslie's, 10 Oct")])
    h = mail.html(a)
    check("the value is there", ">45<" in h and ">291<" in h, True)
    check("each verdict is a pill", all(w in h for w in (">LOW<", ">OK<")), True)
    check("coloured by its verdict",
          f"background:{mail.tok('badbg')};color:{mail.tok('bad')}" in h, True)
    check("the band's ends are labelled", all(f">{x}<" in h for x in ("60", "90", "250", "450")), True)
    check("a pin in the verdict's colour points at the value",
          f'color:{mail.tok("bad")};text-align:center">\u25bc' in h, True)
    check("and the bar has its tick and its green band",
          all(f"background:{mail.tok(k)}" in h for k in ("ink", "good", "line")), True)
    check("the source and date travel with it", "WaterGuru, 30 Sep" in h, True)
    t = mail.text(a)
    check("and the plain part still says it in words",
          "LOW · 45 ppm · target 60 to 90 · WaterGuru, 30 Sep" in t, True)
