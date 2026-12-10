"""The server's exposed edges: public routes, bodies, secrets, budgets, exports.

Each case here is a finding from one review of server.py, pool_shape.py and
assistant.py, and each one was a real request that did the wrong thing: a
public calculator press that re-rendered both pages, a negative
Content-Length that stepped round every body cap, a non-ASCII token that
raised instead of being refused, a refresh list that ran a collector five
thousand times. Every case drives the code rather than reading it, and every
one has a breaker below that puts the defect back.
"""

import contextlib
import io
import json
import os
import struct
import tempfile
import threading
import time

from ..selftest import check, skipped


# ------------------------------------------------------------------ helpers
def _stub(S):
    """A request with no socket behind it, built on the CURRENT Handler.

    Built per call rather than once: a breaker reloads server.py, which makes
    a new Handler class, and a stub of the old one would test the old code.
    """
    from email.message import Message

    class Stub(S.Handler):
        def __init__(self, path, headers=None, body=b"", peer="127.0.0.1"):
            self.path, self.status = path, None
            self.rfile, self.wfile = io.BytesIO(body), io.BytesIO()
            self.headers = Message()
            for k, v in (headers or {}).items():
                self.headers[k] = v
            self.client_address, self.requestline = (peer, 0), f"POST {path}"
            self.request_version = "HTTP/1.1"
            self.command = "POST"

        def send_response(self, code, *a):
            self.status = code

        def send_header(self, *a):
            pass

        def end_headers(self):
            pass

        def log_message(self, *a):
            pass

        def body(self):
            try:
                return json.loads(self.wfile.getvalue() or b"{}")
            except ValueError:
                return {}
    return Stub


def _hdrs(S, body=b"", **over):
    h = {"Host": f"127.0.0.1:{S.PORT}", "Origin": f"http://127.0.0.1:{S.PORT}",
         S.TOKEN_HEADER: S.TOKEN, "Content-Type": "application/json",
         "Content-Length": str(len(body))}
    for k, v in over.items():
        k = k.replace("_", "-")
        if v is None:
            h.pop(k, None)
        else:
            h[k] = v
    return h


@contextlib.contextmanager
def _patched(obj, **attrs):
    real = {k: getattr(obj, k) for k in attrs}
    for k, v in attrs.items():
        setattr(obj, k, v)
    try:
        yield
    finally:
        for k, v in real.items():
            setattr(obj, k, v)


@contextlib.contextmanager
def _quiet():
    with contextlib.redirect_stderr(io.StringIO()):
        yield


# ------------------------------------------------------------------- cases
def t_a_public_calculator_press_renders_nothing():
    """An anonymous calculator press rebuilt both pages from every CSV.

    /api/pool-shape/compute fell through to the end of _dispatch_write, where
    every write re-renders: 30 a minute per client, from anybody, each one a
    full build of index.html and admin.html. /api/ask did the same for every
    question. Neither changes anything a page shows.
    """
    from .. import server as S, render
    print("\n  review — the calculator and the assistant answer without a render")
    renders = []
    Stub = _stub(S)
    body = json.dumps({"template": "rectangle", "length_ft": 30, "width_ft": 15,
                       "shallow_ft": 3.5, "deep_ft": 6}).encode()
    with _patched(render, build=lambda *a, **k: renders.append(1) or ("", 0)), \
            _patched(S, PUBLIC_HOST=""):
        S._public_by.clear()
        r = Stub("/api/pool-shape/compute",
                 _hdrs(S, body, **{"X-Poolhound-Token": None}), body)
        r.do_POST()
        check("the calculator answers 200", r.status, 200)
        check("with a volume", (r.body().get("gallons") or 0) > 0, True)
        check("and renders nothing", renders, [])

        from .. import assistant
        h = S.Handler.__new__(S.Handler)
        h.whoami = lambda: "alex@pool.example"
        h._json = lambda code, b: (code, b)
        with _patched(assistant, ask=lambda q, cfg=None: ("an answer", None)):
            code, b = h._dispatch_write("/api/ask", {"question": "ph?"}, {})
        check("a question answers 200", (code, b.get("answer")), (200, "an answer"))
        check("and renders nothing either", renders, [])
        S._public_by.clear()


def t_bodies_are_bounded_before_they_are_read():
    """The 60 MB read was bounded by nothing, and a minus sign beat every cap.

    The read now has its own bound -- a few uploads, a byte budget, a minimum
    rate -- taken before a byte is read, and the decode slot is taken only
    once the body is whole, so a slow upload never holds the tracer. And
    `int(Content-Length)` of -1 passed `n > limit` on every route, after which
    rfile.read(-1) reads to EOF.
    """
    from .. import server as S
    print("\n  review — uploads bounded before the read, decode slots after it")
    Stub = _stub(S)

    class Watched(io.BytesIO):
        reads = 0

        def read(self, *a):
            Watched.reads += 1
            return super().read(*a)

        def read1(self, *a):
            Watched.reads += 1
            return super().read1(*a)

    held = []
    while S._UPLOADS.acquire(blocking=False):
        held.append(1)
    try:
        r = Stub("/api/photo", _hdrs(S, b"x" * 10, **{"Content-Type": "image/jpeg"}))
        r.rfile = Watched(b"x" * 10)
        with _patched(S, PUBLIC_HOST=""):
            S._public_by.clear()
            r.do_POST()
        check("with every upload place busy the answer is 503", r.status, 503)
        check("and not one byte of the body was read", Watched.reads, 0)
    finally:
        for _ in held:
            S._UPLOADS.release()
        S._public_by.clear()

    with _patched(S, PUBLIC_HOST="", UPLOAD_BUDGET=5):
        Watched.reads = 0
        r = Stub("/api/photo", _hdrs(S, b"x" * 10, **{"Content-Type": "image/jpeg"}))
        r.rfile = Watched(b"x" * 10)
        S._public_by.clear()
        r.do_POST()
    check("a body over the upload byte budget is 503 before it is read",
          (r.status, Watched.reads), (503, 0))

    free_during_read = []

    class Peek(io.BytesIO):
        def read1(self, *a):
            got = [S._PHOTO_SLOTS.acquire(blocking=False) for _ in range(S.PHOTO_SLOTS)]
            free_during_read.append(all(got))
            for g in got:
                if g:
                    S._PHOTO_SLOTS.release()
            return super().read1(*a)
    data = _png(8, 8)
    with _patched(S, PUBLIC_HOST=""):
        r = Stub("/api/photo", _hdrs(S, data, **{"Content-Type": "image/png"}))
        r.rfile = Peek(data)
        S._public_by.clear()
        r.do_POST()
    check("every decode slot is free while the body is still arriving",
          bool(free_during_read) and all(free_during_read), True)
    check("and the whole photo is then decoded", r.status, 200)
    check("and the byte budget is given back", S._upload_bytes[0], 0)

    class Drip(io.BytesIO):
        def read1(self, n=-1):
            return super().read1(min(n, 1024))
    tick = [0.0]

    def clock():
        tick[0] += 1.0
        return tick[0]
    h = Stub("/api/photo")
    h.rfile = Drip(b"x" * 100_000)
    check("a body dripping under the minimum rate is dropped",
          h.read_body(100_000, 120, min_rate=S.UPLOAD_MIN_RATE, clock=clock), None)
    S._public_by.clear()

    reached = []
    with _patched(S, PUBLIC_HOST="",
                  log_chemical=lambda *a, **k: (reached.append(1), ({}, "tripwire"))[1]):
        S._writes.clear()
        body = b'{"chemical": "acid", "amount": 1, "unit": "floz"}'
        r = Stub("/api/chemical", _hdrs(S, body, Content_Length="-1"), body)
        r.do_POST()
        check("a negative Content-Length is refused", r.status, 400)
        check("and the write was never reached", reached, [])
        r = Stub("/api/photo", _hdrs(S, b"", Content_Length="-5"), b"")
        S._public_by.clear()
        r.do_POST()
        check("on the photo route too", r.status, 400)
        r = Stub("/api/chemical", _hdrs(S, body), body)
        r.do_POST()
        check("while an honest length still reaches the write", reached, [1])
    S._writes.clear()
    S._public_by.clear()


def _png(w, h):
    from PIL import Image
    b = io.BytesIO()
    Image.new("RGB", (w, h), (20, 90, 160)).save(b, "PNG")
    return b.getvalue()


def t_a_photo_the_header_parser_cannot_read_is_not_a_crash():
    """GIF, BMP and WebP were a 502 on the public calculator.

    image_size() returns (None, None) for every format but PNG and JPEG, and
    `wh[0] * wh[1]` on that raised TypeError out of the route. The route now
    also turns anything prepare_photo raises into a 400 that says nothing
    about the code.
    """
    from .. import pool_shape as ps, server as S
    print("\n  review — a format the header parser cannot read is a photo, not a 502")
    try:
        from PIL import Image
    except ImportError:
        skipped("photo formats image_size() cannot read", "no Pillow in this tree")
        return
    for fmt in ("GIF", "BMP", "WEBP"):
        b = io.BytesIO()
        try:
            Image.new("RGB", (64, 48), (1, 2, 3)).save(b, fmt)
        except Exception:                                   # noqa: BLE001
            continue
        try:
            got, err = ps.prepare_photo(b.getvalue())
            outcome = "answered" if (got or err) else "nothing"
        except Exception as e:                              # noqa: BLE001
            outcome = f"raised {type(e).__name__}"
        check(f"a {fmt} is answered, not raised", outcome, "answered")

    Stub = _stub(S)

    def boom(_raw):
        raise RuntimeError("internal detail nobody outside should see")
    data = _png(8, 8)
    with _patched(ps, prepare_photo_bounded=boom), _patched(S, PUBLIC_HOST=""), _quiet():
        S._public_by.clear()
        r = Stub("/api/photo", _hdrs(S, data, **{"Content-Type": "image/png"}), data)
        r.do_POST()
    check("anything the photo reader raises is a 400", r.status, 400)
    check("and the stranger is not told why", "internal detail" in json.dumps(r.body()),
          False)
    S._public_by.clear()


def t_the_pixel_ceiling_is_the_decoders_not_the_first_header():
    """A decoy frame header passed a large JPEG, and Pillow's real ceiling was 2x.

    image_size() returns the FIRST SOF it meets; a 16x16 decoy ahead of the
    real frame passed a 9000x8800 image. Pillow's own header -- what its
    decoder will use -- is now the authority. Pillow raises only above twice
    MAX_IMAGE_PIXELS, so that is set to half the ceiling. And the stdlib scan
    stops at the start of scan or after JPEG_SCAN_LIMIT bytes.
    """
    from .. import pool_shape as ps
    print("\n  review — the decoder's header decides, and the scan is bounded")
    try:
        from PIL import Image
    except ImportError:
        skipped("the decoder's header decides", "no Pillow in this tree")
        return
    b = io.BytesIO()
    Image.new("RGB", (600, 500), (10, 20, 30)).save(b, "JPEG")
    real = b.getvalue()
    decoy = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, 16, 16, 1) + b"\x01\x11\x00"
    lying = real[:2] + decoy + real[2:]
    check("the stdlib parser is fooled by the decoy (the premise)",
          ps.image_size(lying), (16, 16))
    with _patched(ps, MAX_PIXELS=100_000):
        got, err = ps.prepare_photo(lying)
        check("but the upload is refused on the real frame",
              (got is None, "pixels" in (err or "")), (True, True))
        check("and Pillow's own refusal is at the ceiling, not twice it",
              Image.MAX_IMAGE_PIXELS * 2, ps.MAX_PIXELS)

    calls = []
    real_size = ps.image_size
    png = _png(40, 30)

    def counting(d):
        if d is png:
            calls.append(1)
        return real_size(d)
    with _patched(ps, image_size=counting):
        ps.prepare_photo(png)
    check("the upload's header is parsed once, not three times", len(calls), 1)

    sof = b"\xff\xc0" + struct.pack(">HBHHB", 11, 8, 9000, 9000, 1) + b"\x01\x11\x00"
    far = b"\xff\xd8\xff" + b"\x00" * (ps.JPEG_SCAN_LIMIT + 16) + sof
    check("a frame header past the scan limit is not looked for",
          ps.image_size(far), (None, None))
    sos = b"\xff\xda\x00\x02"
    after_scan = b"\xff\xd8" + sos + sof
    check("nor one after the start of scan", ps.image_size(after_scan), (None, None))


def t_the_server_bounds_slow_clients_and_connections():
    """No socket timeout and no connection cap, with pids_limit 256 behind it.

    A client that opened a socket and said nothing held a thread for ever,
    and nothing stopped one client opening 256 of them. Handler.timeout bounds
    the first; the Server answers 503 past MAX_CONNECTIONS without a thread.
    """
    import socket
    import socketserver
    from .. import server as S
    print("\n  review — a socket timeout, and a connection cap that answers 503")
    check("every connection has a socket timeout",
          bool(S.Handler.timeout) and 0 < S.Handler.timeout <= 60, True)

    gate = threading.Event()

    class Hold(socketserver.BaseRequestHandler):
        def handle(self):
            gate.wait(5)

    with _patched(S, MAX_CONNECTIONS=1, RESERVED_CONNECTIONS=0):
        srv = S.Server(("127.0.0.1", 0), Hold)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    a = b = None
    try:
        a = socket.create_connection(srv.server_address, timeout=3)
        time.sleep(0.2)
        b = socket.create_connection(srv.server_address, timeout=3)
        try:
            got = b.recv(64)
        except OSError:
            got = b""
        check("the connection past the cap is told 503", got[:12], b"HTTP/1.1 503")
    finally:
        gate.set()
        for s in (a, b):
            if s:
                s.close()
        srv.shutdown()
        srv.server_close()


def t_slowloris_cannot_lock_out_the_agent():
    """Headers dripped a byte at a time held a slot for ever, and 64 of them
    held all of them -- including the place the Pi's agent connects to.

    The request line and headers have one deadline for all of them; and past
    the general cap a few reserved places admit only the agent with a valid
    Bearer, or a write with the session token.
    """
    import socket
    from .. import server as S
    print("\n  review — a stalled header is dropped; the agent still gets in")
    tok = "agent-token-for-the-test"
    seen = []
    with _patched(S, HEADER_DEADLINE_S=1, MAX_CONNECTIONS=1, RESERVED_CONNECTIONS=2,
                  agent_token=lambda: tok,
                  record_panel_change=lambda b, c: (seen.append(1), ({"ok": True}, None))[1]):
        srv = S.Server(("127.0.0.1", 0), S.Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        socks = []

        def conn():
            c = socket.create_connection(srv.server_address, timeout=5)
            socks.append(c)
            return c

        def ask(c, raw):
            c.sendall(raw)
            out = b""
            try:
                while True:
                    b = c.recv(4096)
                    if not b:
                        break
                    out += b
            except OSError:
                pass
            return out
        try:
            stall = conn()
            stall.sendall(b"GET / HTTP/1.0\r\nX-Slow: ")
            time.sleep(0.3)
            body = b"{}"
            agent = conn()
            got = ask(agent, b"POST /api/agent/note HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n"
                             b"Authorization: Bearer %s\r\nContent-Length: 2\r\n\r\n"
                      % (S.PORT, tok.encode()) + body)
            check("with the general pool held, the agent is still served",
                  got[:12], b"HTTP/1.0 200")
            anon = conn()
            got = ask(anon, b"GET /api/health HTTP/1.0\r\nHost: 127.0.0.1:%d\r\n\r\n"
                      % S.PORT)
            check("while an anonymous caller on a reserved place is told 503",
                  got[:12], b"HTTP/1.0 503")
            started = time.monotonic()
            try:
                stall.settimeout(5)
                gone = stall.recv(4096) == b""
            except OSError:
                gone = True
            check("and the stalled header is dropped by its deadline",
                  (gone, time.monotonic() - started < 4), (True, True))
        finally:
            for c in socks:
                c.close()
            srv.shutdown()
            srv.server_close()


def t_a_non_ascii_secret_is_refused_not_raised():
    """hmac.compare_digest raises TypeError on a non-ASCII str.

    The token, the Bearer and the proxy secret all arrive in headers the
    client writes, so one accented character took the request down with a
    traceback instead of a 403.
    """
    from .. import server as S
    print("\n  review — a non-ASCII secret is a refusal, not a traceback")
    Stub = _stub(S)
    body = b"{}"
    with _patched(S, PUBLIC_HOST=""):
        r = Stub("/api/chemical", _hdrs(S, body, **{S.TOKEN_HEADER: "töken"}), body)
        try:
            r.do_POST()
            got = r.status
        except Exception as e:                              # noqa: BLE001
            got = f"raised {type(e).__name__}"
        check("a non-ASCII session token is a 403", got, 403)
    with _patched(S, agent_token=lambda: "the-real-token"):
        r = Stub("/api/agent/sample", {"Authorization": "Bearer töken"})
        try:
            got = r.agent_ok()
        except Exception as e:                              # noqa: BLE001
            got = f"raised {type(e).__name__}"
        check("a non-ASCII Bearer is refused", got, (False, False))
    with _patched(S, PROXY_SECRET="s3cret"):
        r = Stub("/", {S.PROXY_AUTH_HEADER: "sécret",
                       "X-Forwarded-Email": "mallory@example.com"}, peer="10.0.0.9")
        try:
            got = r.whoami()
        except Exception as e:                              # noqa: BLE001
            got = f"raised {type(e).__name__}"
        check("a non-ASCII proxy secret leaves the caller anonymous", got, "anonymous")
    check("and the right secret still matches", S.same_secret("abc", "abc"), True)


def t_a_manual_refresh_runs_each_source_once_and_not_too_often():
    """["waterguru"] * 5000 ran the collector five thousand times.

    The vendor asks for one or two calls a day. The list is a set of choices
    now, and a manual pull waits min_manual_h after any pull of that source,
    read from runs.csv so a restart does not reset it.
    """
    import subprocess
    import unittest.mock as M
    from .. import server as S, audit, runlog
    print("\n  review — a refresh runs each source once, and not straight after another")
    ran = []

    def fake_run(argv, **k):
        ran.append(os.path.basename(argv[-1]))
        return subprocess.CompletedProcess(argv, 0, "done\n", "")
    with M.patch("subprocess.run", fake_run), \
            _patched(audit, record=lambda *a, **k: None), \
            _patched(runlog, rows=lambda cfg=None: []):
        got, err = S.refresh_sources({"sources": ["waterguru"] * 50 + ["nope", 7]}, {})
    check("fifty copies of one source run it once", ran, ["wg-collect"])
    check("and the unknown names are not run", err, None)

    import datetime as dt
    now = dt.datetime(2026, 11, 13, 12, 0, tzinfo=dt.timezone.utc)

    def run(mins_ago, outcome="ok", tool="wg-collect"):
        at = (now - dt.timedelta(minutes=mins_ago)).strftime("%Y-%m-%dT%H:%M:%S%z")
        return {"at": at, "tool": tool, "outcome": outcome}
    check("a pull 30 minutes after the last is refused",
          bool(S.refresh_too_soon("waterguru", [run(30)], now)), True)
    check("one five hours after is allowed",
          S.refresh_too_soon("waterguru", [run(300)], now), None)
    check("a skipped tick spent nothing and does not count",
          S.refresh_too_soon("waterguru", [run(5, "skipped"), run(600)], now), None)
    check("another source's pull does not count",
          S.refresh_too_soon("waterguru", [run(5, tool="leslies")], now), None)


def t_the_assistant_key_goes_only_where_it_should():
    """base_url took plain http to any host, and urllib follows redirects.

    The key is a Bearer header on every request, and urllib keeps it across a
    redirect -- so one setting, or one redirect from a host that was fine
    yesterday, handed it to a stranger in clear text. And nothing bounded the
    size of the reply.
    """
    import http.server
    from .. import assistant as A, server as S
    print("\n  review — the assistant's key: https or the LAN, no redirects, bounded reply")
    check("plain http to an internet address is refused",
          bool(A.endpoint_problem("http://203.0.113.5/v1")), True)
    check("and to a name, without asking DNS",
          bool(A.endpoint_problem("http://api.example.com/v1", resolve=False)), True)
    check("https anywhere is fine",
          A.endpoint_problem("https://api.example.com/v1", resolve=False), None)
    check("http to this machine is fine",
          A.endpoint_problem("http://127.0.0.1:11434/v1"), None)
    check("and to the LAN",
          A.endpoint_problem("http://192.168.1.20:11434/v1"), None)
    check("but never the metadata endpoint, private as ipaddress calls it",
          bool(A.endpoint_problem("http://169.254.169.254/v1")), True)
    check("Settings refuses what ask() would refuse",
          S._ai_url("http://203.0.113.5/v1"), None)
    # A PARSER DIFFERENTIAL: judged by the prefix before '%', connected to
    # the whole name. Each must be refused, not waved through as private.
    for odd in ("http://10.0.0.1%25.evil.example.com/",
                "http://10.0.0.1%.evil.example.com/",
                "http://[fe80::1%25eth0]/",
                "http://%31%30.0.0.1/"):
        check(f"{odd} does not pass as local",
              bool(A.endpoint_problem(odd, resolve=False)), True)
    check("while a bracketed LAN IPv6 literal does",
          A.endpoint_problem("http://[fd00::5]:11434/v1", resolve=False), None)

    seen = []

    class Far(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            seen.append(self.headers.get("Authorization"))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()
        do_GET = do_POST

        def log_message(self, *a):
            pass
    far = http.server.HTTPServer(("127.0.0.1", 0), Far)
    big = b'{"choices": [' + b" " * (A.REPLY_MAX + 10) + b"]}"

    class Near(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            if self.path.startswith("/redirect"):
                self.send_response(302)
                self.send_header("Location", "http://127.0.0.1:%d/x" % far.server_port)
                self.send_header("Content-Length", "0")
                self.end_headers()
            else:
                self.send_response(200)
                self.send_header("Content-Length", str(len(big)))
                self.end_headers()
                self.wfile.write(big)

        def log_message(self, *a):
            pass
    near = http.server.HTTPServer(("127.0.0.1", 0), Near)
    for s in (far, near):
        s.handle_error = lambda *a: None
        threading.Thread(target=s.serve_forever, daemon=True).start()
    import urllib.request
    import urllib.error

    def post(path):
        req = urllib.request.Request(
            "http://127.0.0.1:%d%s" % (near.server_port, path), data=b"{}",
            method="POST", headers={"Authorization": "Bearer sk-test"})
        try:
            A._post(req, 5)
            return "answered"
        except urllib.error.HTTPError as e:
            return e.code
        except ValueError as e:
            return str(e)
    try:
        check("a redirect is not followed", post("/redirect"), 302)
        check("so the key never reached the other address", seen, [])
        check("and a reply over the cap is refused", post("/big"), "reply too large")
    finally:
        for s in (far, near):
            s.shutdown()
            s.server_close()


def t_the_question_budget_is_taken_atomically():
    """Check, then spend several lines later: N questions at once all passed.

    ask() read budget_left() and called _spend() after building the request,
    so concurrent questions with one left in the hour each saw one left.
    """
    from .. import assistant as A, vault
    print("\n  review — the assistant's budget is reserved, not checked then spent")
    real_asked, real_loaded = list(A._asked), A._LOADED
    answers = []
    try:
        now = __import__("datetime").datetime.now().timestamp()
        A._asked[:] = [now] * (A.ASK_LIMIT - 1)
        A._LOADED = True

        def slow_context():
            time.sleep(0.05)
            return "context"
        ok = json.dumps({"choices": [{"message": {"content": "fine"}}]}).encode()
        cfg = {"ai": {"base_url": "https://api.example.com/v1"}}
        with _patched(A, _save=lambda: None, context=slow_context,
                      _post=lambda req, d: ok), \
                _patched(vault, credentials_for=lambda s: ("", "sk-test", "test")):
            go = threading.Barrier(6)

            def one():
                go.wait()
                answers.append(A.ask("is the pH fine?", cfg)[0])
            ts = [threading.Thread(target=one) for _ in range(6)]
            for t in ts:
                t.start()
            for t in ts:
                t.join(10)
        check("six questions with one left in the hour: one is answered",
              sum(1 for a in answers if a == "fine"), 1)
    finally:
        A._asked[:] = real_asked
        A._LOADED = real_loaded


def t_a_public_failure_tells_a_stranger_nothing():
    """{"template": [1]} posted to the calculator returned the TypeError's text.

    The gated routes answer a 500 with the exception, because their reader is
    the operator. The two public routes are read by anybody.
    """
    from .. import server as S
    print("\n  review — a public route's 500 is generic; the detail goes to the log")
    Stub = _stub(S)
    with _patched(S, PUBLIC_HOST=""):
        S._public_by.clear()
        body = b'{"template": [1]}'
        r = Stub("/api/pool-shape/compute", _hdrs(S, body), body)
        r.do_POST()
        check("an unhashable design is an ordinary refusal",
              (r.status, "TypeError" in json.dumps(r.body())), (400, False))

        def boom(data, cfg):
            raise TypeError("unhashable type: 'list' at line 1096")
        with _patched(S, compute_pool_shape=boom), _quiet():
            r = Stub("/api/pool-shape/compute", _hdrs(S, body), body)
            r.do_POST()
        text = json.dumps(r.body())
        check("an unexpected failure on a public route is a 500",
              r.status, 500)
        check("that does not repeat the exception",
              ("TypeError" in text, "line 1096" in text), (False, False))
        S._public_by.clear()


def t_rate_limits_are_per_client_and_never_hold_an_off():
    """One global bucket: one noisy caller took the calculator from everybody.

    And one tab spinning on writes took the write budget from the household --
    including the request that switches a heater OFF.
    """
    from .. import server as S
    print("\n  review — rate limits per client and per person; an OFF is never held")
    S._public_by.clear()
    S._public_hits.clear()
    S._writes.clear()
    try:
        got = [S.public_rate_ok("198.51.100.1") for _ in range(S.PUBLIC_RATE + 1)]
        check("one client is held to its own bucket", got[-1], False)
        check("and another client is not held with it",
              S.public_rate_ok("198.51.100.2"), True)
        for _ in range(S.RATE_LIMIT):
            S.rate_ok("alex@pool.example")
        check("one person's writes are held", S.rate_ok("alex@pool.example"), False)
        check("and another person's are not", S.rate_ok("sam@pool.example"), True)
        off = {"action": "set", "device": "Pool_Heater", "value": 0}
        check("a heater OFF is exempt from the write budget",
              S.exempt_from_write_limit("/api/control", off), True)
        check("an ON is not",
              S.exempt_from_write_limit("/api/control", dict(off, value=1)), False)

        Stub = _stub(S)
        reached = []
        with _patched(S, PUBLIC_HOST="",
                      command=lambda d, c, w: (reached.append(d.get("value")),
                                               ({"ok": True}, None))[1]):
            from .. import render
            with _patched(render, build=lambda *a, **k: ("", 0)):
                for _ in range(S.RATE_LIMIT + 1):
                    S.rate_ok("local")
                body = json.dumps(off).encode()
                r = Stub("/api/control", _hdrs(S, body), body)
                r.do_POST()
        check("with the budget spent, the OFF still reaches the panel",
              (r.status, reached), (200, [0]))

        with _patched(S, PUBLIC_HOST="pool.example.com", PROXY_SECRET=""):
            r = Stub("/", {"X-Forwarded-For": "203.0.113.9, 198.51.100.7"},
                     peer="172.18.0.2")
            check("behind the proxy the client is the right-most forwarded address",
                  r.client_key(), "198.51.100.7")
        with _patched(S, PUBLIC_HOST="pool.example.com", PROXY_SECRET="s3cret"):
            r = Stub("/", {"X-Forwarded-For": "198.51.100.7"}, peer="172.18.0.2")
            check("and a forwarded address without the proxy secret is not believed",
                  r.client_key(), "172.18.0.2")
        # TUNNEL MODE: Caddy forwards "<visitor>, <cloudflared>" for the
        # tunnel and one entry for any other peer (edge-tunnel.caddyfile).
        hop = {"X-Poolhound-Proxy-Auth": "s3cret"}
        with _patched(S, PUBLIC_HOST="pool.example.com", PROXY_SECRET="s3cret",
                      TUNNEL_CLIENT_HOP=False):
            r = Stub("/", dict(hop, **{"X-Forwarded-For": "203.0.113.9, 172.31.253.3"}),
                     peer="172.18.0.2")
            check("outside tunnel mode the right-most address is still the client",
                  r.client_key(), "172.31.253.3")
        with _patched(S, PUBLIC_HOST="pool.example.com", PROXY_SECRET="s3cret",
                      TUNNEL_CLIENT_HOP=True):
            r = Stub("/", dict(hop, **{"X-Forwarded-For": "203.0.113.9, 172.31.253.3"}),
                     peer="172.18.0.2")
            check("in tunnel mode the visitor is the left of the two, not cloudflared",
                  r.client_key(), "203.0.113.9")
            r = Stub("/", dict(hop, **{"X-Forwarded-For": "6.6.6.6, 203.0.113.9, 172.31.253.3"}),
                     peer="172.18.0.2")
            check("and any other shape keeps the right-most rule",
                  r.client_key(), "172.31.253.3")
            r = Stub("/", {"X-Forwarded-For": "203.0.113.9, 172.31.253.3"}, peer="172.18.0.2")
            check("and without the proxy secret nothing forwarded is believed",
                  r.client_key(), "172.18.0.2")
    finally:
        S._public_by.clear()
        S._public_hits.clear()
        S._writes.clear()


def t_an_anonymous_agent_request_costs_no_credential_lookup():
    """agent_ok() asked Key Vault before it looked for a Bearer header.

    So every scanner hitting an agent route cost a vault round trip, and a
    failing vault is not negatively cached.
    """
    from .. import server as S
    print("\n  review — no Bearer, no credential lookup")
    Stub = _stub(S)
    asked = []
    with _patched(S, agent_token=lambda: (asked.append(1), "tok")[1]):
        got = Stub("/api/agent/sample", {}).agent_ok()
        check("no Authorization header is refused", got, (False, False))
        check("without asking the credential store", asked, [])
        got = Stub("/api/agent/sample", {"Authorization": "Bearer tok"}).agent_ok()
        check("while the right Bearer is still accepted", got, (True, False))


def t_the_pod_route_takes_only_its_own_token():
    """GET /api/agent/pod answers the pod read token, and nothing else.

    It is the one agent route another household system holds a key to, so the
    agent's token must not open it and its token must not open anything else.
    And the parser reads the device's battery and signal from a saved pull.
    """
    import tempfile
    from .. import server as S
    print("\n  review — the pod route takes only its own token")
    Stub = _stub(S)
    host = {"Host": f"127.0.0.1:{S.PORT}"}
    answer = {"pulled": "2026-11-21T14:00", "pods": []}
    asked = []
    with _patched(S.vault, pod_read_token=lambda: (asked.append(1), "pod-tok")[1]), \
            _patched(S, agent_token=lambda: "agent-tok", pod_status=lambda: answer):
        r = Stub("/api/agent/pod", host)
        r.do_GET()
        check("no Bearer is a 401", r.status, 401)
        check("without asking the credential store", asked, [])
        r = Stub("/api/agent/pod", {**host, "Authorization": "Bearer agent-tok"})
        r.do_GET()
        check("the agent's token does not open it", r.status, 401)
        r = Stub("/api/agent/pod", {**host, "Authorization": "Bearer pod-tok"})
        r.do_GET()
        check("its own token does", (r.status, r.body()), (200, answer))
        got = Stub("/api/agent/sample", {"Authorization": "Bearer pod-tok"}).agent_ok()
        check("and it is no agent token", got, (False, False))
    with _patched(S.vault, pod_read_token=lambda: None):
        r = Stub("/api/agent/pod", {**host, "Authorization": "Bearer "})
        r.do_GET()
        check("an empty Bearer is a 401", r.status, 401)
        r = Stub("/api/agent/pod", {**host, "Authorization": "Bearer anything"})
        r.do_GET()
        check("no token configured means closed", r.status, 401)

    with tempfile.TemporaryDirectory() as d:
        check("no pull saved is None", S.pod_status(d), None)
        os.makedirs(os.path.join(d, "raw"))
        old = {"waterBodies": [{"name": "Home", "pods": [{"pod": {"podId": 1},
               "refillables": [{"type": "BATT", "pctLeft": 21.0}]}]}]}
        new = {"waterBodies": [{"name": "Home", "pods": [{
            "podId": 7,
            "pod": {"podId": 7, "wifiId": "AABBCCDDEEFF",
                    "lastCxnTime": "2026-11-21T22:46:29.308Z"},
            "refillables": [{"type": "LAB", "pctLeft": 14.0},
                            {"type": "BATT", "status": "GREEN", "pctLeft": 99.0,
                             "timeLeftText": "6 months left"}],
            "rssiInfo": {"rssi": -67, "desc": "Fair",
                         "rssiTime": "2026-11-21T22:41:40.786Z"}}]}]}
        for name, body in (("wg-20261120-0900.json", old), ("wg-20261121-1400.json", new)):
            with open(os.path.join(d, "raw", name), "w") as f:
                json.dump(body, f)
        got = S.pod_status(d)
        check("the newest pull is read", got["pulled"], "2026-11-21T14:00")
        check("with the battery, not the cassette",
              (got["pods"][0]["battery_pct"], got["pods"][0]["battery_status"]),
              (99.0, "GREEN"))
        check("and the signal, MAC and last connection",
              (got["pods"][0]["rssi"], got["pods"][0]["mac"], got["pods"][0]["last_connected"]),
              (-67, "AABBCCDDEEFF", "2026-11-21T22:46:29.308Z"))
        with open(os.path.join(d, "raw", "wg-20261122-0900.json"), "w") as f:
            f.write("{truncated")
        check("a pull that will not parse is None, not a traceback", S.pod_status(d), None)


def t_a_saved_pool_shape_keeps_only_what_a_shape_has():
    """save_pool_shape stored dict(data): any key, any type, any size.

    pool_shape.json is read back into the private page, so it holds what the
    tracer and the stock-design form send, typed, and nothing else.
    """
    from .. import server as S, pool_shape, audit, shape_api
    print("\n  review — a saved pool shape keeps only the fields a shape has")
    stored = []
    data = {"template": "rectangle", "length_ft": 30, "width_ft": 15,
            "shallow_ft": 3.5, "deep_ft": 6, "preview_gallons": 15000,
            "evil": "</script><script>alert(1)</script>",
            "spa": {"points": [[0, 0], [6, 0], [6, 6], [0, 6]], "depth_ft": 3.5,
                    "unit_feet": True, "note": "x" * 100000}}
    with _patched(pool_shape, save=lambda rec, cfg=None: stored.append(rec)), \
            _patched(audit, record=lambda *a, **k: None), \
            _patched(shape_api, edit_toml=lambda *a, **k: None):
        got, err = S.save_pool_shape(data, {"_source": "/nonexistent", "pool": {}})
    check("the save succeeds", err, None)
    rec = stored[0] if stored else {}
    check("an unknown key is not stored", "evil" in rec, False)
    check("nor an unknown key inside the spa", "note" in (rec.get("spa") or {}), False)
    check("nor the preview, which is about the request",
          "preview_gallons" in rec, False)
    check("while the shape itself is", (rec.get("template"), rec.get("length_ft")),
          ("rectangle", 30))
    check("a boolean is not a dimension",
          S.clean_shape({"length_ft": True}).get("length_ft"), None)


def t_an_export_cannot_carry_a_formula():
    """A note of =HYPERLINK(...) opened in a spreadsheet as a live formula.

    The exports are CSVs people open in Excel and Sheets, and several columns
    hold text somebody else chose. A leading apostrophe makes it text.
    """
    from .. import server as S, config
    print("\n  review — an exported CSV cell cannot be a formula")
    d = tempfile.mkdtemp()
    with open(os.path.join(d, "chemicals.csv"), "w", encoding="utf-8") as f:
        f.write('at,note,amount\n2026-11-01,"=HYPERLINK(""https://evil.example.com"")",1\n'
                '2026-11-02,@SUM(1),-0.5\n2026-11-03,plain,2\n')
    with _patched(config, data_dir=lambda cfg=None: d):
        blob = S.export_one("chemicals.csv", {})
    import csv
    rows = list(csv.reader(io.StringIO(blob.decode())))
    check("an = cell is text", rows[1][1].startswith("'="), True)
    check("so is an @ cell", rows[2][1], "'@SUM(1)")
    check("and a plain one is untouched", rows[3][1], "plain")
    check("the header and dates come through", (rows[0], rows[3][0]),
          (["at", "note", "amount"], "2026-11-03"))


def t_health_tells_a_stranger_no_version():
    """Anonymous /api/health returned the exact version and proxy_auth.

    The build to look an advisory up against, and whether identity is
    believed on network position alone -- a description of the weakness,
    handed to whoever asked. The public page reads neither.
    """
    from .. import server as S
    print("\n  review — /api/health keeps the version and proxy_auth for a person")
    Stub = _stub(S)
    with _patched(S, PUBLIC_HOST="pool.example.com"):
        r = Stub("/api/health", {"Host": f"127.0.0.1:{S.PORT}"}, peer="172.18.0.2")
        r.command = "GET"
        r.do_GET()
        b = r.body()
        check("an anonymous caller is answered", (r.status, b.get("ok")), (200, True))
        check("without the version, start time or proxy_auth",
              sorted(k for k in ("version", "started", "proxy_auth") if k in b), [])
    with _patched(S, PUBLIC_HOST=""):
        r = Stub("/api/health", {"Host": f"127.0.0.1:{S.PORT}"})
        r.command = "GET"
        with _quiet():
            r.do_GET()
        b = r.body()
        check("the owner still gets them",
              all(k in b for k in ("version", "started", "proxy_auth")), True)


def t_the_vhost_bounds_request_bodies():
    """Caddy carried any body to poolhound; poolhound refused it only on arrival.

    A chunked body or one with no length reaches the server regardless of its
    own cap. The vhost bounds /api/photo at the size the server accepts and
    everything else at a size no form needs.
    """
    import re
    from .. import config, server as S
    print("\n  review — the vhost bounds request bodies at the edge")
    p = os.path.join(config.root(), "deploy", "poolhound.caddy")
    if not os.path.exists(p):
        skipped("the vhost bounds request bodies", "deploy/ is not in this tree")
        return
    txt = open(p, encoding="utf-8").read()
    photo = re.search(r"request_body @photo_body \{\s*max_size (\d+)MiB", txt)
    rest = re.search(r"@small_body not path /api/photo\s*\n\s*request_body @small_body "
                     r"\{\s*max_size (\d+)MiB", txt)
    check("the photo route is bounded at the size the server takes",
          int(photo.group(1)) * 1024 * 1024 if photo else None, S.PHOTO_MAX_BYTES)
    check("and every other route at a small size",
          bool(rest) and int(rest.group(1)) <= 1, True)


# ----------------------------------------------------------------- breakers
def _live(rel, mod, needle, replacement):
    from .structure import _break_live_code
    return lambda: _break_live_code(rel, mod, needle, replacement)


def t_every_file_the_site_serves_has_a_named_type():
    """The landing page's cards went out as application/octet-stream, beside
    `nosniff`, for as long as they had been WebP: the image runs Python 3.12,
    whose `mimetypes` has no .webp, and a workstation on 3.13 or later has one
    -- so every gate here answered image/webp. Asked as a host with NO type
    database, the only answer that is the image's on every machine."""
    import mimetypes
    from unittest import mock
    from .. import render, server as S
    h = S.Handler.__new__(S.Handler)
    served = ["index.html", "admin.html"] + (
        sorted(os.listdir(render.CARDS_SRC)) if os.path.isdir(render.CARDS_SRC) else [])
    blank = lambda *a, **k: (None, None)
    # Both lookups: 3.12 asks guess_type, 3.13 and later guess_file_type.
    with contextlib.ExitStack() as stack:
        for name in ("guess_type", "guess_file_type"):
            if hasattr(mimetypes, name):
                stack.enter_context(mock.patch.object(mimetypes, name, blank))
        got = {os.path.splitext(f)[1]: h.guess_type("/" + f) for f in served}
    check("every file the site serves has a type of its own, on any host",
          sorted(e for e, t in got.items() if t == "application/octet-stream"), [])
    check("and a card is an image", got.get(".webp"), "image/webp")


def _srv(needle, replacement):
    return _live("poolhound/server.py", "poolhound.server", needle, replacement)


def _reads(needle, replacement):
    return _live("poolhound/routes_read.py", "poolhound.routes_read", needle, replacement)


def _writes(needle, replacement):
    return _live("poolhound/routes_write.py", "poolhound.routes_write", needle, replacement)


def _ps(needle, replacement):
    return _live("poolhound/pool_shape.py", "poolhound.pool_shape", needle, replacement)


def _ai(needle, replacement):
    return _live("poolhound/assistant.py", "poolhound.assistant", needle, replacement)


def _register():
    from .structure import PROVES, _break_source_file
    PROVES.extend([
        (t_every_file_the_site_serves_has_a_named_type,
         _srv('".html": "text/html", ".webp": "image/webp",', '".html": "text/html",'),
         "every landing-page card served as application/octet-stream by Python 3.12"),
        # The defect itself, not a symptom of it: the calculator moved from
        # the table of routes that answer for themselves to the table whose
        # routes fall through to the re-render.
        (t_a_public_calculator_press_renders_nothing,
         _writes('ANSWERS = {\n    "/api/pool-shape/compute": pool_shape_compute,\n',
                 'WRITES["/api/pool-shape/compute"] = (\n'
                 '    lambda h, data, cfg: _server().compute_pool_shape(data, cfg))\n'
                 'ANSWERS = {\n'),
         "the public calculator re-rendering both pages on every press"),
        (t_bodies_are_bounded_before_they_are_read,
         _srv("        if not _UPLOADS.acquire(blocking=False):\n",
              "        if not (_UPLOADS.acquire(blocking=False) or True):\n"),
         "a photo body read with no upload place held"),
        (t_bodies_are_bounded_before_they_are_read,
         _srv("        if not _UPLOADS.acquire(blocking=False):\n",
              "        if not _PHOTO_SLOTS.acquire(blocking=False) or "
              "not _UPLOADS.acquire(blocking=False):\n"),
         "a decode slot held while the body is still arriving"),
        (t_bodies_are_bounded_before_they_are_read,
         _srv("            if min_rate and now - start > grace_s and got / (now - start) < min_rate:\n",
              "            if False:\n"),
         "an upload allowed to drip at any rate"),
        (t_slowloris_cannot_lock_out_the_agent,
         _srv("        _header_due[conn] = time.monotonic() + HEADER_DEADLINE_S\n",
              "        pass\n"),
         "headers allowed to drip for ever"),
        (t_slowloris_cannot_lock_out_the_agent,
         _srv("        elif self._reserve.acquire(blocking=False):\n",
              "        elif False:\n"),
         "no place kept for the agent when the pool is full"),
        (t_bodies_are_bounded_before_they_are_read,
         _srv('        if not re.fullmatch(r"\\d{1,12}", raw):\n',
              '        if not re.fullmatch(r"-?\\d{1,12}", raw):\n'),
         "a negative Content-Length accepted again"),
        (t_a_photo_the_header_parser_cannot_read_is_not_a_crash,
         _ps("    if not wh or wh[0] is None or wh[1] is None:\n        return None\n"
             "    if wh[0] * wh[1] <= ceiling:\n",
             "    if wh[0] * wh[1] <= ceiling:\n"),
         "(None, None) multiplied out of the header parser"),
        (t_the_pixel_ceiling_is_the_decoders_not_the_first_header,
         _ps("    if _PILImage is None:\n        return image_size(data), None\n",
             "    if True:\n        return image_size(data), None\n"),
         "the first frame header believed over the decoder's"),
        (t_the_pixel_ceiling_is_the_decoders_not_the_first_header,
         _ps("            end = min(len(data), JPEG_SCAN_LIMIT)\n",
             "            end = len(data)\n"),
         "an unbounded scan for a frame header"),
        (t_the_server_bounds_slow_clients_and_connections,
         _srv("                request.sendall(_BUSY)\n", "                pass\n"),
         "a connection past the cap dropped without an answer"),
        (t_the_server_bounds_slow_clients_and_connections,
         _srv("Handler.timeout = 30\n", "Handler.timeout = None\n"),
         "a connection with no socket timeout"),
        (t_a_non_ascii_secret_is_refused_not_raised,
         _srv("        return same_secret(self.headers.get(TOKEN_HEADER, \"\"), TOKEN)\n",
              "        return hmac.compare_digest(self.headers.get(TOKEN_HEADER, \"\"), TOKEN)\n"),
         "a non-ASCII token raising out of compare_digest"),
        (t_a_manual_refresh_runs_each_source_once_and_not_too_often,
         _srv("    want = sorted({w for w in want if isinstance(w, str) and w in REFRESHABLE})\n",
              "    want = [w for w in want if w in REFRESHABLE]\n"),
         "a refresh list that runs a source once per copy"),
        (t_rate_limits_are_per_client_and_never_hold_an_off,
         _srv("            if TUNNEL_CLIENT_HOP and len(xff) == 2 and xff[0] and xff[1]:\n",
              "            if TUNNEL_CLIENT_HOP and len(xff) >= 1 and xff[0]:\n"),
         "a forwarded address left of the proxy's own believed in any shape"),
        (t_rate_limits_are_per_client_and_never_hold_an_off,
         _srv("            if TUNNEL_CLIENT_HOP and len(xff) == 2 and xff[0] and xff[1]:\n",
              "            if False:\n"),
         "every tunnel visitor counted as the one cloudflared"),
        (t_a_manual_refresh_runs_each_source_once_and_not_too_often,
         _srv('        if 0 <= age_h < spec["min_manual_h"]:\n', "        if False:\n"),
         "a manual pull straight after another"),
        (t_the_assistant_key_goes_only_where_it_should,
         _ai('    if u.scheme == "https":\n        return None\n\n    def _inside(a):\n',
             '    if True:\n        return None\n\n    def _inside(a):\n'),
         "the key sent over plain http to anywhere"),
        (t_the_assistant_key_goes_only_where_it_should,
         _ai("    opener = urllib.request.build_opener(_NoRedirect)\n",
             "    opener = urllib.request.build_opener()\n"),
         "the key followed across a redirect"),
        (t_the_assistant_key_goes_only_where_it_should,
         _ai("            if len(buf) > REPLY_MAX:\n", "            if False:\n"),
         "an unbounded provider reply"),
        (t_the_assistant_key_goes_only_where_it_should,
         _ai("        if urllib.parse.unquote(host) != host or not _HOSTNAME.fullmatch(host):\n"
             "            return (\"the endpoint's host must be a plain name or address \"\n"
             "                    \"(letters, digits, dots and hyphens)\")\n"
             "        addr = host\n",
             "        addr = host.split(\"%\")[0]\n"),
         "a host judged by its prefix before a '%'"),
        (t_the_question_budget_is_taken_atomically,
         _ai("    if not reserve():\n", "    _spend()\n    if False:\n"),
         "the budget checked, then spent later"),
        (t_a_public_failure_tells_a_stranger_nothing,
         _srv("            if public_route:\n                traceback.print_exc()\n",
              "            if False:\n                traceback.print_exc()\n"),
         "exception text handed to an anonymous caller"),
        (t_rate_limits_are_per_client_and_never_hold_an_off,
         _srv("        if not _bucket_ok(_public_by, client, PUBLIC_RATE, PUBLIC_WINDOW_S, now):\n",
              "        if not _bucket_ok(_public_by, \"-\", PUBLIC_RATE, PUBLIC_WINDOW_S, now):\n"),
         "one public bucket for the whole internet"),
        (t_rate_limits_are_per_client_and_never_hold_an_off,
         _srv('    return (route == "/api/control" and isinstance(data, dict)\n'
              '            and (CMD.is_off(data) or data.get("action") == "scene_stop"))\n',
              "    return False\n"),
         "a heater OFF held back by the write budget"),
        (t_an_anonymous_agent_request_costs_no_credential_lookup,
         _srv('        got = (self.headers.get("Authorization") or "")\n'
              '        if not got.startswith("Bearer ") or not got[7:].strip():\n',
              '        agent_token()\n'
              '        got = (self.headers.get("Authorization") or "")\n'
              '        if not got.startswith("Bearer ") or not got[7:].strip():\n'),
         "a credential lookup for a request with no Bearer"),
        (t_the_pod_route_takes_only_its_own_token,
         _srv("        return bool(want) and same_secret(got[7:].strip(), want)\n",
              "        return bool(want) and (same_secret(got[7:].strip(), want)\n"
              "                               or same_secret(got[7:].strip(), agent_token() or \"\"))\n"),
         "the agent's token opening the pod route"),
        (t_the_pod_route_takes_only_its_own_token,
         _srv('                         if isinstance(x, dict) and x.get("type") == "BATT"), {})\n',
              '                         if isinstance(x, dict)), {})\n'),
         "the cassette read as the battery"),
        (t_a_saved_pool_shape_keeps_only_what_a_shape_has,
         _live("poolhound/shape_api.py", "poolhound.shape_api",
               "    data = clean_shape(data)\n    err = _validate_shape(data)\n"
              "    if err:\n        return None, err\n    result, err = pool_shape.compute(data)\n",
              "    err = _validate_shape(data)\n"
              "    if err:\n        return None, err\n    result, err = pool_shape.compute(data)\n"),
         "a pool shape stored verbatim"),
        (t_an_export_cannot_carry_a_formula,
         _live("poolhound/export.py", "poolhound.export",
               "    return \"'\" + s if s.startswith(_FORMULA_LEAD) else s\n", "    return s\n"),
         "an exported cell a spreadsheet would run"),
        (t_health_tells_a_stranger_no_version,
         _reads('    body = {"ok": True, "api": 1,\n',
                '    body = {"ok": True, "api": 1, "version": ver,\n'),
         "the version handed to an anonymous caller"),
        (t_the_vhost_bounds_request_bodies,
         lambda: _break_source_file("deploy/poolhound.caddy",
                                    "\t\t\tmax_size 1MiB\n", "\t\t\tmax_size 100MiB\n"),
         "a vhost that carries any body through"),
    ])


_register()
