"""Which CI legs a change needs, so a one-package change does not pay for the whole workspace.

THE UNITS. A change selects WORKSPACE PACKAGES and CONTRACT SUITES:

  package    a member under `packages/`. A path under `packages/<name>/` selects it, and every
             member that depends on it (its REVERSE closure, from each member's `pyproject.toml`:
             `dependencies` and every optional dependency, by name) is selected with it: a change
             to a library is a change to everything built on it.
  contract   a suite that proves an adapter against the REAL dependency (a server, a downloaded
             binary, an upstream API): `ci/contracts.toml`. It runs when its INPUTS moved: the
             DIGEST of its files (blob ids at the commit) and of the locked versions of the
             distributions it names differs between the change's base and head. Equal digests are
             the proof that nothing it tests changed; it then stays skipped, and says so.

WHAT SELECTS EVERYTHING (`mode=all`): a push to `base`, the nightly schedule, a manual dispatch, a
workflow_call with no package named, and any changed path outside `packages/` that is not
documentation: the workflows, `ci/` (this file included), the root tests and conftest,
`.github/`, a new or unknown file. Unknown is never "nothing". The root `pyproject.toml` is read:
a change confined to the tables only the always-run lint and types jobs read (`LINT_ONLY`)
selects nothing; any other table is everything.

`uv.lock` IS READ, NOT MATCHED. A lock change selects the members whose locked closure (every
dependency and every extra, transitively, markers ignored: an over-approximation) contains a
distribution whose entry changed, and the contracts that name it. A changed distribution that no
member's closure holds (pytest, mypy, a test-only client) is the toolchain: everything. A change
to the lock's header (requires-python, resolution markers, the manifest) is everything.

DOCUMENTATION is a root `*.md` file or `LICENSE`. It selects no package; the root suite (which
reads the root README) runs on every change, so it still has a reader.

OUTPUTS (`--github-output`), each consumed by `.github/workflows/ci.yml`:
  mode          all | affected
  packages      JSON list of selected members
  pytest_args   the test paths and `--cov=` sources for the locked pytest job
  contracts     `--contracts` value for the root conftest: the selected contract ids, or `all`
  cov_omit      comma list of source globs a NOT-run contract carries the coverage of (unchanged
                files keep the coverage their last full run measured; omitted from the floor)
  cov_workspace true when a member under the workspace coverage floor is selected
  lowest        JSON `{"include": [...]}`: the test-lowest legs of the selected members
  jobs          JSON list of the conditional jobs that MUST run and pass (the `test` job holds
                each one to `success`: a selected job that skipped is red)

Exit 0, 2 when it could not look (a missing file, a git read that failed, an unknown member).
"""

from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONTRACTS = "ci/contracts.toml"
LOWEST = "ci/test-lowest.toml"
LOCK = "uv.lock"
PYPROJECT = "pyproject.toml"

#: Root pyproject tables read only by jobs that run on EVERY change (lint, types): a change confined
#: to them selects no package. Any other table (pytest, coverage, uv, the dependency groups) is
#: everything. NOT `tool.importlinter`: content-data's suite reads its contracts and proves each one
#: fires (test_contracts.py). A table a test reads leaves this set.
LINT_ONLY = frozenset({"tool.ruff", "tool.mypy", "tool.vulture"})

#: Members with their own coverage floor in ci.yml (raised only until each reaches the workspace's).
#: tests/test_ci_affected.py holds this set equal to the floors the workflow declares.
OWN_FLOOR = frozenset({"market-ports", "content-data", "learn-kit"})

#: The conditional jobs, by what selects them. `pytest` always runs (the root suite reads every
#: package); the rest skip when nothing they test changed.
PER_PACKAGE_JOBS = {"py311": "platform-kit", "serve-profiles": "serve-profiles"}

_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_DOCS = re.compile(r"^(?:[^/]+\.md|LICENSE)$")


class CouldNotLook(Exception):
    """An input the decision needs is missing or unreadable: exit 2, never a guess."""


def canon(name: str) -> str:
    """PEP 503 normalised name."""
    return re.sub(r"[-_.]+", "-", name).lower()


@dataclass(frozen=True)
class Member:
    """One workspace package."""

    name: str
    module: str
    deps: frozenset[str]


@dataclass(frozen=True)
class Contract:
    """A suite against a real dependency, and the inputs that decide whether it must run."""

    id: str
    package: str
    paths: tuple[str, ...]
    locked: tuple[str, ...] = ()
    jobs: tuple[str, ...] = ()
    #: source globs whose coverage ONLY this suite's tests complete: omitted from the floor when it
    #: does not run (its inputs, these files included, are then unchanged). Declared, never derived:
    #: a job contract runs no pytest and covers nothing.
    cover: tuple[str, ...] = ()


@dataclass
class Decision:
    """What one change selects, and why (the step summary prints `reasons`)."""

    mode: str
    packages: set[str] = field(default_factory=set)
    contracts: set[str] = field(default_factory=set)
    reasons: list[str] = field(default_factory=list)


# --------------------------------------------------------------------------- the workspace
def members(root: Path = ROOT) -> dict[str, Member]:
    """Every member under packages/, with its first-party dependencies (declared, by name)."""
    found: dict[str, Member] = {}
    for pyproject in sorted(root.glob("packages/*/pyproject.toml")):
        project = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
        name = canon(project["name"])
        if name != pyproject.parent.name:
            raise CouldNotLook(f"{pyproject}: project name {name!r} is not its directory's")
        modules = [p.parent.name for p in (pyproject.parent / "src").glob("*/__init__.py")]
        if len(modules) != 1:
            raise CouldNotLook(f"{pyproject.parent}: want one import package under src/, found {modules}")
        reqs = list(project.get("dependencies", []))
        for extra in project.get("optional-dependencies", {}).values():
            reqs += extra
        names = {canon(hit[1]) for r in reqs if (hit := _NAME.match(r))}
        found[name] = Member(name, modules[0], frozenset(names))
    if not found:
        raise CouldNotLook("no packages/*/pyproject.toml")
    return {n: Member(n, m.module, frozenset(d for d in m.deps if d in found and d != n)) for n, m in found.items()}


def dependents(changed: set[str], graph: dict[str, Member]) -> set[str]:
    """`changed` and every member that depends on one of them, transitively."""
    out = set(changed)
    grew = True
    while grew:
        grew = False
        for m in graph.values():
            if m.name not in out and m.deps & out:
                out.add(m.name)
                grew = True
    return out


def load_contracts(root: Path = ROOT) -> list[Contract]:
    """`ci/contracts.toml`."""
    path = root / CONTRACTS
    if not path.is_file():
        raise CouldNotLook(f"{CONTRACTS} missing")
    rows = tomllib.loads(path.read_text(encoding="utf-8")).get("contract", [])
    return [
        Contract(
            r["id"],
            r["package"],
            tuple(r["paths"]),
            tuple(canon(x) for x in r.get("locked", ())),
            tuple(r.get("jobs", ())),
            tuple(r.get("cover", ())),
        )
        for r in rows
    ]


def load_lowest(root: Path = ROOT) -> list[dict[str, str]]:
    """`ci/test-lowest.toml`: the lowest-bounds legs, one table per leg."""
    path = root / LOWEST
    if not path.is_file():
        raise CouldNotLook(f"{LOWEST} missing")
    return list(tomllib.loads(path.read_text(encoding="utf-8")).get("leg", []))


# --------------------------------------------------------------------------- the lock
def _lock_graph(lock: dict[str, Any]) -> dict[str, set[str]]:
    """Name -> every name it can pull in (dependencies, every extra, dev groups; markers ignored)."""
    graph: dict[str, set[str]] = {}
    for pkg in lock.get("package", []):
        edges = graph.setdefault(canon(pkg["name"]), set())
        lists = [pkg.get("dependencies", [])]
        lists += list(pkg.get("optional-dependencies", {}).values())
        lists += list(pkg.get("dev-dependencies", {}).values())
        for deps in lists:
            edges.update(canon(d["name"]) for d in deps)
    return graph


def _closure(start: str, graph: dict[str, set[str]]) -> set[str]:
    seen, todo = {start}, [start]
    while todo:
        for nxt in graph.get(todo.pop(), ()):
            if nxt not in seen:
                seen.add(nxt)
                todo.append(nxt)
    return seen


def _entries(lock: dict[str, Any]) -> dict[str, list[str]]:
    """Name -> its lock entries, serialised (a name can hold one entry per resolution fork)."""
    out: dict[str, list[str]] = {}
    for pkg in lock.get("package", []):
        out.setdefault(canon(pkg["name"]), []).append(json.dumps(pkg, sort_keys=True))
    return {k: sorted(v) for k, v in out.items()}


def lock_changes(base: dict[str, Any], head: dict[str, Any], names: set[str]) -> tuple[set[str], set[str], str]:
    """(members affected, distributions changed, reason-for-all or "") between two parsed locks."""
    hb = {k: v for k, v in base.items() if k != "package"}
    hh = {k: v for k, v in head.items() if k != "package"}
    if hb != hh:
        return set(), set(), "uv.lock header changed (requires-python / markers / manifest)"
    eb, eh = _entries(base), _entries(head)
    changed = {n for n in set(eb) | set(eh) if eb.get(n) != eh.get(n)}
    graphs = (_lock_graph(base), _lock_graph(head))
    hit: set[str] = set()
    held: set[str] = set()
    for m in names:
        closure = _closure(m, graphs[0]) | _closure(m, graphs[1])
        if closure & changed:
            hit.add(m)
        held |= closure
    orphan = changed - held
    if orphan:
        return hit, changed, f"uv.lock: {', '.join(sorted(orphan))} is in no member's closure (the toolchain)"
    return hit, changed, ""


# --------------------------------------------------------------------------- the decision
def classify(path: str, graph: dict[str, Member]) -> tuple[str, str]:
    """('package', name) | ('docs', '') | ('lock', '') | ('root', path)."""
    parts = path.split("/")
    if len(parts) > 2 and parts[0] == "packages":  # packages/<name>/<file>
        if parts[1] not in graph:
            return ("root", path)  # a new member, or a stray file: unknown is everything
        return ("package", parts[1])
    if path == LOCK:
        return ("lock", "")
    if path == PYPROJECT:
        return ("pyproject", "")
    if _DOCS.match(path):
        return ("docs", "")
    return ("root", path)


def contract_digest(c: Contract, files: dict[str, str], lock: dict[str, Any]) -> str:
    """The sha256 over its matched files' blob ids and its locked names' whole lock CLOSURE.

    A bump of anything the real dependency runs on moves it. `files` is path -> blob id at one
    commit. fnmatch: `*` crosses `/`.
    """
    h = hashlib.sha256()
    for p in sorted(p for p in files if any(fnmatch.fnmatchcase(p, g) for g in c.paths)):
        h.update(f"{p}\0{files[p]}\n".encode())
    entries, graph = _entries(lock), _lock_graph(lock)
    held = set().union(*(_closure(name, graph) for name in c.locked)) if c.locked else set()
    for name in sorted(held):
        h.update(f"lock:{name}\0{entries.get(name)}\n".encode())
    return h.hexdigest()


def pyproject_changes(base: dict[str, Any], head: dict[str, Any]) -> set[str]:
    """The root pyproject's changed tables, `tool.<name>` for a tool table, else the top-level key."""

    def tables(doc: dict[str, Any]) -> dict[str, Any]:
        out = {k: v for k, v in doc.items() if k != "tool"}
        out |= {f"tool.{k}": v for k, v in doc.get("tool", {}).items()}
        return out

    tb, th = tables(base), tables(head)
    return {k for k in set(tb) | set(th) if tb.get(k) != th.get(k)}


def _direct(
    changed: list[str],
    graph: dict[str, Member],
    roots: dict[str, tuple[dict[str, Any], dict[str, Any]]],
    reasons: list[str],
) -> tuple[set[str], str]:
    """(members the paths touch, reason-for-all or "")."""
    direct: set[str] = set()
    for path in changed:
        kind, what = classify(path, graph)
        if kind == "root":
            return set(), f"root change: {what}"
        if kind == "pyproject":
            if PYPROJECT not in roots:
                raise CouldNotLook("pyproject.toml changed but the two copies were not read")
            tables = pyproject_changes(*roots[PYPROJECT])
            if not tables <= LINT_ONLY:
                return set(), f"root change: pyproject.toml [{', '.join(sorted(tables - LINT_ONLY))}]"
            reasons.append(f"pyproject.toml: lint/types tables only [{', '.join(sorted(tables))}]")
        if kind == "package":
            direct.add(what)
        elif kind == "lock":
            if LOCK not in roots:
                raise CouldNotLook("uv.lock changed but the two locks were not read")
            hit, dists, why = lock_changes(*roots[LOCK], set(graph))
            if why:
                return set(), why
            direct |= hit
            reasons.append(f"uv.lock: {len(dists)} distribution(s) changed -> {', '.join(sorted(hit)) or 'no member'}")
    return direct, ""


def decide(  # noqa: PLR0913 -- every input of the decision, so the selftest can hand it each one
    changed: list[str],
    graph: dict[str, Member],
    contracts: list[Contract],
    *,
    digests: dict[str, tuple[str, str]],
    roots: dict[str, tuple[dict[str, Any], dict[str, Any]]] | None = None,
    mode: str = "affected",
    named: set[str] | None = None,
) -> Decision:
    """The selection for one change.

    `digests` is contract id -> (base, head) digest; `roots` is uv.lock / pyproject.toml -> the
    (base, head) parse of each, read when the change touches it.
    """
    everything = Decision("all", set(graph), {c.id for c in contracts})
    if mode == "all":
        everything.reasons.append("full run (push to base, schedule, dispatch)")
        return everything
    d = Decision("affected")
    if named is not None:
        unknown = named - set(graph)
        if unknown:
            raise CouldNotLook(f"named package(s) not in the workspace: {sorted(unknown)}")
        d.reasons.append(f"named: {', '.join(sorted(named))}")
    direct, why = _direct(changed, graph, roots or {}, d.reasons)
    if why:
        everything.reasons.append(why)
        return everything
    direct |= named or set()
    for p in sorted(direct):
        d.reasons.append(f"changed: {p}")
    d.packages = dependents(direct, graph)
    for p in sorted(d.packages - direct):
        d.reasons.append(f"dependent: {p}")
    for c in contracts:
        if c.package not in graph:
            raise CouldNotLook(f"contract {c.id}: no member {c.package}")
        base, head = digests[c.id]
        if base != head:
            d.contracts.add(c.id)
            d.packages |= dependents({c.package}, graph)  # its package's suite runs with it
            d.reasons.append(f"contract {c.id}: inputs moved ({base[:12]} -> {head[:12]})")
        else:
            d.reasons.append(f"contract {c.id}: inputs unchanged ({head[:12]}), not run")
    return d


def outputs(
    d: Decision, graph: dict[str, Member], contracts: list[Contract], legs: list[dict[str, str]]
) -> dict[str, str]:
    """The workflow's view of a decision."""
    pkgs = sorted(d.packages)
    if d.mode == "all":
        pytest_args = "--cov"
        contract_arg = "all"
    else:
        cov = [f"--cov={graph[p].module}" for p in pkgs]
        paths = [f"packages/{p}/tests" for p in pkgs]
        pytest_args = " ".join([*cov, *paths, "tests"])
        contract_arg = ",".join(sorted(d.contracts)) or "none"
    off = [c for c in contracts if c.id not in d.contracts]
    cov_omit = ",".join(g for c in off for g in c.cover)
    lowest = [leg for leg in legs if leg["package"] in d.packages]
    jobs = ["pytest"]
    if lowest:
        jobs.append("test-lowest")
    jobs += [j for j, p in PER_PACKAGE_JOBS.items() if p in d.packages]
    jobs += sorted({j for c in contracts if c.id in d.contracts for j in c.jobs})
    return {
        "mode": d.mode,
        "packages": json.dumps(pkgs),
        "pytest_args": pytest_args,
        "contracts": contract_arg,
        "cov_omit": cov_omit,
        "cov_workspace": json.dumps(any(p not in OWN_FLOOR for p in pkgs)),
        "lowest": json.dumps({"include": lowest}),
        "jobs": json.dumps(jobs),
    }


# --------------------------------------------------------------------------- git
def _git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise CouldNotLook(f"git {' '.join(args)}: {getattr(e, 'stderr', '') or e}") from e


def _tree(rev: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for line in _git("ls-tree", "-r", "--full-tree", rev).splitlines():
        meta, path = line.split("\t", 1)
        out[path] = meta.split()[2]
    return out


def _toml_at(rev: str, path: str) -> dict[str, Any]:
    return tomllib.loads(_git("show", f"{rev}:{path}"))


def main(argv: list[str] | None = None) -> int:
    """Decide, print the decision, and hand it to the workflow."""
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", help="base revision (a PR: the merge commit's first parent)")
    ap.add_argument("--head", default="HEAD")
    ap.add_argument("--all", action="store_true", help="select everything (push to base, schedule, dispatch)")
    ap.add_argument("--packages", default="", help="comma list of members to select with their dependents")
    ap.add_argument("--github-output", action="store_true", help="append to $GITHUB_OUTPUT and the step summary")
    a = ap.parse_args(argv)
    try:
        graph, contracts, legs = members(), load_contracts(), load_lowest()
        named = {canon(p) for p in a.packages.split(",") if p.strip()} or None
        if a.all or (a.base is None and named is None):
            d = decide([], graph, contracts, digests={}, mode="all")
        else:
            changed: list[str] = []
            digests: dict[str, tuple[str, str]] = {}
            roots: dict[str, tuple[dict[str, Any], dict[str, Any]]] = {}
            if a.base is not None:
                changed = [p for p in _git("diff", "--name-only", "--no-renames", a.base, a.head).splitlines() if p]
                tb, th = _tree(a.base), _tree(a.head)
                lb, lh = _toml_at(a.base, LOCK), _toml_at(a.head, LOCK)
                roots = {LOCK: (lb, lh), PYPROJECT: (_toml_at(a.base, PYPROJECT), _toml_at(a.head, PYPROJECT))}
                digests = {c.id: (contract_digest(c, tb, lb), contract_digest(c, th, lh)) for c in contracts}
            else:  # a package named without a diff (a release of it): its contracts run
                digests = {c.id: ("", "named") if c.package in (named or set()) else ("", "") for c in contracts}
            d = decide(changed, graph, contracts, digests=digests, roots=roots, named=named)
        out = outputs(d, graph, contracts, legs)
    except CouldNotLook as e:
        print(f"ci/affected.py: DID NOT FINISH LOOKING -- {e}", file=sys.stderr)
        return 2
    report = [f"mode: {d.mode}", *(f"  {r}" for r in d.reasons), *(f"{k}={v}" for k, v in out.items())]
    print("\n".join(report))
    if a.github_output:
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as fh:
            fh.writelines(f"{k}={v}\n" for k, v in out.items())
        if summary := os.environ.get("GITHUB_STEP_SUMMARY"):
            with open(summary, "a", encoding="utf-8") as fh:
                fh.write("### CI selection\n\n```\n" + "\n".join(report) + "\n```\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
