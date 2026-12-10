"""Is there a newer poolhound than the one running here?

WHY THIS EXISTS. Somebody who installed from the public repository with
deploy/install.sh never learns that a new version is out: nothing on the page
says so and nothing else would tell them. This asks the public repository's
newest RELEASE once a day, from the server, and the Collection tab says so in
one line when it can be decided.

WHAT LEAVES. One unauthenticated GET to api.github.com, naming the repository
and nothing about this install: the User-Agent is the product's name and no
more. GitHub sees the server's IP address once a day, which is the cost, and
it is stated on the Collection tab, in Settings and in docs/THREAT_MODEL.md.
Never from the browser: `default-src 'none'` would refuse it anyway, and a
check in the page would show every visitor's address to a third party.

SILENT UNLESS CONFIGURED. The default repository is EMPTY, so an install that
was not told where it came from asks nobody. deploy/install.sh writes
`[updates] repo` from its checkout's origin remote, only when that is a public
github.com repository. An install deployed some other way -- the author's own,
built from a private repository whose commits are not in the public one --
has no such setting, sends nothing, and shows nothing. `[updates] check =
false` (a box in Settings) turns it off where it is set.

ONLY WHAT CAN BE DECIDED IS CLAIMED. "Newer" needs two version numbers: the
running build's REVISION must begin with a release tag (`v1.3.2`, or
`v1.3.2-4-gabc1234` for four commits past it) and the newest release's tag must
be `vX.Y.Z`. A build from an untagged commit, a dirty tree, or a tag of any
other shape is "cannot tell", and says why on the Collection tab -- never
"newer" on a guess. Equal is current; a build past the newest release is ahead.
"""

import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

from . import config, httpread, locking

FILE = "updates.json"
API_HOST = "api.github.com"
API = "https://" + API_HOST + "/repos/{repo}/releases/latest"
# THE PRODUCT, NOT THE OWNER. GitHub refuses a request with no User-Agent; this
# one names what is asking and nothing about who runs it.
USER_AGENT = "poolhound-update-check"
TIMEOUT_S = 10
# A release's JSON is a few KB; its notes can be long, but not this long.
CAP = 512 * 1024

# owner/name, as GitHub spells them: an owner is letters, digits and single
# hyphens; a repository name adds dots and underscores. Anything else is not a
# repository and is never put into a URL.
REPO_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9._-]{1,100}$")
TAG_RE = re.compile(r"^v(\d{1,6})\.(\d{1,6})\.(\d{1,6})$")
# What `git describe --always --dirty --tags` writes: a tag, optionally the
# count of commits past it and the abbreviated hash, optionally -dirty.
DESCRIBE_RE = re.compile(
    r"^(?P<tag>v\d{1,6}\.\d{1,6}\.\d{1,6})"
    r"(?:-(?P<ahead>\d+)-g[0-9a-f]{4,40})?(?P<dirty>-dirty)?$")
# The characters a release page's path may hold before it goes into an href.
# GitHub's are tag names, which are restricted further than this.
_URL_PATH_RE = re.compile(r"^[A-Za-z0-9._~/%+-]+$")

UPDATE_COMMAND = "git pull && sudo ./deploy/install.sh"


# ------------------------------------------------------------ the setting
def settings(cfg=None):
    """(repo, why_not): the repository to ask, or "" and the reason it is not.

    The repository's default is EMPTY in code and in the example config, and
    that is the whole of how an install that was not set up for this stays
    silent: no repository, no request.
    """
    cfg = cfg if cfg is not None else config.load()
    repo = configured_repo(cfg)
    if not repo:
        return "", ("this install does not know which public repository it "
                    "came from, so it never asks (deploy/install.sh sets "
                    "[updates] repo from a public GitHub checkout)")
    if not REPO_RE.match(repo):
        return "", "[updates] repo is not owner/name, so nothing is asked"
    if not switched_on(cfg):
        return "", "the update check is switched off in Settings"
    return repo, ""


def _section(cfg):
    sec = (cfg or {}).get("updates")
    return sec if isinstance(sec, dict) else {}


def configured_repo(cfg):
    """`[updates] repo` as written, whether or not the check is switched on."""
    return str(_section(cfg).get("repo") or "").strip()


def switched_on(cfg):
    """`[updates] check`: on unless it says false. Settings writes a bool; a
    hand edit may write the word."""
    v = _section(cfg).get("check", True)
    return not (v is False or str(v).strip().lower() == "false")


# ------------------------------------------------------------ versions
def parse_tag(tag):
    """(major, minor, patch) for a `vX.Y.Z` tag, or None."""
    m = TAG_RE.match(str(tag or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def running(rev):
    """(version tuple, commits past it) for a REVISION, or (None, why)."""
    rev = str(rev or "").strip()
    if not rev or rev == "unknown":
        return None, "this build does not record which revision it is"
    m = DESCRIBE_RE.match(rev)
    if not m:
        if rev.endswith("-dirty"):
            return None, (f"this build ({rev}) has uncommitted changes, so it "
                          f"is not any published version")
        return None, (f"this build ({rev}) is not from a tagged release, so "
                      f"there is no version number to compare")
    if m.group("dirty"):
        return None, (f"this build ({rev}) has uncommitted changes, so it is "
                      f"not any published version")
    return parse_tag(m.group("tag")), int(m.group("ahead") or 0)


def compare(rev, latest_tag):
    """{"state", "why", "running", "latest"} -- state is one of
    newer / current / ahead / unknown. Only `newer` is ever shown on Home."""
    out = {"running": str(rev or ""), "latest": str(latest_tag or "")}
    have, past = running(rev)
    if have is None:
        return dict(out, state="unknown", why=past)
    want = parse_tag(latest_tag)
    if want is None:
        return dict(out, state="unknown",
                    why=(f"the newest release's tag ({latest_tag!r}) is not a "
                         f"vX.Y.Z version, so it cannot be compared"
                         if latest_tag else "no release has been published yet"))
    tag = "v%d.%d.%d" % have
    if want > have:
        return dict(out, state="newer", why=f"{latest_tag} is newer than {tag}")
    if want == have and not past:
        return dict(out, state="current", why=f"this is {latest_tag}, the newest release")
    return dict(out, state="ahead",
                why=(f"this build is {past} commit(s) past {tag}, and "
                     f"{latest_tag} is the newest release" if want == have else
                     f"this build ({tag}) is past the newest release, {latest_tag}"))


def release_url_ok(url, repo):
    """Whether `url` is a release page of `repo` on github.com, and nothing else.

    It came from somebody else's server and goes into an href on the build that
    holds the pool's controls, so it is held to one shape: https, exactly
    github.com, a path under /owner/name/releases/, no query, no fragment, no
    credentials, no port, and only the characters a tag name can produce.
    """
    if not isinstance(url, str) or not REPO_RE.match(str(repo or "")):
        return False
    try:
        u = urllib.parse.urlsplit(url)
    except ValueError:
        return False
    if (u.scheme != "https" or u.netloc != "github.com" or u.query
            or u.fragment or not _URL_PATH_RE.match(u.path or "")):
        return False
    prefix = f"/{repo}/releases/".lower()
    return u.path.lower().startswith(prefix) and len(u.path) > len(prefix) \
        and ".." not in u.path


# ------------------------------------------------------------ the request
class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """A redirect only to https://api.github.com, and never anywhere else.

    GitHub answers a renamed repository with a redirect to its new API path,
    which is worth following. A redirect to any other host is not: the request
    is ours, and where it goes is not GitHub's to decide.
    """
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        u = urllib.parse.urlsplit(newurl)
        if u.scheme != "https" or u.netloc != API_HOST:
            raise urllib.error.HTTPError(req.full_url, code,
                                         "redirect to another host refused",
                                         headers, fp)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(req, timeout):
    return urllib.request.build_opener(_SameHostRedirect).open(req, timeout=timeout)


class NoRelease(Exception):
    """The repository answered and has no published release."""


def fetch(repo, opener=None, timeout=TIMEOUT_S):
    """{"tag", "url", "published"} for `repo`'s newest release.

    Raises NoRelease on a 404 (no release, or no such public repository), and
    anything else urllib or the JSON raises on a failure. `opener` is for the
    tests, which never reach the network.
    """
    if not REPO_RE.match(repo or ""):
        raise ValueError("not owner/name")
    req = urllib.request.Request(API.format(repo=repo), headers={
        "User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"})
    try:
        with (opener or _open)(req, timeout=timeout) as r:
            body = httpread.read_capped(r, CAP, "the release")
    except urllib.error.HTTPError as e:
        if e.code == 404:
            raise NoRelease(f"no published release at {repo}") from None
        raise
    doc = json.loads(body.decode("utf-8"))
    if not isinstance(doc, dict):
        raise ValueError("the reply was not a release")
    tag = str(doc.get("tag_name") or "")[:64]
    url = str(doc.get("html_url") or "")[:300]
    return {"tag": tag,
            "url": url if release_url_ok(url, repo) else "",
            "published": str(doc.get("published_at") or "")[:32]}


# ------------------------------------------------------------ the record
def path(cfg=None):
    return os.path.join(config.data_dir(cfg), FILE)


def load(cfg=None):
    """The stored answer, or {} -- unreadable is the same as never checked."""
    try:
        with open(path(cfg), encoding="utf-8") as f:
            doc = json.load(f)
        return doc if isinstance(doc, dict) else {}
    except (OSError, ValueError):
        return {}


def _save(doc, cfg=None):
    p = path(cfg)
    with locking.exclusive(os.path.dirname(p), "updates"):
        tmp = p + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(doc, f, indent=1, sort_keys=True)
        os.replace(tmp, p)


def check(cfg=None, opener=None, now=None):
    """Ask, store, and say what happened: {"configured", "outcome", "detail"}.

    A FAILED ASK KEEPS THE LAST ANSWER. Unreachable, rate-limited or a reply
    that does not parse records the failure and when it happened beside the
    release already on file, so one bad morning does not make a known update
    disappear from the page.
    """
    cfg = cfg if cfg is not None else config.load()
    repo, why = settings(cfg)
    if not repo:
        return {"configured": False, "outcome": "skipped", "detail": why}
    stamp = (now or dt.datetime.now(dt.timezone.utc)).isoformat(timespec="seconds")
    doc = load(cfg)
    if doc.get("repo") != repo:
        # A different repository's answer is not this one's.
        doc = {}
    doc["repo"], doc["checked_at"] = repo, stamp
    try:
        rel = fetch(repo, opener=opener)
    except NoRelease as e:
        doc.update(latest=None, ok_at=stamp, error="")
        _save(doc, cfg)
        return {"configured": True, "outcome": "ok", "detail": str(e)}
    except Exception as e:      # noqa: BLE001 -- recorded, never raised
        # The class and urllib's own reason, never the body: an error page is
        # somebody else's words, and this line is shown on the Collection tab.
        reason = getattr(e, "code", None) or getattr(e, "reason", None) or ""
        doc["error"] = f"{type(e).__name__} {reason}".strip()[:120]
        _save(doc, cfg)
        return {"configured": True, "outcome": "failed",
                "detail": f"could not ask GitHub ({doc['error']}); the last answer is kept"}
    doc.update(latest=rel, ok_at=stamp, error="")
    _save(doc, cfg)
    return {"configured": True, "outcome": "ok",
            "detail": f"newest release {rel['tag'] or '(untagged)'}"}


# ------------------------------------------------------------ the page
def notice(cfg=None, rev=None):
    """What the private build says: {"state", "why", "latest", "url", "running"}.

    `state` is off / never / newer / current / ahead / unknown. `url` is set
    only when it passed release_url_ok() against the configured repository --
    checked again here, because the stored file is read back from a directory
    the container can write.
    """
    cfg = cfg if cfg is not None else config.load()
    repo, why = settings(cfg)
    if not repo:
        return {"state": "off", "why": why}
    doc = load(cfg)
    if doc.get("repo") != repo or not doc.get("checked_at"):
        return {"state": "never", "why": "not checked yet: it runs once a day"}
    if rev is None:
        from .render import revision
        rev = revision()
    rel = doc.get("latest") or {}
    if not rel and doc.get("error") and not doc.get("ok_at"):
        return {"state": "unknown", "checked_at": doc.get("checked_at", ""),
                "error": doc["error"], "url": "",
                "why": f"GitHub could not be asked yet ({doc['error']})"}
    out = compare(rev, rel.get("tag", ""))
    url = rel.get("url") or ""
    out["url"] = url if release_url_ok(url, repo) else ""
    out["checked_at"] = doc.get("checked_at", "")
    out["error"] = doc.get("error", "")
    return out


# ------------------------------------------------------------ the shell side
def set_repo(repo, cfg=None):
    """Write `[updates] repo`, unless one is already there. For install.sh.

    KEEPS AN OWNER'S CHOICE: a repository already set, or the check switched
    off, is left exactly as it is -- a re-run of the installer is not a reason
    to start asking again.
    """
    from . import server
    cfg = cfg if cfg is not None else config.load()
    if not REPO_RE.match(repo or ""):
        return 1, "not owner/name"
    if configured_repo(cfg):
        return 0, f"keeping [updates] repo = {configured_repo(cfg)}"
    err = server._not_durable(cfg)
    if err:
        return 1, err
    server.edit_toml(cfg["_source"], {("updates", "repo"): repo})
    return 0, f"[updates] repo = {repo}: a newer release will be named on the Collection tab"


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) == 2 and argv[0] == "--set-repo":
        rc, msg = set_repo(argv[1])
        print(f"  {msg}", file=sys.stderr if rc else sys.stdout)
        return rc
    n = notice()
    print(f"  {n['state']}: {n.get('why', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
