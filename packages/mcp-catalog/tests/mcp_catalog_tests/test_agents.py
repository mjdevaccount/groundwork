"""Agent-inline servers: the charter as installed, its inverse, the orphan rule and the schema fence."""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from mcp_catalog import agents
from mcp_catalog.catalog import Index, Json, load_catalog
from mcp_catalog.errors import Blind
from mcp_catalog.layout import DEFAULT_AGENT_MARK
from mcp_catalog_tests._fixture import NOTES_REF, Repo, base_catalog

if TYPE_CHECKING:
    import pathlib

MARK = DEFAULT_AGENT_MARK


def agent_catalog() -> Json:
    """`weather` loaded inline (scope agent) by the `beta` charter, filtered at the source."""
    cat = base_catalog()
    srv = cat["servers"]["weather"]
    srv["scope"] = "agent"
    args = ["--tools={agent_tools}", "--ro={agent_read_only}"]
    srv["clients"] = {"claude_code": {"type": "stdio", "command": "srv", "args": args}}
    return cat


@pytest.fixture
def repo(tmp_path: pathlib.Path) -> Repo:
    r = Repo(tmp_path)
    r.write(cat=agent_catalog())
    return r


def _src(repo: Repo, name: str) -> str:
    return (repo.root / "agents" / f"{name}.md").read_text(encoding="utf-8")


def test_the_profile_charter_gets_the_server_inline_filtered_to_its_tools(repo: Repo) -> None:
    idx = Index(load_catalog(repo.layout().catalog))
    out = agents.render_charter(idx, _src(repo, "beta"), "beta.md", repo.vars(), MARK)
    want = [{"weather": {"type": "stdio", "command": "srv", "args": ["--tools=forecast", "--ro=false"]}}]
    assert agents.frontmatter(out, "b").get("mcpServers") == want
    assert out.startswith(_src(repo, "beta").split("---", 2)[0])
    assert MARK in out


def test_strip_rendered_is_the_inverse_of_render_charter(repo: Repo) -> None:
    src = _src(repo, "beta")
    out = agents.render_charter(Index(agent_catalog()), src, "beta.md", repo.vars(), MARK)
    assert agents.strip_rendered(out, MARK) == src
    assert agents.strip_rendered(src, MARK) == src
    assert agents.strip_rendered(out.replace("\n", "\r\n"), MARK) == src.replace("\n", "\r\n")


def test_a_mark_with_no_closing_fence_strips_nothing() -> None:
    text = f"---\nname: x\n{MARK}\nmcpServers:\n"
    assert agents.strip_rendered(text, MARK) == text


def test_a_crlf_charter_renders_crlf(repo: Repo) -> None:
    src = _src(repo, "beta").replace("\n", "\r\n")
    out = agents.render_charter(Index(agent_catalog()), src, "beta.md", repo.vars(), MARK)
    assert MARK + "\r\n" in out
    assert "\n" not in out.replace("\r\n", "")


def test_a_charter_no_profile_reaches_is_returned_as_is(repo: Repo) -> None:
    src = _src(repo, "alpha")
    assert agents.render_charter(Index(agent_catalog()), src, "alpha.md", repo.vars(), MARK) == src


def test_agent_read_only_is_true_only_when_every_tool_is_read_only(repo: Repo) -> None:
    cat = agent_catalog()
    cat["servers"]["weather"]["tools"]["forecast"]["read_only"] = True
    out = agents.render_charter(Index(cat), _src(repo, "beta"), "beta.md", repo.vars(), MARK)
    assert "--ro=true" in out


def test_a_hand_written_mcp_servers_block_is_blind(repo: Repo) -> None:
    src = _src(repo, "beta").replace("name: beta\n", "name: beta\nmcpServers: []\n")
    with pytest.raises(Blind, match="hand-written mcpServers"):
        agents.render_charter(Index(agent_catalog()), src, "beta.md", repo.vars(), MARK)


def test_a_render_that_does_not_read_back_is_blind(repo: Repo) -> None:
    # a line separator inside an argument splits the frontmatter line: the value folds to a space
    cat = agent_catalog()
    cat["servers"]["weather"]["clients"]["claude_code"]["args"].append("a" + chr(0x2028) + "b")
    with pytest.raises(Blind, match="does not read back"):
        agents.render_charter(Index(cat), _src(repo, "beta"), "beta.md", repo.vars(), MARK)


def test_an_http_agent_server_renders_its_url(repo: Repo) -> None:
    cat = agent_catalog()
    cat["servers"]["weather"]["clients"] = {"claude_code": {"type": "http", "url": "https://w.example.com/{home}"}}
    launch = agents.agent_launch(Index(cat), "weather", ["forecast"], repo.vars())
    assert launch == {"type": "http", "url": f"https://w.example.com/{repo.home.as_posix()}"}


def test_an_agent_server_no_charter_reaches_is_an_orphan(repo: Repo) -> None:
    cat = agent_catalog()
    del cat["servers"]["weather"]["tools"]["forecast"]["profiles"]
    repo.write(cat=cat, beta=NOTES_REF)
    assert repo.keys() == ["agent-orphan weather"]


def test_parked_and_retired_tools_never_load_inline() -> None:
    cat = agent_catalog()
    cat["servers"]["weather"]["tools"]["forecast"]["tier"] = "parked"
    assert agents.agent_servers(Index(cat), "beta") == []


@pytest.mark.parametrize("bad", ["claude_desktop", "env"])
def test_the_schema_keeps_desktop_launches_and_env_out_of_a_charter(repo: Repo, bad: str) -> None:
    cat = agent_catalog()
    if bad == "env":
        cat["servers"]["weather"]["clients"]["claude_code"]["env"] = ["SECRET"]
    else:
        cat["servers"]["weather"]["clients"][bad] = {"type": "stdio", "command": "x"}
    repo.write(cat=cat)
    assert any(k.key.startswith("schema") for k in repo.found())


def test_tool_list_ignores_non_mcp_names() -> None:
    assert agents.tool_list("Read, mcp__a__b ,Bash", "w") == ["mcp__a__b"]
    assert agents.tool_list(["Read", "mcp__a__b"], "w") == ["mcp__a__b"]
    assert agents.tool_list(None, "w") == []


def test_no_manifest_in_the_layout_reads_no_charters(repo: Repo) -> None:
    layout = repo.layout()
    assert agents.read_charters(type(layout)(layout.root, layout.catalog)) == {}
