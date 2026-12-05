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
member names at `<sibling>-vA.B.C` (and, transitively, every sibling THAT tag names) has the same
`src/` and `pyproject.toml` at both tags. HEAD counts as the pending release of every member whose
version on disk has no tag yet, so a split turns the PR red BEFORE the tag consumers pin is pushed;
release.yml publishes a tag only over a commit whose ci passed. The remedy is to release the sibling first (in the
same PR is fine: its pending version counts) and name its new tag. A tag already pushed that splits
goes in `KNOWN_SPLIT`, recovery only. A uv consumer that names two packages from here pins both at
ONE tag (README, "Consuming several packages").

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
#: What decides how an installed package behaves: its code, and its pyproject (dependencies, entry
#: points). The README is installed too, as the wheel METADATA's description, but changes no behaviour,
#: so a docs-only move of a sibling is not a split.
INSTALLED = ("src", "pyproject.toml")
#: Release tags ALREADY PUSHED that split pip from uv, exempted so the repository is not red forever
#: (a pushed tag is never moved or deleted). Recovery only: release the sibling, then a new tag of the
#: member naming it. An entry the gate would no longer flag is refused, so the list only shrinks.
KNOWN_SPLIT: frozenset[str] = frozenset()


def _git(*args: str, root: Path = ROOT) -> str | None:
    git = shutil.which("git")
    assert git, "git is not on PATH"
    done = subprocess.run([git, *args], capture_output=True, encoding="utf-8", check=False, cwd=root)
    return done.stdout.strip() if done.returncode == 0 else None


def _installed_ids(ref: str, subdir: str, root: Path = ROOT) -> dict[str, str | None]:
    return {part: _git("rev-parse", f"{ref}:{subdir}/{part}", root=root) for part in INSTALLED}


def _releases(internal: dict[str, Path], root: Path) -> list[tuple[str, str, str]]:
    """(label, ref, member) for every release tag, plus HEAD as a PENDING release of each member whose
    version on disk has no tag yet: what that tag will hold once pushed on this commit. Checking it
    here turns a split red on the PR, before the tag consumers pin is live."""
    tags = set((_git("tag", "--list", "*-v*", root=root) or "").split())
    out: list[tuple[str, str, str]] = []
    for tag in sorted(tags):
        member, _, _version = tag.rpartition("-v")
        if canonicalize_name(member) in internal:
            out.append((tag, tag, canonicalize_name(member)))
    for name, path in sorted(internal.items()):
        pending = f"{name}-v{_toml(path / 'pyproject.toml')['project']['version']}"
        if pending not in tags:
            out.append((f"{pending} (pending, HEAD)", "HEAD", name))
    return out


def _named_siblings(text: str, me: str, internal: dict[str, Path], root: Path) -> list[tuple[str, str, str]]:
    """(where, sibling, tag) for every sibling a pyproject names by a release-tag direct reference."""
    out: list[tuple[str, str, str]] = []
    for where, req in requirements(tomllib.loads(text)):
        name = canonicalize_name(req.name)
        if name not in internal or name == me or req.url is None:
            continue
        sib = internal[name].relative_to(root).as_posix()
        shape = rf"{re.escape(REPO_URL)}@({re.escape(name)}-v[0-9.]+)#subdirectory={re.escape(sib)}"
        if hit := re.fullmatch(shape, req.url):
            out.append((where, name, hit.group(1)))  # another URL shape is the bare-name test's finding
    return out


def _resolve(tag: str, sibling: str, ref: str, internal: dict[str, Path], root: Path) -> str | None:
    """The ref pip would fetch for `tag`: the tag itself; for a pending release (`ref` = HEAD), a tag
    not pushed yet that is the sibling's version on disk, released first from this same commit."""
    if _git("rev-parse", "--verify", "-q", f"refs/tags/{tag}", root=root) is not None:
        return tag
    disk = _toml(internal[sibling] / "pyproject.toml")["project"]["version"]
    return "HEAD" if ref == "HEAD" and tag == f"{sibling}-v{disk}" else None


def _release_findings(label: str, ref: str, member: str, internal: dict[str, Path], root: Path) -> list[str]:
    """Walk the named-tag chain from one release, transitively: pip follows each sibling's OWN pyproject
    at the tag it fetched, uv installs every sibling at the release commit. Each named sibling's
    installed code at its tag must equal it at `ref`, and the chain may name one tag per sibling."""
    text = _git("show", f"{ref}:{internal[member].relative_to(root).as_posix()}/pyproject.toml", root=root)
    if text is None:
        return []  # the package lived elsewhere at that tag: nothing to compare
    out: list[str] = []
    named: dict[str, str] = {}
    queue = [(text, member, "")]
    while queue:
        text, me, via = queue.pop(0)
        for where, sibling, tag in _named_siblings(text, me, internal, root):
            if sibling == member:
                continue  # a sibling naming the member back: pip resolves the member from `ref` already
            at = f"{label} {via}{where}: {sibling} -> {tag}"
            if sibling in named:
                if named[sibling] != tag:
                    out.append(f"{at}, but the chain also names {named[sibling]}: pip sees two URLs")
                continue
            named[sibling] = tag
            sub = internal[sibling].relative_to(root).as_posix()
            fetched = _resolve(tag, sibling, ref, internal, root)
            if fetched is None:
                out.append(f"{at}: no such tag, and not {sibling}'s pending version at HEAD")
                continue
            at_tag, at_ref = _installed_ids(fetched, sub, root), _installed_ids(ref, sub, root)
            if None in at_tag.values():
                out.append(f"{at}: that tag holds no {sub} {list(INSTALLED)}")
                continue
            if at_tag != at_ref:
                diff = sorted(k for k in INSTALLED if at_tag[k] != at_ref[k])
                out.append(f"{at}, but {sub} {diff} differ at {ref}: pip installs the named tag, uv {ref}")
            if (sib_text := _git("show", f"{fetched}:{sub}/pyproject.toml", root=root)) is not None:
                queue.append((sib_text, sibling, f"{via}{sibling}@{tag} "))
    return out


def parity_findings(root: Path = ROOT, known_split: frozenset[str] = KNOWN_SPLIT) -> list[str]:
    """Every release (pushed tag, or HEAD as a pending one) whose named sibling chain holds different
    installed code than the siblings at the release commit (what uv installs)."""
    internal = members(root)
    out: list[str] = []
    for label, ref, member in _releases(internal, root):
        if label not in known_split:
            out += _release_findings(label, ref, member, internal, root)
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


def test_every_known_split_is_a_pushed_tag_that_still_splits() -> None:
    _history_or_skip()
    for tag in sorted(KNOWN_SPLIT):
        assert _git("rev-parse", "--verify", "-q", f"refs/tags/{tag}") is not None, f"{tag}: not a pushed tag"
        assert parity_findings(known_split=KNOWN_SPLIT - {tag}), f"{tag}: no longer splits; drop it"


class _Repo:
    """A throwaway git repository shaped like this workspace, isolated from the global git config."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.invalid")
        self.git("config", "user.name", "t")
        self.write("pyproject.toml", '[tool.uv.workspace]\nmembers = ["packages/*"]\n')

    def git(self, *args: str) -> None:
        isolated = ("-c", "commit.gpgsign=false", "-c", "tag.gpgSign=false",
                    "-c", f"core.hooksPath={(self.root / '.no-hooks').as_posix()}")  # fmt: skip
        assert _git(*isolated, *args, root=self.root) is not None, args

    def write(self, rel: str, text: str) -> None:
        (self.root / rel).parent.mkdir(parents=True, exist_ok=True)
        (self.root / rel).write_bytes(text.encode())

    def package(self, name: str, version: str, *names: str, code: str = "") -> None:
        pairs = (x.split("=") for x in names)
        deps = ", ".join(f'"{n} @ {REPO_URL}@{n}-v{v}#subdirectory=packages/{n}"' for n, v in pairs)
        self.write(f"packages/{name}/pyproject.toml",
                   f'[project]\nname = "{name}"\nversion = "{version}"\ndependencies = [{deps}]\n')  # fmt: skip
        self.write(f"packages/{name}/src/{name}/__init__.py", code)

    def commit(self, *tags: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", "c")
        for tag in tags:
            self.git("tag", tag)


def test_parity_fires_on_a_release_whose_sibling_moved(tmp_path: Path) -> None:
    repo = _Repo(tmp_path)
    repo.package("low", "0.1.0", code="A = 1\n")
    repo.package("high", "0.1.0", "low=0.1.0")
    repo.commit("low-v0.1.0", "high-v0.1.0")  # same commit: parity
    assert parity_findings(tmp_path) == []
    repo.write("packages/low/README.md", "docs only\n")
    repo.package("high", "0.1.1", "low=0.1.0")
    repo.commit("high-v0.1.1")  # low moved in docs only: still parity
    assert parity_findings(tmp_path) == []
    repo.package("low", "0.1.0", code="A = 2\n")
    repo.package("high", "0.1.2", "low=0.1.0")
    repo.commit("high-v0.1.2")  # low's code moved, high still names low-v0.1.0: split
    got = parity_findings(tmp_path)
    assert len(got) == 1 and "['src']" in got[0], got
    assert got[0].startswith("high-v0.1.2 dependencies: low -> low-v0.1.0"), got
    assert parity_findings(tmp_path, known_split=frozenset({"high-v0.1.2"})) == []  # the recovery exemption


def test_parity_checks_head_as_a_pending_release_before_its_tag_is_pushed(tmp_path: Path) -> None:
    repo = _Repo(tmp_path)
    repo.package("low", "0.1.0", code="A = 1\n")
    repo.package("high", "0.1.0", "low=0.1.0")
    repo.commit("low-v0.1.0", "high-v0.1.0")
    repo.package("low", "0.1.0", code="A = 2\n")  # low's code moves, unreleased
    repo.package("high", "0.2.0", "low=0.1.0")  # high bumps, no tag yet: the PR, before any push
    repo.commit()
    got = parity_findings(tmp_path)
    assert len(got) == 1 and got[0].startswith("high-v0.2.0 (pending, HEAD) dependencies: low -> low-v0.1.0"), got
    repo.package("low", "0.2.0", code="A = 2\n")  # the remedy, in the same PR: release low first
    repo.package("high", "0.2.0", "low=0.2.0")
    repo.commit()
    assert parity_findings(tmp_path) == []  # low-v0.2.0 is low's pending version at HEAD
    repo.package("high", "0.2.0", "low=0.3.0")  # a tag that is neither pushed nor pending
    repo.commit()
    assert any("no such tag" in f for f in parity_findings(tmp_path))


def test_parity_walks_the_named_tag_chain_transitively(tmp_path: Path) -> None:
    repo = _Repo(tmp_path)
    repo.package("base", "0.1.0", code="A = 1\n")
    repo.package("mid", "0.1.0", "base=0.1.0")
    repo.package("top", "0.1.0", "mid=0.1.0")
    repo.commit("base-v0.1.0", "mid-v0.1.0", "top-v0.1.0")
    assert parity_findings(tmp_path) == []
    repo.package("base", "0.1.0", code="A = 2\n")  # base moves; mid's code does not
    repo.package("top", "0.1.1", "mid=0.1.0")  # top names only mid, which names base-v0.1.0
    repo.commit("top-v0.1.1")
    got = parity_findings(tmp_path)
    assert len(got) == 1 and got[0].startswith("top-v0.1.1 mid@mid-v0.1.0 dependencies: base -> base-v0.1.0"), got
