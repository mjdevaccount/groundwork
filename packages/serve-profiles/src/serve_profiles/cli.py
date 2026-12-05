"""``serve-profiles``: validate, check, render and smoke a profile.

    serve-profiles validate      [--profile NAME|FILE]
    serve-profiles check         [--profile NAME|FILE]
    serve-profiles render        [--profile NAME|FILE] --target llama-swap|presets --models-dir DIR
                                 [--server PATH] [--logs-dir DIR] [--port N] [--out FILE]
                                 [--alias MODEL=NAME[,NAME...]]...
    serve-profiles smoke         [--profile NAME|FILE] --cache DIR
    serve-profiles swap-validate [--profile NAME|FILE] --cache DIR --config FILE
    serve-profiles presets-validate [--profile NAME|FILE] --cache DIR --presets FILE
    serve-profiles list

Exit 0 clean, 1 findings (an invalid manifest, a pin upstream contradicts, a server that did not
boot or complete, a config llama-swap rejects, presets the pinned router does not read as meant),
2 could not look (a file that cannot be read, an upstream that cannot be reached, a download that
did not verify, a binary that cannot start, bad arguments). Could-not-look is never a pass.
``--profile`` is a bundled profile's name or a path to a ``.toml``; it defaults to the only
bundled profile when there is exactly one.
"""

from __future__ import annotations

import argparse
import contextlib
import sys
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING

from serve_profiles import render, router, rules, schema, smoke
from serve_profiles.fetch import FetchError
from serve_profiles.upstream import GitHub, UpstreamError

if TYPE_CHECKING:
    from collections.abc import Sequence

    from serve_profiles.upstream import Upstream

_NAME = "serve-profiles"


def bundled() -> dict[str, str]:
    """The profiles shipped with the package: name -> manifest text."""
    root = resources.files("serve_profiles") / "profiles"
    return {
        p.name.removesuffix(".toml"): p.read_text(encoding="utf-8") for p in root.iterdir() if p.name.endswith(".toml")
    }


def _load(spec: str | None) -> schema.Profile:
    shipped = bundled()
    if spec is None:
        if len(shipped) != 1:
            raise OSError(f"name a profile: {sorted(shipped)}")
        return schema.loads(next(iter(shipped.values())))
    if spec in shipped:
        return schema.loads(shipped[spec])
    if spec.endswith(".toml"):
        return schema.load(Path(spec))
    raise OSError(f"{spec!r} is neither a bundled profile {sorted(shipped)} nor a .toml file")


def _could_not_look(msg: str) -> int:
    print(f"{_NAME}: DID NOT FINISH LOOKING (could not look) -- {msg}", file=sys.stderr)
    return 2


def _findings(what: str, found: list[str], ok: str) -> int:
    for f in found:
        print(f"FINDING {f}")
    if found:
        print(f"{_NAME} {what}: {len(found)} finding(s)")
        return 1
    print(f"{_NAME} {what}: OK -- {ok}")
    return 0


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=_NAME, description="Known-good llama.cpp serving profiles.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list", help="the bundled profiles")
    for name, text in (
        ("validate", "the manifest against the schema and its own known-bad list (offline)"),
        ("check", "validate, then hold the pins to what upstream published (network)"),
    ):
        p = sub.add_parser(name, help=text)
        p.add_argument("--profile")
    r = sub.add_parser("render", help="write the profile in an upstream format")
    r.add_argument("--profile")
    r.add_argument("--target", required=True, choices=["llama-swap", "presets"])
    r.add_argument("--models-dir", required=True)
    r.add_argument("--server")
    r.add_argument("--logs-dir")
    r.add_argument("--port", type=int)
    r.add_argument("--alias", action="append", default=[], metavar="MODEL=NAME[,NAME...]")
    r.add_argument("--out", type=Path)
    s = sub.add_parser("smoke", help="boot the pinned CPU build with the profile's flags (network)")
    s.add_argument("--profile")
    s.add_argument("--cache", type=Path, required=True)
    v = sub.add_parser("swap-validate", help="llama-swap -validate, at the pinned version, on a rendered config")
    v.add_argument("--profile")
    v.add_argument("--cache", type=Path, required=True)
    v.add_argument("--config", type=Path, required=True)
    pv = sub.add_parser("presets-validate", help="the pinned llama-server as a router, on a rendered presets INI")
    pv.add_argument("--profile")
    pv.add_argument("--cache", type=Path, required=True)
    pv.add_argument("--presets", type=Path, required=True)
    return ap


def _parse_aliases(given: list[str]) -> dict[str, tuple[str, ...]]:
    """``MODEL=NAME[,NAME...]`` options, in order; a model named twice keeps both lists."""
    out: dict[str, tuple[str, ...]] = {}
    for spec in given:
        model, sep, names = spec.partition("=")
        if not sep or not model or not names:
            raise ValueError(f"--alias {spec!r}: expected MODEL=NAME[,NAME...]")
        out[model] = out.get(model, ()) + tuple(names.split(","))
    return out


def _render(args: argparse.Namespace, profile: schema.Profile) -> int:
    try:
        host = render.Host(
            models_dir=args.models_dir,
            server=args.server,
            logs_dir=args.logs_dir,
            port=args.port,
            aliases=_parse_aliases(args.alias),
        )
        text = render.llama_swap(profile, host) if args.target == "llama-swap" else render.presets(profile, host)
    except ValueError as e:
        return _could_not_look(str(e))
    if args.out is None:
        sys.stdout.flush()
        sys.stdout.buffer.write(text.encode("utf-8"))  # LF and UTF-8 on every platform, as --out writes
        sys.stdout.buffer.flush()
    else:
        try:
            args.out.write_bytes(text.encode("utf-8"))  # LF on every platform: the golden files are LF
        except OSError as e:
            return _could_not_look(f"--out {args.out}: {e}")
    print(f"{_NAME} render: {args.target} from {profile.name} ({rules.proof(profile).status})", file=sys.stderr)
    return 0


def _platform() -> str:
    found = smoke.runner_platform()
    if found is None:
        raise FetchError("no upstream build for this machine (win-x64 and ubuntu-x64 only)")
    return found


def _run(args: argparse.Namespace, profile: schema.Profile, upstream: Upstream) -> int:  # noqa: PLR0911
    if args.cmd == "validate":
        return _findings("validate", rules.validate(profile), f"{profile.name} is valid")
    if args.cmd == "check":
        try:
            found = rules.check(profile, upstream)
        except UpstreamError as e:
            return _could_not_look(str(e))
        p = profile.pins
        return _findings(
            "check", found, f"{p.llama_cpp_release} is stable, ships {p.llama_cpp_build}, builds CUDA {p.cuda}"
        )
    if args.cmd == "render":
        return _render(args, profile)
    try:
        if args.cmd == "smoke":
            done = smoke.run(profile, upstream, args.cache, _platform())
            drafted = f", {done.accepted}/{done.drafted} drafted tokens accepted" if done.drafted else ""
            print(f"{_NAME} smoke: OK -- {done.tokens} token(s){drafted}: {done.text[:120]!r}")
            return 0
        if args.cmd == "presets-validate":
            found = router.check(profile, upstream, args.cache, _platform(), args.presets)
            return _findings("presets-validate", found, f"llama.cpp {profile.pins.llama_cpp_build} lists every model")
        code, output = smoke.swap_validate(profile, upstream, args.cache, _platform(), args.config)
    except FetchError as e:
        return _could_not_look(str(e))
    except smoke.SmokeFailed as e:
        print(f"{_NAME} smoke: FAILED -- {e}")
        return 1
    print(output)
    if code not in (0, 1):
        return _could_not_look(f"llama-swap -validate exited {code}")
    print(f"{_NAME} swap-validate: {'OK' if code == 0 else 'REJECTED'} -- llama-swap {profile.pins.llama_swap}")
    return code


def _tolerant_streams() -> None:
    # Model text reaches stdout (the smoke prints the reply). On a cp1252 console (Windows CI) a
    # character outside the code page raised UnicodeEncodeError AFTER the smoke passed, so the
    # job read red on output alone, and only on the runs whose reply held such a character.
    # Print it escaped instead. Same rule as mcp-catalog's cli._tolerant_streams; kept as a twin,
    # not a shared dependency, because the two wheels release independently.
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(ValueError, OSError):  # a closed or detached stream
                reconfigure(errors="backslashreplace")


def main(argv: Sequence[str] | None = None, *, upstream: Upstream | None = None) -> int:
    """Run the CLI; returns the exit code. ``upstream`` replaces GitHub (tests)."""
    _tolerant_streams()
    args = _parser().parse_args(argv)
    if args.cmd == "list":
        for name in sorted(bundled()):
            print(name)
        return 0
    try:
        profile = _load(args.profile)
    except OSError as e:
        return _could_not_look(str(e))
    except schema.ProfileError as e:
        print(f"FINDING {e}")
        print(f"{_NAME} {args.cmd}: the manifest is not valid")
        return 1
    return _run(args, profile, upstream if upstream is not None else GitHub())


def entry() -> None:  # pragma: no cover -- the console-script shim
    """Console-script entry point."""
    sys.exit(main())
