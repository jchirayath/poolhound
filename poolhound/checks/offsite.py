"""The off-site backup for anyone's server, and the reminder until it exists.

deploy/pull-backup.sh pulls the newest tarball over plain ssh when
POOLHOUND_PULL_FROM is set; deploy/backup-serve.sh is the forced command the
pulling key is pinned to on the server; install.sh --add-backup-key installs
both halves and --check reports the last pull. Each case here runs the real
shell, extracted from the file, against temp directories -- the rule is in
the script, so the script is what is asked.
"""
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import time

from .. import config
from ..selftest import check, skipped


def _read(rel, case):
    p = os.path.join(config.root(), *rel.split("/"))
    if not os.path.exists(p):
        skipped(case, f"{rel} is not in this tree")
        return None
    with open(p, encoding="utf-8") as f:
        return f.read()


def _fn(body, name):
    m = re.search(r"(?ms)^" + re.escape(name) + r"\(\) \{.*?^\}\n", body)
    return m.group(0) if m else None


def _assign(body, name):
    m = re.search(r"(?m)^" + re.escape(name) + r"=.*$", body)
    return (m.group(0) + "\n") if m else None


def _tgz(path, files):
    with tarfile.open(path, "w:gz") as t:
        for n, lines in files.items():
            data = "".join(f"row{i}\n" for i in range(lines)).encode()
            info = tarfile.TarInfo(n)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return path


def t_an_offsite_copy_must_hold_a_pool_and_never_shrink():
    """A stranger's pool may have no Pi, so no samples.csv, and must still be
    copied; a pool that HAD samples.csv keeps the author's stricter rule; and
    the files nothing deletes a row from may not get shorter."""
    print("\n  pull-backup — what a copy must hold, in either mode")
    body = _read("deploy/pull-backup.sh", "the off-site verification rule")
    if body is None:
        return
    parts = [_assign(body, n) for n in ("WANT_INSIDE", "HISTORY", "GROWS_ONLY")]
    parts += [_fn(body, n) for n in ("has_member", "lines_in", "verify_copy")]
    check("the verification rule is defined", all(parts), True)
    if not all(parts):
        return
    lib = "".join(parts)
    work = tempfile.mkdtemp(prefix="poolhound-offsite-")
    try:
        def t(name, files):
            return _tgz(os.path.join(work, name + ".tgz"), files)

        junk = os.path.join(work, "junk.tgz")
        with open(junk, "wb") as f:
            f.write(b"not a tarball")

        def rc(part, prev="", strict="0"):
            r = subprocess.run(["bash", "-c", lib + 'verify_copy "$1" "$2" "$3"',
                                "_", part, prev, strict],
                               capture_output=True, text=True, timeout=30)
            return r.returncode

        runs = t("runs", {"runs.csv": 3})
        readings = t("readings", {"readings.csv": 5})
        check("a file that will not open", rc(junk), 1)
        check("a tarball holding no history (runs.csv alone)", rc(runs), 2)
        check("no Pi: readings.csv alone is a pool", rc(readings), 0)
        check("the author's mode still requires samples.csv", rc(readings, strict="1"), 2)
        had_samples = t("had", {"samples.csv": 3, "readings.csv": 5})
        check("once samples.csv was there, losing it is refused in either mode",
              rc(readings, had_samples), 2)
        shorter = t("shorter", {"readings.csv": 3})
        check("an append-only file shorter than last time is a shrink",
              rc(shorter, readings), 3)
        chem_then = t("chem-then", {"readings.csv": 5, "chemicals.csv": 6})
        chem_now = t("chem-now", {"readings.csv": 5, "chemicals.csv": 4})
        check("a deleted dose is not a shrink (chemicals.csv can lose a row)",
              rc(chem_now, chem_then), 0)
        s5 = t("s5", {"samples.csv": 5})
        s4 = t("s4", {"samples.csv": 4})
        s6 = t("s6", {"samples.csv": 6})
        check("strict: fewer samples is a shrink", rc(s4, s5, "1"), 3)
        check("strict: more samples is accepted", rc(s6, s5, "1"), 0)
        check("an earlier copy without a file is no baseline for it",
              rc(t("first", {"readings.csv": 5, "lab.csv": 2}), readings), 0)
        check("but an append-only file that vanished has shrunk to nothing",
              rc(t("vanished", {"lab.csv": 2}), readings), 3)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def t_the_pulls_history_list_is_the_configs():
    print("\n  pull-backup — the history it looks for is config.HISTORY_FILES")
    body = _read("deploy/pull-backup.sh", "the off-site history list")
    if body is None:
        return
    h = re.search(r'(?m)^HISTORY="([^"]*)"', body)
    g = re.search(r'(?m)^GROWS_ONLY="([^"]*)"', body)
    check("both lists are there", bool(h and g), True)
    if not (h and g):
        return
    check("HISTORY is config.HISTORY_FILES", h.group(1).split(), list(config.HISTORY_FILES))
    grows = set(g.group(1).split())
    check("GROWS_ONLY is a subset of it", sorted(grows - set(config.HISTORY_FILES)), [])
    check("and leaves out the two files a person can delete a row from",
          sorted(grows & {"chemicals.csv", "stock.csv"}), [])


def _serve(body, work):
    """backup-serve.sh with its two paths pointed into WORK."""
    d = os.path.join(work, "backups")
    stamp = os.path.join(work, "offsite-pull")
    os.makedirs(d)
    s = body.replace("DIR=/var/lib/poolhound/backups", f"DIR={d}", 1)
    s = s.replace("STAMP=/var/lib/poolhound/status/offsite-pull", f"STAMP={stamp}", 1)
    p = os.path.join(work, "serve.sh")
    with open(p, "w") as f:
        f.write(s)
    return p, d, stamp


def t_the_backup_key_can_list_fetch_and_ack_and_nothing_else():
    """The forced command is the whole of what the off-site key can do."""
    print("\n  backup-serve — the backup key's only command")
    body = _read("deploy/backup-serve.sh", "the backup key's forced command")
    if body is None:
        return
    work = tempfile.mkdtemp(prefix="poolhound-serve-")
    try:
        p, d, stamp = _serve(body, work)
        real = "poolhound-20261201-024000.tgz"
        with open(os.path.join(d, real), "wb") as f:
            f.write(b"THE-TARBALL")
        secret = os.path.join(work, "secret")
        with open(secret, "w") as f:
            f.write("SECRET")
        os.symlink(secret, os.path.join(d, "poolhound-20261202-024000.tgz"))
        with open(os.path.join(d, "poolhound-evil.tgz"), "w") as f:
            f.write("EVIL")
        open(os.path.join(d, ".poolhound-20261203-024000.tgz.part"), "w").close()
        open(stamp, "w").close()

        def run(req):
            env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin")}
            if req is not None:
                env["SSH_ORIGINAL_COMMAND"] = req
            r = subprocess.run(["sh", p], capture_output=True, timeout=30, env=env)
            return r.returncode, r.stdout.decode(errors="replace")

        rc, out = run("list")
        check("list names the regular tarballs, not a link or a part file",
              (rc, out.split()), (0, sorted([real, "poolhound-evil.tgz"])))
        check("get streams one", run(f"get {real}"), (0, "THE-TARBALL"))
        check("a link is never followed", run("get poolhound-20261202-024000.tgz")[0], 2)
        check("a name of another shape is refused, even when the file exists",
              run("get poolhound-evil.tgz"), (2, ""))
        for req in ("id", "", None, "list; id", f"get {real}; id", f"get ../{real}",
                    "get /etc/passwd", f"get  {real}", "sh", "scp -f x"):
            rc, out = run(req)
            check(f"refused: {req!r}", (rc, out), (2, ""))
        check("nothing has been acknowledged yet", os.path.getsize(stamp), 0)
        rc, _ = run(f"ack {real}")
        got = open(stamp).read().strip().split("\t")
        check("ack records the name it was told, after a timestamp",
              (rc, got[-1], len(got)), (0, real, 2))
        check("ack of a name that is not there is refused",
              run("ack poolhound-20200101-000000.tgz")[0], 2)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def t_install_check_says_when_the_last_offsite_copy_was_taken():
    print("\n  install.sh --check — the last off-site copy")
    body = _read("deploy/install.sh", "the off-site line in --check")
    if body is None:
        return
    fns = [_fn(body, n) for n in ("file_mtime", "offsite_last", "offsite_seen", "offsite_check")]
    check("the off-site helpers are defined", all(fns), True)
    if not all(fns):
        return
    work = tempfile.mkdtemp(prefix="poolhound-offcheck-")
    try:
        stamp = os.path.join(work, "offsite-pull")
        stubs = ('ok(){ printf "OK %s\\n" "$*"; }\nwarn(){ printf "WARN %s\\n" "$*"; }\n'
                 'envget(){ [ "$1" = POOLHOUND_BACKUP_OFFBOX ] && printf "%s" "$OFFBOX"; }\n'
                 f'OFFSITE_STAMP="{stamp}"\nOFFSITE_STALE_H=72\n')

        def grade(offbox=""):
            r = subprocess.run(["bash", "-c", stubs + "".join(fns) + "offsite_check"],
                               capture_output=True, text=True, timeout=30,
                               env=dict(os.environ, OFFBOX=offbox))
            return r.returncode, r.stdout.strip()

        def seen():
            return subprocess.run(["bash", "-c", stubs + "".join(fns) + "offsite_seen"],
                                  capture_output=True, text=True, timeout=30,
                                  env=dict(os.environ, OFFBOX="")).returncode

        rc, out = grade()
        check("no stamp: a warning that the backups are here only",
              (rc, out.startswith("WARN every backup is on this machine only")), (0, True))
        check("and the installer's closing reminder is due", seen(), 1)
        open(stamp, "w").close()
        check("an empty stamp (never pulled) says the same",
              grade()[1].startswith("WARN every backup"), True)
        with open(stamp, "w") as f:
            f.write("2026-12-01T04:10:00Z\tpoolhound-20261201-024000.tgz\n")
        rc, out = grade()
        check("a fresh pull is ok, with the name",
              (rc, out.startswith("OK copied off this machine 0h ago"),
               "poolhound-20261201-024000.tgz" in out), (0, True, True))
        check("and the reminder is not", seen(), 0)
        old = time.time() - 100 * 3600
        os.utime(stamp, (old, old))
        check("a pull 100h ago is a warning",
              grade()[1].startswith("WARN the last off-site pull was 100h ago"), True)
        with open(stamp, "w") as f:
            f.write("2026-12-01T04:10:00Z\t$(id)\n")
        check("a name of the wrong shape is not believed",
              grade()[1].startswith("WARN every backup"), True)
        check("POOLHOUND_BACKUP_OFFBOX counts as off-site",
              grade("/mnt/elsewhere")[1], "OK backups are also copied to /mnt/elsewhere")
    finally:
        shutil.rmtree(work, ignore_errors=True)


def t_the_backup_key_line_is_pinned_and_takes_no_options_of_its_own():
    print("\n  install.sh --add-backup-key — the authorized_keys line")
    body = _read("deploy/install.sh", "the backup key's authorized_keys line")
    if body is None:
        return
    m = re.search(r'(?m)^  \[\[ "\$key" =~ (.+?) \]\] \\$', body)
    check("the key is matched whole", bool(m), True)
    check("every line is pinned to the helper with restrict",
          "printf 'command=\"%s\",restrict %s %s%s\\n' \"$BACKUP_SERVE\"" in body, True)
    check("the key file is root's, not the backup user's",
          'chown root:root "$ak"; chmod 0644 "$ak"' in body, True)
    if not m:
        return
    blob = "AAAAC3NzaC1lZDI1NTE5AAAAIOv1d4Yj0b3bq7m3x2ZqgJfQ9Y5b6vK8m4pW2s9cXyZ"

    def ok(key):
        return subprocess.run(["bash", "-c", f'key="$1"; [[ "$key" =~ {m.group(1)} ]]',
                               "_", key], capture_output=True, timeout=30).returncode == 0
    check("an ed25519 key with a plain comment", ok(f"ssh-ed25519 {blob} me@laptop"), True)
    check("and without one", ok(f"ssh-ed25519 {blob}"), True)
    for bad in (f'ssh-ed25519 {blob} x",command="sh',
                f'command="sh" ssh-ed25519 {blob}',
                f"ssh-ed25519 {blob} a\nssh-ed25519 {blob}",
                f"ssh-ed25519 {blob} has,comma",
                "ssh-dss AAAAB3 old", f"ssh-ed25519 {blob}!"):
        check(f"refused: {bad[:40]!r}", ok(bad), False)


def t_the_pulls_schedule_carries_nothing_a_scheduler_would_parse():
    print("\n  pull-backup — the schedule line, and what may reach ssh")
    body = _read("deploy/pull-backup.sh", "the off-site schedule")
    if body is None:
        return
    fn = _fn(body, "schedule_text")
    pre = [_assign(body, n) for n in ("SAFE_PATH", "SCHED_LABEL", "SCHED_TAG")]
    check("the schedule writer is defined", bool(fn and all(pre)), True)
    if not (fn and all(pre)):
        return
    import plistlib
    work = tempfile.mkdtemp(prefix="poolhound-sched-")
    try:
        head = 'die(){ printf "DIE %s\\n" "$*"; exit 1; }\n' + "".join(pre)

        def text(os_name, dest, key=""):
            r = subprocess.run(
                ["bash", "-c", head + fn + 'schedule_text "$1" /opt/poolhound/deploy/pull-backup.sh',
                 "_", os_name], capture_output=True, text=True, timeout=30,
                env=dict(os.environ, DEST=dest, PULL_FROM="poolhound-backup@pool.example.com",
                         PULL_KEY=key))
            return r.returncode, r.stdout

        rc, line = text("Linux", work, os.path.join(work, "k"))
        check("Linux: one crontab line, tagged, carrying the mode",
              (rc, line.count("\n"), line.startswith("10 4 * * * POOLHOUND_PULL_FROM="
                                                     "poolhound-backup@pool.example.com"),
               line.rstrip().endswith("# poolhound-backup-pull"),
               f"POOLHOUND_PULL_KEY={work}/k" in line), (0, 1, True, True, True))
        rc, pl = text("Darwin", work)
        try:
            d = plistlib.loads(pl.encode())
        except Exception:
            d = {}
        check("macOS: a plist launchd can read, under its own label",
              (rc, d.get("Label"), d.get("EnvironmentVariables", {}).get("POOLHOUND_PULL_FROM")),
              (0, "com.poolhound.backup-pull-ssh", "poolhound-backup@pool.example.com"))
        check("never the Azure mode's label", "com.poolhound.backup-pull<" in pl, False)
        rc, out = text("Linux", work + "/with space")
        check("a path a crontab would split is refused", (rc, out.startswith("DIE")), (1, True))
        rc, out = text("Linux", work + "/50%")
        check("and one with cron's % in it", rc, 1)
        script = os.path.join(config.root(), "deploy", "pull-backup.sh")
        for bad in ("-oProxyCommand=touch", "a b", "user@host;id", "@host"):
            r = subprocess.run(["bash", script, "--print-schedule"], capture_output=True,
                               text=True, timeout=30,
                               env=dict(os.environ, POOLHOUND_PULL_FROM=bad,
                                        POOLHOUND_PULL_DIR=work, HOME=work))
            check(f"POOLHOUND_PULL_FROM={bad!r} never reaches ssh", r.returncode, 1)
    finally:
        shutil.rmtree(work, ignore_errors=True)
