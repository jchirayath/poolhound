"""Give a person a role, from the server's shell: `python -m poolhound.grant`.

    python -m poolhound.grant NAME operate        # view | operate | admin
    python -m poolhound.grant NAME remove         # back to the default
    python -m poolhound.grant NAME admin --ensure-admin owner
    python -m poolhound.grant --list

WHY THIS EXISTS. Roles live in `[access]` in config.toml, and that section is
not editable through the page ON PURPOSE (access.py) -- but on an install made
with deploy/install.sh, config.toml sits inside a Docker volume, in an image
with no editor, and DEPLOY.md could only say "`[access]` in the config narrows
that". So giving a family member the controls without making them an admin
was a job for somebody who knew where the volume was mounted. This is the
shell-side door to the same file: it runs inside the container, as the
container's user, and writes through server.edit_toml(), which refuses any
result that changes a key it was not asked to change.

THE FIRST GRANT TURNS THE POLICY ON. With no `[access]` everyone signed in is
an admin; once any name is listed, an unlisted person drops to the default
(`view`). Granting "operate" to a relative would therefore quietly demote the
owner who ran the command. So a change that would leave NOBODY listed as an
admin is refused, and `--ensure-admin NAME` (which install.sh passes, naming
the first person it set up) lists that person as an admin in the same write.
"""
import sys

from . import access, config

LISTS = {"admin": "admins", "operate": "operators", "view": "viewers"}


def _names(a, key):
    v = a.get(key) or []
    if isinstance(v, str):
        v = [v]
    return [str(x).strip() for x in v if str(x).strip()]


def plan(access_section, name, role, ensure_admin=None, configured=False):
    """(updates {key: [names]}, notes [str]) or raises ValueError. Pure."""
    name = (name or "").strip()
    if not name or len(name) > 254 or any(c in name for c in '"\\\n\r\t'):
        raise ValueError("a name is a sign-in name or an email address")
    if role not in (*LISTS, "remove"):
        raise ValueError("the role is view, operate, admin or remove")
    a = access_section or {}
    lists = {k: _names(a, k) for k in LISTS.values()}
    low = name.lower()
    for k in lists:
        lists[k] = [n for n in lists[k] if n.lower() != low]
    if role != "remove":
        lists[LISTS[role]].append(name)
    notes = []
    if ensure_admin and not configured and ensure_admin.lower() != low:
        if ensure_admin.lower() not in {n.lower() for n in lists["admins"]}:
            for k in ("operators", "viewers"):
                lists[k] = [n for n in lists[k] if n.lower() != ensure_admin.lower()]
            lists["admins"].append(ensure_admin)
            notes.append(f"'{ensure_admin}' listed as an admin, because listing "
                         f"anyone turns the policy on and would otherwise "
                         f"have demoted them")
    if not lists["admins"]:
        raise ValueError("that would leave nobody an admin, and an unlisted "
                         "person is only allowed to view. List an admin first: "
                         "python -m poolhound.grant NAME admin")
    before = {k: _names(a, k) for k in LISTS.values()}
    updates = {k: v for k, v in lists.items() if v != before[k]}
    return updates, notes


def describe(cfg):
    a = cfg.get("access") or {}
    if not access.configured(cfg):
        return ("No [access] policy: everyone who signs in is an admin.")
    out = [f"  {lvl:<8} {', '.join(_names(a, key)) or '-'}"
           for lvl, key in (("admin", "admins"), ("operate", "operators"),
                            ("view", "viewers"))]
    out.append(f"  anyone else: {a.get('default') or 'view'}")
    return "\n".join(out)


def main(argv=None):
    from . import server
    argv = list(sys.argv[1:] if argv is None else argv)
    cfg = config.load()
    if argv == ["--list"]:
        print(describe(cfg))
        return 0
    ensure = None
    if "--ensure-admin" in argv:
        i = argv.index("--ensure-admin")
        ensure = argv[i + 1] if i + 1 < len(argv) else None
        del argv[i:i + 2]
    if len(argv) != 2:
        print(__doc__.split("\n\n")[1], file=sys.stderr)
        return 2
    err = server._not_durable(cfg)
    if err:
        print(f"refused: {err}", file=sys.stderr)
        return 1
    try:
        updates, notes = plan(cfg.get("access"), argv[0], argv[1], ensure,
                              access.configured(cfg))
    except ValueError as e:
        print(f"refused: {e}", file=sys.stderr)
        return 1
    if updates:
        try:
            server.edit_toml(cfg["_source"], {
                ("access", k): (v if v else server.CLEAR) for k, v in updates.items()})
        except ValueError as e:
            print(f"refused: {e}", file=sys.stderr)
            return 1
    for n in notes:
        print(f"  {n}")
    print(f"  '{argv[0]}': {argv[1] if argv[1] != 'remove' else 'removed from every list'}")
    print(describe(config.load()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
