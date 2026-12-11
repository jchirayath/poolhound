"""The Scenes section of the Pool control tab, and its script.

A scene is several controls in one tap -- "filter, sheer descent and pool
light", "spa session" -- run through /api/control as action "scene", which
server.command() expands into ordinary commands (scenes.py says why that is
the whole of the design). This module is the page half: the cards, the Run
button, and the editor.

RENDERED: the editor's rows, one per control, from the shared vocabulary --
which switches exist and what each heater's range is. Those change only with
a deploy. FETCHED, from /api/scenes: the scenes themselves and the templates,
because a scene saved in one tab must appear in another without a render.
Every name in a scene was typed by a person, so it goes in with textContent.
"""

from . import commands as C, schedule
from .markup import esc  # the one owner; see markup.py


def _rows(cfg):
    sw = []
    for dev, spec in C.SWITCHES.items():
        if dev == "SWG/Boost":
            continue                    # not a toggle; see panels.py
        lbl = esc(C.label_for(dev, cfg))
        sw.append(f'''<label class="f f-sm scene-row" data-device="{esc(dev)}" data-kind="switch">
          <span>{lbl}</span>
          <select aria-label="{lbl} in this scene">
            <option value="">leave as it is</option><option value="1">on</option><option value="0">off</option>
          </select></label>''')
    for dev in C.HEATERS:
        spec = C.SETPOINTS[dev]
        lbl = esc(C.label_for(dev, cfg))
        sw.append(f'''<div class="f f-sm scene-row" data-device="{esc(dev)}" data-kind="heater"
             data-min="{spec["min"]}" data-max="{spec["max"]}">
          <span>{lbl}</span>
          <select aria-label="{lbl} in this scene">
            <option value="">leave as it is</option><option value="heat">heat to…</option><option value="0">off</option>
          </select>
          <input type="number" min="{spec["min"]}" max="{spec["max"]}" step="1" hidden
                 aria-label="{lbl}: heat to, {spec["min"]}–{spec["max"]} °F" placeholder="{spec["min"]}–{spec["max"]} °F">
        </div>''')
    # Every other setpoint -- the pump's speed, the salt cell's output -- is a
    # number on its own, with no switch beside it. scenes.order_key runs it
    # after the pump is on, so a speed is never set on a pump about to start.
    for dev, spec in C.SETPOINTS.items():
        if dev in C.HEATERS or spec.get("read_only"):
            continue
        lbl = esc(C.label_for(dev, cfg))
        unit = esc(spec.get("unit", "°F"))
        sw.append(f'''<div class="f f-sm scene-row" data-device="{esc(dev)}" data-kind="setpoint"
             data-unit="{unit}" data-min="{spec["min"]}" data-max="{spec["max"]}">
          <span>{lbl}</span>
          <select aria-label="{lbl} in this scene">
            <option value="">leave as it is</option><option value="set">set to…</option>
          </select>
          <input type="number" min="{spec["min"]}" max="{spec["max"]}" step="1" hidden
                 aria-label="{lbl}: set to, {spec["min"]}–{spec["max"]}{unit}" placeholder="{spec["min"]}–{spec["max"]}{unit}">
        </div>''')
    return "".join(sw)


def section(cfg=None):
    from . import config
    cfg = cfg if cfg is not None else config.load()
    offs = "".join(f'<option value="{h:g}">{h:g} h</option>' for h in schedule.OFF_AFTER_CHOICES)
    return f'''
<section id="ctl-scenes">
  <h2>Scenes: several controls in one tap</h2>
  <p class="sub">Press several controls at once. A scene always runs in a safe
  order (the pump first, a heater last) and stops if any control is refused.
  &ldquo;Then switch off after&rdquo; leaves the filter pump to the panel's
  program. <b>Stop</b> switches off everything the scene switched on, the
  heaters first and the pump last.</p>
  <div class="scene-cards" id="scene-list"><p class="empty">Reading the scenes…</p></div>
  <p class="sub" id="scene-msg" role="status"></p>
  <div class="factions scene-new">
    <button type="button" class="btn" id="scene-new">New scene</button>
    <span class="sub">or start from:</span>
    <span id="scene-templates"></span>
  </div>

  <div class="card scene-editor" id="scene-editor" hidden>
    <h3 class="fh" id="scene-editor-title">New scene</h3>
    <div class="frow">
      <label class="f"><span>Name</span>
        <input type="text" id="scene-name" maxlength="40" aria-label="The scene's name"></label>
      <label class="f f-sm"><span>Then switch off after</span>
        <select id="scene-off" aria-label="Switch what this scene turns on off again after">
          <option value="">never</option>{offs}</select></label>
    </div>
    <div class="frow scene-rows">{_rows(cfg)}</div>
    <p class="scene-preview" id="scene-preview" aria-live="polite"></p>
    <div class="factions">
      <button type="button" class="btn primary" id="scene-save">Save the scene</button>
      <button type="button" class="btn" id="scene-cancel">Cancel</button>
      <span class="fmsg" id="scene-form-msg" role="status"></span>
    </div>
  </div>
</section>'''


# Raw, so `\\n` and regex escapes mean what they say in JavaScript.
SCRIPT = r"""
/* ------------------------------------------------------------------- scenes ---
   Fetched from /api/scenes, never baked. Names are a person's words: text
   nodes only. Running one is /api/control with action "scene". */
(function () {
  var list = document.getElementById('scene-list');
  if (!list) return;
  var msg = document.getElementById('scene-msg');
  var ed = document.getElementById('scene-editor');
  var nameIn = document.getElementById('scene-name');
  var offIn = document.getElementById('scene-off');
  var formMsg = document.getElementById('scene-form-msg');
  var preview = document.getElementById('scene-preview');
  var PUMP = 'Filter_Pump', last = null, editingId = null, outs = {}, offered = null;
  /* After a press the panel's answer reaches the list a few seconds later
     (the agent pushes a reading after each command), so look again then. */
  function followPanel() { setTimeout(load, 5000); setTimeout(load, 20000); }
  /* Drawn again when the first /api/health answer says who may act: one
     listener, registered once, not a timer re-armed by every draw. */
  var roleDrawn = false;
  if (typeof onHealth === 'function') onHealth(function () {
    if (roleDrawn) return;
    roleDrawn = true;
    if (last) draw(last);
  });

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function may() {
    return typeof CANWRITE === 'undefined' || (CANWRITE
      && !(typeof RANK === 'number' && RANK < LEVELS.indexOf('operate')));
  }
  function say(t, cls) { msg.textContent = t; msg.className = 'sub' + (cls ? ' ' + cls : ''); }
  function rowFor(dev) { return ed.querySelector('.scene-row[data-device="' + dev + '"]'); }
  function label(dev) { var r = rowFor(dev); return r ? r.querySelector('span').textContent : dev; }
  function stepWords(st) {
    var l = label(st.device);
    if (st.action === 'setpoint') {
      var r = rowFor(st.device);
      var u = r && r.dataset.unit != null ? r.dataset.unit : '°F';
      return l + ' to ' + st.value + u;
    }
    return l + (Number(st.value) ? ' on' : ' off');
  }
  function heats(sc) { return sc.steps.some(function (s) { return s.action === 'heat' && Number(s.value); }); }

  /* A SCENE'S SCHEDULES ON ITS OWN CARD, so nobody makes a second one for a
     scene that is already scheduled. Read from window.SCHEDULES, which the
     schedule section sets each time it reads /api/schedules; until it has,
     the line is left empty rather than claiming "not scheduled". */
  function schedLine(p, id) {
    var all = window.SCHEDULES;
    p.textContent = '';
    if (!all) return;
    var mine = all.filter(function (s) {
      return (s.action === 'scene' || s.action === 'scene_stop') && s.device === id;
    });
    if (!mine.length) { p.textContent = 'Not scheduled.'; return; }
    p.textContent = 'Scheduled: ' + mine.map(function (s) {
      return (s.action === 'scene_stop' ? 'stops ' : 'runs ')
        + (s.repeat === 'once' ? 'once, ' : '') + s.when;
    }).join(' · ') + '.';
  }
  window.onSchedules = function () {
    var ps = document.querySelectorAll('#scene-list [data-scene-sched]');
    for (var i = 0; i < ps.length; i++) schedLine(ps[i], ps[i].getAttribute('data-scene-sched'));
  };

  /* ---- the cards ---- */
  function card(sc) {
    var c = el('article', 'scene-card');
    c.setAttribute('aria-label', 'Scene ' + sc.name);
    c.appendChild(el('h4', 'scene-name', sc.name));
    var steps = el('p', 'scene-steps');
    sc.steps.forEach(function (st, i) {
      if (i) steps.appendChild(document.createTextNode(' → '));
      steps.appendChild(el('span', 'scene-step', stepWords(st)));
    });
    c.appendChild(steps);
    /* EVERY CARD SAYS WHAT HAPPENS AFTER IT RUNS. Only a scene with "then
       off after" used to carry this line, so one that had none looked as if
       something were missing rather than saying it stays on. */
    if (sc.off_after_h)
      c.appendChild(el('p', 'sub scene-then', 'Then off after ' + sc.off_after_h + ' h: '
        + (sc.then_off || []).join(', ') + '. The filter pump stays with the panel’s program.'));
    else if ((sc.stop || []).length)
      c.appendChild(el('p', 'sub scene-then',
        'No automatic off: everything stays on until it is stopped — with Stop, '
        + 'a schedule, or the panel’s own program.'));
    /* Its schedules, from the schedule section's own read (onSchedules). */
    var when = el('p', 'sub scene-sched');
    when.setAttribute('data-scene-sched', sc.id);
    schedLine(when, sc.id);
    c.appendChild(when);
    /* ONE BUTTON THAT FOLLOWS THE PANEL: Stop while the panel reports
       everything the scene switches on as on, Run otherwise. `running` is
       null when the panel has said nothing usable, and then both are offered
       rather than a guess. A scene that only switches things off has nothing
       to stop. */
    var canStop = (sc.stop || []).length > 0;
    var on = canStop && sc.running === true;
    if (on) c.appendChild(el('p', 'sub scene-state ok', 'On now, by the panel’s last reading.'));
    var acts = el('div', 'factions');
    var run = null, stop = null;
    if (!on) {
      run = el('button', 'btn primary', 'Run');
      run.type = 'button';
      run.setAttribute('aria-label', 'Run the scene ' + sc.name);
    }
    if (canStop && sc.running !== false) {
      stop = el('button', on ? 'btn primary' : 'btn', 'Stop');
      stop.type = 'button';
      stop.setAttribute('aria-label', 'Stop the scene ' + sc.name + ': switch off ' + sc.stop.join(', '));
    }
    /* To the schedule form below, this scene chosen: the one place a
       schedule is made. Absent when that form is not on the page. */
    var sched = null;
    if (document.getElementById('sched-form')) {
      sched = el('button', 'btn', 'Schedule…');
      sched.type = 'button';
      sched.setAttribute('aria-label', 'Schedule the scene ' + sc.name);
    }
    var edit = el('button', 'btn', 'Edit');
    edit.type = 'button';
    edit.setAttribute('aria-label', 'Edit the scene ' + sc.name);
    var del = el('button', 'btn', 'Delete');
    del.type = 'button';
    del.setAttribute('aria-label', 'Delete the scene ' + sc.name);
    [run, stop, sched, edit, del].forEach(function (b) { if (!b) return; b.disabled = !may(); acts.appendChild(b); });
    c.appendChild(acts);
    /* Kept across redraws: the list is re-read to follow the panel, and the
       outcome of the last press must not vanish with the old card. */
    var out = outs[sc.id];
    if (!out) {
      out = outs[sc.id] = el('div', 'scene-out');
      out.setAttribute('role', 'status');
    }
    c.appendChild(out);
    if (run) run.addEventListener('click', function () { runScene(sc, run, out); });
    if (stop) stop.addEventListener('click', function () { stopScene(sc, stop, out); });
    if (sched) sched.addEventListener('click', function () {
      /* The form's list is filled from the scenes this section last read,
         so a scene saved a moment ago is offered before it is chosen. */
      if (window.offerScenes) window.offerScenes(window.SCENES || []);
      if (!window.scheduleScene || !window.scheduleScene(sc.id))
        say('The schedule form could not find ' + sc.name + ' — reload the page.', 'bad');
    });
    edit.addEventListener('click', function () { openEditor(sc, sc.id); });
    del.addEventListener('click', function () {
      if (!confirm('Delete the scene ' + sc.name + '? A schedule that runs it will then do nothing.')) return;
      post('/api/scene/delete', {id: sc.id}).then(function (res) {
        if (!res.ok) { say(res.j.error || 'refused', 'bad'); return; }
        say('Deleted ' + sc.name + '.', 'ok'); load();
      });
    });
    return c;
  }

  function runScene(sc, btn, out) {
    var words = sc.steps.map(stepWords).join(', then ');
    var q = (heats(sc) ? 'This lights a gas heater — the most expensive thing the pool does.\n\n' : '')
          + 'Run ' + sc.name + ': ' + words + '?'
          + (sc.off_after_h ? '\n\nThen off again after ' + sc.off_after_h + ' h.' : '');
    if (!confirm(q)) return;
    btn.disabled = true;
    out.textContent = '';
    out.appendChild(el('p', 'scene-progress', 'Running… each control is pressed in turn.'));
    post('/api/control', {action: 'scene', device: sc.id}).then(function (res) {
      btn.disabled = !may();
      out.textContent = '';
      var j = res.j || {};
      var ul = el('ul', 'scene-ran');
      (j.ran || []).forEach(function (r) {
        ul.appendChild(el('li', 'ok', '✓ ' + r.what + (r.pending ? ' — sent, waiting for the panel' : ' — accepted')));
        /* The control cards below follow it to the panel's answer. */
        if (window.markPending && r.device)
          window.markPending(r.device, r.action === 'setpoint' ? String(r.value) : (Number(r.value) ? 'on' : 'off'),
                             r.action === 'setpoint');
      });
      if (!res.ok || (j.result && j.result.ok === false)) {
        var why = String(res.j.error || (j.result && j.result.error) || 'refused').replace(/\.+$/, '');
        /* The server already says "stopped at <step>: <reason>". */
        why = /^stopped at /i.test(why) ? 'Stopped at ' + why.slice(11) : 'Stopped: ' + why;
        ul.appendChild(el('li', 'bad', '✗ ' + why + '. Nothing after it was pressed.'));
      } else if (j.off_after_h) {
        ul.appendChild(el('li', null, 'Off again in ' + j.off_after_h + ' h — see “Waiting to switch off” below.'));
      }
      out.appendChild(ul);
      if (window.reloadSchedules) window.reloadSchedules();
      if (window.reloadHistory) window.reloadHistory();
      followPanel();
    });
  }

  /* Stop: the server switches off what the scene switched on, heaters first
     and the pump last, and holds the pump if a heater did not go off. */
  function stopScene(sc, btn, out) {
    if (!confirm('Stop ' + sc.name + '? This switches off: ' + sc.stop.join(', then ')
                 + '.\n\nThe filter pump goes off too, if the scene started it; the panel’s'
                 + ' program starts it again at its next time.')) return;
    btn.disabled = true;
    out.textContent = '';
    out.appendChild(el('p', 'scene-progress', 'Stopping… each control is switched off in turn.'));
    post('/api/control', {action: 'scene_stop', device: sc.id}).then(function (res) {
      btn.disabled = !may();
      out.textContent = '';
      var j = res.j || {};
      var ul = el('ul', 'scene-ran');
      (j.ran || []).forEach(function (r) {
        ul.appendChild(el('li', 'ok', '✓ ' + r.what + (r.pending ? ' — sent, waiting for the panel' : ' — accepted')));
        if (window.markPending && r.device) window.markPending(r.device, 'off', false);
      });
      if (j.not_stopped && j.not_stopped.length) {
        /* One line per reason: with no agent every off is refused for the
           same one, and saying it three times buries the pump line. */
        var groups = [], by = {};
        j.not_stopped.forEach(function (n) {
          if (!by[n.why]) { by[n.why] = []; groups.push(n.why); }
          by[n.why].push(n.label);
        });
        groups.forEach(function (why) {
          ul.appendChild(el('li', 'bad', '✗ Still on — ' + by[why].join(', ') + ': ' + why + '.'));
        });
      } else if (!res.ok || (j.result && j.result.ok === false)) {
        var why = String(j.error || (j.result && j.result.error) || 'refused').replace(/\.+$/, '');
        ul.appendChild(el('li', 'bad', '✗ ' + why.charAt(0).toUpperCase() + why.slice(1) + '.'));
      }
      out.appendChild(ul);
      if (window.reloadSchedules) window.reloadSchedules();
      if (window.reloadHistory) window.reloadHistory();
      followPanel();
    });
  }

  /* ---- the editor ---- */
  function stepsFromForm() {
    var steps = [];
    ed.querySelectorAll('.scene-row').forEach(function (r) {
      var dev = r.dataset.device, v = r.querySelector('select').value;
      if (v === '') return;
      if (r.dataset.kind === 'switch') { steps.push({action: 'set', device: dev, value: Number(v)}); return; }
      if (r.dataset.kind === 'setpoint') {
        var n = r.querySelector('input').value;
        steps.push({action: 'setpoint', device: dev, value: n === '' ? null : Number(n)});
        return;
      }
      if (v === '0') { steps.push({action: 'heat', device: dev, value: 0}); return; }
      var t = r.querySelector('input').value;
      steps.push({action: 'setpoint', device: dev, value: t === '' ? null : Number(t)});
      steps.push({action: 'heat', device: dev, value: 1});
    });
    return steps;
  }
  /* The order the server will run them in, said before saving. */
  function orderKey(st) {
    var on = st.action === 'setpoint' || Number(st.value);
    if (!on) return [0, st.action === 'heat' ? 0 : st.device === PUMP ? 2 : 1];
    return [1, st.device === PUMP ? 0 : st.action === 'setpoint' ? 2 : st.action === 'heat' ? 3 : 1];
  }
  function showPreview() {
    ed.querySelectorAll('.scene-row[data-kind="heater"]').forEach(function (r) {
      r.querySelector('input').hidden = r.querySelector('select').value !== 'heat';
    });
    ed.querySelectorAll('.scene-row[data-kind="setpoint"]').forEach(function (r) {
      r.querySelector('input').hidden = r.querySelector('select').value !== 'set';
    });
    var steps = stepsFromForm().sort(function (a, b) {
      var x = orderKey(a), y = orderKey(b); return x[0] - y[0] || x[1] - y[1];
    });
    preview.textContent = steps.length
      ? 'Runs: ' + steps.map(function (s) { return s.action === 'setpoint' && s.value == null ? label(s.device) + ' to ?' : stepWords(s); }).join(' → ')
      : 'Choose at least one control.';
  }
  function openEditor(sc, id) {
    editingId = id || null;
    document.getElementById('scene-editor-title').textContent = id ? 'Edit ' + sc.name : 'New scene';
    nameIn.value = sc ? sc.name : '';
    offIn.value = sc && sc.off_after_h ? String(sc.off_after_h) : '';
    ed.querySelectorAll('.scene-row').forEach(function (r) {
      r.querySelector('select').value = '';
      var i = r.querySelector('input'); if (i) i.value = '';
    });
    ((sc && sc.steps) || []).forEach(function (st) {
      var r = rowFor(st.device);
      if (!r) return;
      var sel = r.querySelector('select');
      if (st.action === 'set') sel.value = String(st.value);
      else if (st.action === 'heat') { if (!Number(st.value)) sel.value = '0'; else sel.value = 'heat'; }
      else if (st.action === 'setpoint') {
        sel.value = r.dataset.kind === 'setpoint' ? 'set' : 'heat';
        r.querySelector('input').value = st.value;
      }
    });
    formMsg.textContent = '';
    ed.hidden = false;
    showPreview();
    nameIn.focus();
  }
  ed.addEventListener('change', showPreview);
  ed.addEventListener('input', showPreview);
  document.getElementById('scene-new').addEventListener('click', function () { openEditor(null, null); });
  document.getElementById('scene-cancel').addEventListener('click', function () { ed.hidden = true; });
  document.getElementById('scene-save').addEventListener('click', function () {
    var steps = stepsFromForm();
    if (!nameIn.value.trim()) { formMsg.textContent = 'Give it a name.'; formMsg.className = 'fmsg bad'; nameIn.focus(); return; }
    if (!steps.length) { formMsg.textContent = 'Choose at least one control.'; formMsg.className = 'fmsg bad'; return; }
    if (steps.some(function (s) { return s.action === 'setpoint' && s.value == null; })) {
      formMsg.textContent = 'Give each heater a temperature, and each setting a value.'; formMsg.className = 'fmsg bad'; return;
    }
    var body = {name: nameIn.value.trim(), steps: steps, off_after_h: offIn.value ? Number(offIn.value) : null};
    if (editingId) body.id = editingId;
    formMsg.textContent = 'Saving…'; formMsg.className = 'fmsg';
    post('/api/scene', body).then(function (res) {
      if (!res.ok) { formMsg.textContent = res.j.error || 'refused'; formMsg.className = 'fmsg bad'; return; }
      ed.hidden = true;
      say('Saved ' + res.j.name + '.', 'ok');
      load();
    });
  });

  function post(url, body) {
    return fetch(url, {method: 'POST', headers: postHeaders(), body: JSON.stringify(body)})
      .then(function (r) { return r.json().then(function (j) { return {ok: r.ok, j: j}; }); })
      .catch(function (e) { return {ok: false, j: {error: String(e.message || e)}}; });
  }

  function draw(j) {
    last = j;
    list.textContent = '';
    if (!j.scenes.length) list.appendChild(el('p', 'empty', 'No scenes yet. Start from one below, or make your own.'));
    j.scenes.forEach(function (sc) { list.appendChild(card(sc)); });
    var tp = document.getElementById('scene-templates');
    tp.textContent = '';
    j.templates.forEach(function (t) {
      var b = el('button', 'btn scene-template', t.name);
      b.type = 'button';
      b.setAttribute('aria-label', 'Start a new scene from ' + t.name);
      b.disabled = !may();
      b.addEventListener('click', function () { openEditor(t, null); });
      tp.appendChild(b);
    });
    document.getElementById('scene-new').disabled = !may();
    window.SCENES = j.scenes;
    /* Only when the scenes themselves changed: rebuilt on every re-read, the
       schedule form would lose a scene somebody had just chosen in it. */
    var key = JSON.stringify(j.scenes.map(function (sc) { return [sc.id, sc.name, sc.steps]; }));
    if (window.offerScenes && key !== offered) { offered = key; window.offerScenes(j.scenes); }
  }
  function load() {
    return fetch('/api/scenes', {cache: 'no-store'})
      .then(function (r) { return r.ok ? r.json() : Promise.reject(r.status); })
      .then(draw)
      .catch(function (e) {
        if (last && e !== 403) return;   /* a dropped re-read keeps what is shown */
        list.textContent = '';
        list.appendChild(el('p', 'empty', e === 403 ? 'You may not read the scenes.' : 'The scenes could not be read.'));
      });
  }
  window.reloadScenes = load;
  load();
  /* Re-read every half minute while the tab is shown, so Run and Stop follow
     a press made at the wall panel or on poolhound local. */
  setInterval(function () { if (!document.hidden) load(); }, 30000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) load(); });
})();
"""
