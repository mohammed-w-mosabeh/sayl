"""How much two connections gain over one, on shaped links in private namespaces. No internet.

uv run python scripts/bench_swarm.py [--mib 48] [--fast 40] [--slow 20]   # Mbit/s
"""

import argparse
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--mib", type=int, default=48, help="file size")
    parser.add_argument("--fast", type=int, default=40, help="Mbit/s of the main line")
    parser.add_argument("--slow", type=int, default=20, help="Mbit/s of the second line")
    args = parser.parse_args()
    if not 2 <= args.mib <= 1024 or not 0 < args.slow <= args.fast <= 1000:
        parser.error("2-1024 MiB, and 0 < slow <= fast <= 1000")
    unshare = shutil.which("unshare")
    if unshare is None:
        parser.error("unshare is needed")
    env = dict(os.environ, SAYL_LAB_MIB=str(args.mib))
    env |= {"SAYL_LAB_FAST": str(args.fast), "SAYL_LAB_SLOW": str(args.slow)}
    # In memory: Swarm syncs a finished file and aria2 does not, which would time the disk.
    with tempfile.TemporaryDirectory(dir="/dev/shm") as folder:
        done = subprocess.run(  # noqa: S603 - argument list
            [
                *(unshare, "-Urn", "--fork", "--kill-child", "--pid", "--mount-proc"),
                *(sys.executable, "-m", "tests.netns_lab", "speed", folder),
            ],
            cwd=ROOT,
            env=env,
            check=False,
        )
    return done.returncode


if __name__ == "__main__":
    sys.exit(main())
