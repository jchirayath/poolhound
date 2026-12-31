# Water in and water out: the fill and drain meters

Two RESTMO water meters, one on the fill line and one on the drain line, and
the drain's smart valve, are read by the Pi's agent through Home Assistant,
pushed to the server as each meter's run counter, and used in three places:
the chemistry fits (dilution in gallons instead of inches), the pool's volume
(two measurements that do not depend on any dose), and a water balance that
finally says where the water went.

The parts, as this install has them: RESTMO's battery Bluetooth meter on each
line ([listing](https://www.amazon.com/dp/B0DS28CJGR),
[manual](https://manuals.plus/restmo/o-wm-2-bt-smart-water-flow-meter-manual);
RESTMO has no site of its own), a Diivoo valve controller on the drain, a
Tuya Bluetooth gateway on the house Wi-Fi, and
[Home Assistant](https://www.home-assistant.io/) on the Pi reading them
through [xtend_tuya](https://github.com/azerty9971/xtend_tuya).
[tuya-local](https://github.com/make-all/tuya-local) is the route with no
cloud in it, and is untried here.

```mermaid
flowchart LR
    MAINS["Mains water"] --> AUTO["Autofill valve<br/><i>opens when the level drops</i>"]
    AUTO --> FM["<b>RESTMO meter</b><br/>role fill"]
    FM --> POOL[("<b>The pool</b><br/>and the spa")]
    RAIN["Rain<br/><i>weather.csv, inches a day</i>"] -.-> POOL
    POOL -.-> EVAP["Evaporation, splash, leaks<br/><i>inferred from the balance</i>"]
    POOL --> PUMP["Filter pump<br/><i>the drain is teed off it;<br/>drainpump.py starts it</i>"]
    PUMP --> VALVE["<b>Diivoo drain valve</b><br/>role valve<br/><i>shuts on its own timer</i>"]
    VALVE --> DM["<b>RESTMO meter</b><br/>role drain"]
    DM --> WASTE["Waste"]
    POOL -.-> BW["Backwash<br/><i>another outlet, not metered</i>"]

    classDef metered fill:#eef4fb,stroke:#2a78d6,color:#16202b
    classDef unmetered fill:#fdf3e7,stroke:#c98a2e,color:#16202b,stroke-dasharray:4 3
    class FM,VALVE,DM metered
    class RAIN,EVAP,BW unmetered
```

Solid: what a device in `meters.csv` counts, under the role it is stored as.
Dashed: what no device here counts, and where each is accounted for instead —
the table below.

**Status, 2026-12-24.** Phase 0 is done and Phase 1 is built: the agent's
meter reader, `/api/agent/meter`, `meters.csv`, the alerts, the Collection
card and the installer step. So is opening the drain from the Control tab, with
the rain's suggestion beside it (below, "Opening the drain"), which was not in
the original phases; it has been driven against this house's valve since
2026-12-23, and what those runs taught is in `havalve.py`'s comments. Hand
entry of a meter reading, and Phases 2 to 4 — gallons in the fits, the
dose-free volumes, the balance — are design, not yet built.

This file owns the design. `TODO.md` points here and lists only what is still
unanswered.

## The question

"How much water went in, how much came out, and how much did the sky add and
take away?" Today the product can answer one part of that, rain, and only in
inches on the ground:

| Flow | Today | With the meters |
|---|---|---|
| Out, by draining or backwashing | A drain logged by hand in inches; a share of the water only if the pool has a traced depth. Backwash is not counted at all. | Gallons, from the meter on the drain line, whatever the depth. That line is shut by a smart valve that also reports when it opened and closed, so backwash, which leaves another way, is still not counted. |
| In, by filling or topping up | Not recorded. Both fits assume a top-up does nothing. | Gallons, from the meter on the inflow. Tap water's calcium and alkalinity become a known addition. |
| In, by rain | `weather.csv`, inches per day. | Unchanged, and turned into gallons with the surface area. |
| Out, by evaporation, splash and leaks | Not measured. Calcium reports a temperature correlation, not an amount. | Inferred from the balance: what the fill had to replace. Never measured directly. |

## Phase 0: prove the reading before building anything

Nothing below is built until one meter has been read end to end, because the
search for this design turned up three reasons it may not work as assumed:

- **The radio is not settled.** Listings for RESTMO's meters disagree on
  whether the same family is Wi-Fi or Bluetooth. A Bluetooth meter needs a
  Tuya Bluetooth gateway (mains-powered, on the house Wi-Fi) before anything
  can see it.
- **Home Assistant's official Tuya integration may not expose the totals.**
  Users report Tuya flow meters that show gallons and flow in the Smart Life
  app but arrive in Home Assistant as only a switch and a timer.
- **A RESTMO meter has been reported "unavailable" through the `xtend_tuya`
  integration**, closed upstream as not planned. The `tuya-local` integration
  lists a RESTMO meter (FML026A) as supported through a Bluetooth hub, which
  would be a local route with no cloud in the path.

The gate: **a Home Assistant entity holding a cumulative total (gallons or
litres) that moves within an hour of water flowing.** Try, in order, the
official Tuya integration, then `tuya-local` through a gateway, then
`xtend_tuya`. Record for the winner:

1. The entity id of each meter, and its unit.
2. Whether the value is a running total, a per-run figure, or a flow rate.
   Only a running total was designed for; either of the others changes
   the "Raw record" section below. (Answered: a per-run counter, and that
   section now stores one.)
3. How often it reports while water flows and while it does not, measured
   over one real fill and one real drain.
4. Whether battery level arrives as its own entity.
5. Whether Home Assistant keeps history far enough back to backfill.

**Found so far (2026-12-21).** Both meters are Bluetooth, and report through
a Tuya "Bluetooth-WIFI Gateway" on the house Wi-Fi.

- **The official Tuya integration** lists both meters as devices with no
  entities at all. It does not know their category, and says nothing about it.
  It was removed on 2026-12-21, once `xtend_tuya` was shown to read every
  device it did, so each device is read once.
- **`xtend_tuya` v4.5.5** works, on the same Smart Life login, with no Tuya
  developer account. The Pi's own repository pins it by tag and sha256. It
  gives each meter:

  | Entity (`fill_` or `drain_` prefix) | Unit as reported | First value, no water flowing |
  |---|---|---|
  | `sensor.<m>_restmo_bt_water_meter_water_used` | `0.1L` | 0.0 on both |
  | `sensor.<m>_restmo_bt_water_meter_instant_flow_rate` | `0.1L`, a volume, despite the name | fill 0.1, drain 3.6 |
  | `sensor.<m>_restmo_bt_water_meter_flow_speed` | `0.1L/min` | 0.0 on both |
  | `sensor.<m>_restmo_bt_water_meter_voltage` | `%`: the battery | 100 on both |

  The unit `0.1L` reads like Tuya's raw step with no scaling applied, and the
  integration marks every one of these as a `measurement`, not a growing
  total. Which of them is the volume, and in what unit, took a timed drain
  to settle: see "Answered 2026-12-22" below.
- **Battery: answered.** Each meter has its own entity for it.
- **History: answered, and short.** Home Assistant keeps history only from
  the moment an integration was added, so nothing before 2026-12-21 can be
  backfilled from it.

**Answered 2026-12-22, by a ten-minute drain.** The drain valve was opened
from Home Assistant at 11:26:02 and shut at 11:36:08 (606 s by the valve's
own count), with the pump running. What the meter did:

- **It reports about every five seconds while water flows**, and nothing
  while it does not. Cadence is not the problem a battery meter was feared
  to have.
- **`instant_flow_rate` is the volume of the current run.** It counted up
  from zero when the valve opened, reached 121.3 at the close, and held
  there: still 121.3 ten minutes later, and it starts again from zero at the
  next run (it had read 3.0 after a 17-second opening just before). Despite
  its name it is the meter's run counter, and it is the entity this design
  reads.
- **`flow_speed` is the rate**, 11.8 to 12.2 throughout, which agrees with
  the counter: 121.3 over 10.1 minutes is 12.0 a minute.
- **`water_used` did not move.** It read 0.0 before, during and after. It is
  not a running total in practice, and nothing here reads it.
- **The unit is litres, and Home Assistant's label is wrong.** The RESTMO
  app showed about 32 gallons for that run, and 121.3 L is 32.0 gal. The
  `0.1L` label is Tuya's raw step, applied by nobody: the numbers are
  already whole litres. So the agent never takes its unit from Home
  Assistant's label; it is set in `POOLHOUND_METER_UNIT` (below).

**So the gate is met by a counter that resets each run, not by a running
total**, and that is enough. A counter that zeroes at the start of each run
is a running total that resets every run, which `segments()` below already
has to handle for a battery swap; each run is one segment, and its volume is
its last value. What it costs is the one property a running total has and a
run counter does not: a run whose final value is never read is lost. The
counter holds its last value until the next run starts, and the agent reads
every five minutes, so that needs a run to start within five minutes of the
last one ending, which a hand-opened drain does not do.

**The drain rate, from that run: 12.0 L/min, 3.17 gal/min, about 190 gallons
an hour**, at the level the pool was at that day. One inch off the top of
this pool is a few hundred gallons, so about two hours of draining; a
2,000 gallon drain is about ten and a half hours, and the valve's old
two-hour setting let out about 380 gallons an opening.

If no integration yields a total, the meters do not enter this product, and
`TODO.md` says why. A flow-rate-only meter integrated over sparse reports is
a guess, and a guess is what this design exists to replace.

## The path a reading takes

```mermaid
flowchart TB
    subgraph house["The house"]
        DEV["fill meter · drain meter · drain valve<br/><i>battery, Bluetooth</i>"]
        GW["Tuya Bluetooth gateway<br/><i>house Wi-Fi</i>"]
        HA["Home Assistant on the Pi<br/><i>xtend_tuya</i>"]
        AG["poolhound agent<br/><i>meter_reader (hameters.py), GET only<br/>havalve.py, opt-in, three calls</i>"]
        DEV -.->|"Bluetooth"| GW
        HA -->|"GET /api/states/entity<br/>loopback, non-admin token"| AG
        AG -.->|"set timer · read back · open"| HA
    end
    CLOUD["Tuya's cloud<br/><i>Smart Life account</i>"]
    GW --> CLOUD --> HA
    AG ==>|"POST /api/agent/meter<br/>agent token, outward"| SRV["server: validate,<br/>append to meters.csv<br/><i>locking.append_row</i>"]
    SRV --> R["render.py loaders"] --> W["water.py, pure"]
    W --> USE["Control tab's drain card · Collection ·<br/>bin/watch alerts<br/><i>built</i>"]
    W -.-> LATER["calcium.py · volume_fit.py · Home water card ·<br/>the balance<br/><i>Phases 2 to 4</i>"]
```

**The agent reads, the server never reaches in.** That is the rule in
`docs/AGENT-PROTOCOL.md`, and it holds here without exception: Home Assistant
is on the house network, the agent is beside it, and the agent pushes out. No
server-side Tuya, Smart Life or SmartThings client, for the reason `TODO.md`
gives: a long-lived cloud credential on the internet-facing machine, for a
figure the Pi can already read.

**Why Home Assistant and not the meter directly.** The meters run on
batteries. A sleeping Wi-Fi meter wakes only to report to the cloud and never
answers a local poll, so a direct read cannot work. If `tuya-local` through a
gateway is the route Phase 0 finds, the data stays in the house, but it still
arrives through Home Assistant, so the agent's side is the same either way.

## On the Pi

**A new thread, `meter_reader`, beside `sampler`.** It reads each configured
entity every `METER_EVERY` (five minutes: the meters report far more slowly,
and a read is one loopback HTTP call). It pushes only when something changed:
the value, or the time Home Assistant says the meter last reported. Once an
hour it pushes the unchanged state anyway, so the server can tell "the meter
is quiet" from "the agent cannot reach Home Assistant". A failure is logged
and retried, never fatal: the agent is the pool's only sampler, and a meter is
not worth losing samples over. That is the rule the sampler's own comment
gives.

**Configuration lives on the Pi**, because only the agent reads it:

| Setting | Where | Example |
|---|---|---|
| Home Assistant address | `POOLHOUND_HA` in `/etc/poolhound/agent.env` | `http://127.0.0.1:8123` |
| Fill meter entity, and its battery's | `POOLHOUND_METER_FILL` | `sensor.fill_restmo_bt_water_meter_instant_flow_rate,sensor.fill_restmo_bt_water_meter_voltage` |
| Drain meter entity, and its battery's | `POOLHOUND_METER_DRAIN` | `sensor.drain_restmo_bt_water_meter_instant_flow_rate,sensor.drain_restmo_bt_water_meter_voltage` |
| The meters' real unit | `POOLHOUND_METER_UNIT` | `L`; Home Assistant's own label says `0.1L`, which is ten times wrong |
| Drain valve entity, and its battery's | `POOLHOUND_VALVE_DRAIN` | `switch.<valve>_valve,sensor.<valve>_battery_level` |
| Home Assistant token | `/etc/poolhound/ha.token`, mode 600, root | never in `agent.env`, never printed |

The agent labels each reading with its role (`fill` or `drain`), so the
server never learns an entity id and a swapped pair is fixed in one file.

**The token is admin unless made otherwise.** A Home Assistant long-lived
token carries every right of the user who made it, and Home Assistant cannot
scope one to a single read. So the token belongs to a dedicated, non-admin
Home Assistant user made for poolhound, and `DEPLOY.md` says to make that user
first. That keeps it out of Home Assistant's settings, and not away from its
devices: see Security. This is the one credential this design adds, and it never leaves the
Pi.

**Nothing new is written to the card.** The last state sent sits in memory;
`/run/poolhound/` (tmpfs) if it must survive a restart. Home Assistant's own
database is Home Assistant's business and not this repository's.

**Two installs, one code path.** On this house's hub, Home Assistant already
runs and the meters are one more integration. On a poolhound-only Pi at a
second pool, `install-pi.sh` gains an optional step, asked like its other
questions, that installs Home Assistant in a container and asks for the
address, token and two entity ids. A Pi with no meters leaves all four unset,
and the thread does not start. Home Assistant is what sizes that board: a
Compute Module 4 with eMMC, wireless and 4 GB, its antenna brought out through
the enclosure wall; Home Assistant on this house's Pi 3B already fills 343 of
the 512 MB it is capped at. On this house's hub, Home Assistant and its
integrations belong to the hub's own configuration repository, not this one
(CLAUDE.md: neither machine is configured from here alone).

## On the server

**A new agent route, `/api/agent/meter`,** in `routes_agent.ROUTES`, so it is
behind the agent token and in both route inventories automatically. It
validates before it writes:

- `role` is `fill` or `drain`.
- The value is finite, non-negative and under a ceiling (`METER_MAX_GAL`, a
  plausibility bound in gallons, not a unit; CLAUDE.md has the story of a
  temperature ceiling left on a salt reading).
- `unit` is one the server can convert. Litres become gallons in one function
  in `water.py`, and the raw value and unit are kept beside the converted one.
- The meter's timestamp is not in the future beyond `CLOCK_SKEW`, and not
  older than the last stored row for that role by more than a day (a replay).

**The raw record is `meters.csv`**, appended through `locking.append_row`,
with its column list in one place (`water.COLS`):

| Column | Meaning |
|---|---|
| `ts` | When the METER reported, as Home Assistant states it; not when we read it |
| `role` | `fill` or `drain` |
| `counter_gal` | The meter's run counter, in US gallons: the volume of the run in progress, or of the last one |
| `raw` | The value as Home Assistant gave it |
| `unit` | The unit it was converted from: `POOLHOUND_METER_UNIT`, never Home Assistant's label |
| `battery` | Battery percent, if Phase 0 finds an entity for it; else blank |
| `read_at` | When the agent read it |
| `by` | `agent`, or `hand` for a reading typed in from the meter's screen |

**Store the counter, derive everything else.** A counter survives a missed
report inside a run: whatever the gap, its next value says how far the run
has got, and its held value after the run says how much the run was.
A stored event ("a 1,200 gallon drain") would bake today's rules for where a
run starts into the history, and a rule changed tomorrow could not be
re-applied. Corrections go through `corrections.csv` like every other source,
because a row deleted from the CSV is not put back by anything, but a wrong
one must still be overridable.

**A reading typed by hand** from the meter's own display is a first-class
row (`by=hand`), entered on the maintenance form beside a drain. It is the
fallback for a dead battery, a cloud outage, and the whole period before the
agent learns to read the meters.

## The drain valve: a second witness to every drain

The drain line is shut by a **Diivoo valve controller**, a battery valve on
the same Smart Life account, reached through its own Diivoo gateway.

**The gateway was offline and nobody could tell.** On 2026-12-21 Home
Assistant showed the valve with a battery level, a total time and a last
run, all of them the cloud's last memory of a valve it could no longer
reach: the gateway had been offline since before the first reading, and
neither Smart Life nor Home Assistant could open the valve. A command
through Home Assistant was accepted, answered 200, and did nothing. On
2026-12-22 the gateway was removed and added again, and the valve came back
as a new device, **Valve Controller 3**. So a valve value that has not
changed since its integration was loaded is not evidence of a working
valve; the valve's own timestamp moving is.

`xtend_tuya` exposes it under these names, where `<valve>` is the device's
number in the vendor's cloud (the old device's
`drain_valve_controller_*` entities are what it was called before):

| Entity | What it says |
|---|---|
| `switch.<valve>_valve` | `on` while open, `off` while shut |
| `sensor.<valve>` | `idle`, or `manual` while open |
| `sensor.<valve>_duration` | seconds the last opening lasted |
| `sensor.<valve>_total_watering_time` | seconds open, ever (76,424 s on 2026-12-22) |
| `number.<valve>_watering_duration` | how long an opening lasts before the valve shuts itself (599 s on 2026-12-22) |
| `sensor.<valve>_battery_level` | percent (27 on 2026-12-22) |

It answers in two to three seconds both ways: a 17-second test opening from
Home Assistant read `on` two seconds after the command and `off` three
seconds after the close, and the valve counted 17 s.

The agent reads it like a meter and pushes it in the same rows, as role
`valve`, with the value 1 for open and 0 for closed. What it buys:

- **Each drain run's start and end, from the device that caused them.** The
  meter reports every five seconds while water flows, so its own edges are
  close; but the valve's are the cause rather than the effect, and they are
  what `water.runs()` uses when the valve covers the run.
- **A cross-check, in both directions.** Drain water counted while the valve
  was shut is a meter fault or a swapped pair of entities. An opening with no
  water counted is a meter or gateway that dropped its reports. Either way
  the interval is marked not covered, rather than trusted.
- **A fallback for a dead meter battery.** Every drain with both a metered
  volume and a valve opening calibrates the line's rate, gallons per minute.
  With the meter silent, a drain is then sized as minutes open × that rate,
  stored as an **estimate**, shown as one, and never mixed into a fit as if it
  were metered. The rate drifts a little with the water level above the
  outlet, so the scatter of the calibrations is kept beside it, and a fallback
  is offered only once three drains agree within 10%.
- **A safety alert.** A drain valve open past its run (`OVERRUN_MIN`), or
  open in a pool whose level should not be falling, is the one water event
  that can do damage in an afternoon. The valve shuts itself after its
  configured duration; the alert covers that setting being changed, or the
  valve failing to shut. Its own low battery is an alert too, since a valve
  that dies open is the worst way for this to fail.

**Calibrating the drain rate.** The rate is gallons metered divided by
minutes open, from the same opening, and it is worth measuring before
anything is built, because it is also the test Phase 0 needs:

1. With the pump running as usual, open the valve from Smart Life for a fixed
   time, ten minutes, and let it shut itself.
2. Read from Home Assistant's history the valve's open and close times (or
   `sensor.<valve>_duration`), and the drain meter's readings across that window.
3. Rate = metered volume ÷ minutes open. That one opening also answers what a
   gallon reads as on the meter, and whether `water_used` kept its total or
   reset when the flow stopped.

**Done once, on 2026-12-22: 121.3 L in 606 s, 12.0 L/min (3.17 gal/min).**
The full account is under Phase 0 above.

Repeat on the next real drain, at a different level: the rate falls a little
as the water above the outlet falls, and the second figure says by how much.
`water.drain_rate()` keeps every calibration with its time and the level,
and reports their scatter rather than one number.

## Opening the drain

Decided 2026-12-22, reversing "poolhound reads the valve and never operates
it": the household wants to drain after heavy rain from the Control tab, and
to be told how long for. There is no schedule; a drain is a press.

**The command.** `drain` in `commands.py`, on device `Drain_Valve`, with a
number of whole minutes, 1 to `DRAIN_MAX_MIN` (480), or 0 to close. **Admin
only**, decided by the household on 2026-12-22: `/api/control` is `operate`,
and `access.ACTION_NEEDS` raises this one action to `admin`, checked on the
server; the card dims its buttons for anybody else and says why. Otherwise it is
the ordinary command path: `audit.csv`, the rate limit,
the Pi's Guard (a 30 s cooldown on an open, none on a close), validated again
on the Pi. Not a scene step and not schedulable. **480 minutes since
2026-12-29**, when a storm needed hours of draining: it was 110, under a
two-hour drain-open alarm, and a storm meant a press every 110 minutes with
the critical alarm firing anyway. The alarm now asks whether the valve
outlived its run (see Alerts), so the run length is free to be a storm's.
The valve's own timer takes up to 86400 s.

**poolhound local's day** is `pirunner.LOCAL_DRAIN_DAY_MIN` (240) minutes,
or what the rain since the last drain warrants
(`water.rain_allowance_min`: the suggestion plus `RAIN_MARGIN_MIN`) if that
is more. The server says the rain figure in its answer to every meter push;
the Pi keeps the day's largest, because a drain resets "since the last
drain". The rain is ended days only, so a storm raises the cap from the day
after it falls; the household chose that on 2026-12-29, with the app,
signed in as an admin, uncapped.

**On the Pi, `havalve.py`, opt-in.** Only when `POOLHOUND_VALVE_DRAIN_TIMER`
names the valve's run timer (`number.<valve>_watering_duration` here);
without it the agent refuses every `drain` and the meter reader stays a
GET-only client. The client makes three calls and no others, each pinned to
its one configured entity: the timer's `number.set_value`, and the valve's
`switch.turn_on` and `switch.turn_off`. An open is: set the timer to the
minutes asked, **read the timer back and refuse unless it says that, to the second** (the valve stores a run of N seconds as N - 1, measured on 2026-12-22; `havalve.TIMER_SLACK_S`),
open, then **read the valve back** -- only `on` within 20 s is an open. Home
Assistant answering 200 is not evidence: on 2026-12-22 it took an open while
the valve's gateway was offline and nothing moved. An open the valve does not
report is answered as not done, and a close is sent after it. The timer is the
valve's own, so the valve shuts on time with the Pi, Home Assistant and the
server all gone. After each move the meter reader is woken, so the server sees
the valve within seconds rather than at the next five-minute read. The close
is the valve's own, so nothing the Pi sends marks it: the Pi **watches** from a
few seconds before the timer runs out, asking Home Assistant every second, and
reads the meters the moment the valve reads shut (`havalve.CLOSE_WATCH_EARLY_S`,
`CLOSE_WATCH_S`). A read at a fixed delay after the timer was tried first and
was timed from the wrong event, since the valve shuts a second or more early.
The Control tab's card asks `/api/drain` every three seconds while a run is
under way, so it follows the run to its close.

**The suggestion, `water.suggestion()`.** Rain since the last drain closed
(ended days only, no further back than seven), less evaporation, both
Open-Meteo's (`rain_in`, `et0_in`), over the pool's surface, at the drain's
rate, rounded up to five minutes. The surface is `[meters] surface_sqft`, or
the outline saved on the Volume tab. The rate is **measured**: the median of
the finished drains the meter counted (`water.drain_runs()`, runs of five
minutes or more), with `[meters] drain_gpm` standing in until there is one.
Without a surface it says so and invents no gallons; without a rate, no
minutes. More than one run's worth is said as runs. Under 0.25 in net it says
a drain is not worth it. The estimate is the least the rain added: water off
the deck is not in it, and the rain is a model's, not a gauge's.

**Where it is said.** The Control tab's Pool drain card (`drain_ui.py`),
pre-filled with the suggested minutes; whether the valve is open now comes
from `/api/drain` (`view`), fetched, because a render cannot know. And by
email once per rain, when the net reaches `[meters] heavy_rain_in` (1.0 in),
on an install with the meters set up.

## water.py: from totals to water

Pure, like `calcium.py` and `volume_fit.py`: `render.build()` hands it what
the loaders read, so no two tabs can disagree about a gallon.

**`segments(rows, role)`.** Within a run the counter only rises. When it
falls, the old segment ends and a new one begins; the ordinary fall is the
counter zeroing as the next run starts, and a meter replaced or a battery
swapped looks the same and is handled the same. A fall is never read as negative water, which is the one
reading of it that is certainly wrong.

**`runs(rows, role, quiet=RUN_QUIET)`.** One segment is normally one run,
with a start, an end and gallons, the gallons being its last value. Rises
separated by more than `RUN_QUIET` inside one segment are two runs (a
counter that did not reset). Phase 0 measured a report every five seconds
while water flows, so `RUN_QUIET` is a few minutes, and a run's edges are
known to within one report.

**`between(rows, role, t0, t1)`** is the question every fit asks: how many
gallons moved between two lab results. It is the sum, over the segments that overlap the window, of the counter
at the last report before `t1` minus the counter at the last report before
`t0` (zero for a segment that started inside it), with a `covered` flag that is False when the meter was silent for
more than `MAX_SILENT` inside the window (in which case the caller falls back
to what it does today).

**`daily(rows, role)`** gives gallons per pool-calendar day, for the Home card
and the balance.

## Using it: chemistry

**Dilution in gallons replaces dilution in inches.** `calcium.intervals()` and
`volume_fit._interval()` both subtract a drain's effect today as
`-v0 × drained_share(inches, depth)`, and leave the interval out when there is
no depth. With metered water, each species is tracked as a mass. Over an
interval with pool volume `V`, drain runs `Dᵢ` and fill runs `Fⱼ`:

```
mass after  =  mass before × Π (1 − Dᵢ / V)   +   Σ Fⱼ × C_tap
```

The known effect on the reading is `(mass after − mass before) / V`, in ppm.
Evaporation needs no term of its own: it takes water and leaves everything in
it, and the fill that replaces it is what the fill meter counts. Rain is the
same water with nothing in it; whatever of it leaves through the drain is
counted there, and what leaves by overflow and splash stays in the fits' rain
term (`b`), which now measures only the unmetered remainder.

**Precedence, and never twice.** For each interval: metered gallons where the
meters cover it; logged inches with a depth where they do not; left out where
neither exists. A logged drain whose time falls within twelve hours of a
metered drain run is the same drain, and is counted once, as gallons. The
pair is kept, because it is also the surface-area measurement below.

**Tap water is a new input.** `C_tap` per measure comes from a `[tap]`
section of the config (calcium, alkalinity, salt; stabiliser is zero) and is
best set from one lab test of a sample of tap water. Unset, it is zero, the
drained effect becomes an upper bound as it is today, and the page says the
fill is assumed to hold nothing.

**Free chlorine stays out of the fit**, for the reason `volume_fit.py` gives;
the fill's dilution is reported beside its bound, not inside it.

## Using it: the pool's volume, measured twice more

`TODO.md`'s rule stands: each is its own evidence beside the dose fit, and
none is ever averaged into another. Three figures that agree are the
confidence; three that do not are the finding.

1. **Area from a drain.** A drain logged with both its metered gallons and the
   inches the level fell gives the surface area:
   `area_sqft = gallons ÷ 7.48 ÷ (inches ÷ 12)`. With the traced average depth,
   that is a volume. Each such drain is one estimate; several give a scatter,
   graded with the same words `volume_fit.py` uses.
2. **Salt dilution.** Salt only leaves the pool with water, and the panel reads
   it all day. A drain of `D` gallons refilled with tap water at `S_tap`, from
   `S₀` before to `S₁` after (both read with the pump running and settled, per
   `commands.drop_stale_flow_readings()` and `volume_fit.SETTLE_H["salt"]`), gives
   `V = D × (S₀ − S_tap) ÷ (S₀ − S₁)`. The panel reads salt in steps of 100 ppm,
   so only a large drain says anything: at this pool's 3,400 ppm, a 2,000
   gallon drain from about 20,600 gallons moves salt about 330 ppm, three
   steps. Smaller drains are listed and not used. Stabiliser, from the labs,
   is the same arithmetic with better resolution and fewer readings.

## Using it: the balance

Over a window of at least a week, with the level held about steady (an
autofill, or top-ups by hand):

```
lost to evaporation, splash and leaks  =  fill  +  rain × area  −  drain
```

in gallons, and in inches a day by dividing by the area. This is the first
figure the product has had for evaporation. It is reported with its parts,
never bare, and only when both meters covered the whole window. Rain from the
deck that runs into the pool is not counted, so the rain term is a lower
bound, and the page says so.

What the balance cannot know is whether the level really was steady. A
window that ends with a logged drain's inches still unrefilled is left out.
A level reading (a manual "inches below the tile" entry, or a level sensor
later) would close that gap, and is not part of this design.

Nor can it see backwash. The drain meter is on a dedicated drain line opened
at a valve, and backwash leaves by another outlet, so a window holding a
logged `filter` task is left out unless the filter is a cartridge.

## On the page, and in the alerts

| Where | What | Build |
|---|---|---|
| Home | A water card: fill, drain and rain in gallons over 7 and 30 days; the inferred loss in inches a day | Private only: it is this household's water |
| Chemistry | Each interval says whether its dilution was metered, sized from inches, or assumed | Public page shows the method, not this pool's figures |
| Volume | The three estimates side by side, each graded | As the volume section is today |
| Maintenance form | Gallons shown beside a drain's inches when a metered run matches it; a field to type a meter's reading by hand | Private |
| Collection | Two sources, fill meter and drain meter, with lateness measured from the meter's own report time | Private |

`bin/watch` gains, each a new alert kind and each with a test that it fires:

- ~~A meter has gone quiet~~: **not buildable as designed.** Phase 0 found
  that an idle meter reports nothing at all, overnight and longer, so a meter
  cannot be graded on how recently it reported. Built instead, from what can
  be judged:
  - **The meters are not being read**: the agent pushes at least hourly, so
    no push for `READER_STALE_H` (3 h) while panel samples still arrive is
    the reader stopped.
  - **The Pi cannot read Home Assistant**, for an hour.
  - **Home Assistant cannot see a meter or the valve**, for six hours.
  - **The last drain has no count from the drain meter**, half an hour
    after the valve SHUT with no figure for that run. Never while it is
    open: MEASURED 2026-12-28/29, the meter's reports can stop reaching Home
    Assistant and then arrive hours late carrying the whole run -- one
    drain's total two hours after the close, when Home Assistant restarted;
    the next drain's first report 45 minutes in, already at 373.7 L, when the
    meter was opened in the Smart Life app. Opening it there is what makes
    the gateway send the total, so that is what the alert says to do. A
    figure that arrives any time before the next opening is that run's
    (`drain_runs`); counting is still a change in the figure, because the
    counter holds the last run and a reload re-reports it.
  - **The drain is running slowly**: under `SLOW_FRACTION` (half) of its
    usual rate -- `[meters] drain_gpm`, else the measured median -- over at
    least `SLOW_SPAN_MIN` (15) of figures the meter actually sent, for the
    drain open now, or else the last one that finished. MEASURED
    2026-12-28/30: a filter mesh inside the drain meter clogged and the
    drain fell from 10.6 L/min to 5.9, 3.6 and 1.3, a nine-hour drain that
    took 62 L, while every other alert passed it. Only arrived figures
    count, so a late burst is judged by the volume it carries and silence is
    never slow. A finished drain is judged by how fast it ran as it ended,
    since a mesh clogging during a drain averages fast. Said until a later
    drain of fifteen minutes or more is judged at its usual rate.
  - **The meter's own quirks**, all seen that day and none of them water:
    it restarts its count while the valve stays open when the flow falls to
    a trickle (62.4 L, then 0.1 and on), so a drain's water is the sum of
    each count's highest figure and its rate is measured within the newest;
    it re-sends the previous drain's held figure in the middle of a run, so
    that figure is dropped wherever it appears; and a single lower figure
    the count climbs back over, or that nothing follows, is a stray.
- **A battery below 20%**: critical for the valve, a notice for a meter.
- **The drain opening and shutting**, as a notice, when the `drain` switch on
  Settings is on (it is by default): sent by the server the moment the Pi's
  push carries the valve's change, and caught up by `bin/watch` for any the
  relay could not take. The opening says when it is due to shut, or that it
  was opened outside poolhound; the shut says how long it was open and what
  the meter counted. `water.tell_drain` keeps how far it has told in
  `drain-told.json`, so each edge is mailed once; a first look adopts where
  the valve is, and an edge older than six hours when first seen is history.
- **The drain valve is still open past its run**: `OVERRUN_MIN` (10) after
  the end the Pi pushed for the run it opened (`drain_until`, kept by the
  server, since the Pi forgets the drain the moment its timer fires -- the
  moment a valve that does not shut needs it remembered); or, for a run with
  no known end (opened from Smart Life), past `DRAIN_MAX_MIN` plus that grace.
  `[meters] drain_open_h` replaces the ceiling. It was a flat two hours until
  2026-12-29, which alarmed every storm drain somebody asked for.
  This is the alert that matters most, because an open drain empties the pool.
- **The drain valve's battery is low**, below 20%.
- **The fill has run for hours**: a run open longer than `FILL_STUCK_H` is a
  stuck valve or a leak being topped up. The agent operates no valve; this
  is a message, not an action.
- **Loss well above what the weather explains**, once the balance has a
  history to compare with. A later phase, and only after a season of data says
  what "normal" is.

## Security

- The Home Assistant token is a new credential. It lives in a mode-600 file on
  the Pi, belongs to a non-admin Home Assistant user, and is never in a
  setting, a log line, a page or a commit. `DEPLOY.md` and `install-pi.sh`
  carry it, not only this house.
- **A non-admin Home Assistant user can still operate devices.** Home
  Assistant's non-admin role restricts its settings, not its entities, so the
  agent's token could open the drain valve. Somebody holding it can empty the
  pool. That is the same reach as somebody with a shell on the Pi, who can
  already drive AqualinkD; it is also a reason the token never leaves the Pi.
  The meter reader's client offers a GET of `/api/states/<entity>` and nothing
  else, and a test holds it to that. Opening the drain is a separate client
  (`havalve.py`), opt-in, with three calls pinned to two configured entities,
  and the valve's own timer set and read back before any open.
- **An admin can now drain the pool** from the page, up to 480 minutes a run,
  about 1,500 gallons; `operate` cannot (`access.ACTION_NEEDS`). It is audited
  by name, the 30 s cooldown and the rate limit bound a burst, and a valve
  open past its run, or past eight hours, is alerted.
- The new route is agent-only and validated before anything is appended.
  `docs/THREAT_MODEL.md` gains one abuse case: a stolen agent token can now
  also write false water readings. Same blast radius as false panel samples,
  same control.
- Nothing about the meters reaches the public build. The water card, the
  balance and the meter readings are private, like Home.
- Tuya's cloud is in the path unless `tuya-local` works. It sees the
  household's water use already, through the app; poolhound adds nothing it
  does not have.

## Phases

| Phase | Builds | Done when |
|---|---|---|
| 0. Prove the reading | Nothing in this repository: pair, integrate, watch one fill and one drain | An entity with a cumulative total, its unit and cadence written into this file |
| 1. Collect | Agent thread, `/api/agent/meter`, `meters.csv` (both meters and the drain valve), hand entry, Collection sources, quiet-meter alert, drain-open alert, `install-pi.sh` and `DEPLOY.md` steps | A week of rows on the server from both meters, and the alert proven to fire. **Built on 2026-12-22**, except hand entry: `water.py`, `hameters.py`, the route, the alerts in `bin/watch`, a Water meters card on Collection, the installer step, abuse cases 22 and 23. Opening the drain, and the rain's suggestion, built on 2026-12-22 and in use from 2026-12-23 |
| 2. Derive | `water.py`, the Home water card, gallons beside drains, area from drains | A metered drain shows its gallons and an area estimate |
| 3. Use | Metered dilution in `calcium.py` and `volume_fit.py`, `[tap]`, salt-dilution volume | Both fits use gallons where the meters cover, inches elsewhere, never both |
| 4. Balance | The loss figure, stuck-fill alert, loss-above-weather alert | A month of balance with both meters covering it |

Each phase merges on its own; nothing in a later phase is needed for an
earlier one to be useful.

## Tests

Each rule gets a selftest case and a breaker that proves it fires
(`checks/structure.py`):

- A total that falls starts a new segment; no run is ever negative.
- Litres and gallons convert in one place, and the stored raw value survives.
- A repeated report appends nothing; an hourly unchanged push appends nothing.
- `between()` across a reset sums both segments; across a silence longer than
  `MAX_SILENT` it says not covered.
- A logged drain within twelve hours of a metered run is counted once.
- An interval the meters cover never falls back to inches, and one they do
  not never pretends to gallons.
- The mass-balance effect matches a worked example by hand, with and without
  `[tap]`.
- Salt-dilution volume returns the known answer on a synthetic drain, and
  refuses a drain smaller than three panel steps.
- The route refuses a non-finite value, an unknown role, an unknown unit, a
  future timestamp and a replay.
- The token file's contents never appear in the agent's log, under a test that
  feeds a known token and greps the output.
- The quiet-meter alert grades from the meter's report time, not the agent's
  read time.
- A drain run the valve brackets takes the valve's open and close times;
  drain water counted with the valve shut, or a valve opening with none,
  marks the interval not covered.
- A fallback drain sized from minutes open is stored as an estimate, is
  refused until three calibrations agree within 10%, and never enters a fit
  as metered.
- The drain-open alert fires `OVERRUN_MIN` past the run's end, or past the ceiling.
- The agent's Home Assistant client can send nothing but a GET of a state.

## Open questions

- The exact RESTMO model on each line. Bluetooth is settled (below), and the
  entities call both `restmo_bt_water_meter`; the listing linked at the top
  is RESTMO's Bluetooth meter, but the model number has not been read off
  either device.
- Settled 2026-12-22, by the ten-minute drain: entity ids, the unit
  (litres, not the label's `0.1L`), counter rather than running total,
  cadence (every five seconds while flowing), battery (its own entity) and
  history (none before 2026-12-21). Not yet seen: a run through the fill
  meter, which should behave the same; it cannot be forced (the autofill
  bullet below).
- Settled 2026-12-18: one meter on the inflow (`fill`) and one on the drain
  (`drain`).
- Settled 2026-12-19: the drain is a dedicated line, opened at a
  valve and left open until the level is down (since 2026-12-21: the valve is
  the Diivoo controller in "The drain valve" above, which shuts itself after its set duration). So every run of the drain
  meter is a deliberate drain, and nothing else flows through it. What
  follows from that:
  - **Backwash is not metered.** If the filter backwashes, that water
    leaves by another outlet. The balance would read it as evaporation, so
    a balance window holding a logged `filter` task is left out, unless the
    filter is a cartridge, which does not backwash. Which filter this pool
    has is still to be recorded.
  - **A drain run needs no logged drain beside it.** The meter alone says a
    drain happened and how much. A drain logged in inches is still worth
    entering, because its inches and the metered gallons together give the
    surface area.
- Settled 2026-12-22: the drain valve is now Valve Controller 3, after its
  gateway was found offline and re-added; its entity ids are above.
- Settled 2026-12-21: the drain valve is a Diivoo valve controller on the
  same Smart Life account, read through `xtend_tuya` like the meters
  (the official Tuya integration is no longer installed).
  The valve's open and close times bracket every drain; see "The drain
  valve" above.
- Settled 2026-12-21: both meters are Bluetooth, and read only through
  `xtend_tuya`.
- Settled 2026-12-22: the inflow is an **autofill**, a fill valve that opens
  when the level drops, and it runs mainly in summer. So the level is held,
  and the balance works over windows of about a week, as designed. It also
  means the fill meter cannot be tested on demand: its first real run, most
  likely in summer, is its test, and until then the fill line is read but
  not trusted. A drain lowers the level, so a drain may be followed by an
  autofill run; that is water the balance has to count as fill, not as a
  fault.
- A lab analysis of the tap water, for `[tap]`.
- The meters' stated accuracy, which sets how much a small top-up can say.
- Whether the meters survive a freeze where they are mounted.
