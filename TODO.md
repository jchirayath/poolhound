# TODO

Work agreed and not yet started. Each item says what it is for, what is
already known, and what has to be answered before building. Remove an item
when it ships; the commit that ships it is its record.

## Drain and fill water meters: Phases 2 to 4

**The design is [`docs/WATER-METERS.md`](docs/WATER-METERS.md)**. Phases 0
and 1 have shipped — the meters and the drain valve are read by the Pi's
agent and stored in `meters.csv`, and the drain opens from the Control tab —
and that file's status line says what is left: hand entry of a meter
reading, gallons in place of inches in the calcium and volume fits, the two
dose-free volume measurements, and the water balance.

**Still to be answered before Phase 3:** a lab analysis of the tap water, for
the design's `[tap]` section. **Before Phase 4:** a first real run of the
fill meter. The inflow is an autofill that runs mainly in summer, so it
cannot be forced, and until it has run the fill line is read but not trusted.

## Alexa: what a real Echo has still to show; Google is on hold

**The design is [`docs/VOICE.md`](docs/VOICE.md)**, and the integration is
built: poolhound is the OAuth server both platforms link through, every
spoken command goes through `server.command()` as the person who linked, a
heater lit by voice is refused unless the Settings tab says otherwise (per
platform: Alexa refuse or allow, Google refuse, PIN or allow), only the owner
and operators can link a speaker, and `checks/voice.py` drives all of it.

**Alexa is live here since 2026-12-25**: one multi-capability skill (Smart
Home plus the Custom model for questions), its Lambda, `[voice] enabled`
with the vendor id, and Alexa **allow** on the Settings tab. The owner's
account is linked and discovery found every device. The first real link
found three defects that no fixture could (slot ids with spaces, the
sign-in's return address cut at the first `&`, Amazon's 1,100-character
`state`), and Alexa's naming screen proposed *Second Pool* for the spa
devices; all four are in `docs/VOICE.md`.

**Google Home is on hold by the owner's choice** ("I mainly use Alexa").
The code stays and is tested; nothing is configured, so its routes refuse.
Do not set it up until asked.

**Still to be done, in order:**

1. **The rest of the unverified list in `docs/VOICE.md`**, on a real Echo:
   how it phrases the chlorine and pH, what it says when it refuses, and
   how it hears "p h", "FC" and "c y a".
2. **Proactive state is built** (`voice_events.py`, 2026-12-27), because
   asking did not work: Alexa+ answered "is the pump on" from a stale copy
   and never sent a ReportState. What is left is the owner's part in
   `docs/VOICE.md` step 8 (the Alexa events pair, re-enable, rediscover),
   and then seeing the report land: ask "is the pump on" after the pump
   changes. `/api/health` does not report the reporter's thread yet.
3. **A Settings panel listing links**, with a revoke button. Until then the
   list is `python -m poolhound.voice_oauth list` and the `voice.link` rows
   in the audit log.
