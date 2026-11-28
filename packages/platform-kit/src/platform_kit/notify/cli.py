"""`platform-kit-notify` -- the push-quota policy for consumers that are not Python, and the gates they run.

  platform-kit-notify shell [POLICY]                 `_ENP_<NAME>='<v>'` lines for a shell library to eval
  platform-kit-notify rows CASES                     the shared cases as TAB rows for a shell test
  platform-kit-notify check-pin POLICY CASES         exit 1 unless CASES pins POLICY's LF sha256
  platform-kit-notify check-copy FILE [POLICY]       exit 1 unless FILE is byte-identical (LF) to POLICY
  platform-kit-notify am-night ALERTMANAGER_YML [--policy FILE] [--interval NAME]
                                                     exit 1 unless the Alertmanager night mute == policy.night
                                                     (needs the `[alertmanager]` extra)
  platform-kit-notify senders [--registry FILE] [--policy FILE]
                                                     validate the sender registry against the policy; list it

POLICY / --policy default to $PLATFORM_KIT_NOTIFY_POLICY, --registry to $PLATFORM_KIT_NOTIFY_PUBLISHERS.
The package ships no policy and no registry: neither given is BLIND, never a default.

Exit 0 = clean, 1 = findings, 2 = BLIND (unreadable / invalid input, nothing configured, a missing
extra): a crashed check must never look like a passing one. Also `python -m platform_kit.notify.cli`.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, cast

from . import policy as pol
from . import publishers as pubs

if TYPE_CHECKING:
    import io

_NL = chr(10)
_PROG = "platform-kit-notify"


def _parse(argv: list[str] | None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog=_PROG, description=(__doc__ or "").split(_NL)[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("shell").add_argument("policy", nargs="?", type=Path, default=None)
    sub.add_parser("rows").add_argument("cases", type=Path)
    cp = sub.add_parser("check-pin")
    cp.add_argument("policy", type=Path)
    cp.add_argument("cases", type=Path)
    cc = sub.add_parser("check-copy")
    cc.add_argument("file", type=Path)
    cc.add_argument("policy", nargs="?", type=Path, default=None)
    am = sub.add_parser("am-night")
    am.add_argument("alertmanager_yml", type=Path)
    am.add_argument("--policy", type=Path, default=None)
    am.add_argument("--interval", default="quiet-night")
    se = sub.add_parser("senders")
    se.add_argument("--registry", type=Path, default=None)
    se.add_argument("--policy", type=Path, default=None)
    return ap.parse_args(argv)


def _report(name: str, found: list[str], ok: str) -> int:
    for f in found:
        print(f"  {f}")
    print(f"{name}: {len(found)} finding(s)" if found else f"{name}: OK ({ok})")
    return 1 if found else 0


def _run(a: argparse.Namespace) -> int:
    if a.cmd == "shell":
        print(_NL.join(pol.shell_lines(pol.load(a.policy))))
        return 0
    if a.cmd == "rows":
        print(_NL.join(pol.case_rows(json.loads(a.cases.read_text(encoding="utf-8")))))
        return 0
    if a.cmd == "check-pin":
        pol.load(a.policy)
        msg = pol.check_pin(a.policy, a.cases)
        return _report("notify policy pin", [msg] if msg else [], pol.sha256_lf(a.policy)[:12])
    if a.cmd == "check-copy":
        released = pol.policy_path(a.policy)
        if a.file.exists() and released.exists() and a.file.samefile(released):
            # FILE compared with itself (POLICY or the env var naming FILE) proves nothing: BLIND.
            raise ValueError(f"check-copy compares {a.file} with itself; give the released policy as POLICY")
        pol.load(a.file)
        pol.load(released)
        got, want = pol.sha256_lf(a.file), pol.sha256_lf(released)
        found = [] if got == want else [f"{a.file} sha256 {got[:12]} != released policy {want[:12]}"]
        return _report("notify policy copy", found, want[:12])
    if a.cmd == "am-night":
        from .alertmanager import am_night_findings

        p = pol.load(a.policy)
        found = am_night_findings(a.alertmanager_yml.read_text(encoding="utf-8"), p, a.interval)
        return _report(
            "alertmanager night", found, f"{a.interval} == {p.night_start:02d}:00-{p.night_end:02d}:00 {p.night_tz}"
        )
    senders = pubs.load(a.registry)  # the one subcommand left: argparse refuses any other
    for s in senders:
        print(f"  {s.mode:9} {s.route:10} {s.name:34} {s.repo}")
    open_ = pubs.uncounted(senders)
    found = pubs.policy_findings(senders, pol.load(a.policy))
    note = f"{len(senders)} senders, {len(open_)} uncounted: {', '.join(s.name for s in open_) or 'none'}"
    return _report("notify senders", found, note)


def main(argv: list[str] | None = None) -> int:
    """Run one subcommand. 0 clean, 1 findings, 2 BLIND -- never 1 for a usage error, never 0 for a crash."""
    cmd = "?"
    try:
        # Windows python prints CRLF; a shell evals these lines and a stray CR would ride into a value.
        cast("io.TextIOWrapper", sys.stdout).reconfigure(newline=_NL)
        a = _parse(argv)
        cmd = a.cmd
        return _run(a)
    except SystemExit as exc:  # argparse: --help is 0, a usage error is 2 -- never 1 (= findings)
        return 0 if exc.code in (0, None) else 2
    except Exception as exc:  # ANY crash (bad JSON/YAML, missing key, unreadable file, no extra) is BLIND
        print(f"{_PROG} {cmd}: BLIND -- {exc.__class__.__name__}: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
