"""The shrink-only baseline: held findings pass, stale lines fail, the file never grows."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from mcp_catalog import baseline
from mcp_catalog.errors import Blind, Finding
from mcp_catalog_tests._fixture import Repo

if TYPE_CHECKING:
    import pathlib

NOPE = "charter-unknown alpha mcp__ops__nope"


@pytest.fixture
def repo(tmp_path: pathlib.Path) -> Repo:
    return Repo(tmp_path)


def test_a_baselined_finding_exits_0(repo: Repo) -> None:
    repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__nope", baseline=[NOPE])
    rc, lines = repo.check()
    assert rc == 0
    assert lines[-1].startswith("catalog: 3 servers, 5 tools | 0 finding(s), 0 stale baseline line(s), 1 baselined")


def test_a_stale_line_exits_1_until_pruned(repo: Repo) -> None:
    repo.write(baseline=[NOPE])
    rc, lines = repo.check()
    assert rc == 1
    assert f"BASELINE STALE: '{NOPE}' is no longer found -- delete the line (--prune-baseline)" in lines
    rc, lines = repo.check(prune=True)
    assert rc == 0
    assert "pruned 1 stale baseline line(s)" in lines
    assert baseline.read_baseline(repo.baseline) == []
    assert repo.baseline.read_text(encoding="utf-8") == "# h\n"


def test_a_new_finding_is_printed_and_exits_1(repo: Repo) -> None:
    repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__nope")
    rc, lines = repo.check()
    assert rc == 1
    assert lines[0] == "CHARTER agents/alpha.md names mcp__ops__nope: tool 'nope' is not in catalog server 'ops'"


def test_write_baseline_refuses_to_grow_an_existing_baseline(repo: Repo) -> None:
    repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__nope", baseline=["dup-launcher zz"])
    rc, lines = repo.check(write=True)
    assert rc == 1
    assert lines[1:] == [f"  {NOPE}"]
    assert baseline.read_baseline(repo.baseline) == ["dup-launcher zz"]


def test_write_baseline_seeds_a_missing_baseline_with_the_default_header(repo: Repo) -> None:
    repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__nope")
    rc, lines = repo.check(write=True)
    assert rc == 0
    assert lines == ["wrote catalog/baseline.txt: 1 key(s)"]
    assert baseline.read_baseline(repo.baseline) == [NOPE]
    assert repo.baseline.read_text(encoding="utf-8").startswith(baseline.BASELINE_HEADER)


def test_write_baseline_keeps_the_files_own_comment_header(repo: Repo) -> None:
    repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__nope", baseline=[NOPE, "dup-launcher zz"])
    repo.baseline.write_text("# mine\n# also mine" + "\n".join(["", NOPE, "dup-launcher zz"]), encoding="utf-8")
    assert repo.check(write=True)[0] == 0
    assert repo.baseline.read_text(encoding="utf-8") == f"# mine\n# also mine\n{NOPE}\n"


def test_a_baseline_of_only_keys_gets_the_default_header(repo: Repo) -> None:
    repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__nope", baseline=[NOPE])
    repo.baseline.write_text(f"{NOPE}\n", encoding="utf-8")
    assert repo.check(write=True)[0] == 0
    assert repo.baseline.read_text(encoding="utf-8") == baseline.BASELINE_HEADER + f"{NOPE}\n"


def test_machine_state_cannot_be_baselined() -> None:
    found = [Finding("client-missing claude_code weather", "m"), Finding("dup-launcher x", "m")]
    new, stale, held = baseline.judge(found, ["client-missing claude_code weather", "dup-launcher x"])
    assert [f.key for f in new] == ["client-missing claude_code weather"]
    assert stale == ["client-missing claude_code weather"]
    assert held == 1


def test_an_unreadable_baseline_is_blind(tmp_path: pathlib.Path) -> None:
    (tmp_path / "b.txt").mkdir()
    with pytest.raises(Blind, match="cannot read"):
        baseline.read_baseline(tmp_path / "b.txt")
    assert baseline.read_baseline(None) == []


def _git(root: pathlib.Path, *a: str) -> None:
    ident = ["-c", "user.email=test@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(root), *ident, *a], check=True, capture_output=True)


def test_the_git_ratchet_fails_a_hand_added_line_and_passes_a_shrunk_one(repo: Repo) -> None:
    repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__nope", baseline=[NOPE])
    _git(repo.root, "init", "-q")
    _git(repo.root, "commit", "-q", "--allow-empty", "-m", "base-empty")
    _git(repo.root, "tag", "nobase")
    _git(repo.root, "add", "-A")
    _git(repo.root, "commit", "-q", "-m", "seed")
    assert repo.check(against="nobase")[0] == 0  # no baseline at the base: seeding is allowed
    nah = "charter-unknown alpha mcp__ops__nah"
    repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__nope, mcp__ops__nah", baseline=[NOPE, nah])
    rc, lines = repo.check(against="HEAD")
    assert rc == 1
    assert f"BASELINE GREW since HEAD: '{nah}' was added -- fix the finding, the baseline only shrinks" in lines
    assert repo.check()[0] == 0  # the same tree without --against passes
    repo.write(baseline=[])
    assert repo.check(against="HEAD")[0] == 0
    with pytest.raises(Blind, match="no such commit"):
        repo.check(against="no-such-ref")


def test_the_ratchet_is_blind_when_git_cannot_run(repo: Repo, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_a: object, **_k: object) -> None:
        raise FileNotFoundError(2, "no git")

    monkeypatch.setattr(subprocess, "run", broken)
    with pytest.raises(Blind, match="git failed"):
        baseline.baseline_growth(repo.root, "catalog/baseline.txt", "HEAD")
