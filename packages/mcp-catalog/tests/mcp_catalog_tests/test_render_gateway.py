"""Renders (client, desktop, strays, gateway rules) and the gateway check that reads them back."""

from __future__ import annotations

import subprocess
from typing import TYPE_CHECKING

import pytest

from mcp_catalog import gateway, render
from mcp_catalog.catalog import Index, Json
from mcp_catalog.errors import Blind, Refused
from mcp_catalog.layout import Vars
from mcp_catalog_tests._fixture import base_catalog

if TYPE_CHECKING:
    import pathlib

ROOT = "/work/tools"


def _vars() -> Vars:
    return Vars({"repo_root": ROOT, "home": "/home/u"})


def desktop_catalog() -> Json:
    """`ops` also launches in Claude Desktop; `search` is desktop-only; `files` is agent-scoped."""
    cat = base_catalog()
    cat["servers"]["ops"]["clients"]["claude_desktop"] = {
        "type": "stdio",
        "command": "dotnet",
        "args": ["{repo_root}/slot.dll"],
        "env": ["KEY_A"],
        "env_optional": ["KEY_B"],
    }
    cat["servers"]["search"] = {
        "description": "d",
        "owner_repo": "upstream",
        "owned": False,
        "scope": "user",
        "clients": {"claude_desktop": {"type": "stdio", "command": "npx", "args": ["s"], "env": ["S_KEY"]}},
        "tools": {},
    }
    cat["servers"]["files"] = {
        "description": "d",
        "owner_repo": "upstream",
        "owned": False,
        "scope": "agent",
        "clients": {"claude_code": {"type": "stdio", "command": "g"}},
        "tools": {"t": {"tier": "scoped", "profiles": ["beta"]}},
    }
    return cat


OLD: Json = {
    "globalShortcut": "x",
    "mcpServers": {
        "ops": {"command": "old", "args": [], "env": {"KEY_A": "olda"}},
        "search": {"command": "npx", "args": ["s"], "env": {"S_KEY": "sv"}},
        "localfs": {"command": "npx", "args": ["fs"]},
    },
}


class TestRenderClient:
    def test_required_and_held_optional_env(self) -> None:
        got = render.render_client(Index(base_catalog()), "claude_code", _vars(), "ops", {"KEY_A", "KEY_B"})
        assert got["ops"] == {
            "type": "stdio",
            "command": "dotnet",
            "args": [f"{ROOT}/gw.dll"],
            "env": ["KEY_A", "KEY_B"],
        }

    def test_an_unheld_optional_is_left_out(self) -> None:
        got = render.render_client(Index(base_catalog()), "claude_code", _vars(), "ops", {"KEY_A"})
        assert got["ops"]["env"] == ["KEY_A"]

    @pytest.mark.parametrize(("have", "named"), [({"KEY_B"}, "KEY_A"), ({"KEY_A", "ROGUE"}, "ROGUE")])
    def test_a_missing_required_or_undeclared_env_refuses(self, have: set[str], named: str) -> None:
        with pytest.raises(Refused, match=named):
            render.render_client(Index(base_catalog()), "claude_code", _vars(), "ops", have)

    def test_every_server_without_have_keeps_env_names(self) -> None:
        got = render.render_client(Index(base_catalog()), "claude_code", _vars())
        assert sorted(got) == ["ops", "weather"]
        assert got["weather"] == {
            "type": "http",
            "url": "https://weather.example.com/mcp",
            "headers": ["H1"],
            "env": [],
            "env_optional": [],
        }

    def test_a_server_with_no_such_launch_refuses(self) -> None:
        with pytest.raises(Refused, match="no catalog server 'notes'"):
            render.render_client(Index(base_catalog()), "claude_code", _vars(), "notes")


class TestRenderDesktop:
    def test_user_desktop_servers_only_supplied_env_used_other_carried_other_keys_kept(self) -> None:
        new, removed = render.render_desktop(
            Index(desktop_catalog()), OLD, {"ops": {"KEY_A": "a1", "KEY_B": "b1"}}, _vars()
        )
        assert new == {
            "globalShortcut": "x",
            "mcpServers": {
                "ops": {"command": "dotnet", "args": [f"{ROOT}/slot.dll"], "env": {"KEY_A": "a1", "KEY_B": "b1"}},
                "search": {"command": "npx", "args": ["s"], "env": {"S_KEY": "sv"}},
            },
        }
        assert removed == ["localfs"]

    def test_a_server_with_no_env_gets_no_env_key(self) -> None:
        cat = desktop_catalog()
        cat["servers"]["search"]["clients"]["claude_desktop"]["env"] = []
        new, _ = render.render_desktop(Index(cat), {}, {"ops": {"KEY_A": "a"}}, _vars())
        assert new["mcpServers"]["search"] == {"command": "npx", "args": ["s"]}

    @pytest.mark.parametrize(
        ("old", "values"),
        [
            ({"mcpServers": {}}, {"ops": {"KEY_A": "a"}}),
            (OLD, {"ops": {"KEY_A": "a", "ROGUE": "r"}}),
            (
                {"mcpServers": {**OLD["mcpServers"], "search": {"env": {"S_KEY": "s", "X": "y"}}}},
                {"ops": {"KEY_A": "a"}},
            ),
            (OLD, {"ops": {"KEY_A": "a"}, "files": {}}),
        ],
        ids=["required-unheld", "undeclared-supplied", "undeclared-carried", "server-desktop-does-not-get"],
    )
    def test_refuses_and_names_no_value(self, old: Json, values: dict[str, dict[str, str]]) -> None:
        with pytest.raises(Refused) as err:
            render.render_desktop(Index(desktop_catalog()), old, values, _vars())
        assert "a1" not in str(err.value)
        assert "sv" not in str(err.value)

    def test_a_non_stdio_desktop_launch_refuses(self) -> None:
        cat = desktop_catalog()
        cat["servers"]["search"]["clients"]["claude_desktop"] = {"type": "http", "url": "https://s.example.com"}
        with pytest.raises(Refused, match="stdio servers only"):
            render.render_desktop(Index(cat), OLD, {"ops": {"KEY_A": "a"}}, _vars())


def test_strays_are_user_wide_servers_the_catalog_scopes_elsewhere() -> None:
    cfg: Json = {"mcpServers": {"files": {}, "ops": {}, "mystery": {}}}
    assert render.strays(Index(desktop_catalog()), cfg) == ["files"]
    assert render.strays(Index(desktop_catalog()), {}) == []


def gateway_server(tools: Json | None = None, route: str = "p") -> Json:
    """A gateway-scoped server fronting two upstream targets, `c` and `r`."""
    default = {"c_a": {"tier": "core"}, "c_b": {"tier": "core"}, "r_s": {"tier": "core"}, "c_old": {"tier": "retired"}}
    return {
        "description": "d",
        "owner_repo": "x",
        "owned": False,
        "scope": "gateway",
        "gateway": {"repo": "infra", "config": "gw.yaml", "route": route},
        "tools": default if tools is None else tools,
    }


CFG = (
    "binds:\n- port: 3000\n  listeners:\n  - routes:\n    - name: p\n      policies:\n"
    "        mcpAuthorization:\n          rules:\n          - >-\n"
    '            mcp.tool.target == "c" && mcp.tool.name in [\n'
    '            "a", "b"]\n'
    '          - \'mcp.tool.target == "r" && mcp.tool.name in ["s"]\'\n'
)


def _gw(text: str | None, tools: Json | None = None, route: str = "p") -> list[str]:
    servers = {"gw": gateway_server(tools, route), "other": {"scope": "user"}}
    return [f.key for f in gateway.gateway_findings(servers, lambda _repo, _path: text)]


class TestGatewayCheck:
    def test_config_equal_to_the_catalog_is_clean_retired_names_ignored(self) -> None:
        assert _gw(CFG) == []

    def test_a_served_tool_the_catalog_lacks_is_extra(self) -> None:
        assert _gw(CFG, tools={"c_a": {"tier": "core"}, "r_s": {"tier": "core"}}) == ["gateway-extra gw/c_b"]

    def test_a_catalog_tool_the_config_does_not_serve_is_missing(self) -> None:
        tools = {**gateway_server()["tools"], "c_z": {"tier": "core"}, "c_y": None}
        assert _gw(CFG, tools=tools) == ["gateway-missing gw/c_y", "gateway-missing gw/c_z"]

    def test_an_absent_config_a_missing_route_and_a_ruleless_route_are_findings(self) -> None:
        assert _gw(None) == ["gateway-config gw"]
        assert _gw(CFG, route="nope") == ["gateway-config gw"]
        norules = CFG.split("        mcpAuthorization", maxsplit=1)[0] + "        jwtAuth: {}\n"
        assert _gw(norules) == ["gateway-config gw"]
        assert _gw("[1, 2]") == ["gateway-config gw"]  # not a mapping: no route at all

    def test_empty_binds_listeners_and_odd_routes_are_skipped(self) -> None:
        text = "binds:\n- null\n- listeners:\n  - null\n  - routes:\n    - just-a-string\n"
        assert _gw(text) == ["gateway-config gw"]

    def test_names_compare_as_target_tool_pairs(self) -> None:
        cfg = CFG.replace('"a", "b"]', '"a", "b", "get_now"]')
        assert _gw(cfg, tools={**gateway_server()["tools"], "c_get_now": {"tier": "core"}}) == []
        assert _gw(CFG, tools={**gateway_server()["tools"], "plain": {"tier": "core"}}) == ["gateway-missing gw/plain"]

    def test_a_rule_target_holding_an_underscore_is_a_config_finding(self) -> None:
        cfg = CFG.replace('mcp.tool.target == "r"', 'mcp.tool.target == "r_x"')
        found = gateway.gateway_findings({"gw": gateway_server()}, lambda _repo, _path: cfg)
        assert [f.key for f in found] == ["gateway-config gw"]
        assert "target(s) ['r_x'] contain '_'" in found[0].message

    def test_messages_name_the_ref_a_reader_carries(self) -> None:
        class AtRef:
            ref = "origin/main"

            def __call__(self, _repo: str, _path: str) -> str | None:
                return None

        found = gateway.gateway_findings({"gw": gateway_server()}, AtRef())
        assert found[0].message == "GATEWAY gw: infra origin/main:gw.yaml does not exist"
        found = gateway.gateway_findings({"gw": gateway_server()}, lambda _repo, _path: None)
        assert found[0].message == "GATEWAY gw: infra:gw.yaml does not exist"
        assert gateway.git_reader("/nowhere").ref == "origin/main"

    @pytest.mark.parametrize(
        "text",
        [
            CFG.replace('mcp.tool.target == "r"', 'true || mcp.tool.target == "r"'),
            CFG.replace('"s"', "s"),
            "binds: [unclosed",
        ],
        ids=["unknown-rule-shape", "unquoted-name", "unparseable-yaml"],
    )
    def test_a_rule_this_cannot_parse_is_blind(self, text: str) -> None:
        with pytest.raises(Blind):
            _gw(text)


class TestGatewayRules:
    def test_rules_round_trip_through_served_tools(self) -> None:
        srv = gateway_server()
        rules = render.gateway_rules(srv)
        assert rules == [
            'mcp.tool.target == "c" && mcp.tool.name in ["a", "b"]',
            'mcp.tool.target == "r" && mcp.tool.name in ["s"]',
        ]
        policies = {"mcpAuthorization": {"rules": rules}}
        cfg = {"binds": [{"listeners": [{"routes": [{"name": "p", "policies": policies}]}]}]}
        import yaml  # noqa: PLC0415 - only this test writes a config

        served = gateway.served_tools(yaml.safe_dump(cfg), "p", "w")
        assert served == {"c_a", "c_b", "r_s"}

    def test_the_target_ends_at_the_first_underscore(self) -> None:
        assert render.split_gateway_tool("wx_get_now") == ("wx", "get_now")
        rules = render.gateway_rules(gateway_server({"wx_get_now": {"tier": "core"}}))
        assert rules == ['mcp.tool.target == "wx" && mcp.tool.name in ["get_now"]']

    @pytest.mark.parametrize("name", ["forecast", "_x", "x_"])
    def test_a_name_that_is_not_target_underscore_tool_refuses(self, name: str) -> None:
        with pytest.raises(Refused, match="is not <target>_<tool>"):
            render.gateway_rules(gateway_server({name: {"tier": "core"}}))

    def test_a_non_gateway_server_refuses(self) -> None:
        with pytest.raises(Refused, match="only a scope: gateway server"):
            render.gateway_rules(base_catalog()["servers"]["ops"])

    def test_a_server_with_no_live_tool_refuses(self) -> None:
        with pytest.raises(Refused, match="serves everything"):
            render.gateway_rules(gateway_server({"c_old": {"tier": "retired"}, "c_p": {"tier": "parked"}}))


def _git(cwd: pathlib.Path, *a: str) -> None:
    ident = ["-c", "user.email=test@example.invalid", "-c", "user.name=test", "-c", "commit.gpgsign=false"]
    subprocess.run(["git", "-C", str(cwd), *ident, *a], check=True, capture_output=True)


class TestGitReader:
    @pytest.fixture
    def repos(self, tmp_path: pathlib.Path) -> pathlib.Path:
        """`repos/infra` cloned from `origin.git`, which holds `gw.yaml` on `main`."""
        origin = tmp_path / "origin"
        origin.mkdir()
        _git(origin, "init", "-q", "-b", "main")
        (origin / "gw.yaml").write_text("x: 1\n", encoding="utf-8")
        _git(origin, "add", "gw.yaml")
        _git(origin, "commit", "-q", "-m", "seed")
        (tmp_path / "repos").mkdir()
        _git(tmp_path / "repos", "clone", "-q", str(origin), "infra")
        (tmp_path / "repos" / "infra" / "wip.yaml").write_text("x: 2\n", encoding="utf-8")  # on disk only
        return tmp_path / "repos"

    def test_reads_the_merged_file_and_none_for_an_absent_one(self, repos: pathlib.Path) -> None:
        read = gateway.git_reader(repos.as_posix())
        assert read("infra", "gw.yaml") == "x: 1\n"
        assert read("infra", "nope.yaml") is None
        assert read("infra", "wip.yaml") is None  # a working-tree file is not what is merged

    def test_no_fetch_and_a_bad_ref_is_blind(self, repos: pathlib.Path) -> None:
        assert gateway.git_reader(repos.as_posix(), fetch=False)("infra", "gw.yaml") == "x: 1\n"
        with pytest.raises(Blind, match="failed"):
            gateway.git_reader(repos.as_posix(), ref="nobranch", fetch=False)("infra", "gw.yaml")

    def test_a_fetch_that_fails_is_blind(self, repos: pathlib.Path) -> None:
        with pytest.raises(Blind, match="cannot read infra"):
            gateway.git_reader(repos.as_posix(), ref="origin/no-such-branch")("infra", "gw.yaml")
