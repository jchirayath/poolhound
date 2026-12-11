"""The schedule section of the Pool control tab, and the script that drives it.

WHY THIS IS NOT IN render.py OR panels.py

Both are large and both are edited constantly; the scheduler's markup and its
page script are one feature and are kept together here so that one change to
the feature is one diff. render.TEMPLATE carries a single `@@schedule_js@@`
inside a `priv:start`/`priv:end` pair, so the public build cuts it out with
every other private handler and the leak assertion still sees the routes if it
ever survives.

WHAT IS RENDERED AND WHAT IS FETCHED

Rendered: the form, whose choices come from the shared vocabulary -- what each
device can be told, which devices may carry "off after", what the safety net
is. Those are the same in every process and change only with a deploy or a
config edit.

Fetched, from /api/schedules: everything that is LIVE. What is due and when,
the pending auto-offs, what fired and what was missed, and whether the thread
that does it is alive. CLAUDE.md's rule, earned twice on this very tab: a
render happens in a different process from the one serving, and a list of
upcoming commands baked at 06:00 is wrong by 06:01.

Everything the server sends is put on the page with textContent. A schedule's
`by` is an identity from a proxy header and a refusal is the agent's own words.
"""

from . import commands as C, config, schedule
from .markup import esc  # the one owner; see markup.py


def _choices(cfg=None):
    """(value, label, kind, min, max) for every command a schedule may carry.

    From commands.catalogue() -- the same list the cards are built from -- so
    the form cannot offer something the agent would refuse. SWG/Boost is left
    out for the reason the Control tab gives: it is not a toggle.
    """
    cat = C.catalogue(cfg)
    out = [("all_off||", "Everything off", "off", None, None)]
    for dev, spec in cat["switches"].items():
        if dev == "SWG/Boost":
            continue
        out.append((f"set|{dev}|1", f"{spec['label']} on", "on", None, None))
        out.append((f"set|{dev}|0", f"{spec['label']} off", "off", None, None))
    # A heater's own switch -- POOL HEATER / SPA HEATER, the thing that stops
    # the burner (commands.HEATERS) -- beside its temperature below.
    for dev in C.HEATERS:
        lbl = cat["setpoints"][dev]["label"]
        out.append((f"heat|{dev}|1", f"{lbl} on", "on", None, None))
        out.append((f"heat|{dev}|0", f"{lbl} off", "off", None, None))
    for dev, spec in cat["setpoints"].items():
        if spec.get("read_only"):
            continue                    # shown on its card, never offered to set
        out.append((f"setpoint|{dev}", f"{spec['label']} to…", "set",
                    spec["min"], spec["max"]))
    return out


def after_select(device, cfg=None, idn=""):
    """The "then off after" control for one card, or "" if the device has none.

    Pre-selected to the configured default, because the safe choice should be
    the one that happens when nobody chooses. "Never" is the first option and
    says so; the household max-on net still applies to it, and the label says
    THAT too, because a person picking "never" on the spa heater should not be
    surprised three hours later.
    """
    cfg = cfg if cfg is not None else config.load()
    hours = schedule.auto_off_hours(cfg)
    if device not in hours:
        return ""
    offc = C.off_command(device)
    then = C.describe(offc, cfg)
    label = C.label_for(device, cfg)
    default = hours[device]
    opts = ['<option value="">never</option>'] + [
        f'<option value="{h:g}"{" selected" if h == default else ""}>'
        f'{h:g} h</option>' for h in schedule.OFF_AFTER_CHOICES]
    net = schedule.max_on_hours(cfg).get(device)
    netnote = (f' The household limit of {net:g} h applies whatever is chosen.'
               if net else "")
    return (f'<label class="ctl-after">Then {esc(then)} after '
            f'<select class="fsel ctl-offafter" id="{esc(idn)}" '
            f'aria-label="After switching the {esc(label)} on: {esc(then)} after">'
            f'{"".join(opts)}</select></label>'
            f'<p class="ctl-cool">An automatic off is an ordinary command, '
            f'audited as auto-off.{esc(netnote)}</p>')


def _mins(m):
    if m < 60:
        return f"{m} min"
    h = m / 60
    return f"{h:g} hour" + ("" if h == 1 else "s")


# One tap each: (what, minutes from now). Pump and everything at two hours,
# a heater at one -- a heater left on is the one that costs.
QUICK_OFFS = (("set|Filter_Pump|0", 120), ("heat|Pool_Heater|0", 60),
              ("heat|Spa_Heater|0", 60), ("all_off||", 120))


def quick_offs(cfg=None):
    """The one-tap shortcuts at the top of the schedule card: one-off OFFs
    counted from now (create's `in_min`). Only offs: an ON offered at one tap
    is a heater lit by a stray touch. Anything else is the sentence below."""
    labels = {v: lbl for v, lbl, k, _, _ in _choices(cfg) if k == "off"}
    return "".join(
        f'<button type="button" class="btn" data-what="{esc(v)}" data-in="{m}" '
        f'aria-label="Schedule now: {esc(labels[v])} in {_mins(m)}">'
        f'{esc(labels[v])} in {_mins(m)}</button>'
        for v, m in QUICK_OFFS if v in labels)


# THE "WHEN" LIST IS THE ONE PLACE BOTH KINDS OF SCHEDULE ARE CHOSEN. It used
# to be two cards asking the same two questions -- "Switch off later" counted
# from now, and the schedule form took a clock time -- so a person had to know
# which card they wanted before they could say what they wanted. A value is
# either "in:<minutes>" (create's `in_min`, counted on the server's clock) or a
# key of schedule.REPEATS, which reveals the date or time it needs.
WHEN_REPEATS = (("once", "on a date, at a time…"), ("daily", "every day at…"),
                ("weekdays", "on weekdays at…"), ("weekends", "at weekends at…"))


def when_options():
    soon = "".join(f'<option value="in:{m}"{" selected" if m == 120 else ""}>'
                   f'in {_mins(m)}</option>' for m in schedule.IN_MIN_CHOICES)
    later = "".join(f'<option value="{k}">{esc(w)}</option>'
                    for k, w in WHEN_REPEATS if k in schedule.REPEATS)
    return (f'<optgroup label="From now">{soon}</optgroup>'
            f'<optgroup label="At a set time">{later}</optgroup>')


def section(cfg=None):
    """The markup. Static except for what the vocabulary and config say."""
    cfg = cfg if cfg is not None else config.load()
    def _opt(v, lbl, k, lo, hi):
        rng = f' data-min="{lo}" data-max="{hi}"' if lo is not None else ""
        return f'<option value="{esc(v)}" data-kind="{k}"{rng}>{esc(lbl)}</option>'
    opts = "".join(_opt(*c) for c in _choices(cfg))
    after = '<option value="">never</option>' + "".join(
        f'<option value="{h:g}">{h:g} h</option>' for h in schedule.OFF_AFTER_CHOICES)
    autos = schedule.auto_off_hours(cfg)
    autos_txt = ", ".join(f"{C.label_for(d, cfg)} ({C.describe(C.off_command(d), cfg)})"
                          for d in autos) or "nothing"
    nets = schedule.max_on_hours(cfg)
    nets_txt = ("; ".join(f"{C.label_for(d, cfg)}: {h:g} hours, then "
                          f"{C.describe(C.off_command(d), cfg)}"
                          for d, h in nets.items())
                or "none is configured")
    return f'''
<section id="ctl-schedule">
  <h2>Scheduled, and switched off again</h2>
  <p class="sub">A schedule is a button pressed later: at the time, this server
  issues the ordinary command, through the same checks, cooldowns and audit as
  a press — recorded as <b>schedule</b>, not as the person who set it. Times are
  the pool's own clock, {esc(config.DEPLOY_TZ)}.</p>
  <p class="sub">Something switched <b>on</b> runs only within
  {schedule.GRACE_S // 60} minutes of its time; later than that it is recorded
  as missed and never run, because a heater lit hours late is lit for nobody.
  Something switched <b>off</b> that cannot be delivered is tried again until
  the panel reports it off, and somebody is told.</p>
  <p class="sub">The household limit, which applies to every press — here, at
  the wall panel or anywhere else, because it reads what the panel reports:
  {esc(nets_txt)}. It is set in <code>[schedule.max_on]</code> in config.toml,
  not on this page. Devices that can be switched off automatically:
  {esc(autos_txt)}.</p>
  <div class="v-warn" id="sched-dead" role="alert" hidden style="margin-bottom:14px"></div>
  <div class="card" id="sched-card">
    <h3 class="fh">Schedule something</h3>
    <form id="sched-form" class="form">
      <p class="sub">One tap, counted from now:</p>
      <div class="factions" id="quick-off">{quick_offs(cfg)}</div>
      <p class="sub">Or say what, and when:</p>
      <div class="frow">
        <label class="f"><span>What</span>
          <select id="sched-what" aria-label="What to do">{opts}</select></label>
        <label class="f f-sm" id="sched-val-wrap" hidden><span>To</span>
          <input type="number" id="sched-val" step="1"
                 aria-label="The temperature to set"></label>
        <label class="f f-sm"><span>When</span>
          <select id="sched-when" aria-label="When to do it">{when_options()}</select></label>
      </div>
      <div class="frow" id="sched-at-row" hidden>
        <label class="f f-sm" id="sched-date-wrap"><span>Date</span>
          <input type="date" id="sched-date" aria-label="The date it runs"></label>
        <label class="f f-sm" id="sched-time-wrap"><span>Time</span>
          <input type="time" id="sched-time" aria-label="The time it runs"></label>
      </div>
      <div class="frow" id="sched-after-wrap" hidden>
        <label class="f f-sm"><span>Then switch it off after</span>
          <select id="sched-after" aria-label="Switch it off again after">{after}</select></label>
      </div>
      <!-- What will happen, in words, redrawn on every change. Not a live
           region: it would speak on every keystroke; #sched-msg speaks. -->
      <p class="sched-says" id="sched-says"></p>
      <div class="factions">
        <button type="submit" class="btn primary" id="sched-add">Schedule it</button>
        <span class="fmsg" id="sched-msg" role="status"></span>
      </div>
    </form>
  </div>

  <h3 class="fh">Due</h3>
  <div class="scroll"><table>
    <thead><tr><th>Next</th><th>What</th><th>When</th><th>Set by</th><th></th></tr></thead>
    <tbody id="sched-list"><tr><td colspan="5" class="empty">Reading the schedule…</td></tr></tbody>
  </table></div>

  <h3 class="fh">Waiting to switch off</h3>
  <div class="scroll"><table>
    <thead><tr><th>Due</th><th>What</th><th>Why</th><th>Status</th><th></th></tr></thead>
    <tbody id="sched-offs"><tr><td colspan="5" class="empty">Reading the schedule…</td></tr></tbody>
  </table></div>

  <h3 class="fh">What ran, and what did not</h3>
  <div class="scroll"><table>
    <thead><tr><th>When</th><th>What</th><th>Outcome</th><th>Detail</th><th>By</th></tr></thead>
    <tbody id="sched-hist"><tr><td colspan="5" class="empty">Reading the schedule…</td></tr></tbody>
  </table></div>
  <p class="sub" id="sched-hist-note"></p>
  <!-- Not a live region: it restates its age on every poll, which a screen
       reader would announce every 20 s. #sched-dead is the one that speaks. -->
  <p class="sub" id="sched-alive"></p>
</section>'''


# The page script. A raw string so that `\\n` and regex escapes mean what they
# say in JavaScript -- the bug CLAUDE.md records breaking the page three times
# is a """ string that is NOT raw. No HTML is built from server values: every
# cell is a text node.
SCRIPT = r"""
/* ------------------------------------------------------------- schedules ---
   Everything here is fetched from /api/schedules, never baked: the render may
   come from a different process, and "next due" is stale the moment it is
   written. Built with textContent throughout -- `by` is an identity from a
   proxy header and a refusal is the agent's own words. */
(function () {
  var form = document.getElementById('sched-form');
  if (!form) return;
  var what = document.getElementById('sched-what');
  var valWrap = document.getElementById('sched-val-wrap');
  var val = document.getElementById('sched-val');
  var when = document.getElementById('sched-when');
  var atRow = document.getElementById('sched-at-row');
  var dateWrap = document.getElementById('sched-date-wrap');
  var date = document.getElementById('sched-date');
  var time = document.getElementById('sched-time');
  var afterWrap = document.getElementById('sched-after-wrap');
  var after = document.getElementById('sched-after');
  var msg = document.getElementById('sched-msg');
  var says = document.getElementById('sched-says');
  var AUTO = {}, last = null;

  /* "in:120" is two hours from now; anything else is a REPEATS key. */
  function soon() {
    return when.value.indexOf('in:') === 0 ? Number(when.value.slice(3)) : null;
  }
  function repeat() { return soon() === null ? when.value : 'once'; }

  function say(t, cls) { msg.textContent = t; msg.className = 'fmsg ' + (cls || ''); }

  function chosen() {
    var parts = what.value.split('|');
    var o = what.options[what.selectedIndex];
    return {action: parts[0], device: parts[1] || null,
            value: parts[0] === 'set' || parts[0] === 'heat' ? Number(parts[2])
                 : parts[0] === 'all_off' ? null : (val.value === '' ? null : Number(val.value)),
            kind: o ? o.getAttribute('data-kind') : '', opt: o};
  }

  /* The form shows only what applies: a value for a setpoint, a date for a
     one-off, an off-after for something being switched ON that has one. */
  function shape() {
    var c = chosen();
    valWrap.hidden = c.kind !== 'set';
    if (c.kind === 'set' && c.opt) {
      val.min = c.opt.getAttribute('data-min'); val.max = c.opt.getAttribute('data-max');
      val.placeholder = val.min + '–' + val.max;
    }
    atRow.hidden = soon() !== null;
    dateWrap.hidden = when.value !== 'once';
    var canAfter = c.kind !== 'off' && AUTO[c.device] !== undefined;
    afterWrap.hidden = !canAfter;
    if (!canAfter) after.value = '';
    sentence();
  }

  /* THE FORM READS BACK WHAT IT WILL DO, as one sentence, before anything is
     pressed -- the heater, every day, at its hour, then off two hours later.
     A form of selects is a puzzle; a sentence is a promise a person can check.
     The time from now is the browser's estimate for reading only -- the server
     counts `in_min` on its own clock. */
  function hm(v) {
    if (!v) return '';
    var p = v.split(':'), h = Number(p[0]);
    return ((h + 11) % 12 + 1) + ':' + p[1] + (h < 12 ? ' AM' : ' PM');
  }
  function words() {
    var c = chosen();
    if (!c.opt) return '';
    var w = c.opt.textContent.replace('…', c.value === null ? '…' : ' ' + c.value + '°');
    var m = soon();
    if (m !== null) {
      var t = new Date(Date.now() + m * 60000);
      var today = t.toDateString() === new Date().toDateString();
      w += ', ' + when.options[when.selectedIndex].textContent + ' (about '
        + hm(pad(t.getHours()) + ':' + pad(t.getMinutes())) + (today ? '' : ' tomorrow') + ')';
    } else if (when.value === 'once') {
      var d = date.value ? new Date(date.value + 'T12:00') : null;
      w += d ? ', on ' + d.toLocaleDateString([], {weekday: 'long', day: 'numeric', month: 'long'})
             : ', on a date';
      w += time.value ? ' at ' + hm(time.value) : '';
    } else {
      w += ', ' + when.options[when.selectedIndex].textContent.replace('…', ' ' + (hm(time.value) || '…'));
    }
    if (after.value && !afterWrap.hidden) {
      var off = c.opt.textContent.replace(/ on$/, ' off');
      w += ', then ' + off + ' after ' + after.value + (after.value === '1' ? ' hour' : ' hours');
    }
    return w + '.';
  }
  function sentence() { says.textContent = words(); }

  function pad(n) { return (n < 10 ? '0' : '') + n; }
  function countdown(iso) {
    if (!iso) return 'not due';
    var s = Math.round((new Date(iso).getTime() - Date.now()) / 1000);
    if (s <= 0) return 'due now';
    var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
    if (d) return 'in ' + d + ' d ' + h + ' h';
    if (h) return 'in ' + h + ' h ' + pad(m) + ' min';
    return 'in ' + m + ' min ' + pad(s % 60) + ' s';
  }
  function clock(iso) {
    if (!iso) return '';
    var t = new Date(iso);
    return t.toLocaleString([], {weekday: 'short', day: 'numeric', month: 'short',
                                 hour: '2-digit', minute: '2-digit'});
  }
  function cell(tr, text, cls) {
    var td = document.createElement('td');
    td.textContent = text == null ? '' : String(text);
    if (cls) td.className = cls;
    tr.appendChild(td);
    return td;
  }
  function empty(tb, text) {
    tb.textContent = '';
    var tr = document.createElement('tr');
    var td = cell(tr, text, 'empty'); td.colSpan = 5;
    tb.appendChild(tr);
  }
  function cancelButton(row, name) {
    var b = document.createElement('button');
    b.type = 'button'; b.className = 'btn';
    b.textContent = 'Cancel';
    b.setAttribute('data-sched-cancel', row.id);
    /* Named for what it cancels, so reaching it out of context still says
       which schedule it ends -- the On/Off defect bin/drive exists for. */
    b.setAttribute('aria-label', 'Cancel ' + name);
    if (!CANWRITE || (typeof RANK === 'number' && RANK < LEVELS.indexOf('operate'))) b.disabled = true;
    b.addEventListener('click', function () {
      if (!confirm('Cancel ' + name + '?')) return;
      b.disabled = true;
      post('/api/schedule/delete', {id: row.id}).then(function (res) {
        if (!res.ok) { say(res.j.error || 'refused', 'bad'); b.disabled = false; return; }
        say('cancelled: ' + name, 'ok');
        load();
      });
    });
    return b;
  }

  function draw(j) {
    last = j;
    AUTO = j.auto_off || {};
    /* The scene cards say which of their scenes are scheduled, from this same
       read -- one fetch, so the card and this list cannot disagree. */
    window.SCHEDULES = j.schedules;
    window.SCHEDULES_TZ = j.tz;
    if (window.onSchedules) window.onSchedules(j.schedules);
    shape();
    var tb = document.getElementById('sched-list');
    /* A scene's time window is one line here as it is on its card: the stop
       half is folded into its start's line, and the one Cancel ends both. */
    var started = {}, stopOf = {};
    j.schedules.forEach(function (s) {
      if (!s.window) return;
      if (s.action === 'scene') started[s.window] = true;
      else if (s.action === 'scene_stop') stopOf[s.window] = s;
    });
    var shown = j.schedules.filter(function (s) {
      return !(s.window && s.action === 'scene_stop' && started[s.window]);
    });
    if (!shown.length) empty(tb, 'Nothing is scheduled.');
    else {
      tb.textContent = '';
      shown.forEach(function (s) {
        var tr = document.createElement('tr');
        var stop = s.window && s.action === 'scene' ? stopOf[s.window] : null;
        if (stop) s = Object.assign({}, s, {when: s.when + ', stopped at '
          + (stop.repeat === 'once' ? stop.when.split(', ').pop() : stop.time)});
        cell(tr, countdown(s.next)).setAttribute('data-next', s.next || '');
        cell(tr, s.what + (s.then ? ', then ' + s.then + ' after ' + s.off_after_h + ' h' : ''));
        cell(tr, s.when);
        cell(tr, s.by);
        var td = document.createElement('td');
        td.appendChild(cancelButton(s, 'the schedule: ' + s.what + ', ' + s.when));
        tr.appendChild(td);
        tb.appendChild(tr);
      });
    }
    var to = document.getElementById('sched-offs');
    if (!j.autooffs.length) empty(to, 'Nothing is waiting to be switched off.');
    else {
      to.textContent = '';
      j.autooffs.forEach(function (o) {
        var tr = document.createElement('tr');
        cell(tr, countdown(o.due)).setAttribute('data-next', o.due || '');
        cell(tr, o.what + ' (' + o.label + ')');
        cell(tr, o.cause === 'max-on' ? 'household limit'
               : o.cause === 'schedule' ? 'a scheduled off, retrying'
               : o.cause === 'press' ? 'an off that did not take, retrying'
               : 'switched on by ' + o.by);
        cell(tr, o.sent_at ? 'sent, waiting for the panel'
               : (o.attempts ? 'not delivered yet, ' + o.attempts + ' attempt(s)' : 'waiting'),
             o.alerted ? 'bad' : '');
        var td = document.createElement('td');
        if (o.cancellable) td.appendChild(cancelButton(o, 'the automatic off: ' + o.what + ' (' + o.label + ')'));
        else td.textContent = 'set in config.toml';
        tr.appendChild(td);
        to.appendChild(tr);
      });
    }
    var th = document.getElementById('sched-hist');
    if (!j.history.length) empty(th, 'Nothing has run yet.');
    else {
      th.textContent = '';
      j.history.forEach(function (h) {
        var tr = document.createElement('tr');
        cell(tr, clock(h.at));
        cell(tr, h.what);
        cell(tr, h.outcome, h.severity === 'serious' ? 'bad' : '');
        cell(tr, h.detail);
        cell(tr, h.by);
        th.appendChild(tr);
      });
    }
    /* Never truncate without saying so. */
    document.getElementById('sched-hist-note').textContent =
      'Showing ' + j.history.length + ' of ' + j.history_total + ' entries kept'
      + (j.unreadable ? '. THE SCHEDULE FILE COULD NOT BE READ — nothing will run until a person looks at it.' : '.');
    alive(j.scheduler, j.runner);
  }

  /* Whether anything is going to run these at all. A thread that died inside
     a live server is exactly what the serving process can report. */
  function alive(sc, rn) {
    var el = document.getElementById('sched-alive');
    var dead = document.getElementById('sched-dead');
    /* Once the Pi has taken over, IT runs these: at the pool, whether or not
       this site is up. Its health arrives with its half-hourly report. */
    if (rn && rn.on_pi) {
      var p = rn.pi || {};
      var mins = rn.report_age_s == null ? null : Math.round(rn.report_age_s / 60);
      el.textContent = 'These run on the Pi at the pool, so they run when this site is down. '
        + (mins === null ? 'The Pi has not reported its scheduler yet.'
                         : 'It reported ' + (mins < 1 ? 'just now' : mins + ' min ago')
                           + (p.last_tick ? ', its scheduler looking every 20 s' : '') + '.')
        + (p.errors ? ' ' + p.errors + ' failed look(s), the last: ' + p.last_error : '')
        + (p.sync_error ? ' Its last sync failed: ' + p.sync_error + '.' : '');
      dead.hidden = !rn.stale;
      dead.textContent = rn.stale
        ? 'The Pi has not reported its scheduler recently. If its agent is down, nothing '
          + 'below will run and no automatic off will happen until it is back.'
        : '';
      return;
    }
    if (!sc) { el.textContent = ''; return; }
    var ago = sc.last_tick ? Math.round((Date.now() - new Date(sc.last_tick).getTime()) / 1000) : null;
    el.textContent = sc.running
      ? 'The scheduler checks every ' + sc.tick_s + ' s; last looked '
        + (ago === null ? 'not yet' : ago + ' s ago') + '.'
        + (sc.errors ? ' ' + sc.errors + ' failed look(s), the last: ' + sc.last_error : '')
      : 'The scheduler is not running in the process serving this page.';
    dead.hidden = !(sc.stale);
    dead.textContent = sc.stale
      ? 'The scheduler has not checked the clock recently, so nothing below will run '
        + 'and no automatic off will happen until it does. The server log says why.'
      : '';
  }

  function post(url, body) {
    return fetch(url, {method: 'POST', headers: postHeaders(), body: JSON.stringify(body)})
      .then(function (r) { return r.json().then(function (j) { return {ok: r.ok, j: j}; }); })
      .catch(function (e) { return {ok: false, j: {error: String(e.message || e)}}; });
  }

  /* Retried once: this server speaks HTTP/1.0, and a burst of fetches at
     load loses one now and then (see the command log's own note). */
  function ask(tries) {
    return fetch('/api/schedules', {cache: 'no-store'})
      .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
      .catch(function (e) {
        if (tries > 0 && typeof e !== 'number')
          return new Promise(function (res) { setTimeout(res, 250); })
            .then(function () { return ask(tries - 1); });
        return Promise.reject(e);
      });
  }
  function load() {
    return ask(1).then(draw).catch(function (e) {
      ['sched-list', 'sched-offs', 'sched-hist'].forEach(function (id) {
        empty(document.getElementById(id),
              e === 403 ? 'You may not read the schedule.' : 'The schedule could not be read.');
      });
    });
  }

  /* Scenes appear in "What" as their own group, offered by the Scenes
     section when it has read them -- fetched, so a scene saved in another
     tab is schedulable without a render. A scene carries its own "then off
     after", so the off-after control is hidden for one (shape() does it). */
  window.offerScenes = function (scenes) {
    var g = what.querySelector('optgroup[data-scenes]');
    if (g) g.parentNode.removeChild(g);
    if (!scenes || !scenes.length) return;
    g = document.createElement('optgroup');
    g.label = 'Scenes'; g.setAttribute('data-scenes', '1');
    scenes.forEach(function (sc) {
      var o = document.createElement('option');
      o.value = 'scene|' + sc.id + '|';
      o.setAttribute('data-kind', 'scene');
      o.setAttribute('data-heats', sc.steps.some(function (s) { return s.action === 'heat' && Number(s.value); }) ? '1' : '');
      o.textContent = 'Run the scene: ' + sc.name;
      g.appendChild(o);
      /* Its Stop, pressed later: an off, so no off-after and no gas
         question. Offered only for a scene that switches something on --
         the server refuses the rest, as the Stop button does. */
      if (sc.steps.some(function (s) { return (s.action === 'set' || s.action === 'heat') && Number(s.value); })) {
        var x = document.createElement('option');
        x.value = 'scene_stop|' + sc.id + '|';
        x.setAttribute('data-kind', 'off');
        x.textContent = 'Stop the scene: ' + sc.name;
        g.appendChild(x);
      }
    });
    what.appendChild(g);
  };
  if (window.SCENES) window.offerScenes(window.SCENES);
  what.addEventListener('change', shape);
  when.addEventListener('change', shape);
  [val, date, time, after].forEach(function (el) {
    el.addEventListener('input', sentence); el.addEventListener('change', sentence);
  });
  form.addEventListener('submit', function (e) {
    e.preventDefault();
    var c = chosen();
    var m = soon();
    if (c.kind === 'set' && c.value === null) { say('Type a temperature.', 'bad'); val.focus(); return; }
    if (m === null && !time.value) { say('Choose a time.', 'bad'); time.focus(); return; }
    if (when.value === 'once' && !date.value) { say('Choose a date.', 'bad'); date.focus(); return; }
    var body = {action: c.action, device: c.device, value: c.value, repeat: repeat(),
                off_after_h: after.value ? Number(after.value) : null};
    if (m !== null) body.in_min = m;
    else { body.time = time.value; body.at = date.value + 'T' + time.value; }
    var plan = words();
    /* Gas, scheduled, is the one worth a second look. */
    if ((c.device === 'Pool_Heater' || c.device === 'Spa_Heater' || c.device === 'Spa'
         || (c.kind === 'scene' && c.opt && c.opt.getAttribute('data-heats')))
        && c.kind !== 'off'
        && !confirm(plan + ' This happens whoever is home. Schedule it?')) return;
    say('saving…');
    post('/api/schedule', body).then(function (res) {
      if (!res.ok) { say(res.j.error || 'refused', 'bad'); return; }
      say('Scheduled: ' + plan + ' It is listed under Due, where it can be cancelled.', 'ok');
      load();
    });
  });

  /* The one-tap shortcuts: a one-off OFF, `in_min` from now by the server's
     clock. Dimmed for a reader without `operate` by access.UI's selector, as
     the rest of the form is; the server refuses regardless. */
  document.querySelectorAll('#quick-off button[data-what]').forEach(function (b) {
    b.addEventListener('click', function () {
      var p = b.getAttribute('data-what').split('|');
      say('saving…');
      post('/api/schedule', {action: p[0], device: p[1] || null,
                             value: p[0] === 'all_off' ? null : Number(p[2]),
                             repeat: 'once', in_min: Number(b.getAttribute('data-in'))})
        .then(function (res) {
          if (!res.ok) { say(res.j.error || 'refused', 'bad'); return; }
          say('Scheduled: ' + b.textContent + '. It is listed under Due, where it can be cancelled.', 'ok');
          load();
        });
    });
  });

  /* Sensible starting values: today, the next whole hour. */
  var now = new Date();
  /* The comment above promised the hour and only the date was ever set, so
     the time started empty -- and a 12-hour field typed as "07 00" is not a
     time until AM or PM is chosen too: the browser refused the form with
     "Invalid value" while the PM it showed was only its placeholder. */
  var next = new Date(now.getTime() + 3600000);
  next.setMinutes(0, 0, 0);
  date.value = next.getFullYear() + '-' + pad(next.getMonth() + 1) + '-' + pad(next.getDate());
  time.value = pad(next.getHours()) + ':00';
  shape();
  load();
  /* The countdowns tick locally; the list is re-read every half minute, and
     neither happens while the tab is hidden -- the one-second tick used to run
     regardless, rewriting cells nobody could see all night in a pocket. The
     visibility handler below reloads, which redraws them, on return. */
  setInterval(function () {
    if (document.hidden) return;
    document.querySelectorAll('#sched-list [data-next], #sched-offs [data-next]').forEach(function (td) {
      td.textContent = countdown(td.getAttribute('data-next'));
    });
  }, 1000);
  setInterval(function () { if (!document.hidden) load(); }, 30000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) load(); });
  window.reloadSchedules = load;
})();
"""
