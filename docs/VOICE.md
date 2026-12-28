# Alexa and Google Home

"Alexa, turn on the spa." "Hey Google, set the spa heater to 102." "Alexa,
is the filter pump on?" This page is the design, the setup, and what
has and has not yet been seen to work on a real speaker.

**Status:** built and tested against both platforms' published formats
(`checks/voice.py`, with a breaker for each rule). **Alexa has been linked
and discovered on a real account** (2026-12-25); Google Home has not been
tried. *Seen working, and still unverified*, below, says which is which. Off
unless `[voice] enabled = true`, and with it unset every route here answers
404.

## The path, and why it is this one

```
  "Alexa, turn on the spa"                      "Hey Google, …"
           │                                           │
   Amazon's cloud ──► AWS Lambda relay          Google's cloud
           │          (deploy/alexa-lambda/)           │
           ▼                                           ▼
   POST /api/voice/alexa                     POST /api/voice/google
           └───────────────┬───────────────────────────┘
                           ▼
          voice.py ─ what is offered, its state, the heater policy
                           ▼
          server.command()  ◄── the same call as a Control-tab press
                           ▼
          queue ─► the Pi's agent (outbound stream) ─► Guard ─► AqualinkD
```

**A voice is a third door to the one command path.** Every spoken command goes
through `server.command()`, the function behind the Control tab's buttons and
the scheduler. Validation against `commands.py`, the queue's rate limit,
`audit.csv`, auto-offs and the Pi's Guard (cooldowns, replay, expiry) all
apply unchanged, and the agent cannot tell a spoken command from a press.
Nothing is added on the Pi, and nothing in the house is opened to the
internet: the Pi still only connects outward.

**Two alternatives were rejected:**

- **Home Assistant's cloud link (Nabu Casa).** AqualinkD can publish the
  panel to Home Assistant over MQTT, and Home Assistant can hand devices to
  both assistants. It is quicker, but every command would then go Home
  Assistant → AqualinkD directly, around every rule above: no heater
  cooldown, no audit, no `access.py`, no max-on. The design's whole argument
  is that the pool is a physical system with a gas heater on it.
- **Entra as the OAuth server.** Possible, but each voice request would then
  carry an Entra JWT for this server to validate, and the person would still
  have to be mapped onto `access.py`. Instead poolhound issues its own tokens
  (`voice_oauth.py`), and Entra still decides who the person is:
  the consent page, `/oauth/link`, sits behind the same sign-in as `admin.html`.

**Other devices in the house** (smart plugs, lights, a Zigbee coordinator
behind Home Assistant, and so on) are out of scope. Most vendors have their
own Alexa and Google skills. The ones only Home Assistant reaches, such as
Zigbee devices on a USB coordinator, are what Home Assistant's own cloud
link is for. poolhound is the pool.

## What is offered

| Endpoint id | Alexa | Google | Can be asked |
|---|---|---|---|
| `switch-Filter_Pump`, `switch-Spa`, `switch-Aux_N` (named only) | SWITCH, PowerController | SWITCH, OnOff | on, off |
| `heater-Pool_Heater`, `heater-Spa_Heater` | THERMOSTAT: PowerController, ThermostatController (HEAT/OFF), TemperatureSensor | THERMOSTAT, TemperatureSetting (off/heat) | on, off, set to N °F, warmer or cooler by N |
| `scene-<id>`, one per saved scene | SCENE_TRIGGER, SceneController | SCENE, Scene | run; stop, when it switches something on |
| `all-off`, named "Pool shutdown" by default | SCENE_TRIGGER | SCENE | run: the Control tab's Everything off |
| `water`, named "Pool water" by default | TEMPERATURE_SENSOR | SENSOR, TemperatureControl (query only) | its temperature |

Names come from `commands.label_for()`, so `[circuits]` names a voice device
the same way it names a card.

**Chlorine and pH are not offered as a device.** Until 2026-12-27 they were
two read-only RangeController instances on "Pool water". On a real Echo,
"Alexa, what's the pool water's free chlorine?" made Alexa ask for them twice
(poolhound answered 3.5 and 7.6) and then say nothing; in the simulator,
Alexa+ answered four wordings with generic pool advice and asked poolhound
nothing. A device that is asked and then not read out only invites a
non-answer, so the chemistry is the custom skill's ("Alexa, ask Pool Hound
what the pH is") and the Home tab's. State comes from the
newest sample and the queue, as `/api/health` takes it, never from a render.
A sample older than 30 minutes, or no agent connected, reports the device as
unreachable.

**Never offered:** the drain valve (it empties water that has to be bought
back, and it is admin-only on the Control tab); salt cell boost (it has no
off, so it is not a switch); freeze protection, salt cell output and pump
speed (settings to change deliberately, once); and any Aux circuit nobody has
named under `[circuits]` (the Control tab warns that poolhound does not know
what it switches, and a voice assistant would show no warning).
`[voice] devices = [...]` narrows the list further.

## Asking questions, and running scenes by name

Alexa's smart-home grammar switches things and reports on or off, but it has
no question for pH or free chlorine. So the Alexa skill is a
**multi-capability skill**: the same skill, the same Lambda and the same
account link also carry a *custom* interaction model
(`deploy/alexa-lambda/interaction-model.json`), invoked as **Pool Hound**.
The server tells the two apart by the body's shape (`voice_ask.py`), and the
answers come from `voice_answers.py`.

| Say | Answer |
|---|---|
| "Alexa, ask Pool Hound what the pH is" (or the free chlorine, FC, salt, alkalinity, stabiliser, calcium) | the figure, its source and how old it is, and the target band where there is one: "Free chlorine is 3.4 parts per million, from WaterGuru pod 3 hours ago. The target is 3 to 5." |
| "…what the temperature is", "…what the spa temperature is" | the panel's reading with the pump running. With the pump off the probe reads the pipe, so that is never said; the last real reading is, with its time |
| "…is the pool pump running", "…is the spa on", "…is the spa heater on" | on or off; a heater is *enabled*, with its setpoint, never "burning", because the panel does not say whether it is firing. An unconfirmed command, and a panel not heard from, are both said |
| "…how is the pool" | temperature, free chlorine and pH, the pump and spa mode |
| "…to start Party", "…to start the spa session theme", "…to stop Party" | runs the scene through `voice.execute()`, so `operate`, the heater rule and the command path apply as for any spoken command |

Every figure is one the page shows: chemistry from
`render.current_chemistry()`, the reconciliation the AI assistant also reads,
and panel state from `voice.snapshot()`. A question needs `view`; a viewer
can ask but cannot run a scene. `[voice] readings = false`, or a
`devices` list without the water, withdraws the spoken readings exactly as it
withdraws the "Pool water" device: the summary then says only what is running. A device or scene name that fits two equally
("heater") is no match rather than a guess, and an unknown scene name gets
the list of the ones there are. Speech is always plain text, never SSML, so a
name somebody typed is read as words. Not linked yet, the skill sends the
Alexa app a card to link it, and says nothing about the pool.

**Scenes work without "ask Pool Hound" too.** Each scene a voice may run is
also a smart-home scene, so "Alexa, turn on Party" and "Hey Google, activate
Party" run it directly. Name scenes so they do not collide with a device
("Spa session", not "Spa"); a scene holding a step a voice may not take is
not offered at all (below).

**Google cannot be asked about chemistry.** Google retired custom voice apps
(Conversational Actions) in 2023, and its smart-home sensor types have no pH
or chlorine. From Google: "is the pool pump on", "what's the temperature of
the pool water", "what is the spa heater set to", and the scenes.

## Who a voice command is, and what it may do

A link belongs to the person who approved it on the consent page, as the
proxy named them. **A link carries no level.** Every request asks
`access.role()` again, using the roles that person last presented
(`access.remembered`). `view` is enough to be told the devices and their
state; switching anything needs `operate`, every time.

**Linking needs `operate`.** Only the owner and the operators may put a
speaker in a room, because it speaks for whoever is in that room. A viewer's
link would add only a microphone: everything it could ask is already on
Home. The consent page refuses them with a 403 (`access.NEEDS`). Withdrawing somebody in
`[access]` or the directory withdraws their voice the same way it withdraws
their schedules.

**Withdrawal has to be real, not a default.** Under a policy, `access.role()`
gives an unlisted person `view`, which would let a link outlive the person.
So a voice request asks `access.standing()` instead: under a configured
policy, somebody neither named in `[access]` nor holding a mapped group
role has no voice at all, not even to be told the devices. And a link ends
after `[voice] link_days` (180 by default, 1 to 365): the refresh is refused
and the speaker asks the person to link again, so nobody holds a link that no
one remembers approving.

**A heater lit by voice** is controlled by `[voice] heater_on`. Lighting it
is more than switching it on: with either heater enabled (or its state
unknown, or a heater command still pending), switching ON the pump or spa
mode fires the burner (`commands.HEATER_FLOW`), and so does raising an
enabled heater's setpoint. Each of those counts, and so does a scene whose
steps do any of them in the order they run. Lowering a setpoint is not
lighting, and an OFF is never subject to this setting.

"Off" is believed only from a current reading: the agent connected, a sample
inside `STALE_S` (30 minutes), and no heater command that reading has not
answered (`voice.unsettled_heaters()`). Otherwise the heater counts as
enabled and its current setpoint as unknown, so every new setpoint counts as
raising it.

That is deliberately not the page's amber "waiting" mark
(`server.pending_devices()`), which gives up after a few minutes and keeps
only the newest command per heater, so a refused command could hide an
accepted heat-on. Here every accepted or unanswered heat or setpoint command
counts, however old, until a sample answers it; only a command the Pi
*refused* is skipped, since a failure may have acted halfway. A sample answers
a command if it is newer and agrees, or if it is `SETTLED_S` newer (seven
minutes: the five of clock skew `values.CLOCK_SKEW` already tolerates, since
the Pi stamps samples and the server stamps commands, plus two for the panel
to act), at which point it is the panel's word either way. A sample stamped
further into the future than that skew settles nothing. The command log is
read before the sample, so a confirmation landing between the two reads leaves
the heater unknown. The log lives in memory, so where it cannot reach back
far enough (it is unreadable, or full with its oldest entry inside
`SETTLED_S` of the sample, or the server started less than `SETTLED_S` before
the sample) every heater is unknown until a newer sample arrives.

**A scene is offered only if every step is something a voice may do.** A
scene holding salt boost, the drain, a setpoint on anything but a heater, or
a step the code cannot classify is not discovered and cannot be run by id.

**It is chosen per platform, on the Settings tab** ("Voice assistants:
lighting a heater", shown once `[voice] enabled`), and stored as
`[voice] heater_on_alexa` and `heater_on_google`. Unset, each falls back to
the shared `heater_on`, then to `refuse`.

| choice | Alexa | Google |
|---|---|---|
| `refuse` (default) | refused | refused |
| `pin` | not offered: Alexa has no PIN prompt for a switch or thermostat, and written by hand it is read as `refuse` | Google asks for the voice PIN; five wrong in 15 minutes locks it |
| `allow` | lit | lit |

The PIN is the **Voice PIN** login on the Settings tab: four to twelve
digits, refused when saved as anything else (`voice.pin_ok`). A PIN choice
with no PIN stored refuses, and says where to set one.

Each spoken command writes a `voice` row to `audit.csv` (the assistant, what
was asked, what happened), keyed to the `control` row `server.command()`
wrote, as the person.

## Account linking

poolhound is the OAuth 2.0 authorization server both platforms link through
(authorization-code grant).

- `GET /oauth/authorize` is where both platforms send the person. It reads
  nothing and decides nothing: it packs their whole request into one
  base64url parameter and redirects to `/oauth/link?p=…`. It passes the
  sign-in, because the sign-in cannot carry the request itself: its hand-off
  to oauth2-proxy is `rd=https%3A%2F%2F{host}{uri}`, Caddy cannot
  percent-encode a query string, and the first `&` in Amazon's request ended
  `rd`. The first real link failed that way ("only the authorization-code
  grant is offered"); one parameter with no `&`, `+` or `%` in it survives.
- `GET /oauth/link` is the consent page. It sits behind the vhost's
  sign-in and is refused without a signed-in person, as `admin.html` is. It
  names the platform, the person and their level, every device, and the
  heater policy. It also warns the reader to continue only if they started
  the link themselves.
- `POST /oauth/link` is the answer. Its CSRF defence is a nonce signed
  per process and bound to the person, platform, return address and state.
  The Origin header is no help here: under the vhost's
  `Referrer-Policy: no-referrer`, a browser sends `Origin: null` on a form
  post. A foreign Origin is still refused.
- Return addresses must be exact: Amazon's three regional
  `/api/skill/link/<vendor id>` addresses, and Google's two
  `/r/<project id>` addresses, built from `[voice]`. Anything else gets an
  error page and is never redirected.
- `POST /oauth/token` accepts HTTP Basic or body credentials. Codes are
  single use and last five minutes. Access tokens last an hour. Refresh
  tokens are not rotated and end with the link, after `link_days`. An
  Alexa token is not a Google one.
- **Rate limits are the voice routes' own.** A signed request is counted
  against its link (120 a minute), which only that person's assistant can
  spend; a failed token is counted against the address that sent it (20 a
  minute), and a good token is never refused for an address's failures. The
  public calculator's ceiling, which anybody can fill, does not reach a
  voice: a spoken "turn the heater off" must not be a 429. The token
  exchange has its own bucket, and the per-person write budget and its OFF
  exemption apply inside `voice.execute()`.
- `voice-links.json` holds SHA-256 digests only, so the file grants nothing.
  It is backed up so that a restored share keeps the household linked.
- Linking again replaces the person's link for that platform. Google's
  DISCONNECT (unlinking in the Home app) revokes it here too.

To see or revoke links, run this inside the container:

```bash
python -m poolhound.voice_oauth list
python -m poolhound.voice_oauth revoke <id>
python -m poolhound.voice_oauth revoke-all
```

## Setting it up

You need a poolhound server reachable over https (it already is if the site
works), a free Amazon developer account and AWS account for Alexa, and a
Google Home Developer Console project for Google. Each platform is
independent: set up one, or both.

### 1. Choose the credentials

For each platform, choose a client id (any short string, for example
`alexa-poolhound`) and a long random client secret (`openssl rand -hex 32`).
Store each pair as the `alexa` or `google` credential: on the Settings tab
for the encrypted vault, or on the author's Azure deployment as Key Vault
secrets `poolhound-alexa-user` / `poolhound-alexa-password` and
`poolhound-google-user` / `poolhound-google-password`. If Google is set to
ask for a PIN, also store the **Voice PIN** login: any label, and four to
twelve digits.

### 2. Alexa

1. In the [Alexa developer console](https://developer.amazon.com/alexa/console/ask),
   create a skill of type **Smart Home**, in the language your Echo uses.
   Note the **skill ID**. Your **Vendor ID** is under *Settings* in the
   developer console.
2. In AWS, create a Lambda function, **Python 3.12**, in the region Amazon
   names for your language (US English: `us-east-1`). Paste in
   `deploy/alexa-lambda/lambda_function.py`. Set the environment variable
   `POOLHOUND_URL` to `https://<your poolhound host>` and the timeout to
   8 seconds. Add the trigger **Alexa Smart Home** with the skill ID.
3. Back in the skill, set the default endpoint to the Lambda's ARN.
4. Under **Account Linking**:
   - Authorization URI: `https://<host>/oauth/authorize`
   - Access Token URI: `https://<host>/oauth/token`
   - Client ID and secret: from step 1
   - Authentication scheme: **HTTP Basic**
   - Scope: `pool` (Amazon requires one; poolhound ignores it)
5. **The questions (optional, the same skill).** In the skill, add the
   **Custom** model (*Build → Add a model*, making it a multi-capability
   skill), open *Interaction Model → JSON Editor*, paste in
   `deploy/alexa-lambda/interaction-model.json`, save and **Build**. Point
   the custom model's endpoint at the same Lambda ARN, and add the trigger
   **Alexa Skills Kit** with the same skill ID, so only this skill can call
   it. The account link is shared; nothing else changes on the server.
6. In the Alexa app, under Skills → Your skills → Dev, enable the skill,
   sign in, press **Link**, and then **Discover devices**.
7. **Check the names on Alexa's "What do you want to call your devices?"
   screen before pressing Next.** It proposes its own names, and on the
   first real discovery it offered *Second Pool*, *Second Pool light* and
   *Second Pool heater* for **Spa**, **Spa light** and **Spa heater**, with
   nothing else in the account named "Pool". poolhound had sent the right
   names; type them back and Alexa keeps them. The questions ("ask Pool
   Hound…") match poolhound's names, not Alexa's, so a name changed only
   on that screen is one the custom skill will not recognise.
8. **Proactive state (recommended).** Without it Alexa answers "is the
   pump on" from what it last stored, and with Alexa+ that was "off" while
   the pump ran: not one ReportState reached the server. In the skill, open
   **Permissions**, turn on **Send Alexa Events**, and copy the **Alexa
   Skill Messaging** client id and secret that appear (Amazon issues these;
   you do not choose them). Store them as the **Alexa events** login on the
   Settings tab, or in Key Vault as `poolhound-alexaevents-user` and
   `poolhound-alexaevents-password`. Then, in the Alexa app, **disable the
   skill and enable it again** and link: the grant poolhound needs arrives
   only when the skill is enabled, so a link made before the pair was
   stored has none. Run **Discover devices** again, so the devices are
   rediscovered as proactively reported. From then on `voice_events.py`
   sends a ChangeReport within about 30 seconds of a device changing, and a
   full report after every restart. A skill outside North America sets
   `[voice] alexa_events_region` to `EU` or `FE`.

   Re-enabling ends with Alexa saying it **could not find any new
   devices**. That is the expected answer: discovery returned the devices it
   already had. Check the grant arrived instead: the audit log has
   `voice.events … proactive state granted`.

   **Is it working?** The reporter is silent when it succeeds, so ask the
   server: a signed-in `/api/health` carries `alexa_events` -- `running`,
   `stale` (no pass for three ticks), `grants` (links with a grant),
   `sent`, `failed`, `last_sent_at`, and `failing` with `last_error` when a
   failure is newer than the last report that went through. It comes from
   the serving process, the only one with the thread. **Do not test from a
   `docker exec` shell**: that process cannot see the Pi's connection, so
   every device it builds reads unreachable, and a report sent from there
   tells Alexa so -- which the real reporter will not correct until the
   device next changes, because it has already sent the right state.

### 3. Google Home

1. In the [Google Home Developer Console](https://console.home.google.com/),
   create a project, then a **cloud-to-cloud** integration. Note the
   **project id**.
2. Set Fulfillment URL to `https://<host>/api/voice/google`.
3. Under account linking (OAuth):
   - Client ID and secret: from step 1
   - Authorization URL: `https://<host>/oauth/authorize`
   - Token URL: `https://<host>/oauth/token`
4. In the Google Home app, go to Add → Works with Google, find your
   integration (marked `[test]`), and link it.

The integration stays in test mode; no certification is needed for a
household's own accounts.

### 4. poolhound

In `$POOLHOUND_DATA/config.toml` on the server:

```toml
[voice]
enabled = true
alexa_vendor_id = "M2…"          # Alexa developer console, Settings
google_project_id = "my-pool-1a2b"
heater_on = "refuse"             # the fallback; the Settings tab sets the
                                 # per-platform heater_on_alexa / heater_on_google
link_days = 180                  # a link ends after this; 1 to 365
alexa_events_region = "NA"       # the events gateway: NA, EU or FE
```

Restart is not needed: each request reads the config.

## Seen working, and still unverified

**Seen on a real Alexa account (2026-12-25):** the console accepts the Custom
model in the same skill as Smart Home, so one link serves both; account
linking end to end through the sign-in; discovery of every device, scene and
the water. Getting there took three fixes no fixture had asked for: a slot id
with a space stops the console building the model, the sign-in's return
address was cut at the first `&` (hence the `/oauth/authorize` hand-off), and
Amazon's `state` is about 1,100 characters (hence `STATE_MAX`).

**The first questions (2026-12-27)** reached poolhound — "open Pool Hound"
was answered — but "what is the free chlorine" came back as the help text,
and one attempt was taken by Alexa as an *announcement* and never reached
the skill at all. Two causes were on this side and are fixed: every sample
needed a "the" ("what is free chlorine" matched none), and a reading Alexa
did not resolve to an id fell straight to the list of what can be asked
(`voice_answers.reading_id()` now finds it from the words, against
`SPOKEN`, which a check holds to the model's synonyms). Each question now
logs its intent and whether its slot resolved (`voice: alexa question …` in
the container's log), so the next miss says which it was. **The announce is
Alexa's own routing**, before any skill is chosen: "Alexa, open Pool Hound"
and then the question is the form that cannot be taken for anything else.

The rest is built from Amazon's and Google's published references and checked
by `checks/voice.py`, and has not yet been seen on a device:

- that Google accepts a SENSOR with query-only TemperatureControl as the
  water's temperature
- what each platform *says* for a refusal, for example
  `NOT_SUPPORTED_IN_CURRENT_MODE` or `actionNotAvailable` for a heater
  refused by policy, and whether that is clear enough to the listener
- Alexa's "turn off the spa heater" choosing PowerController rather than
  SetThermostatMode; both are handled
- Google's warmer/cooler by weight, which is taken as 2 °F a step
- how Alexa hears "p h", "FC" and "c y a", and whether the synonyms in the
  interaction model are enough

## What is not done

- **Proactive state on Google.** Alexa is told (`voice_events.py`, step 8
  above); Google still asks (QUERY). Pushing to Google needs HomeGraph with a
  service account, a new outbound credential, and Google is on hold here.
- **A Settings panel listing links.** Today the list is the CLI above and the
  `voice.link` / `voice.unlink` rows in the audit log.
