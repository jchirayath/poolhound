"""Deploy, supply-chain and durability findings from the November review.

Every case here is one the review found wrong. Each detector declares the
input that must break it (see checks.structure.PROVES), and every case that
reads a file the deploy image does not carry -- deploy/, .github/, .gitignore
-- says so through selftest.skipped() rather than reading an absent file as
an empty one.
"""
import importlib.util  # noqa: F401  -- _break_live_code needs it loaded
import os
import re
import subprocess

from ..selftest import check, skipped
from .. import config


def _path(rel):
    return os.path.join(config.root(), *rel.split("/"))


def _read(rel, case):
    """The file's text, or None after recording that the case could not run."""
    p = _path(rel)
    if not os.path.exists(p):
        skipped(case, f"{rel} is not in this tree")
        return None
    with open(p, encoding="utf-8") as f:
        return f.read()


def _tracked(case):
    """`git ls-files`, or None after saying there is no tracked set here."""
    try:
        out = subprocess.run(["git", "-C", config.root(), "ls-files", "-z"],
                             capture_output=True, text=True, timeout=30)
        files = [f for f in out.stdout.split("\0") if f]
    except (OSError, subprocess.SubprocessError):
        files = []
    if not files:
        skipped(case, "not a git checkout, so there is no tracked set")
        return None
    return files


# ------------------------------------------------------------- the server's gates
def t_the_proxy_check_counts_a_wildcard_and_not_a_body_limit():
    """caddycheck answers both questions about the running proxy correctly.

    It moved out of two heredocs in the deploy script, which ran with the
    workstation's venv, into the container. Each case is one the heredocs got
    wrong once: routes gated by a wildcard reported missing on every run for
    months; the edge's body-size limit counted as a sign-in gate; a too-wide
    matcher on /api/pool-shape invisible to the first question.
    """
    import json
    from .. import caddycheck as cc
    print("\n  caddycheck — the running proxy, judged on the server")
    gate = {"match": [{"path": ["/api/chemical", "/api/chemical" + "/*", "/api/settings"]}],
            "handle": [{"handler": "subroute"}]}
    limit = {"match": [{"path": ["/api/photo"]}, {"not": [{"path": ["/api/pool-shape"]}]}],
             "handle": [{"handler": "request_body"}]}
    cfg = json.dumps({"routes": [gate, limit]})
    want = ["/api/chemical", "/api/chemical/delete", "/api/settings", "/api/export"]
    check("a route under a gated wildcard is gated, and an ungated one is a gap",
          cc.gaps(cfg, want), ["/api/export"])
    check("a body limit and a `not` gate nothing",
          cc.overgated(cfg, ["/api/photo", "/api/pool-shape"]), [])
    wide = json.dumps({"routes": [{"match": [{"path": ["/api/pool-shape" + "/*"]}],
                                   "handle": [{"handler": "subroute"}]}]})
    check("a wildcard over a public route is caught",
          cc.overgated(wide, ["/api/pool-shape/compute"]), ["/api/pool-shape/compute"])
    check("and the routes it checks come from the code",
          (len(cc.private_routes()) > 10, "/api/health" in cc.private_routes(),
           set(cc.public_routes()) & set(cc.private_routes())),
          (True, False, set()))


def t_the_standalone_stack_runs_the_collectors():
    """deploy/compose.yml collects, renders and backs up, not only serves.

    The standalone stack had the server and Caddy and nothing that ran the
    collectors: collect.sh asked for a poolhound-jobs service it did not
    define, and only bootstrap-server.sh installed a crontab. Its guide said
    "that is the whole thing", and an install that followed it served pages
    that never changed. Now the stack defines the jobs service with the same
    lock volume as the server, collect.sh finds deploy/compose.yml from a
    checkout, and install-cron.sh puts the one schedule on the host.
    """
    import shutil
    print("\n  deploy — the standalone stack runs the collectors")
    case = "the standalone stack runs the collectors"
    comp = _read("deploy/compose.yml", case)
    cron = _read("deploy/poolhound-cron", case)
    coll = _read("deploy/collect.sh", case)
    if comp is None or cron is None or coll is None:
        return

    def block(name):
        m = re.search(rf"\n  {name}:\n(.*?)(?=\n  \S|\n\S|\Z)", comp, re.S)
        return m.group(1) if m else ""
    jobs, server = block("poolhound-jobs"), block("poolhound")
    check("the stack defines the jobs service, with a memory limit of its own",
          (bool(jobs), bool(re.search(r"^    mem_limit:", jobs, re.M)), '"jobs"' in jobs),
          (True, True, True))
    check("and both take their locks in the one shared volume",
          ("- poolhound_locks:/run/poolhound" in jobs,
           "- poolhound_locks:/run/poolhound" in server,
           "- /run/poolhound:" in server), (True, True, False))
    check("which is a tmpfs the process owns",
          bool(re.search(r"\n  poolhound_locks:\n    driver_opts:\n(?:      .*\n)*?"
                         r"      o: [^\n]*uid=1010", comp)), True)
    check("collect.sh finds deploy/compose.yml when it runs from a checkout",
          'export COMPOSE_FILE="$PWD/deploy/compose.yml"' in coll, True)
    if not shutil.which("bash"):
        skipped(case, "no bash here to render the schedule with")
        return
    r = subprocess.run(["bash", _path("deploy/install-cron.sh"), "--print"],
                       capture_output=True, text=True, timeout=30)
    got = r.stdout

    def schedule(text):
        return sorted(" ".join(l.split()[:5] + l.split()[7:8])
                      for l in text.splitlines() if re.match(r"[0-9*]", l))
    lines = [l for l in got.splitlines() if re.match(r"[0-9*]", l)]
    check("install-cron.sh renders the one template, every placeholder filled",
          (r.returncode, "@@" in got, schedule(got) == schedule(cron), len(lines) > 0),
          (0, False, True, True))
    check("each job runs the checkout's collect.sh, recording on the host only",
          (all("$STACK/deploy/collect.sh " in l for l in lines),
           f"STACK={os.path.realpath(config.root())}" in got,
           'POOLHOUND_STATUS_DIR=""' in got), (True, True, True))


def t_the_installers_hand_the_pi_a_token_only_it_can_read():
    """install.sh and install-pi.sh: the newcomer's two commands.

    Before them, a standalone server had no agent token at all -- compose.yml
    set no POOLHOUND_AGENT_TOKEN_FILE, so the Pi was refused for ever -- and
    the Pi's first install was nine hand-typed lines that wrote the token
    root-owned, which the agent, running as poolhound, cannot read. The
    rotation runbook said the same. These hold the parts that are easy to undo
    by a tidy-looking edit:

      * the password reaches Caddy over stdin, never `--plaintext`, which
        would put it in the process list and the shell history;
      * the server's token file is 0600 and owned by the containers' user,
        which vault._token_from_file requires, and is handed to the container
        as a compose secret, recreated when it changes (a bind mount of a file
        keeps the old inode);
      * the Pi's zone goes in POOLHOUND_TZ, not TZ: a TZ in the agent's
        environment would make agent.tz_mismatch compare the zone with itself;
      * update-pi.sh refuses a Pi install-pi.sh has not set up, rather than
        installing a unit with no user and no token.
    """
    print("\n  deploy — the installers write the token so only its reader can read it")
    case = "the installers"
    inst = _read("deploy/install.sh", case)
    pi = _read("deploy/install-pi.sh", case)
    upd = _read("deploy/update-pi.sh", case)
    comp = _read("deploy/compose.yml", case)
    if None in (inst, pi, upd, comp):
        return
    check("install.sh hashes the password over stdin, never --plaintext",
          ("--plaintext" in inst,
           bool(re.search(r'printf [^\n]*"\$PASSWORD" "\$PASSWORD"\s*\\\n\s*\| docker run -i '
                          r'--rm "\$CADDY_IMAGE" caddy hash-password', inst))),
          (False, True))
    check("the server's token is 0600 and owned by the containers' user",
          'chown 1010:1010 "$TOKEN" && chmod 0600 "$TOKEN"' in inst, True)
    check("and a new one reaches a running container",
          '(( NEW_TOKEN )) && "${COMPOSE[@]}" up -d --force-recreate poolhound' in inst, True)
    m = re.search(r"\n  poolhound:\n(.*?)(?=\n  \S|\n\S|\Z)", comp, re.S)
    server = m.group(1) if m else ""
    check("compose.yml hands it to the server as a secret",
          ('POOLHOUND_AGENT_TOKEN_FILE: "/run/secrets/agent_token"' in server,
           bool(re.search(r"^    secrets: \[agent_token\]$", server, re.M)),
           bool(re.search(r"^secrets:\n(?:  #.*\n)*  agent_token:\n    file: \./agent\.token$",
                          comp, re.M))),
          (True, True, True))
    check("install-pi.sh writes the Pi's zone as POOLHOUND_TZ, not TZ",
          ("POOLHOUND_TZ=$tz" in pi, bool(re.search(r"^TZ=", pi, re.M))), (True, False))
    check("and the Pi's token 0600, owned by the user the agent runs as",
          'chown poolhound:poolhound "$TOKF.new" && chmod 0600 "$TOKF.new"' in pi, True)
    check("and installs through update-pi.sh, on the Pi itself",
          'PI_HOST=local "$SRC/deploy/update-pi.sh"' in pi, True)
    check("update-pi.sh refuses a Pi that was never set up",
          bool(re.search(r'if ! remote "test -f /etc/poolhound/agent\.env && id -u poolhound'
                         r'[^"]*"; then\n\s+die "this Pi has never been set up', upd)), True)
    if _tracked("deploy/agent.token is ignored") is None:
        return
    r = subprocess.run(["git", "-C", config.root(), "check-ignore", "-q", "--no-index",
                        "deploy/agent.token"], capture_output=True, timeout=30)
    check("and git will never pick the server's token up", r.returncode, 0)


def t_install_pulls_nothing_it_has_not_verified():
    """install.sh uses a published image only after cosign verified where it came from.

    The first version pulled ghcr.io/<owner>/<repo>:<sha> and trusted the
    image's own /app/REVISION -- a file anybody who can push to that package
    writes, and it was read by RUNNING the unverified image. Now: the signed
    SLSA provenance is verified first (this repository's image.yml, this
    commit, one digest), then verified again BY that digest, and only then is
    anything pulled, run or tagged -- by digest, never by the tag a registry
    can move. Read as text, in order, because the order is the whole control.
    """
    print("\n  deploy — install.sh pulls nothing it has not verified")
    inst = _read("deploy/install.sh", "install.sh verifies before it pulls")
    if inst is None:
        return
    att = _shell_function(inst, "attested_digest") or ""
    use = _shell_function(inst, "use_published_image") or ""
    check("the verifier pins issuer, signer workflow and commit, and reads the commit back",
          ("cosign verify-attestation" in att,
           "--certificate-oidc-issuer https://token.actions.githubusercontent.com" in att,
           '--certificate-identity-regexp "$2"' in att,
           '--certificate-github-workflow-sha "$3"' in att,
           '"\\"gitCommit\\":\\"$3\\""' in att,
           "/\\\\.github/workflows/image\\\\.yml@refs/" in use),
          (True,) * 6)
    calls = [m.start() for m in re.finditer(r"attested_digest ", use)]
    docker = [(m.start(), m.group(0)) for m in
              re.finditer(r"docker (?:pull|run|tag|create|image|load)\b[^\n]*", use)]
    check("verified twice, by tag and then by digest, before any docker step",
          (len(calls) == 2 and bool(docker)
           and all(i > calls[-1] for i, _ in docker)), True)
    check("and every docker step names the verified digest, never the tag",
          [line for _, line in docker if '"$pinned"' not in line], [])
    check("and nothing else in install.sh pulls an image",
          len(re.findall(r"docker pull\b", inst)), 1)


def t_the_pools_zone_is_the_deployments_not_the_authors():
    """config.DEPLOY_TZ reads the deployment's zone.

    It was the author's zone, typed as a string, so a pool anywhere else had its
    "today", its schedules and its weather days counted in California, and
    nothing a newcomer could set changed it. POOLHOUND_TZ comes first, for the
    Pi, where TZ must stay unset so the agent can compare the system zone; then
    TZ, which the containers set; then the old default. A value that is not a
    zone name falls back rather than being believed.
    """
    print("\n  config — the pool's zone comes from the deployment")
    from .. import config
    cases = [({}, config.DEFAULT_TZ),
             ({"TZ": "Europe/London"}, "Europe/London"),
             ({"TZ": "UTC"}, "UTC"),
             ({"TZ": ":Australia/Sydney"}, "Australia/Sydney"),
             ({"TZ": "Europe/London", "POOLHOUND_TZ": "America/New_York"}, "America/New_York"),
             ({"TZ": "EST5EDT,M3.2.0,M11.1.0"}, config.DEFAULT_TZ),
             ({"TZ": "Not/AZone"}, config.DEFAULT_TZ),
             ({"TZ": "../../etc/passwd"}, config.DEFAULT_TZ)]
    got = [config._deploy_tz(env) for env, _ in cases]
    check("each environment gives its zone, and nonsense gives the default",
          got, [want for _, want in cases])


def _ignore_the_deployments_zone():
    from .. import config
    real = config._deploy_tz
    config._deploy_tz = lambda env=None: config.DEFAULT_TZ
    return lambda: setattr(config, "_deploy_tz", real)


def t_the_browser_gate_runs_on_the_server_before_the_swap():
    """The deploy drives the new build on the server, and only then swaps it in.

    bin/render and bin/drive ran on the workstation that launched the deploy,
    from its venv, and were skipped on a machine without one. They run in
    deploy/Dockerfile.gate on the server now, between `compose build` and
    `up -d`, so a failing build never replaces the running container -- and no
    deploy script needs a Python environment on the machine that runs it.
    """
    print("\n  deploy — the browser gate runs on the server, before the swap")
    case = "the browser gate runs on the server"
    boot = _read("deploy/bootstrap-server.sh", case)
    pi = _read("deploy/update-pi.sh", case)
    if boot is None or pi is None:
        return
    code = "\n".join(l for l in boot.splitlines() if not l.lstrip().startswith("#"))
    build = code.find("docker compose build poolhound </dev/null")
    gate = code.find("poolhound-gate:local sh -c")
    up = code.find("docker compose up -d poolhound </dev/null")
    check("render and drive run in the gate image between the build and up -d",
          -1 < build < gate < up, True)
    check("a pass is the pass line, not drive's exit status",
          "the page behaves, in a browser" in code[gate:up], True)
    check("--check drives the live page on the server too",
          bool(re.search(r"poolhound-gate:local python /src/bin/drive --url", code)), True)
    check("no deploy script runs a venv on the machine that launched it",
          [n for n, t in (("bootstrap-server.sh", code), ("update-pi.sh", pi))
           if ".venv/bin/python" in t], [])


# ------------------------------------------------------------------ CI
def t_every_ci_job_has_a_time_limit():
    """A job with no timeout-minutes holds a runner for six hours when it hangs.

    The browser gate is the realistic hang: a Playwright page that never
    settles. GitHub's default is 360 minutes, and a red X six hours late is a
    gate nobody waits for.
    """
    print("\n  CI — every job has a time limit")
    d = _path(".github/workflows")
    if not os.path.isdir(d):
        skipped("every CI job has a time limit", ".github/ is not in this tree")
        return
    missing, jobs = [], 0
    for name in sorted(os.listdir(d)):
        if not name.endswith((".yml", ".yaml")):
            continue
        body = open(os.path.join(d, name), encoding="utf-8").read()
        block = body.split("\njobs:\n", 1)[-1] if "\njobs:\n" in body else ""
        # A job is a two-space key under jobs:; its body runs to the next one.
        for m in re.finditer(r"(?m)^  ([A-Za-z0-9_-]+):\n((?:(?:    |\s*#|\s*$).*\n?)*)",
                             block):
            jobs += 1
            if not re.search(r"(?m)^    timeout-minutes:\s*\d+", m.group(2)):
                missing.append(f"{name}:{m.group(1)}")
    check(f"every job sets timeout-minutes ({jobs} job(s))", missing, [])
    check("and some jobs were actually read", jobs >= 3, True)


# The one expression a workflow may hold: the run's own token, as the value of
# an env key, so a step's shell reads it from its environment like any other
# variable. GITHUB_TOKEN is not in a step's environment unless the workflow
# puts it there, and an expression is the only way to; it is minted by GitHub
# for the run and nothing in an event can change it.
_TOKEN_ENV = re.compile(r"^\s+[A-Z][A-Z0-9_]*: \$\{\{ secrets\.GITHUB_TOKEN \}\}\s*$")
# And a step output of THIS workflow, handed to an action as an input: the
# action receives it as a string and no shell parses it. Never `run:` (a shell)
# and never `script:` (actions/github-script evaluates it as JavaScript). An
# output is only as clean as the step that wrote it, so image.yml checks the
# shape of each one before writing it.
_STEP_INPUT = re.compile(r"^\s+(?!run:|script:)[a-z][a-z0-9-]*: "
                         r"\$\{\{ steps\.[a-z][a-z0-9_-]*\.outputs\.[a-z][a-z0-9_-]* \}\}\s*$")
# `${{ }}`, EMPTY, is what the comments write when they say there is none. It
# carries no data, and GitHub refuses it outright in a place it would evaluate.
_EMPTY_EXPR = re.compile(r"\$\{\{\s*\}\}")
_PINNED_USE = re.compile(r"^\s*(?:- )?uses: [A-Za-z0-9_.-]+/[A-Za-z0-9_./-]+@[0-9a-f]{40} # v\S+\s*$")


def t_ci_interpolates_nothing_but_its_own_token():
    """No event field reaches a shell, and every action is pinned to a commit.

    Every documented Actions injection begins with an event field -- a branch
    name, a commit message, a PR title -- interpolated into a shell by `${{ }}`.
    gates.yml said "no ${{ }} anywhere in this file" and nothing checked it.
    image.yml needs three: the registry token can be put in a step's
    environment no other way, and the attestation action takes the image's
    name and digest only as inputs. So the rule is held as: no expression at
    all except `NAME: ${{ secrets.GITHUB_TOKEN }}`, or an action input
    `name: ${{ steps.ID.outputs.KEY }}`, each on a line of its own. Read
    line by line, comments included: a `#` line inside a `run: |` block is
    shell, not YAML, and GitHub evaluates an expression there too.

    And `uses:` is a full commit SHA with the version in a comment, because a
    tag is a mutable pointer in somebody else's repository.
    """
    print("\n  CI — no expression but the run's own token, and every action pinned")
    d = _path(".github/workflows")
    if not os.path.isdir(d):
        skipped("CI interpolates nothing but its own token", ".github/ is not in this tree")
        return
    bad_expr, bad_use, files = [], [], 0
    for name in sorted(os.listdir(d)):
        if not name.endswith((".yml", ".yaml")):
            continue
        files += 1
        for n, line in enumerate(open(os.path.join(d, name), encoding="utf-8"), 1):
            if ("${{" in _EMPTY_EXPR.sub("", line) and not _TOKEN_ENV.match(line)
                    and not _STEP_INPUT.match(line)):
                bad_expr.append(f"{name}:{n}")
            if re.match(r"^\s*(?:- )?uses:", line) and not _PINNED_USE.match(line):
                bad_use.append(f"{name}:{n}")
        if "pull_request_target" in "".join(
                l for l in open(os.path.join(d, name), encoding="utf-8")
                if not l.lstrip().startswith("#")):
            bad_expr.append(f"{name}: pull_request_target")
    check(f"no expression but the token, no pull_request_target ({files} file(s))",
          bad_expr, [])
    check("every action pinned to a commit SHA, version in a comment", bad_use, [])
    # THE IMAGE JOB RUNS IN A PUBLIC REPOSITORY ONLY. In the private one it
    # would spend up to two hours of paid minutes per push on an image that can
    # never be attested, so never pulled. The visibility is the one event
    # field any workflow may read, and only as that job's condition.
    img = os.path.join(d, "image.yml")
    body = open(img, encoding="utf-8").read() if os.path.exists(img) else ""
    events = [l.strip() for l in body.splitlines()
              if "github.event" in l and not l.lstrip().startswith("#")]
    check("image.yml's job runs only where the repository is public, and reads no other event field",
          (bool(re.search(r"(?m)^  image:\n(?:    #.*\n)*    if: github\.event\.repository\."
                          r"visibility == 'public'\n", body)),
           events), (True, ["if: github.event.repository.visibility == 'public'"]))


# ------------------------------------------------------------------ ignore
def t_the_env_file_the_scripts_ask_for_is_never_committable():
    """bootstrap-server.sh says `cp deploy/server.env.example deploy/.env`.

    Both deploy scripts read `.env` before `server.env`, and only the second
    was gitignored -- so following the script's own instruction produced a
    file holding the resource group, the vault name and the server's address
    that `git add -A` would publish.
    """
    print("\n  .gitignore — the env file the scripts ask for")
    if _tracked("the deploy env file is ignored") is None:
        return
    bad = []
    for rel in ("deploy/.env", ".env", "deploy/server.env"):
        r = subprocess.run(["git", "-C", config.root(), "check-ignore", "-q",
                            "--no-index", rel], capture_output=True, timeout=30)
        if r.returncode != 0:
            bad.append(rel)
    check("deploy/.env, .env and deploy/server.env are all ignored", bad, [])


# ------------------------------------------------------------------ the share
def _shell_function(body, name):
    m = re.search(r"(?ms)^" + re.escape(name) + r"\(\) \{.*?^\}\n", body)
    return m.group(0) if m else None


def _gnu_mv_shim(work):
    """A PATH directory whose `mv -Tf -- a b` is rename(2), for a BSD host.

    macOS's mv has no -T. What the case asks about is the shell function's
    choice of operations -- a fresh temp name, then a rename over the target
    -- and rename(2) is exactly what GNU `mv -T` does, so the shim is faithful
    to the server rather than a stand-in for it.
    """
    probe = subprocess.run(["mv", "-T", "--help"], capture_output=True, text=True)
    if probe.returncode == 0 or "illegal option" not in (probe.stderr or ""):
        return None
    import sys
    d = os.path.join(work, "shim")
    os.makedirs(d)
    p = os.path.join(d, "mv")
    with open(p, "w") as f:
        f.write(f"#!{sys.executable}\n"
                "import os, sys\n"
                "a = [x for x in sys.argv[1:] if not x.startswith('-')]\n"
                "if not any('T' in x for x in sys.argv[1:] if x.startswith('-') and x != '--'):\n"
                "    os.execvp('/bin/mv', ['/bin/mv'] + sys.argv[1:])\n"
                "if '-n' in sys.argv or any('n' in x for x in sys.argv[1:] if x.startswith('-') and x != '--'):\n"
                "    if os.path.lexists(a[1]): sys.exit(0)\n"
                "os.replace(a[0], a[1])\n")
    os.chmod(p, 0o755)
    return d


def t_a_status_write_never_follows_a_link_the_container_planted():
    """collect.sh runs as root and wrote `printf > "$d/$TOOL"` into the share.

    The share is writable from inside the container, so a compromised
    container could make .collector-status/watch a link to a file under /etc
    and have the next cron run truncate it as root on the host. The write now
    goes through a fresh temp name and a rename, refuses a directory that is a
    link, and is made as the share's own uid rather than root.
    """
    import shutil
    import tempfile
    print("\n  collect.sh — a status write never follows a planted link")
    body = _read("deploy/collect.sh", "a status write never follows a link")
    if body is None:
        return
    fn = _shell_function(body, "_write_status")
    check("collect.sh defines _write_status", fn is not None, True)
    if fn is None:
        return
    record = _shell_function(body, "record") or ""
    check("the share copy is written as the share's uid, never as root",
          "_as_share_uid" in record and '"$STATUS_DIR"' in record, True)
    work = tempfile.mkdtemp(prefix="poolhound-status-")
    try:
        env = dict(os.environ)
        shim = _gnu_mv_shim(work)
        if shim:
            env["PATH"] = shim + os.pathsep + env.get("PATH", "")
        victim = os.path.join(work, "victim")
        with open(victim, "w") as f:
            f.write("precious\n")
        status = os.path.join(work, "status")
        os.makedirs(status)
        os.symlink(victim, os.path.join(status, "watch"))
        script = fn + '_write_status "$1" "$2" "$3"\n'
        r = subprocess.run(["bash", "-c", script, "_", status, "watch", "a\t0\tok"],
                           capture_output=True, text=True, env=env, timeout=30)
        check("the write succeeds", r.returncode, 0)
        check("the file a planted link pointed at is untouched",
              open(victim).read(), "precious\n")
        target = os.path.join(status, "watch")
        check("the link is replaced by a plain file holding the status",
              (os.path.islink(target), open(target).read()), (False, "a\t0\tok\n"))
        # A DIRECTORY that is a link is refused outright.
        elsewhere = os.path.join(work, "elsewhere")
        os.makedirs(elsewhere)
        linked = os.path.join(work, "linked")
        os.symlink(elsewhere, linked)
        r2 = subprocess.run(["bash", "-c", script, "_", linked, "watch", "x"],
                            capture_output=True, text=True, env=env, timeout=30)
        check("a status directory that is a link is refused",
              (r2.returncode != 0, os.listdir(elsewhere)), (True, []))
    finally:
        shutil.rmtree(work, ignore_errors=True)


# Writes in a deploy script that land on the share. A line holding one of
# these AND a share path must be made through the share's own uid.
_WRITE = re.compile(r"(?:>>?\s*\"?(?P<redir>[^\s\"]+))|\b(?:cp|install|mv|tee|dd)\b")


def _root_writes_into_the_share(text):
    """Lines that write into /mnt/poolhound (or a variable naming it) as root."""
    # A DEFAULT IS STILL THE SHARE. collect.sh's status directory became
    # "${POOLHOUND_STATUS_DIR-/mnt/poolhound/...}", so the standalone stack
    # can turn it off, and a scan that knew only the bare assignment stopped
    # recognising the variable at all.
    share_vars = set(re.findall(
        r"(?m)^\s*([A-Z_][A-Z0-9_]*)=[\"']?(?:\$\{[A-Z_][A-Z0-9_]*:?-)?/mnt/poolhound", text))
    pats = [r"/mnt/poolhound"] + [r"\$\{?" + v + r"\b" for v in share_vars]
    share = re.compile("|".join(pats))
    out = []
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.split(" #", 1)[0]
        if raw.lstrip().startswith("#") or not share.search(line):
            continue
        if "setpriv" in line or "_as_share_uid" in line or "runuser" in line:
            continue
        for m in _WRITE.finditer(line):
            tgt = m.group("redir")
            if tgt is not None:
                if share.search(tgt):
                    out.append(f"{n}: {raw.strip()[:100]}")
            elif share.search(line[m.end():]):
                out.append(f"{n}: {raw.strip()[:100]}")
            break
    return out


def t_no_deploy_script_writes_the_share_as_root():
    """Every host-side write onto the share goes through the share's own uid.

    The two the review found were collect.sh's status record and bootstrap's
    `sudo cp` of config.toml onto the share; either could be pointed at a
    host file by a symlink the container planted. A third would arrive by
    ordinary editing, which is why this is a scan and not a paragraph.
    """
    import glob
    print("\n  deploy — nothing writes the share as root")
    scripts = sorted(glob.glob(os.path.join(config.root(), "deploy", "*.sh")))
    if not scripts:
        skipped("nothing writes the share as root", "no deploy/*.sh in this tree")
        return
    found = []
    for p in scripts:
        rel = os.path.relpath(p, config.root())
        found += [f"{rel}:{x}" for x in
                  _root_writes_into_the_share(open(p, encoding="utf-8").read())]
    check(f"no root write into /mnt/poolhound ({len(scripts)} script(s))", found, [])


def t_the_share_is_mounted_without_symlinks():
    """mfsymlinks let a CIFS client create links on the share; nothing needs it.

    Dropped from the fstab line bootstrap writes, and --check fails a live
    mount that still carries it, because an fstab written before the change
    keeps it until somebody edits the line and remounts.
    """
    print("\n  deploy — the share is mounted without mfsymlinks")
    body = _read("deploy/bootstrap-server.sh", "the share is mounted without mfsymlinks")
    if body is None:
        return
    fstab = [ln for ln in body.splitlines()
             if "/etc/fstab" in ln and "cifs" in ln and not ln.lstrip().startswith("#")]
    check("bootstrap writes one CIFS fstab line", len(fstab), 1)
    check("and it does not carry mfsymlinks",
          any("mfsymlinks" in ln for ln in fstab), False)
    check("and --check grades the LIVE mount's options",
          "findmnt -n -o OPTIONS --target /mnt/poolhound" in body, True)


def t_a_cron_job_cannot_overlap_or_run_forever():
    """An hourly tick against a hung vendor stacked a new pull on every old one.

    collect.sh takes a per-tool `flock -n`, records the ordinary SKIP when the
    previous run still holds it, and bounds every run with `timeout` INSIDE
    the container -- killing the docker client on the host would leave the
    exec'd process running.
    """
    print("\n  collect.sh — one run per tool, and none forever")
    body = _read("deploy/collect.sh", "a cron job cannot overlap or run forever")
    if body is None:
        return
    check("a per-tool lock is taken without waiting",
          bool(re.search(r'exec 9>"\$LOCK_DIR/collect-\$TOOL\.lock"', body))
          and "if ! flock -n 9; then" in body, True)
    check("and a held lock is recorded as a skip, not a failure",
          'runlog.record(sys.argv[1], "skipped"' in body
          and 'record 0 "skipped: previous run still going"' in body, True)
    check("the run is bounded inside the container",
          bool(re.search(r'poolhound-jobs timeout -k \d+ "\$LIMIT" python', body)), True)
    allowed = re.search(r"\n  ([a-z|-]+)\) ;;\n", body)
    tools = allowed.group(1).split("|") if allowed else []
    limits = re.search(r'case "\$TOOL" in\n((?:\s+[a-z|-]+\)\s+LIMIT=\d+ ;;\n)+)esac', body)
    have = set(re.findall(r"([a-z-]+)(?=[|)])", limits.group(1))) if limits else set()
    check("every tool collect.sh accepts has a limit",
          sorted(set(tools) - have) if tools else ["(no tool list)"], [])


def t_workstation_scripts_use_no_fixed_tmp_path():
    """A fixed /tmp name is one another account can plant first, or read.

    bootstrap kept the Entra SSH certificate's config at
    /tmp/poolhound-ssh.config and its logs and the fetched page at other fixed
    names; pull-backup did the same. Both now use a 0700 directory made per
    run with mktemp, and the SSH config lives under ~/.ssh/poolhound.
    """
    print("\n  deploy — no fixed /tmp path on the workstation")
    hits = []
    for rel in ("deploy/bootstrap-server.sh", "deploy/pull-backup.sh"):
        body = _read(rel, f"{rel} uses no fixed /tmp path")
        if body is None:
            return
        for n, ln in enumerate(body.splitlines(), 1):
            if ln.lstrip().startswith("#"):
                continue
            for m in re.finditer(r"/tmp/[A-Za-z]", ln):
                hits.append(f"{rel}:{n}: {ln.strip()[:90]}")
    check("no fixed /tmp/<name> in either script", hits, [])


def t_the_deploy_ships_only_what_git_tracks():
    """The rsync shipped the working tree: .claude/, server.env, stray modules.

    REVISION names a commit, and a payload holding files no commit holds is a
    build that revision cannot describe. The payload is now `git ls-files`
    staged in a private directory, and an untracked file under poolhound/ or
    bin/ stops the deploy.
    """
    print("\n  deploy — the payload is what git tracks")
    body = _read("deploy/bootstrap-server.sh", "the deploy ships only what git tracks")
    if body is None:
        return
    check("the stage is built from git ls-files",
          bool(re.search(r'ls-files -z\s*\\\n[^\n]*\n\s*\| tar -C "\$SRC" --null -T -', body)), True)
    check("and with no option macOS's openrsync refuses",
          "--ignore-missing-args" in body, False)
    check("an untracked file under poolhound/ or bin/ stops the deploy",
          "--untracked-files=all -- poolhound bin" in body, True)
    remote = re.findall(r'rsync -az[^\n]*(?:\\\n[^\n]*)*?"\$HOST_IP:\$STACK/poolhound/src/"', body)
    check("the server receives the stage, never the checkout",
          bool(remote) and all('"$STAGE/"' in r and '"$SRC/"' not in r for r in remote), True)
    check("and REVISION is written into the stage, not the checkout",
          ('> "$STAGE/REVISION"' in body, '> "$SRC/REVISION"' in body), (True, False))


def t_the_backup_freshness_check_believes_no_name_or_mtime():
    """--check aged the newest backup by mtime and ls order, both the container's.

    A touched or future-named file would have presented a stopped backup job
    as fresh. It now takes the newest STAMP, ignores one in the future, skips
    links, and parses no ls output.
    """
    print("\n  deploy — backup freshness believes no planted name")
    body = _read("deploy/bootstrap-server.sh", "backup freshness ignores planted names")
    if body is None:
        return
    line = next((ln for ln in body.splitlines() if ln.lstrip().startswith("'sudo bash -c")
                 and "/var/lib/poolhound/backups/poolhound-" in ln), "")
    check("the local backup's age comes from a glob loop over stamps",
          ("for f in /var/lib/poolhound/backups/poolhound-*.tgz" in line,
           "ls -t" in line, "stat -c %Y" in line), (True, False, False))
    check("and a stamp in the future is ignored",
          '[ "$e" -le $((now + 3600)) ] || continue' in line, True)


def _merge_block():
    body = _read("deploy/bootstrap-server.sh", "the compose merge")
    if body is None:
        return None
    m = re.search(r"python3 - <<'PY'\n(.*?)\nPY\n", body, re.S)
    return m.group(1) if m else ""


def t_the_compose_merge_is_backed_up_validated_and_mount_aware():
    """bootstrap rewrote the host's compose.yml in place, with nothing kept.

    That file is the host's whole stack and is not in version control. The
    merge now writes a timestamped .bak, validates the candidate with docker
    compose before replacing anything, and renames it into place. Volumes are
    compared on their CONTAINER path, so an operator's own host path for /data
    is kept rather than joined by a second mount of the same target.
    """
    import shutil
    import sys
    import tempfile
    print("\n  deploy — the compose merge keeps a copy, validates, and knows mounts")
    block = _merge_block()
    if block is None:
        return
    check("the merge block is where this expects it", bool(block), True)
    if not block:
        return
    frag = _path("deploy/compose.poolhound.yml")
    work = tempfile.mkdtemp(prefix="poolhound-merge2-")
    try:
        target = os.path.join(work, "compose.yml")
        original = ('services:\n  poolhound:\n    image: poolhound:local\n'
                    '    environment:\n      POOLHOUND_DATA: "/data"\n'
                    '      POOLHOUND_PUBLIC_HOST: "pool.example"\n'
                    '    volumes:\n      - /srv/elsewhere:/data\n'
                    '  # -- the next service --\n'
                    '  other:\n    image: other\n'
                    '\nnetworks:\n  poolhound_edge:\n'
                    '\nvolumes:\n  kuma_data:\n')
        with open(target, "w") as f:
            f.write(original)
        script = os.path.join(work, "merge.py")
        with open(script, "w") as f:
            f.write(block.replace("$STACK/compose.yml", target)
                    .replace("$STACK/poolhound/src/deploy/compose.poolhound.yml", frag)
                    .replace(r"\${REVISION:-unknown}", "${REVISION:-unknown}"))
        env = {k: v for k, v in os.environ.items() if k != "POOLHOUND_MERGE_VALIDATE"}
        r = subprocess.run([sys.executable, script], capture_output=True, text=True,
                           env=env, timeout=60)
        check("the merge runs", r.returncode, 0)
        got = open(target).read()
        def svc(name):
            m = re.search(rf"\n  {name}:\n(.*?)(?=\n  \S|\Z)", got, re.S)
            return m.group(1) if m else ""
        check("the operator's own host path for /data is the server's only /data mount",
              (svc("poolhound").count(":/data\n"), "- /srv/elsewhere:/data" in svc("poolhound")),
              (1, True))
        check("and the cron jobs' container writes the same history, not a second one",
              [l.strip() for l in svc("poolhound-jobs").splitlines() if l.endswith(":/data")],
              ["- /srv/elsewhere:/data"])
        check("and is told what the server is told, not a variable the host may not set",
              [l.strip() for l in svc("poolhound-jobs").splitlines()
               if l.strip().startswith("POOLHOUND_PUBLIC_HOST:")],
              ['POOLHOUND_PUBLIC_HOST: "pool.example"'])
        baks = [f for f in os.listdir(work) if f.startswith("compose.yml.") and f.endswith(".bak")]
        check("a timestamped copy of the old file is kept",
              len(baks) == 1 and open(os.path.join(work, baks[0])).read() == original, True)
        check("and no temp file is left behind",
              [f for f in os.listdir(work) if f.endswith(".new")], [])
        # A host block from before the image went read-only gains the lock
        # volume WITH the variable that points at it -- one without the other
        # breaks every write -- and the volume is defined, owned by the process.
        check("an existing host gains the lock volume, read_only and the variable",
              ("- poolhound_locks:/run/poolhound" in got, "    read_only: true" in got,
               "POOLHOUND_LOCK_DIR" in got), (True, True, True))
        check("and the volume is a tmpfs the process owns",
              bool(re.search(r"\n  poolhound_locks:\n    driver_opts:\n(?:      .*\n)*?"
                             r"      o: [^\n]*uid=1010", got)), True)
        check("the server mounts the lock volume once, and the jobs service is a service",
              (svc("poolhound").count("poolhound_locks:/run/poolhound"),
               got.index("\n  poolhound-jobs:\n") < got.index("\n  other:\n")
               < got.index("\nnetworks:\n")),
              (1, True))
        check("and the cron jobs' own container is added, with its own memory",
              bool(re.search(r"\n  poolhound-jobs:\n(?:    .*\n|      .*\n)*?    mem_limit:", got)),
              True)
        before = got
        subprocess.run([sys.executable, script], capture_output=True, text=True,
                       env=env, timeout=60)
        check("and a second merge changes nothing", open(target).read(), before)
        for f in os.listdir(work):
            if f.endswith(".bak"):
                os.unlink(os.path.join(work, f))

        # A candidate docker compose refuses leaves the host's file alone.
        with open(target, "w") as f:
            f.write(original)
        shim = os.path.join(work, "bin")
        os.makedirs(shim)
        with open(os.path.join(shim, "docker"), "w") as f:
            f.write("#!/bin/sh\necho 'refused by the test' >&2\nexit 1\n")
        os.chmod(os.path.join(shim, "docker"), 0o755)
        env2 = dict(env, POOLHOUND_MERGE_VALIDATE="1",
                    PATH=shim + os.pathsep + env.get("PATH", ""))
        r2 = subprocess.run([sys.executable, script], capture_output=True, text=True,
                            env=env2, timeout=60)
        check("a merge docker compose refuses stops the deploy", r2.returncode != 0, True)
        check("and leaves the host's compose.yml exactly as it was",
              open(target).read(), original)
    finally:
        shutil.rmtree(work, ignore_errors=True)


# ------------------------------------------------------------------ the image
def _lock_entries(text):
    """{name: (version, hash count)} from a hashed requirements file, plus any
    requirement line that is not an exact pin."""
    entries, loose = {}, []
    joined = re.sub(r"\\\n", " ", text)
    for ln in joined.splitlines():
        s = ln.split(" #", 1)[0].strip()
        if not s or s.startswith(("#", "--index-url", "--extra-index-url")):
            continue
        m = re.match(r"([A-Za-z0-9_.-]+)==([^\s;]+)", s)
        if not m:
            loose.append(s[:60])
            continue
        entries[m.group(1).lower().replace("_", "-")] = (
            m.group(2), len(re.findall(r"--hash=sha256:[0-9a-f]{64}", s)))
    return entries, loose


def t_every_dependency_is_locked_with_hashes():
    """Nine pins, and eleven transitives floating where osv-scanner cannot see.

    urllib3, botocore, s3transfer, jmespath, python-dateutil, six,
    charset-normalizer, cffi and pycparser were whatever PyPI served on the
    day the image was built. The lock now names every package with a hash and
    the image installs it with --require-hashes, so a package nobody pinned
    cannot arrive and a re-uploaded file cannot be installed.
    """
    print("\n  dependencies — every package locked, with hashes")
    lock = _read("deploy/requirements.txt", "every dependency is locked with hashes")
    want = _read("deploy/requirements.in", "every dependency is locked with hashes")
    docker = _read("deploy/Dockerfile", "every dependency is locked with hashes")
    if lock is None or want is None or docker is None:
        return
    entries, loose = _lock_entries(lock)
    check("every requirement line is an exact pin", loose, [])
    check("and every pin carries a hash",
          sorted(n for n, (_, h) in entries.items() if h == 0), [])
    check(f"the transitives are in it ({len(entries)} packages)",
          {"urllib3", "botocore", "s3transfer", "jmespath", "python-dateutil",
           "six", "charset-normalizer", "cffi", "pycparser"} <= set(entries), True)
    intent, _ = _lock_entries(want)
    check("every version requirements.in asks for is the version locked",
          sorted(n for n, (v, _) in intent.items() if entries.get(n, ("",))[0] != v), [])
    check("and the image refuses anything without a matching hash",
          bool(re.search(r"pip install[^\n]*--require-hashes", docker))
          and "-r /tmp/requirements.txt" in docker, True)


def t_the_base_images_are_pinned_by_digest():
    """A tag is a pointer somebody else moves; a rebuild should not change base."""
    print("\n  images — pinned by digest")
    docker = _read("deploy/Dockerfile", "the base images are pinned by digest")
    if docker is None:
        return
    froms = re.findall(r"(?m)^FROM\s+(\S+)", docker)
    check("every FROM names a digest",
          [f for f in froms if not re.search(r"@sha256:[0-9a-f]{64}$", f)], [])
    bad = []
    for rel in ("deploy/compose.yml", "deploy/compose.poolhound.yml",
                "deploy/compose.tunnel.yml"):
        p = _path(rel)
        if not os.path.exists(p):
            continue
        for img in re.findall(r"(?m)^\s+image:\s*(\S+)", open(p, encoding="utf-8").read()):
            if img.startswith(("caddy", "python", "cloudflare/")) and "@sha256:" not in img:
                bad.append(f"{rel}: {img}")
    check("and every third-party image a compose file pulls", bad, [])


def t_the_tunnel_publishes_nothing_and_its_only_door_is_caddy():
    """No open ports means none, and the tunnel reaches Caddy and nothing else.

    deploy/compose.tunnel.yml is the overlay install.sh adds when deploy/.env
    holds a TUNNEL_TOKEN, and each of its properties is one line somebody could
    edit away while the stack kept serving. Caddy's 80 and 443 are RESET, not
    added to: the point of the mode is that nothing listens on the internet.
    cloudflared is on a network poolhound is NOT on: the tunnel's target is
    typed into Cloudflare's dashboard, and pointed at poolhound:8787 it would
    otherwise skip the sign-in, the header strips and the proxy secret -- this
    makes that name fail to resolve instead. And the token reaches cloudflared
    through its environment, never its command line, where `ps` shows it to
    every user on the host.

    install.sh's half: the prompt is silent, like the password's, and no line
    that prints anything names the variable holding the token.
    """
    print("\n  deploy — the tunnel publishes nothing, and its only door is Caddy")
    case = "the tunnel publishes nothing and its only door is Caddy"
    tun = _read("deploy/compose.tunnel.yml", case)
    inst = _read("deploy/install.sh", case)
    if tun is None or inst is None:
        return

    def block(name):
        m = re.search(rf"\n  {name}:\n(.*?)(?=\n  \S|\n\S|\Z)", tun, re.S)
        return m.group(1) if m else ""
    caddy, cfd = block("caddy"), block("cloudflared")
    check("Caddy's published ports are reset to none",
          re.findall(r"(?m)^    ports:.*$", caddy), ["    ports: !reset []"])
    check("and that is the only ports line in the overlay",
          len(re.findall(r"(?m)^\s+ports:", tun)), 1)
    check("cloudflared is on the tunnel network and no other",
          re.findall(r"(?m)^    networks:.*$", cfd), ["    networks: [tunnel]"])
    check("which Caddy is on, and poolhound is not",
          (re.findall(r"(?m)^    networks:.*$", caddy),
           re.findall(r"(?m)^    networks:.*$", block("poolhound"))),
          (["    networks: [default, tunnel]"], []))
    cmd = re.findall(r"(?m)^    command:.*$", cfd)
    check("the token comes from cloudflared's environment, never its command line",
          (len(cmd), any("token" in c.lower() or "$" in c for c in cmd),
           '      TUNNEL_TOKEN: "${TUNNEL_TOKEN:?' in cfd),
          (1, False, True))
    prompts = re.findall(r'(?m)^\s*read\b[^\n]*Tunnel token[^\n]*$', inst)
    check("install.sh asks for the token silently",
          (len(prompts) > 0, [p for p in prompts if " -s " not in p]), (True, []))
    loud = re.compile(r"\b(echo|printf|ok|warn|die|bad|c)\b\s")
    check("and no line that prints names the variable holding it",
          [l.strip() for l in inst.splitlines()
           if "TUNNEL_TOKEN_NEW" in l and loud.search(l)], [])
    check("the overlay is used only when .env holds a token",
          bool(re.search(r'if tunnel_on; then COMPOSE\+=\(-f "\$D/compose\.tunnel\.yml"\); fi',
                         inst)), True)


def _caddy_code(text):
    """Caddyfile text without comments or blank lines, one directive a line."""
    out = []
    for line in text.splitlines():
        s = line.split("#", 1)[0].strip() if not line.strip().startswith("#") else ""
        if s:
            out.append(s)
    return out


def t_the_tunnel_sends_plain_http_back_before_any_sign_in():
    """Behind a tunnel, a password is never asked for over plain http.

    In tunnel mode Caddy serves http to cloudflared, so its own http→https
    redirect is gone: a visitor who reached Cloudflare over http would be
    challenged for the basic-auth password and send it, and the session
    cookie, across the internet in clear. deploy/caddy/edge-tunnel.caddyfile
    redirects (308, to a literal https) anything that is not BOTH from the
    tunnel network (or loopback) AND marked https by Cloudflare's Cf-Visitor;
    the vhost imports it as the FIRST line of its route, before the strips and
    before any sign-in; and compose.tunnel.yml is what mounts it. And the
    forward-auth snippet's sign-in redirect names `https`, never {scheme},
    which is `http` on every request in this mode.
    """
    print("\n  deploy — behind a tunnel, plain http is sent back before any sign-in")
    case = "the tunnel sends plain http back before any sign-in"
    edge = _read("deploy/caddy/edge-tunnel.caddyfile", case)
    vhost = _read("deploy/poolhound.caddy", case)
    tun = _read("deploy/compose.tunnel.yml", case)
    fwd = _read("deploy/caddy/auth-forward.caddy", case)
    if None in (edge, vhost, tun, fwd):
        return
    code = _caddy_code(edge)
    check("the edge redirects whatever is not a tunnel request marked https",
          code[:5], ["@not_https_visit not {",
                     "remote_ip {$POOLHOUND_TUNNEL_CIDR} 127.0.0.1/32",
                     "header Cf-Visitor *https*", "}",
                     "redir @not_https_visit https://{host}{uri} 308"])
    v = _caddy_code(vhost)
    i = v.index("route {") if "route {" in v else -1
    check("and the vhost splices it in as the first line of its route",
          v[i + 1] if i >= 0 else None, "import /etc/caddy/edge/*.caddyfile")
    check("which only the tunnel overlay mounts",
          "- ./caddy/edge-tunnel.caddyfile:/etc/caddy/edge/tunnel.caddyfile:ro" in tun, True)
    check("no redirect is built from {scheme}",
          [l for l in _caddy_code(fwd) + code + v if "redir" in l and "{scheme}" in l], [])


def t_only_the_tunnel_is_believed_about_the_client():
    """CF-Connecting-IP is believed from the pinned tunnel subnet, and only there.

    In tunnel mode every request reaches Caddy from cloudflared, so without
    help the per-client limits are one bucket for the internet. The fix trusts
    a header, which is only safe if exactly one peer can send it: the tunnel
    network's subnet is pinned in compose.tunnel.yml, that one spelling is what
    the network uses and what Caddy is told, Caddyfile.tunnel trusts it and no
    wider range (private_ranges would include the bridge poolhound is on), and
    the ordinary Caddyfile -- every deployment that is not a tunnel -- trusts
    nothing and reads no client header at all.
    """
    print("\n  deploy — only the tunnel is believed about the client")
    case = "only the tunnel is believed about the client"
    tun = _read("deploy/compose.tunnel.yml", case)
    ct = _read("deploy/caddy/Caddyfile.tunnel", case)
    base = _read("deploy/caddy/Caddyfile", case)
    if None in (tun, ct, base):
        return
    t = _caddy_code(ct)
    check("Caddyfile.tunnel trusts the pinned tunnel subnet and nothing else",
          [l for l in t if l.startswith("trusted_proxies")],
          ["trusted_proxies static {$POOLHOUND_TUNNEL_CIDR}"])
    check("and reads the client from CF-Connecting-IP",
          [l for l in t if l.startswith("client_ip_headers")],
          ["client_ip_headers CF-Connecting-IP"])
    check("the ordinary Caddyfile does neither",
          [l for l in _caddy_code(base)
           if l.startswith(("trusted_proxies", "client_ip_headers"))], [])
    anchor = re.search(r'(?m)^x-tunnel-subnet: &tunnel_subnet "\$\{TUNNEL_SUBNET:-'
                       r'(\d+\.\d+\.\d+\.\d+/(\d+))\}"$', tun)
    check("the subnet is pinned once, and is small",
          bool(anchor) and int(anchor.group(2)) >= 24, True)
    check("and that one spelling is both the network's and Caddy's",
          ("        - subnet: *tunnel_subnet" in tun,
           "      POOLHOUND_TUNNEL_CIDR: *tunnel_subnet" in tun,
           "- ./caddy/Caddyfile.tunnel:/etc/caddy/Caddyfile:ro" in tun),
          (True, True, True))


def t_the_process_cannot_rewrite_its_own_code():
    """/app was chown'd to the runtime user, so the server could edit what cron runs.

    The image is now root-owned and read-only to uid 1010, and the service runs
    with a read-only root filesystem: every path it writes is a mount of its
    own, including the tmpfs that holds the writers' lock files.
    """
    print("\n  image — the process cannot rewrite its own code")
    docker = _read("deploy/Dockerfile", "the process cannot rewrite its own code")
    frag = _read("deploy/compose.poolhound.yml", "the process cannot rewrite its own code")
    if docker is None or frag is None:
        return
    check("nothing under /app is chown'd to the runtime user",
          re.findall(r"chown[^\n]*poolhound[^\n]*/app\S*", docker), [])
    check("the service runs with a read-only root filesystem",
          bool(re.search(r"(?m)^    read_only: true$", frag)), True)
    lock_dir = re.search(r'POOLHOUND_LOCK_DIR:\s*"([^"]+)"', frag)
    boot = _read("deploy/bootstrap-server.sh", "the process cannot rewrite its own code") or ""
    check("the lock directory is set, and is the shared lock volume",
          bool(lock_dir) and bool(re.search(
              r"(?m)^      - poolhound_locks:" + re.escape(lock_dir.group(1)) + "$", frag)),
          True)
    check("which the deploy defines as a tmpfs the process owns",
          "o: size=1m,uid=1010,gid=1010,mode=0700" in boot, True)


def t_an_unusable_lock_dir_falls_back_rather_than_refusing_every_write():
    """POOLHOUND_LOCK_DIR set before its tmpfs exists must not stop the pool.

    A host whose compose gained the variable but not the mount would have
    refused every dose and every sample with an OSError from makedirs.
    """
    import tempfile
    import shutil
    from .. import locking
    print("\n  locking — an unusable POOLHOUND_LOCK_DIR falls back, loudly")
    work = tempfile.mkdtemp(prefix="poolhound-lockdir-")
    keep = os.environ.get("POOLHOUND_LOCK_DIR")
    try:
        blocker = os.path.join(work, "a-file-not-a-directory")
        with open(blocker, "w") as f:
            f.write("x")
        os.environ["POOLHOUND_LOCK_DIR"] = blocker
        got = None
        try:
            with locking.exclusive(work, "probe", timeout=2):
                got = locking.lock_dir(work)
        except Exception as e:                       # noqa: BLE001
            got = f"raised {type(e).__name__}"
        check("a lock is still taken", isinstance(got, str) and os.path.isdir(got), True)
        check("and not under the unusable directory",
              isinstance(got, str) and not got.startswith(blocker), True)
        good = os.path.join(work, "locks")
        os.makedirs(good)
        os.environ["POOLHOUND_LOCK_DIR"] = good
        check("a usable POOLHOUND_LOCK_DIR is honoured",
              locking.lock_dir(work).startswith(good + os.sep), True)
    finally:
        if keep is None:
            os.environ.pop("POOLHOUND_LOCK_DIR", None)
        else:
            os.environ["POOLHOUND_LOCK_DIR"] = keep
        shutil.rmtree(work, ignore_errors=True)


# ------------------------------------------------------------------ backups
_DATA_FILE = re.compile(r"[\"']([.A-Za-z0-9_-]+\.(?:csv|json|toml))[\"']")


def _data_files_named_in_source():
    """Every data-file name a writer or reader in the package spells."""
    import glob
    root = config.root()
    found = set()
    for p in sorted(glob.glob(os.path.join(root, "poolhound", "*.py"))
                    + glob.glob(os.path.join(root, "poolhound", "page", "*"))
                    + glob.glob(os.path.join(root, "bin", "*"))):
        base = os.path.basename(p)
        if base.startswith("checks_") or base in ("selftest.py", "seams.py") or not os.path.isfile(p):
            continue
        try:
            text = open(p, encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        found |= set(_DATA_FILE.findall(text))
    return found


def t_every_data_file_has_a_backup_decision():
    """schedules.json and scenes.json were in no backup list at all.

    A person's schedules and scenes, saved through the page, lived only on
    the share. config.DURABLE_FILES now owns what bin/backup takes and
    config.NOT_BACKED_UP says why each other file is left out; every file
    name the source spells must be in exactly one of them, so a new one
    arrives with a decision instead of a gap.
    """
    print("\n  backup — every data file has a decision")
    durable, skipped_ = set(config.DURABLE_FILES), set(config.NOT_BACKED_UP)
    named = _data_files_named_in_source()
    check(f"every data file named in the source is decided ({len(named)} names)",
          sorted(named - durable - skipped_), [])
    check("and none is decided both ways", sorted(durable & skipped_), [])
    check("schedules and scenes are backed up",
          {"schedules.json", "scenes.json"} <= durable, True)
    p = _path("bin/backup")
    if os.path.exists(p):
        body = open(p, encoding="utf-8").read()
        check("bin/backup reads the one list rather than its own",
              ("config.DURABLE_FILES" in body, "EXTRA = (" in body), (True, False))
    else:
        skipped("bin/backup reads config.DURABLE_FILES", "bin/ is not in this tree")


def _bk():
    from .collection import load_backup
    return load_backup()


def _with_data(work, rows):
    data = os.path.join(work, "data")
    os.makedirs(data, exist_ok=True)
    with open(os.path.join(data, "samples.csv"), "w") as f:
        f.write("ts,x\n" + "".join(f"2026-11-0{i % 9 + 1}T00:00:00,{i}\n" for i in range(rows)))
    return data


def t_a_backup_is_whole_or_absent_and_never_shrinks():
    """The tarball was opened at its final name and only checked for samples.csv.

    A run killed half way left a truncated poolhound-*.tgz that --check
    graded fresh and pull-backup shipped off the host. It is now written to a
    hidden .part, reopened and listed, and renamed only then -- and refused
    outright when samples.csv, which is append-only, holds fewer rows than the
    previous tarball did.
    """
    import shutil
    import tempfile
    print("\n  backup — whole or absent, and never smaller than the last")
    bk = _bk()
    if bk is None:
        skipped("a backup is whole or absent", "bin/ is not in this tree")
        return
    work = tempfile.mkdtemp(prefix="poolhound-bk2-")
    keep = os.environ.get("POOLHOUND_DATA")
    try:
        data = _with_data(work, 6)
        os.environ["POOLHOUND_DATA"] = data
        out = os.path.join(work, "out")
        first = bk.run({}, out=out)
        check("a run leaves one tarball and no .part",
              (len([f for f in os.listdir(out) if f.endswith(".tgz")]),
               [f for f in os.listdir(out) if f.endswith(".part")]), (1, []))
        # A run that dies after the tar is written and before it is accepted.
        real = bk.verify

        def dies(*a, **k):
            raise SystemExit("killed by the test")
        bk.verify = dies
        try:
            try:
                bk.run({}, out=os.path.join(work, "killed"))
            except SystemExit:
                pass
        finally:
            bk.verify = real
        killed = os.path.join(work, "killed")
        check("a run that dies leaves no tarball under the final name, and no .part",
              sorted(os.listdir(killed)) if os.path.isdir(killed) else [], [])
        # THE HISTORY SHRANK.
        _with_data(work, 2)
        import time as _t
        _t.sleep(1.1)                         # a distinct stamp
        refused = ""
        try:
            bk.run({}, out=out)
        except SystemExit as e:
            refused = str(e)
        check("a samples.csv smaller than the last tarball's is refused",
              "REFUSING" in refused and "shrunk" in refused, True)
        check("and the good tarball is the only one accepted",
              sorted(f for f in os.listdir(out) if f.endswith(".tgz")),
              [os.path.basename(first["path"])])
        q = os.path.join(out, "quarantine")
        check("the shrunken copy is kept in quarantine/, not deleted",
              len(os.listdir(q)) if os.path.isdir(q) else 0, 1)
        # A PLANTED FUTURE NAME holding a bigger history must not become the
        # baseline that refuses every honest backup after it.
        _with_data(work, 6)
        import tarfile as _tf
        big = os.path.join(work, "big.csv")
        with open(big, "w") as f:
            f.write("ts,x\n" + "x,1\n" * 500)
        with _tf.open(os.path.join(out, "poolhound-29991231-000000.tgz"), "w:gz") as tf:
            tf.add(big, arcname="samples.csv")
        _t.sleep(1.1)
        ok_run = ""
        try:
            bk.run({}, out=out)
        except SystemExit as e:
            ok_run = str(e)
        check("a future-named tarball is not the baseline", ok_run, "")
        newest_p, _ = bk.newest(out)
        check("and newest() does not believe its name",
              os.path.basename(newest_p or ""), sorted(
                  f for f in os.listdir(out)
                  if f.endswith(".tgz") and not f.startswith("poolhound-2999"))[-1])
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if keep is None:
            os.environ.pop("POOLHOUND_DATA", None)
        else:
            os.environ["POOLHOUND_DATA"] = keep


def t_backup_retention_keeps_weeks_and_months_not_just_thirty_days():
    """Nothing older than thirty days survived, so a slow corruption had no copy.

    Thirty days of dailies, then the newest of each of eight weeks and twelve
    months, and always the newest whatever its age -- by the stamp in the
    name, never by mtime.
    """
    import datetime as _dt
    import shutil
    import tempfile
    print("\n  backup — retention keeps weeks and months")
    bk = _bk()
    if bk is None:
        skipped("backup retention", "bin/ is not in this tree")
        return
    work = tempfile.mkdtemp(prefix="poolhound-keep-")
    try:
        now = _dt.datetime(2026, 11, 13, 3, 0, 0)
        for d in range(0, 500):
            ts = now - _dt.timedelta(days=d)
            open(os.path.join(work, ts.strftime("poolhound-%Y%m%d-024000.tgz")), "w").close()
        open(os.path.join(work, "unrelated.tgz"), "w").close()
        # A planted future name must not take the "newest" slot from the real
        # copies; it is not ours, so it is neither counted nor deleted.
        open(os.path.join(work, "poolhound-29991231-000000.tgz"), "w").close()
        bk.prune(work, now=now)
        check("a future-stamped name is left out of the reckoning",
              os.path.exists(os.path.join(work, "poolhound-29991231-000000.tgz")), True)
        left = sorted(f for f in os.listdir(work)
                      if f.startswith("poolhound-") and not f.startswith("poolhound-2999"))
        stamps = [_dt.datetime.strptime(f[10:25], "%Y%m%d-%H%M%S") for f in left]
        recent = [s for s in stamps if now - s <= _dt.timedelta(days=30)]
        check("every daily from the last thirty days is kept", len(recent), 30)
        check("something older than thirty days is kept",
              any(now - s > _dt.timedelta(days=60) for s in stamps), True)
        check("nothing older than about a year is kept",
              all(now - s < _dt.timedelta(days=400) for s in stamps), True)
        check("and the total is bounded", len(left) <= 30 + 8 + 12, True)
        check("a file that is not ours is never touched",
              os.path.exists(os.path.join(work, "unrelated.tgz")), True)
        # The newest survives however old it is.
        lone = os.path.join(work, "lone")
        os.makedirs(lone)
        open(os.path.join(lone, "poolhound-20250101-024000.tgz"), "w").close()
        bk.prune(lone, now=now)
        check("the newest tarball is kept whatever its age", os.listdir(lone),
              ["poolhound-20250101-024000.tgz"])
    finally:
        shutil.rmtree(work, ignore_errors=True)


def t_the_workstation_copy_prunes_by_count_and_refuses_a_shrink():
    """pull-backup pruned by mtime alone and checked only that samples.csv existed.

    A laptop asleep for five weeks would have woken and deleted every copy.
    It now keeps the newest N by name plus one a month, refuses a tarball whose
    samples.csv is shorter than the last one's, and keeps its ssh alive.
    """
    import shutil
    import tempfile
    print("\n  pull-backup — prune by count, refuse a shrink")
    body = _read("deploy/pull-backup.sh", "the workstation copy prunes by count")
    if body is None:
        return
    check("ssh carries ServerAlive options",
          "-o ServerAliveInterval=15 -o ServerAliveCountMax=4" in body, True)
    check("a shrunken samples.csv is refused before it is kept",
          'if [ "${then_n:-0}" -gt 0 ] && [ "${now_n:-0}" -lt "$then_n" ]; then' in body, True)
    check("nothing is pruned by mtime", "-mtime" in body, False)
    fns = [_shell_function(body, n) for n in
           ("mtime_of", "month_of", "stamp_epoch", "local_copies", "prune_copies")]
    check("the prune helpers are defined", all(fns), True)
    if not all(fns):
        return
    fn = "".join(fns)
    import time as _time
    work = tempfile.mkdtemp(prefix="poolhound-pull-")
    try:
        # Ten arrivals this month, then one copy in each of ten earlier
        # months -- arrival time, not the name, is what orders them.
        now = _time.time()
        day = 86400
        made = []
        for i in range(10):
            made.append((f"poolhound-202611{i + 1:02d}-024000.tgz", now - (10 - i) * 3600))
        for m in range(1, 11):
            made.append((f"poolhound-2026{m:02d}15-024000.tgz", now - (40 + 31 * (10 - m)) * day))
        # A PLANTED NAME: the stamp says 2999, but it arrived long ago.
        made.append(("poolhound-29991231-000000.tgz", now - 400 * day))
        for n, mt in made:
            fp = os.path.join(work, n)
            open(fp, "w").close()
            os.utime(fp, (mt, mt))
        open(os.path.join(work, "poolhound-20261112-024000.tgz.part"), "w").close()
        r = subprocess.run(["bash", "-c", fn + 'prune_copies "$1"', "_", work],
                           capture_output=True, text=True, timeout=30,
                           env=dict(os.environ, KEEP_N="5", KEEP_MONTHS="4"))
        left = sorted(f for f in os.listdir(work) if f.endswith(".tgz"))
        check("the five newest ARRIVALS are kept",
              [f"poolhound-202611{d:02d}-024000.tgz" for d in range(6, 11)]
              == [f for f in left if f.startswith("poolhound-202611")], True)
        check("a future-stamped name does not displace them, and is pruned",
              "poolhound-29991231-000000.tgz" in left, False)
        check("plus the newest arrival of each older month, up to the limit",
              len(left), 5 + 3)
        check("and a .part is never touched",
              os.path.exists(os.path.join(work, "poolhound-20261112-024000.tgz.part")), True)
        check("it says how many it removed", r.stdout.strip(), str(len(made) - 8))
    finally:
        shutil.rmtree(work, ignore_errors=True)


def t_the_workstation_refuses_a_planted_future_name():
    """The server's backup directory is the container's to write.

    A compromised container could create poolhound-29991231-000000.tgz; chosen
    as "the newest" it would have been pulled, become the shrink baseline and
    refused every honest pull after it. choose_newest() refuses a stamp more
    than an hour ahead of this clock and still picks the real newest; the run
    then fails loudly. A shrink is quarantined, not deleted, and the baseline
    stays the last ACCEPTED copy.
    """
    import datetime as _dt
    print("\n  pull-backup — a planted future name is refused")
    body = _read("deploy/pull-backup.sh", "the workstation refuses a planted name")
    if body is None:
        return
    fns = [_shell_function(body, n) for n in ("stamp_epoch", "choose_newest")]
    check("choose_newest is defined", all(fns), True)
    if not all(fns):
        return
    real = (_dt.datetime.now() - _dt.timedelta(days=1)).strftime("poolhound-%Y%m%d-024000.tgz")
    older = (_dt.datetime.now() - _dt.timedelta(days=2)).strftime("poolhound-%Y%m%d-024000.tgz")
    names = "\n".join([older, "poolhound-29991231-000000.tgz", real, "evil;rm.tgz"]) + "\n"
    script = 'warn(){ printf "%s\\n" "$*"; }\n' + "".join(fns) + "choose_newest\n"
    r = subprocess.run(["bash", "-c", script], input=names, capture_output=True,
                       text=True, timeout=30)
    check("the real newest is chosen", r.stdout.strip(), real)
    check("and the run is told a name was planted", r.returncode, 3)
    check("the shrink baseline and the order are by arrival, never by name",
          ('prev=$(local_copies "$DEST" | head -1 | cut -f2-)' in body,
           "| sort | tail -1" in body), (True, False))
    check("a shrunken copy goes to quarantine/, not the bin",
          'mv -f "$part" "$DEST/quarantine/$name"' in body, True)
    check("no ls output is parsed", re.search(r"\bls -[1t]", body) is None, True)


def t_no_tracked_file_names_a_home_directory():
    """The launchd plist carried one person's home directory four times.

    It is a template now, filled at install. The publishable-repo check
    matched hostnames and server.env values; a /Users/<name>/ or
    /home/<name>/ path is the same leak by another route, so it is scanned
    for here, with the generic names (Azure's default admin, CI's runner,
    the Pi's default user) allowed.
    """
    print("\n  publishable — no tracked file names a home directory")
    files = _tracked("no tracked file names a home directory")
    if files is None:
        return
    generic = {"azureuser", "runner", "pi", "user", "you", "name", "USER", "username"}
    pat = re.compile(r"/(?:" + "Us" + "ers|ho" + "me)/([A-Za-z0-9._-]+)/")
    hits = []
    for rel in files:
        if rel.endswith((".png", ".webp", ".jpg", ".ico", ".pyc", ".heic", ".enc")):
            continue
        try:
            text = open(os.path.join(config.root(), rel), encoding="utf-8").read()
        except (OSError, UnicodeDecodeError):
            continue
        for m in pat.finditer(text):
            if m.group(1) not in generic:
                hits.append(f"{rel}: {m.group(0)}")
    check(f"no personal home directory in a tracked file ({len(files)} files)",
          sorted(set(hits))[:10], [])


# ------------------------------------------------------------------ vault
class _vault_sandbox:
    """vault.py pointed at a temp directory, with no Key Vault and no reload.

    NOT checks.vault._isolated_vault, which reloads the module: a reload would
    discard the breakers below, which patch module attributes.
    """

    def __enter__(self):
        import tempfile
        from .. import vault
        self.v = vault
        self.d = tempfile.mkdtemp(prefix="poolhound-vault-rev-")
        self.saved = {k: getattr(vault, k) for k in
                      ("HOME", "VAULT", "KEYFILE", "keyvault_name")}
        vault.HOME = self.d
        vault.VAULT = os.path.join(self.d, "vault.enc")
        vault.KEYFILE = os.path.join(self.d, "vault.key")
        vault.keyvault_name = lambda: ""
        return vault

    def __exit__(self, *exc):
        import shutil
        for k, val in self.saved.items():
            setattr(self.v, k, val)
        shutil.rmtree(self.d, ignore_errors=True)
        return False


def t_concurrent_vault_saves_lose_nothing():
    """put() and drop() read the store, changed one record and wrote it back.

    Two at once each wrote what they had read, so the first save vanished
    while both reported success -- through a fixed vault.enc.tmp, with no
    fsync. They now hold locking.exclusive across the read and the write, and
    write through a unique temp file that is fsync'd and renamed.
    """
    import threading
    import time as _time
    print("\n  vault — concurrent saves lose nothing")
    with _vault_sandbox() as vault:
        services = [s for s in vault.SERVICES][:3]
        real_load = vault._load_for_write

        def slow_load():
            got = real_load()
            _time.sleep(0.15)                 # widen the read-modify-write window
            return got
        vault._load_for_write = slow_load
        errors = []

        def save(s):
            try:
                vault.put(s, f"{s}@example.com", "pw-" + s)
            except Exception as e:            # noqa: BLE001
                errors.append(f"{s}: {type(e).__name__}: {e}")
        try:
            ts = [threading.Thread(target=save, args=(s,)) for s in services]
            for t_ in ts:
                t_.start()
            for t_ in ts:
                t_.join(30)
        finally:
            vault._load_for_write = real_load
        check("every save returned", errors, [])
        stored = vault._load_raw()
        check(f"all {len(services)} concurrent saves are in the store",
              sorted(stored), sorted(services))
        check("no temp file is left beside it",
              sorted(f for f in os.listdir(vault.HOME) if f.endswith(".tmp")), [])
        check("and the store is 0600",
              oct(os.stat(vault.VAULT).st_mode & 0o777), "0o600")


def t_a_key_file_that_is_not_a_key_is_refused_not_replaced():
    """A vault key that cannot be used must not be replaced by a new one.

    Generating a key over one that exists orphans every password encrypted with
    the old one. So a key file that is there and is not a key is refused; a key
    is made only when there is no file, 0600, and with O_EXCL so two processes
    racing cannot each keep their own.
    """
    import base64
    print("\n  vault — a key file that is not a key is refused, not replaced")
    with _vault_sandbox() as vault:
        key, where = vault._get_or_make_key()
        check("with no key file, a 32-byte key is made in one",
              (where, len(key), oct(os.stat(vault.KEYFILE).st_mode & 0o777)),
              ("file", 32, "0o600"))
        again, _ = vault._get_or_make_key()
        check("and the next call reads that key back, not a new one", again, key)
        with open(vault.KEYFILE, "wb") as f:
            f.write(b"not a key")
        raised = ""
        try:
            vault._get_or_make_key()
        except vault.VaultError as e:
            raised = str(e)
        check("a key file holding something else is refused", "Refusing to replace" in raised, True)
        check("and is left as it was", open(vault.KEYFILE, "rb").read(), b"not a key")
        with open(vault.KEYFILE, "wb") as f:
            f.write(base64.b64encode(b"k" * 32))
        check("a key another process wrote first is read, not replaced",
              vault._get_or_make_key(), (b"k" * 32, "file"))


def t_a_rotation_window_has_a_ceiling():
    """A previous agent token dated 9999-12-31 was honoured: a permanent second key."""
    import datetime as _dt
    from .. import vault
    print("\n  vault — a rotation window has a ceiling")
    saved = (vault._token_from_file, vault.agent_token, vault.keyvault_name)
    try:
        vault.agent_token = lambda create=True: "current-token"
        vault.keyvault_name = lambda: ""
        soon = (_dt.datetime.now(_dt.timezone.utc) + _dt.timedelta(days=3)
                ).strftime("%Y-%m-%dT%H:%M:%SZ")
        vault._token_from_file = lambda p=None: "old-token 9999-12-31T00:00:00Z"
        check("a deadline in 9999 is refused", vault._agent_token_previous_uncached(), None)
        vault._token_from_file = lambda p=None: f"old-token {soon}"
        got = vault._agent_token_previous_uncached()
        check("a deadline three days out is honoured", bool(got) and got[0], "old-token")
        check("and the ceiling is a stated number of days",
              isinstance(vault.PREVIOUS_MAX_DAYS, int) and 1 <= vault.PREVIOUS_MAX_DAYS <= 30, True)
    finally:
        vault._token_from_file, vault.agent_token, vault.keyvault_name = saved


def t_a_key_vault_outage_is_asked_about_once_not_per_request():
    """Every request needing a secret waited out IMDS and Key Vault timeouts.

    A failure is remembered for KV_FAIL_TTL; the reason stays in _kv_errors so
    the page still says "could not ask", and forget_cache() asks again.
    """
    import urllib.error
    from .. import vault
    print("\n  vault — a Key Vault outage is not asked about on every request")
    saved = (vault.keyvault_name, vault._imds_token)
    asked = []

    def down():
        asked.append(1)
        raise urllib.error.URLError("unreachable in the test")
    name = "poolhound-review-negative-cache"
    try:
        vault.keyvault_name = lambda: "kv-test"
        vault._imds_token = down
        vault.forget_cache()
        import contextlib
        import io
        with contextlib.redirect_stderr(io.StringIO()):
            first = vault.kv_get(name)
            second = vault.kv_get(name)
        check("both lookups answer None", (first, second), (None, None))
        check("and the vault was asked once, not twice", len(asked), 1)
        check("with the reason kept for status()", bool(vault._kv_errors.get(name)), True)
        vault.forget_cache()
        with contextlib.redirect_stderr(io.StringIO()):
            vault.kv_get(name)
        check("forget_cache() asks again", len(asked), 2)
    finally:
        vault.keyvault_name, vault._imds_token = saved
        vault._kv_errors.pop(name, None)
        vault._kv_failed.pop(name, None)


# ------------------------------------------------------------------ mail
class _FakeSMTP:
    """An SMTP relay that does not offer STARTTLS -- what a stripper leaves."""
    log = []

    def __init__(self, host, port, timeout=None, **kw):
        self.host = host
        _FakeSMTP.log.append(("connect", host))

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def has_extn(self, name):
        return False

    def login(self, u, p):
        _FakeSMTP.log.append(("login", u))

    def send_message(self, msg):
        _FakeSMTP.log.append(("send", None))


def t_the_smtp_password_never_crosses_a_link_without_tls():
    """A relay that did not advertise STARTTLS still got login() in clear.

    Anybody on the path can strip STARTTLS from the EHLO reply. Without TLS the
    password is now sent only when smtp_plaintext_auth is set AND the relay is
    loopback, private, or a bare container name -- this deployment's "postfix"
    keeps working once that is set, and a relay that needs no password still
    gets the mail with no setting at all.
    """
    import smtplib
    from .. import mail, watch
    print("\n  mail — the SMTP password never crosses a link without TLS")
    saved = (smtplib.SMTP, watch.smtp_credentials, watch.recipients, watch.resolved_sender)

    def attempt(host, creds=("u@example.com", "app-password"), **notify):
        _FakeSMTP.log = []
        cfg = {"notify": dict({"smtp_host": host, "smtp_port": 587, "smtp_tls": True},
                              **notify)}
        watch.smtp_credentials = lambda path: (creds, None)
        ok, why = watch.send_email(cfg, mail.test_alert(cfg))
        return ok, [k for k, _ in _FakeSMTP.log]
    try:
        smtplib.SMTP = _FakeSMTP
        watch.recipients = lambda cfg: ["owner@example.com"]
        watch.resolved_sender = lambda cfg: "poolhound@example.com"
        ok, log = attempt("smtp.example.com")
        check("a stripped STARTTLS to an internet relay is refused before login",
              (ok, "login" in log), (False, False))
        ok, log = attempt("smtp.example.com", smtp_plaintext_auth=True)
        check("and the setting alone does not open it for a dotted host",
              (ok, "login" in log), (False, False))
        ok, log = attempt("postfix")
        check("a container relay without the setting is refused too",
              (ok, "login" in log), (False, False))
        ok, log = attempt("postfix", smtp_plaintext_auth=True)
        check("a container relay with the setting logs in and sends",
              (ok, log[-2:]), (True, ["login", "send"]))
        ok, log = attempt("10.0.0.5", smtp_plaintext_auth=True)
        check("so does a private address", ok, True)
        ok, log = attempt("smtp.example.com", creds=("", ""))
        check("a relay that needs no password still gets the mail",
              (ok, "login" in log, log[-1:]), (True, False, ["send"]))
    finally:
        smtplib.SMTP, watch.smtp_credentials, watch.recipients, watch.resolved_sender = saved


# ------------------------------------------------------------------ cadence
def t_a_failing_vendor_is_not_retried_every_hour():
    """A pull that failed was due again on the very next hourly tick, for ever.

    A vendor outage or a wrong password meant a login attempt every hour
    against a service that asks for two calls a day. Now each source has a
    small number of failed attempts per window, and a sign-in failure is not
    retried inside the window at all. Seeded rows, real clock, no network.
    """
    import datetime as _dt
    import shutil
    import tempfile
    from .. import cadence, locking, render, runlog
    print("\n  cadence — a failing vendor is not retried every hour")
    d = tempfile.mkdtemp(prefix="poolhound-backoff-")
    prev_env, prev_data = os.environ.get("POOLHOUND_DATA"), render.DATA
    cfg = {"collection": {"waterguru_every_hours": 12}}   # no hour: a rolling window
    path = os.path.join(d, runlog.FILE)

    def seed(*rows):
        if os.path.exists(path):
            os.unlink(path)
        for hours_ago, outcome, detail in rows:
            at = (_dt.datetime.now().astimezone() - _dt.timedelta(hours=hours_ago))
            locking.append_row(d, "runs", path, runlog.COLS, {
                "at": at.strftime("%Y-%m-%dT%H:%M:%S%z"), "tool": "wg-collect",
                "outcome": outcome, "detail": detail, "by": "cron"})
        return cadence.due("wg-collect", cfg)
    try:
        os.environ["POOLHOUND_DATA"] = d
        render.DATA = d
        down = "SystemExit: HTTPError: 503 Server Error"
        check("one failure is retried", seed((1, "failed", down))[0], True)
        got, why = seed((2, "failed", down), (1, "failed", down))
        check("two failures in the window wait for the next one",
              (got, "failed pull" in why), (False, True))
        check("a sign-in failure is not retried inside the window",
              seed((1, "failed", "SystemExit: login rejected"))[0], False)
        check("failures from before the window do not count",
              seed((14, "failed", down), (13, "failed", down))[0], True)
        check("a success resets the window",
              seed((15, "failed", down), (14, "failed", down), (13, "ok", "pulled"))[0], True)
        check("and a person's Refresh is never held back",
              cadence.tick_gate("wg-collect", "owner@example.com", cfg)[0], True)
    finally:
        render.DATA = prev_data
        if prev_env is None:
            os.environ.pop("POOLHOUND_DATA", None)
        else:
            os.environ["POOLHOUND_DATA"] = prev_env
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ vendor text
def t_a_vendor_refusal_is_logged_by_its_keys_not_its_body():
    """`sys.exit(f"GetSanitizer refused: {s}")` put Leslie's whole JSON in the log.

    That message reaches the cron log and runs.csv -- served on the Collection
    tab and copied into every backup -- and the body echoes the pool profile,
    address included. Leslie's and Open-Meteo refusals now name a status and
    the keys, never the payload. Fakes throughout; no network.
    """
    import json
    from .. import leslies, weather
    print("\n  collectors — a vendor refusal is logged by its keys")
    secret = "Secretville-" + "7 Example Lane"
    profile = {"pool_address": {"city": secret}}
    saved = (leslies.get, leslies.xhr)
    try:
        leslies.get = lambda o, url: (json.dumps({"poolProfile": profile}), url)
        leslies.xhr = lambda o, url, data, referer=None: {"success": False,
                                                           "poolProfile": profile}
        msg = ""
        try:
            leslies.fetch(None)
        except SystemExit as e:
            msg = str(e)
        check("Leslie's refusal is reported", "GetSanitizer refused" in msg, True)
        check("by its keys, without the body it echoed", secret in msg, False)
    finally:
        leslies.get, leslies.xhr = saved
    msg = ""
    try:
        weather.parse({"error": True, "echo": {"where": secret}}, "archive",
                      "2026-11-13T00:00:00", 0.0, 0.0, None)
    except ValueError as e:
        msg = str(e)
    check("an Open-Meteo refusal without a reason names its keys, not its body",
          ("Open-Meteo refused" in msg, secret in msg), (True, False))


# ------------------------------------------------------------------ locking cost
def t_an_append_reads_the_header_not_the_history():
    """Every append re-read the whole file up to three times under the lock.

    migrate_columns read the header, then the whole history looking for long
    rows, and append_if_new read it again -- per row offered, on CIFS. The
    append path now reads the header alone when it matches, de-duplication is
    cached on the file's (inode, size, mtime), and the full scan with its
    refusals and .bak still runs whenever a rewrite would happen.
    """
    import builtins
    import shutil
    import tempfile
    from .. import locking
    print("\n  locking — an append reads the header, not the history")
    d = tempfile.mkdtemp(prefix="poolhound-append-")
    p = os.path.join(d, "x.csv")
    cols = ["ts", "v"]
    opened = []
    real_open = builtins.open

    def counting(file, *a, **k):
        if str(file) == p:
            opened.append(1)
        return real_open(file, *a, **k)
    try:
        for i in range(300):
            locking.append_row(d, "x", p, cols, {"ts": f"t{i}", "v": str(i)})
        locking.open = counting
        n = 40
        for i in range(n):
            locking.append_if_new(d, "x", p, cols, {"ts": f"new{i}", "v": "1"}, "ts")
        for i in range(n):
            locking.append_if_new(d, "x", p, cols, {"ts": f"t{i}", "v": "1"}, "ts")
        check(f"{2 * n} offers cost at most a header and an append each, plus one read",
              len(opened) <= 2 * n + 2, True)
        del locking.open
        # Another writer's append is seen: the cache keys on size and mtime.
        with open(p, "a") as f:
            f.write("outside,9\n")
        check("a row another writer appended is not appended twice",
              locking.append_if_new(d, "x", p, cols, {"ts": "outside", "v": "9"}, "ts"), False)
        # The refusals still stand where a rewrite would happen.
        with open(p, "a") as f:
            f.write("long,1,overflow\n")
        raised = ""
        try:
            with locking.exclusive(d, "x"):
                locking.append_locked(p, cols + ["extra"], {"ts": "y", "v": "2"})
        except ValueError as e:
            raised = str(e)
        check("a migration over a long row is still refused", "MORE fields" in raised, True)
    finally:
        if "open" in vars(locking):
            del locking.open
        shutil.rmtree(d, ignore_errors=True)


# ------------------------------------------------------------------ breakers
def _scan_the_history_on_every_append():
    from .. import locking
    real = locking._seen_keys

    def uncached(path, key):
        locking._SEEN.clear()
        return real(path, key)
    locking._seen_keys = uncached
    return lambda: setattr(locking, "_seen_keys", real)


def _echo_the_vendor_body():
    from .. import leslies
    real = leslies.fetch

    def leaky(o):
        s = leslies.xhr(o, leslies.WT_SANI, {})
        raise SystemExit(f"GetSanitizer refused: {s}")
    leslies.fetch = leaky
    return lambda: setattr(leslies, "fetch", real)


def _retry_every_tick_again():
    from .. import cadence
    real = cadence._backoff
    cadence._backoff = lambda tool, since, cfg=None: ""
    return lambda: setattr(cadence, "_backoff", real)


def _always_allow_plaintext_auth():
    from .. import watch
    real = watch.plaintext_auth_allowed
    watch.plaintext_auth_allowed = lambda host, n: True
    return lambda: setattr(watch, "plaintext_auth_allowed", real)


def _vault_attr(attr, value):
    from .. import vault
    real = getattr(vault, attr)
    setattr(vault, attr, value)
    return lambda: setattr(vault, attr, real)


def _read_a_bad_key_file_as_missing():
    from .. import vault
    real = vault._key_from_file

    def from_file():
        try:
            return real()
        except vault.VaultError:
            return None
    vault._key_from_file = from_file
    return lambda: setattr(vault, "_key_from_file", real)


def _decide_nothing_about_scenes():
    real = config.DURABLE_FILES
    config.DURABLE_FILES = tuple(x for x in real if x != "scenes.json")
    return lambda: setattr(config, "DURABLE_FILES", real)


def _accept_any_tarball():
    bk = _bk()
    if bk is None:
        return None
    real = bk.verify
    bk.verify = lambda *a, **k: None
    return lambda: setattr(bk, "verify", real)


def _believe_future_names():
    bk = _bk()
    if bk is None:
        return None
    real = bk._future
    bk._future = lambda ts, now: False
    return lambda: setattr(bk, "_future", real)


def _prune_by_mtime_again():
    bk = _bk()
    if bk is None:
        return None
    real = bk.prune

    def old(dest, days=30, *a, **k):
        import time as _t
        cutoff = _t.time() - days * 86400
        for f in os.listdir(dest):
            if f.startswith("poolhound-") and f.endswith(".tgz"):
                if os.path.getmtime(os.path.join(dest, f)) < cutoff:
                    os.unlink(os.path.join(dest, f))
        return []
    bk.prune = old
    return lambda: setattr(bk, "prune", real)


def _match_routes_literally():
    from .. import caddycheck
    real = caddycheck.gated
    caddycheck.gated = lambda route, have: route in have
    return lambda: setattr(caddycheck, "gated", real)


def _register():
    from .structure import PROVES, _break_source_file, _break_live_code
    import contextlib
    PROVES.extend([
        (t_the_installers_hand_the_pi_a_token_only_it_can_read,
         lambda: _break_source_file("deploy/install.sh",
                                    'chown 1010:1010 "$TOKEN"', 'chown 0:0 "$TOKEN"'),
         "the server's agent token owned by root, which the server cannot read"),
        (t_the_installers_hand_the_pi_a_token_only_it_can_read,
         lambda: _break_source_file("deploy/install.sh",
                                    "caddy hash-password 2>/dev/null",
                                    'caddy hash-password --plaintext "$PASSWORD" 2>/dev/null'),
         "the sign-in password on a command line"),
        (t_the_installers_hand_the_pi_a_token_only_it_can_read,
         lambda: _break_source_file("deploy/install-pi.sh", "POOLHOUND_TZ=$tz", "TZ=$tz"),
         "the Pi's zone in TZ, where the agent compares it with itself"),
        (t_install_pulls_nothing_it_has_not_verified,
         lambda: _break_source_file("deploy/install.sh",
                                    '    if ! digest="$(attested_digest',
                                    '    docker tag "$name:$sha" "$local_img"\n'
                                    '    if ! digest="$(attested_digest'),
         "the published image tagged for use before its provenance is verified"),
        (t_install_pulls_nothing_it_has_not_verified,
         lambda: _break_source_file("deploy/install.sh",
                                    '--entrypoint cat "$pinned"', '--entrypoint cat "$name:$sha"'),
         "the image run by its movable tag rather than its verified digest"),
        (t_install_pulls_nothing_it_has_not_verified,
         lambda: _break_source_file("deploy/install.sh",
                                    ' --certificate-github-workflow-sha "$3"', ""),
         "any commit's image accepted as this checkout's"),
        (t_the_pools_zone_is_the_deployments_not_the_authors, _ignore_the_deployments_zone,
         "the pool's zone hard-coded to the author's again"),
        (t_an_append_reads_the_header_not_the_history, _scan_the_history_on_every_append,
         "the whole history re-read for every row offered"),
        (t_a_vendor_refusal_is_logged_by_its_keys_not_its_body, _echo_the_vendor_body,
         "a vendor's JSON body copied into the run log again"),
        (t_a_failing_vendor_is_not_retried_every_hour, _retry_every_tick_again,
         "a failed vendor pull retried on every hourly tick"),
        (t_the_smtp_password_never_crosses_a_link_without_tls,
         _always_allow_plaintext_auth,
         "an SMTP login sent in clear after STARTTLS was stripped"),
        (t_concurrent_vault_saves_lose_nothing,
         lambda: _vault_attr("_write_lock", contextlib.nullcontext),
         "vault saves that race each other again"),
        (t_a_key_file_that_is_not_a_key_is_refused_not_replaced,
         _read_a_bad_key_file_as_missing,
         "a key file that is not a key read as no key at all"),
        (t_a_rotation_window_has_a_ceiling,
         lambda: _vault_attr("PREVIOUS_MAX_DAYS", 10 ** 7),
         "a rotation window with no ceiling"),
        (t_a_key_vault_outage_is_asked_about_once_not_per_request,
         lambda: _vault_attr("KV_FAIL_TTL", 0.0),
         "every request asking an unreachable Key Vault again"),
        (t_every_data_file_has_a_backup_decision, _decide_nothing_about_scenes,
         "a person's scenes left out of the backup with no decision"),
        (t_a_backup_is_whole_or_absent_and_never_shrinks, _accept_any_tarball,
         "a tarball accepted whatever it holds"),
        (t_backup_retention_keeps_weeks_and_months_not_just_thirty_days,
         _prune_by_mtime_again, "retention back to thirty days by mtime"),
        (t_the_workstation_copy_prunes_by_count_and_refuses_a_shrink,
         lambda: _break_source_file("deploy/pull-backup.sh",
                                    'if [ "$kept" -lt "$KEEP_N" ]; then',
                                    'if true; then'),
         "a workstation prune that keeps everything, or nothing, by accident"),
        (t_the_workstation_refuses_a_planted_future_name,
         lambda: _break_source_file("deploy/pull-backup.sh",
                                    'if [ "$st" -gt $(( now_s + 3600 )) ]; then',
                                    'if false; then'),
         "a future-stamped name accepted as the newest copy"),
        (t_the_workstation_copy_prunes_by_count_and_refuses_a_shrink,
         lambda: _break_source_file("deploy/pull-backup.sh",
                                    'printf \'%s\\t%s\\n\' "$(mtime_of "$f")"',
                                    'printf \'%s\\t%s\\n\' "${f##*poolhound-}"'),
         "local copies ordered by the name's stamp again"),
        (t_the_backup_freshness_check_believes_no_name_or_mtime,
         lambda: _break_source_file("deploy/bootstrap-server.sh",
                                    '[ "$e" -le $((now + 3600)) ] || continue; ', ""),
         "a future-named tarball counted as the fresh one"),
        (t_a_backup_is_whole_or_absent_and_never_shrinks, _believe_future_names,
         "a planted future name taken as the shrink baseline"),
        (t_no_tracked_file_names_a_home_directory,
         lambda: _break_source_file("deploy/launchd/com.poolhound.backup-pull.plist",
                                    "@@HOME@@/Backups/poolhound/pull.log",
                                    "/" + "Users/somebody/Backups/poolhound/pull.log"),
         "a personal home directory back in the launchd plist"),
        (t_every_dependency_is_locked_with_hashes,
         lambda: _break_source_file("deploy/requirements.txt",
                                    "# THE LOCK.", "six>=1\n# THE LOCK."),
         "a requirement that is not an exact, hashed pin"),
        (t_every_dependency_is_locked_with_hashes,
         lambda: _break_source_file("deploy/Dockerfile", "--require-hashes ", ""),
         "an image build that no longer checks hashes"),
        (t_the_base_images_are_pinned_by_digest,
         lambda: _break_source_file("deploy/Dockerfile",
                                    "FROM python:3.12-slim@sha256:",
                                    "FROM python:3.12-slim\n# @sha256:"),
         "a base image named by tag alone"),
        (t_the_base_images_are_pinned_by_digest,
         lambda: _break_source_file("deploy/compose.tunnel.yml",
                                    "cloudflare/cloudflared:2026.12.0@sha256:",
                                    "cloudflare/cloudflared:latest\n# @sha256:"),
         "the tunnel's image named by tag alone"),
        (t_the_tunnel_publishes_nothing_and_its_only_door_is_caddy,
         lambda: _break_source_file("deploy/compose.tunnel.yml",
                                    "ports: !reset []", 'ports: ["443:443"]'),
         "Caddy publishing a port in the mode whose point is none"),
        (t_the_tunnel_publishes_nothing_and_its_only_door_is_caddy,
         lambda: _break_source_file("deploy/compose.tunnel.yml",
                                    "    networks: [tunnel]\n", "    networks: [tunnel, default]\n"),
         "cloudflared able to reach poolhound past Caddy"),
        (t_the_tunnel_publishes_nothing_and_its_only_door_is_caddy,
         lambda: _break_source_file("deploy/compose.tunnel.yml", '"run"]',
                                    '"run", "--token", "${TUNNEL_TOKEN}"]'),
         "the tunnel token on cloudflared's command line"),
        (t_the_tunnel_publishes_nothing_and_its_only_door_is_caddy,
         lambda: _break_source_file("deploy/install.sh", 'read -r -s -p "  No open ports?',
                                    'read -r -p "  No open ports?'),
         "the tunnel token echoed as it is typed"),
        (t_the_tunnel_publishes_nothing_and_its_only_door_is_caddy,
         lambda: _break_source_file("deploy/install.sh", '  TUNNEL_TOKEN_NEW="$t"\n',
                                    '  TUNNEL_TOKEN_NEW="$t"\n  ok "tunnel token: $TUNNEL_TOKEN_NEW"\n'),
         "the tunnel token printed by the installer"),
        (t_the_tunnel_sends_plain_http_back_before_any_sign_in,
         lambda: _break_source_file("deploy/caddy/edge-tunnel.caddyfile",
                                    "\tremote_ip {$POOLHOUND_TUNNEL_CIDR} 127.0.0.1/32\n", ""),
         "Cf-Visitor believed from any peer on the bridge"),
        (t_the_tunnel_sends_plain_http_back_before_any_sign_in,
         lambda: _break_source_file("deploy/caddy/edge-tunnel.caddyfile",
                                    "https://{host}{uri} 308", "{scheme}://{host}{uri} 308"),
         "the tunnel's redirect built from {scheme}, which is http there"),
        (t_the_tunnel_sends_plain_http_back_before_any_sign_in,
         lambda: _break_source_file("deploy/poolhound.caddy",
                                    "\t\timport /etc/caddy/edge/*.caddyfile\n", ""),
         "the vhost no longer splicing the tunnel's redirect in first"),
        (t_the_tunnel_sends_plain_http_back_before_any_sign_in,
         lambda: _break_source_file("deploy/caddy/auth-forward.caddy",
                                    "?rd=https%3A%2F%2F", "?rd={scheme}%3A%2F%2F"),
         "the sign-in's return address built from {scheme}"),
        (t_only_the_tunnel_is_believed_about_the_client,
         lambda: _break_source_file("deploy/caddy/Caddyfile.tunnel",
                                    "trusted_proxies static {$POOLHOUND_TUNNEL_CIDR}",
                                    "trusted_proxies static private_ranges"),
         "every private range trusted to name the client"),
        (t_only_the_tunnel_is_believed_about_the_client,
         lambda: _break_source_file("deploy/caddy/Caddyfile",
                                    "\temail {$POOLHOUND_ACME_EMAIL}\n",
                                    "\temail {$POOLHOUND_ACME_EMAIL}\n\tservers {\n"
                                    "\t\tclient_ip_headers CF-Connecting-IP\n\t}\n"),
         "a client header believed outside tunnel mode"),
        (t_only_the_tunnel_is_believed_about_the_client,
         lambda: _break_source_file("deploy/compose.tunnel.yml",
                                    "        - subnet: *tunnel_subnet\n", ""),
         "the tunnel network on whatever subnet docker picks"),
        (t_the_process_cannot_rewrite_its_own_code,
         lambda: _break_source_file("deploy/Dockerfile",
                                    "RUN chmod -R u=rwX,go=rX /app",
                                    "RUN chown -R poolhound:poolhound /app && chmod -R u=rwX,go=rX /app"),
         "the code chown'd to the user that runs it again"),
        (t_an_unusable_lock_dir_falls_back_rather_than_refusing_every_write,
         lambda: _break_live_code("poolhound/locking.py", "poolhound.locking",
                                  "        except OSError as e:\n            # A SET BUT UNUSABLE",
                                  "        except ZeroDivisionError as e:\n            # A SET BUT UNUSABLE"),
         "a bad POOLHOUND_LOCK_DIR refusing every write"),
        (t_a_status_write_never_follows_a_link_the_container_planted,
         lambda: _break_source_file(
             "deploy/collect.sh",
             """printf '%s\\n' "$3" > "$tmp" && mv -Tf -- "$tmp" "$d/$2" """,
             """printf '%s\\n' "$3" > "$d/$2"; rm -f -- "$tmp" """),
         "a status write that follows a link again"),
        (t_no_deploy_script_writes_the_share_as_root,
         lambda: _break_source_file(
             "deploy/collect.sh", '  _write_status "$LOCAL_STATUS_DIR"',
             '  printf "%s\\n" "$line" > "$STATUS_DIR/$TOOL"\n'
             '  _write_status "$LOCAL_STATUS_DIR"'),
         "a root printf into the share's status directory"),
        (t_the_share_is_mounted_without_symlinks,
         lambda: _break_source_file("deploy/bootstrap-server.sh",
                                    "actimeo=30 0 0", "actimeo=30,mfsymlinks 0 0"),
         "mfsymlinks back on the share's fstab line"),
        (t_a_cron_job_cannot_overlap_or_run_forever,
         lambda: _break_source_file("deploy/collect.sh",
                                    "if ! flock -n 9; then", "if false; then"),
         "collect.sh starting a second copy of a running job"),
        (t_workstation_scripts_use_no_fixed_tmp_path,
         lambda: _break_source_file("deploy/bootstrap-server.sh",
                                    '>"$WORK/osv.log"', ">/tmp/poolhound-osv.log"),
         "a fixed /tmp log name back in bootstrap"),
        (t_the_deploy_ships_only_what_git_tracks,
         lambda: _break_source_file("deploy/bootstrap-server.sh",
                                    '"$STAGE/" "$HOST_IP:', '"$SRC/" "$HOST_IP:'),
         "the working tree rsynced to the server again"),
        (t_the_compose_merge_is_backed_up_validated_and_mount_aware,
         lambda: _break_source_file(
             "deploy/bootstrap-server.sh",
             'if section == "volumes" and _vol_target(name) in',
             'if False and _vol_target(name) in'),
         "a second mount of /data added beside the operator's own"),
        (t_the_compose_merge_is_backed_up_validated_and_mount_aware,
         lambda: _break_source_file("deploy/bootstrap-server.sh",
                                    "        if r.returncode != 0:\n            os.unlink(tmp)",
                                    "        if False:\n            os.unlink(tmp)"),
         "a merge docker compose refused, installed anyway"),
        (t_every_ci_job_has_a_time_limit,
         lambda: _break_source_file(".github/workflows/gates.yml",
                                    "    timeout-minutes: 30\n", ""),
         "a CI job with no time limit"),
        (t_ci_interpolates_nothing_but_its_own_token,
         lambda: _break_source_file(".github/workflows/gates.yml",
                                    "        run: python bin/render\n",
                                    '        run: echo "${{ github.event.head_commit.message }}"'
                                    " && python bin/render\n"),
         "a commit message interpolated into a CI shell"),
        (t_ci_interpolates_nothing_but_its_own_token,
         lambda: _break_source_file(".github/workflows/image.yml",
                                    "        run: printf '%s' \"$GITHUB_TOKEN\"",
                                    "        run: printf '%s' \"${{ secrets.GITHUB_TOKEN }}\""),
         "the token interpolated into a shell rather than read from its environment"),
        (t_ci_interpolates_nothing_but_its_own_token,
         lambda: _break_source_file(".github/workflows/image.yml",
                                    "        run: docker logout ghcr.io",
                                    "        run: ${{ steps.build.outputs.name }}"),
         "a step output used as a shell command rather than an action's input"),
        (t_ci_interpolates_nothing_but_its_own_token,
         lambda: _break_source_file(".github/workflows/image.yml",
                                    "    if: github.event.repository.visibility == 'public'\n", ""),
         "the multi-arch build run in the private repository, for an image nobody can pull"),
        (t_ci_interpolates_nothing_but_its_own_token,
         lambda: _break_source_file(".github/workflows/gates.yml",
                                    "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1 # v7.0.1",
                                    "actions/checkout@v7"),
         "an action pinned to a tag somebody else can move"),
        (t_the_proxy_check_counts_a_wildcard_and_not_a_body_limit,
         _match_routes_literally,
         "the proxy's routes matched as literal strings again"),
        (t_the_standalone_stack_runs_the_collectors,
         lambda: _break_source_file("deploy/compose.yml", "\n  poolhound-jobs:\n",
                                    "\n  poolhound-batch:\n"),
         "the standalone stack without the service collect.sh runs jobs in"),
        (t_the_browser_gate_runs_on_the_server_before_the_swap,
         lambda: _break_source_file("deploy/bootstrap-server.sh",
                                    "docker compose up -d poolhound </dev/null\n# VALIDATE",
                                    "# VALIDATE"),
         "the new container started before the browser gate judged it"),
        (t_the_env_file_the_scripts_ask_for_is_never_committable,
         lambda: _break_source_file(".gitignore", ".env\ndeploy/.env\n", ""),
         "deploy/.env dropped from .gitignore"),
    ])


_register()


# ------------------------------------------------ a collector a deploy just added
def t_a_collector_not_yet_due_is_not_absent():
    """The deploy that ADDS a daily collector must not fail on its silence.

    MEASURED: `updates` (11:35 UTC daily) joined the crontab, the deploy ran
    at 07:00, and `bootstrap-server.sh --check` graded the new job "filed NO
    status at all" -- the deploy exited 1 over a slot four hours away. A
    collector whose fixed daily time has not come round since the container
    started has had no chance to report; one whose time HAS passed, or that
    runs hourly, is still absent and still a failure.
    """
    import shutil
    import tempfile
    print("\n  bootstrap --check — not due yet is not absent")
    body = _read("deploy/bootstrap-server.sh", "a collector not yet due is not absent")
    if body is None:
        return
    fn = _shell_function(body, "not_due_yet")
    check("bootstrap-server.sh defines not_due_yet", fn is not None, True)
    if fn is None:
        return
    work = tempfile.mkdtemp(prefix="poolhound-due-")
    try:
        os.makedirs(os.path.join(work, "deploy"))
        with open(os.path.join(work, "deploy", "poolhound-cron"), "w") as f:
            f.write("# 35 11 * * * root collect.sh commented\n"
                    "35 11 * * * root $STACK/poolhound/collect.sh updates >> x 2>&1\n"
                    "0 * * * * root $STACK/poolhound/collect.sh wg-collect >> x 2>&1\n"
                    "40 09 * * * root $STACK/poolhound/collect.sh backup >> x 2>&1\n")
        day = 1796860800          # a midnight UTC

        def due(tool, started, now):
            r = subprocess.run(["bash", "-c", "SRC=$1; " + fn + 'not_due_yet "$2" "$3" "$4"',
                                "_", work, tool, str(started), str(now)],
                               capture_output=True, text=True, timeout=30)
            return r.returncode == 0

        at = lambda h, m=0: day + h * 3600 + m * 60
        check("started 07:00, now 07:10, slot 11:35: not due yet",
              due("updates", at(7), at(7, 10)), True)
        check("started 07:00, now 12:00: the slot passed, so it is absent",
              due("updates", at(7), at(12)), False)
        check("started yesterday 12:00 (after its slot), now 07:00: not due yet",
              due("updates", at(-12), at(7)), True)
        check("started two days ago, now 07:00: yesterday's slot passed -- absent",
              due("updates", at(-36), at(7)), False)
        check("started 12:00 after today's slot, now 13:00: not due until tomorrow",
              due("updates", at(12), at(13)), True)
        check("an hourly collector is never 'not due'",
              due("wg-collect", at(7), at(7, 10)), False)
        check("a zero-padded hour (09) reads as 9, not as bad octal",
              due("backup", at(8), at(8, 30)), True)
        check("a start time that is not a number counts as due",
              due("updates", "", at(7, 10)), False)
        check("a collector the crontab does not schedule counts as due",
              due("nonesuch", at(7), at(7, 10)), False)
    finally:
        shutil.rmtree(work, ignore_errors=True)
