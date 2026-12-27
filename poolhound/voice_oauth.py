"""Account linking for the voice assistants: poolhound as their OAuth server.

WHY POOLHOUND ISSUES THE TOKENS ITSELF

Alexa and Google both link a person's Amazon or Google account to a service by
the OAuth 2.0 authorization-code grant: they open our authorize page in a
browser, the person approves, and they trade the code for tokens they present
on every voice command afterwards. Something has to be that authorization
server. Entra could be, but then every voice request would carry an Entra JWT
this server must validate (keys fetched, rotated, audience checked) and the
person behind it would still have to be mapped onto `access.py`. Issuing our
own tokens keeps the one fact that matters -- WHICH PERSON a voice command is
-- in the shape the rest of the product already understands: the person who
approved the link, as the proxy named them when they did. Entra still decides
who that is: /oauth/authorize sits behind the same sign-in as admin.html.

WHAT A TOKEN IS WORTH, AND WHAT IT IS NOT

A token names a LINK, and a link names a person. It carries no level: every
voice request asks `access.role()` again, with the roles that person last
presented (access.remembered), so removing somebody from the policy or the
directory withdraws their voice control the same way it withdraws their
schedules. Tokens are stored as SHA-256 digests only, so the file on the share
is not a list of working credentials; an access token lives an hour, and a
refresh token until the link is revoked (`python -m poolhound.voice_oauth`)
or LINK_DAYS after it was made, whichever is first.

Codes are held in memory for five minutes and are single use. A restart
between approving and the platform's exchange costs one retry of the link,
which is the platform's own button.
"""
import base64
import datetime as dt
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import time
import urllib.parse

from . import access, config, values

CLIENTS = {
    "alexa": "Amazon Alexa",
    "google": "Google Home",
}

# WHERE EACH PLATFORM SENDS THE PERSON BACK TO. Exact URIs, built from the one
# id each console shows, and nothing else is accepted: an authorize request
# whose redirect is not on this list is answered with an error page and never
# redirected, because a redirect we did not choose is where a code would leak.
_VENDOR = re.compile(r"[A-Za-z0-9_-]{1,64}")


def settings(cfg=None):
    v = (cfg if cfg is not None else config.load()).get("voice") or {}
    return v if isinstance(v, dict) else {}


def redirect_uris(client, cfg=None):
    """The exact redirect URIs `client` may use, or () when its id is unset."""
    s = settings(cfg)
    if client == "alexa":
        vid = str(s.get("alexa_vendor_id") or "").strip()
        if not _VENDOR.fullmatch(vid):
            return ()
        return tuple(f"https://{h}/api/skill/link/{vid}"
                     for h in ("pitangui.amazon.com", "layla.amazon.com",
                               "alexa.amazon.co.jp"))
    if client == "google":
        pid = str(s.get("google_project_id") or "").strip()
        if not _VENDOR.fullmatch(pid):
            return ()
        return tuple(f"https://{h}/r/{pid}"
                     for h in ("oauth-redirect.googleusercontent.com",
                               "oauth-redirect-sandbox.googleusercontent.com"))
    return ()


def client_credentials(client):
    """(client_id, client_secret) for `client`, or (None, None). Never printed."""
    from . import vault
    try:
        cid, secret, _src = vault.credentials_for(client)
    except Exception:                                   # noqa: BLE001
        return None, None
    return (cid, secret) if cid and secret else (None, None)


def client_for_id(client_id):
    """Which of CLIENTS has this client_id, or None."""
    for name in CLIENTS:
        cid, _ = client_credentials(name)
        if cid and hmac.compare_digest(str(client_id or ""), cid):
            return name
    return None


# ------------------------------------------------------------- the request
# Amazon's state is an opaque blob it reads back: 1,103 characters on the first
# real link, which a 512 cap refused as "too long". Neither platform documents a
# length; this is twice what Amazon was measured sending, and the whole query is
# still bounded separately by routes_voice.QUERY_MAX.
STATE_MAX = 2_048


def authorize_request(params, cfg=None):
    """Check an authorize request. (ctx, None) or (None, why).

    `ctx` carries what the consent page shows and the approval needs. A `why`
    means the person sees an error page and is NOT redirected anywhere.
    """
    if params.get("response_type") != "code":
        return None, "only the authorization-code grant is offered"
    client = client_for_id(params.get("client_id"))
    if client is None:
        return None, "that client id is not one poolhound knows"
    uri = str(params.get("redirect_uri") or "")
    if uri not in redirect_uris(client, cfg):
        return None, ("that return address is not the one configured for "
                      f"{CLIENTS[client]} in [voice]")
    state = str(params.get("state") or "")
    if len(state) > STATE_MAX:
        return None, "the state parameter is too long"
    return {"client": client, "redirect_uri": uri, "state": state}, None


def with_query(uri, **params):
    """`uri` with these query parameters appended."""
    q = urllib.parse.urlencode({k: v for k, v in params.items() if v not in (None, "")})
    return uri + ("&" if "?" in uri else "?") + q


# THE CONSENT FORM'S NONCE. Bound to the person, the client, the return
# address and the state, and signed with a key this process makes at start.
# It is the form's CSRF defence on its own: the page that carries it cannot be
# read cross-origin (no CORS, frame-ancestors 'none'), and the Origin header is
# no help here, because the vhost's Referrer-Policy: no-referrer makes a
# browser send `Origin: null` on a same-origin form post.
_NONCE_KEY = secrets.token_bytes(32)
NONCE_TTL_S = 600


def _mac(*parts):
    return hmac.new(_NONCE_KEY, "\x1f".join(parts).encode(), hashlib.sha256).hexdigest()


def consent_nonce(who, ctx, now=None):
    exp = str(int((now or time.time()) + NONCE_TTL_S))
    return exp + "." + _mac(who, ctx["client"], ctx["redirect_uri"], ctx["state"], exp)


def nonce_ok(nonce, who, ctx, now=None):
    exp, _, mac = str(nonce or "").partition(".")
    if not exp.isdigit() or int(exp) < (now or time.time()):
        return False
    return hmac.compare_digest(mac, _mac(who, ctx["client"], ctx["redirect_uri"],
                                         ctx["state"], exp))


# ------------------------------------------------------------- the codes
CODE_TTL_S = 300
CODES_MAX = 32
_CODES = {}
_CODES_LOCK = threading.Lock()


def _digest(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def issue_code(who, ctx, now=None):
    """A single-use code for `who`, valid CODE_TTL_S."""
    now = now or time.time()
    code = secrets.token_urlsafe(32)
    with _CODES_LOCK:
        for k in [k for k, v in _CODES.items() if v["exp"] < now]:
            del _CODES[k]
        while len(_CODES) >= CODES_MAX:                  # oldest first
            del _CODES[min(_CODES, key=lambda k: _CODES[k]["exp"])]
        _CODES[_digest(code)] = {"who": who, "client": ctx["client"],
                                 "redirect_uri": ctx["redirect_uri"],
                                 "exp": now + CODE_TTL_S}
    return code


def _take_code(code, now):
    with _CODES_LOCK:
        rec = _CODES.pop(_digest(code), None)           # single use, even when refused
    if rec is None or rec["exp"] < now:
        return None
    return rec


# ------------------------------------------------------------- the links
LINKS = "voice-links.json"
ACCESS_TTL_S = 3600
ACCESS_KEPT = 4

# HOW LONG A LINK LASTS, from the day it was approved. A refresh token that
# never ends is a credential that outlives whatever the person's standing was
# when they made it; this bounds it, and the platform then asks them to link
# again, through the sign-in. `[voice] link_days`, 1 to 365.
LINK_DAYS = 180


def link_days(cfg=None):
    try:
        n = int(settings(cfg).get("link_days") or LINK_DAYS)
    except (TypeError, ValueError):
        n = LINK_DAYS
    return min(max(n, 1), 365)


def _expired(link, now, cfg):
    try:
        made = values.when(str(link.get("created"))).timestamp()
    except (TypeError, ValueError, AttributeError):
        return True
    return now - made > link_days(cfg) * 86400 or made - now > 300


def _path(cfg):
    return os.path.join(config.data_dir(cfg), LINKS)


def _read(cfg):
    try:
        with open(_path(cfg)) as f:
            rec = json.load(f)
        links = rec.get("links") if isinstance(rec, dict) else None
        return links if isinstance(links, dict) else {}
    except (OSError, ValueError):
        return {}


def _write(cfg, change):
    """Read, change, write, under the lock. `change(links)` mutates and returns."""
    from . import locking
    data = config.data_dir(cfg)
    with locking.exclusive(data, "voice-links"):
        links = _read(cfg)
        out = change(links)
        locking.replace_atomically(
            _path(cfg), lambda f: json.dump({"links": links}, f, indent=1, sort_keys=True))
    return out


def _issue_access(link, now):
    token = secrets.token_urlsafe(32)
    keep = [a for a in (link.get("access") or []) if a[1] > now][-(ACCESS_KEPT - 1):]
    link["access"] = keep + [[_digest(token), now + ACCESS_TTL_S]]
    return token


def _token_answer(access, refresh=None):
    out = {"token_type": "Bearer", "access_token": access, "expires_in": ACCESS_TTL_S}
    if refresh:
        out["refresh_token"] = refresh
    return out


def _client_auth(form, basic):
    """The client a token request authenticates as, or None."""
    cid, secret = form.get("client_id"), form.get("client_secret")
    if basic and basic.startswith("Basic "):
        try:
            raw = base64.b64decode(basic[6:].strip(), validate=True).decode()
            u, _, p = raw.partition(":")
            cid, secret = urllib.parse.unquote_plus(u), urllib.parse.unquote_plus(p)
        except (ValueError, UnicodeDecodeError):
            return None
    client = client_for_id(cid)
    if client is None:
        return None
    _, want = client_credentials(client)
    return client if want and hmac.compare_digest(str(secret or ""), want) else None


def exchange(form, basic=None, cfg=None, now=None):
    """POST /oauth/token. (http status, JSON body), as RFC 6749 section 5 says."""
    now = now or time.time()
    client = _client_auth(form, basic)
    if client is None:
        return 401, {"error": "invalid_client"}
    grant = form.get("grant_type")
    if grant == "authorization_code":
        rec = _take_code(form.get("code") or "", now)
        if (rec is None or rec["client"] != client
                or rec["redirect_uri"] != (form.get("redirect_uri") or "")):
            return 400, {"error": "invalid_grant"}
        refresh = secrets.token_urlsafe(32)

        def link(links):
            # ONE LINK PER PERSON PER PLATFORM. Linking again replaces the old
            # one, so a re-link is not a second credential left standing.
            for k in [k for k, v in links.items()
                      if v.get("who") == rec["who"] and v.get("client") == client]:
                del links[k]
            lid = secrets.token_hex(8)
            new = {"who": rec["who"], "client": client,
                   "created": dt.datetime.fromtimestamp(now, dt.timezone.utc)
                                .isoformat(timespec="seconds"),
                   "agent_user": secrets.token_hex(16),
                   "refresh": _digest(refresh), "access": []}
            links[lid] = new
            return lid, _issue_access(new, now)
        lid, access = _write(cfg, link)
        from . import audit
        audit.record("voice.link", CLIENTS[client], f"linked (link {lid})",
                     by=rec["who"], cfg=cfg, id=lid)
        return 200, _token_answer(access, refresh)
    if grant == "refresh_token":
        want = _digest(form.get("refresh_token") or "")

        def refresh(links):
            for lid, v in links.items():
                if v.get("client") == client and hmac.compare_digest(v.get("refresh", ""), want):
                    if _expired(v, now, cfg):
                        return None             # past LINK_DAYS: link again
                    return _issue_access(v, now)
            return None
        access = _write(cfg, refresh)
        if access is None:
            return 400, {"error": "invalid_grant"}
        # The refresh token is NOT rotated. Neither platform needs it to be,
        # and one that is rotated and then lost to a timeout is a link the
        # person has to make again for no reason they can see.
        return 200, _token_answer(access)
    return 400, {"error": "unsupported_grant_type"}


def resolve(token, client, cfg=None, now=None):
    """(link, None) for a live access token of `client`, or (None, why).

    `why` is "expired" for a token we issued that has run out -- the platform
    refreshes on that answer -- and "invalid" for anything else.
    """
    now = now or time.time()
    if not token:
        return None, "invalid"
    want = _digest(token)
    for lid, v in _read(cfg).items():
        if v.get("client") != client:
            continue
        for h, exp in v.get("access") or []:
            if hmac.compare_digest(h, want):
                if _expired(v, now, cfg):
                    return None, "invalid"           # the link itself has ended
                if exp < now:
                    return None, "expired"
                return dict(v, id=lid), None
    return None, "invalid"


def revoke(link_id, cfg=None, by=None):
    """Drop one link. True if it existed."""
    def drop(links):
        return links.pop(str(link_id), None)
    gone = _write(cfg, drop)
    if gone:
        from . import audit
        audit.record("voice.unlink", CLIENTS.get(gone.get("client"), "?"),
                     f"link {link_id} revoked", by=by or gone.get("who"), cfg=cfg,
                     id=str(link_id))
    return bool(gone)


def listing(cfg=None):
    """Every link, without a single token digest."""
    return [{"id": k, "who": v.get("who"), "client": v.get("client"),
             "created": v.get("created")} for k, v in sorted(_read(cfg).items())]


def main(argv=None):
    """python -m poolhound.voice_oauth [list | revoke ID | revoke-all]"""
    import sys
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = argv[0] if argv else "list"
    if cmd == "list":
        rows = listing()
        for r in rows:
            print(f"{r['id']}  {CLIENTS.get(r['client'], r['client']):<14} "
                  f"{r['created']}  {r['who']}")
        print(f"{len(rows)} link(s)")
        return 0
    if cmd == "revoke" and len(argv) == 2:
        ok = revoke(argv[1], by=access.CONSOLE)
        print("revoked" if ok else "no such link")
        return 0 if ok else 1
    if cmd == "revoke-all":
        for r in listing():
            revoke(r["id"], by=access.CONSOLE)
        print("every link revoked")
        return 0
    print(main.__doc__)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
