"""Alexa's custom skill: "Alexa, ask Pool Hound what the pH is."

The smart-home half (voice_alexa.py) can switch things and report their
state, but Alexa's smart-home grammar has no question for pH or free
chlorine. So the same skill carries a CUSTOM interaction model as well --
a multi-capability skill, one skill and one account link -- whose intents
are defined in deploy/alexa-lambda/interaction-model.json and answered
here, from voice_answers.py.

The same Lambda relays both kinds of request to the same route; the body says
which it is: a smart-home request carries `directive`, a custom one
`request`. The person is the account link's, exactly as for a directive, and
needs `view` to be told anything and `operate` (inside voice.execute) to run
a scene.

Every answer ends the session except the bare "Alexa, open Pool Hound",
which asks what to tell you.
"""
from . import voice as V
from . import voice_answers as A
from . import voice_oauth as O

# The intents the interaction model defines; checked against it both ways.
INTENTS = ("ReadingIntent", "StatusIntent", "SummaryIntent", "SceneIntent",
           "StopSceneIntent")
# The slot each intent reads, and the slot type the model gives it.
SLOTS = {"ReadingIntent": ("reading", "READING"), "StatusIntent": ("device", "DEVICE"),
         "SceneIntent": ("scene", "SCENE"), "StopSceneIntent": ("scene", "SCENE")}

HELP = ("You can ask Pool Hound for the temperature, free chlorine or pH, whether "
        "the pump or the spa is on, how the pool is doing, or to start a scene, "
        "such as Party.")
LINK = ("To use Pool Hound, link your poolhound account in the Alexa app. "
        "I have sent a card there.")


def token_of(body):
    """The account link's access token in a custom-skill request, or ""."""
    if not isinstance(body, dict):
        return ""
    for user in (((body.get("context") or {}).get("System") or {}).get("user"),
                 (body.get("session") or {}).get("user")):
        if isinstance(user, dict) and user.get("accessToken"):
            return str(user["accessToken"])
    return ""


def is_custom(body):
    return isinstance(body, dict) and isinstance(body.get("request"), dict) \
        and "directive" not in body


def say(text, end=True, card=None, reprompt=None):
    """A custom-skill response: plain speech, never SSML, so a scene or device
    name somebody typed is read as words and cannot be markup."""
    r = {"outputSpeech": {"type": "PlainText", "text": str(text)[:7000]},
         "shouldEndSession": bool(end)}
    if card:
        r["card"] = card
    if reprompt:
        r["reprompt"] = {"outputSpeech": {"type": "PlainText", "text": reprompt}}
    return {"version": "1.0", "response": r}


def slot(intent, name):
    """A slot's value: the id the model resolved it to, else what was said."""
    s = ((intent or {}).get("slots") or {}).get(name) or {}
    for auth in ((s.get("resolutions") or {}).get("resolutionsPerAuthority") or []):
        if ((auth.get("status") or {}).get("code")) == "ER_SUCCESS_MATCH":
            for v in auth.get("values") or []:
                vid = ((v.get("value") or {}).get("id"))
                if vid:
                    return str(vid)
    return str(s.get("value") or "").strip()


def _log(name, intent):
    """One line per question: which intent Alexa chose and whether its slot
    resolved. Without it a wrong answer cannot be told from a misheard
    question -- the first real "what is the free chlorine" came back as the
    help text, and the access log said only 200. Never the token or the
    person, and NEVER THE WORDS: they are whatever was said near the speaker
    and arrive in the request body. An intent the code does not know is
    `other`; a slot is its resolved id only if that id is plain identifier
    characters (device ids carry capitals: `Filter_Pump`), else `unmatched` -- for a reading, the id `reading_id()`
    found from the words, which is one of eight names the code wrote."""
    import re
    import sys
    known = name if (name in INTENTS or (isinstance(name, str)
                     and re.fullmatch(r"AMAZON\.[A-Za-z]{1,40}", name))) else "other"
    sl = SLOTS.get(known)
    res = ""
    if sl:
        s = ((intent or {}).get("slots") or {}).get(sl[0]) or {}
        codes = [((a.get("status") or {}).get("code") or "")
                 for a in ((s.get("resolutions") or {}).get("resolutionsPerAuthority") or [])]
        matched = "ER_SUCCESS_MATCH" in codes
        got = slot(intent, sl[0]) if matched else ""
        if not matched and known == "ReadingIntent":
            got = A.reading_id(slot(intent, sl[0]))
        got = got if re.fullmatch(r"[A-Za-z0-9_-]{1,40}", got or "") else ""
        res = f" {sl[0]}={got or '-'} ({'matched' if matched else 'unmatched'})"
    print(f"voice: alexa question {known}{res}", file=sys.stderr, flush=True)


def handle(body, cfg=None, now=None, resolved=None):
    """One custom-skill request -> one response dict."""
    req = (body or {}).get("request") or {}
    kind = req.get("type")
    if kind == "SessionEndedRequest":
        return {"version": "1.0", "response": {}}
    if not V.enabled(cfg):
        return say("Voice control is turned off on this poolhound.")
    link, _why = resolved if resolved is not None else \
        O.resolve(token_of(body), "alexa", cfg, now)
    if link is None:
        return say(LINK, card={"type": "LinkAccount"})
    who = link["who"]
    if not V.may_view(who, cfg):
        return say("This poolhound account no longer has access to the pool.")

    if kind == "LaunchRequest":
        return say("Pool Hound. What would you like to know?", end=False,
                   reprompt="For example: what is the pH, or is the pump on?")
    if kind != "IntentRequest":
        return say(HELP)
    intent = req.get("intent") or {}
    name = intent.get("name")
    _log(name, intent)
    if name == "ReadingIntent":
        return say(A.reading(slot(intent, "reading"), cfg=cfg))
    if name == "StatusIntent":
        return say(A.status(slot(intent, "device"), cfg=cfg))
    if name == "SummaryIntent":
        return say(A.summary(cfg=cfg))
    if name in ("SceneIntent", "StopSceneIntent"):
        return say(A.run_scene(who, slot(intent, "scene"),
                               stop=name == "StopSceneIntent", cfg=cfg))
    if name in ("AMAZON.StopIntent", "AMAZON.CancelIntent"):
        return say("Goodbye.")
    return say(HELP)
