"""The server's own memory, measured where it runs.

pool_shape.SERVER_SHARE is what the photo path budgets for the server process,
and the selftest holds the sum under compose's mem_limit. That figure was first
measured on a workstation with an empty data folder: true there, and nothing
said whether it was true on the server with the whole pool history in memory. This
reads the serving process's peak (VmHWM -- the most it has held since it
started) inside the container, so `bootstrap-server.sh --check` compares the
budget with a measurement taken on the server.

    python -m poolhound.memwatch      prints: <peak bytes> <SERVER_SHARE bytes>

The peak is 0 when no serving process is found (or off Linux, with no /proc).
"""
import glob
import os
import sys

SERVER_CMD = "bin/serve"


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


def main():
    from . import pool_shape
    sys.stdout.write(f"{peak_of(SERVER_CMD)} {pool_shape.SERVER_SHARE}\n")


if __name__ == "__main__":
    main()
