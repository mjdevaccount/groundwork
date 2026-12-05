"""ci/affected.py selects what a change needs, and nothing it needs is ever left out.

The selector turns jobs OFF, so its failure mode is a green PR that tested less than it changed.
These are its must-fire cases, each against the REAL workspace graph and config files:

  - a change in package X selects X and every package built on it, and no other package;
  - a root change (the lock's header, ci.yml, a root test, an unknown file) selects everything;
  - a documentation-only change selects no package and no contract suite;
  - a contract suite runs when its adapter's files or its locked distributions move, and not when
    only a consumer of the port changed (its digest is then provably equal);
  - a lock bump of one distribution selects exactly the members whose closure holds it;
  - the full modes (push to base, nightly, dispatch) select everything.

And the inputs it trusts are held true: the declared graph equals the lock's, no package imports
a first-party package it does not declare (an undeclared import would escape the reverse closure),
every member has a test-lowest leg, every contract id marks a test (and every marked id is
declared), every contract's paths hold its own package's import closure and every glob still
matches a file, and the coverage floors the workflow declares are the ones the selector knows.
"""

from __future__ import annotations

import ast
import copy
import importlib.util
import json
import re
import subprocess
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest
import yaml

if TYPE_CHECKING:
    from types import ModuleType

ROOT = Path(__file__).resolve().parents[1]


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("ci_affected", ROOT / "ci" / "affected.py")
    assert spec is not None
    assert spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules["ci_affected"] = mod  # dataclasses resolve their module by name
    spec.loader.exec_module(mod)
    return mod


A = _load()
GRAPH = A.members()
CONTRACTS = A.load_contracts()
LEGS = A.load_lowest()
LOCK = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
SAME = {c.id: ("d", "d") for c in CONTRACTS}


def _decide(changed: list[str], **kw: Any) -> Any:
    kw.setdefault("digests", SAME)
    return A.decide(changed, GRAPH, CONTRACTS, **kw)


def _rdeps(name: str) -> set[str]:
    """The reverse closure, recomputed here by a different walk (a fixpoint over the edges)."""
    out = {name}
    while True:
        more = {m.name for m in GRAPH.values() if m.deps & out} - out
        if not more:
            return out
        out |= more


# --------------------------------------------------------------------------- packages
@pytest.mark.parametrize("name", sorted(GRAPH))
def test_a_change_in_a_package_selects_it_and_its_dependents_only(name: str) -> None:
    d = _decide([f"packages/{name}/src/x.py"])
    assert d.mode == "affected"
    assert d.packages == _rdeps(name)
    assert not d.contracts


def test_the_floor_selects_what_is_built_on_it() -> None:
    # Spelled out once, so a graph edit that drops an edge is visible here.
    d = _decide(["packages/primitives-kit/src/primitives_kit/__init__.py"])
    assert {"primitives-kit", "platform-kit", "market-ports", "content-data"} <= d.packages
    d = _decide(["packages/honesty-stats/README.md"])
    assert d.packages == {"honesty-stats", "learn-kit"}
    d = _decide(["packages/host-kit/tests/host_kit_tests/test_x.py"])
    assert d.packages == {"host-kit"}


@pytest.mark.parametrize(
    "path",
    [
        "uv.lock.bak",
        ".github/workflows/ci.yml",
        "ci/affected.py",
        "ci/test-lowest.toml",
        "tests/test_readme.py",
        "conftest.py",
        "renovate.json",
        "packages/new-package/pyproject.toml",
        "packages/stray.txt",
        "docs/guide.md",
    ],
)
def test_a_root_change_selects_everything(path: str) -> None:
    d = _decide(["packages/host-kit/src/x.py", path])
    assert d.mode == "all"
    assert d.packages == set(GRAPH)
    assert d.contracts == {c.id for c in CONTRACTS}


@pytest.mark.parametrize("paths", [["README.md"], ["CLAUDE.md", "SECURITY.md", "LICENSE"]])
def test_a_docs_only_change_selects_nothing_heavy(paths: list[str]) -> None:
    d = _decide(paths)
    assert d.mode == "affected"
    assert not d.packages
    assert not d.contracts
    out = A.outputs(d, GRAPH, CONTRACTS, LEGS)
    assert json.loads(out["jobs"]) == ["pytest"]  # the root suite alone (it reads the README)
    assert out["pytest_args"] == "tests"
    assert json.loads(out["lowest"]) == {"include": []}


@pytest.mark.parametrize("mode_args", [{"mode": "all"}])
def test_the_full_modes_select_everything(mode_args: dict[str, str]) -> None:
    d = _decide([], **mode_args)
    assert d.packages == set(GRAPH)
    assert d.contracts == {c.id for c in CONTRACTS}
    out = A.outputs(d, GRAPH, CONTRACTS, LEGS)
    assert out["pytest_args"] == "--cov"
    assert out["contracts"] == "all"
    assert out["cov_omit"] == ""
    assert len(json.loads(out["lowest"])["include"]) == len(LEGS)
    assert set(json.loads(out["jobs"])) >= {"pytest", "test-lowest", *A.PER_PACKAGE_JOBS}


def test_the_cli_full_modes(capsys: pytest.CaptureFixture[str]) -> None:
    assert A.main(["--all"]) == 0
    assert "mode: all" in capsys.readouterr().out
    assert A.main([]) == 0  # no diff and nothing named: everything, never nothing
    assert "mode: all" in capsys.readouterr().out
    assert A.main(["--packages", "no-such-package"]) == 2


def test_a_named_package_selects_it_its_dependents_and_its_contracts() -> None:
    for c in CONTRACTS:
        digests = {x.id: ("", "named") if x.package == c.package else ("", "") for x in CONTRACTS}
        d = _decide([], named={c.package}, digests=digests)
        assert d.packages == _rdeps(c.package)
        assert c.id in d.contracts


# --------------------------------------------------------------------------- outputs
def test_outputs_scope_pytest_coverage_and_legs_to_the_selection() -> None:
    d = _decide(["packages/honesty-stats/src/honesty_stats/x.py"])
    out = A.outputs(d, GRAPH, CONTRACTS, LEGS)
    args = out["pytest_args"].split()
    assert "--cov=honesty_stats" in args
    assert "--cov=learn_kit" in args
    assert "packages/learn-kit/tests" in args
    assert args[-1] == "tests"
    assert not any("platform" in a for a in args)
    assert {leg["package"] for leg in json.loads(out["lowest"])["include"]} == {"honesty-stats", "learn-kit"}
    assert "py311" not in json.loads(out["jobs"])
    assert out["contracts"] == "none"


def test_a_per_package_job_runs_exactly_when_its_package_is_selected() -> None:
    for job, pkg in A.PER_PACKAGE_JOBS.items():
        on = A.outputs(_decide([f"packages/{pkg}/src/x.py"]), GRAPH, CONTRACTS, LEGS)
        assert job in json.loads(on["jobs"])
        other = next(n for n in GRAPH if pkg not in _rdeps(n))
        off = A.outputs(_decide([f"packages/{other}/src/x.py"]), GRAPH, CONTRACTS, LEGS)
        assert job not in json.loads(off["jobs"])


# --------------------------------------------------------------------------- contracts
def _tree() -> dict[str, str]:
    files = {p.relative_to(ROOT).as_posix(): "0" * 40 for p in (ROOT / "packages").rglob("*") if p.is_file()}
    assert files
    return files


@pytest.mark.parametrize("contract", CONTRACTS, ids=lambda c: c.id)
def test_an_adapter_edit_moves_its_contract_digest_and_selects_it(contract: Any) -> None:
    tree = _tree()
    base = A.contract_digest(contract, tree, LOCK)
    mine = [p for p in tree if any(A.fnmatch.fnmatchcase(p, g) for g in contract.paths)]
    for glob in contract.paths:  # one dead glob (a renamed file) is an input that stopped counting
        assert any(A.fnmatch.fnmatchcase(p, glob) for p in tree), f"contract {contract.id}: {glob} matches no file"
    for path in mine:
        moved = {**tree, path: "1" * 40}
        head = A.contract_digest(contract, moved, LOCK)
        assert head != base, path
        digests = {**SAME, contract.id: (base, head)}
        d = _decide([path], digests=digests)
        assert contract.id in d.contracts
        assert contract.package in d.packages
        out = A.outputs(d, GRAPH, CONTRACTS, LEGS)
        assert set(contract.jobs) <= set(json.loads(out["jobs"]))
        assert not any(g in out["cov_omit"].split(",") for g in contract.cover)


@pytest.mark.parametrize("contract", CONTRACTS, ids=lambda c: c.id)
def test_a_consumer_only_edit_leaves_the_contract_out_and_says_so(contract: Any) -> None:
    tree = _tree()
    consumer = next(
        p
        for p in sorted(tree)
        if p.startswith(f"packages/{contract.package}/")
        and p.endswith(".py")
        and not any(A.fnmatch.fnmatchcase(p, g) for g in contract.paths)
    )
    base = A.contract_digest(contract, tree, LOCK)
    head = A.contract_digest(contract, {**tree, consumer: "1" * 40}, LOCK)
    assert head == base  # provably nothing it tests moved
    d = _decide([consumer], digests={**SAME, contract.id: (base, head)})
    assert contract.package in d.packages  # the package's fake-backed suite still runs
    assert contract.id not in d.contracts
    assert any(r.startswith(f"contract {contract.id}: inputs unchanged") for r in d.reasons)
    out = A.outputs(d, GRAPH, CONTRACTS, LEGS)
    assert not set(contract.jobs) & set(json.loads(out["jobs"]))
    assert contract.id not in out["contracts"].split(",")
    assert set(contract.cover) <= set(out["cov_omit"].split(","))


def _bump(lock: dict[str, Any], name: str) -> dict[str, Any]:
    out = copy.deepcopy(lock)
    hits = [p for p in out["package"] if A.canon(p["name"]) == name]
    assert hits, name
    for p in hits:
        p["version"] += ".post999"
    return out


@pytest.mark.parametrize("contract", [c for c in CONTRACTS if c.locked], ids=lambda c: c.id)
def test_a_lock_bump_of_its_dependency_selects_its_contract(contract: Any) -> None:
    tree = _tree()
    for name in contract.locked:
        if not any(A.canon(p["name"]) == name for p in LOCK["package"]):
            continue
        head_lock = _bump(LOCK, name)
        base, head = A.contract_digest(contract, tree, LOCK), A.contract_digest(contract, tree, head_lock)
        assert base != head, name
        d = _decide(["uv.lock"], digests={**SAME, contract.id: (base, head)}, roots={"uv.lock": (LOCK, head_lock)})
        assert contract.id in d.contracts, name


@pytest.mark.parametrize("contract", [c for c in CONTRACTS if c.locked], ids=lambda c: c.id)
def test_a_bump_of_anything_its_dependency_runs_on_moves_its_digest(contract: Any) -> None:
    tree = _tree()
    graph = A._lock_graph(LOCK)
    under = set().union(*(A._closure(n, graph) for n in contract.locked)) - set(contract.locked)
    assert under, f"{contract.id}: its locked names pull in nothing"
    for name in sorted(under)[:: max(1, len(under) // 8)]:  # a spread of the closure, not all of it
        assert A.contract_digest(contract, tree, LOCK) != A.contract_digest(contract, tree, _bump(LOCK, name)), name
    outside = next(p["name"] for p in LOCK["package"] if A.canon(p["name"]) not in under | set(contract.locked))
    assert A.contract_digest(contract, tree, LOCK) == A.contract_digest(contract, tree, _bump(LOCK, A.canon(outside)))


@pytest.mark.parametrize("contract", CONTRACTS, ids=lambda c: c.id)
def test_a_contract_covers_only_its_own_inputs_and_a_job_contract_covers_nothing(contract: Any) -> None:
    for glob in contract.cover:
        assert glob in contract.paths, glob
        assert "/src/" in glob, glob
    if contract.jobs:
        assert contract.cover == (), "a job contract runs no pytest: omitting its source would drop it off the floor"


@pytest.mark.parametrize("contract", CONTRACTS, ids=lambda c: c.id)
def test_a_contract_hashes_every_own_package_module_its_inputs_import(contract: Any) -> None:
    """Its paths hold the closure of same-package imports, and it locks a real dependency.

    A module the adapter or its suite imports (directly or through another) changes what the real
    run proves; outside the paths, an edit to it would leave the digest equal and skip the run.
    """
    assert contract.locked, f"{contract.id}: no locked distribution, so a dependency bump never re-runs it"
    module = next(m.module for m in A.members().values() if m.name == contract.package)
    src = ROOT / "packages" / contract.package / "src"

    def matched(rel: str) -> bool:
        return any(A.fnmatch.fnmatchcase(rel, g) for g in contract.paths)

    def resolve(dotted: str) -> Path | None:
        base = src.joinpath(*dotted.split("."))
        return next((p for p in (base.with_suffix(".py"), base / "__init__.py") if p.is_file()), None)

    todo = [ROOT / p for p in _tree() if p.endswith(".py") and matched(p)]
    seen: set[Path] = set()
    while todo:
        path = todo.pop()
        if path in seen:
            continue
        seen.add(path)
        here = path.relative_to(src).parent.parts if path.is_relative_to(src) else ()
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                up = ".".join(here[: len(here) - node.level + 1]) if node.level else ""
                origin = ".".join(x for x in (up, node.module or "") if x)
                names = [origin] + [f"{origin}.{a.name}" for a in node.names]
            # the bare package (`from learn_kit import X`) re-exports everything; its own names
            # resolve below as `learn_kit.X` where X is a module
            hits = (resolve(n) for n in names if n.startswith(module + "."))
            todo.extend(h for h in hits if h is not None)
    missing = sorted(p.relative_to(ROOT).as_posix() for p in seen if not matched(p.relative_to(ROOT).as_posix()))
    assert not missing, f"{contract.id}: its inputs import these, outside its paths: {missing}"


def test_a_lock_bump_selects_the_members_whose_closure_holds_it() -> None:
    # A distribution exactly one member family pulls in: its bump selects that family alone.
    graph = A._lock_graph(LOCK)
    held = {m: A._closure(m, graph) for m in GRAPH}
    for dist in ("jsonschema", "scipy", "pydantic"):
        want = {m for m, c in held.items() if dist in c}
        if not want:
            continue
        d = _decide(["uv.lock"], roots={"uv.lock": (LOCK, _bump(LOCK, dist))})
        assert d.mode == "affected", dist
        assert d.packages == set().union(*(_rdeps(m) for m in want)), dist


def test_a_toolchain_bump_or_a_lock_header_change_selects_everything() -> None:
    assert _decide(["uv.lock"], roots={"uv.lock": (LOCK, _bump(LOCK, "pytest"))}).mode == "all"
    header = copy.deepcopy(LOCK)
    header["requires-python"] = ">=3.99"
    assert _decide(["uv.lock"], roots={"uv.lock": (LOCK, header)}).mode == "all"
    assert _decide(["uv.lock"], roots={"uv.lock": (LOCK, LOCK)}).packages == set()


PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))


@pytest.mark.parametrize("table", sorted(A.LINT_ONLY))
def test_a_root_pyproject_change_to_a_lint_or_types_table_selects_no_package(table: str) -> None:
    head = copy.deepcopy(PYPROJECT)
    head["tool"].setdefault(table.split(".", 1)[1], {})["x-probe"] = 1
    d = _decide(["pyproject.toml", "packages/host-kit/x.py"], roots={"pyproject.toml": (PYPROJECT, head)})
    assert d.mode == "affected"
    assert d.packages == {"host-kit"}


@pytest.mark.parametrize(
    "edit",
    [
        lambda doc: doc["tool"]["pytest"]["ini_options"].update(addopts=["-x"]),
        lambda doc: doc["tool"]["coverage"]["report"].update(fail_under=99),
        # content-data's suite reads the import-linter contracts and proves each one fires
        lambda doc: doc["tool"]["importlinter"]["contracts"].pop(),
        lambda doc: doc["tool"]["uv"]["sources"].pop("host-kit"),
        lambda doc: doc["dependency-groups"]["dev"].append("probe>=1"),
        lambda doc: doc.update(project={"name": "probe"}),
    ],
)
def test_any_other_root_pyproject_change_selects_everything(edit: Any) -> None:
    head = copy.deepcopy(PYPROJECT)
    edit(head)
    assert _decide(["pyproject.toml"], roots={"pyproject.toml": (PYPROJECT, head)}).mode == "all"


def test_a_root_file_the_selector_did_not_read_is_could_not_look() -> None:
    for path in ("uv.lock", "pyproject.toml"):
        with pytest.raises(A.CouldNotLook):
            _decide([path])


# --------------------------------------------------------------------------- the inputs
def test_the_declared_graph_is_the_locked_graph() -> None:
    lock = {A.canon(p["name"]): p for p in LOCK["package"] if "editable" in p["source"]}
    assert set(lock) == set(GRAPH)
    for name, m in GRAPH.items():
        deps = {A.canon(d["name"]) for d in lock[name].get("dependencies", [])}
        for extra in lock[name].get("optional-dependencies", {}).values():
            deps |= {A.canon(d["name"]) for d in extra}
        assert (deps & set(GRAPH)) - {name} == set(m.deps), name


def _first_party_imports(root: Path, modules: dict[str, str]) -> set[str]:
    found: set[str] = set()
    for py in root.rglob("*.py"):
        for node in ast.walk(ast.parse(py.read_text(encoding="utf-8"))):
            names = (
                [a.name for a in node.names]
                if isinstance(node, ast.Import)
                else [node.module]
                if isinstance(node, ast.ImportFrom) and node.module and not node.level
                else []
            )
            found |= {modules[n.split(".")[0]] for n in names if n.split(".")[0] in modules}
    return found


@pytest.mark.parametrize("name", sorted(GRAPH))
def test_no_package_imports_a_first_party_package_it_does_not_declare(name: str) -> None:
    # An undeclared import (source OR tests) is an edge the reverse closure cannot see: a change
    # to the imported package would not select this one.
    modules = {m.module: m.name for m in GRAPH.values()}
    down = {name}
    while True:
        more = {d for n in down for d in GRAPH[n].deps} - down
        if not more:
            break
        down |= more
    used = _first_party_imports(ROOT / "packages" / name, modules)
    assert used <= down, f"{name} imports {sorted(used - down)} without declaring it"


def test_every_member_has_a_lowest_leg_and_every_leg_a_member() -> None:
    assert {leg["package"] for leg in LEGS} == set(GRAPH)
    keys = {"package", "extras", "with", "test_deps", "tests", "ignore_warning"}
    for leg in LEGS:
        assert set(leg) <= keys, leg
        for path in leg.get("with", "").split():
            assert (ROOT / path / "pyproject.toml").is_file(), path


_MARK = re.compile(r"""pytest\.mark\.contract\(\s*["']([^"']+)["']""")


def test_every_contract_id_marks_a_test_and_every_mark_is_declared() -> None:
    marked: dict[str, set[str]] = {}
    for py in (ROOT / "packages").rglob("*.py"):
        for cid in _MARK.findall(py.read_text(encoding="utf-8")):
            marked.setdefault(cid, set()).add(py.relative_to(ROOT).as_posix())
    declared = {c.id: c for c in CONTRACTS}
    assert set(marked) - set(declared) == set(), "a marked id ci/contracts.toml does not declare"
    for cid, c in declared.items():
        if c.jobs:
            continue  # a contract of whole jobs (hosted runners) marks no test
        assert cid in marked, f"contract {cid} marks no test"
        for path in marked[cid]:
            assert any(A.fnmatch.fnmatchcase(path, g) for g in c.paths), f"{path} is outside {cid}'s inputs"


def _workflow() -> dict[str, Any]:
    doc: dict[str, Any] = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
    return doc


def test_the_workflow_floors_are_the_selector_floors() -> None:
    steps = _workflow()["jobs"]["pytest"]["steps"]
    floors = {s["name"]: s for s in steps if str(s.get("name", "")).startswith("coverage floor")}
    own = {m.group(1) for n in floors if (m := re.match(r"coverage floor \((.+)\)", n)) and m.group(1) != "workspace"}
    assert own == set(A.OWN_FLOOR)
    for pkg in own:
        assert pkg in floors[f"coverage floor ({pkg})"]["if"], pkg
    omit = floors["coverage floor (workspace)"]["run"]
    assert {p for p in A.OWN_FLOOR if f"packages/{p}/*" in omit} == set(A.OWN_FLOOR)


def test_the_conditional_jobs_are_the_selector_jobs() -> None:
    jobs = _workflow()["jobs"]
    gated = {j for j, b in jobs.items() if "needs.changes.outputs.jobs" in str(b.get("if", ""))}
    assert gated == {"test-lowest", *A.PER_PACKAGE_JOBS, *(j for c in CONTRACTS for j in c.jobs)}
    for j in gated:
        assert j in str(jobs[j]["if"]), j  # each gates on ITS OWN name
    assert set(jobs["test"]["needs"]) == set(jobs) - {"test"}


# --------------------------------------------------------------------------- the conftest
_MLFLOW = "packages/learn-kit/tests/learn_kit_tests/test_adapter_mlflow.py"


def _collect(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # our own interpreter, our own arguments
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *args, _MLFLOW],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
    )


def test_the_conftest_deselects_a_contract_not_listed_and_keeps_one_listed() -> None:
    pytest.importorskip("mlflow")
    every = _collect()
    assert every.returncode == 0, every.stdout + every.stderr
    assert "[server]" in every.stdout  # no option: everything, as a local run or the nightly
    off = _collect("--contracts=none")
    assert off.returncode == 0, off.stdout + off.stderr
    assert "[server]" not in off.stdout
    assert "[sqlite]" in off.stdout  # the fake-free local half stays
    assert re.search(r"\d+ deselected", off.stdout), off.stdout  # counted, never silent
    on = _collect("--contracts=mlflow-server")
    assert on.returncode == 0, on.stdout + on.stderr
    assert on.stdout.count("[server]") == every.stdout.count("[server]")


def test_the_conftest_refuses_an_id_it_does_not_know() -> None:
    bad = _collect("--contracts=mlflow-sever")
    assert bad.returncode == pytest.ExitCode.USAGE_ERROR, bad.stdout + bad.stderr
    assert "unknown id" in bad.stdout + bad.stderr
