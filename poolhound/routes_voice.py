"""The voice assistants' routes: account linking, and the two fulfillment URLs.

  GET  /oauth/authorize   where Amazon and Google send the person. It reads
                          nothing and decides nothing: it packs the request
                          into ONE parameter and redirects to /oauth/link.
                          Past the sign-in, because the sign-in cannot carry
                          its query string (below).
  GET  /oauth/link        the consent page. Behind the vhost's sign-in, and
                          refused here without a signed-in person whatever
                          the proxy did, as admin.html is.
  POST /oauth/link        the person's answer. Its nonce is the CSRF defence
                          (voice_oauth.consent_nonce says why Origin is not).

WHY TWO PATHS. The consent page was /oauth/authorize itself, behind the
sign-in, and the first real link failed: oauth2-proxy's hand-off is built as
`rd=https%3A%2F%2F{host}{uri}` (deploy/caddy/auth-forward.caddy), and Caddy
has no placeholder that percent-encodes a query string. So the first `&` in
Amazon's `client_id=…&response_type=code&…` ended `rd`, the person came back
from Entra to `/oauth/authorize?client_id=…` alone, and the page said "only
the authorization-code grant is offered". A page with no query (admin.html)
never showed it. A single base64url parameter has no `&`, `+`, `%` or `=` to
lose, so it survives that hand-off and any other.
  POST /oauth/token       Amazon's and Google's servers trading a code or a
                          refresh token. Client id and secret, no person.
  POST /api/voice/alexa   a directive, relayed by deploy/alexa-lambda/; the
                          token is inside it.
  POST /api/voice/google  an intent, from Google directly; the token is the
                          Bearer header.

NONE OF THE LAST THREE HAS A PERSON IN FRONT OF IT, so none is in access.NEEDS
-- a table about the people a proxy vouched for -- and the vhost passes them
past the sign-in, as it does /api/agent/*. Each authenticates by a credential
of its own, and with [voice] enabled unset all six answer 404: an install
that never turned this on has no new surface at all.
"""
import base64
import binascii
import collections
import html
import time
import urllib.parse

from . import access, config, headers as HDR, voice as V, voice_alexa, voice_google
from . import voice_oauth as O

FORM_MAX = 8_192
BODY_MAX = 64_000

# THEIR OWN BUCKETS, NOT THE CALCULATOR'S. These routes once shared the public
# calculator's limiter, whose GLOBAL ceiling anybody on the internet can fill
# from many addresses -- and a spoken "turn the heater off" would then be a
# 429. So an authenticated request is counted against its LINK, which only
# that person's assistant can spend, and only a FAILED authentication is
# counted against the client address that tried it -- and only failures are
# ever refused by it. The token exchange has a per-client bucket of its own. The per-person write budget and its OFF
# exemption still apply inside voice.execute().
WINDOW_S = 60
LINK_RATE = 120          # one person's assistant: discovery, state, commands
FAIL_RATE = 20           # bad tokens from one address
TOKEN_RATE = 20          # code and refresh exchanges from one address
_by_link = collections.OrderedDict()
_fails = collections.OrderedDict()
_tokens = collections.OrderedDict()


def _take(buckets, key, limit):
    S = _server()
    with S._rate_lock:
        return S._bucket_ok(buckets, key, limit, WINDOW_S, time.time())



def _server():
    from . import server
    return server


def _off(h):
    return h._json(404, {"error": "no such endpoint"})


def _form(h):
    """The urlencoded body as {name: first value}, or None after refusing."""
    n, bad = h.content_length(FORM_MAX)
    if bad:
        h._json(bad[0], {"error": bad[1]})
        return None
    raw = h.read_body(n, deadline_s=10) if n else b""
    if raw is None:
        h._json(400, {"error": "could not read the request"})
        return None
    try:
        q = urllib.parse.parse_qs(raw.decode("utf-8"), keep_blank_values=True,
                                  max_num_fields=32)
    except (UnicodeDecodeError, ValueError):
        h._json(400, {"error": "the form could not be read"})
        return None
    return {k: v[0] for k, v in q.items() if v}


def _page(h, code, title, body_html, form_action=None):
    """A small page of our own: no script, one hashed style, its own policy."""
    doc = ("<!DOCTYPE html><html lang=\"en\"><head><meta charset=\"utf-8\">"
           "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">"
           f"<title>{html.escape(title)}</title><style>{_STYLE}</style></head>"
           f"<body><main><h1>{html.escape(title)}</h1>{body_html}</main></body></html>")
    raw = doc.encode()
    csp = HDR.csp_for_text(doc)
    if form_action:
        # The form posts to us and we redirect to the platform; a browser holds
        # the redirect to the page's form-action too, so its origin is named.
        csp = csp.replace("form-action 'none'", f"form-action 'self' {form_action}")
    h._csp_override = csp
    h.send_response(code)
    h.send_header("Content-Type", "text/html; charset=utf-8")
    h.send_header("Content-Length", str(len(raw)))
    h.send_header(HDR.CACHE_HEADER, HDR.NO_STORE)
    h.end_headers()
    if not h._head_only:
        h.wfile.write(raw)


_STYLE = ("body{font:16px/1.5 system-ui,sans-serif;margin:0;padding:24px;"
          "background:#f6f8fa;color:#1b1f24}main{max-width:32rem;margin:auto}"
          "ul{padding-left:1.2rem}button{font:inherit;padding:.6rem 1.2rem;"
          "margin:.3rem .5rem .3rem 0;border-radius:6px;border:1px solid #57606a}"
          ".go{background:#1f6feb;color:#fff;border-color:#1f6feb}"
          ".warn{border-left:4px solid #bf8700;padding-left:.8rem}")


def _origin_of(uri):
    p = urllib.parse.urlsplit(uri)
    return f"{p.scheme}://{p.netloc}"


def _ctx(h, params):
    """The checked request, or None after answering with an error page."""
    ctx, why = O.authorize_request(params, config.load())
    if why:
        _page(h, 400, "This link cannot be made", f"<p>{html.escape(why)}.</p>")
        return None
    return ctx


def _signed_in(h):
    S = _server()
    if S.PUBLIC_HOST and not h.signed_in():
        h._json(401, {"error": "sign-in required"})
        return None
    ok, need, have = h.may(LINK, config.load())
    if not ok:
        h._json(403, {"error": f"this needs {need} access and you have {have}"})
        return None
    # A link speaks for a NAMED person (access.standing): not the console,
    # and not somebody the policy only admits by its default.
    if access.standing(h.whoami(), config.load()) is None:
        _page(h, 403, "This account cannot be linked",
              "<p>A voice assistant can only be linked by a person poolhound's "
              "access policy names, or who holds a role in it.</p>")
        return None
    return h.whoami()


LINK = "/oauth/link"
QUERY_MAX = 4_096        # Amazon's and Google's whole query, state included


def pack(query):
    """A query string as one base64url token: nothing in it to escape."""
    return base64.urlsafe_b64encode(query.encode()).rstrip(b"=").decode("ascii")


def unpack(token):
    """The query `pack` made, or None for anything else."""
    t = str(token or "")
    if not t or len(t) > QUERY_MAX * 2 or t.strip("ABCDEFGHIJKLMNOPQRSTUVWXYZ"
                                                   "abcdefghijklmnopqrstuvwxyz0123456789-_"):
        return None
    try:
        return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4)).decode("utf-8")
    except (binascii.Error, ValueError):
        return None


def authorize_get(h):
    """Amazon's or Google's request, carried to the consent page in one piece.

    Nothing is read, checked or kept here, and the target is a fixed path on
    this host, so this cannot be pointed anywhere else."""
    if not V.enabled(config.load()):
        return _off(h)
    query = urllib.parse.urlsplit(h.path).query
    if len(query) > QUERY_MAX:
        return _page(h, 400, "This link cannot be made",
                     "<p>The request from the voice assistant is too long.</p>")
    h.send_response(302)
    h.send_header("Location", f"{LINK}?p={pack(query)}")
    h.send_header(HDR.CACHE_HEADER, HDR.NO_STORE)
    h.send_header("Content-Length", "0")
    h.end_headers()
    return None


def link_get(h):
    cfg = config.load()
    if not V.enabled(cfg):
        return _off(h)
    who = _signed_in(h)
    if who is None:
        return None
    sent = urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query, max_num_fields=4)
    query = unpack((sent.get("p") or [""])[0])
    if query is None:
        return _page(h, 400, "This link cannot be made",
                     "<p>Start linking again from the Alexa or Google Home app.</p>")
    params = {k: v[0] for k, v in urllib.parse.parse_qs(query, max_num_fields=32).items()}
    ctx = _ctx(h, params)
    if ctx is None:
        return None
    level = access.role(who, cfg, h.roles())
    names = [e["name"] for e in V.endpoints(cfg)]
    heat = {"refuse": "Lighting a heater by voice is refused.",
            "pin": "Lighting a heater by voice needs the voice PIN.",
            "allow": "Lighting a heater by voice is ALLOWED, with no PIN."}[
        V.heater_on_policy(cfg, ctx["client"])]
    fields = "".join(f'<input type="hidden" name="{k}" value="{html.escape(v)}">'
                     for k, v in (("client_id", params.get("client_id", "")),
                                  ("redirect_uri", ctx["redirect_uri"]),
                                  ("state", ctx["state"]),
                                  ("response_type", "code"),
                                  ("nonce", O.consent_nonce(who, ctx))))
    body = (f"<p>Link <b>{html.escape(O.CLIENTS[ctx['client']])}</b> to poolhound as "
            f"<b>{html.escape(who)}</b> ({html.escape(level)} access).</p>"
            f"<p>It will be told about, and can switch:</p><ul>"
            + "".join(f"<li>{html.escape(n)}</li>" for n in names) + "</ul>"
            f"<p>{html.escape(heat)} Every spoken command is checked against your "
            "access each time, and recorded in the audit log as you.</p>"
            "<p class=\"warn\">Only continue if you started this yourself, from the "
            "Alexa or Google Home app. Anyone holding the account you link can "
            "speak to the pool.</p>"
            f"<form method=\"post\" action=\"{LINK}\">{fields}"
            "<button class=\"go\" name=\"decision\" value=\"allow\">Link</button>"
            "<button name=\"decision\" value=\"deny\">Cancel</button></form>")
    return _page(h, 200, "Link a voice assistant", body,
                 form_action=_origin_of(ctx["redirect_uri"]))


def link_post(h):
    cfg = config.load()
    if not V.enabled(cfg):
        return _off(h)
    # NOT origin_ok(): a form post under Referrer-Policy: no-referrer sends
    # `Origin: null`. A FOREIGN origin is still refused; the nonce does the rest.
    o = h.headers.get("Origin")
    if o not in (None, "null") and o not in _server().ALLOWED_ORIGINS:
        return h._json(403, {"error": "cross-origin request refused"})
    who = _signed_in(h)
    if who is None:
        return None
    form = _form(h)
    if form is None:
        return None
    ctx = _ctx(h, form)
    if ctx is None:
        return None
    if not O.nonce_ok(form.get("nonce"), who, ctx):
        return _page(h, 400, "This page has expired",
                     "<p>Start linking again from the Alexa or Google Home app.</p>")
    if form.get("decision") != "allow":
        target = O.with_query(ctx["redirect_uri"], error="access_denied", state=ctx["state"])
    else:
        code = O.issue_code(who, ctx)
        target = O.with_query(ctx["redirect_uri"], code=code, state=ctx["state"])
    h.send_response(303)
    h.send_header("Location", target)
    h.send_header(HDR.CACHE_HEADER, HDR.NO_STORE)
    h.send_header("Content-Length", "0")
    h.end_headers()
    return None


def token(h):
    cfg = config.load()
    if not V.enabled(cfg):
        return _off(h)
    if not _take(_tokens, h.client_key(), TOKEN_RATE):
        return h._json(429, {"error": "slow_down"})
    form = _form(h)
    if form is None:
        return None
    code, body = O.exchange(form, h.headers.get("Authorization"), cfg)
    return h._json(code, body)


def _json_in(h):
    data, refused = h._json_body(BODY_MAX)
    return data, refused


def alexa(h):
    cfg = config.load()
    if not V.enabled(cfg):
        return _off(h)
    ck = h.client_key()
    data, refused = _json_in(h)
    if data is None:
        return refused
    d = data.get("directive") if isinstance(data.get("directive"), dict) else {}
    # ONE ROUTE FOR BOTH HALVES OF THE SKILL: a custom-skill request (a
    # question) carries its token in `context`, a smart-home directive in
    # its scope.
    from . import voice_ask
    custom = voice_ask.is_custom(data)
    tok = voice_ask.token_of(data) if custom else voice_alexa.token_of(d)
    link, why = O.resolve(tok, "alexa", cfg)
    # A FAILURE IS THROTTLED, A GOOD TOKEN NEVER IS: Amazon's Lambdas share
    # egress addresses, so refusing an address outright would let somebody
    # else's failures shut this household's own relay out.
    if link is None:
        if not _take(_fails, ck, FAIL_RATE):
            return h._json(429, {"error": "slow down"})
    elif not _take(_by_link, link["id"], LINK_RATE):
        if custom:
            return h._json(200, voice_ask.say("Too many requests just now. "
                                              "Try again in a minute."))
        h_ = d.get("header") or {}
        return h._json(200, voice_alexa.error(
            "RATE_LIMIT_EXCEEDED", "too many requests from this link",
            h_.get("correlationToken"), (d.get("endpoint") or {}).get("endpointId")))
    return h._json(200, voice_alexa.handle(data, cfg, resolved=(link, why)))


def google(h):
    cfg = config.load()
    if not V.enabled(cfg):
        return _off(h)
    ck = h.client_key()
    got = h.headers.get("Authorization") or ""
    tok = got[7:].strip() if got.startswith("Bearer ") else ""
    # The token is looked up before the body is read: no Bearer, no read.
    link, _why = O.resolve(tok, "google", cfg)
    if link is None or not V.may_view(link["who"], cfg):
        if not _take(_fails, ck, FAIL_RATE):
            return h._json(429, {"error": "slow down"})
        return h._json(401, {"error": "invalid_token"})
    if not _take(_by_link, link["id"], LINK_RATE):
        return h._json(429, {"error": "slow down"})
    data, refused = _json_in(h)
    if data is None:
        return refused
    return h._json(200, voice_google.handle(data, link, cfg))


# THE ROUTE TABLES, read by server.Handler.do_GET and do_POST alone.
GET_ROUTES = {"/oauth/authorize": authorize_get, LINK: link_get}
POST_ROUTES = {
    LINK: link_post,
    "/oauth/token": token,
    "/api/voice/alexa": alexa,
    "/api/voice/google": google,
}
# Which of them a signed-in person reaches, and so the vhost must gate. The
# rest carry their own credential and must NOT be gated: Amazon and Google
# have no Entra session to present.
SIGNED_IN = (LINK,)
TOKEN_AUTHENTICATED = tuple(r for r in POST_ROUTES if r not in SIGNED_IN)
# Past the sign-in with no credential at all: the hand-off above, which only
# redirects to a SIGNED_IN route. It must not be gated -- that is the defect
# it exists to avoid.
HANDOFF = ("/oauth/authorize",)
PAST_SIGN_IN = TOKEN_AUTHENTICATED + HANDOFF

