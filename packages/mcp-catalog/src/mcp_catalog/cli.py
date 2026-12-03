"""`mcp-catalog`: check a repository's catalog, and render or write each client's configuration.

    mcp-catalog check [--live] [--no-probe] [--prune-baseline | --write-baseline] [--against REF]
    mcp-catalog render --client C [--server S] [--set k=v]... [--have NAME,...]
    mcp-catalog render-charter --charter-file F (--out P | --check P) [--set k=v]...
    mcp-catalog render-desktop --config P [--set k=v]...     (env values as JSON on stdin)
    mcp-catalog render-gateway --server S
    mcp-catalog strays [--config P]
    mcp-catalog usage --projects DIR [--days N] [--tool-days N] [--per-tool] [--json]
                      [--toolsearch [--toolsearch-cache P] [--toolsearch-budget S] ...]

Exit 0 clean, 1 findings or a refused write (nothing written), 2 could not look. The repository is
the current directory (`--root` to change it) and its `mcp-catalog.toml` says where things are.
Writers render from the catalog, write atomically, re-read what landed and print names, never values.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import pathlib
import sys
import tempfile
import traceback
from collections.abc import Callable, Sequence

from mcp_catalog import agents, render, usage
from mcp_catalog.catalog import CLIENTS, Index, load_catalog, schema_findings
from mcp_catalog.clients import read_json
from mcp_catalog.errors import EXIT_BLIND, EXIT_CLEAN, EXIT_FINDINGS, Blind, Refused
from mcp_catalog.layout import Layout, Vars, layout_vars, load_layout
from mcp_catalog.run import Check, CheckOptions, check, live_inputs

Out = Callable[[str], None]


def atomic_write(path: pathlib.Path, text: str) -> None:
    """Whole-file swap (BOM-less UTF-8), then a re-read: success is what landed, never what was meant."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        pathlib.Path(tmp).unlink(missing_ok=True)
        raise
    if path.read_text(encoding="utf-8") != text.replace("\r\n", "\n"):
        raise Blind(f"POST-CHECK FAILED: {path} does not read back as written")


def checked_index(layout: Layout) -> Index:
    """The catalog's index; a catalog that fails its schema refuses every writer."""
    cat = load_catalog(layout.catalog)
    if schema_findings(cat):
        raise Refused(f"{layout.rel(layout.catalog)} fails its schema; run mcp-catalog check")
    return Index(cat)


def _vars(layout: Layout, sets: list[str] | None) -> Vars:
    overrides: dict[str, str] = {}
    for kv in sets or []:
        key, _, value = kv.partition("=")
        overrides[key] = value
    return layout_vars(layout, overrides=overrides)


def _render(layout: Layout, a: argparse.Namespace, out: Out) -> int:
    have = {h for h in a.have.split(",") if h} if a.have is not None else None
    try:
        got = render.render_client(checked_index(layout), a.client, _vars(layout, a.set), a.server, have)
    except Refused as exc:  # a script reads render's stdout: its stderr carries the reason alone
        raise Refused(str(exc), bare=True) from None
    out(json.dumps(got[a.server] if a.server else got, indent=2))
    return EXIT_CLEAN


def _render_charter(layout: Layout, a: argparse.Namespace, out: Out) -> int:
    try:
        idx = checked_index(layout)
    except Refused as exc:
        if a.check:
            raise Blind(str(exc)) from None  # a check that cannot render did not look
        raise
    src = pathlib.Path(a.charter_file)
    try:
        text = src.read_text(encoding="utf-8")
    except OSError as exc:
        raise Blind(f"cannot read charter {src}: {exc}") from exc
    want = agents.render_charter(idx, text, src.name, _vars(layout, a.set), layout.agent_mark)
    name = str(agents.frontmatter(text, src.name).get("name") or src.stem)
    servers = [s for s, _ in agents.agent_servers(idx, name)]
    inline = f"inline servers: {', '.join(servers) if servers else 'none'}"
    if a.check:
        try:
            got = pathlib.Path(a.check).read_text(encoding="utf-8")
        except OSError:
            out(f"CHECK: {src.name} NOT installed ({inline})")
            return EXIT_FINDINGS
        if got != want:
            out(f"CHECK: {src.name} DIFFERS from the catalog render of its source ({inline})")
            return EXIT_FINDINGS
        out(f"CHECK: {src.name} current ({inline})")
        return EXIT_CLEAN
    atomic_write(pathlib.Path(a.out), want)
    out(f"rendered {src.name} -> {a.out} ({inline})")
    return EXIT_CLEAN


def _render_desktop(layout: Layout, a: argparse.Namespace, stdin: str, out: Out) -> int:
    idx = checked_index(layout)
    cfg = pathlib.Path(a.config)
    old = read_json(cfg, "Claude Desktop config")
    try:
        values = json.loads(stdin) if stdin.strip() else {}
    except json.JSONDecodeError as exc:
        raise Refused(f"stdin is not JSON ({exc.msg})") from None
    if not isinstance(values, dict) or not all(isinstance(v, dict) for v in values.values()):
        raise Refused("stdin must be a JSON object {server: {ENV_NAME: value}}")
    new, removed = render.render_desktop(idx, old, values, _vars(layout, a.set))
    atomic_write(cfg, json.dumps(new, indent=2, ensure_ascii=False) + "\n")
    if read_json(cfg, "Claude Desktop config (re-read)") != new:
        raise Blind(f"POST-CHECK FAILED: {cfg} does not parse back as rendered")
    names = ", ".join(f"{n}[{len(s.get('env') or {})} env]" for n, s in new["mcpServers"].items())
    gone = f" | removed: {', '.join(removed)}" if removed else ""
    out(f"desktop: {len(new['mcpServers'])} server(s): {names}{gone}")
    return EXIT_CLEAN


def _render_gateway(layout: Layout, a: argparse.Namespace, out: Out) -> int:
    idx = checked_index(layout)
    if a.server not in idx.servers:
        raise Refused(f"no catalog server '{a.server}'")
    out(json.dumps({"mcpAuthorization": {"rules": render.gateway_rules(idx.servers[a.server])}}, indent=2))
    return EXIT_CLEAN


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="mcp-catalog", description=(__doc__ or "").split("\n", 1)[0])
    p.add_argument("--root", default=".", help="the repository whose mcp-catalog.toml to read")
    sub = p.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check", help="every check; exit 0 clean, 1 findings, 2 could not look")
    c.add_argument("--live", action="store_true", help="add the workstation's client configs, hooks and plugins")
    c.add_argument("--no-probe", action="store_true", help="with --live: do not start the agent-inline servers")
    c.add_argument("--prune-baseline", action="store_true")
    c.add_argument("--write-baseline", action="store_true")
    c.add_argument("--against", metavar="REF", help="fail if the baseline gained a line since REF")
    r = sub.add_parser("render", help="one client's launches as JSON")
    r.add_argument("--client", required=True, choices=CLIENTS)
    r.add_argument("--server")
    r.add_argument("--have", help="comma list of env NAMES the caller holds values for")
    rc = sub.add_parser("render-charter", help="a charter as installed (its inline servers rendered)")
    rc.add_argument("--charter-file", required=True)
    g = rc.add_mutually_exclusive_group(required=True)
    g.add_argument("--out", help="write the installed charter here")
    g.add_argument("--check", metavar="INSTALLED", help="exit 1 unless this file == the render")
    rd = sub.add_parser("render-desktop", help="replace a Claude Desktop config's mcpServers (values on stdin)")
    rd.add_argument("--config", required=True)
    for sp in (r, rc, rd):
        sp.add_argument("--set", action="append", help="placeholder override, k=v")
    rg = sub.add_parser("render-gateway", help="a gateway server's mcpAuthorization rules")
    rg.add_argument("--server", required=True)
    st = sub.add_parser("strays", help="user-wide servers the catalog scopes elsewhere")
    st.add_argument("--config", default=str(pathlib.Path.home() / ".claude.json"))
    usage.add_arguments(sub.add_parser("usage", help="tool usage from Claude Code transcripts"))
    return p


def _check(layout: Layout, a: argparse.Namespace, probe: agents.Probe | None, extra: Sequence[Check], out: Out) -> int:
    live = live_inputs(pathlib.Path.home(), None if a.no_probe else probe) if a.live else None
    opts = CheckOptions(prune=a.prune_baseline, write=a.write_baseline, against=a.against)
    return check(layout, live, opts, extra=extra, out=out)


def _strays(layout: Layout, a: argparse.Namespace, out: Out) -> int:
    for n in render.strays(checked_index(layout), read_json(pathlib.Path(a.config), "Claude Code config")):
        out(n)
    return EXIT_CLEAN


def main(
    argv: Sequence[str] | None = None,
    *,
    root: pathlib.Path | None = None,
    probe: agents.Probe | None = None,
    extra: Sequence[Check] = (),
    out: Out = print,
    stdin: Callable[[], str] | None = None,
) -> int:
    """Run one command. `root` overrides `--root`; `probe` starts an inline server for `check --live`."""
    a = _parser().parse_args(list(sys.argv[1:] if argv is None else argv))
    if a.cmd == "usage":
        return usage.main(a, out)
    layout = load_layout(root if root is not None else pathlib.Path(a.root).resolve())
    # bytes, BOM stripped: a shell pipe may or may not carry one
    read = stdin or (lambda: sys.stdin.buffer.read().decode("utf-8"))
    commands: dict[str, Callable[[], int]] = {
        "check": lambda: _check(layout, a, probe, extra, out),
        "render": lambda: _render(layout, a, out),
        "render-charter": lambda: _render_charter(layout, a, out),
        "render-desktop": lambda: _render_desktop(layout, a, read().lstrip("\ufeff"), out),
        "render-gateway": lambda: _render_gateway(layout, a, out),
        "strays": lambda: _strays(layout, a, out),
    }
    return commands[a.cmd]()


def _tolerant_streams() -> None:
    # a message the console cannot encode (a cp1252 console, a non-Latin path) must not turn the
    # exit code it reports into another one: print it escaped instead of raising
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            with contextlib.suppress(ValueError, OSError):  # a closed or detached stream: still return the code
                reconfigure(errors="backslashreplace")


def _say(text: str, *, err: bool = False) -> None:
    # the outcome line is best effort: a closed pipe (`| head`) or stream must not replace the exit code
    with contextlib.suppress(OSError, ValueError):
        print(text, file=sys.stderr if err else sys.stdout)


def guarded(fn: Callable[[], int], name: str = "mcp-catalog") -> int:
    """`fn()`'s exit code, with `Refused` -> 1 and `Blind` or a crash -> 2 (a crash never exits 0 or 1).

    A `Refused(bare=True)` prints its message alone on stderr. stdout and stderr are reconfigured to
    escape what they cannot encode (this changes the process's streams for good), and the outcome
    line is best effort: neither an unencodable character nor a closed pipe changes the exit code.
    """
    try:
        _tolerant_streams()
        return fn()
    except Refused as exc:
        _say(str(exc) if exc.bare else f"{name}: REFUSED (nothing written) -- {exc}", err=True)
        return EXIT_FINDINGS
    except Blind as exc:
        _say(f"{name}: DID NOT FINISH LOOKING -- {exc}")
        return EXIT_BLIND
    except Exception as exc:  # a crashed checker must not exit 0 or 1
        with contextlib.suppress(OSError):
            traceback.print_exc()
        _say(f"{name}: CRASHED -- {type(exc).__name__}: {exc}")
        return EXIT_BLIND


def entry() -> None:  # pragma: no cover - the console script
    """The `mcp-catalog` console script."""
    sys.exit(guarded(main))


if __name__ == "__main__":
    entry()
