"""Telling an owner a newer poolhound exists, and saying nothing it cannot back.

Each case is a way the notice could lie or leak: "newer" claimed for a build
that is ahead, dirty or untagged; a link from somebody else's server put in an
href unchecked; a request made by an install nobody configured -- the author's
own among them; a bad morning at GitHub erasing a known update; and the line
reaching the public page. No case reaches the network: every request goes to
an opener handed in here.
"""
import contextlib
import io
import json
import os
import shutil
import tempfile
import urllib.error

from ..selftest import check, skipped


class _Reply(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def _opener(doc=None, raise_=None, seen=None):
    def op(req, timeout=None):
        if seen is not None:
            seen.append(req)
        if raise_ is not None:
            raise raise_
        return _Reply(json.dumps(doc).encode())
    return op


@contextlib.contextmanager
def _install(config_text):
    """A config and a data directory of its own, for the length of a case."""
    from .. import render
    d = tempfile.mkdtemp()
    data = os.path.join(d, "data")
    os.makedirs(data)
    cfgp = os.path.join(d, "config.toml")
    with open(cfgp, "w", encoding="utf-8") as f:
        f.write(config_text)
    keys = ("POOLHOUND_CONFIG", "POOLHOUND_DATA", "POOLHOUND_SITE")
    saved = {k: os.environ.get(k) for k in keys}
    os.environ["POOLHOUND_CONFIG"] = cfgp
    os.environ["POOLHOUND_DATA"] = data
    os.environ["POOLHOUND_SITE"] = os.path.join(d, "site")
    try:
        yield data
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        render.reload()
        shutil.rmtree(d, ignore_errors=True)


_CONFIGURED = '[paths]\ndata = "data"\n\n[updates]\nrepo = "someone/poolhound"\n'
_RELEASE = {"tag_name": "v1.4.0",
            "html_url": "https://github.com/someone/poolhound/releases/tag/v1.4.0",
            "published_at": "2026-12-01T00:00:00Z"}


def t_newer_is_claimed_only_when_it_can_be_decided():
    from .. import updates as U
    print("\n  updates — newer only when two version numbers say so")
    for rev, latest, want in [
        ("v1.3.2", "v1.4.0", "newer"),
        ("v1.3.2-7-gabc1234", "v1.4.0", "newer"),
        ("v1.4.0", "v1.4.0", "current"),
        ("v1.4.0-3-gabc1234", "v1.4.0", "ahead"),
        ("v1.5.0", "v1.4.0", "ahead"),
        ("v1.10.0", "v1.9.0", "ahead"),        # numbers, not strings
        ("a1534ea", "v1.4.0", "unknown"),      # untagged
        ("v1.3.2-dirty", "v1.4.0", "unknown"),
        ("v1.3.2-7-gabc1234-dirty", "v1.4.0", "unknown"),
        ("unknown", "v1.4.0", "unknown"),
        ("", "v1.4.0", "unknown"),
        ("v1.3.2", "1.4.0", "unknown"),        # upstream's tag, not ours
        ("v1.3.2", "v1.4.0-rc1", "unknown"),
        ("v1.3.2", "v1.4", "unknown"),
        ("v1.3.2", "<script>", "unknown"),
        ("v1.3.2", "", "unknown"),
    ]:
        got = U.compare(rev, latest)
        check(f"{rev or '(none)'} against {latest or '(none)'} is {want}",
              got["state"], want)
        if want == "unknown":
            check("  and it says why", bool(got.get("why")), True)


def t_the_release_link_is_this_repositorys_on_github_only():
    from .. import updates as U
    print("\n  updates — the link from GitHub is held to one shape")
    repo = "someone/poolhound"
    for url, want in [
        ("https://github.com/someone/poolhound/releases/tag/v1.4.0", True),
        ("https://github.com/Someone/Poolhound/releases/tag/v1.4.0", True),
        ("https://github.com/someone/poolhound/releases/", False),
        ("http://github.com/someone/poolhound/releases/tag/v1.4.0", False),
        ("https://github.com.evil.example/someone/poolhound/releases/tag/v1", False),
        ("https://evil.example.com/someone/poolhound/releases/tag/v1", False),
        ("https://github.com/other/poolhound/releases/tag/v1.4.0", False),
        ("https://github.com/someone/poolhound-fork/releases/tag/v1", False),
        ("https://user@github.com/someone/poolhound/releases/tag/v1", False),
        ("https://github.com:444/someone/poolhound/releases/tag/v1", False),
        ("https://github.com/someone/poolhound/releases/tag/v1?x=1", False),
        ("https://github.com/someone/poolhound/releases/tag/v1#x", False),
        ("https://github.com/someone/poolhound/releases/tag/\"onmouseover=", False),
        ("https://github.com/someone/poolhound/releases/../../evil", False),
        ("javascript:alert(1)", False),
        (None, False),
    ]:
        check(f"{url!r} is {'accepted' if want else 'refused'}",
              U.release_url_ok(url, repo), want)
    check("and a stored URL that fails is dropped by fetch()",
          U.fetch(repo, opener=_opener(dict(_RELEASE, html_url="https://evil.example.com/x")))["url"],
          "")


def t_an_install_nobody_configured_asks_nobody():
    from .. import updates as U
    print("\n  updates — no repository, no request (the author's own deploy)")
    for text, label in [('[paths]\ndata = "data"\n', "no [updates] at all"),
                        ('[updates]\nrepo = ""\n', "an empty repository"),
                        ('[updates]\nrepo = "someone/poolhound"\ncheck = false\n',
                         "the check switched off"),
                        ('[updates]\nrepo = "https://evil.example.com/x"\n',
                         "a repository that is not owner/name")]:
        with _install(text) as data:
            seen = []
            s = U.check(opener=_opener(_RELEASE, seen=seen))
            check(f"{label}: nothing is asked", len(seen), 0)
            check(f"{label}: recorded as a skip, not a fault",
                  (s["configured"], s["outcome"]), (False, "skipped"))
            check(f"{label}: nothing is written",
                  os.path.exists(os.path.join(data, U.FILE)), False)
            check(f"{label}: and the page has nothing to say",
                  U.notice(rev="v1.0.0")["state"], "off")


def t_a_failed_check_keeps_the_last_answer():
    from .. import updates as U
    print("\n  updates — GitHub unreachable keeps what it said yesterday")
    with _install(_CONFIGURED) as data:
        seen = []
        s = U.check(opener=_opener(_RELEASE, seen=seen))
        check("a configured install asks once", (len(seen), s["outcome"]), (1, "ok"))
        req = seen[0]
        check("the repository's newest release, and nothing else",
              req.full_url, "https://api.github.com/repos/someone/poolhound/releases/latest")
        check("named for the product, not for anybody",
              req.get_header("User-agent"), U.USER_AGENT)
        n = U.notice(rev="v1.3.2")
        check("a newer release is named", (n["state"], n["latest"]), ("newer", "v1.4.0"))
        check("with its release page", n["url"], _RELEASE["html_url"])

        for err in (urllib.error.URLError("unreachable"),
                    urllib.error.HTTPError("u", 403, "rate limited", {}, None),
                    ValueError("not json")):
            s = U.check(opener=_opener(raise_=err))
            check(f"{type(err).__name__}: recorded as a failure", s["outcome"], "failed")
            doc = json.load(open(os.path.join(data, U.FILE)))
            check(f"{type(err).__name__}: the last release is kept",
                  (doc.get("latest") or {}).get("tag"), "v1.4.0")
            check(f"{type(err).__name__}: and the failure is on file",
                  bool(doc.get("error")), True)
            check(f"{type(err).__name__}: the notice still stands",
                  U.notice(rev="v1.3.2")["state"], "newer")

        s = U.check(opener=_opener(raise_=urllib.error.HTTPError(
            "u", 404, "Not Found", {}, None)))
        check("no release published is an answer, not a failure", s["outcome"], "ok")
        check("and it says it cannot tell rather than claiming anything",
              U.notice(rev="v1.3.2")["state"], "unknown")


def t_a_redirect_to_another_host_is_refused():
    import urllib.request
    from .. import updates as U
    print("\n  updates — GitHub may move the request within its API, not elsewhere")
    h = U._SameHostRedirect()
    req = urllib.request.Request("https://api.github.com/repos/a/b/releases/latest")

    def follows(url):
        try:
            return h.redirect_request(req, None, 301, "moved", {}, url) is not None
        except urllib.error.HTTPError:
            return False
    check("a renamed repository's new API path is followed",
          follows("https://api.github.com/repositories/1/releases/latest"), True)
    check("another host is refused", follows("https://evil.example.com/x"), False)
    check("plain http is refused", follows("http://api.github.com/x"), False)


def t_the_update_notice_is_on_the_private_build_only():
    from .. import render, updates as U
    print("\n  updates — the notice is in admin.html and not in index.html")
    real = render.revision
    with _install(_CONFIGURED) as data:
        U.check(opener=_opener(_RELEASE))
        render.revision = lambda: "v1.3.2"
        try:
            err = None
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    render.build(public=False)
                    render.build(public=True)
            except ValueError as e:
                err = str(e)[:160]
            check("both builds render", err, None)
            site = os.environ["POOLHOUND_SITE"]
            adm = _read(os.path.join(site, "admin.html"))
            pub = _read(os.path.join(site, "index.html"))
        finally:
            render.revision = real
    mark = 'data-update="notice"'
    check("the build's leak marker is the one the line wears",
          render.UPDATE_NOTICE_MARK, mark)
    check("the authenticated build names the newer release",
          mark in adm and "v1.4.0" in adm, True)
    check("with GitHub's link and the update command",
          _RELEASE["html_url"] in adm and "git pull &amp;&amp; sudo ./deploy/install.sh" in adm,
          True)
    check("the public build does not", mark in pub, False)
    check("nor the release page", _RELEASE["html_url"] in pub, False)


def t_a_notice_that_reaches_the_public_build_is_refused():
    """The Collection tab is cut from the public build whole, so the line
    cannot reach it today. This is what says so if somebody moves it: the
    notice planted in the public footer must stop the build."""
    from .. import policies, render
    print("\n  updates — the leak list refuses the line on the public page")
    real = policies.footer_links
    policies.footer_links = lambda *a, **k: real(*a, **k) + (
        '<p class="sub" data-update="notice">poolhound v9.0.0 is available</p>')
    try:
        with _install('[paths]\ndata = "data"\n'):
            try:
                with contextlib.redirect_stdout(io.StringIO()):
                    render.build(public=True)
                refused = False
            except ValueError as e:
                refused = "data-update" in str(e)
    finally:
        policies.footer_links = real
    check("a public build carrying the notice is not written", refused, True)


def t_only_a_public_checkout_ever_sets_the_repository():
    """The author's deployment builds from a private repository and must stay
    silent: nothing ships a repository, and only install.sh writes one."""
    from .. import config
    print("\n  updates — only install.sh, from a public origin, turns it on")
    root = config.root()
    ex = os.path.join(root, "config", "config.example.toml")
    if os.path.exists(ex):
        import tomllib
        cfg = tomllib.load(open(ex, "rb"))
        check("the example config names no repository",
              (cfg.get("updates") or {}).get("repo", ""), "")
    else:
        skipped("the example config names no repository", "not in this tree")
    inst = os.path.join(root, "deploy", "install.sh")
    boot = os.path.join(root, "deploy", "bootstrap-server.sh")
    if not (os.path.exists(inst) and os.path.exists(boot)):
        skipped("only install.sh sets [updates] repo", "deploy/ is not in this tree")
        return
    src = _read(inst)
    check("install.sh sets it", "poolhound.updates --set-repo" in src, True)
    check("and only after asking GitHub whether the origin is public",
          src.index('\\"private\\":') < src.index("poolhound.updates --set-repo"), True)
    b = _read(boot)
    check("the author's deploy never does",
          "set-repo" in b or "[updates]" in b, False)


def _read(p):
    with open(p, encoding="utf-8") as f:
        return f.read()
