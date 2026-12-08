"""The gates run on a workstation; the product runs somewhere else.

WHY THIS EXISTS. Every gate here can pass on the machine that runs it and be
wrong about the machine that ships. It happened: the landing page's cards went
out as application/octet-stream for as long as the image ran Python 3.12,
because the workstation ran 3.14, whose type table knows .webp, and nothing
asked the question the way the image would. Two more of the same shape were
standing when that was found:

- the workstation's packages were not the image's. Pillow 11 against the
  image's 13, pillow-heif absent altogether, eleven others behind their pins;
  the gates were certifying a stack nobody runs.
- the README and config.py promise Python 3.11, and two modules did not parse
  on 3.11: a backslash inside an f-string's expression, which 3.12 allows
  (PEP 701) and 3.11 refuses. A 3.12 or newer interpreter compiles both
  happily, and `ast.parse(feature_version=(3, 11))` does not object either --
  measured -- so it needs a detector of its own.

And two more, found the next round:

- the Pi runs the agent on Debian's /usr/bin/python3 -- 3.13, no venv, no
  packages -- so the agent must load from the standard library alone, and
  nothing said so. Asked now with an interpreter that has no site-packages.
- bin/render's syntax gate runs whichever node it finds: 26 here, 20 in the
  image. The Dockerfile now states its Node and this says when they differ.

Each case here asks the deployment's question on the workstation, and says it
did not run, out loud, where this tree cannot answer it (the image carries no
deploy/ and no README).
"""
import io
import os
import re
import sys
import tokenize

from .selftest import check, skipped


def _sources():
    """Every Python file the product runs: the package and bin/'s scripts."""
    from . import config
    root = config.root()
    out = []
    for dirpath, dirs, files in os.walk(os.path.join(root, "poolhound")):
        dirs[:] = [d for d in dirs if d != "__pycache__"]
        out += [os.path.join(dirpath, f) for f in files if f.endswith(".py")]
    bindir = os.path.join(root, "bin")
    if os.path.isdir(bindir):
        for f in os.listdir(bindir):
            p = os.path.join(bindir, f)
            if not os.path.isfile(p):
                continue
            with open(p, "rb") as fh:
                head = fh.read(80)
            if head.startswith(b"#!") and b"python" in head.split(b"\n", 1)[0]:
                out.append(p)
    return sorted(out)


def _quote(tok_string):
    """The quote an f-string or string token opens with: ', ", ''' or \"\"\"."""
    body = tok_string.lstrip("rRbBuUfF")
    return body[:3] if body[:3] in ("'''", '"""') else body[:1]


def _closes(outer, inner):
    """Would `inner`'s opening quote have ended `outer` before PEP 701?"""
    if len(outer) == 1:
        return inner[0] == outer
    return inner == outer


def pre312_syntax(src):
    """Lines where `src` uses f-string syntax that Python 3.11 refuses.

    Before 3.12 an f-string's expression part could not hold a backslash, a
    comment, a line break (in a single-quoted f-string), or a string opened
    with a quote that would have ended the f-string around it. Read from the
    3.12 tokenizer, which reports f-strings as their parts; on an older
    interpreter there is nothing to detect, because compile() refuses outright.
    """
    if sys.version_info < (3, 12):
        try:
            compile(src, "<src>", "exec")
            return []
        except SyntaxError as e:
            return [(e.lineno, e.msg)]
    found = []
    stack = []                      # [quote, brace depth] per open f-string

    def in_expression():
        return any(depth for _, depth in stack)

    for tok in tokenize.generate_tokens(io.StringIO(src).readline):
        line = tok.start[0]
        if tok.type == tokenize.FSTRING_START:
            q = _quote(tok.string)
            if in_expression() and any(_closes(o, q) for o, _ in stack):
                found.append((line, f"an f-string inside an f-string reuses its quote {q}"))
            stack.append([q, 0])
            continue
        if not stack:
            continue
        if tok.type == tokenize.FSTRING_END:
            stack.pop()
            continue
        if tok.type == tokenize.OP and tok.string in ("{", "}"):
            stack[-1][1] += 1 if tok.string == "{" else -1
            continue
        if not in_expression():
            continue
        if "\\" in tok.string:
            found.append((line, "a backslash inside an f-string's expression"))
        if tok.type == tokenize.COMMENT:
            found.append((line, "a comment inside an f-string's expression"))
        if tok.type in (tokenize.NL, tokenize.NEWLINE) and any(len(o) == 1 for o, _ in stack):
            found.append((line, "a line break inside a single-quoted f-string's expression"))
        if tok.type == tokenize.STRING and any(_closes(o, _quote(tok.string)) for o, _ in stack):
            found.append((line, f"a string inside an f-string reuses its quote {_quote(tok.string)}"))
    return found


def t_every_source_file_parses_on_the_oldest_python_it_claims():
    """config.MIN_PYTHON is the promise; every file the product runs keeps it."""
    from . import config
    # The detector first, against the forms it exists for, so that a detector
    # which finds nothing cannot pass this case by finding nothing.
    for name, src, want in (
            ("a backslash in an expression", 'x = f"{chr(10).join(a)}{\'\\n\'.join(a)}"\n', True),
            ("an escape in a nested f-string's text",
             "x = f\"{f'{t}\\u00b0' if t else ''}\"\n", True),
            ("a reused quote", 'x = f"{d["k"]}"\n', True),
            ("a comment in a triple-quoted expression", 'x = f"""{a  # why\n}"""\n', True),
            ("an expression broken across lines", "x = f'{a +\n b}'\n", True),
            ("an ordinary nested f-string", "x = f\"{f'{a}' if a else ''}\"\n", False),
            ("a dict in an expression", "x = f\"{ {'a': 1}['a'] }\"\n", False),
            ("a backslash in the text", 'x = f"a\\n{b}"\n', False),
            ("a line break in a triple-quoted expression", 'x = f"""{a +\n b}"""\n', False)):
        check(f"the detector: {name}", bool(pre312_syntax(src)), want)

    bad = []
    for p in _sources():
        with open(p, encoding="utf-8") as f:
            src = f.read()
        bad += [f"{os.path.relpath(p, config.root())}:{n}: {why}"
                for n, why in pre312_syntax(src)]
    check("no file the product runs uses syntax newer than the floor", bad, [])

    readme = os.path.join(config.root(), "README.md")
    if not os.path.exists(readme):
        skipped("the README states the same floor", "no README in this tree")
        return
    with open(readme, encoding="utf-8") as f:
        said = set(re.findall(r"\*\*Python (\d+)\.(\d+)\+\*\*", f.read()))
    check("the README states the same floor",
          said, {tuple(str(n) for n in config.MIN_PYTHON)})


def _installed(name):
    from importlib import metadata
    try:
        return metadata.version(name)
    except metadata.PackageNotFoundError:
        return None


def _norm(name):
    return re.sub(r"[-_.]+", "-", name).lower()


def t_the_gates_run_on_what_the_image_ships():
    """The workstation's Python and packages are the image's, or this fails."""
    from . import config
    root = config.root()
    reqs = os.path.join(root, "deploy", "requirements.txt")
    docker = os.path.join(root, "deploy", "Dockerfile")
    if not (os.path.exists(reqs) and os.path.exists(docker)):
        skipped("the image's packages and Python", "no deploy/ in this tree")
        return
    with open(docker, encoding="utf-8") as f:
        m = re.search(r"^FROM python:(\d+)\.(\d+)", f.read(), re.M)
    check("the Dockerfile names its Python", bool(m), True)
    if m:
        check("this Python is the image's",
              f"{sys.version_info[0]}.{sys.version_info[1]}", f"{m[1]}.{m[2]}")
    with open(reqs, encoding="utf-8") as f:
        pins = re.findall(r"^([A-Za-z0-9_.-]+)==([^\s\\;]+)", f.read(), re.M)
    check("the pins were read", len(pins) > 5, True)
    off = [f"{n} {_installed(_norm(n)) or 'missing'}, the image has {v}"
           for n, v in pins if _installed(_norm(n)) != v]
    check("every pinned package is installed at its pin "
          "(to rebuild, install deploy/requirements.txt into .venv)", off, [])


def _node_major():
    """This machine's Node major as a string, or None with no node on PATH."""
    import shutil
    import subprocess
    if not shutil.which("node"):
        return None
    r = subprocess.run(["node", "-p", "process.versions.node.split('.')[0]"],
                       capture_output=True, text=True, timeout=15)
    return r.stdout.strip() or None


def t_page_scripts_are_checked_by_the_images_node():
    """bin/render refuses a page whose script `node --check` rejects, and runs
    whatever node it finds. The workstation's was 26 and the image's 20, so a
    page using syntax only a newer Node accepts would pass every render here and
    fail every render on the server. Not a failure when they differ -- a
    workstation need not run the image's Node -- but said out loud as not
    answered, which is the truth."""
    from . import config
    docker = os.path.join(config.root(), "deploy", "Dockerfile")
    if not os.path.exists(docker):
        skipped("the image's Node against this one", "no deploy/ in this tree")
        return
    with open(docker, encoding="utf-8") as f:
        m = re.search(r"^ARG NODE_MAJOR=(\d+)$", f.read(), re.M)
    check("the Dockerfile states the Node major its base installs", bool(m), True)
    if not m:
        return
    here = _node_major()
    if here is None:
        skipped("page scripts checked by the image's Node",
                f"no node on this machine; the image runs Node {m[1]}")
    elif here != m[1]:
        skipped("page scripts checked by the image's Node",
                f"this node is {here} and the image's is {m[1]}: a script only "
                f"Node {here} accepts passes render here and fails it on the server")
    else:
        check("this machine's Node is the image's", here, m[1])


# What the agent's process holds once it is running: bin/agent imports agent,
# and agent's main() imports pirunner. Everything they import at module scope
# comes with them.
PI_AGENT_MODULES = ("poolhound.agent", "poolhound.pirunner")


def t_the_pi_agent_needs_only_the_standard_library():
    """The Pi runs the agent on Debian's /usr/bin/python3 (3.13 on trixie), with
    no venv and none of deploy/requirements.txt. Every gate here runs with the
    image's packages installed, so one module-scope `import requests` in the
    agent's import graph would pass all of them and stop the Pi at its next
    restart. Asked here as the Pi asks it: an interpreter with no site-packages
    at all (-S), isolated from this shell's environment (-I)."""
    import json
    import subprocess
    from . import config
    probe = (
        "import json, sys\n"
        f"sys.path.insert(0, {config.root()!r})\n"
        "try:\n"
        f"    for m in {PI_AGENT_MODULES!r}:\n"
        "        __import__(m)\n"
        "except ImportError as e:\n"
        "    print(json.dumps({'refused': e.name or str(e)})); sys.exit()\n"
        "extra = sorted({m.split('.')[0] for m in sys.modules}\n"
        "               - set(sys.stdlib_module_names) - {'poolhound', '__main__'})\n"
        "print(json.dumps({'extra': [m for m in extra\n"
        "                            if not m.startswith('_sysconfigdata')]}))\n")
    r = subprocess.run([sys.executable, "-I", "-S", "-c", probe],
                       capture_output=True, text=True, timeout=60)
    try:
        got = json.loads(r.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        got = {"crashed": (r.stderr.strip().splitlines() or ["no output"])[-1]}
    check("the agent starts with no site-packages", got.get("refused"), None)
    check("and loads nothing outside the standard library", got, {"extra": []})


def t_the_pi_deploy_asks_the_agents_own_interpreter():
    """update-pi.sh refuses a Pi whose Python is below config.MIN_PYTHON, and is
    only right while it asks the interpreter the unit runs and reads the floor
    from where it is defined. Both are checked by doing them: the unit's
    ExecStart names the interpreter, and the script's own sed is run against
    config.py."""
    import subprocess
    from . import config
    root = config.root()
    script = os.path.join(root, "deploy", "update-pi.sh")
    unit = os.path.join(root, "deploy", "poolhound-agent.service")
    if not (os.path.exists(script) and os.path.exists(unit)):
        skipped("update-pi.sh's Python floor", "no deploy/ in this tree")
        return
    with open(unit, encoding="utf-8") as f:
        m = re.search(r"^ExecStart=(\S+)", f.read(), re.M)
    interp = m[1] if m else None
    with open(script, encoding="utf-8") as f:
        src = f.read()
    check("the script asks the interpreter the agent's unit runs",
          bool(interp) and f"{interp} -c" in src, True)
    sed = re.search(r"min_py=\$\(sed -nE '([^']+)'", src)
    check("the script reads the floor with sed", bool(sed), True)
    if sed:
        r = subprocess.run(["sed", "-nE", sed[1], os.path.join(root, "poolhound", "config.py")],
                           capture_output=True, text=True, timeout=15)
        check("and that sed finds config.MIN_PYTHON",
              r.stdout.strip(), "%d.%d" % config.MIN_PYTHON)


def _break_the_version_reader():
    """Make one pinned package read as a version nobody pinned."""
    import sys as _s
    mod = _s.modules[__name__]
    real = mod._installed
    mod._installed = lambda n: "0.0.0" if _norm(n) == "pillow" else real(n)
    return lambda: setattr(mod, "_installed", real)


def _break_the_floor_detector():
    """Put back the escape that kept render.py from parsing on 3.11."""
    from .checks_structure import _break_source_file
    return _break_source_file(
        "poolhound/render.py",
        "f'water {d[\"temp\"]:.0f}°' if d[\"temp\"] is not None else \"\",",
        "f'water {d[\"temp\"]:.0f}\\u00b0' if d[\"temp\"] is not None else \"\",")


def _break_the_agents_imports():
    """Give pirunner a module-scope import of a package the Pi does not have."""
    from .checks_structure import _break_source_file
    return _break_source_file("poolhound/pirunner.py", "import datetime as dt\n",
                              "import datetime as dt\nimport PIL\n")


def _break_the_units_interpreter():
    """Point the agent's unit at an interpreter the script does not ask."""
    from .checks_structure import _break_source_file
    return _break_source_file("deploy/poolhound-agent.service",
                              "ExecStart=/usr/bin/python3 ", "ExecStart=/usr/local/bin/python3 ")


def _break_the_node_statement():
    """Take the Node major off the Dockerfile."""
    from .checks_structure import _break_source_file
    return _break_source_file("deploy/Dockerfile", "ARG NODE_MAJOR=20\n", "")


def _register():
    from .checks_structure import PROVES
    PROVES.extend([
        (t_the_pi_deploy_asks_the_agents_own_interpreter, _break_the_units_interpreter,
         "a unit whose interpreter is not the one update-pi.sh holds to the floor"),
        (t_page_scripts_are_checked_by_the_images_node, _break_the_node_statement,
         "a Dockerfile that no longer says which Node renders the pages"),
        (t_the_pi_agent_needs_only_the_standard_library, _break_the_agents_imports,
         "a module-scope import of Pillow in the Pi agent's import graph"),
        (t_every_source_file_parses_on_the_oldest_python_it_claims, _break_the_floor_detector,
         "render.py back to a backslash in an f-string's expression, which 3.11 refuses"),
        (t_the_gates_run_on_what_the_image_ships, _break_the_version_reader,
         "a workstation Pillow that is not the image's"),
    ])


_register()
