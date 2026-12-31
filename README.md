<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/poolhound-dark.svg">
    <img src="docs/poolhound.svg" alt="poolhound" width="330">
  </picture>
</p>

<h3 align="center">Your pool panel on your phone, a record of every dose,<br>and advice fitted to your own water.</h3>

<p align="center">
  <a href="LICENSE"><img alt="MIT" src="https://img.shields.io/badge/license-MIT-blue.svg"></a>
  <img alt="Python 3.11+" src="https://img.shields.io/badge/python-3.11%2B-blue.svg">
  <img alt="no framework" src="https://img.shields.io/badge/dependencies-stdlib%20%2B%207-green.svg">
  <img alt="no database" src="https://img.shields.io/badge/database-none%2C%20just%20CSV-green.svg">
  <img alt="runs on a Raspberry Pi" src="https://img.shields.io/badge/at%20the%20pool-Raspberry%20Pi-c51a4a.svg">
  <img alt="Jandy AquaLink via AqualinkD" src="https://img.shields.io/badge/panel-Jandy%20AquaLink-0a7bbb.svg">
</p>

<p align="center">
  <a href="#what-you-can-do">What you can do</a> ·
  <a href="#before-you-start-what-it-needs-and-what-it-does-not-do">What it needs</a> ·
  <a href="#what-it-looks-like">Screens</a> ·
  <a href="#how-it-fits-together">How it fits together</a> ·
  <a href="#getting-started">Getting started</a> ·
  <a href="#why-this-is-safer-than-exposing-it-or-using-a-vpn">Why it is safe</a> ·
  <a href="#whats-new">What's new</a>
</p>

---

<p align="center">
  <img src="docs/screenshots/glance.png" alt="Three boxes: the Jandy panel, wired to a Raspberry Pi at the house, which sends readings out to the web server on the internet and collects commands back down the same connection. The boundary between the house and the internet is marked outbound only." width="100%">
</p>

**Three pieces.** The Jandy panel runs the pool. A Raspberry Pi wired to it
reads the panel and passes commands to it. The web server keeps the readings
and serves the site. The Pi opens every connection to the server, so nothing
on the internet can reach the pool directly. The same picture opens the
landing page; [How it fits together](#how-it-fits-together) has the rest.

## What this is

poolhound exists to solve three specific problems with running a pool.

**Reaching the controller from anywhere.** A Jandy panel running
[AqualinkD](https://github.com/sfeakes/AqualinkD) has no authentication of its
own — anything that can reach it on the network can start the spa heater. So it
can never be exposed, port-forwarded or proxied. Instead a small agent in the
house opens a connection *outward* and waits, which means nothing on the
internet can open a connection toward the pool, and there is still a control
panel on your phone.

**Dosing from what your pool actually does.** Pool chemistry advice is mostly
written for a pool that is not yours. It assumes a chlorine pool when you have a
salt cell, a fixed free-chlorine target when the correct one is a fraction of
your stabiliser, and a volume somebody guessed by multiplying length by width.
poolhound records what the controller actually did — pump hours, cell output,
heater runtime, every fifteen minutes — alongside the lab results, and reports
what moved and by how much. When you add acid it tells you afterwards what that
dose really did to your pH, rather than what a table said it should have.

**Knowing how much water there is.** Every dose figure multiplies through the
volume, so a guess there is a wrong answer everywhere else. Trace a photograph
or pick a stock design and it measures the real shape, with an uncertainty band.
That part is public and needs no sign-in: it knows nothing about any particular
pool, and there is no reason to put a login in front of arithmetic.

It is a single Python package with **no web framework, no database and seven
dependencies it chose**. Four exist only to talk to one vendor's API, two so
the public volume calculator can read a photograph, and one, `cryptography`,
encrypts the stored credentials. Three more that arrive underneath them are
pinned for security fixes; `deploy/requirements.in` says which and why.

## Before you start: what it needs, and what it does not do

| | |
|---|---|
| **A Jandy / Zodiac Aqualink panel** (RS or PDA) | Needed for the control half and the equipment readings. Other brands are not supported; do not buy one to use this. Without a panel you still get the chemistry, dose log and volume tools. |
| **A Raspberry Pi** at the pool, and an **FTDI USB-RS485-WE** cable | The Pi runs [AqualinkD](https://github.com/sfeakes/AqualinkD) and the agent; the cable speaks the panel's two-wire bus. Any Pi with USB and a network; a Zero 2 W is enough. |
| **A server** | Any always-on Linux machine with Docker, reachable from the internet on ports 80 and 443 with a DNS name. A small cloud VM costs a few dollars a month. |
| **Water readings**, optional | A WaterGuru pod and/or a Leslie's account are collected automatically; a test kit works too, entered by hand. |

What it does **not** do:

- It runs **one pool and its spa** per install. There is no multi-pool or
  service-company mode.
- It has **no phone app**. The site is built for a phone browser.
- It does not drive panels other than Jandy/Zodiac Aqualink.
- **There is no support** beyond security reports ([SECURITY.md](SECURITY.md)).
  It is one household's tool, published as it is.

The in-app **Guide** tab has the full parts list with links, and
[DEPLOY.md](DEPLOY.md) is the install checklist.

## What you can do

| | |
|---|---|
| 🎛️ **Every circuit and setpoint** | Pumps, lights, water features and both heaters, the heater and freeze setpoints, and the salt cell's output. A change says *done* only when the panel reports it back, and cooldowns stop a heater being short-cycled. |
| ⚡ **Scenes** | Several controls in one tap — the filter pump, the sheer descent and the lights for an evening — with an automatic off after a set time if you want one. The same button stops it: Run while it is off, Stop while the panel reports it on. |
| 🕒 **Three kinds of schedule** | The panel's own programs, read and changed in place; AqualinkD's schedules, added, paused and removed; and poolhound's own, which the Pi runs, so they keep running when the internet does not, and switch the pump, a heater or everything off later in one tap. |
| 🛡️ **Limits that hold on their own** | A household ceiling on how long each heater may run, read from what the panel reports so it covers the wall panel too. *All off* turns the heaters off first, and an off is never held back. |
| 🏠 **A page at the pool** | poolhound local, served by the Pi on the house network: the same circuits, scenes, schedules and salt cell output, working with the server unreachable, and a list of every change and where it came from. |
| 🔔 **Alerts that reach a person** | A reading leaving safe limits, a source that has gone quiet, a heater that came on, a filter drawing less power because it needs a clean, or the scheduler itself stopping — and the Collection tab says whether each alert was delivered. |
| 🌧️ **Drain after the rain** | The Control tab says how long the rain since the last drain needs — rain less evaporation, over the pool's surface, at the drain's measured rate — and opens the drain valve for that many minutes. The valve's own timer shuts it, so it closes on time with everything else gone. Admin only. |
| 💧 **Water in and water out, metered** | A meter on the fill line and one on the drain, read by the Pi through Home Assistant: every drain in gallons rather than inches, and an alert for a valve left open, a drain the meter is not counting, or a battery running low. Optional. |
| 🧪 **Dosing fitted to this pool** | What to do next, ordered by consequence, with the dose computed for this pool's volume and the reading it rests on. |
| 📐 **A volume calculator anyone can use** | Trace a photograph or pick a stock shape; pool and spa separately, with an uncertainty band. Public, no sign-in. |
| 📏 **The volume, measured by your doses** | Every logged dose is an experiment on the volume: what the labs saw against what the dose predicted, fitted across all of them with drift and rain taken out, graded, and shown beside the traced figure rather than replacing it. |

Every press — a button, a scene, a schedule or the page at the pool — goes
through the same path, so none of them can skip a check the others get:

```mermaid
sequenceDiagram
    autonumber
    participant P as Phone
    participant C as Proxy (sign-in)
    participant S as poolhound server
    participant A as Pi agent
    participant Q as AqualinkD
    participant J as Jandy panel
    P->>C: Pool light on
    C->>S: request, identity proven by a shared secret
    S->>S: validate · rate limit · audit
    S-->>A: command, down the stream the Pi opened
    A->>A: Guard: age, replay, cooldown
    A->>Q: PUT the device's set route, value=1
    Q->>J: RS485
    J-->>Q: new state
    A->>S: ack, then a fresh reading about a second later
    S-->>P: "done" only once the panel agrees
```

## What it looks like

<table>
<tr>
<td width="50%" valign="top">
<a href="docs/screenshots/home-light.png"><img src="docs/screenshots/cards/home-light.webp" alt="The Home tab: two ranked actions with the dose for each, then the current reading for every measure with its source and age"></a>
<b>Home</b> — what to do next, ordered by consequence, with the dose for this pool.
</td>
<td width="50%" valign="top">
<a href="docs/screenshots/control-light.png"><img src="docs/screenshots/cards/control-light.webp" alt="The Control tab: a card per circuit showing the panel's last reported state, with on and off buttons and a cooldown note"></a>
<b>Control</b> — every circuit, setpoint, scene and schedule, showing what the panel reported.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<a href="docs/screenshots/scenes-light.png"><img src="docs/screenshots/cards/scenes-light.webp" alt="Two scene cards: one on by the panel's last reading with a Stop button, one off with a Run button"></a>
<b>Scenes</b> — several controls in one tap; Run while off, Stop while on.
</td>
<td width="50%" valign="top">
<a href="docs/screenshots/switch-off-later-light.png"><img src="docs/screenshots/cards/switch-off-later-light.webp" alt="The Switch off later card: one-tap buttons for filter pump off in 2 hours, each heater off in 1 hour and everything off in 2 hours"></a>
<b>Switch off later</b> — one tap for an off counted from now, or everything off.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<a href="docs/screenshots/poolhound-local-dark.png"><img src="docs/screenshots/cards/poolhound-local-dark.webp" alt="poolhound local, a dark page on the house network: a grid of circuits with friendly names, the panel's labels beneath and on/off switches"></a>
<b>poolhound local</b> — the optional page at the pool, working without the internet.
</td>
<td width="50%" valign="top">
<a href="docs/screenshots/chemistry-light.png"><img src="docs/screenshots/cards/chemistry-light.webp" alt="The Chemistry tab: for each factor, what pushes it, how strongly, and what to do about it"></a>
<b>Chemistry</b> — the reasoning behind each number, not a glossary.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<a href="docs/screenshots/volume-light.png"><img src="docs/screenshots/cards/volume-light.webp" alt="The Volume tab, the pool volume calculator: stock pool designs to pick from, and a photograph-tracing tool, with the computed volume and an uncertainty band"></a>
<b>Volume</b> — trace a photo or pick a shape. Public.
</td>
<td width="50%" valign="top">
<a href="docs/screenshots/ask-light.png"><img src="docs/screenshots/cards/ask-light.webp" alt="The Ask AI tab: a question box, a note saying exactly what is sent and where, and below it the full context the model receives"></a>
<b>Ask AI</b> — answers from this pool's record, and prints everything it sends.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<a href="docs/screenshots/collection-light.png"><img src="docs/screenshots/cards/collection-light.webp" alt="The Collection tab: a card per data source with when it last ran and what it returned, then a table of every attempt"></a>
<b>Collection</b> — is each source still working, and did each alert arrive.
</td>
<td width="50%" valign="top">
<a href="docs/screenshots/home-dark.png"><img src="docs/screenshots/cards/home-dark.webp" alt="The Home tab in the dark palette"></a>
<b>Dark mode</b> — every palette checked for contrast and colour blindness by <code>bin/contrast</code>.
</td>
</tr>
<tr>
<td width="50%" valign="top">
<a href="docs/screenshots/alerts-light.png"><img src="docs/screenshots/cards/alerts-light.webp" alt="The Notifications list on Settings: each kind of alert with a tick, and an hours box set to 8 for anything running too long"></a>
<b>Alerts</b> — what interrupts you, and how long anything may run before it does.
</td>
<td width="50%" valign="top">
</td>
</tr>
</table>

<sub>Click any card for the full screen. Screenshots are from a synthetic demo
pool — 18,400 gal, two labs that disagree slightly, a pump that runs one block a
day. Nothing in this repository, or in these images, is real household data:
`data/`, `site/` and `config/config.toml` are never committed. Regenerate the
pool and retake them with `bin/screenshots`, which is why they exist as a
command rather than as files somebody once made by hand — the previous set went
five features stale because retaking them was a from-scratch job every time.</sub>

<details>
<summary><b>More on each screen</b></summary>

**Home leads with what to do, not what the numbers are.** Each item carries the
dose computed for this pool's volume, and says which reading it rests on and how
old that reading is — a prescription from a three-week-old lab result should say
so. Items are ordered by consequence: aggressive water damages plaster
permanently, a high pH reverses the moment it is corrected.

**The Control tab shows what the panel reported, never what was asked.** A command
that quietly failed reads as not having happened. When no agent is connected the
buttons are disabled and the page says so, rather than offering a control it
cannot deliver.

It has two halves. **Circuits** are on or off. **Setpoints** carry a number —
the pool heater, the spa heater, freeze protection, the salt cell output and the
pump speed — each with the panel's own range, its own cooldown, and the value
the panel reports back. The pump speed is **shown, not set**: AqualinkD changes
it only over an extended device id, which a PDA panel does not offer, and it
answers 200 while refusing. `read_only` on its entry in `commands.py` says so,
and every page, form and the validator follow that one key. "Is it running" and
"what is it set to" are different questions, and the cards answer them
separately.

**The volume calculator is public and needs no sign-in.** Trace a photograph or
pick a stock design; it handles pool and spa separately and gives a total, with
an uncertainty band rather than a false precision.

**The Chemistry tab is the reasoning, not a glossary.** For each of the six numbers:
what pushes it, how hard, and what that means here — the CO₂ ceiling moves with
alkalinity, the chlorine target moves with stabiliser, and where the advice
conflicts it says which to do first and why.

**Ask AI answers from the record, not from pool chemistry in general.** The
advantage over asking a chatbot the same question is that this one is handed
this pool's volume, its targets, its actual readings and the doses that have
gone in — and the screen prints everything it sends, so there is no question
about what left the house. It needs `operate`, because it spends money.

**Collection is the answer to "is this still working".** One card per source
with when it last ran and what it returned, then every attempt in a table —
including whether an alarm that was raised actually reached somebody. A
collector that stops is indistinguishable from a calm pool on a dashboard,
which is why it gets its own screen.

</details>

### What the chemistry half gives you

| | |
|---|---|
| **A dashboard that says what to do next** | derived from your readings and your targets, not from a generic band |
| **Free-chlorine targets that scale with your CYA** | 7.5% of cyanuric acid, because a fixed number is wrong at both ends |
| **What moves this pool, measured** | the cell's output, the sun's toll, the pH push of each hour of pump, sheer and spa, and what an ounce of acid does — fitted from your own days, each with its interval, and "not yet, here is what would settle it" where the record cannot say |
| **Dose arithmetic that learned from your pool** | measured acid response here ran 1.4–1.9× the textbook figure, and the model is alkalinity-aware because of it |
| **Two labs kept apart** | WaterGuru and Leslie's disagree sometimes; that is data, not error, and averaging them destroys it |

## How it fits together

Six boxes, before any of the detail. Two of them carry the name:
**poolhound server**, the web app you reach from anywhere, and **poolhound
local**, an optional page on the Pi for whoever is at the pool.

```mermaid
flowchart LR
    JANDY["<b>Jandy panel</b><br/>pump · salt cell<br/>heaters · lights"]
    USB["<b>USB adapter</b><br/>RS485"]
    PI["<b>Raspberry Pi</b><br/>AqualinkD +<br/>poolhound agent"]
    WEB["<b>poolhound server</b><br/>the web app"]
    LOCAL["<b>poolhound local</b><br/>page on the Pi<br/><i>optional</i>"]
    YOU(["<b>You</b><br/>any browser"])

    WG["WaterGuru<br/><i>optional</i>"]
    LES["Leslie's<br/><i>optional</i>"]
    WATER["Water meters ·<br/>drain valve<br/><i>optional, via<br/>Home Assistant</i>"]

    JANDY ---|"two wires"| USB
    USB ---|"USB"| PI
    PI ==>|"connects OUT<br/>nothing comes in"| WEB
    WG -.->|"lab results"| WEB
    LES -.->|"lab results"| WEB
    WEB --- YOU
    PI -.-|"house network"| LOCAL
    WATER -.-|"read on the Pi"| PI

    classDef pool fill:#eef4fb,stroke:#2a78d6,color:#16202b
    classDef app fill:#eafaf3,stroke:#1baf7a,color:#16202b
    classDef opt fill:#fdf3e7,stroke:#c98a2e,color:#16202b,stroke-dasharray:4 3
    class JANDY,USB,PI pool
    class WEB,YOU app
    class WG,LES,LOCAL,WATER opt
```

**The panel is at the pool; the web app can be anywhere.** The only link between
them is the thick arrow, and it is drawn that way round on purpose — the Pi
opens it, so nothing needs to reach into the house. The dashed boxes are
optional. Two are where water *test results* come from, and poolhound works
without either (you can type readings in by hand, or use it purely to control
the pool). The third, **poolhound local**, is a page the Pi serves on the house
network — step 8. The fourth is **water in and water out**: a meter on the fill
line, a meter on the drain line and a smart valve on the drain, which the Pi
reads through Home Assistant beside it and which poolhound can open for a set
number of minutes — [Water in, water out](#water-in-water-out).

Now the same thing with the parts that matter for running it:

```mermaid
flowchart LR
    subgraph house["Your house — nothing here accepts a connection from outside"]
        direction TB
        PANEL["1 · Jandy panel<br/><i>pump · salt cell · heaters · lights</i>"]
        AQD["3 · AqualinkD<br/><i>on the Pi (2)</i>"]
        AGENT["4 · poolhound-agent<br/><i>reads the panel,<br/>connects OUT</i>"]
        HA["Home Assistant<br/><i>optional · fill and drain<br/>meters, drain valve</i>"]
        PANEL ---|"RS485, 9600 baud"| AQD
        AQD ---|"HTTP on the house LAN"| AGENT
        HA ---|"loopback, its own token"| AGENT
    end

    subgraph server["Your server"]
        direction TB
        PROXY["6 · Reverse proxy<br/><i>TLS · decides who may do what</i>"]
        APP["5 · poolhound<br/><i>renders the site,<br/>queues commands</i>"]
        PROXY --- APP
    end

    subgraph durable["Storage that outlives the server"]
        FILES[("Readings<br/><i>CSV on a file share</i>")]
        VAULT[("Passwords<br/><i>a secrets vault</i>")]
    end

    LABS["7 · WaterGuru · Leslie's<br/><i>lab results</i>"]
    MAIL["Email<br/><i>alarms</i>"]
    YOU(["You"])

    AGENT ==>|"samples every 15 min<br/>bearer token"| APP
    APP -.->|"commands, held open"| AGENT
    APP --- FILES
    APP --- VAULT
    LABS -->|"daily pull"| APP
    APP --> MAIL
    YOU -->|"stats, chemistry,<br/>volume calculator"| PROXY
    YOU -->|"control, doses, settings<br/><b>sign-in required</b>"| PROXY

    classDef box fill:#eef4fb,stroke:#2a78d6,color:#16202b
    classDef store fill:#eafaf3,stroke:#1baf7a,color:#16202b
    classDef ext fill:#fdf3e7,stroke:#c98a2e,color:#16202b
    class PANEL,AQD,AGENT,HA,PROXY,APP box
    class FILES,VAULT store
    class LABS,MAIL,YOU ext
```

**Read the two arrows between the house and the server together.** The thick one
is the agent pushing samples up; the dotted one is a command travelling back
down *inside that same connection the agent opened*. There is no arrow pointing
into the house, and that is the whole architecture: the panel has no
authentication of its own, so it is never made reachable — no forwarded port, no
proxy to it, no VPN onto its network.

The numbers match [the setup guide](#setting-it-up-component-by-component):

| | Component | Runs on | Set up in |
|---|---|---|---|
| 1 | The panel and its RS485 pair | at the pool | [step 1](#1-the-panel-and-the-rs485-pair) |
| 2 | Raspberry Pi | at the pool | [step 2](#2-the-raspberry-pi) |
| 3 | AqualinkD | the Pi | [step 3](#3-aqualinkd) |
| 4 | poolhound-agent | the Pi | [step 4](#4-the-poolhound-agent) |
| 5 | poolhound | your server | [step 5](#5-the-server) |
| 6 | Reverse proxy and sign-in | in front of the server | [step 6](#6-sign-in) |
| 7 | The two lab collectors | your server | [step 7](#7-lab-collectors-optional) |

Only 1–3 are specific to a Jandy panel. Stop after 5 and you have the dashboard,
the chemistry and the calculator; 6 matters only if the server faces the
internet.

**The one arrow that matters** is the dotted one. AqualinkD has no
authentication of any kind — anything that can reach it on your network can
start your heater — so nothing outside the house is ever allowed to open a
connection toward it. The agent connects *outward* and waits for commands on
that connection. There is no inbound path, no port forward and no tunnel.

Everything else follows from that. Commands are validated three times against
one shared catalogue, the server rate-limits them, and the agent refuses
anything not on the list. The confirmed state of a switch always comes from a
*reading* rather than from the fact that a command was accepted.

## Getting started

poolhound runs in two places: **a server** (a container behind Caddy and
sign-in, which collects, renders and serves the pages) and **a Raspberry Pi**
at the pool (the agent, which talks to the panel).

**[DEPLOY.md](DEPLOY.md) is the checklist**: what each machine needs first,
then one command on each. Each command asks a few questions and does the rest.

```bash
# on the server: any Linux machine, ports 80 and 443 open, DNS pointing at it
git clone https://github.com/jchirayath/poolhound && cd poolhound
sudo ./deploy/install.sh

# on the Pi: AqualinkD already running and wired to the panel
git clone https://github.com/jchirayath/poolhound && cd poolhound
sudo ./deploy/install-pi.sh
```

The server's installer asks for:

- the hostname;
- an email for Let's Encrypt;
- the pool's time zone;
- a password, or press Enter to have one generated.

It then:

- writes `deploy/.env`, the sign-in file and the agent token;
- starts Caddy, poolhound and the jobs service;
- installs the collectors' cron schedule;
- waits until the site answers on https.

The Pi's installer asks for:

- the server's address;
- the agent token, which the server's installer tells you how to display;
- the time zone.

It then installs the agent as a locked-down systemd service. Run either one
again after `git pull` to update; both keep your answers.

Credentials for the labs, the email relay and the assistant go in the
encrypted vault through the Settings tab: never in the repo, never in a
config file. `deploy/bootstrap-server.sh` is the author's own deployment, on
an Azure VM with Key Vault and an Azure Files share; you do not need it. See
**[deploy/](deploy/)** for the full runbook.

### Developing

The gates run on the server image's own Python (the version on
`deploy/Dockerfile`'s `FROM` line, 3.12) with the locked dependencies, because a
gate that passes on a different Python or a different Pillow is not a gate on
what ships. This is what CI does, in `.github/workflows/gates.yml`:

```bash
python3.12 -m venv .venv
.venv/bin/pip install --require-hashes -r deploy/requirements.txt
.venv/bin/pip install playwright && .venv/bin/python -m playwright install chromium
cp config/config.example.toml config/config.toml   # every gate needs a config

.venv/bin/python bin/selftest     # the pure functions
.venv/bin/python bin/render       # both builds; contrast reads the result
.venv/bin/python bin/contrast     # WCAG on every palette
.venv/bin/python bin/drive        # both builds in a real browser at phone width
```

The Pi is different: its agent runs on the OS's own `/usr/bin/python3`, which must
be **Python 3.11+**, with no venv and no packages, so the agent loads from the standard
library alone. `checks/parity.py` holds it to that, and `deploy/update-pi.sh`
refuses a Pi whose Python is below the floor. [SITE.md](SITE.md) explains how
the site is built and how to add a tab; [CLAUDE.md](CLAUDE.md) is the
contributor's orientation and the rules the gates enforce.

## What's new

<table>
<tr>
<td colspan="2" valign="top">

**Alexa**

- **Ask it about the water**: *"Alexa, ask Pool Hound what the chlorine
  is"* — or the pH, the temperature, whether the pump or spa is running,
  or *how the pool is*.
- **Switch circuits and start scenes by name**: *"Alexa, turn on the pool
  light"*, *"Alexa, turn on Spa session"*. Every command goes through the
  same checks as a button and is recorded as the person who linked.
- **Only people who may operate the pool can link a speaker**, and whether a
  voice may light a heater is chosen per platform on the Settings tab.
  Google Home's device controls are built too, but cannot be asked about
  chemistry. Setup: [docs/VOICE.md](docs/VOICE.md).

**Water in, water out**

- **Open the pool drain from the Control tab**, for a set number of
  minutes, with the valve's own timer set first and read back so it shuts
  on time whatever else fails. The card follows the run every few seconds —
  open, how long, gallons so far — and says it has shut when the valve does.
  Admin only. [More](#opening-the-drain-from-the-control-tab)
- **How long to drain, worked out for you**: the rain since the last drain,
  less evaporation, over the pool's surface, at the rate the drain meter
  measured. Heavy rain is emailed once with the minutes.
- **Fill and drain meters, read by the Pi** through Home Assistant, with a
  Water meters card on Collection and alerts for a valve left open, a drain
  nothing is counting, a reader that stopped and a low battery. The first
  timed drain calibrated the line at 3.17 gal/min.
- **The volume, measured by the doses**: a fit across every logged dose and
  the lab results either side, on Home, beside the traced figure.
  [More](#measured-by-the-doses)
- **A mailed WaterGuru result is dated by the day it was sampled**, not the
  day the lab answered — and **Posted a sample**, on the Collection tab, on
  the day it goes out, dates it before it arrives.

</td>
</tr>
<tr>
<td width="50%" valign="top">

**At the pool**

- **Scenes have Stop**, and one button that follows the panel: *Run*
  while the scene is off, *Stop* while the panel reports it on. Stop
  switches off what the scene turned on, heaters first and the filter pump
  last.
- **Switch off later** in one tap — the filter pump in two hours, a heater
  in one, or everything — and *everything off* on a schedule, nightly if
  you like. Both are on poolhound local too, where an idle scene says
  that Stop shows while it is on, and **Everything off** sits under its
  circuits.
- **An alert when anything runs too long** — a scene, a light, the sheer,
  the spa or a heater still on after 8 hours, however it was turned on.
  The hours are yours, on Settings › Notifications.
- **poolhound local presses as the app does** — On and Off go through the
  Pi, so a heater keeps its cooldown and its automatic off; an Off that
  does not take is emailed and tried again; and spa mode left on at the
  wall is switched off after five hours. A stuck air sensor, which blinds
  the freeze alarm, is emailed too.
- **Every setpoint from poolhound local** — the salt cell's output, both
  heaters' temperatures and freeze protection, set from the page on the
  house network under the app's range, cooldown and read-back; a heater is
  asked about first, and so is a salt cell at 0%. Its circuits carry the
  names given in the app's settings.
- **Scenes and schedules run by the Pi itself**, kept in step with the
  server, so they carry on with the internet down.
- **The panel's own programs**, read at a glance and their times changed in
  place, through a patched AqualinkD that walks the handheld's menus.
- **AqualinkD's schedules** added, paused and removed from the Control tab.
- **Pump speed in RPM** on every card, scene and schedule — shown, not set,
  on a PDA panel, which cannot take the change.

</td>
<td width="50%" valign="top">

**Under the hood**

- **Renders about three times faster** — a year of data in one second
  instead of three, on a background thread — and `/api/health` answers
  repeat polls from a cache in well under a millisecond.
- **A full security review, fixed**: bounded photo uploads and connections,
  per-client rate limits, exactly one inline script per page, spreadsheet-safe
  exports, and every dependency locked with hashes.
- **Offs are never held back** — not by a cooldown, a rate limit or a flood
  of ons.
- **Backups kept 30 days, 8 weeks and 12 months**, with a copy pulled off
  the machine every night.

</td>
</tr>
</table>

---

# How it is built

Turning pool chemistry from guesswork into a fitted model.

It records three things that are never normally written down together — what the
pool equipment *did*, what the water *became*, and what was *added to it* — so
the relationship between them can be measured instead of guessed.

> **[THEORY.md](THEORY.md)** — the chemistry, why it is fittable, and what each
> coefficient buys you. Read that for the *why*; this file is the *how*.
>
> **[SITE.md](SITE.md)** — how the website itself is put together: the two
> builds and the boundary between them, the tab model, the render pipeline, and
> the recipe for adding a tab.

```
~15,000 gal (estimated) · in-ground · plaster · salt cell · muriatic 31.45%
```

**Targets are computed, not configured.** Free chlorine is a fraction of
cyanuric acid, not a fixed band, and a salt pool wants lower alkalinity than a
chlorine pool because the cell pushes pH up all day. Hard-coding a target list
here would be a fourth place for it to drift — see
[Targets follow the sanitiser](#targets-follow-the-sanitiser-not-a-generic-chart).

**Pool volume is an estimate**, and every dose calculation multiplies through it,
so the pages say so wherever a number depends on it. It is also the one input the
fit can eventually correct: a logged dose with a measured response is a
measurement of the volume it went into.

## Setting it up, component by component

[Getting started](#getting-started) and [DEPLOY.md](DEPLOY.md) are the quick
route, with the installers doing these steps for you. This section is the long
one: what each part is and why it is set up that way, where the pool is in one
place, the server is in another, and neither trusts the network between them.

Work through it in order — each part assumes the one before it is answered.
Nothing here needs a VPN or a forwarded port; **see [Do I need a
VPN?](#do-i-need-a-vpn) for why that is deliberate rather than an omission.**

| # | Component | Where it runs | What it is for |
|---|---|---|---|
| 1 | [The panel and the RS485 pair](#1-the-panel-and-the-rs485-pair) | at the pool | the wire that carries everything |
| 2 | [The Raspberry Pi](#2-the-raspberry-pi) | at the pool | hosts the next two |
| 3 | [AqualinkD](#3-aqualinkd) | on the Pi | turns RS485 into a local HTTP API |
| 4 | [The poolhound agent](#4-the-poolhound-agent) | on the Pi | pushes samples out, executes commands |
| 5 | [The server](#5-the-server) | anywhere | serves the pages, holds the queue |
| 6 | [Sign-in](#6-sign-in) | in front of the server | decides who may operate the pool |
| 7 | [The collectors](#7-lab-collectors-optional) | on the server | the two labs |

You can stop after any step. After 3 you have equipment data locally; after 5
you have the dashboard; 6 is only needed if the server faces the internet; **7 is
optional** — the lab accounts are one way to get water readings in, not a
requirement. Control-only is a supported setup.

---

> **The wiring detail lives in the app, not here.** The Guide tab carries the
> panel diagram, the adapter part number, the RS485 colours and the AqualinkD
> settings — written at the panel, and readable with the breaker off and no
> internet, which is where you will want them. This README gives the shape; the Guide
> gives the detail for step 1 and step 3.

### 1. The panel and the RS485 pair

Two conductors carry everything. On a Jandy panel they are the RS485 terminals
inside the enclosure, and they connect to a USB-RS485 adapter on the Pi.

> **Mains voltage is inside this enclosure.** Kill the breaker before the cover
> comes off. The RS485 pair is low voltage, but it lives next to conductors that
> are not.

- **Only the two signal conductors are used.** Power and ground on both sides
  stay where they are.
- **Polarity matters and is not labelled consistently.** If nothing appears on
  the bus, swap the two and try again — crossed leads do no damage, but +12 V
  on a signal pin destroys the adapter.
- Use a **shielded twisted pair** if the run is more than a few metres.

The **Guide tab** in the running app has the wiring diagram, the adapter part
number, and the panel-specific details — written at the panel, and readable with
the breaker off.

---

### 2. The Raspberry Pi

Any Pi with an Ethernet or Wi-Fi connection to your LAN. It needs to reach the
panel by wire and your server by HTTPS; it does **not** need to be reachable
from anywhere.

Raspberry Pi OS bookworm or later already has the Python the agent needs
(3.11 or newer, standard library only). AqualinkD's scheduler needs `cron`:

```bash
sudo apt update && sudo apt install -y cron
```

The time zone matters more than it looks: AqualinkD's `sync_panel_time` writes
the Pi's clock into the panel. `deploy/install-pi.sh` asks for the zone and
sets the Pi's clock to it.

> **Nothing writes to the SD card.** Two cards have already died on this board
> through write wear. The agent keeps its state in `/run`, which is tmpfs, and
> that is a constraint to preserve rather than an implementation detail —
> if you add logging to a file here, put it somewhere that is not the card.

---

### 3. AqualinkD

[AqualinkD](https://github.com/sfeakes/AqualinkD) is a separate project and does
the hard part. Install it from its own instructions, then set these in
`/etc/aqualinkd.conf` — they are the ones that are not obvious and that cost the
most time to discover:

| Setting | Value | Why |
|---|---|---|
| `panel_type` | your actual panel | the installed default is often wrong, and the wrong type mis-maps every button |
| `device_id` | `0x60` | pinned; left at `0xFF` it re-probes the bus for ~70 s on every start |
| `listen_address` | `http://0.0.0.0:8000` | the default is port 80, which collides with a web server. The directive is `listen_address`, **not** `socket_port` |
| `read_RS485_swg`, `read_RS485_ePump`, `read_RS485_vsfPump` | `yes` | sniffs devices off the bus — this is what surfaces pump RPM, watts and the salt cell |
| `button_NN_pumpID` | your pump's ID | binds the discovered pump to the filter circuit; without it the daemon finds the pump and discards its readings |
| `enable_scheduler` | `yes` | needs the `cron` package **and** a pre-existing `/etc/cron.d/aqualinkd`, which it will not create |
| `sync_panel_time` | `yes` | requires the Pi's timezone to be right |

Check it before going further:

```bash
curl http://127.0.0.1:8000/api/devices     # every circuit the panel reports
```

If that returns circuits, the hard part is done. **Do not rename the circuits in
`aqualinkd.conf`** — poolhound maps them by the panel's own names.

---

### 4. The poolhound agent

This is the piece that makes the pool reachable without exposing it. It runs on
the same Pi as AqualinkD and reaches it over the Pi's own loopback, pushes
samples **out** to the server, and holds one connection open waiting for
commands.

Reaching it over loopback is the agent's choice, not a restriction on AqualinkD:
`listen_address` above binds `0.0.0.0:8000`, so AqualinkD answers on every
interface and **anything on the house LAN can drive the pool, with no
authentication of any kind.** That is why nothing here exposes or proxies it,
and why the connection is opened outward. See *What this does not protect
against*.

On the Pi, from a clone of this repository:

```bash
sudo ./deploy/install-pi.sh
```

It asks for the server's address, the agent token and the time zone, and
then, optionally, for water meters and a drain valve read through Home
Assistant (below). The
token is the one the server's `install.sh` generated; on the server,
`sudo cat deploy/agent.token` prints it. The installer then:

- checks that AqualinkD answers;
- creates the `poolhound` system user;
- writes `/etc/poolhound/agent.env` and `/etc/poolhound/agent.token`, both
  0600, the token owned by `poolhound`;
- installs and starts the agent through `deploy/update-pi.sh`.

Run it again after `git pull` to update. `--reconfigure` asks the questions
again.

#### The water meters and the drain valve, optional

If Home Assistant runs beside the agent and can see a fill meter, a drain
meter or the drain valve, the agent reads them too: a second thread,
`meter_reader` (`poolhound/hameters.py`), asks Home Assistant on loopback for
each configured entity every five minutes, pushes a reading to
`/api/agent/meter` only when something changed (and an unchanged one hourly,
so the server can tell a quiet meter from a reader that stopped), and the
server appends it to `meters.csv`. It is a GET-only client with its own
token, kept in `/etc/poolhound/ha.token`, mode 600, and never in
`agent.env`; a failure is logged and retried and never stops the sampler.

**Opening the drain** is a separate client, `poolhound/havalve.py`, and it
exists only when the installer is given the valve's own run timer. The drain
is teed off the filter pump and moves no water without it, so
`poolhound/drainpump.py` starts a stopped pump before the valve opens and
stops it when the drain ends -- only a pump the drain started, only if
nobody has switched it since, and never while one of the panel's programs has
it on (a drain that started the pump at 08:29 once stopped it at 10:19, in the
middle of the 10:00-4:00 filter program). A drain pressed while the pump is
resting after it stopped waits out the rest, up to five minutes and outside
the agent's command lock, instead of being refused; poolhound local's drain
card shows the Pi's answer -- open, waiting, or refused and why -- rather than
"started". A pump the panel stops part-way through a drain
(its program, at its hour) is started again once and stopped when the drain
ends; stopped a second time at the panel, or by poolhound itself, the drain is
closed instead, since it moves nothing without the pump. A drain open when
the agent restarts (every `update-pi.sh` restarts it) is read back from
`/run/poolhound/drain.json` and its end re-armed; one that ended while the
agent was down is finished at once, or, more than five minutes after, its pump
is left as it is. A reboot clears `/run`, and the valve still shuts on its own
timer. See
[Water in, water out](#water-in-water-out) for what it does and why it reads
everything back. [DEPLOY.md](DEPLOY.md) has the questions the installer asks,
including making a non-administrator Home Assistant user for the token, and
[docs/WATER-METERS.md](docs/WATER-METERS.md) the design and what was measured
before any of it was built.

`deploy/update-pi.sh` does the shipping, and you can also run it from another
machine on the house LAN, over ssh. That needs passwordless `sudo` for the
ssh user on the Pi, and `rsync` at both ends:

```bash
PI_HOST=<the Pi's address> ./deploy/update-pi.sh --check   # what revision is the Pi running?
PI_HOST=<the Pi's address> ./deploy/update-pi.sh           # back up, ship, restart, verify
```

It exists because hand-rsyncing is exactly how the agent fell three weeks behind
with nothing saying so — the fix for a hardcoded empty `pump_watts` could not
take effect because shipping it was a step somebody had to remember. `--check`
compares the Pi's `REVISION` against your checkout and exits non-zero on a
mismatch; the first run after that check was written found the agent 34 commits
behind. `PI_USER` and `PI_KEY` default to the current user and
`~/.ssh/id_ed25519`. On the Pi itself, `sudo PI_HOST=local ./deploy/update-pi.sh`
does the same without ssh. It refuses a Pi that `install-pi.sh` has not set up.

There are **three** units, not one. `update-pi.sh` installs all three,
enables the agent and the timer, reloads systemd and reports whether the
timer came up. By hand it is:

```bash
sudo cp deploy/poolhound-agent.service \
        deploy/poolhound-agent-ensure.service \
        deploy/poolhound-agent-ensure.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now poolhound-agent poolhound-agent-ensure.timer
systemctl status poolhound-agent
```

For a long time the deploy script rsynced the source and stopped there, so
`/etc/systemd/system` held whatever had been hand-placed months earlier. **A
unit file in the tree that no deploy installs is documentation, not
configuration** — and the proof of how much that mattered is that the
ordering-cycle fix below could not have reached the Pi by running the script.

#### Three mechanisms, because "is it alive" is three questions

| Mechanism | Answers | What it caught |
|---|---|---|
| `Restart=always` | *it died* | an ordinary crash |
| `poolhound-agent-ensure.timer` | *it is not running* | a start job systemd **deleted** (below), or a service stopped by hand and forgotten |
| `WatchdogSec=120` + link staleness | *it is running and not working* | a reboot with DNS down: the agent sat `active` for eight minutes logging "stream lost; retrying" and reaching nothing |

The healer fires 2 min after boot — late enough that the boot transaction is
over — and every 5 min after. It is silent when the answer is yes and logs one
line at warning level when it had to act, because a self-healer that logs
nothing turns a fault into something that fixes itself and is never written
down. `LogLevelMax=warning` keeps systemd's own Started/Finished pair — some 600
journal records a day — off a card that has already killed two boards. **To stop
the agent deliberately you must stop the timer too**, since `inactive` cannot
tell maintenance from a fault and one that tried to guess intent would be one
that declined to heal:

```bash
sudo systemctl stop poolhound-agent-ensure.timer poolhound-agent
```

What the watchdog ping *means* is the whole design. A ping on a timer would
prove a thread is scheduled, which was never in doubt; the agent pings only
while it has had contact with the server inside `LINK_STALE_S` (600s) and
withholds it otherwise, so systemd restarts a process whose view of the network
is stuck and a fresh one re-resolves DNS. Contact includes a heartbeat, because
an idle pool is the normal case.

#### Do not order this unit behind AqualinkD

`poolhound-agent.service` used to carry `After=aqualinkd.service`. AqualinkD
ships with `After=network.target multi-user.target` while also being
`WantedBy=multi-user.target`, which puts anything behind it inside an ordering
cycle — and systemd resolves a cycle by **deleting a job**. It deleted ours. The
agent did not run for 71 hours, and the way it presents is the nasty part:
`inactive (dead)`, `Result=success`, `NRestarts=0`, no `ExecStart` in the
journal, and `systemctl is-enabled` cheerfully reporting "enabled". Two lines at
boot are the entire record:

```
multi-user.target: Found ordering cycle on poolhound-agent.service/start
multi-user.target: Job poolhound-agent.service/start deleted to break
                   ordering cycle starting with multi-user.target/start
```

`After=network-online.target` only, now. The ordering was a nicety anyway — the
agent polls AqualinkD over HTTP and retries with backoff, so starting first
costs a few seconds of retries. Note that AqualinkD's own unit still has the
cycle-shaped ordering; it starts today because systemd broke the cycle at our
expense, and with us out of the chain it may pick differently.

#### The sandbox, and the one line that has to be in it

The unit is deliberately locked down — `ProtectSystem=strict`, no new
privileges, `MemoryDenyWriteExecute`, a `@system-service` syscall filter, and
`ReadWritePaths=/run/poolhound` so it cannot touch the card. The token is read
from a file rather than an `Environment=` line, because those are visible in
`systemctl show` and in `/proc` to any local user.

`RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`, and **the AF_UNIX is
load-bearing**. `sd_notify` opens an AF_UNIX datagram socket to
`$NOTIFY_SOCKET`; shipped without it, `socket()` raised `EAFNOSUPPORT`, the
agent's deliberately non-fatal notify handler swallowed the error exactly as
designed, not one ping was ever sent, and systemd killed the process at
start+120s for being silent — every two minutes, forever, with nothing in the
journal admitting it. Two correct behaviours composing into a restart loop.
`NotifyAccess=main` is load-bearing for the same reason: its default is `none`
for every `Type` but `notify`, so the ping would be received and discarded.

A unit file cannot prove any of this and neither can a test suite. The proof is
that the timestamp **advances**, because it only moves when systemd has actually
received a datagram:

```bash
systemctl show poolhound-agent -p WatchdogTimestamp -p NRestarts
```

---

### 5. The server

The container binds `0.0.0.0` but its port is
`expose`d and **never published** — those two facts have to be read together.
Everything reaches it through a reverse proxy that terminates TLS and enforces
sign-in.

```bash
sudo ./deploy/install.sh        # on the server; DEPLOY.md is the checklist
```

It generates the agent token into `deploy/agent.token` (0600, owned by the
containers' user), and the stack hands it to poolhound as a compose secret at
`POOLHOUND_AGENT_TOKEN_FILE`. The Pi holds the same value. An unconfigured
server **refuses** agent connections rather than accepting unauthenticated
ones.

The author's own server is different: an Azure VM, the history on an Azure
Files share, the secrets in Key Vault, merged into a stack that runs other
services. `deploy/bootstrap-server.sh` provisions and verifies that one, and
**[deploy/README.md](deploy/README.md#the-azure-deployment)** has the steps.
It creates the share and the vault if they are missing, but **empty**: it
cannot recreate what was in them. A script that could recreate your secrets
would be a script that contains them, and the history comes back from a
backup.

---

### 6. Sign-in

Only needed if the server is reachable from the internet.

**poolhound does not implement authentication, deliberately.** It reads an
identity header that a proxy in front of it sets, and **refuses every write when
that header is missing** — so a proxy rule that stops matching fails closed
rather than open. Any proxy that can set one of these works:

```
X-MS-CLIENT-PRINCIPAL-NAME   # Azure Easy Auth / Entra
X-Forwarded-Email            # oauth2-proxy
X-Forwarded-User             # anything, including plain basic auth
X-Auth-Request-Email
```

Whatever that header says becomes the name recorded against every dose, every
settings change and every command in `audit.csv`. Pick something that identifies
a person.

#### Strip the headers on the way in — and then prove the strip happened

A proxy that sets an identity header must also **delete** any copy the client
supplied, on every request, or anybody can name themselves. The reference
configs do that for all five headers. But stripping on the vhost only covers the
path internet traffic takes, and for months this was the weakest boundary in the
whole system: poolhound's own source said so —

> these headers are trusted because of DOCKER NETWORK MEMBERSHIP plus Caddy
> stripping them on the one path from outside. Anything that can already open a
> socket to this container can claim to be anybody.

On the author's stack that docker bridge turned out to carry eleven sibling
containers, and neither compose file declared a `networks:` key. One HTTP
request from any of them reached `/api/health`, was believed, and was handed the
write token and `admin`.

So the proxy now presents a **shared secret of its own, after the strip block**,
and poolhound compares it with `hmac.compare_digest` *before* it reads any
identity header:

```bash
openssl rand -hex 32        # POOLHOUND_PROXY_SECRET in deploy/.env; install.sh does this for you
```

```caddyfile
reverse_proxy poolhound:8787 {
    header_up -X-MS-CLIENT-PRINCIPAL-NAME     # strip all five first…
    header_up -X-Forwarded-Email
    header_up -X-Forwarded-User
    header_up -X-Auth-Request-Email
    header_up -X-Poolhound-Proxy-Auth

    header_up X-Forwarded-User {http.auth.user.id}
    # …THEN present the secret, so a client that supplied it has already had
    # it removed.
    header_up X-Poolhound-Proxy-Auth {$POOLHOUND_PROXY_SECRET}
}
```

A request that cannot prove it came through the proxy falls through to the peer
test, which is what keeps a workstation on loopback `local`.

**It is opt-in**, for the same reason the access policy is: an upgrade that began
refusing every identity header would lock the owner out of their own pool. So
the gap is made visible instead of assumed closed — `/api/health` reports
`proxy_auth`, and `deploy/bootstrap-server.sh --check` counts an unset secret as
a **failure** and prints the `openssl` line above. Network isolation is the
belt-and-braces half: a dedicated docker network with only the proxy attached.
On the author's stack it lives in the host's compose file, which this
repository does not carry, and it was applied on 2026-10-07: the containers
that can reach poolhound went from eleven to two, and `--check` grades it.
The standalone stack (`deploy/compose.yml`) runs nothing else, so it has no
neighbours to isolate from.

#### Option A — a username and password, no identity provider

The simplest thing that works, and it needs nothing beyond Caddy. Good for a
household, a single user, or anyone who does not want to run an IdP:

```caddyfile
pool.example.net {
    # caddy hash-password --plaintext 'your-password'
    basic_auth {
        alice $2a$14$Zc0s...replace-with-your-own-hash
    }

    reverse_proxy poolhound:8787 {
        # THIS LINE IS THE IMPORTANT ONE. Without it poolhound sees no identity
        # and refuses every write — the page loads and nothing saves.
        header_up X-Forwarded-User {http.auth.user.id}

        # Never let a client supply its own identity.
        header_up -X-MS-CLIENT-PRINCIPAL-NAME
        header_up -X-Forwarded-Email
        header_up -X-Auth-Request-Email
    }
}
```

Caddy gets and renews the TLS certificate on its own. `basic_auth` covers the
whole site, so the public half — the volume calculator and the chemistry
reference — is behind the password too; if you want those public, apply
`basic_auth` only to the private paths using the same matcher shape as the
reference config.

Verified against the running server: a request carrying
`X-Forwarded-User: alice` is admitted, its writes succeed, and they are recorded
as `alice`.

#### Option B — an identity provider

Use this if you want SSO, multiple accounts, MFA, or an audit trail your
organisation already keeps. The reference config
(`deploy/poolhound.caddy`) uses Caddy `forward_auth` to oauth2-proxy in
front of Entra, and the same shape works with Google, GitHub, Authelia or
Authentik.

Whichever you choose, the proxy config uses an **allowlist** of private paths,
not a blocklist. Be precise about what that buys, because the reference config
used to claim more than it delivers: the vhost ends with a catch-all that
proxies anything unmatched, so a route missing from the private list **is**
reachable at the proxy and is refused by poolhound itself — which issues no
session token to a caller the proxy did not vouch for, and requires `admin` for
any route `access.NEEDS` does not mention. Forgetting to list a path therefore
costs you a layer rather than opening a door. `bin/selftest` compares the vhost
against `access.NEEDS` so the omission cannot go unnoticed, and
`bootstrap-server.sh --check` compares both against the config Caddy is actually
running, which is not always the one on disk.

#### Who may do what

Your sign-in says **who** somebody is. An optional `[access]` section in
`config.toml` says **what they may do** with it:

| level | can |
|---|---|
| `view` | read the private tabs; change nothing |
| `operate` | switch equipment, log doses, record readings, correct a bad one |
| `admin` | all of that, plus settings, credentials and the export |

```toml
[access]
admins    = ["you@example.com"]
operators = ["partner@example.com"]
viewers   = ["guest@example.com"]
default   = "view"      # anyone admitted but not named
```

Addresses are matched case-insensitively against whatever your sign-in puts in
the identity header — the Settings tab shows you what that is for you.

> **Leave the section out and everyone your proxy admits is an administrator.**
> That is the historical behaviour and it is deliberate: a default-deny would
> lock you out of your own pool the first time you updated. It is the right
> answer when the proxy admits exactly your household, and the wrong one behind
> a shared sign-in or a group that can grow — so Settings says which of the two
> states your install is in rather than leaving you to find out.

The refusal happens on the server. The page also dims what a `view` account
cannot use, but that is courtesy, not the boundary — the same relationship the
two builds have with the proxy. The policy is not editable through the web UI on
purpose: a form that can grant administrator access is a form that can be used
to grant it.

With Option A (`basic_auth`) every account shares one password unless you give
people separate ones, so roles are only as good as the accounts underneath them.

---

### 7. Lab collectors, optional

**You do not need a WaterGuru pod or a Leslie's account.** They are two ways of
getting lab numbers in, and there are others. Skip this step entirely and
everything else still works:

| What you have | What you get |
|---|---|
| Nothing but the panel | Remote control, equipment history, pump and cell runtimes, the volume calculator, the chemistry reference. Every water measure reads **Unknown** with its target beside it — honestly blank rather than guessed. |
| A test kit or strips | All of the above, plus targets, doses and the "what to do next" list. Enter results on **Collection → Record a test result**; they reconcile with anything else exactly as the two labs do with each other. |
| A WaterGuru pod and/or a Leslie's account | All of the above, collected automatically once a day. |

Verified: an install with only equipment samples — no pod, no store account, no
doses — renders every tab with no errors, and the water tiles read "Unknown"
rather than inventing a number.

**Using it only to control the pool** is a legitimate setup. Do steps 1–6, skip
this one, and you have a controller you can reach from anywhere with no port
forwarded and nothing exposed. The chemistry half simply stays empty until you
give it something.

If you do have the accounts, add your logins through the **Settings** tab, which
puts them in an encrypted vault rather than a config file. Then:

```bash
bin/wg-collect      # WaterGuru: pod readings and mailed-in lab results
bin/leslies         # Leslie's: in-store photometer results
```

Schedule them with the sample cron in `deploy/poolhound-cron`. **`bin/wg-collect`
spends a real API call** — the upstream project asks for no more than one or two
a day, which is why the sample runs it once. Develop against a saved response
instead:

```bash
bin/wg-collect --from-file data/raw/wg-YYYYMMDD-HHMM.json
bin/leslies --from-file ...   # or --dry-run
```

**Weather is optional and needs no account.** Put the pool's coordinates under
`[weather]` in `config.toml` and `bin/weather` fetches, once a day from cron,
each ended day's sun (shortwave energy), sunshine hours, UV index, cloud, air
high/low/mean, rain and reference evaporation from
[Open-Meteo](https://open-meteo.com/) (CC BY 4.0). It sends the coordinates
**rounded to 0.1°** — about 11 km — and the timezone, nothing else, and the
Collection tab prints the pair it sent. The first run backfills the whole span
of the pool's history from the archive; each later run asks for any day still
missing and re-asks the last ten, whose archive figures are preliminary.

`weather.csv` is keyed on the pool's calendar date (`config.DEPLOY_TZ`), one
row per day, with a `source` column: `archive` (reanalysis) outranks `forecast`
(the forecast model's record of a day just ended, which arrives first). A
field the winner lacks — the archive has no UV index — is taken from the loser
and named in `carried`, e.g. `uv_max:forecast`. Today is never stored, and
neither is any forecast of a day to come. The raw responses are saved, wrapped
with the parameters that were sent, so the parser is developed offline:

```bash
bin/weather --dry-run                               # fetch and print, write nothing
bin/weather --from-file data/raw/weather-archive-YYYYMMDD-HHMM.json \
                        data/raw/weather-forecast-YYYYMMDD-HHMM.json
```

It is in the nightly backup and deliberately **not** in `config.HISTORY_FILES`:
a collector that backfills into an empty directory would otherwise disarm the
guard against seeding over an unmounted share.

### 8. poolhound local, optional

**poolhound local** is a page the Pi serves on the house network: friendly
circuit names, switching that checks the panel actually moved, and the agent's
list of every change at the panel and which way it came. It talks to AqualinkD
on the Pi, so it works when the internet does not — the case where the
**poolhound server** cannot help.

Nothing installs it and nothing needs it; poolhound runs the same without it. A
copy is `deploy/poolhound-local.html`. It needs the Pi's web server to proxy
`/poolapi/` to AqualinkD and, for the activity list and for naming its own
changes, `/poolactivity` and `/poolclaim` to the agent — see "Naming the door a
panel change came through" in `deploy/README.md`. It has no sign-in, like
AqualinkD itself, so it belongs on the house network and nowhere else.

---

### Do I need a VPN?

**No, and that is the point.** The pool controller has no authentication of its
own, so the design refuses to make it reachable at all — not through a forwarded
port, not through a proxy, and not through a VPN that would put it on a routable
path for anyone who gets onto that network.

Instead the agent opens **one outbound HTTPS connection** to your server and
waits on it. Nothing on the internet can open a connection toward the pool,
there is no inbound firewall rule to get wrong, and it works behind CGNAT.

You may still want a VPN or a tunnel **for your own administrative access to the
Pi** — SSH, AqualinkD's own web UI — and that is a separate decision from how
poolhound works. If you do, keep AqualinkD off any interface the VPN exposes.

The full comparison, including what happens if the server itself is compromised,
is in **[Why this is safer than exposing it or using a
VPN](#why-this-is-safer-than-exposing-it-or-using-a-vpn)**.

---

### Checking it works

```bash
curl http://127.0.0.1:8000/api/devices                   # on the Pi: AqualinkD is up
journalctl -u poolhound-agent -n 20                      # on the Pi: pushing, or why not
sudo PI_HOST=local ./deploy/update-pi.sh --check         # on the Pi: revision, token, AqualinkD
curl -s -o /dev/null -w '%{http_code}\n' https://<your host>/   # 200
```

Signed in, the **Control** tab says plainly when no agent is connected,
and disables every button rather than offering controls it cannot deliver.
`/api/health` carries the same count as `agents`, but only for a signed-in
reader: whether the house is reachable is not a public fact. If no agent
shows as connected while the service is running, the agent cannot reach the
server. Check the address in `/etc/poolhound/agent.env` and the TLS
certificate, and check that both ends hold the same token: a `401` in the
agent's log means they do not.


## The pieces, in detail

```mermaid
flowchart TB
    subgraph src["Where the numbers come from"]
        direction LR
        PANEL["Jandy PDA-6 panel<br/><small>pump, spa, sheer, cell</small>"]
        AQD["Raspberry Pi<br/>AqualinkD :8000"]
        WGAPI["WaterGuru cloud<br/>pod daily + mail-in lab"]
        LESAPI["Leslie's<br/>in-store lab"]
        YOU(["You, with a bottle"])
        PANEL -->|RS485| AQD
    end

    subgraph collectors["the server &mdash; cron, plus the agent pushing in"]
        direction LR
        S1["poolhound-agent<br/>on the Pi, every 15 min"]
        S2["bin/wg-collect<br/>14:00"]
        S3["bin/leslies<br/>14:05"]
        SRV["bin/serve<br/>behind Caddy + Entra"]
    end

    subgraph store["data/ and config/ &mdash; never committed"]
        direction LR
        D1[("samples.csv")]
        D2[("readings.csv<br/>lab.csv")]
        D4[("leslies.csv")]
        D5[("chemicals.csv")]
        CFG[("config.toml")]
    end

    REN["bin/render &mdash; the only thing that makes a page"]
    SITE["site/index.html &middot; site/admin.html<br/>Poolhound info &middot; Control &middot; Chemistry &middot; Settings"]

    AQD -->|HTTP poll| S1
    WGAPI --> S2
    LESAPI --> S3
    YOU --> SRV

    S1 --> D1
    S2 --> D2
    S3 --> D4
    SRV --> D5
    SRV --> CFG

    D1 --> REN
    D2 --> REN
    D4 --> REN
    D5 --> REN
    CFG -.-> REN
    collectors -.->|each run triggers| REN
    REN --> SITE
    SRV -.->|serves| SITE
```

Three things to read out of that shape:

**Everything flows one way into `data/`, and the page is derived.** No page reads
a vendor API, and no collector writes HTML. `bin/render` is the only thing that
turns data into a page, which is why every collector calls it when it finishes —
the page can never claim something the CSVs do not say.

**Nothing writes to the Raspberry Pi.** The arrow to `AqualinkD` is a read. That
board has already destroyed two SD cards through write wear.

**`bin/serve` is the only component that writes anything a human typed**, and it
is bound to loopback. It is also the only optional one: without it the site is
still generated, still served by anything, still complete — the two forms simply
become the command line.

## Why this is safer than exposing it or using a VPN

This is the design decision everything else follows from, so it is worth being
precise about — including about what it does *not* protect.

### The problem

**AqualinkD has no authentication of its own.** Not a weak password: none. It is
a local API on a trusted LAN, which is exactly the right design for what it is.
Anything that can reach it on the network can start the spa heater, run the pump
dry, or turn off freeze protection in January.

So the question is never "how do we secure the connection to it" but "how do we
avoid it ever being reachable in the first place".

### The three options, and what each actually costs

| | What you expose | If the exposed thing is compromised |
|---|---|---|
| **Forward a port** | the controller, to the internet | full pool control, immediately, by anyone |
| **VPN into the LAN** | the whole network segment, to every VPN client | the attacker is *on your home network* |
| **Outbound agent** (this) | nothing — no listening port at the house | an attacker can send commands the agent will still validate, and reach nothing else |

**Forwarding a port** is not a middle ground. An unauthenticated control API on
a routable address is found by internet-wide scanners in hours, and a
non-standard port is not a secret — it is one extra line in a scan. There is no
password to get wrong because there is no password.

**A VPN is genuinely better**, and for some jobs it is the right answer. But
look at what it grants: a VPN client is a device on your LAN. It can reach the
controller *and* everything else on that segment — the NAS, the cameras, the
printer with firmware from 2017. You are now protecting the pool with the
security of a credential on a phone that might be lost, and maintaining a second
service that has itself had critical CVEs. It also still needs an inbound path,
which is a problem behind CGNAT. A VPN moves the pool controller from "exposed
to the internet" to "exposed to everything that gets onto the VPN", which is
better but is not the same as "not exposed".

### What poolhound does instead

Nothing at the house accepts a connection. The agent opens **one outbound TLS
connection** to your server and holds it, and commands travel back down inside
it. Concretely:

- **No forwarded port, no inbound firewall rule, no listening service** reachable
  from outside. Nothing to scan, nothing to misconfigure. It works behind CGNAT.
- **The server never reaches the pool.** It cannot. It has no route to the house
  LAN and no credentials for it — it can only leave a note the agent collects.
- **The agent decides what it will do**, and it is the last word because it is the
  only check an attacker cannot skip by talking to something else. Every command
  is validated against `commands.py` on arrival, *after* the server has already
  approved it:

  | Check | Enforced |
  |---|---|
  | Shape and a well-formed id | `set`, `setpoint`, `heat`, `all_off`, `resync`, `program`, `cron` — nothing else. A `cron` command's every field is rebuilt from known parts (see *AqualinkD's own schedules*) |
  | Known device | 8 switches and 5 setpoints, by name. `Extra_Aux` — the solar valve — is deliberately absent, so it cannot be commanded at all |
  | Age | 300 s, so a captured command cannot be replayed later |
  | Replay | ids already executed are refused |
  | Rate | 12 commands a minute |
  | Per-device cooldown | 120 s on the filter pump, 300 s on the heaters — a compromised server cannot short-cycle a gas heater or a pump motor. A heater's on/off (`heat`) and its temperature have separate clocks, so setting the temperature and then switching it on is not refused. 180 s between two changes to one panel program |
  | A program change | the device as the panel's PROGRAM list writes it, and two different 24-hour times. The server has already checked the device holds exactly one program; AqualinkD checks again |

### The honest part: what happens if the server *is* compromised

Someone who takes the server can send commands, and the agent will execute the
ones that pass the checks above. They can turn your pool light on. Over time and
within the cooldowns, they could run the pump or a heater and cost you money.

What they **cannot** do is reach anything else. There is no tunnel, no route and
no credential from the server into the house. The blast radius is the set of
circuits in `commands.py`, rate-limited and cooldown-limited, and nothing
adjacent — not the LAN, not another device, not a pivot.

That bound is the actual security property, and it is why the agent revalidates
everything the server already approved. The server is treated as a peer that
might be hostile, because one day it might be.

### What this does not protect against

Said plainly, because a threat model that only lists wins is marketing:

- **Anyone on your LAN can still reach AqualinkD directly.** That is unchanged
  and unchangeable — it is what AqualinkD is. Treat your home network as the
  trust boundary it already is.
- **Anyone your proxy admits gets full pool control *unless you set `[access]`*.**
  Roles are opt-in and off by default, so an install that has never been told
  otherwise behaves exactly as it always did. See *Who may do what*.
- **The agent's token is a bearer token.** Someone who reads
  `/etc/poolhound/agent.token` off the Pi can impersonate the agent to the
  server. It is mode 600 and read by a system user, but it is a shared secret.
- **Losing the server loses remote control, and nothing else.** The pool keeps
  running its own schedule — that lives in the panel, not here.


## Why it does not run on the Pi

Nothing here writes to the Raspberry Pi. That board has already destroyed two SD
cards through write wear, and a long-running data logger is exactly the drip of
small writes that killed them. The agent that runs there holds no state: it
reads the panel, pushes the reading out, and keeps its few bytes of
idempotency state in `/run`, which is tmpfs.

Home Assistant cannot do this job either: its recorder keeps **three days** by
design, for the same reason. This needs months.

It ran on a Mac until 2026-09-12 and now runs on **the server**, with the
readings on an Azure Files share and the passwords in Azure Key Vault — so the
server holds neither, and rebuilding it loses nothing. See
[deploy/](deploy/) and `deploy/bootstrap-server.sh`.

## What is collected

| Source | Cadence | Output | Runs where |
|---|---|---|---|
| AqualinkD — controller state | every 15 min | `samples.csv` | **the Pi** — `poolhound-agent.service`, pushed out to the server |
| WaterGuru — pod + mail-in lab | daily 14:00 | `readings.csv`, `lab.csv` | the server — `/etc/cron.d/poolhound` |
| Leslie's — bench photometer | daily 14:05 | `leslies.csv` | the server — `/etc/cron.d/poolhound` |
| You — chemical additions | when you dose | `chemicals.csv` | the Chemicals tab, or `bin/chem` |
| You — purchases and stocktakes | when you buy or count | `stock.csv` | the Chemicals tab, or `bin/chem bought` / `bin/chem stocktake` |
| Open-Meteo — rain, air temperature and evaporation for ended days | daily | `weather.csv` | the server — `/etc/cron.d/poolhound` |
| Water meters and the drain valve, *optional* — each meter's run counter, the valve open or shut, batteries | every 5 min, pushed only when something changed, and hourly regardless | `meters.csv` | **the Pi** — the agent's `meter_reader` thread, read off Home Assistant and pushed out |
| You — corrections to a bad reading, the day a mailed WaterGuru sample was taken, and the day you posted one | rarely | `corrections.csv` | the Collection tab |
| You — a filter or salt cell cleaned, the plumbing changed, the WaterGuru pod's batteries replaced, or water drained (with how many inches) | when you do one | `maintenance.csv` | Home, under Equipment health |
| *(watchdog)* | every 30 min | email | the server — `/etc/cron.d/poolhound` |

The controller sampler and the meter reader are the two that are not cron jobs and not on the server, and
that is the whole security model rather than an accident: AqualinkD has no
authentication, so the server has no route to it and never will. The Pi reads its own
panel and pushes the reading outward.

### Why 15 minutes, not daily

The two most important predictors are **runtimes**, not readings. Pump hours
drive chlorine production *and* pH rise — through the cell and through the spa
spillover, which runs whenever the pump does. Sheer-descent hours add aeration
on top. None of these can be reconstructed from one snapshot a day; they have to
be integrated from an interval.

It also sidesteps a trap, and reveals a second one that the sentence here used
to hide. Those sensors sit in the plumbing and need flow. With the pump off
AqualinkD reports `-999` for the water temperatures, and the sampler discards
the sentinel rather than storing it as data; a single daily reading would
usually catch exactly that.

**The salt cell is the exception, and it fails the other way.** `SWG/PPM` does
not answer `-999` without flow — it keeps answering the last figure the cell
measured, bit-identical, for as long as the pump stays off. Stored, that is
indistinguishable from a fresh reading: 131 of the first 189 salt readings ever
collected were the same latched number written down again, and `by_day()`
averages the column over every row in the day. A latched value is not a wrong
reading to be corrected later, it is not a reading at all, so
`commands.drop_stale_flow_readings()` refuses it at the collector — the same
judgement the `-999` sentinel already gets, applied where the sentinel is not.

### Why WaterGuru is once a day, at 14:00

The pod measures once daily and the upstream project asks for no more than one or
two calls a day. **14:00 is chosen to sit after the 12:45 local test**, so the
reading fetched already includes that result rather than yesterday's.

`RunAtLoad` is deliberately false — reloading the job should never spend a call.

## Three measurement streams, deliberately not merged

The WaterGuru **pod** sits in the skimmer and reads free chlorine and pH in the
water every day. Everything else is **laboratory** work on a discrete sample, and
there are two labs: WaterGuru analyse a sample posted to them, Leslie's run a
bench photometer on one carried into the store.

There is a fourth, and it is the one a person authors: a test you ran yourself —
a strip, a drop kit, a reading from the pool shop — typed in on Settings and
stored in `manual.csv`. It is kept apart from the other three for the same
reason they are kept apart from each other, and ranked against them by date the
same way. Three is the number of *collectors*; four is the number of sources.

Both labs are credible, so the rule for the current value is not "trust the
better instrument" — it is simply **most recent wins, per measure**. Calcium
moves slowly and cyanuric acid barely at all, but alkalinity can shift 20 ppm in
a week on one dose of acid, so a three-week-old number is a historical fact
rather than a current one.

They live in separate files and are charted together but never averaged, because
a mean is a number neither lab measured and it buries the only question worth
asking. Comparing the two most recent results:

| Measure | WaterGuru, 14 Aug | Leslie's, 21 Aug | Reading |
|---|---|---|---|
| Cyanuric acid | 38 | 38 | steady |
| Calcium | 246 | 243 | steady |
| Salt | 3426 | 3590 | steady |
| Copper | 0.2 | 0.1 | one significant digit; same conclusion |
| **Alkalinity** | **95** | **73** | **moved, or the labs differ** |
| **Phosphates** | **238** | **21** | **moved, or the labs differ** |

That alkalinity difference is not academic. The chemistry page had been
recommending *lower the alkalinity toward 80* on the strength of the older 95.
The newer result says 73 — already inside the range a salt pool wants — so the
advice was wrong, and the page now derives it from the current measurement
instead of stating it as prose.

**Whether the pool moved or the labs differ is not decidable from the numbers.**
Seven days apart, and one dose of muriatic acid takes this pool's alkalinity down
by roughly that much — which is precisely why every dose has to be logged. The
chemical log is the only thing that can settle it.

A difference counts as real only when it is **both** proportionally large **and**
big enough in absolute terms to change what you would do. Percentage alone
reports rounding as a change: copper 0.1 against 0.2 is 50% and the same
conclusion either way.

### Lab history, as small multiples

Both labs are plotted on one timeline per measure — alkalinity, calcium, cyanuric
acid, salt, phosphates, copper — each panel on its own scale with its target band
behind the data. Alkalinity near 80 and salt near 3,500 share no axis, and forcing
them together would either flatten four series into a line at the bottom or need
a second axis, which is never the answer. Source is distinguished by mark shape,
not hue.

### Reaching Leslie's data

There is no API. `WaterTest-Landing` answers 302 to `/login` without a session
and, once authenticated, returns an empty shell — the results arrive through a
three-call XHR chain their `waterTest.js` performs, which `leslies.py`
reproduces:

```
GET  WaterTest-Home           seeds the session with the current pool
GET  WaterTest-ProfileById    -> {poolProfile: {...}}
POST WaterTest-GetSanitizer   {poolProfile, count:1} -> {name, sanitizer}
POST WaterTest-GetWaterTest   {poolProfileName, poolSanitizer} -> {response}
```

Two preconditions are easy to lose and expensive to rediscover:

- **`WaterTest-Home` is not optional.** The XHR endpoints read the current pool
  profile out of the session and that page is what puts it there. Without it they
  answer **500** — not 401, not an empty result — which reads like a server fault
  rather than a missing precondition.
- **The POST bodies are jQuery `$.param()` output**, so a nested object
  serialises as `poolProfile[pool_address][city]=…`. A flat urlencode of the same
  dict also draws a 500.

The call returns the whole history, so one run backfills. Rows are keyed on test
date, so the daily job corrects rather than duplicates and is a no-op when
nothing is new. Every fetch writes the raw fragment to `data/raw/` before parsing:
when their markup changes, the failure should be a parser that finds nothing with
the offending page on disk, not a silent gap in the history.

### Above target is not one thing

Free chlorine sat at 4.6 ppm with cyanuric acid at 38, so the derived band
(5–10% of CYA, or 1.9–3.8) called it **high** — while WaterGuru's own range for
the same pool is 1.6–5.4 and it had stopped alerting entirely. Two defensible
opinions, but a page that says "high" when the vendor says nothing reads as
broken rather than as stricter.

The real problem was putting surplus chlorine in the same voice as calcium that
is eating the plaster. There are now four states, not three:

| State | Meaning |
|---|---|
| `low` | below what the pool needs |
| `ok` | inside the band |
| `over` | more than needed, nothing going wrong — **neutral styling, no warning colour** |
| `high` | act |

For free chlorine the line between `over` and `high` is twice the target ceiling.
The safety bound is much higher — around 40% of CYA — but calling 12 ppm
"surplus" stretches the word past usefulness.

Where the reading falls between the two opinions, the tile says so outright:
*"above the 3.8 this pool needs, still inside WaterGuru's 1.6–5.4"*.

### Targets follow the sanitiser, not a generic chart

A chlorine pool wants alkalinity 80–120. **A salt pool wants it lower**, around
60–90, because the cell is a permanent upward push on pH and alkalinity is the
reservoir that feeds the rebound. Judging a salt pool against the chlorine-pool
band calls a correctly-run pool "low" and invites someone to add bicarbonate,
which is the opposite of what it needs. Where the lab states its own range —
Leslie's returns `Salt 3000-4000` alongside the results — that range is used
rather than a remembered figure.


## The web front end

The server renders the pages (`bin/render`, after every collection and every
save) and serves them with the write API (`bin/serve`), behind Caddy.

One page, eleven tabs, regenerated at the end of every collection run so it can
never report something the CSVs do not say. The tab is in the URL hash, so a tab
is linkable, the back button works, and a reload after saving returns you to
where you were.

The nav is in two groups: the screens that operate the pool, then the ones that
explain it. Signed in, the page opens on **Home**; anonymously it opens on
**Poolhound info**, which is what the public address is for. The table is in
the signed-in nav's order (`render.TAB_ORDER`), under the names the nav shows.

| Tab | What it is | Public |
|---|---|:--:|
| **Home** | current readings, then **what to do next**, then trends (chlorine, pH, water temperature, rain, air temperature), lab history, calcium against rain, how much water the doses say is in the pool, what is running right now, power, and equipment health (where you mark the filter or the cell cleaned, or water drained) | no |
| **Control** | switch the circuits and set the heaters, through the agent; scenes, schedules, the panel's own programs, switch off later, and the pool drain — how long the rain needs, and the valve opened for that long (admin only) | no |
| **Settings** | pool volume, logins, notifications, chemical prices, and where the data comes from | no |
| **Chemicals** | log a dose, with the effect estimated as you type; what is on the shelf and how long it lasts; what has been added and what it cost, by month, for any period; and what upkeep takes, by week and by year, worked out from this pool's own record | no |
| **Ask AI** | a question answered against this pool's own record — tuned to its volume, targets and doses rather than pool chemistry in general | no |
| **Collection** | every attempt to fetch anything, whether it worked, and whether an alarm was delivered; the water meters, if any; where you record a test result by hand, correct a wrong one, and say when a mailed WaterGuru sample was posted | no |
| **Poolhound info** | the public landing page: the three-piece picture above, what this is and what it measures, with screenshots | yes |
| **Volume** | the pool volume calculator: any pool's volume from a photo or a stock design; pool and spa separately, with a total | yes |
| **Chemistry** | the causal reference — what raises and lowers each factor | yes |
| **Guide** | what each tab does, whether it is safe, the parts to buy, wiring the Jandy panel, the USB adapter and the AqualinkD settings | yes |
| **Safety & privacy** | the disclaimer; no support, except for a security report; and what the site keeps, what it sends and to whom | yes |

**Home is not public, and that is a change.** It used to be what an anonymous
visitor landed on, and nothing on it was secret — it is derived from the same
measurements the chemistry reference is. But it is a dashboard, and a dashboard
answers "how is it doing" to somebody who has not been told what "it" is. The
argument for publishing the chemistry page is that it is useful to *somebody
else's* pool, and that argument does not reach our chlorine. The masthead's
freshness line and overall verdict went with it.

### Two builds, not one page with things hidden

`bin/render` writes **two** files. `site/index.html` is the public build and
`site/admin.html` is the authenticated one. The private panels are not hidden in
the public build — they are **not in the file**, along with the script that
drives them, and the build then asserts that no house address, path, token file
or control endpoint survived into it.

This is deliberate. Client-side hiding is not a security boundary: "the tab is
not shown" is one view-source away from "here is the internal address of the pool
controller". Splitting at build time means a misconfigured proxy rule fails by
showing too little rather than too much.

### Reading is static; writing needs `bin/serve`

Everything except the two forms is generated files, and reading needs no
process. Logging a dose and changing the pool volume are writes, and the honest
options were a form that saves or no form at all — a Save button that quietly
discards input is worse than a documented command line.

So `bin/serve` runs a small server: a handful of POSTs, a health check, and
static files. No framework, no database, no dependency.

**Loopback is not, by itself, a defence.** It is tempting to reason that a socket
on `127.0.0.1` is unreachable and therefore safe. That is true of the network and
false of the browser: any page in any tab can issue requests to `127.0.0.1`, and
they leave from inside your machine. This was not theoretical here — a POST
carrying `Origin: https://evil.example.com` wrote a fabricated dose into the
record before it was fixed.

Three layered checks close it, because each covers what the others miss:

| Check | Stops |
|---|---|
| **Host** must be a loopback name | DNS rebinding — an attacker pointing their own domain at `127.0.0.1` to become a same-origin peer |
| **Origin**, when present, must be ours | ordinary cross-site requests from a page you have open |
| **Token** on every write | anything that sends no Origin at all; minted per process, handed out only by `/api/health`, which a cross-origin page cannot read because no CORS headers are sent |

`poolhound/headers.py` owns the rest, names included: `X-Content-Type-Options`,
`X-Frame-Options: DENY`, `Referrer-Policy`, a `Permissions-Policy` that names
and denies every powerful feature rather than trusting browser defaults, and
`Cross-Origin-Opener-Policy`/`-Resource-Policy`. The Caddy vhost sends the same
set — it used to send a *different* four, with HSTS that only it can send and no
policy at all, so a Caddy-generated error page had none — and a check holds the
two together in both directions.

The **`Content-Security-Policy` permits nothing external**, so a future edit
that reaches for a CDN fails visibly rather than quietly adding a third party to
a tool that reads this household's data. It also names each page's one inline
script by **SHA-256 digest**, so there is no `script-src 'unsafe-inline'`:

- the digest is taken from **the bytes being served**, keyed on mtime and size,
  not written at render time — a render can happen in a different process from
  the one serving, and this project has a paragraph about what baking a
  build-time answer into a served page costs;
- `script-src-attr 'none'` refuses an inline event handler outright. There is
  not one in either build, and now there cannot be;
- style is split three ways: the `<style>` elements by digest in
  `style-src-elem`, `'unsafe-inline'` confined to `style-src-attr` for the
  seventy `style="…"` attributes the charts carry, and plain `style-src` last as
  the fallback for a browser that implements neither granular directive;
- **`bin/drive` reads the browser's own console back** and fails on any policy
  violation. A wrong digest refuses the page's own script, which the browser
  reports in the console and nowhere else — and the page still answers 200.

CORS preflights are refused outright. Writes are rate-limited.

The bind address is still not configurable, because the only reason to change it
would be to expose a write API to the LAN.

When it is not running the forms do not break and do not silently discard input.
They detect the missing API on load, hide the Save button, and turn into the
equivalent command line — the same code path underneath:

```
bin/chem acid 32 floz --pct 31.45
```

Saving settings **edits** `config/config.toml` in place rather than regenerating
it. That file is mostly comments explaining why each value is what it is, there
is no TOML writer in the standard library, and generating one from a dict would
throw those comments away the first time anyone saved from the browser.

### Three opinions on the target

The Settings tab shows all of them side by side: ours, derived from the chemistry
and this pool's sanitiser; WaterGuru's, published in the dashboard payload; and
Leslie's stated salt range. Only ours drives the tiles and the actions — the
others are shown so that choice is visible rather than hidden.

They mostly agree. Where they do not is worth knowing: **WaterGuru aims cyanuric
acid at 65 against a measured 38**, which is a real recommendation to add
stabiliser, and it would raise the free-chlorine target with it since that target
is a fraction of CYA.

A difference is flagged only when it is big enough in absolute terms to change an
action. A proportional test alone gets this exactly backwards — it flags pH 7.5
against 7.6, a difference nobody could dose for, while missing the CYA gap.

### One catalogue, three consumers

The CLI, the reference page's dose table and the form's live preview all need to
know what a gallon of acid does to this pool. Written three times they drift, and
the one that drifts silently is the form — it would keep answering confidently
with last month's arithmetic. So `chemicals.py` holds the catalogue and the
maths, and the browser is sent the same coefficients as JSON rather than a second
implementation. A test asserts the JSON factors reproduce the Python exactly.

It also closes the unit trap: `32 oz` is a volume for muriatic acid and a weight
for cal-hypo. Every chemical declares a phase, so the form only offers units that
mean something and `bin/chem salt 1 gal` is refused rather than quietly computed.

### What to do next

The dashboard used to report and leave the reader to do the chemistry, which is
the work this project exists to remove. The Home tab now opens with a ranked list
of actions derived from the readings and this pool's volume — each carrying the
dose, not just the observation:

```
DO THIS   Raise calcium hardness      19.3 lb of 77% calcium chloride
DO THIS   Bring pH down               1.4 qt of 31.45% muriatic acid
WATCH     Free chlorine is above target
```

**Ordering is by consequence, not by how far a number sits outside its band.**
Aggressive water dissolves plaster continuously and permanently; a high pH is a
loss of sanitiser effectiveness that reverses the moment it is corrected. Sorting
by percentage-out-of-range would put them the wrong way round.

Collector silence is an action too. Stale data looks exactly like current data on
a dashboard — a reader scanning tiles sees values, not dates — so a source that
stopped reporting is surfaced deliberately rather than left to present as a calm,
healthy pool.

### The Home tab — the dashboard (authenticated)

Tiles for the current state, then two separate trend charts (free chlorine and
pH each get their own axis — a shared one would invent crossings that mean
nothing), then the lab history as small multiples, then the part that makes this
different from a chart of readings:

**The day strip.** One row per calendar day, midnight to midnight, with a lane
each for the pump, the spa and the sheer descent, and that day's chemistry
printed at the end of the row. Cause on the left, effect on the right. A pool
reading in isolation is a number without a cause; the strip puts the twelve
hours that produced it directly beside it, so the correlation is visible before
any regression runs.

Runtime is integrated from the interval each sample *represents*, capped at 20
minutes. If the agent stopped or the Pi was unreachable, the gap stays a gap
instead of being counted as hours of pump time — which is what kept the
71-hour ordering-cycle outage from reading as three days of continuous pumping.

**What moves this pool.** The regression the day strip was built for, run.
`fit.py` takes every stretch between two consecutive readings from one
instrument, integrates what the panel and the weather did across it — pump
hours, dial × pump hours, sheer, spa and heater hours, water temperature with
flow, the day's sun split by daylight, the stabiliser the labs had last
reported — and fits THEORY.md's two models: free chlorine as production minus
a loss proportional to FC, pH as a sum of per-hour pushes. Logged chlorine is
subtracted through `chemicals.effects()`; a stretch holding an acid dose is
left out, and the acid's own response is the dose table's pairing with the
measured drift taken out. Every coefficient comes back **measured** (its 95%
interval — the wider of OLS and a bootstrap over days — clear of zero on the
side physics expects), **combined** (it cannot be separated from a named
partner on this record, and the figure is the two together, at the ratio they
ran), or **not yet**, with what would settle it: "about 40 more days with the
sheer descent running", "a few weeks at a different dial setting". With the
dial left alone, the cell and the spillover are one figure, exactly as THEORY.md
says they must be. Ask AI is sent the same table as a fixed section.
`checks/fit.py` holds the fit to a simulated pool whose coefficients are
planted, and the demo pool's chemistry is now that simulation rather than a
pair of sine waves.

Each tile names the instrument behind it and how old the reading is: an accurate
number from three weeks ago is still three weeks old. The trend charts overlay
Leslie's readings on the pod's, distinguished by **mark shape** rather than hue —
a hollow diamond against a filled circle — because colour is already carrying
equipment identity elsewhere on the page and reusing the spa orange to mean
"Leslie's" would make one hue mean two things.

**Equipment health.** Three slow failures are written in columns the panel
already reports every fifteen minutes, and each is read as a drift in a figure
that should hold still: the pump's draw at its usual speed (a loading filter
makes it *fall* — at a fixed RPM the pump moves less water against more head,
and a radial impeller draws less power at less flow), the chlorine the cell
makes per full-output hour, and the heater's degrees per hour, kept apart for
the pool and the spa and grouped by outdoor temperature (the weather record's
daily mean where it has that day, the panel's air sensor otherwise, and each
row says which). Like is compared with
like — one speed, settled for ten minutes, with the spa, sheer descent and
solar valve all shut — and every figure says whether it is **measured**,
**bounded** or **not enough data yet**, on how many samples and over what
window. Low salt and cold water are named rather than blamed on the cell. The
cell's yield in each window is `fit.cell_rate()` — the same k_prod estimator
as **What moves this pool**, run on that window — so the two cannot disagree
about what the cell makes; a window the fit cannot measure is counted, not
filled in from a cruder model. A
filter or cell cleaning is marked on the section itself and goes into
`maintenance.csv`, which restarts that part's baseline; a filter past the
threshold puts "Clean the filter" into What to do next and sends one
info-level alert. The cheap half rides along: anything that stayed on far
longer than its own usual, and a pump schedule that moved without a poolhound
command. All of it is `equipment.py`; the physics and the thresholds, and
which of them are judgements, are in its docstring and in THEORY.md.

### The Chemistry tab — the causal reference

For each of the six factors: what it is, why it matters, **what raises it and
what lowers it**, each driver rated dominant / moderate / minor, with the dose
arithmetic done against this pool's own volume rather than copied from a generic
chart. Plus an interaction map of every driver against every factor, a dose
table, and the conflict this pool is actually in — chlorine effectiveness wants
pH low, the saturation index at this calcium level wants it high, and the
resolution is more calcium rather than a different pH.

And the **saturation index, computed** rather than quoted: at the water's
current temperature, at the spa's setpoint, and at the coldest the water has
been this month, with the oldest reading it rests on named and the labs' own
figures beside it (THEORY.md has the arithmetic). The tab is public; this
household's numbers are not — on the public build every figure on the tab is
computed for a handbook reference pool, labelled as nobody's, and the build
refuses to write a page carrying the private saturation card's marker. Home ranks an aggressive index beside low calcium, because both
are damage that does not reverse; a pH-down card says when its dose would tip
the water aggressive; and the spa scaling or winter water turning aggressive are
watch items. The assistant is sent the computed index as a fixed field.

Those figures are textbook starting estimates. Replacing them with this pool's
measured response is the entire point of the data collection.

### The Ask AI tab — a question answered from the record

*"I add a quarter gallon of muriatic acid every week — is that normal, or
should I raise my alkalinity?"* has an answer in the data: how much acid, how
often, what the alkalinity actually is, what this pool's pH does after a dose.
A general model knows pool chemistry in the abstract and nothing about *this*
pool. **The advantage over asking a chatbot the same question is that this one
is tuned to this pool's parameters** — its volume, its targets, what the water
actually reads today, and what has gone into it. Handed those, a language model
can explain them, which is the half it is good at.

**It is not asked to do arithmetic.** It receives figures this product has
already computed and is told, in the system prompt, not to recompute them. The
dose arithmetic lives in `chemicals.py` and nothing else reimplements it — and
a model that multiplies gallons by a coefficient is wrong at exactly the
confidence it is right at.

**What leaves the house is a fixed list**, not a serialisation:

```
POOL: 18400 gallons, salt cell, plaster.
CURRENT READINGS (value, source, when measured):
  pH: 7.51 (from WaterGuru pod, 10 hours ago, target 7.4-7.6)
  Alkalinity: 76 (from By hand, 2 days ago, target 60-90)
  ...
DOSES LOGGED (3 in total, most recent last):
  2026-09-15  acid  24 floz at 31.45%
  acid: 2 doses, about one every 20 days
```

`assistant.context()` names every field it sends. It does not iterate over
rows, because *"send a summary of the pool"* is the instruction that quietly
grows into the address. The tab prints the whole context above the form, so
what is sent is **on the screen rather than described** — and a check asserts
the site host, the Pi's address, its serial and every credential path are
absent from it, with a breaker that appends the site config the way the lazy
version of this would.

**Any OpenAI-compatible endpoint.** OpenAI, OpenRouter, Together, Azure
OpenAI — and Ollama or LM Studio on your own network, which is the
configuration where nothing leaves at all. One request shape, so the provider
is a `base_url` setting rather than a second client. `urllib`: an SDK for one
POST is not worth the image.

The key is a **vault service** like WaterGuru, Leslie's and SMTP — Key Vault on
the server, or its encrypted store, set through Settings, never echoed
back. It is deliberately *not* a settable config key, and a check asserts that:
a secret in the settings map is a secret in `config.toml`, which the rest of
this product treats as a file it may print.

Three guards, for three different reasons:

| guard | why |
|---|---|
| `/api/ask` needs **`operate`**, not `view` | it spends money at a provider and sends readings out of the house, so it sits with the routes that *act* |
| the tab is **private** | the answer is about this household's pool |
| **twenty questions an hour** | a budget, not a rate limit — a page that can spend without a ceiling will, the first time a stuck key holds a button down |

The provider's error **body** is never echoed back. It can contain the request
it is complaining about, which is this pool's context, and that would land in a
page and a log; the status code is what a reader can act on.

### Interface details that are load-bearing

- **Version and build** in the footer. A generated page outlives the code that
  made it, so "which build produced this?" is a real question when something on
  it looks wrong.
- **Inline definitions** on the terms that carry weight — cyanuric acid, free
  chlorine, alkalinity. They are opaque to anyone who has not read the chemistry
  tab, and sending a reader to another tab to learn what a tile measures is a
  failure of the tile.
- **A dose can be removed.** A log you can only append to carries its own typos
  forever, and a dose that never happened is worse for the fit than a missing one
  — the model would credit a real change to it.
- **Light/dark toggle.** The CSS supported an explicit choice in both directions
  all along; without a control, half of it was unreachable.
- **Print styles**, because the printed copy is what gets carried to the shed or
  the store — and every tab prints, not just the one on screen.
- **Keyboard navigation on the tabs.** `role="tab"` is a promise that arrow keys
  work; without it the markup claims an interaction the page does not implement,
  which is worse for a screen-reader user than plain buttons would have been.

### The build refuses to ship broken scripts

`bin/render` validates every embedded JSON block and, when `node` is available,
syntax-checks every inline script before writing the file.

This is not defensive decoration. An apostrophe in *"the water's resistance"*
ended a JavaScript string literal and took the entire script with it — tabs,
forms, theme, everything — while the page still rendered and still looked correct
in a screenshot. That failure is invisible unless the console is open, which is
exactly the kind of thing a build step should catch instead of a person. The
glossary is now emitted as JSON rather than a hand-written object literal, so the
bug cannot recur in that shape either.

The script check covers every `<script>` tag, whatever attributes it carries.
It used to match only the attribute-free spelling, so a syntax error inside a
`<script type="module">` or `<script defer>` escaped the one automated gate the
project has — silently, while the JSON half raised for exactly the same
omission. A `node --check` that *times out* is also no longer swallowed as
though node were simply absent: a checker that can pass while measuring nothing
is the failure it exists to find.

### The rest of the test surface

There is no test framework — no pytest, no fixtures directory, no runner but the
one in `selftest.py`. There are commands, and every case in them is something
that was actually wrong at some point:

```bash
bin/selftest     # the pure functions, where a bug is a wrong ANSWER,
                 # plus every checks/*.py beside it — discovered, not listed
bin/render       # unfilled tokens, broken JSON and broken JS all raise
bin/contrast     # WCAG on all four palettes, and the CVD separation check
bin/drive        # both builds in a real browser, at phone width
bin/brand --check  # the committed logo against the mark brand.py draws

osv-scanner scan source --lockfile=requirements.txt:deploy/requirements.txt
```

**They run in CI now, which is where they always should have been.** Every gate
here defends a property that decays by ordinary editing — the
publishable-repository check exists because "somebody pastes a real URL into a
comment while debugging" is a normal thing to do — and until
`.github/workflows/gates.yml` existed, nothing asked between one workstation and
a deploy. The workflow runs the **documented commands** rather than restating
what checking means, because a second copy of that is the defect `seams.py`
exists for. It runs both forms of `selftest`, including `python -m`, since that
form is the Dockerfile's build gate and once passed while printing nine FAIL
lines.

Running them the way CI would, against `git archive HEAD`, found three things
true of every fresh clone and of no developer's machine: every gate needs
`config/config.toml`, which is never committed, so CI seeds it from the example
the way a first run does; `bin/contrast` needs `bin/render` to have run first,
because it asserts the *rendered* page still carries the three non-colour
fallbacks the green series colour depends on; and `bin/selftest` **failed** on a
clean tree, because the deploy inventory compared the runbook's file table
against `ls` and `deploy/server.env` is gitignored on purpose. A gate that only
passes on the machine that already has the untracked files is a gate no CI can
run.

**The first run went red, and was right to.** Six cases assumed the host ran in
the pool's timezone. Two of this product's answers are local-time answers and
cannot be anything else — `best_lab()` weighs a WaterGuru UTC instant against a
bare Leslie's local date, where 02:00Z is the previous evening here, and a dose's
canonical timestamp is written in the host's own offset — so on a UTC runner
`best_lab` returned the stale 95 ppm alkalinity where a Pacific workstation
returned the current 73. The product was correct in both; the fixtures were
reading the host's zone as the pool's. `config.DEPLOY_TZ` is now the single
place the zone is named, the container is held to it by a check, and each case
that asserts about an offset states which one. The suite passes from UTC-12 to
UTC+14 — the only way to know it is testing the code rather than the machine.

`bin/drive` exits 0 with a line when it finds no browser, which on a runner
would look exactly like a pass — so the step greps for the skip and fails on it.
`pull_request`, never `pull_request_target`: the latter runs with the base
repository's token and secrets against a fork's code. Read-only token, and no
`${{ }}` anywhere in the file, since every documented Actions injection begins
with an event field interpolated into a shell.

**The dependencies are scanned, and the deploy refuses a dirty run.** Nothing
here had ever scanned them, and the first run answered 5 packages, 53
advisories, 2 Critical and 31 High — with both 9.1s **transitive** and therefore
pinned nowhere, which is exactly how they stayed invisible. The Dockerfile
re-resolves on every build: the property that makes "rebuild from scratch" easy
makes "what did we ship" impossible to answer. `cryptography` was the one that
mattered most and was the least visible, since it encrypts the credential vault
and was a transitive of a transitive. `Pillow` and `pillow-heif` decode bytes
posted by an anonymous caller at `/api/photo`, so they are the most exposed
packages in the image. Every one of them is pinned in
`deploy/requirements.txt` now, with the reason written beside it.

Three of those cases are about the suite rather than the product, and they are
the ones that make the rest mean anything: `seams.py` asserts no fact is held in
two places, `inventory.py` compares every "this is all of them" list against
what it lists, and `checks/structure.py` breaks each detector on purpose and
asserts it goes red. A green line is evidence only if the same code can be shown
to fail.

**"Did not run" is printed, never inferred.** The deploy image carries no README,
no `deploy/` and no rendered pages, so a number of cases cannot be answered
inside it. They say so by name in a roster at the end of the run rather than returning
quietly — a distinction this suite lost twice, most recently by running under
`python -m`, where `__main__` is a second module object whose failure list
nothing appended to.

`bin/selftest` covers `pending_devices`, `newest`, `best_lab`, the volume
reconciliation, `migrate_columns`, `access`, `energy`, and `check_page` itself.
Several of its cases check the *deployment* rather than the code: that every
`SETPOINTS` range contains the values `samples.csv` actually holds (a range
that refuses the panel's own reading is wrong by construction), that a column
some collector writes is a column something reads, and that every route in
`access.NEEDS` is also gated in the Caddy vhost.

It is a regression net, not coverage. The visual half still has to be driven in
a browser — the series palette fell back to black for several commits while
every screenshot looked plausible, and a hidden button reported a successful
click.

### Design constraints worth keeping

- Palette checked with a CVD validator: `#2a78d6` pump, `#eb6834` spa,
  `#1baf7a` sheer. The green fails contrast on the light surface on its own,
  which is legal only alongside a non-colour fallback — hence the permanent
  legend, the runtime figures printed as text, and the full table view.
- Never a dual-axis chart.
- Colour tokens are defined on bare `:root` and only *redefined* for dark, so
  the common un-stamped "system theme" state renders correctly.
- Everything inline. No CDN, no font fetch, no network call at all — the pages
  work from a thumb drive.


## Four ways to get the volume, and one of them is a measurement

| Route | What you supply | Uncertainty |
|---|---|---|
| **Stock design** | shape from a list, length × width, two depths | ±11% |
| **Trace a photo** | outline, one measured distance, two depths | ±11% |
| **Trace a photo, camera scale** | outline, camera height, two depths | ±15% |
| **What the doses did** | nothing new: the doses you already log, and the lab results either side of them | graded from the record, never a fixed figure — [below](#measured-by-the-doses) |

The first three end up as a polygon and go through identical code from there — the same
long-axis detection, the same slicing, the same area-weighted depth, the same spa
handling. There is no per-shape volume formula anywhere in the project. The
fourth is different in kind: it does not model the shape at all, it measures
the water, and it is shown **beside** the geometric figure rather than averaged
into it. Two figures that agree are the confidence; two that do not are the
finding.

### Stock designs

`Settings → Pick a standard design`. Ten outlines — rectangle, Roman end, oval,
round, kidney, figure of eight, true L, lazy L, Grecian, lagoon — each stored as
a **polygon in a unit box**, not a formula. Scaling one by your two dimensions
produces the same kind of outline the tracing tool produces.

The percentage under each thumbnail is how much of its bounding box the shape
fills. That is the honest version of the trade's free-form factor, measured from
the outline instead of remembered as 0.85:

```
Rectangle 100%   Grecian 95%   Roman end 89%   Kidney 85%
Figure-8   83%   Oval    78%   L-shapes   78%   Lagoon 70%
```

### Scale, and what a photograph can actually tell you

Focal length **alone** gives no scale: a small pool close up and a large one far
away make identical pixels. But the water is a **plane**, and that changes the
problem. Given where the camera was relative to that plane, every pixel has
exactly one possible ground position — cast the ray, intersect the plane, done.

So there are two ways to scale a traced photo:

**A measured distance.** Click the two ends of anything you have put a tape on,
type the number. Most accurate, and the default.

**The camera itself.** An iPhone writes `FocalLengthIn35mmFormat`, and Apple's
MakerNote carries `AccelerationVector` — the gravity direction in device
coordinates. With the rear camera looking along the device's −Z, a level phone
reads `(0,−1,0)` and one aimed at the ground reads `(0,0,−1)`, so the downward
tilt is `asin(−gz)`. Verified against a real iPhone 15 Pro Max file, which read
`−1.0155` on z for a shot taken looking down.

That leaves **camera height above the water** as the only thing to type, and you
know roughly how high you were holding it. Height enters lengths linearly and
area squared, which is why this route carries ±15% against the tape's ±11% — a
5% height error is a 10% volume error.

It is expressed as a four-point rectification internally, so it joins the
transform path that already existed rather than becoming a second way to scale.
An angled photo can also be rectified by hand: **Rectify**, four corners of
anything known to be a rectangle on the water surface.

### Every route is checked on the answer, not the inputs

A wrong scale looks reasonable at every individual input and absurd only at the
end. A 3° camera tilt with plausible height and focal length returned **42,755
sq ft and 1.6 million gallons**, having passed every input check. A mistyped tape
distance does the same thing.

So the bound is on the result: an Olympic pool is 1,320 sq ft, and anything over
5,000 sq ft or 250 ft across is refused with the reason. Oblique views below 25°
also carry an extra uncertainty term, because the far end is only a few pixels
deep and one pixel of tracing error is worth feet on the ground.

### Why tracing beats length × width

Length × width × average depth is exact for a rectangle and wrong for everything
else. On a curved outline it overstated the area by **35%** in testing, and the
trade's habit of multiplying by 0.85 still left **+14%**. The shoelace formula on
a traced outline has no such error for any shape, butterfly included.

### The shape picks the weighting; the depth is a simple ramp

The floor is assumed to fall steadily from one end to the other. That is all the
depth model needs, because the *shape* supplies the rest: the outline is sliced
across its long axis and every slice contributes its own real surface area at its
own depth. A wide shallow end pulls the average down by itself.

The difference is not cosmetic. Two mirror-image butterflies — same area, same
ramp — came out **1,808 gallons apart**, because the big lobe sat at a different
end. A flat midpoint average calls both 5.00 ft.

The outline is measured, classified and the classification is shown, never
applied silently:

| Shape | Detected by | Depth handling |
|---|---|---|
| simple | near-convex, solidity > 0.92 | ramp along the long axis |
| free-form | indented, solidity < 0.92 | ramp, with area measured per slice |
| two-lobed | a neck under 72% of the narrower lobe | ramp, or two basins if you ask |
| compact | elongation < 1.6, round | one depth |

### What it costs to put the water back

A volume is the answer the tab exists for; what a refill costs is the thing
people actually want to do with it. It sits at the bottom of the totals card,
after the figure rather than beside it, and it is the one number on the page
nobody can look up for themselves.

**The rate has a unit next to it, and that is the whole design.** Nobody has a
price per gallon in front of them: a US water bill quotes per **CCF** — a
hundred cubic feet — or per 1,000 gallons. A field labelled "rate per gallon"
invites somebody to type the 4.50 off their bill and be told a 20,000 gallon
refill costs $90,000, with nothing on screen looking wrong. So the unit is a
select beside the field. $5.00/1,000 gal and $0.005/gal were driven in a browser
to confirm they produce the same $100 on the same pool.

A **dash, not $0.00**, until there is both a volume and a rate: a confident zero
over an empty field is a figure somebody could believe. A rate of zero is a real
answer though — a well, or water included in a fee — so that is distinguished
from a missing one. Cents below $100 and whole dollars above, because at $4.20
the pennies are the whole figure and at $1,247 they are noise. The rate is
remembered per browser so somebody comparing two pool designs does not retype
it.

The arithmetic is `pool_shape.refill_cost`, not a line in the page script, and
`GALLONS_PER_CCF` is derived from `GALLONS_PER_CUBIC_FOOT` rather than written
as 748.052. The units travel to the browser as a JSON block the way the outlines
and the chemical catalogue already do: a CCF written as `748` in a template
string is the second copy of a conversion that has an owner, in the one place no
test reaches.

### Pool and spa are measured and stored separately

Both volumes are kept apart, and whether the total includes the spa is a
**plumbing question rather than a geometric one**: a spillover spa shares one body
of water with the pool so every dose is diluted by both, while one isolated behind
a valve is a second pool that happens to be nearby. `spa_shares_water` decides
which total the dosing uses, and because the two figures are stored separately
that decision can be changed later without re-tracing anything.

### The spa is measured separately

A spa is not a small pool: flat floor, one depth, and a bench round the wall.
That bench is most of the difference — on a 7 ft spa a 16 inch bench removes a
third of the volume, and treating it as a plain box overstates by **79%**. The
bench is entered as a *width*, which is visible, and its area comes from the
traced perimeter. Where the spa spills over, the two share one body of water, so
the total is what the chemistry uses and the split is shown.

### HEIC, which is what an iPhone actually writes

Chrome and Firefox cannot decode HEIC at all — the file simply never appears —
and the EXIF parser only understood JPEG. So the upload goes to the server,
which converts it with Pillow and pillow-heif and reads the EXIF from the
original, `AccelerationVector` included, so tilt still comes for free. The
conversion runs in a child process with a memory ceiling per format, so one
upload cannot take the server down.

Everything is re-encoded to JPEG at 1600px on the way back. Tracing precision is
limited by how steadily somebody clicks, not by sensor pixels, and it keeps the
round trip small — a screenshot that came back as a 3.5 MB PNG is 371 KB as a
JPEG. Because focal length in pixels derives from image width, resizing stays
self-consistent with the camera geometry.

Without the server the browser is tried directly, and if it cannot decode the
file it says so rather than failing silently.

### The spa is traced like the pool

Click around its waterline, the same as the pool — eight to twelve points is
plenty. An earlier version took two clicks, centre and edge, on the assumption
that every spa is round. Plenty are not: octagonal, square, or a spillover lobe
shaped to match the pool. Forcing those into a circle threw away real area.

It is still traced by hand rather than detected. On a real satellite image of a
pool with a spa beside it the spa never became a detection candidate at all while
shrubs did, and relaxing the threshold got a shrub selected as the spa. At that
scale a pale low-saturation circle is not reliably separable from wet deck by
colour, so it is asked for rather than guessed at.

### What your doses actually did

On the signed-in build, the Chemistry tab pairs every logged addition with
the reading that followed it (the public build says the record is private): predicted change, measured change, and the ratio between them. Until a dose is
checked against the water, every figure on that page is a textbook number applied
to an estimated volume — plausible, unverified, and wrong in whichever direction
this pool happens to differ.

The first one came in on 12 September: 0.25 gal of 31.45% muriatic predicted
−0.26 pH and measured −0.30 to −0.40, so **1.4× to 1.9× stronger than estimated**.
One dose read 2.6 hours later is not a fit, and the page says so — but it is the
first evidence the estimates have ever been checked against.

### Calculate, then adopt

Two buttons, deliberately. **Calculate the volume** works out the answer and shows
the reasoning without changing anything; **Use it as the pool volume** commits it.

They used to be one action, which meant the only way to see how a number was
arrived at was to already be using it. That is backwards for a figure every dose
calculation multiplies through — you want to read the breakdown, disagree with a
depth, and try again before anything changes.

Adopting re-locks the moment any input moves, so the number that gets saved is
always the one that was on screen when it was inspected.

### Finding the water automatically

Pool water is the one large region that is decisively blue — decking is grey,
lawn is green, shadow is dark but not blue. That is enough to segment on with no
model and nothing downloaded: threshold, group touching pixels, walk each
boundary, simplify. The spa falls out of the same pass, told apart by being small
and round rather than by colour.

**Measured against sixteen photographs pulled off Wikimedia and hand-labelled:**

| | Result |
|---|---|
| Pools found, of pools present | **7 of 7** — none missed |
| Area accuracy on a controlled scene | **367 sq ft against a true 366** |
| Images with no pool that still got an outline | **5 of 9** |

Tested again on a real satellite image of an actual backyard — the one this
project exists for — it finds the pool at high confidence with a 25-point
outline. Getting there took three fixes, each of which also improved the corpus:

- **A sunlit spa was being killed by the sky filter.** Bright turquoise reads as
  high value and modest saturation, exactly like haze. What separates them is
  green: pool water measured `rgb(185,228,232)`, a +43 green lead over red, while
  pale sky keeps red and green close.
- **Rooftop solar passed every water test** — `rgb(84,107,146)` is blue-dominant
  and well saturated. It is far darker than sunlit water, so a brightness floor
  separates them without touching a pool in shade.
- **The morphology was a net dilation**, which bridged scattered bluish shadow
  under a row of trees into one region large enough to outscore the pool itself.
  Removing specks must not also glue them together.

Those two facts are not equally important. The tool is pointed at a photo of a
pool by the person who owns it, so recall is what matters, and a false alarm on a
hillside is a picture nobody will feed it. But it does mean the result cannot be
read as *"yes, that is a pool"* — it finds blue regions and does not know what a
pool is. The outline is therefore always shown, always editable, and the page
says so.

Sky was the single biggest failure and is specifically defended against: pale
high-brightness blue is refused outright, regions running off the top of the
frame are heavily penalised, and a ripple-texture test separates water from
smooth surfaces. Before those, one test image had the sky above a fence traced as
the pool while the actual pool sat unmarked below it.

### What the page shows you afterwards

Everything the analysis worked out, not a number:

- the shape classification and **why** it was reached
- which depth model was used, and whether you overrode it
- the pool/spa split, the bench area, and what the spa would read as a plain box
- what length × width × 0.85 would have said, and by how much it differs
- where the ±11% comes from, term by term, largest first

There is a **model selector** (let the outline decide / one slope / two basins /
single depth) whose inputs swap to match, and a **reload** that brings a saved
outline back for adjustment. The photograph is not stored — it would be megabytes
of JSON — so a reload draws the outline on a plain ground, which is enough to
change depths and watch the volume move.

Saving does **not** reload the page. A reload would discard the photo and the
outline, so adjusting one depth would mean starting over.

### It is only a prior

A dose of known strength moves a reading by an amount inversely proportional
to the water it went into, so every logged dose is a measurement of the
volume — and that is now fitted, below. The traced figure stays what every dose
calculation divides by until you choose otherwise; the dose fit is the check
on it. Stated uncertainty is
**±10–12%**, from scale (entering area squared), tracing, perspective, the
modelled floor, and the step approximations, combined in quadrature.

### Measured by the doses

On the signed-in build, Home carries **How much water the doses say is in the
pool** (`poolhound/volume_fit.py`). Ten pounds of bicarbonate predicts so many
ppm of alkalinity in the configured volume; if the labs see less, the pool
holds more water than that. One dose is a noisy answer. Every dose read
together, with what the pool would have done anyway taken out, is a
measurement.

For each pair of consecutive results **from the same instrument**, of a
measure a dose moves — alkalinity, calcium, stabiliser, salt — the change is
fitted as

```
change  =  k · predicted  +  a · days  +  b · inches of rain
```

where `predicted` is what `chemicals.effects()` says the doses in between did
at the configured volume (the dose arithmetic is still that module's alone),
and the pool holds `configured ÷ k` gallons. **One `k` across every measure**,
because they all dilute in the same water; each measure keeps its own drift and
rain terms, fitted mostly from the undosed intervals, which is what lets a quiet
fortnight sharpen a dosed one. Weighted by each instrument's noise — a prior at
first, then the instrument's own scatter once it has enough intervals to say.

What it leaves out, and says so on the page: **pH**, because the step from
alkalinity to pH is a rule of thumb and a pH response would measure the rule;
**free chlorine**, which is consumed while it is measured and is shown instead
as a ceiling (if every bit had survived, the pool could hold at most this much);
**steps from one lab to the other**, which measure the labs; readings taken
while a dose is still mixing; and a logged drain, unless the pool's depth turns
its inches into a share, in which case its dilution is subtracted as known. The
answer is **graded, never stated bare**, with calcium's rule: each dosed interval
is left out in turn, and if one alone moves the answer past
`volume_fit.PIVOT_SHARE` the page says the finding is that interval's.

It changes nothing by itself. The figure every dose divides by is still the one
on Settings or the Volume tab; this is the evidence for or against it.


## Controlling the pool from outside the house

AqualinkD has **no authentication of its own**. Anything that can reach it on
the network can start the spa heater. That single fact decides the whole shape
of this: the controller is never exposed, never proxied, and never reachable
from the internet, not even behind a password — because a password in front of
it protects the page, not the panel.

Instead the Pi runs an agent (`bin/agent`) that holds one long-lived connection
**out** to the site and waits. Nothing outside can open a connection toward the
pool; the pool opens one toward the site. A tunnel was the obvious alternative
and was rejected for exactly this reason — it would make the unauthenticated
controller routable, and then the only thing between the internet and the heater
would be the tunnel's own access control.

### Why a stream rather than polling

The agent needs commands to arrive in seconds, not minutes. Polling at that
latency is expensive on a link that is idle almost all the time: a 15-second
poll is roughly **140 MB a month** to learn, nearly every time, that there is
nothing to do. One held-open SSE connection with a heartbeat is about **7 MB**
and delivers faster. The heartbeat is not decoration — it keeps the NAT mapping
alive and gives both ends something to time out against, so a link that has
silently died is noticed in seconds rather than whenever the next command
happens to be sent, which could be days.

### Three checks, and only one of them matters

A command is validated against the same shared catalogue (`commands.py`) three
times:

| Layer | Refuses |
|---|---|
| The page | draws only buttons built from the catalogue, so an unsupported control cannot be pressed |
| The server | shape, device, range, age, and a ceiling of 12 commands a minute |
| The agent | all of the above again, plus per-device cooldowns and replay of a command it already ran |

The first two are for the operator: they give an answer while the person is
still looking at the button, instead of a round trip and a silence. **Only the
agent's check protects the panel**, because it is the only one an attacker
cannot skip by talking to something else. The server's rate limit is not
redundant with the agent's — it protects the *link*, so a stuck button or a
hijacked session cannot fan unbounded traffic at the house for the agent to
drop.

The catalogue is a strict allowlist, and what it leaves out is as deliberate as
what it contains. `Extra_Aux` — the solar valve — is absent: it is actuated by
the panel's own logic and has no business being switched remotely.

`all_off` turns the circuits off and the **filter pump last**, so nothing is
left running without circulation.

### The panel's own programs

The Jandy panel keeps its own on/off programs, and they are the schedules that
still run when the Pi, AqualinkD or this server are down. Stock AqualinkD
cannot read them; `deploy/aqualinkd` patches it to, through the handheld's
PDA menus, and `docs/JANDY-PROGRAMS.md` has every screen line by line.

**Reading** them: the agent asks AqualinkD to walk the menus once a day (a walk
holds the panel's menus for about a minute) and reports what it read, with
AqualinkD's own cron schedules, every 30 minutes. The Control tab shows both
under *Programmed on the panel, and in AqualinkD*: a card per programmed
device, its window drawn on a 24-hour bar with the time now marked, and
"on now, off at 4:00 PM, in 2 h" written beside it so the bar is never the only
way to read it. Devices with no program are one line.

**Changing** one: *Change times* on the card opens the editor in place. The
bar previews the new window as it is typed, the duration is worked out, and
Save stays off until something has changed. Progress (sent, updating the
panel, saved or not) is shown on the card, and a refusal stays in the
editor with its reason. Underneath it is a `program` command, through
`/api/control` like any button — `operate`, validated, rate-limited, audited
and checked by the Pi's Guard. The server first refuses anything AqualinkD
would refuse a minute later, against the Pi's last report: a device with no
program (adding one is unmapped), with several (moving between them is
unseen), or a change while another runs. The agent hands it to AqualinkD as an
HTTP PUT and acknowledges **accepted**, not done, so the command stream is not
held for the minute the panel's editor takes. AqualinkD steps each time with
Up and Down, reading back the line the panel redraws after every press, saves,
and reads the device's screen back; a thread on the agent follows it to the end
and pushes a fresh report at once. The row on the page changes only when the
panel's own answer does.

Only the ON and OFF times of a device that holds one program can be changed.
Adding or deleting a program, and its days, are changed at the panel.

**AqualinkD's own schedules are added, changed, paused and deleted from the
same section.** Each is a row (*Pool light on at 7:00 PM, every day*) with
Edit, Pause and Delete; *Add an AqualinkD schedule* opens the editor: a switch,
on or off, a time, and every day, weekdays, weekends or chosen days. The
editor says in words what it will do, and warns, before saving and again in
the confirmation, when the panel already programs that equipment.

AqualinkD keeps them as lines in `/etc/cron.d/aqualinkd` and can only replace
the whole file, so every change sends the complete new list as one `cron`
command, with `expect`, the fingerprint of the list the page showed. Because
those lines run as root, and AqualinkD copies each field into a fixed 20-byte
buffer unchecked:

- **Nothing typed is passed through.** `commands.cron_entry()` rebuilds each
  entry: hour and minute as integers, days as `*`, `1-5`, `0,6` or a list of
  0–6, the url built from a device in `CRON_DEVICES`, the value 0 or 1. The
  agent builds what it sends from that, never from the command's strings.
- **A heater may be switched off, never on.** A cron line fires with nobody
  watching: no authority check, no confirmation, no switch-off afterwards.
  Lighting a heater belongs to poolhound's own schedule, which has all three.
  **Residual risk:** a cron line may still switch the spa or the filter pump
  ON, and an enabled heater fires when water flows past it — so cron can light
  a heater that was left enabled, and toggling either from cron cycles the
  burner faster than its 300 s cooldown. poolhound's own presses of the pump
  and spa take the heater's cooldown while the panel reports a heater enabled
  (`commands.HEATER_FLOW`), and the household max-on covers both heaters; a
  cron line gets neither, because the agent never sees it fire.
- **A save never wipes somebody else's edit.** The server refuses one whose
  `expect` is not the Pi's last report; the agent re-reads AqualinkD and
  refuses unless the list there is still that one, then pushes a fresh report
  so the page shows the Pi's list within seconds.
- **Nothing the page cannot show is deleted with a save.** A list with an
  entry this code does not recognise, or one it would not write (a heater
  lit, a cron expression), is shown but not editable here; change it in
  AqualinkD's own page.
- **Saved means read back.** The agent reads the list again after AqualinkD
  answers and reports ok only if the Pi now holds exactly what was sent.

The audit keeps the count (`cron=2`); the list itself arrives with the
report. Each save is one small write to the Pi's card, of AqualinkD's own file.

**The page says they are different, and recommends the panel's.** The two
kinds do not know about each other, so equipment scheduled in both is switched
on two timetables, and one undoes the other. The Control tab explains the
difference, recommends keeping the regular hours in the panel, and shows a
warning naming any equipment scheduled in both places. The agent sends
AqualinkD's own device names (`Extra_Aux` is `SOLAR HEAT`) so that the match is
made on the panel's spelling; `programs.overlaps()` is the one place it is
decided.

### Scenes: several controls in one tap

<a href="docs/screenshots/scenes-light.png"><img src="docs/screenshots/cards/scenes-light.webp" width="640" alt="Two scene cards on the Control tab: Pool and lights, evening, on by the panel's last reading with a Stop button, and Filter, sheer descent and lights, off, with a Run button"></a>

"Filter, sheer descent and pool light." "Spa session: pump, spa, heater to
102, and off again in two hours." A scene is a named list of ordinary
commands -- a switch on or off, a heater on or off, a heater's temperature --
and running one is `/api/control` with `action: "scene"`. `server.command()`
expands it and issues each step through itself, so every step is validated,
rate-limited, audited as whoever ran it and checked by the Pi's Guard.
poolhound local has the same scenes and can make, change, delete, run and
stop them; the Pi keeps a copy and runs one itself when it is run there or
scheduled (*poolhound local and poolhound, kept in step*, below). `scenes.py` decides the order, whatever order it was
saved in: heaters off, other things off, the pump off last; then the pump on
first, other things on, temperatures, heaters on last. A scene **stops at the
first step refused**, so a heater is never started after its pump was
refused. "Then switch off after" arranges an automatic off for everything the
scene turned on **except the filter pump**, whose hours belong to the panel's
program. **Stop** (`action: "scene_stop"`, and `scene/stop` on poolhound
local) undoes it now: the ordinary off for everything it switched on, heaters
first and the pump last, the pump included. It carries on past a refused off
but never switches the pump off while a heater it asked to stop is still on
(`scenes.run_stop()`, the one statement of that rule for both machines).
**Run and Stop are one button that follows the panel**: `scenes.running()`
reads the newest sample and calls a scene running when everything it switches
on reports on, so a scene pressed at the wall, or half undone by its own
off-after, shows as what it is. With no fresh reading, or circuits that report
no state, the card offers both rather than guess. `/api/scenes` and the Pi's
`/local` view carry it as `running`, and the page re-reads every 30 s and a
few seconds after a press. A scene can be scheduled like any command, and is
then fired by the Pi with the same ON grace as any schedule. So can its Stop —
"spa at seven, stopped at nine" is two schedules — and a scheduled Stop is an
OFF in every way the scheduler distinguishes the two: found late it is still
run, and one that does not take leaves each heater and circuit retried as an
automatic off until the panel agrees, never the pump on its own.

### poolhound local and poolhound, kept in step

poolhound local, the page on the Pi, has the same scenes and schedules as the
app, so a household without the server loses nothing. The Pi keeps them in
`/var/lib/poolhound` and runs every schedule and every automatic off; the
server keeps a copy, edits it, shows what the Pi did and mails what needs
telling. A change made on either page reaches the other at the next sync,
**only when something changed**, and **the later change wins**, per scene and
per schedule; a deletion travels like an edit. The design and its decisions are
in [`docs/LOCAL-AND-SYNC.md`](docs/LOCAL-AND-SYNC.md).

What the Pi cannot do alone, the server does: it withdraws a schedule whose
author has lost `operate` (a schedule made at poolhound local is the house
network's, and stays), and it sends the alerts. poolhound local never shows who
made something; an address is shown as "poolhound app".

### Schedules, and switching off what was left on

"Spa ready at seven" is a **deferred command**, and it is built as exactly
that. `schedule.py` keeps the schedules in `schedules.json`, and **the Pi runs
them**: its agent looks at the clock every twenty seconds and, at the due time,
issues the command through its own path — validated, through the Guard, the
panel woken first and the result judged by what the panel reports — with `by`
set to `schedule` or `auto-off`. The server keeps a copy, kept in step, and
fires nothing once the Pi has synced (*poolhound local and poolhound, kept in
step*, above).

The two directions are not treated alike. An **ON** runs only within fifteen
minutes of its time; later than that — the server was down all evening — it is
recorded as missed and never run, because a heater lit hours late is lit for
nobody. An **OFF** that cannot be delivered (no agent, a cooldown, a panel that
never reports it off) is retried until the panel agrees, and the first failure
raises a **serious** alert. Times are wall-clock times in `config.DEPLOY_TZ`:
a time that does not exist on the spring-forward night runs once, an hour
later on the clock; a time that happens twice in the autumn runs once, at the
first.

<a href="docs/screenshots/switch-off-later-light.png"><img src="docs/screenshots/cards/switch-off-later-light.webp" width="640" alt="The Switch off later card: one-tap buttons for filter pump off in 2 hours, pool heater off in 1 hour, spa heater off in 1 hour and everything off in 2 hours, and menus to pick any off at any delay"></a>

**Switch off later** is the quick way to write a one-off OFF: one tap for
the filter pump in two hours, either heater in one or everything in two, or
any off with a delay from 15 minutes to 8 hours. The delay travels as
`in_min` and is counted on the server's clock, never from a time a browser in
another zone worked out. **Everything off** (`all_off`, the Control tab's own
button) can be scheduled like any command — every night at eleven, say. Late,
it is still sent, because an off is never dropped; refused, it is retried
until delivered once and then let go, since there is no one device to read
back and resending it every few minutes would switch off whatever somebody had
since turned on.

Turning the spa or a heater on can carry **"then off after N hours"**
(`[schedule.auto_off]`). "Off" is an ordinary command the agent already
accepts — `commands.off_command()` — and for a heater it is the heater's own
switch, `heat` 0 (the panel's POOL HEATER / SPA HEATER), with the temperature
left where it was. Until 2026-10-10 a heater had no switch here, so "off" was
the spa switched off or the pool heater asked for its minimum; the first rested
on "the spa heater follows spa mode", which no sample ever showed.

**Heater temperatures did not reach the panel before 2026-10-10.** The agent
sent them to AqualinkD's on/off route, which answers anything but 0 or 1 with
`400 Invalid value`. They now go to its `/setpoint/set` route
(`agent.SETPOINT_ROUTE`), and the Control tab's heater cards have On/Off
beside the temperature. And there is a **household limit**
that does not depend on anybody choosing it: `[schedule.max_on]`, the spa
heater at three hours, the pool heater at twelve and spa mode at five by default, read from what
the panel *reports* — so it
covers a press at the wall panel or through AqualinkD that this server never
saw. It acts once per run, and it is not cancellable from the page.

Nothing inside a process can report the process's absence, so the thread's
liveness is said three ways: `/api/health` carries it from the process that
owns it, the Control tab draws that live, and the tick stamps `alive_at`
into the file, which `bin/watch` — a different process, on cron — alerts on
when it goes stale.

### What is not lost when this breaks

The panel's own schedule lives in the panel, not here. If the agent is down, the site is
down, or the internet is out, the pool keeps running its own schedule and the
page says so plainly. What is unavailable is the remote control, not the pool.


## Water in, water out

Rain is the one water event the product used to see, and only in inches on
the ground. A drain was logged by hand in inches; a top-up was not recorded
at all. Two RESTMO meters now count the water — one on the fill line, one on
the drain line — and a smart valve shuts the drain. All three are battery
devices on Bluetooth, behind a Tuya gateway, read by Home Assistant on the
Pi, and **the Pi reads Home Assistant**, the same way it reads the panel: the
server never reaches into the house, and holds no cloud credential for a
figure the Pi can already see. [docs/WATER-METERS.md](docs/WATER-METERS.md)
owns the design, the measurements it rests on, and the phases still to come.

| Part | What this install uses | Links |
|---|---|---|
| Fill meter and drain meter | RESTMO's battery Bluetooth meter, one on each line. RESTMO has no site of its own | [listing](https://www.amazon.com/dp/B0DS28CJGR) · [manual](https://manuals.plus/restmo/o-wm-2-bt-smart-water-flow-meter-manual) |
| Drain valve | A Diivoo battery valve controller, which shuts itself on its own timer | — |
| Gateway | Tuya's Bluetooth-to-Wi-Fi gateway, on the same Smart Life account | — |
| Home Assistant, on the Pi | Reads the gateway's devices through `xtend_tuya`; the official Tuya integration lists these meters with no readings at all. `tuya-local` is the route to try with no cloud in it | [Home Assistant](https://www.home-assistant.io/) · [xtend_tuya](https://github.com/azerty9971/xtend_tuya) · [tuya-local](https://github.com/make-all/tuya-local) |

Where each one sits, and the two flows nothing here meters:

```mermaid
flowchart LR
    MAINS["Mains water"] --> AUTO["Autofill valve<br/><i>opens when the level drops</i>"]
    AUTO --> FM["<b>RESTMO meter</b><br/>fill line"]
    FM --> POOL[("<b>The pool</b><br/>and the spa")]
    RAIN["Rain<br/><i>Open-Meteo, inches a day</i>"] -.-> POOL
    POOL -.-> EVAP["Evaporation, splash<br/><i>never measured, only inferred</i>"]
    POOL --> PUMP["Filter pump<br/><i>the drain is teed off it</i>"]
    PUMP --> VALVE["<b>Drain valve</b><br/><i>shuts on its own timer</i>"]
    VALVE --> DM["<b>RESTMO meter</b><br/>drain line"]
    DM --> WASTE["Waste"]

    classDef metered fill:#eef4fb,stroke:#2a78d6,color:#16202b
    classDef unmetered fill:#fdf3e7,stroke:#c98a2e,color:#16202b,stroke-dasharray:4 3
    class FM,VALVE,DM metered
    class RAIN,EVAP unmetered
```

And the route every reading takes, which is the agent's route and no other:

```mermaid
flowchart LR
    subgraph house["The house"]
        direction LR
        DEV["Fill meter · drain meter ·<br/>drain valve<br/><i>battery, Bluetooth</i>"]
        GW["Bluetooth gateway<br/><i>house Wi-Fi</i>"]
        HA["Home Assistant<br/><i>on the Pi, xtend_tuya,<br/>a non-admin token</i>"]
        AG["poolhound agent<br/><i>meter_reader, every 5 min;<br/>havalve, opens the drain</i>"]
        DEV -.->|"Bluetooth"| GW
        HA -->|"GET, loopback"| AG
        AG -.->|"open for N min,<br/>admin only"| HA
    end
    CLOUD["Tuya's cloud<br/><i>the Smart Life account</i>"]
    GW --> CLOUD --> HA
    AG ==>|"POST /api/agent/meter<br/>agent token, outward"| SRV["poolhound server<br/><i>meters.csv: raw counter,<br/>unit, battery</i>"]
```

**What the counters are for.** A stored row is a meter's run counter or the
valve's state, and every gallon is derived from those by `water.py`, so a
rule changed tomorrow re-applies to the whole history. Solid boxes are built;
dashed are [Phases 2 to 4](docs/WATER-METERS.md#phases), designed and not yet
built:

```mermaid
flowchart LR
    CSV[("meters.csv")] --> RUNS["water.drain_runs()<br/><i>the valve's open and close,<br/>the meter's gallons</i>"]
    RUNS --> GAL["Every drain in gallons,<br/>whatever the depth"]
    RUNS --> RATE["The drain's rate, the median<br/>of finished drains"]
    RATE --> SUG["How long to drain after rain<br/><i>rain − evaporation, × surface,<br/>÷ rate</i>"]
    CSV --> ALERT["Alerts<br/><i>valve open too long · no water counted ·<br/>battery low · reader stopped</i>"]
    CSV -.-> DIL["Dilution in gallons<br/>in the calcium and volume fits"]
    RUNS -.-> VOL["Pool volume, twice more<br/><i>gallons ÷ inches · salt dilution</i>"]
    CSV -.-> BAL["The water balance<br/><i>evaporation = fill + rain − drain</i>"]

    classDef built fill:#eafaf3,stroke:#1baf7a,color:#16202b
    classDef planned fill:#ffffff,stroke:#8a96a3,color:#16202b,stroke-dasharray:4 3
    class RUNS,GAL,RATE,SUG,ALERT built
    class DIL,VOL,BAL planned
```

The site's Guide tab draws all three together, under *To meter the water,
and drain after rain*.

**What a meter sends is a run counter, not a running total.** Measured on the
first timed drain (2026-12-22): the entity counts up from zero while water
flows, holds its last figure after the flow stops, and starts from zero at
the next run. So a stored reading is "how far the run in progress, or the
last one, had got", and a fall is the next run starting, never negative
water. **The unit is configured, never read off Home Assistant's label**: the
label says `0.1L` and the numbers are whole litres — 121.3 on the meter was
the 32 gallons the vendor's app showed. `meters.csv` keeps the raw figure and
the configured unit beside the gallons, so a wrong setting is correctable
afterwards.

**That drain also calibrated the line: 12.0 L/min, 3.17 gal/min**, about 190
gallons an hour at that day's level. The product does not keep that number:
`water.drain_rate()` takes the median of the finished drains the meter
counted, so the rate is this pool's pipe and pump, re-measured on every drain,
with `[meters] drain_gpm` standing in only until the first one.

### Opening the drain from the Control tab

The Control tab's **Pool drain** card opens the valve for a whole number of
minutes, up to `commands.DRAIN_MAX_MIN` (480) a run — a storm's worth;
the alert asks whether the valve outlived the run it was asked for, so a run the product offers cannot
raise the product's own alarm. It is **admin only**: `/api/control` needs
`operate`, and `access.ACTION_NEEDS` raises this one action, checked on the
server; the card dims its buttons for anybody else and says why. Otherwise a
drain is an ordinary command — validated on both machines, rate-limited,
written to `audit.csv`, held by the Pi's Guard (a short cooldown on an open,
none on a close) — and never a scene step or a schedule.

```mermaid
sequenceDiagram
    autonumber
    participant P as Control tab
    participant S as poolhound server
    participant A as Pi agent (havalve)
    participant H as Home Assistant
    participant V as Drain valve
    P->>S: POST /api/control · drain, 30 min (admin)
    S->>S: validate · rate limit · audit
    S-->>A: command, down the stream the Pi opened
    A->>A: Guard: age, replay, cooldown
    A->>H: set the valve's own run timer to 30 min
    A->>H: read the timer back
    Note over A: refused unless it says 30 min,<br/>to the valve's one-second rounding
    A->>H: switch the valve on
    H->>V: open
    A->>H: read the valve back, until it says on
    A->>A: wake the meter reader
    A->>S: ack, and the valve's new state within seconds
    loop every 3 s while it is open
        P->>S: GET /api/drain
    end
    V->>V: its own timer runs out, it shuts itself
    A->>H: watching from just before the timer ends
    A->>S: valve shut, the run's gallons
    S-->>P: "done, the valve has shut"
```

**The valve's own timer is set first and read back**, because it is what
shuts the drain with the Pi, Home Assistant and the server all gone; an open
whose timer could not be confirmed is never sent. **Only a read-back says it
happened**: on the day the gateway was found offline, Home Assistant accepted
an open, answered 200, and nothing moved. So an open the valve does not
report within twenty seconds is answered as not done, and a close is sent
after it. And because the close is the valve's own, the Pi **watches for
it** — from just before the timer runs out it asks every second, and reads the
meters the moment the valve reads shut — rather than reading at a fixed delay,
which was tried twice and was timed from the wrong event both times.

Whether the valve is open **now** is never rendered into the page: a render
can happen in a different process from the one serving, and cannot know the
valve moved. The card asks `/api/drain` (`view`) every twenty seconds, every
three while a press is waiting or the valve is open, and says what the valve
reported — "Open 12 min of 30, 38 gal so far" — not what was asked for.
"Sent" is never "done".

The client that does this, `poolhound/havalve.py`, is **opt-in and narrow**:
it exists only when the Pi is given the valve's run timer, and it can call
exactly three Home Assistant services on the two configured entities. The
meter reader stays a GET-only client either way.

### How long to drain for

The same card opens with a suggestion, pre-filled into the minutes box:
**the rain since the last drain closed**, less evaporation, over the pool's
surface, at the measured drain rate, rounded up to five minutes —
`water.suggestion()`. Ended days only (the day in progress is not a day), no
further back than a week, both figures Open-Meteo's (`rain_in`, `et0_in`).
The surface is `[meters] surface_sqft`, or the outline saved on the Volume
tab. With no surface it says so and invents no gallons; with no rate, no
minutes; under a quarter of an inch net it says a drain is not worth it; and
more than one run's worth is said as runs. **It is the least the rain
added**: water off the deck and the roof is not in it, and the rain is a
model's for this location, not a gauge at the pool. Past `[meters]
heavy_rain_in` the watchdog says it once by email as well.

### What is watched

`bin/watch` judges the instruments, not the meters' silence — an idle meter
reports nothing at all, overnight and longer, so "has not reported" is the
ordinary case and cannot be an alarm:

- **the drain valve open past its run** — `water.OVERRUN_MIN` after the end
  the Pi pushed for the run it opened, or past the ceiling (`DRAIN_MAX_MIN`
  plus that grace) for a run with no known end — critical, and reminded
  hourly, because an open drain empties the pool;
- **the last drain with no count from the drain meter**, half an hour after
  the valve shut: the meter's reports can arrive hours late, and opening it
  in the Smart Life app fetches them;
- **a drain running at under half its usual rate** for fifteen minutes of
  the meter's figures — on 2026-12-29 a clogged mesh in the meter, which
  every other alert passed;
- **the meters not being read** — no push from the Pi for hours while its
  panel samples still arrive;
- **the Pi unable to reach Home Assistant**, or Home Assistant unable to see
  a meter or the valve;
- **a battery under 20%** — critical for the valve, since a valve that dies
  open is the worst way for this to fail, and a notice for a meter.

The Collection tab carries a **Water meters** card, graded on the same
question: whether the reader reached Home Assistant and what Home Assistant
said, never on how recently a meter reported.

## Knowing when a collector has stopped

Silence is the failure mode that costs the most, because it does not look like
one. Stale data reads exactly like current data on a dashboard — a reader
scanning tiles sees values, not dates — so a pull that died three weeks ago
presents as a calm, healthy pool.

`bin/watch` raises a notification when the Pi has been quiet for two hours or
WaterGuru for thirty-six, and another when a source starts reporting again. It
runs every 30 minutes from `/etc/cron.d/poolhound` **on the server**, alongside the
two pulls and the render.

**Nothing runs on a workstation, and the code enforces it.** Until 2026-09-12
all of this was launchd jobs on a Mac. Those were disabled on the day, and
removed entirely on 2026-09-20 along with the workstation's copy of the pool
history and its credential store.

A laptop that can still collect is a laptop that can write a second pool
history: the readings live on an Azure Files share mounted only on the server, so a
collector run anywhere else appends somewhere nothing serves and nothing
reconciles. Two fabricated doses reached `chemicals.csv` that way during one
review. So `bin/wg-collect`, `bin/leslies`, `bin/watch` and `bin/chem` call
`config.refuse_off_deployment()` before they do anything and exit with an
explanation when `POOLHOUND_DATA` is unset — the marker the image sets and a
checkout does not. `POOLHOUND_COLLECT_ANYWAY=1` is the deliberate way past.
The controller poller was deleted outright rather than left unused, for the
same reason.

### It watches the data, not the jobs

"Did the job run?" is the wrong question. There are three failure modes and a
scheduler can only see one of them:

| Failure | Visible to the scheduler? |
|---|---|
| The job never fired — host down, job unloaded | no |
| The job fired and failed — Pi unreachable, credentials expired, API changed | yes, as an exit code |
| The job fired and succeeded — but the pod stopped measuring | no |

All three produce one symptom: the newest row is older than it should be. So
that is the trigger. The exit code is still read, but as corroboration in the
message — "no data, *and* the sampler is reporting an error" points at a
different fix from "no data, and the job is running fine".

And a **skip is not a run.** `collect.sh` writes a row whenever it declines to
start a job because the previous one is still going, and for a while the
Collection tab measured lateness from the most recent *attempt* — so a skip
refreshed the clock while collecting nothing. When the share failed to mount,
`collect.sh` skipped every job for forty hours, 86 times, every thirty minutes,
`watch` among them, and the gap this tab exists to measure would never have
grown. Lateness is measured from the last attempt that was **not** a skip, so
that outage surfaces as `late` rather than as four green cards, and a tool that
has only ever skipped has never completed a run and says so.

Two neighbouring defects went the same way. A source that had **never run** was
counted by neither the banner nor the nav badge, because the attention set was
written out in both places and both copies had the same hole — two copies that
agree look exactly like one copy that is right; it is
`collection.NEEDS_ATTENTION` now, and a seam, so a third copy fails a gate
instead of the reader. And a skipped run wore the green "working" pill: it has
its own word and the amber pill now, while deliberately **not** counting as
needing attention, because the ordinary skip means the previous run is still
going and grading that as broken is how a status strip stops being read.

### A watchdog that did not run is not evidence of anything

If the host is not running, the collectors stop as surely as if the Pi had died,
and a watchdog that only compared timestamps would announce a fault on every
restart — which is worse than no watchdog, because an alarm that is usually
wrong gets dismissed without being read, including on the day it is right.

So the watchdog keeps **its own heartbeat**. If its previous run is also
missing, the host was not up, and the collectors are given a grace period to
catch up before anything is said. The test is self-referential and needs no
platform API: whatever stopped the watchdog stopped the collectors too. It was
written when this ran on a workstation that slept; what it now covers is a
reboot, and the one that mattered was real — the share failed to mount after
the server's first reboot since deployment and every job was skipped for forty
hours.

That outage is also the limit of this approach, stated plainly: **nothing inside
this system can report its own absence.** `bin/watch` was one of the 86 skipped
jobs, so the staleness alarm it owed arrived seventeen hours late. The answer is
not a cleverer self-test but a second pair of eyes.

### The one check that is not inside poolhound

Every alarm this product raises depends on `bin/watch` running, so none of them
can report that it did not. During those forty hours the only trace was 86 lines
in a log nobody reads and a status file — on the missing share — still saying
`exit 0` from before it started.

A **push monitor** inverts that. `bin/watch` pings an external URL on every
completed run, and the monitor alarms on the ping it did *not* get: the one shape
of check that keeps working when its subject is dead. `deploy/kuma-heartbeat.py`
creates the monitor; an HTTP check would not have helped, because the site was up
the whole time and what was dead was the thing that asks questions.

**The ping says `status=up` whatever the run found**, including a run that raised
alarms and a run that could not deliver them — the return code and the tallies
travel in the message instead. It reports that the watchdog ran, not that the
pool is fine, and conflating the two would take the monitor down every time the
chlorine was low and train somebody to ignore it. Three details follow from the
URL being a credential and the job being on a schedule: it is read from the
vault, never from `config.toml`; a failure is logged by exception *type* only,
because urllib puts the full URL into most of its messages; and the timeout is
five seconds, since a monitor noticing a late ping is the same signal as it
noticing a missing one, and bookkeeping must not wedge a cron job.

It also will not repeat itself. A state file remembers each source, a
notification is sent when the state *changes*, and a standing fault is repeated
once a day so it is not forgotten either. Recovery is announced too — otherwise
someone keeps chasing a problem that has already fixed itself.

### Every job names its interpreter absolutely

Never `#!/usr/bin/env python3`. A scheduled job resolving `python3` through
`PATH` gets whatever it inherited when it was bootstrapped, so it can work all
week and fail after a reboot. Two of the old workstation's launchd jobs were in
exactly that state — one silently broken, one working by accident — and that is
part of why none of this runs on a workstation any more.

The trap is live wherever something is scheduled, so each place answers it
outright: `collect.sh` runs every collector as the **container's** python inside
the running service, and the Pi's unit names `/usr/bin/python3` in its
`ExecStart`. `config.py` exits with the reason when it finds a Python too old
for `tomllib`, rather than leaving an import traceback in a log nobody is
reading.


### Being told when something happens

The same watchdog also raises a notification for three other classes of event.

**A heater coming on.** Gas heating is the most expensive thing this pool can do,
and a heater running when nobody asked it to shows up on a bill rather than on a
dashboard. Edges are read from the sample stream rather than from current state,
because the sampler runs every fifteen minutes and the watchdog every thirty — a
heater that came on and went off between two checks would be invisible to a poll,
and a short unexplained cycle is exactly what is worth seeing. Switching off
reports how long it ran.

**Chemistry going badly wrong**, which is deliberately not the same as being off
target. The dashboard already says when a number is outside its band; interrupting
someone should be reserved for cases where waiting until tomorrow costs something:

| Alarm | Why it will not wait |
|---|---|
| FC at or below 0.3 ppm | effectively unsanitised; algae establishes in a day |
| FC below half the CYA-derived floor | chlorine has stopped keeping up, not merely run low |
| pH ≥ 8.0 | only about a fifth of the chlorine is still active, and scale starts on the cell |
| pH ≤ 7.0 | aggressive water, taking calcium out of plaster permanently |
| Salt below 85% of the cell floor | the cell throttles or stops, which becomes a chlorine problem |

An alarm that fires for ordinary drift is an alarm that gets dismissed unread,
which is why these thresholds are set by consequence rather than by distance from
target. Recovery is announced too, and a standing alarm repeats once a day.

WaterGuru reporting RED is deliberately **not** an alarm. The vendor's status
rolls the pod and its last lab test into one word, and in practice it was the
lab half: RED for weeks over alkalinity and calcium from a test sixteen days
old, which a newer Leslie's test contradicted, mailed SERIOUS every day above
free chlorine and pH that were both fine.

**The daily status** (`notify.daily`, on by default, email only) replaces it with
two emails per WaterGuru reading, sent on the first watchdog run after the pod
reports:

| Email | Carries |
|---|---|
| Today's water | free chlorine and pH, each with its verdict and band, and when the pod measured them |
| Lab results | alkalinity, calcium, cyanuric acid, salt and saturation index from whichever lab tested most recently, each with its verdict, band, source and date (and its age past 14 days); then WaterGuru's status and reasons, naming the test it was judged on and that test's numbers |

Neither is held to `email_min_severity`: a status report asked for daily that
only arrived on bad days would be the alarm it replaces.

**Choosing and pausing email.** Each group on Settings — sources stopping,
chemistry, daily status, equipment problems, schedules, the filter, stock, and
each heater — is a switch `notify()` honours (`watch.GROUPS` holds the
defaults). A switched-off group is a choice, not a failure: it is never retried
and never turns a run red.

The **Pause email** card above them pauses mail for 1, 8, 24 or 168 hours or
until resumed (`mailpause.py`, `notify.paused_until`). Starting a pause emails a
notice, so everybody on the list knows why it went quiet. While paused:

| Alert | What happens |
|---|---|
| Critical, and the urgent alarms that cost equipment or safety by morning: heater with no flow, spa too hot, freeze risk, a schedule that did not switch something off | sent as normal |
| Everything else that would have been emailed | held in `.mail-held.json`, then listed in ONE email when the pause ends, by hand or by running out |
| The daily status pair | skipped; the next reading after the pause brings the current pair |

A source going quiet is urgent but is held: it is the noise a pause exists
for, when somebody is working on the Pi.

**Equipment anomalies** — something wrong this hour that breaks equipment, is
unsafe, or burns gas for nothing. `anomaly.py` reads them off the same samples,
each rule a small named function with its severity, its reason and an
`[anomaly.<rule>]` table that can move its threshold or switch it off. The one
most households will want to change, how long anything may run before it is an
alert, is on Settings › Notifications:

<a href="docs/screenshots/alerts-light.png"><img src="docs/screenshots/cards/alerts-light.webp" width="640" alt="The Notifications list on Settings: each kind of alert with a tick, and an hours box set to 8 for anything running too long"></a>

| Rule | Severity | Why it will not wait |
|---|---|---|
| A heater or the spa on past an absolute limit (spa heater 2 h, pool heater 12 h, spa 4 h) | serious | gas and pump hours; independent of what is usual, because a household that always forgets the spa makes forgetting the usual |
| Anything still running — a scene, a light, the sheer, the spa, a heater — past one limit (8 h, set on Settings › Notifications; the filter pump left out) | serious | whatever turned it on, nobody meant it to run all night, and an "info" notice on Home reached nobody at 2 a.m. |
| On longer than it usually is | info | Equipment health's own judgement, said once |
| A heater reported firing with the pump stopped | serious | a heat exchanger with no water through it overheats in minutes |
| A heater firing and the water not warming | serious | failed ignition, no gas, or scale — gas or a lockout for nothing |
| The spa above 104 °F | serious | the CPSC's ceiling for a hot tub |
| A heater firing above its setpoint | serious | a thermostat that is not stopping it |
| Freezing air and the pump stopped | serious | still water splits pipes; freeze protection did not run |
| The pump's draw at one speed moving a quarter within a day | serious | air in the suction or a lost prime (falls); a bearing or debris (rises) |
| The salt cell asked to produce in low salt or cold water | info | wears the plate coating; the panel reports the output asked for, not given |
| The pump has not run for a day | serious | no filtration, no chlorine made |
| The air sensor stuck at one value | serious, always sent | the freeze alarm and the panel's own freeze protection read it, so stuck it blinds both |
| The water sensor stuck, or any reading impossible | info | the sampler is wrong, not the pool |

Each is said once when it starts and once when it ends, at the same severity —
the person emailed that the spa was at 106 is the person who needs to hear it
came down — and a serious one still open is repeated daily. Info rules show on
Home and notify only when asked. A long run the household limit
(`[schedule.max_on]`) has already switched off is not alerted twice: the
scheduler's message is the message. One with no limit set says that this notice
is the only safeguard. Open serious anomalies lead Home's "What to do next";
the Anomalies section above Equipment health lists what is open and the last
week of what ended. Fifteen-minute sampling bounds all of it, and the module's
docstring lists the ideas the data could not support and why.

### Logins are kept encrypted

Credentials used to be plaintext files with mode 600, created by hand with
`printf` and a `chmod`. That works and is documented — and it is also why the
SMTP credentials never got created, because the friction lands exactly when
somebody is trying to turn a feature on.

On the server they are in **Azure Key Vault**, read with the VM's managed
identity, so the host holds no copy and no key. Anything Key Vault does not hold
goes in an **AES-GCM encrypted vault** in the container's `/vault` volume,
entered through the Settings tab, with its key in a 0600 file beside it —
deliberately not on the share. A copy of the vault without the key is safe;
anything that can read the directory can read both, and the page says so.

**What it does not defend against** is anything running as the service, which
includes poolhound itself. A collector that logs in at two in
the morning needs the password with no human present. That is unavoidable and the
page says so rather than glossing it.

Passwords are never echoed back — not masked, not truncated, not their length.
The page shows only whether something is stored and under which username, since
getting the account wrong is a common and confusing failure. Verified that the
value appears in neither the API response, the rendered page, nor the server log.

Existing plaintext files are imported on request and **left in place**; deleting
the only copy of a password because a new store appeared to work is not
helpfulness anyone wants.

### Where notifications go

Two channels, configured on the **Settings** tab rather than by editing TOML —
these are the switches most likely to be changed on a whim, and making that mean
remembering which key is which is how settings end up never being changed.

**Email** is the one channel. It reaches you anywhere, which is the point and
also why it is held to a higher bar by default: an email competes with
everything else on a phone. `serious` sends chlorine, pH and collector failures;
`info` adds heaters coming on and everything recovering.

There was a desktop channel, for running the watchdog on a workstation; it
reached nobody on the server and is gone. The push monitor described above is
the one that notices when nothing reached anybody at all.

An alarm email carries the numbers, not just a headline — `Now: FC 0.1 ppm, pH
8.2, status RED` — because it is read away from the pool where "pH is high" is not
something anyone can act on.

The SMTP password is never in `config.toml` and no form on the page accepts one:
it lives in its own file, referenced by path, mode 600, exactly like the WaterGuru
and Leslie's credentials. **Gmail requires an app password**; it rejects the
account password outright, and the server's own rejection text is passed through
because it is usually the fix.

There is a **Send a test email** button, which saves the settings on screen first
and then uses them. Finding out that mail was misconfigured at the moment the
chlorine is gone is the worst possible time to find out.

The whole send path is verified against a stand-in SMTP server.

### Two hostnames, and they are not the same hostname

`config.toml`'s `[site]` section carries two names that are easy to confuse,
because for a while they were the same key and the two readers meant opposite
things by it.

| Key | What it is | Who reads it |
|---|---|---|
| `site.host` | the **public web address** of this install — `poolhound.example.net` | `watch.site_url()`, which prefixes `https://` and appends `#home`. It is the one call to action in every alert email. |
| `site.pi_host` | the **Pi's name on the house LAN** — `poolhound-pi.local` | the Guide tab, which prints it after `ssh pi@` in the verification commands. |

Set one for the other and the failure is quiet in both directions: the Guide tells you
to `ssh` to your public web host, or every alert on your phone links to
`https://raspberrypi.local/#home`. Neither is an error anything can detect.

`site.pi_host` falls back to `site.host` when it is unset, so an existing install
renders exactly what it rendered before until the new key is added. `site.user`
and `site.serial` are the Pi's login and the USB adapter's serial number, and
like `pi_host` they appear only in the authenticated build — the public build
renders `your-pi.local`, `pi` and `XXXXXXXX` in the same places, so the sentence
around them survives instead of leaving a hole.

### `solar_valve` is not a heat measurement

The sampler records a column that AqualinkD exposes as `Extra_Aux`. On this panel
it follows the **solar valve actuator** — it says the valve is being driven, not
that any heat is being delivered. It was originally called `solar_heat`, which
invited exactly the wrong conclusion, and it is recorded only because it is free
to record.

It must never be modelled as a heat input. Water temperature is measured directly
and already carries whatever solar gain actually occurred.


## Logging what you add

Either from the Chemicals tab, or from a terminal:

```bash
bin/chem acid 32 floz              # muriatic, defaults to this pool's 31.45%
bin/chem acid 1 gal --pct 14.5     # weaker acid
bin/chem chlorine 2 gal            # liquid chlorine, defaults to 12.5%
bin/chem shock 1 lb                # cal-hypo, defaults to 73%
bin/chem salt 40 lb
bin/chem --list
bin/chem --help                    # the whole catalogue, with units per chemical
```

Each logged dose prints its estimated effect, so a typo in the units shows up as
a number that is obviously wrong rather than as a quiet row in a CSV.

**Strength is mandatory, not decorative.** Muriatic ships at 31.45% and 14.5% —
over 2× apart — and chlorine spans 10% liquid to 73% cal-hypo. Without it a
volume cannot be converted into an expected pH or FC change, and the regression
would be fitting noise.

Units are checked against the chemical's **phase**, not against a global list.
`32 oz` is a volume for muriatic acid and a weight for cal-hypo, so
`bin/chem salt 1 gal` is refused rather than quietly computed.

Time is recorded because it matters: acid needs a full turnover to mix, so a late
addition belongs to the next day's reading.

### What is on the shelf

```bash
bin/chem bought acid 2 gal --paid 19.49   # a purchase, and what the receipt says
bin/chem stocktake acid 2.5 gal           # a count of what is actually there
bin/chem stocktake shock 0 lb             # "none left" is a count too
bin/chem --stock                          # on hand, and how long it lasts
```

**On hand is the last count, plus purchases since, minus doses logged since.**
Purchases minus doses alone drifts for ever — a dose nobody logged is a jug that
never empties on paper — so a stocktake is the reset. With no count yet, the
first purchase is the baseline and doses before it are not charged to it. A
figure that comes out negative is never printed: the Chemicals tab says the
record shows more used than bought and asks for a count.

How long it lasts divides by the upkeep rate below the table, which says whether
it is measured, derived or only a ceiling — a ceiling on use gives a floor on
time, said as "at least", and is never called low — and falls back to the
logged doses for a chemical upkeep does not estimate. Under `[stock] low_weeks`
(3) it is a "keep an eye on" item at the bottom of Home, and, with
`notify.stock = true`, one info-level notice. A price paid fills any price
Settings leaves unset, and says which purchase it came from.

Rows live in `stock.csv`, not in `chemicals.csv`: every reader of that file
takes a row as something poured into the pool. Like a dose, a purchase or a
count is our own record and is corrected in place on the Chemicals tab.

## Two cadences in one response, kept apart

The WaterGuru API returns both, and conflating them would fabricate a time series:

- **Daily, from the sensor pod** — free chlorine, pH, water temperature, skimmer flow
- **Occasional, from the labs** — TA, CH, CYA, salt, phosphates, copper, iron,
  saturation index (currently four weeks old)

Every value is stored against **the time it was measured**, never the time it was
fetched, and lab values go to their own file, written only when their measurement
timestamp is one not already recorded. Otherwise a daily cron would restate
month-old lab results as fresh observations.

## The WaterGuru API

This section is about **WaterGuru's** endpoints — somebody else's API, reached
by a collector. poolhound's own routes are the section after it.

No Docker, no Flask. The reference implementation
([bdwilson/waterguru-api](https://github.com/bdwilson/waterguru-api)) wraps this
in a container; none of that is needed for a daily cron, so
`poolhound/waterguru.py` (run through `bin/wg-collect`) speaks the same
endpoints directly:

```
Cognito SRP (email + password)   ->  IdToken
cognito-identity get_credentials ->  temporary AWS credentials
SigV4-signed POST                ->  prod-getDashboardView Lambda, us-west-2
```

Pool and client IDs are public constants from that repo. It uses **pycognito**
rather than `warrant`, which upstream depends on — warrant has been unmaintained
since 2018 and does not import on current Python.

**Every raw response is kept** in `data/raw/`, and `--from-file` re-runs the
parser against a saved one:

```bash
.venv/bin/python bin/wg-collect --from-file data/raw/wg-YYYYMMDD-HHMM.json
```

So fixing a parser never costs one of the two calls a day we are asked to respect.

## The poolhound API

The Guide points a reader here for "what is the API", and for a long time the only
section called that was WaterGuru's. These are poolhound's own routes.

There is no API key and no second authentication scheme. **Who** you are is
settled before the application sees the request — by Caddy and oauth2-proxy on
the server, or by being on the loopback interface inside the server's
container — and **what you
may do** is then decided by `access.NEEDS`, which is the table below. A route
that is not in `access.NEEDS` needs `admin`, so a new endpoint is shut until
somebody deliberately opens it.

Every write also passes the three checks described under *Reading is static;
writing needs `bin/serve`* — Host, Origin, and the per-process token from
`/api/health`.

| Route | Method | Needs | What it does |
|---|---|---|---|
| `/api/health` | GET | — | Version, who you are, your level, whether the agent is connected, and the write token. A public visitor is issued no token, so the page renders read-only by itself. |
| `/api/commands` | GET | `view` | The command log: what was switched, by whom, and whether the panel has agreed yet. |
| `/api/rows` | GET | `view` | One data table as JSON, for the filter-and-sort controls that would otherwise need the whole page re-rendered. |
| `/api/control` | POST | `operate` | One command for the queue, validated against `commands.py`. The agent validates it again. May carry `off_after_h` to switch it off again later. `program` changes one of the panel's own programs, checked first against the Pi's last report. `cron` replaces AqualinkD's schedules with the list it carries, refused unless the list it replaces (`expect`) is the one the Pi last reported. |
| `/api/schedules` | GET | `view` | What is scheduled, what is waiting to be switched off, what ran and what was missed, and whether the scheduler thread is alive. |
| `/api/scenes` | GET | `view` | Every scene — several controls in one tap — in words, in the order it runs, with what "then off after" switches off, and the templates the form offers. |
| `/api/scene` | POST | `operate` | Save a scene: a name, up to ten steps (a switch on or off, a heater on or off, a heater's temperature, or another setpoint such as the pump's speed) and an optional off-after. Validated step by step against `commands.py` now; run in a fixed safe order whatever order it was saved in. Running one is `/api/control` with `action: "scene"`. |
| `/api/scene/delete` | POST | `operate` | Delete a scene. A schedule that runs it then does nothing, and says so. |
| `/api/drain` | GET | `view` | The drain valve as the Pi last read it: open or closed, for how long, the gallons the drain meter has counted this run, and whether the Pi can open it. Opening and closing it is `/api/control` with `action: "drain"` and a number of minutes, 0 to close, and needs `admin` (`access.ACTION_NEEDS`), not the route's `operate`. See `docs/WATER-METERS.md`. |
| `/api/panel-schedules` | GET | `view` | The panel's own programs and AqualinkD's cron schedules, as the Pi last reported them, each described in words. Read-only: neither is edited here. See `docs/JANDY-PROGRAMS.md`. |
| `/api/schedule` | POST | `operate` | Add a schedule: one command, a scene run or stopped, or everything off, once or daily/weekdays/weekends at a time in the pool's zone. A scene run may carry `until` (HH:MM): its stop is saved with it as a time window, the two tied by a shared `window` id and cancelled together. Validated now, issued later through `/api/control`'s own path. |
| `/api/schedule/delete` | POST | `operate` | Cancel a schedule or a pending auto-off. The household max-on cannot be cancelled here. |
| `/api/chemical` | POST | `operate` | Log a dose. |
| `/api/chemical/edit` | POST | `operate` | Correct a logged dose **in place** — it is our record of something we did, and nothing should put a wrong amount back. |
| `/api/chemical/delete` | POST | `operate` | Remove a dose that never happened. |
| `/api/chemical/stock` | POST | `operate` | Record a purchase (with what was paid, optionally) or a stocktake. Lands in `stock.csv`. |
| `/api/chemical/stock/edit` | POST | `operate` | Correct a purchase or a stocktake **in place**, by its id — our own record, like a dose. |
| `/api/chemical/stock/delete` | POST | `operate` | Remove a purchase or a stocktake that never happened. |
| `/api/reading` | POST | `operate` | A test you ran yourself: strip, drop kit or pool shop. Lands in `manual.csv`. |
| `/api/lab-correction` | POST | `operate` | Drop or override one lab reading, record the day a mailed WaterGuru sample was taken, or that one was posted today. Appends to `corrections.csv`; never edits the lab's own file. |
| `/api/pool-shape` | POST | `operate` | **Saves** the traced outline and the volume it implies. |
| `/api/maintenance` | POST | `operate` | Mark the filter or the salt cell cleaned, the plumbing changed, the WaterGuru pod's batteries replaced, or water drained (`inches`, required for a drain and refused for anything else). Appends to `maintenance.csv`; a cleaning or plumbing change restarts the baseline Equipment health judges that part against, and pod batteries and drains restart nothing. A drain is read by the calcium-and-rain section, which turns its inches into water replaced at the traced pool's average depth. |
| `/api/refresh` | POST | `operate` | Run a collector now. |
| `/api/ask` | POST | `operate` | Put a question to the model, with the context `assistant.context()` builds. `operate` rather than `view` because it spends money and sends this pool's readings to a third party. |
| `/api/settings` | POST | `admin` | Write `config.toml`. Audited with the values, not just the key names. |
| `/api/credential` | POST | `admin` | Store or forget one login. Never reads one back. |
| `/api/credential/import` | POST | `admin` | Move the legacy mode-600 files into the encrypted store. |
| `/api/notify-test` | POST | `admin` | Send a test notification. |
| `/api/notify-pause` | GET, POST | `admin` | Whether email is paused; pause it for 1, 8, 24 or 168 hours or until resumed, or resume it and send the summary of what was held. |
| `/api/export` | GET | `admin` | The whole history as a zip. |
| `/api/export/<name>` | GET | `admin` | One file from it — the list is `server.EXPORTABLE`. |
| `/oauth/link` | GET, POST | `operate` | The consent page for linking Alexa or Google to you, and your answer to it (a nonce, not the session token, is its CSRF defence). Only the owner and operators may link a speaker. The link carries no level: each spoken command asks for `operate` again, and a question needs `view`. 404 unless `[voice] enabled`. The platforms send the person to `/oauth/authorize`, which only repacks their request into one parameter and redirects here, because the sign-in's hand-off cannot carry a query string. That route and its three siblings — `/oauth/token`, `/api/voice/alexa`, `/api/voice/google` — are called with no person, or with a credential of their own, so like `/api/agent/*` they are not in this table. See `docs/VOICE.md`. |

Two POSTs are **public on purpose**, because the volume calculator is useful to
anybody with a pool and there is no reason to put a login in front of
arithmetic. Both are pure — they read nothing, write nothing and keep nothing —
and both carry their own rate limit:

| Route | Method | What it does |
|---|---|---|
| `/api/pool-shape/compute` | POST | Volume from an outline. Returns a number; stores none. |
| `/api/photo` | POST | Finds the water in a photograph. The photograph is never stored. |

`/api/pool-shape` with no suffix **saves** and stays gated. The Caddy matcher
for the public pair has no trailing wildcard for exactly that reason.

Six more belong to the agent and authenticate with a bearer token instead of
the session token, because a daemon has no page to load one from. They are the
whole of the protocol, and `docs/AGENT-PROTOCOL.md` is the reference:

| Route | Method | What it does |
|---|---|---|
| `/api/agent/commands` | GET | The long-lived outbound stream the Pi holds open. Commands travel back down it. |
| `/api/agent/sample` | POST | One controller sample. Stored at once; the pages are re-rendered in the background, at most once per `renderer.SAMPLE_INTERVAL_S` (five minutes), however many samples arrive. |
| `/api/agent/ack` | POST | What the agent did with a command, and what the panel said. |
| `/api/agent/note` | POST | Which circuits changed and, when a door claimed it, which door: the story beside a sample, kept out of `samples.csv`. |
| `/api/agent/sync` | POST | Scenes and schedules, kept in step with the Pi, which runs them (`docs/LOCAL-AND-SYNC.md`). First fingerprints only (`{"same": true}` ends it); then both lists, merged with the later change winning, and the settings the Pi needs. The stream carries `{"type": "sync"}` when the server's side changed. |
| `/api/agent/schedules` | POST | Both kinds of equipment schedule as the Pi read them — the panel's own programs and AqualinkD's cron schedules — every 30 minutes, and at once when a program change finishes, carrying the panel's own answer to it. A snapshot, replaced whole, in `panel_schedules.json`. |

One more sits under `/api/agent/` so it gets past Caddy's sign-in without a
browser, but it is not the Pi's. It takes a token of its own, the Key Vault
secret `poolhound-pod-read-token`, and the agent's token does not open it.
With no such secret it is closed:

| Route | Method | What it does |
|---|---|---|
| `/api/agent/pod` | GET | The WaterGuru pod's battery, signal, MAC and last connection, from the newest saved pull in `data/raw/`, so asking costs WaterGuru nothing. Read only. netinventory reads it to show the pod on its Batteries page. |


## Data

```
data/samples.csv    every 15 min   pump, rpm, watts, swg%, salt, temps,
                                   spa, sheer, lights, heaters
data/readings.csv   daily          free_cl, ph, water_temp, skimmer_flow,
                                   status, alerts  (+ measured vs fetched time)
data/lab.csv        occasional     WaterGuru lab: ta, ch, cya, salt, phosphates,
                                   copper, iron, saturation_index
data/leslies.csv    occasional     Leslie's lab: the same, plus total chlorine
                                   and an overall score, keyed on test date
data/manual.csv     manual         a test you ran yourself: strip, drop kit,
                                   pool shop. A fourth stream, never merged
data/chemicals.csv  manual         chemical, amount, unit, pct, note
data/stock.csv      manual         a purchase (with what was paid) or a count of
                                   what is on the shelf. Its own file, because
                                   every reader of chemicals.csv takes a row as
                                   something poured into the pool
data/corrections.csv on a mistake  drops, field overrides, mailed-sample dates and
                                   postings, append-only.
                                   Applied at load; the lab file is untouched
data/maintenance.csv on a cleaning filter or salt cell cleaned, the plumbing
                                   changed (note required), or water drained (with
                                   its inches), append-only; restarts
                                   that part's Equipment health baseline, and a
                                   plumbing change restarts both; new pod
                                   batteries are recorded and restart nothing
data/meters.csv     on a change    fill and drain meters' run counters (gallons,
                                   with the raw figure and its unit kept beside),
                                   the drain valve open or closed, batteries.
                                   Optional; pushed by the Pi
data/weather.csv    daily          Open-Meteo rain, air temperature and
                                   evaporation (et0) for each ended day
data/audit.csv      every write    who changed what, and to what value
data/wg_targets.csv on change      WaterGuru's own targets for this pool
data/pool_shape.json on save       the traced pool and spa outline — the only
                                   thing here made by hand rather than collected
data/raw/           every fetch    verbatim API responses and pages
```

`corrections.csv` and `audit.csv` are the two files that explain why the history
looks the way it does, and both are **append-only**. A bad lab reading is
corrected, never deleted: both labs return their whole history on every pull and
the collectors match on the measurement timestamp, so a row removed from a CSV is
put back by the next cron run — a fix that appears to work and undoes itself
overnight. The correction is applied by the loaders in `render.build()`, once, at
the point everything else reads from.

All of these are in the export, and `server.EXPORTABLE` is the list.

### One copy is not a copy

Everything in that list is irreplaceable — years of readings nobody can
re-measure — and all of it lived in exactly one place: one Azure Files share,
with no snapshot policy, no backup vault and no copy job. `bootstrap-server.sh`
provisioned the share and then said, accurately, *"share CREATED EMPTY — restore
the CSVs into it before starting"*, naming no source to restore **from**.

`locking.migrate_columns` does copy a file before it rewrites it, and that is
genuinely load-bearing — but it writes the `.bak` *beside* the original, on the
same share, so the one copy the code takes shares the fate of the thing it is
copying. Share soft-delete, where it is enabled, protects against deleting the
**share**; it does nothing about a bad rewrite, a wrong migration, an `rm`
inside `/mnt/poolhound`, or ransomware on the host that holds the 0600 mount
key.

```bash
bin/backup                    # 02:40 UTC in cron; safe to run by hand
```

`bin/backup` writes a dated tarball to the host's **local disk** — the one place
guaranteed to fail separately from the share — under the same per-file locks the
writers take, so a tarball cannot catch a half-written append. One lock per file
rather than a global one, because a global lock here would block collection for
the whole copy.

| | |
|---|---|
| RPO | 24 h — one nightly tarball |
| RTO | minutes — untar into the share and render |
| Retention | 30 days of dailies, then 8 weeklies and 12 monthlies, pruned by the job, because a disk that fills is an outage |
| Recoverable | a corrupting write, a bad migration, a mistaken delete, the share being lost |
| **Not** recoverable | the whole VM going away with its local disk |

That last line is the honest limit, and it is why the destination is a setting:
point `POOLHOUND_BACKUP_DIR` off-box and it goes away. **A tarball rather than a
sync**, because a sync mirrors a corruption as eagerly as it mirrors a
correction, which is the failure mode this exists for. And it **refuses a
destination inside the data directory** — that configuration is the original
defect wearing the fix's clothes, and it would look like it worked.

The recovery point is graded like anything else: `bootstrap-server.sh --check`
fails when there is no tarball or the newest is over 48 h old, and the
Collection tab shows the backup as a source alongside the collectors, so a
backup that stops running is visible on the page rather than only in cron.

**The whole of `data/` is gitignored, not just `raw/`.** It is one household's
pool history and its addresses, and this repository is meant to be opened. The
CSVs did start out tracked; removing them was part of separating the code from
the data. `config/config.toml` is ignored for the same reason —
`config/config.example.toml` is the template that ships.

## Operating it

```bash
# on the server, in the checkout (the standalone stack)
sudo docker compose -f deploy/compose.yml logs poolhound --tail 50
sudo tail -n 50 /var/log/poolhound-cron.log           # what the collectors did
sudo ./deploy/install-cron.sh --check                 # is the schedule this checkout's
git pull && sudo ./deploy/install.sh                  # update

# on the Pi
systemctl status poolhound-agent
journalctl -u poolhound-agent -n 50
sudo PI_HOST=local ./deploy/update-pi.sh --check      # revision, token, AqualinkD
```

The author's Azure deployment is operated from a workstation instead:
`ssh -F ~/.ssh/poolhound/ssh.config "$SERVER_IP"` (`az ssh config` mints the
certificate), `$STACK/compose.yml` in place of `deploy/compose.yml`, and
`./deploy/bootstrap-server.sh --check`, which grades all of it.

Credentials are in the encrypted vault in the container's `/vault` volume,
written from the Settings tab. On the Azure deployment, **Azure Key Vault** is
read first, through the VM's managed identity. The legacy plaintext
files `~/.waterguru` and `~/.leslies` — two lines each, email then
password, **mode 600** — are still read if present. Never in this repo, never printed, and the collectors
refuse to run against a file others can read rather than using it anyway.

When the Pi is briefly unreachable, over Wi-Fi or during a restart, no sample
arrives. That is a gap in the data, and it stays a gap: runtime is integrated
from the interval each sample represents, capped at 20 minutes, so an outage
never becomes fictional pump hours.

## Repository layout

```
bin/                    thin entry points; all logic is in the package
  wg-collect            pull WaterGuru; spends one of the two calls a day
  leslies               pull Leslie's; returns the whole history, safe to re-run
  weather               pull daily weather from Open-Meteo; ended days only
  updates               is a newer release published? asks nobody unless
                        [updates] repo is set (install.sh sets it)
  chem                  log a dose, and print the whole chemical catalogue
  render                regenerate BOTH builds
  serve                 the UI with saving enabled
  watch                 has a collector gone quiet?
  backup                copy the history OFF the share it lives on
  agent                 the Pi side; do not run it on a workstation
  selftest              the pure functions; non-zero on a failure
  contrast              WCAG on every palette; non-zero on a failure
  drive                 both builds in a real browser, at phone width
  brand                 rewrite docs/poolhound*.svg from brand.py
  demo-data             build a synthetic pool, so the pictures are not ours
  screenshots           retake docs/screenshots from it

poolhound/
  config.py             where config.toml is found, and the data/site paths
  aqualink.py           the column list for samples.csv, and nothing else —
                        the poller that used to live here was deleted with the
                        workstation it ran on
  waterguru.py          Cognito SRP -> temporary creds -> SigV4 Lambda call
  collect_wg.py         splits the daily pod readings from the lab results
  leslies.py            the login + XHR chain, and the results-table parser
  weather.py            Open-Meteo: the rounded location it sends, the
                        archive-over-forecast rule, and weather.csv's columns
  water.py              the fill and drain meters and the drain valve:
                        meters.csv's columns, litres to gallons, what a push
                        may store, and when the valve opened
  hameters.py           runs on the Pi: reads the meters and the valve off
                        Home Assistant with a GET-only client, and pushes
  havalve.py            runs on the Pi, opt-in: opens and closes the drain
                        valve, its own timer set and read back first
  drainpump.py          runs on the Pi: a drain starts a stopped filter
                        pump first and stops it again when the drain ends
  drain_ui.py           the Control tab's Pool drain card: the rain's
                        suggestion, and the buttons that open the valve
  updates.py            is a newer poolhound published: the release it asks
                        GitHub for, the version comparison, the one line
  cadence.py            THE pull schedule: how often each lab is fetched, the
                        vendor floor, and whether a tick is due yet
  chemicals.py          THE catalogue: chemicals, units, phases, dose maths,
                        and the saturation index arithmetic
  chem.py               the command-line dose log
  pool_shape.py         THE volume arithmetic: outlines, slices, ledge, spa
  templates.py          stock pool shapes, as unit outlines
  render.py             the loaders, and the build of both pages as a short
                        sequence of steps (_build); the page itself is
                        page/template.html, filled by fill(). Re-exports every
                        name below that it used to hold
  home.py               the Home tab: tiles, trends, the day strip, what to
                        do next, the lab cross-check, the fit and the tables
  values.py             parsing one value: numbers, timestamps, how old
  bands.py              target bands, knowing the pool is on a salt cell, and
                        the verdict a reading earns against them
  saturation.py         the saturation index from the readings it is given
  charts.py             the SVG charts, the day strip, tiles and range bar
  power.py              what the equipment did each day, energy and cost
  actions.py            Home's "what to do next", in order
  pagecheck.py          tab order, sub-navigation, the public cut, and the
                        assertions every build passes before it is written
  info.py               Poolhound info — the public landing page
  assistant.py          Ask — the context it sends, and the provider client
  collection.py         Collection — every fetch, and whether alerts landed
  chemistry.py          the Chemistry tab
  upkeep.py             what keeping it balanced takes, by week and by year
  fit.py                what moves this pool: THEORY.md's coefficients,
                        fitted, each graded measured / combined / not yet
  equipment.py          equipment health: filter, salt cell, heater, and
                        the record of cleanings that resets them
  anomaly.py            equipment anomalies happening NOW: a heater with no
                        flow, a spa too hot, a freeze with the pump stopped;
                        each rule named, graded and set in [anomaly]
  stock.py              what is on the shelf, and how long it lasts
  cassette.py           when the WaterGuru cassette runs out: its measured
                        rate since the refill, the pod's schedule until then
  advice.py             WaterGuru's own dosing advice, beside this page's,
                        only while the reading it was given for is current
  calcium.py            does rain take calcium out: same-lab intervals less
                        logged doses, fitted against rain, graded
  volume_fit.py         how much water the logged doses landed in: one
                        response across alkalinity, calcium, stabiliser and
                        salt, each measure's drift and rain taken out, graded;
                        free chlorine as a ceiling only
  grant.py              give a person a role from the server's shell, never
                        leaving nobody an admin; install.sh --set-role uses it
  help.py               the Guide tab: what each tab does, then the wiring
  policies.py           Safety & privacy: the disclaimer, no support, privacy
  panels.py             the Control, Chemicals, Settings and volume tabs
  style.py              the stylesheet, shared by every tab
  icons.py              inline SVG icons; nothing is fetched from a CDN
  commands.py           THE command vocabulary, shared by server and agent
  queue_.py             the command queue and the SSE fan-out
  schedule.py           commands that wait for a time, the auto-off, and
                        the household max-on net; run on the Pi (pirunner),
                        mirrored and alerted on by a thread in bin/serve
  schedule_ui.py        the schedule section of Control, and its script
  programs.py           the panel's own programs and AqualinkD's schedules:
                        their shape, shared by the agent and the server
  programs_ui.py        Control's section showing both, and its script
  scenes.py             scenes: several controls in one tap, their safe order
  scenes_ui.py          Control's Scenes section and its editor
  syncdefs.py           how two copies of the scenes and schedules merge:
                        last update wins, deletions as dated markers
  sync.py               the exchange that keeps the Pi and the server in step,
                        only when something changed (docs/LOCAL-AND-SYNC.md)
  pirunner.py           on the Pi: runs scenes and schedules, keeps them on the
                        card, serves poolhound local's editors, syncs
  agent.py              runs on the Pi: pushes samples on a heartbeat AND
                        the moment the panel changes, executes commands
  server.py             the API's guards and dispatch: Host, Origin, token,
                        identity, roles, rate limits and body bounds, in the
                        order do_GET/do_POST run them; the queue and the
                        panel's state. Re-exports every name below that it
                        used to hold
  routes_read.py        what each GET under /api/ answers, in a route table
  routes_write.py       what each admitted write does: the routes that re-render
                        (WRITES) and the ones that answer for themselves (ANSWERS)
  routes_agent.py       what each POST from the Pi's agent does with its body
  routes_voice.py       the voice assistants' routes: the consent page, the
                        token exchange, and Alexa's and Google's fulfillment
  voice.py              THE voice model: what Alexa and Google may reach, its
                        state, the heater policy, and every command through
                        server.command() (docs/VOICE.md)
  voice_oauth.py        account linking: poolhound as their OAuth server;
                        codes once, tokens hashed, one link per person
  voice_alexa.py        Alexa Smart Home directives, translated
  voice_events.py       Alexa proactive state: the grant traded and sealed, and
                        a ChangeReport whenever a device moves (serving process)
  voice_ask.py          Alexa's custom skill: "ask Pool Hound what the pH is"
  voice_answers.py      spoken answers: a reading, a device's state, a
                        summary, a scene by name -- the page's figures
  voice_google.py       Google Home intents, translated (in Celsius)
  settings_write.py     what each setting accepts, and the line-at-a-time
                        TOML editor that keeps the rest of config.toml
  doses.py              the dose and stock logs: log, find, edit, delete
  shape_api.py          the Volume tab's compute (public) and save (gated)
  manual_entry.py       readings, corrections and maintenance a person enters
  export.py             downloads: one file, a slice, or everything as a zip
  headers.py            THE security headers, and the per-page CSP whose
                        digests are taken from the bytes being served
  access.py             THE policy: who may do what, once sign-in says who
  audit.py              who did what, append-only, on the share
  corrections.py        overrides for readings that are wrong
  locking.py            one writer at a time; header migration lives here too
  httpread.py           THE way a reply from outside is read: up to a ceiling
  memwatch.py           the serving process's real peak, read inside the container
  caddycheck.py         is the running proxy gating exactly the private routes?
  csvcache.py           each CSV parsed once per process; an append read as one
  renderer.py           the serving process's render thread: writes mark the
                        pages dirty, one thread renders them, failures kept
  watch.py              notices a collector has stopped, and says so
  mail.py               THE alert email: one input, text and HTML of it
  mailpause.py          pausing email, and the one summary of what it held
  vault.py              encrypted credentials; Key Vault on the server
  selftest.py           the runner, and the checks that grew up in it
  contrast.py           the palette checker, over all four palettes
  runlog.py             every run of every tool, and how it ended
  switchlog.py          every circuit change the samples witnessed, and
                        which of them a command of ours accounts for
  brand.py              THE mark: masthead, favicon, diagrams, README
  markup.py             THE escaping helper, and JSON safe inside a <script>

  seams.py              which module owns which fact, checked not asserted
  inventory.py          every "this is all of them" list, against what is
  checks/structure.py   the three gates above, and the meta-check that
                        proves each detector can actually go red
  checks/a11y.py        names, focus, contrast of the rendered pages
  checks/agent.py       the Pi's interlocks, and what a restart keeps
  checks/assistant.py   what Ask sends, and what it refuses to send
  checks/catalogue.py   the chemical catalogue's own invariants
  checks/charts.py      the charts, and the non-colour fallbacks
  checks/chrome.py      the masthead, nav, theme and mark
  checks/collection.py  the Collection tab and the run log behind it
  checks/fit.py         a simulated pool with planted coefficients: the fit
                        must recover them, and report a fixed dial combined
  checks/gates.py       routes, roles, Caddy, and the two builds' boundary
  checks/lowsev.py      the long tail, each one a defect that shipped
  checks/mail.py        the alert email: both renderings, and no palette
  checks/parity.py      the gates against the machines: the image's Python, pins
                        and Node, the Pi agent on the standard library alone,
                        and the oldest Python the README promises
  checks/photo.py       the tracer, EXIF, HEIC and what is stripped
  checks/render_data.py the loaders, against data shaped to break them
  checks/review_deploy.py  the deploy, the lockfile, backups, vault and cadence
  checks/saturation.py  the saturation index against the handbook, and the
                        household figure kept off the public page
  checks/switchlog.py   who switched what, and the ways that goes wrong
  checks/schedule.py    daylight saving, missed runs, auto-off, the net
  checks/programs.py    the panel-programs snapshot: shape, refusal, words
  checks/heaters.py     a heater's own switch, and a temperature that arrives
  checks/pumpspeed.py   pump speed: shown, not set, on a PDA panel; a stopped pump's
                        0, not an event, and the card that says the current speed
  checks/local_page.py  poolhound local: the salt cell's Set, reloading the page,
                        and the Pi serving the same page these checks read
  checks/scenes.py      scenes: their order, refusals, the pump, stopping short
  checks/cron.py        saving AqualinkD's schedules: rebuilt fields, stale pages, read-back
  checks/sync.py        poolhound local and poolhound in step: merge, one runner, the card
  checks/review_pi.py   the Pi's review findings: offs never held, everything off,
                        hand-overs rebuilt, the unit, the patch, the local page
  checks/upkeep.py      the acid balance, the salt trend, what follows
  checks/review_page.py the page review: one inline script, the public build's
                        figures, the saved shape, escaping, the page script
  checks/equipment.py   the filter, cell and heater estimators, and refusal
  checks/anomaly.py     each anomaly rule fires on its fault and not on an
                        ordinary pool; said once, and once when it ends
  checks/stock.py       on hand across counts, purchases and doses
  checks/wguru.py       the cassette count and vendor advice kept, the
                        forecast's basis, advice only while current
  checks/vault.py       the credential store, and its isolation
  checks/deploy_ease.py roles from the shell, the setup card on a fresh install
  checks/offsite.py     the off-site pull over plain ssh: what a copy must
                        hold, the backup key's only command, --check's line
  checks/weather_home.py  calcium against rain, same lab only; a postal code
                        moves the pool only to the place that holds it
  checks/volume_fit.py  a pool of 20,000 gallons found behind a setting of
                        15,000; mixing, bare dates and one result set aside
  checks/updates.py     the update notice: newer only when decidable, the link
                        held to GitHub, silent unconfigured, private only
  checks/weather.py     what weather sends, which day is a day, which source
                        wins — against the synthetic responses in fixtures/
  checks/water.py       a meter figure in its configured unit, a held counter
                        that is not a drain, a push stored once
  checks/voice.py       Alexa and Google: what a voice may reach, a heater lit
                        only if allowed, one code once, the one command path
  checks/review_server.py  the exposed edges: public routes, body caps,
                        secrets, budgets, exports
  checks/review_integration.py  where the review's streams met: an OFF never
                        held by an ON flood, the stale-token wording
  checks/review_perf.py the performance review: each file parsed once and read
                        fresh after a write, renders off the request path

config/
  config.example.toml   the template that ships
  config.toml           yours; gitignored

deploy/                 the server, the Pi units, and the runbook — see deploy/README.md
docs/                   AGENT-PROTOCOL.md, the review harness, the mark,
                        and the screenshots — poolhound*.svg are OUTPUT,
                        written by bin/brand
data/                   every CSV and every raw response; gitignored
site/                   the generated pages; gitignored
.github/workflows/      the four gates, on every push — gates.yml runs the
                        documented commands rather than restating them
```

Four rules hold this shape together, and each is here because a second copy of
something already existed and the two disagreed.

- **`chemicals.py` is the only place dose arithmetic exists** — the CLI, the
  reference page and the browser all read it, and the browser is sent its
  coefficients rather than a second implementation.
- **`pool_shape.py` is the only place volume arithmetic exists** — the browser
  sends outlines and gets numbers back, so the figure on screen and the figure
  that gets saved cannot disagree.
- **`render.py` owns the loaders** (`rows`, `best_lab`, and re-exported from
  `values.py` and `bands.py`, `num`, `when`, `ago`, `targets`, `verdict`), and
  every other panel imports them through `render`, so two tabs cannot disagree
  about what the current alkalinity is.
- **`commands.py` is the shared vocabulary** — the server and the agent both validate
  against it, so they cannot drift.

`access.py`, `audit.py`, `corrections.py` and `locking.py` are the same kind of
seam: one policy, one trail, one correction mechanism, one lock. Reach for the
module rather than writing the second copy.

### Checking your work

```bash
bin/selftest        # the pure functions; non-zero on a failure
bin/render          # unfilled tokens, broken JSON and broken JS all raise
bin/contrast        # WCAG on every palette; non-zero on a failure
bin/chem salt 1 gal # must be refused: gal is not a unit for a solid
bin/drive           # both builds in a real browser, at phone width
bin/brand --check   # is README's logo still the mark brand.py draws

./deploy/bootstrap-server.sh --check   # the server, end to end
./deploy/update-pi.sh --check         # what revision is the Pi running
```

`bin/selftest` is a regression net, not coverage: every case in it is one that
was actually wrong at some point — `pending_devices`, `newest`, `best_lab`,
`migrate_columns`, `access`, `energy`, and the page checker itself. The visual
half still has to be driven in a browser, because a screenshot is not enough and
reading the source is not either.


## Thanks

**[AqualinkD](https://github.com/sfeakes/AqualinkD), by Shaun Feakes and its
contributors.** The first of the three problems above is only solvable because
AqualinkD exists. It speaks the Jandy RS485 protocol to a panel that ships no
documentation for it, turns a closed serial bus into a clean local HTTP API, and
does the genuinely hard part — the reverse engineering, the timing, the
device-by-device quirks — that everything here is built on top of. poolhound
reads its `/api` and issues `PUT`s to it; every equipment reading on the
dashboard, and every circuit you can switch, arrives through it.

If you have a Jandy or Zodiac panel, go and look at it:

- the project — <https://github.com/sfeakes/AqualinkD>
- the protocol notes, which are worth reading on their own —
  <https://github.com/sfeakes/AqualinkD/blob/master/Protocol.md>
- the wiki and setup guide — <https://github.com/sfeakes/AqualinkD/wiki>

It is a separate project under its own licence, developed independently of this
one. Nothing here is endorsed by it, and any bug you find in poolhound is ours
rather than theirs.

Thanks also to **WaterGuru** and **Leslie's**, whose products produce the lab
data this reasons over — though see the note below about their APIs.


## Licence

[MIT](LICENSE). Use it, change it, ship it; keep the copyright notice.

Two things it does not cover, because a licence cannot:

**The vendor APIs are not public.** WaterGuru's Lambda endpoints and Leslie's
Commerce Cloud pages are reverse-engineered from what their own apps do, using an
account's own credentials to read that account's own data. They can change or
disappear without notice, and nothing here is endorsed by either company. Every
collector saves its raw response before parsing precisely because that day will
come.

**The chemistry is a starting point, not advice.** The dose figures are textbook
relations applied to a configured pool volume — which, for this pool, is an
estimate. Treat the first pour of anything as a probe, log it, and let the
measured response correct the number. That is the whole idea.


## Where this is going

Collection first, modelling later. The analysis needs months of varied weather
before its coefficients mean anything, and **every day not collecting is a day
that cannot be recovered** — which is why the collectors were running before any
of this was designed.

The fit now exists (Home → What moves this pool) and answers what the record
can: what an hour of sheer descent costs in pH, how much acid actually moves
this pool by 0.1, how much chlorine the cell makes and the sun takes. What it
does not yet do is feed those figures back into the dose arithmetic or set the
SWG dial from a target — that is the next decision, and a deliberate one. See
[THEORY.md](THEORY.md).
