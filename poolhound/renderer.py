"""Rendering off the request path: one thread in the serving process, coalescing.

WHY THERE IS A THREAD
  Every stored agent sample and every write used to run BOTH builds inside the
  request that caused them. A sample arrives every fifteen minutes or sooner,
  a render of a year of history took seconds, and the render lock serialised
  them, so the agent's push waited on a page nobody was looking at and two
  writes in a row rendered twice. A page is a picture of the CSVs, and a
  picture only has to be taken after the last change, not after each one.

  So a write marks the pages dirty and one thread renders them:

    * after a PERSON's write, at once -- URGENT_DELAY_S, long enough to fold a
      burst of writes into one render. The request then waits for that render
      (up to WAIT_S) before it answers, because the page reloads on the answer
      and a reload onto the previous render presents stale content as
      confirmation. The owner's natural response to that is to enter the dose
      again. Waiting on the thread is not rendering in the request: two writes
      at once share one render, and an agent sample never waits at all.
    * after an AGENT sample, at most every SAMPLE_INTERVAL_S. Nobody is
      watching for it; the live state on the page comes from /api/health.

A FAILED RENDER MUST NOT VANISH
  The thread keeps the last error and when it happened, and the time of the
  last render that worked; /api/health hands those to a signed-in caller, a
  waiting write reports the error to the person who made it, and a change from
  working to failing (and back) is written to runs.csv as a `render` attempt,
  where the Collection tab grades it. Nothing about it is baked into a page:
  a render can happen in a different process from the one serving.

ONLY THE SERVING PROCESS HAS THE THREAD
  bin/serve calls start(). Anywhere else -- a test calling the server's
  functions in-process, a CLI -- nothing has started it, and a request renders
  in the caller exactly as it always did. That keeps a lingering background
  render from landing in some later test's data directory, and keeps cron's
  `bin/render` and `docker compose exec ... render` what they were: separate
  processes taking the same render lock.
"""

import threading, time, sys

URGENT_DELAY_S = 0.3
SAMPLE_INTERVAL_S = 300.0
WAIT_S = 30.0

_cv = threading.Condition()
_STATE = {
    "thread": None,
    "wanted": 0,            # newest generation asked for
    "done": 0,              # newest generation a FINISHED render covered
    "due": None,            # monotonic time the next render may start
    "last_start": None,     # monotonic start of the last render
    "running": False,
    "renders": 0,
    "last_ok_at": None,     # wall clock, ISO
    "last_error": None,
    "last_error_at": None,
    "failing": False,
    "stopping": False,
    "result": {},           # generation -> error string or None, recent only
}


def _now_iso():
    import datetime as dt
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def _render_both():
    """Both builds, public first, the way bin/render does it."""
    from . import render
    render.build_all()


def started():
    t = _STATE["thread"]
    return bool(t and t.is_alive())


def start():
    """Start the render thread. bin/serve only; idempotent."""
    with _cv:
        if started():
            return
        t = threading.Thread(target=_loop, name="poolhound-render", daemon=True)
        _STATE["thread"] = t
        t.start()


def stop(timeout=WAIT_S):
    """Stop the thread after any render in progress. For a test that started
    one: a thread left behind would render into some later case's data."""
    with _cv:
        t = _STATE["thread"]
        _STATE["stopping"] = True
        _cv.notify_all()
    if t:
        t.join(timeout)
    with _cv:
        _STATE["thread"] = None
        _STATE["stopping"] = False
        _STATE["due"] = None
        _STATE["done"] = _STATE["wanted"]


def request(urgent):
    """Mark the pages dirty. Returns the generation that a render must cover.

    Without the thread (not the serving process) the render happens here, now,
    as it always did, and the generation is already covered when this returns.
    """
    if not started():
        with _cv:
            _STATE["wanted"] += 1
            gen = _STATE["wanted"]
        _run_once(gen)
        return gen
    with _cv:
        _STATE["wanted"] += 1
        gen = _STATE["wanted"]
        now = time.monotonic()
        if urgent:
            due = now + URGENT_DELAY_S
        else:
            last = _STATE["last_start"]
            due = now if last is None else max(now, last + SAMPLE_INTERVAL_S)
        if _STATE["due"] is None or due < _STATE["due"]:
            _STATE["due"] = due
        _cv.notify_all()
    return gen


def wait(gen, timeout=WAIT_S):
    """Wait until a finished render covers `gen`.

    Returns (covered, error): covered False means the timeout came first and
    the render is still to come; error is the covering render's failure, or
    None when it worked.
    """
    deadline = time.monotonic() + timeout
    with _cv:
        while _STATE["done"] < gen:
            left = deadline - time.monotonic()
            if left <= 0:
                return False, None
            _cv.wait(left)
        res = _STATE["result"]
        # The render that covered gen is the first finished one at or above it.
        for g in sorted(res):
            if g >= gen:
                return True, res[g]
        return True, _STATE["last_error"] if _STATE["failing"] else None


def flush(timeout=WAIT_S):
    """Render now and wait for it: the explicit hook for a caller -- a test --
    that needs the pages current before it looks at them."""
    gen = request(urgent=True)
    if started():
        with _cv:
            _STATE["due"] = time.monotonic()
            _cv.notify_all()
    return wait(gen, timeout)


def status():
    """What /api/health reports about rendering, for a signed-in caller."""
    with _cv:
        return {"thread": started(), "pending": _STATE["done"] < _STATE["wanted"],
                "rendering": _STATE["running"], "renders": _STATE["renders"],
                "last_ok_at": _STATE["last_ok_at"],
                "last_error": _STATE["last_error"],
                "last_error_at": _STATE["last_error_at"],
                "failing": _STATE["failing"]}


def _loop():
    while True:
        with _cv:
            while True:
                if _STATE["stopping"]:
                    return
                due = _STATE["due"]
                if due is not None and _STATE["done"] < _STATE["wanted"]:
                    left = due - time.monotonic()
                    if left <= 0:
                        break
                    _cv.wait(left)
                else:
                    _cv.wait()
            target = _STATE["wanted"]
            _STATE["due"] = None
        _run_once(target)


def _run_once(target):
    """One render of both builds, covering every generation up to `target`."""
    with _cv:
        _STATE["running"] = True
        _STATE["last_start"] = time.monotonic()
    err = None
    try:
        _render_both()
    except Exception as e:                       # noqa: BLE001
        err = f"{type(e).__name__}: {e}"
        print(f"render: FAILED: {err}", file=sys.stderr, flush=True)
    # Recorded BEFORE the waiters are released, so whoever was waiting on this
    # render finds it on the record. Only by the serving process's thread: a
    # caller rendering in place -- a test, a CLI -- reports its error to
    # whoever called it, as it always did, and writes nothing to the history.
    with _cv:
        was_failing = _STATE["failing"]
    if started():
        if err and not was_failing:
            _record("failed", err)
        elif was_failing and not err:
            _record("ok", "rendering again after a failure")
    with _cv:
        _STATE["running"] = False
        _STATE["renders"] += 1
        if err:
            _STATE["last_error"], _STATE["last_error_at"] = err, _now_iso()
            _STATE["failing"] = True
        else:
            _STATE["last_ok_at"] = _now_iso()
            _STATE["failing"] = False
        res = _STATE["result"]
        res[target] = err
        for g in sorted(res)[:-16]:
            del res[g]
        _STATE["done"] = max(_STATE["done"], target)
        _cv.notify_all()


def _record(outcome, detail):
    """A change of state, to runs.csv, where the Collection tab grades it."""
    try:
        from . import runlog
        runlog.record("render", outcome, detail=detail, by="server")
    except Exception:                            # noqa: BLE001
        pass
