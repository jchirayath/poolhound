"""The server's own memory, measured where it runs.

pool_shape.SERVER_SHARE is what the photo path budgets for the server process,
and the selftest holds the sum under compose's mem_limit. That figure was first
measured on a workstation with an empty data folder: true there, and nothing
said whether it was true on the server with the whole pool history in memory. This
reads the serving process's peak (VmHWM -- the most it has held since it
started) inside the container, so `bootstrap-server.sh --check` compares the
budget with a measurement taken on the server.

    python -m poolhound.memwatch         prints: <peak bytes> <SERVER_SHARE bytes>
    python -m poolhound.memwatch --why   when each new peak was set, and doing what

The peak is 0 when no serving process is found (or off Linux, with no /proc).

WHEN THE PEAK WAS SET, NOT ONLY HOW HIGH. On 2026-12-27 the serving process
peaked at 116 MB while a render of the same history, measured in the same
container as a process of its own, peaked at 82: about 35 MB the render does not
explain and nothing off the server reproduced. A peak is one number with no
cause attached, so start() runs a thread in the serving process that polls its
own VmHWM and, each time it rises by STEP, writes down what every thread was
doing -- the request it is answering, where `doing()` named one, and the
innermost frames of its stack -- both at that poll and at the one before it.
VmHWM only rises, so the record is short (one entry per new high, a few dozen
in a process's life), and its last entry is the moment the current peak was
reached.

A poll, not a hook, because the cause is the unknown: anything instrumented by
hand is a guess about where to look. The cost is a read of /proc/self/status
and a walk of each thread's frames (names and line numbers, no source read)
every POLL_S. It is a sample, and the poll that sees a new high comes after the
allocation that made it: a render can start and finish inside one POLL_S and be
gone by then. So the busy threads of every poll are kept, and each entry's
`before` is what was running at the poll before the rise.

NEVER STOPS THE SERVER. Every failure in the watcher is swallowed: it is a
diagnostic, and the process it watches is the one serving the pool's controls.
"""
import datetime as dt
import glob
import json
import os
import sys
import threading
import time

SERVER_CMD = "bin/serve"
PEAKS = "mem-peaks.json"
POLL_S = 0.25
STEP = 2 << 20        # a new high is recorded once it is 2 MiB above the last one
KEEP = 200            # entries; with STEP that is 400 MB of rises, past mem_limit
MAX_THREADS = 32      # threads described per entry; the rest are counted
FRAMES = 4            # of this package's frames per thread, innermost first
LABEL_CHARS = 80

_doing = {}           # thread ident -> what it said it was doing
IDLE = {"accepting connections"}
_started = []


def peak_of(cmd_part, proc="/proc"):
    """The largest VmHWM, in bytes, of the processes whose command line holds
    `cmd_part`; 0 when there are none."""
    best = 0
    for d in glob.glob(os.path.join(proc, "[0-9]*")):
        try:
            with open(os.path.join(d, "cmdline"), "rb") as f:
                argv = f.read().split(b"\0")
            # The interpreter's own script argument, not tini's echo of it.
            if not any(a.decode("utf-8", "replace").endswith(cmd_part) for a in argv[1:2]):
                continue
            with open(os.path.join(d, "status"), encoding="utf-8") as f:
                for line in f:
                    if line.startswith("VmHWM:"):
                        best = max(best, int(line.split()[1]) * 1024)
        except (OSError, ValueError, IndexError):
            continue
    return best


def doing(label):
    """Say what this thread is doing now, for the record of the next new peak.

    Overwritten by the thread's next call and forgotten once the thread is gone,
    so nothing needs clearing. The label is the caller's words (a method and a
    path without its query), cut to LABEL_CHARS: the path is a client's, and
    the record is read in a terminal, so it is stored as JSON, never
    interpolated into anything, and printable() strips what a terminal would
    obey."""
    _doing[threading.get_ident()] = printable(str(label)[:LABEL_CHARS])


def printable(text):
    """Every non-printable character as '?': the label is a client's path, and
    an escape sequence in it would be a command to the terminal that reads it.
    Applied when stored and again when printed, since the file is read back."""
    return "".join(c if c.isprintable() else "?" for c in str(text))


def memory(path="/proc/self/status"):
    """(VmHWM, VmRSS) of this process, in bytes; (0, 0) off Linux."""
    hwm = rss = 0
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                if line.startswith("VmHWM:"):
                    hwm = int(line.split()[1]) * 1024
                elif line.startswith("VmRSS:"):
                    rss = int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return hwm, rss


def _where(frame):
    """The innermost frame, then up to FRAMES of this package's own, as
    file:line function -- the stdlib frame shows a thread waiting in select()
    or reading a socket; the package's say what for. Walked by hand, with no
    source lines read, because it runs on every poll."""
    def name(f):
        return f"{os.path.basename(f.f_code.co_filename)}:{f.f_lineno} {f.f_code.co_name}"
    if frame is None:
        return []
    out = [name(frame)]
    pkg = os.sep + "poolhound" + os.sep
    f = frame.f_back
    while f is not None and len(out) <= FRAMES:
        if pkg in f.f_code.co_filename:
            out.append(name(f))
        f = f.f_back
    return out


def snapshot(frames=None, threads=None, me=None):
    """Every other thread: its name, what it said it was doing, and where."""
    frames = sys._current_frames() if frames is None else frames
    names = {t.ident: t.name for t in (threading.enumerate() if threads is None else threads)}
    me = threading.get_ident() if me is None else me
    for ident in list(_doing):
        if ident not in frames:
            _doing.pop(ident, None)
    out = []
    for ident, frame in frames.items():
        if ident == me:
            continue
        entry = {"thread": names.get(ident, str(ident)), "where": _where(frame)}
        if ident in _doing:
            entry["doing"] = _doing[ident]
        out.append(entry)
    # The busy ones first: a thread that named its work, then any whose stack
    # reaches this package at all, so the cap drops idle connection threads.
    out.sort(key=lambda e: ("doing" not in e, len(e["where"]) < 2))
    return out[:MAX_THREADS], max(0, len(out) - MAX_THREADS)


def _path():
    from . import config
    return os.path.join(config.data_dir(), PEAKS)


def _save(record, path=None):
    """Atomic, and never raises."""
    try:
        p = path or _path()
        tmp = f"{p}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(record, f, indent=1)
        os.replace(tmp, p)
    except Exception:                                     # noqa: BLE001
        pass


def watch(read=memory, save=_save, sleep=time.sleep, now=None, polls=None):
    """Poll this process's peak; on each new high of STEP, record the threads.

    `polls` bounds the loop for a test; the server's thread runs forever."""
    now = now or (lambda: dt.datetime.now().astimezone())
    record = {"pid": os.getpid(), "started": now().isoformat(timespec="seconds"),
              "step": STEP, "peaks": []}
    last = 0
    n = 0
    before = []
    while polls is None or n < polls:
        n += 1
        try:
            hwm, rss = read()
            busy, more = snapshot()
            if hwm and hwm >= last + STEP:
                entry = {"at": now().isoformat(timespec="milliseconds"),
                         "hwm": hwm, "rss": rss, "threads": busy,
                         "before": before}
                if more:
                    entry["more_threads"] = more
                record["peaks"].append(entry)
                del record["peaks"][:-KEEP]
                last = hwm
                save(record)
            # The busy threads only: what the next entry says was running at
            # the poll BEFORE its rise, since a render can start and finish
            # inside one POLL_S and be gone by the poll that sees its peak.
            before = [t for t in busy if t.get("doing") not in IDLE and len(t["where"]) > 1]
        except Exception:                                 # noqa: BLE001
            pass
        sleep(POLL_S)
    return record


def start():
    """The watcher, in the serving process only and only where /proc is."""
    if _started or not os.path.exists("/proc/self/status"):
        return
    t = threading.Thread(target=watch, name="memwatch", daemon=True)
    t.start()
    _started.append(t)


def why(record, out=sys.stdout):
    """The record as lines a person reads: each new high, and who was busy."""
    peaks = record.get("peaks") or []
    out.write(f"serving process {printable(record.get('pid'))} started "
              f"{printable(record.get('started'))}: "
              f"{len(peaks)} new highs\n")
    for e in peaks:
        out.write(f"{printable(e.get('at'))}  peak {e.get('hwm', 0) >> 20} MB  "
                  f"rss {e.get('rss', 0) >> 20} MB\n")
        for head, key in (("now", "threads"), ("a poll before", "before")):
            if e.get(key):
                out.write(f"  {head}:\n")
            for t in e.get(key, []):
                label = f"  [{printable(t['doing'])}]" if t.get("doing") else ""
                where = printable(" < ".join(t.get("where", [])))
                out.write(f"    {printable(t.get('thread'))}{label}  {where}\n")
        if e.get("more_threads"):
            out.write(f"    and {printable(e['more_threads'])} more threads\n")


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if "--why" in argv:
        try:
            with open(_path(), encoding="utf-8") as f:
                record = json.load(f)
        except (OSError, ValueError) as e:
            sys.stdout.write(f"no record of the server's peaks ({e.__class__.__name__})\n")
            return 1
        if "--last" in argv:
            record = dict(record, peaks=(record.get("peaks") or [])[-1:])
        why(record)
        return 0
    from . import pool_shape
    sys.stdout.write(f"{peak_of(SERVER_CMD)} {pool_shape.SERVER_SHARE}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
