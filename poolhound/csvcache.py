"""Each CSV parsed once per process, and read fresh the moment it changes.

WHY THIS EXISTS
  A two-build render asked for samples.csv seventeen times and parsed it
  seventeen times; /api/health parsed it twice per poll and /api/commands once
  more, with audit.csv beside it. A year of samples is 35,000 rows, so the same
  bytes were turned into the same dicts several times a minute, for as long as
  the server ran.

  render.rows() owns what a file MEANS -- corrections applied, duplicates
  collapsed -- and is what every panel calls. This is underneath it: the raw
  rows, kept against the file's identity. It is its own module because the
  server and audit.py need the same cache and neither can import render at
  module scope, and because a second copy of an invalidation rule is the copy
  that goes stale.

THE KEY IS THE FILE'S IDENTITY
  (inode, size, mtime_ns, ctime_ns). An append changes the size, a rewrite the
  mtime, replace_atomically() the inode. The identity is taken BEFORE the read:
  a write landing between the two leaves a key older than the content, which
  costs one extra parse and can never serve stale rows.

WHAT IS HANDED OUT IS SHARED, SO IT CANNOT BE CHANGED
  Every caller gets its own list, of the same row objects -- FrozenRow, a dict
  that refuses assignment. A consumer that blanked a field on a row it was
  handed would otherwise have blanked it for every later reader in the
  process, including the next render. `dict(row)` is the mutable copy.

AN ABSENT FILE IS None, NOT []
  read() answers None for a file that is not there, so a caller has to decide
  what absence means rather than inheriting "empty" -- the distinction this
  project has been bitten by more than once.
"""

import csv, io, os, zlib

class FrozenRow(dict):
    """A CSV row as the cache hands it out: a dict that refuses to be changed.

    Raising is the point -- a consumer that needs to change a field takes
    `dict(row)` first, which is a plain dict and is its own. Copying and
    pickling produce that plain dict too.
    """
    __slots__ = ()

    def _refuse(self, *a, **k):
        raise TypeError("cached CSV rows are shared; take dict(row) to change one")

    __setitem__ = __delitem__ = _refuse
    update = pop = popitem = setdefault = clear = _refuse
    __ior__ = _refuse

    def __reduce__(self):
        return (dict, (dict(self),))

    def __copy__(self):
        return dict(self)

    def __deepcopy__(self, memo):
        import copy as _copy
        return _copy.deepcopy(dict(self), memo)


# {absolute path: _Entry}
_CACHE = {}
# How many times each file has actually been PARSED in this process, by base
# name -- a whole parse, not an append read on the end. Read by the cases that
# hold the "parsed once" property, with APPENDS beside it.
LOADS = {}
APPENDS = {}

class _Entry:
    __slots__ = ("ident", "rows", "size", "crc", "hdr")

    def __init__(self, ident, rows, size, crc, hdr):
        self.ident, self.rows, self.size, self.crc, self.hdr = ident, rows, size, crc, hdr

def identity(p):
    """What a file is right now, for cache purposes; None when it is absent."""
    try:
        st = os.stat(p)
    except FileNotFoundError:
        return None
    return (st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)

def read(p):
    """The rows of the CSV at `p` as a tuple of FrozenRow; None if it is absent.

    The tuple is shared: a caller that wants a list it can extend takes
    list(...) of it. The rows in it refuse to be changed.

    AN APPEND IS READ AS AN APPEND. samples.csv grows by one row per agent
    push and is read straight afterwards by /api/health and by the render, so
    re-parsing a year of it for each new row would put back most of what the
    cache saves. When the file has only GROWN, the bytes it held before are
    checked against the checksum taken when they were parsed, and only the
    new bytes are parsed. Anything else -- a different inode, a shrink, a
    prefix that no longer matches, a previous read that did not end on a line
    -- is a whole parse. The checksum covers every byte, so an edit in the
    middle of a file that also grew is a mismatch, not a stale row.
    """
    p = os.path.abspath(p)
    ident = identity(p)
    if ident is None:
        _CACHE.pop(p, None)
        return None
    hit = _CACHE.get(p)
    if hit is not None and hit.ident == ident:
        return hit.rows
    with open(p, "rb") as f:
        data = f.read()
    crc = zlib.crc32(data)
    name = os.path.basename(p)
    if (hit is not None and hit.hdr is not None and ident[0] == hit.ident[0]
            and len(data) > hit.size and data[hit.size - 1:hit.size] == b"\n"
            and zlib.crc32(data[:hit.size]) == hit.crc):
        more, _ = _parse(_text(data[hit.size:]), hit.hdr)
        rows = hit.rows + tuple(more)
        hdr = hit.hdr
        APPENDS[name] = APPENDS.get(name, 0) + 1
    else:
        more, hdr = _parse(_text(data), None)
        rows = tuple(more)
        LOADS[name] = LOADS.get(name, 0) + 1
    _CACHE[p] = _Entry(ident, rows, len(data), crc, hdr)
    return rows

def _text(b):
    """Bytes as open(p, newline="") would have given them, as lines."""
    return io.TextIOWrapper(io.BytesIO(b), newline="")

def _parse(lines, hdr):
    """csv.DictReader's rows, exactly -- as FrozenRow, with repeated cells shared.

    The same semantics as DictReader, spelled out because DictReader builds a
    dict per row that would then be copied into a FrozenRow: blank lines are
    skipped, a short row is padded with None, and a long row keeps its overflow
    as a list under the key None. Identical cell strings are stored once, which
    is most of them -- a pump state, an RPM, a setpoint -- and a third of the
    memory a year of samples takes.

    `hdr` None means the first line is the header; otherwise `lines` is the
    continuation of a file whose header that is. Returns (rows, header).
    """
    memo = {}
    out = []
    rd = csv.reader(lines)
    if hdr is None:
        hdr = next(rd, None)
        if hdr is None:
            return out, None
    lf = len(hdr)
    for rec in rd:
        if not rec:
            continue
        vals = [memo.setdefault(v, v) for v in rec]
        lr = len(vals)
        if lr == lf:
            out.append(FrozenRow(zip(hdr, vals)))
            continue
        d = dict(zip(hdr, vals))
        if lf < lr:
            d[None] = vals[lf:]
        else:
            for k in hdr[lr:]:
                d[k] = None
        out.append(FrozenRow(d))
    return out, hdr
