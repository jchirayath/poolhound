"""The Control tab's Pool drain card: how long the rain says to drain, and
the buttons that open and close the valve.

docs/WATER-METERS.md, "Opening the drain". The suggestion is rendered, since
it is built from ended days of weather and finished drains; whether the valve
is open NOW is fetched by the page from /api/drain, because a render can
happen in a different process from the one serving and cannot know the valve
moved. The buttons send the ordinary `drain` command through /api/control,
so validation, the rate limit, audit.csv and the Pi's Guard apply as they do
to every press.
"""
from . import commands as CMD
from . import access, config, pool_shape, water
from .icons import icon
from .markup import esc


def _rows(name):
    from . import render as R
    return R.rows(name)


def section(cfg=None):
    cfg = cfg or config.load()
    try:
        meters = _rows(water.FILE)
    except Exception:                                    # noqa: BLE001
        meters = []
    try:
        weather = _rows("weather.csv")
    except Exception:                                    # noqa: BLE001
        weather = []
    sg = water.suggestion(weather, meters, cfg, pool_shape.load(cfg))
    words = water.drain_words(sg)
    mx = CMD.DRAIN_MAX_MIN
    pre = min(sg["minutes"], mx) if sg.get("minutes") else CMD.DRAIN_DEFAULT_MIN
    rate = (f"The drain runs at about {sg['gpm']:.2f} gal/min ({esc(sg['gpm_from'])})."
            if sg.get("gpm") else f"The drain's rate is not known: {esc(sg['gpm_from'])}.")
    return f'''
<section id="ctl-drain">
  <h2>Pool drain</h2>
  <p class="sub">Opens the drain valve for a number of minutes. The valve's own timer
  is set to that length first and read back, so the valve shuts itself on time even
  if the Pi, Home Assistant or this server goes away. The drain moves water only
  while the filter pump runs, so a pump that is off is started first and switched
  off again when the drain ends; a pump already running is left as it is. If
  the panel's own program stops the pump during a drain, it is started again for
  the rest of the drain; stopped again, or from poolhound, the drain closes. At most
  {mx} minutes a run, enough for a storm; a valve still open
  {water.OVERRUN_MIN} minutes past the run it was asked for is alerted. Only an
  {esc(access.ACTION_NEEDS["drain"])} can open it.</p>
  <div class="card" id="drain-card" data-max="{mx}" data-drain-device="{esc(CMD.DRAIN_DEVICE)}"
       data-need="{esc(access.ACTION_NEEDS["drain"])}"
       data-gpm="{sg['gpm'] or ''}">
    <p id="drain-sg"><b>Since the last drain.</b> {esc(words)}</p>
    <p class="sub">{rate} Rain is Open-Meteo's estimate for this location, not a
    gauge at the pool, and water off the deck is not in it.</p>
    <p class="sub" id="drain-state" aria-live="polite">Asking whether the valve is open&hellip;</p>
    <div class="factions">
      <label for="drain-min">Minutes</label>
      <input type="number" id="drain-min" min="1" max="{mx}" step="1" value="{pre}"
             placeholder="1–{mx}" aria-label="Pool drain — minutes to stay open, 1–{mx}">
      <button type="button" class="btn" id="drain-open"
              aria-label="Open the pool drain for the minutes given">{icon("check",14)} Open the drain</button>
      <button type="button" class="btn" id="drain-close"
              aria-label="Close the pool drain now">Close it now</button>
      <span class="fmsg" id="drain-msg"></span>
    </div>
  </div>
</section>'''
