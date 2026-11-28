"""No package names another workspace package by bare name in its published metadata.

The workspace packages are not on PyPI, and nobody holds their names there. uv resolves a bare
`primitives-kit>=0.1.0` from the workspace source, but pip, or uv with `--no-sources`, reads only
the wheel's metadata and asks the index. Whoever registers the name then gets code into that
install (dependency confusion). So an internal requirement in `[project]` (and in
`[build-system] requires`) must be a PEP 508 direct reference to a release tag of that package in
this repository, at a version no newer than the member on disk:
`<name> @ git+https://github.com/<owner>/groundwork@<name>-vX.Y.Z#subdirectory=packages/<name>`.
Inside the workspace the root `[tool.uv.sources]` still wins, so the lock and the locked tests
keep using the member on disk. That the tag EXISTS is the CI build job's check: it resolves each
built wheel, every extra, from its metadata alone.

PARITY. The two resolvers then fetch DIFFERENT commits of a sibling: pip honours that direct reference
(the sibling's own tag), but uv, building a member from git, resolves its siblings from this
workspace at the MEMBER's commit (uv requires `{ workspace = true }` for a member and refuses a git
source for one; `test_every_release_installs_the_same_sibling_code_under_pip_and_uv` cites it). Both
installs hold the same code only when, at every release tag `<member>-vX.Y.Z`, each sibling the
member names at `<sibling>-vA.B.C` has the same `src/` and `pyproject.toml` at both tags. release.yml
runs this whole gate on the tag push, so a release that would split pip from uv fails before it
builds. The remedy is to release the sibling first and name its new tag. A uv consumer that names
two packages from here pins both at ONE tag (README, "Consuming several packages").

Requirement lists computed at build time (`dynamic`) are refused: this test could not read them.
A package naming itself (`all = ["pkg[a,b]"]`) is not an index lookup and is skipped. The
dependency groups in the root `pyproject.toml` are not published, so they may stay bare.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import tomllib
from pathlib import Path
from typing import Any

import pytest
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]
REPO_URL = "git+https://github.com/mjdevaccount/groundwork"


def _toml(path: Path) -> dict[str, Any]:
    return tomllib.loads(path.read_text(encoding="utf-8"))


def members(root: Path = ROOT) -> dict[str, Path]:
    """Workspace package name -> its directory, from the root's `[tool.uv.workspace] members`."""
    found: dict[str, Path] = {}
    for pattern in _toml(root / "pyproject.toml")["tool"]["uv"]["workspace"]["members"]:
        for path in sorted(root.glob(pattern)):
            if (path / "pyproject.toml").is_file():
                found[canonicalize_name(_toml(path / "pyproject.toml")["project"]["name"])] = path
    return found


def requirements(meta: dict[str, Any]) -> list[tuple[str, Requirement]]:
    """(where, requirement) for every requirement one member's pyproject publishes or builds with."""
    project = meta["project"]
    reqs = [("dependencies", Requirement(r)) for r in project.get("dependencies", [])]
    extras: dict[str, list[str]] = project.get("optional-dependencies", {})
    reqs += [(f"[{extra}]", Requirement(r)) for extra, rs in extras.items() for r in rs]
    return reqs + [("build-system", Requirement(r)) for r in meta.get("build-system", {}).get("requires", [])]


def findings(meta: dict[str, Any], internal: dict[str, Path], root: Path = ROOT) -> list[str]:
    """Every internal requirement in one member's pyproject that is not a direct reference to a
    release tag of that package, in its own directory, no newer than the member on disk."""
    me = meta["project"]["name"]
    dynamic = meta["project"].get("dynamic", [])
    out = [f"{me}: `{field}` is dynamic -- a requirement computed at build time is unread here"
           for field in ("dependencies", "optional-dependencies") if field in dynamic]  # fmt: skip
    for where, req in requirements(meta):
        name = canonicalize_name(req.name)
        if name not in internal or name == canonicalize_name(me):
            continue
        subdir = internal[name].relative_to(root).as_posix()
        want = re.compile(rf"{re.escape(REPO_URL)}@{re.escape(name)}-v(\d+\.\d+\.\d+)#subdirectory={re.escape(subdir)}")
        hit = want.fullmatch(req.url) if req.url is not None else None
        if req.url is None:
            out.append(f"{me} {where}: {req.name!r} is a bare name -- an index would resolve it")
        elif hit is None:
            out.append(f"{me} {where}: {req.name!r} -> {req.url} is not {REPO_URL}@{name}-vX.Y.Z#subdirectory={subdir}")
        elif Version(hit.group(1)) > (disk := Version(_toml(internal[name] / "pyproject.toml")["project"]["version"])):
            out.append(f"{me} {where}: {req.name!r} -> v{hit.group(1)} is newer than {name} on disk ({disk})")
    return out


def test_no_workspace_package_names_another_by_bare_name() -> None:
    internal = members()
    assert {"primitives-kit", "platform-kit"} <= set(internal)  # the walk found the workspace
    problems: list[str] = []
    for path in internal.values():
        meta = _toml(path / "pyproject.toml")
        problems += findings(meta, internal)
        hatch = meta.get("tool", {}).get("hatch", {}).get("metadata", {})
        if any(req.url for _, req in requirements(meta)) and not hatch.get("allow-direct-references"):
            problems.append(f"{meta['project']['name']}: a direct reference needs allow-direct-references")
    assert problems == []


def _meta(**project: Any) -> dict[str, Any]:
    return {"project": {"name": "x", **project}}


def test_the_check_fires_on_each_shape_it_exists_to_find() -> None:
    internal = members()
    good = f"primitives-kit @ {REPO_URL}@primitives-kit-v0.1.0#subdirectory=packages/primitives-kit"
    assert findings(_meta(dependencies=[good, "pydantic>=2.9"]), internal) == []
    marked = {"sql": ["primitives-kit>=0.1.0 ; python_version>'3'"]}  # a marker hides nothing
    bare = findings(_meta(**{"optional-dependencies": marked}), internal)
    assert len(bare) == 1 and "bare name" in bare[0]
    for wrong in (
        good.replace("primitives-kit-v0.1.0", "platform-kit-v0.1.0"),  # another package's tag
        good.replace("packages/primitives-kit", "packages/platform-kit"),  # another package's directory
        good.replace("mjdevaccount", "someone-else"),  # another owner
        "primitives-kit @ file:///tmp/primitives-kit",  # not a release
    ):
        assert len(findings(_meta(dependencies=[wrong]), internal)) == 1, wrong
    newer = findings(_meta(dependencies=[good.replace("v0.1.0", "v99.0.0")]), internal)
    assert len(newer) == 1 and "newer than" in newer[0]
    assert len(findings(_meta(dependencies=["Primitives_Kit"]), internal)) == 1  # name normalisation
    built_with = {"project": {"name": "x"}, "build-system": {"requires": ["hatchling", "primitives-kit"]}}
    assert len(findings(built_with, internal)) == 1
    assert len(findings(_meta(dynamic=["dependencies"]), internal)) == 1
    assert findings({"project": {"name": "platform-kit", "optional-dependencies": {"all": ["platform-kit[sql]"]}}},
                    internal) == []  # fmt: skip


# -- parity: pip and uv install the same sibling code at every release ------------------------------

#: Set in CI's `test` job (fetch-depth: 0): a checkout without the tags FAILS the parity test, never skips it.
HISTORY_REQUIRED = "GROUNDWORK_TAG_HISTORY_REQUIRED"
#: What a consumer installs of a package: its code and its metadata (README and CHANGELOG are not installed).
INSTALLED = ("src", "pyproject.toml")


def _git(*args: str, root: Path = ROOT) -> str | None:
    git = shutil.which("git")
    assert git, "git is not on PATH"
    done = subprocess.run([git, *args], capture_output=True, encoding="utf-8", check=False, cwd=root)
    return done.stdout.strip() if done.returncode == 0 else None


def _installed_ids(ref: str, subdir: str, root: Path = ROOT) -> dict[str, str | None]:
    return {part: _git("rev-parse", f"{ref}:{subdir}/{part}", root=root) for part in INSTALLED}


def parity_findings(root: Path = ROOT) -> list[str]:
    """Every release tag whose member names a sibling tag holding different installed code than the
    sibling at the release commit (what uv would install)."""
    internal = members(root)
    tags = (_git("tag", "--list", "*-v*", root=root) or "").split()
    out: list[str] = []
    for tag in sorted(tags):
        member, _, _version = tag.rpartition("-v")
        if canonicalize_name(member) not in internal:
            continue
        subdir = internal[canonicalize_name(member)].relative_to(root).as_posix()
        text = _git("show", f"{tag}:{subdir}/pyproject.toml", root=root)
        if text is None:
            continue  # the package lived elsewhere at that tag: nothing to compare
        for where, req in requirements(tomllib.loads(text)):
            name = canonicalize_name(req.name)
            if name not in internal or name == canonicalize_name(member) or req.url is None:
                continue
            sib = internal[name].relative_to(root).as_posix()
            shape = rf"{re.escape(REPO_URL)}@({re.escape(name)}-v[0-9.]+)#subdirectory={re.escape(sib)}"
            hit = re.fullmatch(shape, req.url)
            if hit is None:
                continue  # the URL shape is test_no_workspace_package_names_another_by_bare_name's
            named, at_release = _installed_ids(hit.group(1), sib, root), _installed_ids(tag, sib, root)
            if None in named.values():
                out.append(f"{tag} {where}: {req.name} -> {hit.group(1)}: that tag holds no {sib} {list(INSTALLED)}")
            elif named != at_release:
                diff = sorted(k for k in INSTALLED if named[k] != at_release[k])
                out.append(
                    f"{tag} {where}: {req.name} -> {hit.group(1)}, but {sib} {diff} differ at {tag}: "
                    "pip installs the named tag, uv the release commit"
                )
    return out


def _history_or_skip(root: Path = ROOT) -> None:
    required = os.environ.get(HISTORY_REQUIRED) == "1"
    if _git("rev-parse", "--git-dir", root=root) is None:
        if required:
            pytest.fail(f"{HISTORY_REQUIRED}=1 but this is not a git checkout")
        pytest.skip("not a git checkout: the release tags are not reachable")
    shallow = _git("rev-parse", "--is-shallow-repository", root=root) == "true"
    if shallow or not _git("tag", "--list", "*-v*", root=root):
        if required:
            pytest.fail(f"{HISTORY_REQUIRED}=1 but the clone is shallow or has no release tags (fetch-depth: 0)")
        pytest.skip("shallow clone or no release tags: nothing to compare")


def test_every_release_installs_the_same_sibling_code_under_pip_and_uv() -> None:
    # uv 0.13: "`pack-contracts` is included as a workspace member, but references a Git in
    # `tool.uv.sources`. Workspace members must be declared as workspace sources" -- so the split
    # cannot be closed in the resolver, only kept empty.
    _history_or_skip()
    assert parity_findings() == []


def test_parity_fires_on_a_release_whose_sibling_moved(tmp_path: Path) -> None:
    def git(*args: str) -> None:
        assert _git(*args, root=tmp_path) is not None, args

    def write(rel: str, text: str) -> None:
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(text.encode())

    git("init", "-q")
    git("config", "user.email", "t@example.invalid")
    git("config", "user.name", "t")
    write("pyproject.toml", '[tool.uv.workspace]\nmembers = ["packages/*"]\n')
    write("packages/low/pyproject.toml", '[project]\nname = "low"\nversion = "0.1.0"\n')
    write("packages/low/src/low/__init__.py", "A = 1\n")
    ref = f"low @ {REPO_URL}@low-v0.1.0#subdirectory=packages/low"
    write("packages/high/pyproject.toml", f'[project]\nname = "high"\nversion = "0.1.0"\ndependencies = ["{ref}"]\n')
    write("packages/high/src/high/__init__.py", "")
    git("add", "-A")
    git("commit", "-qm", "one")
    git("tag", "low-v0.1.0")
    git("tag", "high-v0.1.0")  # same commit: parity
    assert parity_findings(tmp_path) == []
    write("packages/low/README.md", "docs only\n")
    git("add", "-A")
    git("commit", "-qm", "docs")
    git("tag", "high-v0.1.1")  # low moved in docs only: still parity
    assert parity_findings(tmp_path) == []
    write("packages/low/src/low/__init__.py", "A = 2\n")
    git("add", "-A")
    git("commit", "-qm", "unreleased low change")
    git("tag", "high-v0.1.2")  # low's code moved, high still names low-v0.1.0: split
    got = parity_findings(tmp_path)
    assert len(got) == 1 and "['src']" in got[0], got
    assert got[0].startswith("high-v0.1.2 dependencies: low -> low-v0.1.0"), got
