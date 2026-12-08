"""Where the review's four streams met: facts one stream wrote and another read.

Each of these is a seam between two halves fixed separately. The server's
command queue limited every press alike, so a flood of ONs could hold back the
OFF that stops one; and the page retries a write once when the server says
its token is stale, by matching the server's own wording — a sentence on one
side and a regex on the other, which is two copies of one fact.
"""

import re

from .selftest import check


def _count(q, value, n):
    from . import commands as C
    done = 0
    try:
        for _ in range(n):
            q.issue("set", "Aux_1", value, by="test")
            done += 1
    except C.Refused:
        pass
    return done


def t_a_flood_of_ons_never_holds_back_an_off():
    from . import commands as C
    from .queue_ import CommandQueue
    q = CommandQueue()
    check("ONs are bounded at the rate limit",
          _count(q, 1, C.RATE_LIMIT + 5), C.RATE_LIMIT)
    check("an OFF is still accepted once ONs have filled the budget",
          _count(q, 0, 1), 1)
    check("an OFF flood is still bounded for the link",
          _count(q, 0, C.RATE_LIMIT * 4) < C.RATE_LIMIT * 4, True)


def t_the_stale_token_retry_matches_what_the_server_says():
    from . import render, server
    m = re.search(r"/(bad token)/\.test", render.TEMPLATE)
    check("the page script retries a write on a stale token", m is not None, True)
    if m:
        check("the server's stale-token refusal carries what the page matches",
              m.group(1) in server.BAD_TOKEN, True)


def _register():
    from .checks_structure import PROVES, _break_live_code
    PROVES.extend([
        (t_a_flood_of_ons_never_holds_back_an_off,
         lambda: _break_live_code("poolhound/queue_.py", "poolhound.queue_",
                                  '            off = C.is_off(cmd)\n',
                                  '            off = False\n'),
         "an OFF counted against the ONs' budget"),
        (t_the_stale_token_retry_matches_what_the_server_says,
         lambda: _break_live_code("poolhound/server.py", "poolhound.server",
                                  'BAD_TOKEN = "missing or bad token — reload the page"\n',
                                  'BAD_TOKEN = "write token expired — reload the page"\n'),
         "the server's stale-token wording changed under the page's retry"),
    ])


_register()
