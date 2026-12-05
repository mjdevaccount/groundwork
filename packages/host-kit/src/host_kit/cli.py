"""``host-kit vendor``: write or check a consumer's vendored copies.

    host-kit vendor --write [--config host-kit.toml] [--root DIR]
    host-kit vendor --check [--config host-kit.toml] [--root DIR]

Exit 0 clean (or written), 1 a copy is missing or drifted, 2 could not look (a config that cannot
be read or acted on, or a running kit that is not the pin). ``--root`` defaults to the config's
directory.
"""

from __future__ import annotations

import argparse
import sys
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _dist_version
from pathlib import Path
from typing import TYPE_CHECKING

from host_kit import vendor

if TYPE_CHECKING:
    from collections.abc import Sequence


def main(argv: Sequence[str] | None = None, *, version: str | None = None) -> int:
    """Run the CLI; returns the exit code. ``version`` overrides the installed one (tests)."""
    ap = argparse.ArgumentParser(prog="host-kit", description="host-kit: vendored host files.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    vp = sub.add_parser("vendor", help="write or check the vendored copies a config declares")
    mode = vp.add_mutually_exclusive_group(required=True)
    mode.add_argument("--write", action="store_true", help="render every declared copy")
    mode.add_argument("--check", action="store_true", help="hold every declared copy to its render")
    vp.add_argument("--config", type=Path, default=Path("host-kit.toml"), metavar="FILE")
    vp.add_argument("--root", type=Path, default=None, metavar="DIR")
    args = ap.parse_args(argv)
    root = args.root if args.root is not None else args.config.parent
    try:
        running = version if version is not None else _dist_version("host-kit")
        config = vendor.load(args.config)
        if args.write:
            written = vendor.write(root, config, running)
            print(f"host-kit vendor: wrote {len(written)} file(s) from host-kit {running}")
            return 0
        found = vendor.check(root, config, running)
    except (vendor.VendorError, OSError, PackageNotFoundError) as e:  # never exit 1: that is drift
        print(f"host-kit vendor: DID NOT FINISH LOOKING -- {type(e).__name__}: {e}", file=sys.stderr)
        return 2
    for f in found:
        print(f"VENDOR {f}")
    n = sum(len(e.files) for e in config.entries)
    if found:
        print(f"host-kit vendor: {len(found)} of {n} vendored file(s) drifted from host-kit {running}")
        return 1
    print(f"host-kit vendor: OK -- {n} vendored file(s) match host-kit {running}")
    return 0


def entry() -> None:  # pragma: no cover -- the console-script shim
    """Console-script entry point."""
    sys.exit(main())
