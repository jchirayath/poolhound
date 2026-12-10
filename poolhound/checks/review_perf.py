"""The performance review: what is computed once, and what is not computed at all.

Each case states a BEHAVIOUR rather than a time. A wall-clock bound is a case
that passes on the machine it was written on and flakes everywhere else; "the
file was parsed once", "an append is seen on the next read" and "a pull that
added nothing renders nothing" are true or false wherever they run.

The loaders were the largest single cost: a two-build render parsed
samples.csv seventeen times and asked when() about eighty times per row, so a
year of samples took four seconds and five years took twenty and more memory
than the container is allowed. render.rows() now parses each file once per
process against the file's identity, and when() parses each distinct string
once. Both are caches, and a cache is only an optimisation while it can never
answer with something stale, so most of what is held here is invalidation.
"""

import contextlib, os, tempfile

from ..selftest import check


@contextlib.contextmanager
def _scratch_data():
    """render.DATA pointed at an empty directory for the length of a case."""
    from .. import render
    d = tempfile.mkdtemp()
    prev_env, prev_data = os.environ.get("POOLHOUND_DATA"), render.DATA
    os.environ["POOLHOUND_DATA"] = d
    render.DATA = d
    try:
        yield d
    finally:
        render.DATA = prev_data
        if prev_env is None:
            os.environ.pop("POOLHOUND_DATA", None)
        else:
            os.environ["POOLHOUND_DATA"] = prev_env


_COLS = ["ts", "pump", "pool_temp"]


def _write(path, rows, cols=_COLS):
    import csv
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=cols)
        w.writeheader()
        for r in rows:
            w.writerow(r)


def t_rows_parses_a_file_once_and_sees_every_append():
    from .. import render, locking, csvcache
    print("\n  rows() — parsed once per process, read fresh after any write")
    with _scratch_data() as d:
        p = os.path.join(d, "samples.csv")
        _write(p, [{"ts": "2026-11-01T10:00:00-0800", "pump": "1", "pool_temp": "70"}])
        before = csvcache.LOADS.get("samples.csv", 0)
        a, b = render.rows("samples.csv"), render.rows("samples.csv")
        check("two reads of an unchanged file parse it once",
              csvcache.LOADS.get("samples.csv", 0) - before, 1)
        check("and hand each caller its own list", a is b, False)
        check("of the same rows", a == b and len(a) == 1, True)

        locking.append_row(d, "samples", p, _COLS,
                           {"ts": "2026-11-01T10:15:00-0800", "pump": "0", "pool_temp": ""})
        c = render.rows("samples.csv")
        check("an append is seen on the very next read", len(c), 2)
        check("the earlier list a caller holds is not changed under it", len(a), 1)
        check("and it was read as an append, not a second whole parse",
              csvcache.LOADS.get("samples.csv", 0) - before, 1)

        # A rewrite to the SAME size — a corrected digit — is a different file.
        _write(p, [{"ts": "2026-11-01T10:00:00-0800", "pump": "1", "pool_temp": "71"},
                   {"ts": "2026-11-01T10:15:00-0800", "pump": "0", "pool_temp": ""}])
        e = render.rows("samples.csv")
        check("a same-size rewrite is read fresh", e[0].get("pool_temp") if e else None, "71")

        # An edit in the middle of a file that ALSO grew: the shape of an
        # append, and not one. The checksum over the old bytes is what tells.
        render.rows("samples.csv")
        with open(p, "r+b") as f:
            f.seek(len("ts,pump,pool_temp\r\n2026-11-01T10:00:00-0800,1,"))
            f.write(b"72")
            f.seek(0, 2)
            f.write(b"2026-11-01T10:30:00-0800,1,73\r\n")
        g = render.rows("samples.csv")
        check("an edit behind an append is not served from the old rows",
              [r.get("pool_temp") for r in g], ["72", "", "73"])

        os.remove(p)
        check("a file that has gone is no rows, not the last rows seen",
              render.rows("samples.csv"), [])


def t_rows_hands_out_rows_nobody_can_change():
    from .. import render
    print("\n  rows() — a shared row refuses to be changed")
    with _scratch_data() as d:
        _write(os.path.join(d, "samples.csv"),
               [{"ts": "2026-11-01T10:00:00-0800", "pump": "0", "pool_temp": "88"}])
        r = render.rows("samples.csv")[0]
        refused = []
        for name, poke in (("assignment", lambda: r.__setitem__("pool_temp", "")),
                           ("update", lambda: r.update(pool_temp="")),
                           ("pop", lambda: r.pop("pool_temp")),
                           ("setdefault", lambda: r.setdefault("x", "1"))):
            try:
                poke()
            except TypeError:
                refused.append(name)
        check("every way of changing a shared row is refused", refused,
              ["assignment", "update", "pop", "setdefault"])
        check("so the next reader still sees the file",
              render.rows("samples.csv")[0].get("pool_temp"), "88")
        mine = dict(r)
        mine["pool_temp"] = ""
        check("dict(row) is the caller's own, and changeable", mine["pool_temp"], "")
        import copy, json
        check("a copy is a plain dict", type(copy.copy(r)) is dict, True)
        check("and a row still serialises", json.loads(json.dumps(r))["pool_temp"], "88")


def t_rows_reads_like_dictreader():
    import csv, io
    from .. import render
    print("\n  rows() — the same rows csv.DictReader gives, ragged ones included")
    text = ("ts,pump,pool_temp\n"
            "2026-11-01T10:00:00-0800,1,70\n"
            "\n"
            "2026-11-01T10:15:00-0800,1\n"
            "2026-11-01T10:30:00-0800,1,72,stray,more\n")
    with _scratch_data() as d:
        with open(os.path.join(d, "samples.csv"), "w", newline="") as f:
            f.write(text)
        got = [dict(r) for r in render.rows("samples.csv")]
    want = list(csv.DictReader(io.StringIO(text)))
    check("blank, short and long rows all come back as DictReader gives them",
          got, want)


def t_a_new_correction_is_seen_by_a_cached_file():
    from .. import render, corrections
    print("\n  rows() — a correction landing after the read is applied at once")
    with _scratch_data() as d:
        _write(os.path.join(d, "readings.csv"),
               [{"measured": "2026-11-01T10:00:00Z", "free_cl": "9.9"},
                {"measured": "2026-11-02T10:00:00Z", "free_cl": "3.1"}],
               cols=["measured", "free_cl"])
        check("both readings before any correction", len(render.rows("readings.csv")), 2)
        _write(corrections.path(),
               [{"at": "2026-11-03T00:00:00-0800", "by": "test", "source": "readings",
                 "measured": "2026-11-01T10:00:00Z", "field": "", "action": "drop",
                 "value": "", "note": "fouled sample"}],
               cols=corrections.COLS)
        got = render.rows("readings.csv")
        check("the dropped reading is gone on the next read, with readings.csv unchanged",
              [r.get("free_cl") for r in got], ["3.1"])


def t_when_is_parsed_once_and_follows_the_zone():
    from .. import render
    from ..selftest import in_deploy_tz
    print("\n  when() — each string once, and never across a change of zone")
    s = "2026-11-01T18:00:00Z"
    with in_deploy_tz("UTC"):
        utc = render.when(s)
        check("a memoised answer is the same object the second time",
              render.when(s) is utc, True)
    # A fixed offset rather than the deployment's zone: this is about the memo
    # noticing a change, not about which zone the pool is in. POSIX writes
    # UTC-8 as GMT+8.
    with in_deploy_tz("Etc/GMT+8"):
        la = render.when(s)
    check("the same instant reads eight hours earlier in a zone eight hours behind",
          (utc - la).total_seconds() if utc and la else None, 8 * 3600.0)
    check("an unparseable string is absent", render.when("not a time"), None)
    check("and still absent when asked again", render.when("not a time"), None)


def t_health_works_out_the_newest_sample_once_per_sample():
    from .. import render, server, locking
    print("\n  /api/health — the panel's state found once per sample, not per poll")
    with _scratch_data() as d:
        p = os.path.join(d, "samples.csv")
        _write(p, [{"ts": "2026-11-01T10:00:00-0800", "pump": "1", "pool_temp": "70"},
                   {"ts": "2026-11-01T10:15:00-0800", "pump": "0", "pool_temp": ""}],
               cols=["ts", "pump", "pool_temp"])
        real, calls = render.newest, []

        def counting(rs, field="measured"):
            calls.append(field)
            return real(rs, field)
        render.newest = counting
        try:
            first = server.current_states()
            server.current_states()
            server.pending_devices()
            check("three polls with no new sample look for the newest once",
                  len(calls), 1)
            check("and report it", first.get("_ts"), "2026-11-01T10:15:00-0800")
            locking.append_row(d, "samples", p, ["ts", "pump", "pool_temp"],
                               {"ts": "2026-11-01T10:30:00-0800", "pump": "1",
                                "pool_temp": "71"})
            check("a new sample is the newest on the very next poll",
                  server.current_states().get("_ts"), "2026-11-01T10:30:00-0800")
        finally:
            render.newest = real


def t_the_switching_record_is_derived_once_per_version_of_its_files():
    from .. import switchlog
    print("\n  /api/commands — switching derived once per version of the files")
    samples = [{"ts": "2026-11-01T10:00:00-0800", "pool_light": "0"},
               {"ts": "2026-11-01T10:15:00-0800", "pool_light": "1"}]
    real, calls = switchlog.events, []

    def counting(*a, **k):
        calls.append(1)
        return real(*a, **k)
    switchlog.events = counting
    try:
        a = switchlog.activity(samples, (), (), None, events_key=("k", 1))
        b = switchlog.activity(samples, (), (), None, events_key=("k", 1))
        check("the same files twice derive the switching once", len(calls), 1)
        check("and answer the same", a == b, True)
        switchlog.activity(samples, (), (), None, events_key=("k", 2))
        check("a changed file derives it again", len(calls), 2)
        switchlog.activity(samples, (), (), None)
        switchlog.activity(samples, (), (), None)
        check("and with no key nothing is remembered", len(calls), 4)
    finally:
        switchlog.events = real


def t_only_locking_appends_to_a_file():
    """Every writer of a shared CSV appends through locking; nothing else opens "a".

    The ingest path was the last exception: a bare open(path, "a") beside a
    migrate_columns() of its own, under a comment explaining the rule it was
    breaking. The rule is a paragraph in CLAUDE.md and a paragraph is not a
    gate, so this reads the package for an append-mode open() outside
    locking.py.
    """
    import ast, glob
    from .. import config
    print("\n  appends — only locking.py opens a file for append")
    found = []
    for path in sorted(glob.glob(os.path.join(config.root(), "poolhound", "*.py"))):
        base = os.path.basename(path)
        if base == "locking.py" or base.startswith("checks_") or base == "selftest.py":
            continue
        tree = ast.parse(open(path, encoding="utf-8").read())
        for n in ast.walk(tree):
            if not (isinstance(n, ast.Call) and getattr(n.func, "id", None) == "open"):
                continue
            mode = n.args[1] if len(n.args) > 1 else next(
                (k.value for k in n.keywords if k.arg == "mode"), None)
            if isinstance(mode, ast.Constant) and isinstance(mode.value, str) \
                    and "a" in mode.value:
                found.append(f"{base}:{n.lineno}")
    check("no module but locking.py opens a file in append mode", found, [])


def t_an_ingested_sample_is_stored_once_through_locking():
    from .. import server, locking, aqualink
    print("\n  ingest — through locking.append_locked, and once")
    d = tempfile.mkdtemp()
    p = os.path.join(d, "samples.csv")
    calls = []
    real = locking.append_locked

    def counting(*a, **k):
        calls.append(a[0])
        return real(*a, **k)
    locking.append_locked = counting
    try:
        s = {"ts": "2026-11-01T10:00:00-0800", "pump": "1"}
        first = server._ingest_sample_locked(s, s["ts"], p, aqualink.COLS)
        again = server._ingest_sample_locked(s, s["ts"], p, aqualink.COLS)
    finally:
        locking.append_locked = real
    check("the sample is stored", (first[0] or {}).get("stored"), True)
    check("by locking.append_locked", calls, [p])
    check("and a retry of it is refused on the tail", (again[0] or {}).get("stored"), False)
    with open(p, newline="") as f:
        lines = f.read().splitlines()
    check("the file holds the header and one row", len(lines), 2)
    check("under the schema's header", lines[0].split(","), list(aqualink.COLS))


@contextlib.contextmanager
def _render_thread(fail=None):
    """renderer's thread running, with the render itself replaced by a counter.

    `fail` is a one-element list; while it holds a message, the stand-in
    render raises it. The thread is stopped afterwards, whatever happened: one
    left running would render into some later case's data directory.
    """
    from .. import renderer
    calls = []
    real = renderer._render_both

    def counting():
        calls.append(1)
        if fail and fail[0]:
            raise RuntimeError(fail[0])
    renderer._render_both = counting
    renderer.start()
    try:
        yield calls
    finally:
        renderer.stop()
        renderer._render_both = real


def t_writes_mark_the_pages_dirty_and_one_thread_renders_them():
    from .. import renderer
    print("\n  renders — off the request path, coalesced, on one thread")
    with _render_thread() as calls:
        gens = [renderer.request(urgent=True) for _ in range(5)]
        covered, err = renderer.wait(gens[-1])
        check("five writes in a burst are covered by a render", (covered, err), (True, None))
        check("and share it rather than rendering five times", len(calls) < 5, True)
        n = len(calls)

        # An agent sample right after a render waits for the interval.
        renderer.request(urgent=False)
        due = renderer._STATE["due"]
        check("a sample after a render is not rendered for the interval",
              due is not None and due - renderer._STATE["last_start"]
              >= renderer.SAMPLE_INTERVAL_S - 1, True)
        check("nothing has rendered for it yet", len(calls), n)
        check("and the pages say so", renderer.status()["pending"], True)

        # A person's write does not queue behind that interval.
        covered, err = renderer.flush()
        check("a person's write is rendered at once even with a sample pending",
              (covered, len(calls)), (True, n + 1))
        check("which covers the pending sample too", renderer.status()["pending"], False)


def t_a_render_nobody_waited_for_still_says_it_failed():
    import json
    from .. import renderer, runlog
    print("\n  renders — a failure on the thread is kept and said")
    fail = ["the disk is full"]
    with _scratch_data() as d:
        with _render_thread(fail=fail) as calls:
            covered, err = renderer.wait(renderer.request(urgent=True))
            check("a waiting write hears the failure",
                  (covered, "the disk is full" in (err or "")), (True, True))
            st = renderer.status()
            check("the failure is kept, with when", (st["failing"],
                  "the disk is full" in (st["last_error"] or ""),
                  bool(st["last_error_at"])), (True, True, True))
            got = [r for r in runlog.rows() if r.get("tool") == "render"]
            check("and written once to runs.csv as a failed render",
                  [r.get("outcome") for r in got], ["failed"])
            renderer.wait(renderer.request(urgent=True))
            check("a second failure in a row is not written again",
                  len([r for r in runlog.rows() if r.get("tool") == "render"]), 1)

            from .. import server
            body = _health_body(server)
            check("/api/health carries it to a signed-in caller",
                  ((body.get("render") or {}).get("failing"),
                   "the disk is full" in ((body.get("render") or {}).get("last_error") or "")),
                  (True, True))

            fail[0] = None
            covered, err = renderer.flush()
            check("a render that works again clears it", (err, renderer.status()["failing"]),
                  (None, False))
            check("and says so in runs.csv",
                  [r.get("outcome") for r in runlog.rows() if r.get("tool") == "render"][0],
                  "ok")
        check("the history it wrote is in the case's own data directory",
              os.path.exists(os.path.join(d, runlog.FILE)), True)
    del calls, json


def _health_body(S):
    import io, json
    from email.message import Message

    class Stub(S.Handler):
        def __init__(self):
            self.path, self.status = "/api/health", None
            self.rfile, self.wfile = io.BytesIO(b""), io.BytesIO()
            self.headers = Message()
            self.headers["Host"] = f"127.0.0.1:{S.PORT}"
            self.client_address, self.requestline = ("127.0.0.1", 0), "GET /api/health"
            self.request_version, self.command, self._head_only = "HTTP/1.1", "GET", False

        def send_response(self, code, *a):
            self.status = code

        def send_header(self, *a):
            pass

        def end_headers(self):
            pass

        def log_message(self, *a):
            pass
    h = Stub()
    h.do_GET()
    try:
        return json.loads(h.wfile.getvalue() or b"{}")
    except ValueError:
        return {}


def t_without_the_thread_a_write_renders_where_it_is():
    from .. import renderer
    print("\n  renders — anywhere but bin/serve, in place, as before")
    renderer.stop()
    calls, real = [], renderer._render_both
    renderer._render_both = lambda: calls.append(1)
    try:
        gen = renderer.request(urgent=False)
        check("a sample renders in the caller when no thread is running", len(calls), 1)
        check("and is covered when request() returns",
              renderer.wait(gen, timeout=0), (True, None))
    finally:
        renderer._render_both = real


def t_the_public_build_computes_nothing_for_home():
    from .. import render
    print("\n  public build — Home's strip, charts, power and tables are not computed")
    names = ("by_day", "now_strip", "energy", "data_table", "ranged_chart")
    calls = {n: 0 for n in names}
    real = {n: getattr(render, n) for n in names}

    def counted(n):
        def f(*a, **k):
            calls[n] += 1
            return real[n](*a, **k)
        return f
    site = tempfile.mkdtemp()
    prev_site = os.environ.get("POOLHOUND_SITE")
    with _scratch_data() as d:
        _write(os.path.join(d, "samples.csv"),
               [{"ts": "2026-11-01T10:00:00-0800", "pump": "1", "pool_temp": "70"}])
        os.environ["POOLHOUND_SITE"] = site
        for n in names:
            setattr(render, n, counted(n))
        try:
            render.build(public=True)
            pub = dict(calls)
            for n in names:
                calls[n] = 0
            render.build(public=False)
        finally:
            for n in names:
                setattr(render, n, real[n])
            if prev_site is None:
                os.environ.pop("POOLHOUND_SITE", None)
            else:
                os.environ["POOLHOUND_SITE"] = prev_site
            render.reload()
    check("a public render computes none of Home's strip, charts, power or tables",
          {n: c for n, c in pub.items() if c}, {})
    check("while the authenticated render still computes every one of them",
          sorted(n for n, c in calls.items() if not c), [])


COLLECTORS = ("bin/wg-collect", "bin/leslies", "bin/weather", "bin/updates")


def t_a_collector_renders_both_pages_and_only_after_a_change():
    """Each collector renders through render.build_all(), inside an `if`.

    The three of them called render.build() -- admin.html only -- after every
    run, including the runs that added nothing. Read from the scripts, since a
    collector cannot be run here without spending a vendor call.
    """
    import ast
    from .. import config, runlog
    from ..selftest import skipped
    print("\n  collectors — both pages, and only when the run changed something")
    for rel in COLLECTORS:
        path = os.path.join(config.root(), *rel.split("/"))
        if not os.path.exists(path):
            skipped(f"{rel} renders both pages only after a change", "not in this tree")
            continue
        tree = ast.parse(open(path, encoding="utf-8").read())
        parents = {}
        for n in ast.walk(tree):
            for c in ast.iter_child_nodes(n):
                parents[c] = n
        renders = [n for n in ast.walk(tree)
                   if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute)
                   and n.func.attr in ("build", "build_all")
                   and getattr(n.func.value, "id", None) == "render"]

        def guarded(n):
            while n in parents:
                n = parents[n]
                if isinstance(n, ast.If):
                    return True
            return False
        check(f"{rel} renders through render.build_all()",
              sorted({n.func.attr for n in renders}), ["build_all"])
        check(f"{rel} renders only under a condition on what the run changed",
              bool(renders) and all(guarded(n) for n in renders), True)
        # A TUPLE OF NAMES, NOT A STRING. `_files = ("leslies.csv")` is a str,
        # `*_files` splatted it into characters, the last of which joined to
        # the data directory itself, and the first production run of bin/leslies
        # died on IsADirectoryError with every gate green.
        files = [n.value for n in ast.walk(tree)
                 if isinstance(n, ast.Assign)
                 and any(getattr(t, "id", None) == "_files" for t in n.targets)]
        # bin/weather decides from its own added/revised count and has none.
        if "fingerprint(" in ast.unparse(tree):
            lit = ast.literal_eval(files[0]) if len(files) == 1 else None
            check(f"{rel} names the files it fingerprints as a tuple of file names",
                  isinstance(lit, tuple) and bool(lit)
                  and all(isinstance(x, str) and x.endswith(".csv") for x in lit), True)

    with _scratch_data() as d:
        before = runlog.fingerprint("readings.csv", "lab.csv")
        check("an absent file has no fingerprint", before, (None, None))
        _write(os.path.join(d, "lab.csv"), [{"measured": "x"}], cols=["measured"])
        check("a written file changes it", runlog.fingerprint("readings.csv", "lab.csv") != before, True)
        same = runlog.fingerprint("readings.csv", "lab.csv")
        _write(os.path.join(d, "lab.csv"), [{"measured": "x"}], cols=["measured"])
        check("a rewrite with the same content does not",
              runlog.fingerprint("readings.csv", "lab.csv"), same)
        try:
            runlog.fingerprint(*"leslies.csv")
            refused = False
        except ValueError:
            refused = True
        check("a file name splatted into characters is refused, not read as the directory",
              refused, True)


def _get(S, site, path, headers=None):
    """GET `path` through the real Handler against `site`: (status, headers, body)."""
    import io
    from email.message import Message

    class Stub(S.Handler):
        def __init__(self):
            self.path, self.directory = path, site
            self.rfile, self.wfile = io.BytesIO(b""), io.BytesIO()
            self.headers = Message()
            self.headers["Host"] = f"127.0.0.1:{S.PORT}"
            for k, v in (headers or {}).items():
                self.headers[k] = v
            self.client_address, self.requestline = ("127.0.0.1", 0), f"GET {path}"
            self.request_version, self.command, self._head_only = "HTTP/1.1", "GET", False
            self.close_connection = True

        def log_message(self, *a):
            pass
    h = Stub()
    h.do_GET()
    head, _, body = h.wfile.getvalue().partition(b"\r\n\r\n")
    lines = head.decode("latin-1").split("\r\n")
    code = int(lines[0].split()[1])
    hdrs = {}
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        hdrs.setdefault(k.strip().lower(), v.strip())
    return code, hdrs, body


def t_pages_revalidate_on_an_etag_and_the_private_one_is_never_shared():
    from .. import server as S, headers as HDR
    print("\n  caching — pages revalidate on an ETag; admin.html is private; images keep")
    site = tempfile.mkdtemp()
    page = ('<!doctype html><title>x</title><script>var a = 1;</script>')
    for name in ("index.html", "admin.html"):
        with open(os.path.join(site, name), "w", encoding="utf-8") as f:
            f.write(page)
    os.makedirs(os.path.join(site, "screenshots"))
    with open(os.path.join(site, "screenshots", "card.webp"), "wb") as f:
        f.write(b"RIFF\x00\x00\x00\x00WEBP")
    prev = S.PUBLIC_HOST
    S.PUBLIC_HOST = ""
    try:
        code, h, body = _get(S, site, "/")
        check("the public page is served with an ETag", (code, bool(h.get("etag"))), (200, True))
        check("and is revalidated on every use, by anybody",
              h.get("cache-control"), "no-cache")
        check("with the policy for the bytes it serves",
              h.get("content-security-policy"),
              HDR.csp_for_file(os.path.join(site, "index.html")))
        code, h2, body2 = _get(S, site, "/", {"If-None-Match": h.get("etag", "")})
        check("an unchanged page answers 304 with no body", (code, body2), (304, b""))
        check("still naming its tag and policy",
              (h2.get("etag") == h.get("etag"), bool(h2.get("content-security-policy"))),
              (True, True))

        with open(os.path.join(site, "index.html"), "w", encoding="utf-8") as f:
            f.write(page + "<!-- re-rendered -->")
        code, h3, _ = _get(S, site, "/", {"If-None-Match": h.get("etag", "")})
        check("a re-rendered page is served whole under a new tag",
              (code, h3.get("etag") != h.get("etag")), (200, True))

        code, h, _ = _get(S, site, "/admin.html")
        check("admin.html is never kept by a shared cache",
              (code, h.get("cache-control")), (200, "private, no-cache"))
        code, h, _ = _get(S, site, "/screenshots/card.webp")
        check("a landing image is kept for a day",
              (code, h.get("cache-control")), (200, "public, max-age=86400"))
        code, h, _ = _get(S, site, "/screenshots/missing.webp")
        check("a missing image is not remembered as missing",
              (code, h.get("cache-control")), (404, "no-store"))
    finally:
        S.PUBLIC_HOST = prev


def t_the_landing_cards_are_webp_and_nothing_older_is_left_beside_them():
    from .. import render, info
    from ..selftest import skipped
    print("\n  landing cards — WebP, named so, and the old PNGs gone from the site")
    check("every figure on the landing page is a card in the card format",
          [c for c, *_ in info.FIGURES if not c.endswith(render.CARD_EXT)], [])
    if not os.path.isdir(render.CARDS_SRC):
        skipped("the committed cards are all WebP", "docs/screenshots/cards is not here")
        return
    check("the committed cards are all in it",
          sorted(n for n in os.listdir(render.CARDS_SRC)
                 if not n.endswith(render.CARD_EXT)), [])
    site = tempfile.mkdtemp()
    prev = render.SITE
    render.SITE = site
    try:
        os.makedirs(os.path.join(site, render.CARDS_DIR))
        stale = os.path.join(site, render.CARDS_DIR, info.FIGURES[0][0].rsplit(".", 1)[0] + ".png")
        open(stale, "wb").close()
        render.copy_cards()
        check("copy_cards puts every card in the site",
              all(os.path.exists(os.path.join(site, render.CARDS_DIR, c))
                  for c, *_ in info.FIGURES), True)
        check("and removes the PNG a card used to be", os.path.exists(stale), False)
    finally:
        render.SITE = prev


def t_a_local_escaping_alias_is_a_copy_of_the_helper():
    from .. import seams
    print("\n  escaping — a function-local esc alias is a copy of markup.esc")
    root = tempfile.mkdtemp()
    os.makedirs(os.path.join(root, "poolhound"))
    for name, body in (("markup.py", "def esc(v):\n    return v\n"),
                       ("tab_a.py", "import html\n\ndef panel():\n    esc = html.escape\n"
                                    "    return esc('x')\n"),
                       ("tab_b.py", "def _esc(s):\n    return str(s)\n"),
                       ("tab_c.py", "from .markup import esc\n\ndef panel(x):\n"
                                    "    return esc(x) if x == 1 else ''\n")):
        with open(os.path.join(root, "poolhound", name), "w", encoding="utf-8") as f:
            f.write(body)
    got = [c for c in seams.copies(root) if c.startswith("escaping a value")]
    check("a local `esc = html.escape` is reported",
          any("tab_a.py" in c for c in got), True)
    check("and so is a module's own `_esc`", any("tab_b.py" in c for c in got), True)
    check("while importing the helper is not", any("tab_c.py" in c for c in got), False)


def t_the_page_template_is_a_file_read_whole():
    """render.TEMPLATE is poolhound/page/template.html, byte for byte.

    It was a 4,700-line string in render.py, where `\\n` in the page script
    had to be written `\\\\n`. The move wrote the file from the evaluated string;
    this holds that what render.py loads is the whole file, unchanged, and that
    the page did not grow back into the module.
    """
    from .. import render
    print("\n  the page template — a file, loaded whole")
    with open(render.TEMPLATE_PATH, encoding="utf-8", newline="") as f:
        disk = f.read()
    check("render.TEMPLATE is the template file, exactly", render.TEMPLATE == disk, True)
    check("and it is the page", disk.startswith("<!doctype html>") and
          disk.rstrip().endswith("</html>"), True)
    src = open(render.__file__, encoding="utf-8").read()
    check("render.py no longer carries the page itself",
          "<!doctype html>" in src or "var PAINT = (function ()" in src, False)


def _seams_detector():
    from .structure import t_no_fact_is_held_in_two_places
    return t_no_fact_is_held_in_two_places


def _register():
    from .structure import PROVES, _break_live_code, _break_source_file
    PROVES.extend([
        (t_only_locking_appends_to_a_file,
         lambda: _break_source_file("poolhound/audit.py",
                                    "    from . import csvcache\n",
                                    "    from . import csvcache\n"
                                    "    open(path(cfg), \"a\").close()\n"),
         "a bare append-mode open() outside locking.py"),
        (t_an_ingested_sample_is_stored_once_through_locking,
         lambda: _break_live_code("poolhound/server.py", "poolhound.server",
                                  "    if ts in seen:\n",
                                  "    if False:\n"),
         "a retried sample stored twice"),
        (t_writes_mark_the_pages_dirty_and_one_thread_renders_them,
         lambda: _break_live_code("poolhound/renderer.py", "poolhound.renderer",
                                  "            due = now if last is None else max(now, last + SAMPLE_INTERVAL_S)\n",
                                  "            due = now\n"),
         "an agent sample rendered at once, every time"),
        (t_a_render_nobody_waited_for_still_says_it_failed,
         lambda: _break_live_code("poolhound/renderer.py", "poolhound.renderer",
                                  "            _STATE[\"last_error\"], _STATE[\"last_error_at\"] = err, _now_iso()\n",
                                  "            pass\n"),
         "a failed render that leaves nothing behind"),
        (t_without_the_thread_a_write_renders_where_it_is,
         lambda: _break_live_code("poolhound/renderer.py", "poolhound.renderer",
                                  "        _run_once(gen)\n        return gen\n",
                                  "        return gen\n"),
         "a write outside bin/serve that never renders"),
        (t_the_public_build_computes_nothing_for_home,
         lambda: _break_live_code("poolhound/render.py", "poolhound.render",
                                  "    days     = [] if public else by_day(samples, chems, readings)\n",
                                  "    days     = by_day(samples, chems, readings)\n"),
         "the public build folding the whole history into days for a panel it cuts"),
        (t_a_collector_renders_both_pages_and_only_after_a_change,
         lambda: _break_source_file("bin/leslies",
                                    "if runlog.fingerprint(*_files) != _before:\n"
                                    "    try:\n"
                                    "        from poolhound import render\n"
                                    "        render.build_all()\n",
                                    "if True:\n"
                                    "    try:\n"
                                    "        from poolhound import render\n"
                                    "        render.build()\n"),
         "a collector that renders admin.html alone"),
        (t_a_collector_renders_both_pages_and_only_after_a_change,
         lambda: _break_source_file("bin/leslies",
                                    '_files = ("leslies.csv",)\n',
                                    '_files = ("leslies.csv")\n'),
         "a one-file list written as a bare string, splatted into characters"),
        (t_a_collector_renders_both_pages_and_only_after_a_change,
         lambda: _break_live_code("poolhound/runlog.py", "poolhound.runlog",
                                  "                or name.strip(\".\") == \"\" or \".\" not in name):\n",
                                  "                and False):\n"),
         "fingerprint reading '.' as the data directory"),
        (t_pages_revalidate_on_an_etag_and_the_private_one_is_never_shared,
         lambda: _break_live_code("poolhound/headers.py", "poolhound.headers",
                                  "    if is_page(p):\n        return PRIVATE_PAGE\n",
                                  "    if is_page(p):\n        return PUBLIC_PAGE\n"),
         "admin.html left for a shared cache to keep"),
        (t_pages_revalidate_on_an_etag_and_the_private_one_is_never_shared,
         lambda: _break_live_code("poolhound/server.py", "poolhound.server",
                                  "            ok = getattr(self, \"_status\", 200) in (200, 304)\n",
                                  "            ok = True\n"),
         "a 404 cached for a day because of its path"),
        (t_pages_revalidate_on_an_etag_and_the_private_one_is_never_shared,
         lambda: _break_live_code("poolhound/headers.py", "poolhound.headers",
                                  "    return f'\"{st.st_size:x}-{st.st_mtime_ns:x}\"'\n",
                                  "    return '\"page\"'\n"),
         "an ETag that does not change when the page does"),
        (t_the_landing_cards_are_webp_and_nothing_older_is_left_beside_them,
         lambda: _break_live_code("poolhound/render.py", "poolhound.render",
                                  "CARD_EXT = \".webp\"\n", "CARD_EXT = \".png\"\n"),
         "cards named in one format and copied in another"),
        (t_a_local_escaping_alias_is_a_copy_of_the_helper,
         lambda: _break_live_code("poolhound/seams.py", "poolhound.seams",
                                  "     r\"(?m)^[ \\t]*def _?esc\\s*\\(|^[ \\t]*_?esc\\s*=(?!=)\",\n",
                                  "     r\"(?m)^def esc\\s*\\(|^esc\\s*=\",\n"),
         "the escaping seam anchored at column 0 again"),
        (t_the_page_template_is_a_file_read_whole,
         lambda: _break_live_code("poolhound/render.py", "poolhound.render",
                                  "    TEMPLATE = _f.read()\n",
                                  "    TEMPLATE = _f.read()[:-1]\n"),
         "a template loaded short of the file"),
        # THE SEAMS GATE READS THE TEMPLATE. Every fact the browser holds is in
        # that file now; a gate that scanned only *.py would be as blind to it
        # as the one that blanked every triple-quoted string.
        (_seams_detector(),
         lambda: _break_source_file("poolhound/page/template.html",
                                    "<!doctype html>\n",
                                    "<!doctype html>\n<!-- #2a78d6 -->\n"),
         "a duplicated fact written into the page template"),
        (t_rows_parses_a_file_once_and_sees_every_append,
         lambda: _break_live_code("poolhound/csvcache.py", "poolhound.csvcache",
                                  "    if hit is not None and hit.ident == ident:\n",
                                  "    if False:\n"),
         "rows() parsing the file on every call"),
        (t_rows_parses_a_file_once_and_sees_every_append,
         lambda: _break_live_code("poolhound/csvcache.py", "poolhound.csvcache",
                                  "    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)\n",
                                  "    return (st.st_ino,)\n"),
         "rows() keyed on something an append does not change"),
        (t_rows_parses_a_file_once_and_sees_every_append,
         lambda: _break_live_code("poolhound/csvcache.py", "poolhound.csvcache",
                                  "            and zlib.crc32(data[:hit.size]) == hit.crc):\n",
                                  "            and True):\n"),
         "a grown file taken for an append without checking what it held"),
        (t_rows_hands_out_rows_nobody_can_change,
         lambda: _break_live_code("poolhound/csvcache.py", "poolhound.csvcache",
                                  "    __setitem__ = __delitem__ = _refuse\n",
                                  "    pass\n"),
         "a shared row that accepts assignment"),
        (t_rows_reads_like_dictreader,
         lambda: _break_live_code("poolhound/csvcache.py", "poolhound.csvcache",
                                  "            d[None] = vals[lf:]\n",
                                  "            pass\n"),
         "a long row's overflow dropped where DictReader keeps it"),
        (t_a_new_correction_is_seen_by_a_cached_file,
         lambda: _break_live_code("poolhound/render.py", "poolhound.render",
                                  "    key = (ident, _csvcache.identity(CORR.path()) if src else None)\n",
                                  "    key = (ident, None)\n"),
         "a cached file blind to corrections.csv"),
        (t_when_is_parsed_once_and_follows_the_zone,
         lambda: _break_live_code("poolhound/values.py", "poolhound.values",
                                  "    if time.tzname is not _WHEN_TZ:\n",
                                  "    if _WHEN_TZ is not None and False:\n"),
         "when()'s memo surviving a change of timezone"),
        (t_health_works_out_the_newest_sample_once_per_sample,
         lambda: _break_live_code("poolhound/render.py", "poolhound.render",
                                  "    if hit is not None and hit[0] == len(rs) and hit[1] is rs[0] and hit[2] is rs[-1]:\n",
                                  "    if False:\n"),
         "the newest sample worked out again on every poll"),
        (t_health_works_out_the_newest_sample_once_per_sample,
         lambda: _break_live_code("poolhound/render.py", "poolhound.render",
                                  "    if hit is not None and hit[0] == len(rs) and hit[1] is rs[0] and hit[2] is rs[-1]:\n",
                                  "    if hit is not None:\n"),
         "a newest sample that outlives the file it came from"),
        (t_the_switching_record_is_derived_once_per_version_of_its_files,
         lambda: _break_live_code("poolhound/switchlog.py", "poolhound.switchlog",
                                  "    if key is not None and hit is not None and hit[0] == key:\n",
                                  "    if hit is not None:\n"),
         "switching remembered across a change to the files it came from"),
    ])


_register()
