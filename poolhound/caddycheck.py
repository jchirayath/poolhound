"""Is the proxy gating exactly the routes the code says are private?

Two questions about Caddy's RUNNING config (its admin API's JSON, read on
stdin), asked by deploy/bootstrap-server.sh after a reload and by --check:

  gaps       which private routes does it NOT gate?
  overgated  which deliberately public routes DOES it gate?

They lived as two Python heredocs inside the deploy script and ran with the
workstation's venv, so the check that the proxy matches the repo needed a
Python environment on whatever machine launched the deploy. They run on the
server now, inside the container (`docker exec -i ... python -m
poolhound.caddycheck gaps`), against the code that is actually deployed.

A route is gated if the config names it, or names a wildcard above it. The
first version matched literal strings, and the routes gated by `path
/api/chemical /api/chemical/*` were reported missing on every run for months
while the proxy gated them correctly. The second direction exists because
"is it shut?" cannot fail when the matcher is too WIDE: `/api/pool-shape/*`
puts the public volume calculator behind sign-in for every anonymous visitor.

Prints the routes found, space separated, on stdout (empty means none), and
how many were checked on stderr.
"""
import json
import re
import sys

# /oauth/ AS WELL AS /api/. The voice assistants' consent page is
# /oauth/authorize and is private (access.NEEDS); read for /api/ alone, it
# would be reported as a gap on every deploy while Caddy gated it correctly --
# the literal-matching defect described above, one prefix over.
GATED_PREFIXES = ("/api/", "/oauth/")
_ANY_API = re.compile(r'"(/(?:api|oauth)/[A-Za-z0-9/*-]*)"')


def private_routes():
    """Every route access.NEEDS gates, less the deliberately public ones."""
    from . import access, server
    return sorted(set(access.NEEDS) - set(server.PUBLIC_POST) - {"/api/health"})


def public_routes():
    from . import server
    return sorted(server.PUBLIC_POST)


def _paths_in(match):
    out = set()
    if isinstance(match, dict):
        for k, v in match.items():
            if k == "not":
                continue
            if k == "path" and isinstance(v, list):
                out |= {p for p in v if isinstance(p, str) and p.startswith(GATED_PREFIXES)}
            else:
                out |= _paths_in(v)
    elif isinstance(match, list):
        for m in match:
            out |= _paths_in(m)
    return out


def _walk(node):
    # NOT EVERY PATH IN THE CONFIG GATES SOMETHING. A grep for "/api/..."
    # counted the edge's body-size limit -- `request_body` matching /api/photo,
    # and its `not path /api/photo` twin -- as /api/photo behind sign-in, and
    # failed the deploy over a route that answered anonymously. Paths are
    # collected from route matchers only, never under a `not`, and never from a
    # route whose only handler is a body limit.
    out = set()
    if isinstance(node, dict):
        handlers = node.get("handle")
        only_limits = (isinstance(handlers, list) and handlers
                       and all(isinstance(h, dict) and h.get("handler") == "request_body"
                               for h in handlers))
        if "match" in node and not only_limits:
            out |= _paths_in(node["match"])
        for k, v in node.items():
            if k != "match":
                out |= _walk(v)
    elif isinstance(node, list):
        for v in node:
            out |= _walk(v)
    return out


def matched_paths(cfg):
    """The /api paths the config's route matchers name.

    Unparseable config falls back to every quoted /api path in it, which for
    the overgated question can only err towards a warning.
    """
    try:
        return _walk(json.loads(cfg))
    except ValueError:
        return set(_ANY_API.findall(cfg))


def gated(route, have):
    if route in have:
        return True
    parts = route.strip("/").split("/")
    for i in range(len(parts), 0, -1):
        if "/" + "/".join(parts[:i - 1] + ["*"]) in have:
            return True
        if "/" + "/".join(parts[:i]) + "/*" in have:
            return True
    return False


def gaps(cfg, want=None):
    """Private routes the config does not gate."""
    want = private_routes() if want is None else want
    have = set(_ANY_API.findall(cfg))
    return [r for r in want if not gated(r, have)]


def overgated(cfg, want=None):
    """Public routes the config gates."""
    want = public_routes() if want is None else want
    have = matched_paths(cfg)
    return [r for r in want if gated(r, have)]


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv not in (["gaps"], ["overgated"]):
        sys.stderr.write("usage: python -m poolhound.caddycheck gaps|overgated < config.json\n")
        return 2
    cfg = sys.stdin.read()
    if argv[0] == "gaps":
        found, n, what = gaps(cfg), len(private_routes()), "route(s)"
    else:
        found, n, what = overgated(cfg), len(public_routes()), "public route(s)"
    sys.stdout.write(" ".join(found) + "\n")
    sys.stderr.write(f"caddycheck {argv[0]}: checked {n} {what}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
