"""Repo-mode checks, each both ways: the clean fixture is silent, one break is one finding."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

import pytest

from mcp_catalog import rules
from mcp_catalog.catalog import MCP_REF, Index, schema_findings
from mcp_catalog.errors import Blind
from mcp_catalog.layout import Layout, Vars
from mcp_catalog_tests._fixture import NOTES_REF, Repo, base_catalog

if TYPE_CHECKING:
    import pathlib

    from mcp_catalog.catalog import Json


@pytest.fixture
def repo(tmp_path: pathlib.Path) -> Repo:
    r = Repo(tmp_path)
    r.write()
    return r


def test_the_clean_fixture_has_no_findings(repo: Repo) -> None:
    assert repo.keys() == []


def test_a_ref_server_segment_may_hold_single_underscores() -> None:
    m = MCP_REF.fullmatch("mcp__local_file_tools__read_file")
    assert m is not None
    assert m.groups() == ("local_file_tools", "read_file")


def test_snake_case_follows_the_csharp_sdk() -> None:
    assert rules.snake("NotesGetStatus") == "notes_get_status"
    assert rules.snake("ListBackupJobs") == "list_backup_jobs"
    assert rules.snake("ParseHTTPResponse") == "parse_http_response"


class TestCharters:
    def test_an_unknown_tool_fires(self, repo: Repo) -> None:
        repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__nope")
        assert "charter-unknown alpha mcp__ops__nope" in repo.keys(live=None)

    def test_a_renamed_from_name_fires(self, repo: Repo) -> None:
        repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__old_exec")
        assert "charter-unknown alpha mcp__ops__old_exec" in repo.keys(live=None)

    def test_a_parked_tool_fires_and_names_the_missing_profile(self, repo: Repo) -> None:
        repo.write(alpha="mcp__ops__ops_run_cmd, mcp__ops__misc_say_hi")
        keys = repo.keys()
        assert "charter-parked alpha mcp__ops__misc_say_hi" in keys
        assert "charter-profile alpha mcp__ops__misc_say_hi" in keys

    def test_a_profile_and_a_charter_that_disagree_fire_both_ways(self, repo: Repo) -> None:
        repo.write(alpha="mcp__weather__forecast")
        keys = repo.keys()
        assert "profile-unrendered mcp__ops__ops_run_cmd alpha" in keys
        assert "charter-profile alpha mcp__weather__forecast" in keys

    def test_a_profile_that_is_no_charter_fires(self, repo: Repo) -> None:
        cat = base_catalog()
        cat["servers"]["weather"]["tools"]["forecast"]["profiles"] = ["beta", "omega"]
        repo.write(cat=cat)
        assert repo.keys() == ["profile-unknown mcp__weather__forecast omega"]
        assert repo.found()[0].message.endswith("profile 'omega' is no charter in agents/MANIFEST.json")
        unnamed = [f.message for f in rules.charter_findings(Index(cat), {}) if f.key.startswith("profile-unknown")]
        assert unnamed
        assert all(m.endswith("is no charter (mcp-catalog.toml names no charter manifest)") for m in unnamed)

    def test_a_connector_tool_resolves_by_connector_id(self, repo: Repo) -> None:
        repo.write(beta="mcp__weather__forecast")
        assert repo.keys() == [f"profile-unrendered {NOTES_REF} beta"]

    def test_a_yaml_list_tools_field_reads_like_the_comma_string(self, repo: Repo) -> None:
        alpha = repo.root / "agents" / "alpha.md"
        alpha.write_text("---\nname: alpha\ntools:\n  - Bash\n  - mcp__ops__ops_run_cmd\n---\n", encoding="utf-8")
        assert repo.keys() == []
        alpha.write_text(
            "---\nname: alpha\ntools:\n  - mcp__ops__ops_run_cmd\n  - mcp__ops__nope\n---\n", encoding="utf-8"
        )
        assert repo.keys() == ["charter-unknown alpha mcp__ops__nope"]

    @pytest.mark.parametrize(
        ("text", "why"),
        [
            ("---\nname: alpha\ntools: [unclosed\n---\n", "does not parse"),
            ("---\nname: alpha\n", "never closes"),
            ("---\n- a\n- b\n---\n", "not a mapping"),
            ("---\nname: alpha\ntools: 3\n---\n", "not a string or list"),
        ],
    )
    def test_a_charter_frontmatter_that_cannot_be_read_is_blind(self, repo: Repo, text: str, why: str) -> None:
        (repo.root / "agents" / "alpha.md").write_text(text, encoding="utf-8")
        with pytest.raises(Blind, match=why):
            repo.keys()

    def test_a_charter_with_no_frontmatter_names_nothing(self, repo: Repo) -> None:
        (repo.root / "agents" / "alpha.md").write_text("just prose\n", encoding="utf-8")
        assert repo.keys() == ["profile-unrendered mcp__ops__ops_run_cmd alpha"]
        (repo.root / "agents" / "alpha.md").write_text("---\n---\nbody\n", encoding="utf-8")
        assert repo.keys() == ["profile-unrendered mcp__ops__ops_run_cmd alpha"]

    def test_an_unparseable_name_and_a_disallowed_name_are_read(self, repo: Repo) -> None:
        text = "---\nname: alpha\ntools: mcp__ops__ops_run_cmd, mcp__bad\ndisallowedTools: [mcp__ops__gone]\n---\n"
        (repo.root / "agents" / "alpha.md").write_text(text, encoding="utf-8")
        assert repo.keys() == ["charter-unknown alpha mcp__ops__gone", "charter-unparsed alpha mcp__bad"]

    def test_a_disallowed_live_tool_is_not_a_profile(self, repo: Repo) -> None:
        text = "---\nname: alpha\ntools: mcp__ops__ops_run_cmd\ndisallowedTools: mcp__weather__forecast\n---\n"
        (repo.root / "agents" / "alpha.md").write_text(text, encoding="utf-8")
        assert repo.keys() == []

    def test_a_retired_tool_is_a_problem_by_name(self, repo: Repo) -> None:
        cat = base_catalog()
        cat["servers"]["ops"]["tools"]["ops_get_health"]["tier"] = "retired"
        repo.write(cat=cat, alpha="mcp__ops__ops_run_cmd, mcp__ops__ops_get_health")
        found = {f.key: f.message for f in repo.found()}
        assert "is retired" in found["charter-unknown alpha mcp__ops__ops_get_health"]

    @pytest.mark.parametrize(
        ("manifest", "why"), [("{not json", "cannot read"), ('{"charters": ["missing.md"]}', "cannot be read")]
    )
    def test_a_manifest_that_cannot_be_followed_is_blind(self, repo: Repo, manifest: str, why: str) -> None:
        (repo.root / "agents" / "MANIFEST.json").write_text(manifest, encoding="utf-8")
        with pytest.raises(Blind, match=why):
            repo.keys()

    def test_a_desktop_only_server_never_reaches_a_charter(self, repo: Repo) -> None:
        cat = base_catalog()
        launch = {"type": "http", "url": "https://weather.example.com/mcp", "headers": ["H1"]}
        cat["servers"]["weather"]["clients"] = {"claude_desktop": launch}
        repo.write(cat=cat)
        assert repo.keys() == ["charter-unloadable beta mcp__weather__forecast"]
        cat["servers"]["weather"]["scope"] = "agent"
        args = ["--tools={agent_tools}", "--ro={agent_read_only}"]
        cat["servers"]["weather"]["clients"] = {"claude_code": {"type": "stdio", "command": "srv", "args": args}}
        repo.write(cat=cat)
        assert repo.keys() == []


class TestHooks:
    def test_renamed_unknown_and_wildcard_names(self, repo: Repo) -> None:
        repo.write(hook="A='mcp__ops__old_exec'\nB='mcp__nosuch__x'\nC='mcp__ops__.*'\nD='mcp__zzz__.*'\n")
        keys = repo.keys()
        assert "hook-unknown hooks/g.py mcp__ops__old_exec" in keys
        assert "hook-unknown hooks/g.py mcp__nosuch__x" in keys
        assert not any("mcp__ops__.*" in k for k in keys)
        assert "hook-unknown hooks/g.py mcp__zzz__.*" in keys

    def test_one_glob_that_matches_nothing_is_blind_and_named(self, repo: Repo) -> None:
        (repo.root / "scripts" / "register.ps1").unlink()
        with pytest.raises(Blind, match=r"hooks glob 'scripts/\*\.ps1' matches no file under "):
            repo.keys()

    def test_a_layout_with_no_hooks_checks_none(self, repo: Repo) -> None:
        assert rules.hook_findings(Index(base_catalog()), Layout(repo.root, repo.root)) == []


class TestSources:
    def test_a_served_tool_missing_from_the_catalog_fires(self, repo: Repo) -> None:
        repo.write(cs_extra='  [McpServerTool, Description("z")]\n  public Task<int> OpsDropAll() => 0;\n')
        assert repo.keys() == ["source-uncatalogued ops/ops_drop_all"]

    def test_missing_retired_and_toolset_drift(self, repo: Repo) -> None:
        cat = base_catalog()
        cat["servers"]["ops"]["tools"]["ops_gone_now"] = {"tier": "core", "toolset": "ops", "read_only": True}
        cat["servers"]["ops"]["tools"]["misc_say_hi"]["toolset"] = "ops"
        repo.write(cat=cat)
        keys = repo.keys()
        assert "source-missing ops/ops_gone_now" in keys
        assert "source-toolset ops/misc_say_hi" in keys
        cat["servers"]["ops"]["tools"]["ops_gone_now"]["tier"] = "retired"
        cat["servers"]["ops"]["tools"]["misc_say_hi"]["toolset"] = "misc"
        repo.write(cat=cat)
        assert repo.keys() == []

    def test_a_retired_tool_still_served_fires(self, repo: Repo) -> None:
        cat = base_catalog()
        cat["servers"]["ops"]["tools"]["ops_get_health"]["tier"] = "retired"
        repo.write(cat=cat)
        assert repo.keys() == ["source-retired ops/ops_get_health"]

    def test_prose_in_a_description_is_not_a_method(self, repo: Repo) -> None:
        extra = '  [McpServerTool, Description("calls the public ops endpoint(s) twice")]\n'
        repo.write(cs_extra=extra + '  public string OpsGetHealthTwo() => "";\n')
        assert repo.keys() == ["source-uncatalogued ops/ops_get_health_two"]

    def test_a_commented_out_attribute_serves_nothing(self, repo: Repo) -> None:
        repo.write(cs_extra="  // [McpServerTool] public void OpsCommented() {}\n")
        assert repo.keys() == []

    def test_a_quote_char_literal_does_not_desync_the_blanking(self, repo: Repo) -> None:
        literal = "  static bool Q(char c, string s) => c == '\"' || c == '\\'' || c == '\\\\' || s == \"@\";\n"
        repo.write(cs_extra=literal + '  [McpServerTool, Description("n")]\n  public string OpsGetNew() => "";\n')
        assert repo.keys() == ["source-uncatalogued ops/ops_get_new"]

    def test_build_output_and_a_file_at_the_source_root(self, repo: Repo) -> None:
        obj = repo.root / "Servers" / "Servers.Ops" / "obj"
        obj.mkdir()
        (obj / "Gen.cs").write_text("[McpServerTool]\npublic void OpsGenerated() {}\n", encoding="utf-8")
        assert repo.keys() == []
        (repo.root / "Servers" / "Top.cs").write_text("[McpServerTool]\npublic void TopLevel() {}\n", encoding="utf-8")
        found = {f.key: f.message for f in repo.found()}
        assert "toolset servers" in found["source-uncatalogued ops/top_level"]

    def test_an_attribute_with_no_method_after_it_serves_nothing(self, repo: Repo) -> None:
        repo.write(cs_extra="  [McpServerTool]\n")
        assert repo.keys() == []

    def test_a_missing_or_empty_source_path_is_blind(self, repo: Repo) -> None:
        cat = base_catalog()
        cat["servers"]["ops"]["source"]["path"] = "Nowhere"
        repo.write(cat=cat)
        with pytest.raises(Blind, match="is not a directory"):
            repo.keys()
        (repo.root / "Nowhere").mkdir()
        with pytest.raises(Blind, match=r"no \[McpServerTool\] methods"):
            repo.keys()


class TestComposedSources:
    """A server built from its own tree AND a kit consumed by source: `path` lists both roots."""

    KIT_CS = 'public class K {\n  [McpServerTool, Description("k")]\n  public string KitDoThing() => "";\n}\n'

    def _kit(self, repo: Repo, cs: str = KIT_CS) -> Json:
        kit = repo.repos / "kit" / "Servers" / "Servers.Kit"
        kit.mkdir(parents=True, exist_ok=True)
        (kit / "K.cs").write_text(cs, encoding="utf-8")
        cat = base_catalog()
        cat["servers"]["ops"]["source"]["path"] = ["Servers", "{repos_root}/kit/Servers"]
        cat["servers"]["ops"]["tools"]["kit_do_thing"] = {"tier": "core", "toolset": "kit", "read_only": True}
        return cat

    def test_both_roots_serve_and_the_kit_project_names_the_toolset(self, repo: Repo) -> None:
        cat = self._kit(repo)
        repo.write(cat=cat)
        assert schema_findings(cat) == []
        assert repo.keys() == []
        cat["servers"]["ops"]["tools"]["kit_do_thing"]["toolset"] = "ops"
        repo.write(cat=cat)
        assert repo.keys() == ["source-toolset ops/kit_do_thing"]

    def test_with_only_the_own_root_the_kit_tool_is_missing(self, repo: Repo) -> None:
        cat = self._kit(repo)
        cat["servers"]["ops"]["source"]["path"] = "Servers"
        repo.write(cat=cat)
        assert repo.keys() == ["source-missing ops/kit_do_thing"]

    def test_a_kit_root_that_is_not_there_is_blind_never_empty(self, repo: Repo) -> None:
        cat = self._kit(repo)
        cat["servers"]["ops"]["source"]["path"] = ["Servers", "{repos_root}/no-kit/Servers"]
        repo.write(cat=cat)
        with pytest.raises(Blind, match="is not a directory"):
            repo.keys()

    def test_a_tool_both_roots_serve_is_a_finding(self, repo: Repo) -> None:
        dup = 'public class K {\n  [McpServerTool, Description("k")]\n  public string KitDoThing() => "";\n'
        dup += '  [McpServerTool]\n  public string OpsGetHealth() => "";\n}\n'
        repo.write(cat=self._kit(repo, dup))
        found = {f.key: f.message for f in repo.found()}
        assert list(found) == ["source-duplicate ops/ops_get_health"]
        assert "Servers and {repos_root}/kit/Servers both serve" in found["source-duplicate ops/ops_get_health"]

    def test_a_placeholder_with_no_values_is_blind(self, repo: Repo) -> None:
        cat = self._kit(repo)
        repo.write(cat=cat)
        with pytest.raises(Blind, match="has placeholders and no values"):
            rules.source_findings(Index(cat), repo.root)

    def test_a_placeholder_that_expands_to_nothing_is_blind_never_the_repo_root(self, repo: Repo) -> None:
        cat = self._kit(repo)
        cat["servers"]["ops"]["source"]["path"] = ["Servers", "{kit}"]
        repo.write(cat=cat)
        with pytest.raises(Blind, match="expands to nothing"):
            rules.source_findings(Index(cat), repo.root, Vars({"kit": ""}))

    def test_a_self_referencing_placeholder_is_blind(self, repo: Repo) -> None:
        cat = self._kit(repo)
        cat["servers"]["ops"]["source"]["path"] = ["Servers", "{kit}/Servers"]
        repo.write(cat=cat)
        with pytest.raises(Blind, match="does not expand"):
            rules.source_findings(Index(cat), repo.root, Vars({}, {"kit": "{kit}/x"}))

    @pytest.mark.parametrize("path", [[], [""], ["Servers", "Servers"]])
    def test_an_empty_or_repeated_root_list_fails_the_schema(self, path: list[str]) -> None:
        cat = base_catalog()
        cat["servers"]["ops"]["source"]["path"] = path
        assert schema_findings(cat) != []


class TestSnapshotSources:
    """A server whose tool NAMES come from configuration (a kit server prefixed per consumer) has no
    source a scan can read them from: its committed tools/list snapshot is the served set."""

    META = "tools/toolset"

    def _snap(self, repo: Repo, tools: object) -> Json:
        (repo.root / "snap").mkdir(exist_ok=True)
        (repo.root / "snap" / "tools.json").write_text(json.dumps({"tools": tools}), encoding="utf-8")
        cat = base_catalog()
        cat["servers"]["ops"]["source"] = {"kind": "snapshot", "path": "snap/tools.json", "toolset_meta": self.META}
        return cat

    def _tool(self, name: str, toolset: str) -> dict[str, object]:
        return {"name": name, "_meta": {self.META: toolset}, "inputSchema": {"type": "object"}}

    def _served(self) -> list[dict[str, object]]:
        names = [("ops_run_cmd", "ops"), ("ops_get_health", "ops"), ("misc_say_hi", "misc")]
        return [self._tool(name, toolset) for name, toolset in names]

    def test_the_snapshot_is_the_served_set_both_ways(self, repo: Repo) -> None:
        cat = self._snap(repo, self._served())
        repo.write(cat=cat)
        assert schema_findings(cat) == []
        assert repo.keys() == []
        cat = self._snap(repo, [*self._served(), self._tool("ops_drop_all", "ops")])
        repo.write(cat=cat)
        assert repo.keys() == ["source-uncatalogued ops/ops_drop_all"]
        cat = self._snap(repo, self._served()[:2])
        repo.write(cat=cat)
        assert repo.keys() == ["source-missing ops/misc_say_hi"]

    def test_the_toolset_is_read_from_meta(self, repo: Repo) -> None:
        tools = self._served()
        tools[2] = self._tool("misc_say_hi", "ops")
        repo.write(cat=self._snap(repo, tools))
        assert repo.keys() == ["source-toolset ops/misc_say_hi"]

    def test_a_name_listed_twice_is_a_finding(self, repo: Repo) -> None:
        repo.write(cat=self._snap(repo, [*self._served(), self._tool("ops_get_health", "ops")]))
        assert repo.keys() == ["source-duplicate ops/ops_get_health"]

    @pytest.mark.parametrize(
        ("tools", "match"),
        [
            ([], "holds no tools/list result"),
            ("nope", "holds no tools/list result"),
            ([{"_meta": {META: "ops"}}], "tool #0 has no name"),
            ([{"name": "ops_get_health"}], "tool ops_get_health has no _meta"),
            ([{"name": "ops_get_health", "_meta": {"other": "ops"}}], "tool ops_get_health has no _meta"),
            ([{"name": "ops_get_health", "_meta": {META: ""}}], "tool ops_get_health has no _meta"),
        ],
    )
    def test_a_tool_the_check_cannot_place_is_blind(self, repo: Repo, tools: object, match: str) -> None:
        repo.write(cat=self._snap(repo, tools))
        with pytest.raises(Blind, match=match):
            repo.keys()

    def test_a_missing_or_unreadable_snapshot_is_blind_never_empty(self, repo: Repo) -> None:
        cat = self._snap(repo, self._served())
        cat["servers"]["ops"]["source"]["path"] = "snap/nowhere.json"
        repo.write(cat=cat)
        with pytest.raises(Blind, match="does not exist"):
            repo.keys()
        (repo.root / "snap" / "bad.json").write_text("{not json", encoding="utf-8")
        cat["servers"]["ops"]["source"]["path"] = "snap/bad.json"
        repo.write(cat=cat)
        with pytest.raises(Blind, match="is unreadable: JSONDecodeError"):
            repo.keys()

    def test_toolset_meta_is_required_for_a_snapshot_and_refused_for_csharp(self) -> None:
        cat = base_catalog()
        cat["servers"]["ops"]["source"] = {"kind": "snapshot", "path": "snap/tools.json"}
        assert schema_findings(cat) != []
        cat["servers"]["ops"]["source"] = {"kind": "csharp", "path": "Servers", "toolset_meta": self.META}
        assert schema_findings(cat) != []
        cat["servers"]["ops"]["source"] = {"kind": "rust", "path": "Servers"}
        assert schema_findings(cat) != []


class TestConventions:
    def test_owned_tools_are_named_and_annotated(self, repo: Repo) -> None:
        cat = base_catalog()
        cat["servers"]["ops"]["tools"]["badname"] = {"tier": "core", "toolset": "ops"}
        cat["servers"]["ops"]["tools"]["ops_set_x"] = {"tier": "core", "toolset": "ops", "read_only": False}
        cat["servers"]["weather"]["tools"]["Whatever"] = {"tier": "core"}
        repo.write(
            cat=cat,
            cs_extra="  [McpServerTool]\n  public void Badname() {}\n  [McpServerTool]\n  public void OpsSetX() {}\n",
        )
        keys = repo.keys()
        assert "convention-name ops/badname" in keys
        assert "convention-annotation ops/badname read_only" in keys
        assert "convention-annotation ops/ops_set_x destructive" in keys
        assert not any("weather/" in k for k in keys)

    def test_one_launcher_per_server_unless_launch_differs_says_why(self, repo: Repo) -> None:
        cat = base_catalog()
        cat["servers"]["weather"]["clients"]["claude_desktop"] = {"type": "stdio", "command": "npx", "args": ["w"]}
        repo.write(cat=cat)
        assert repo.keys() == ["dup-launcher weather"]
        cat["servers"]["weather"]["launch_differs"] = "by design: the desktop needs a fixed path"
        repo.write(cat=cat)
        assert repo.keys() == []
        del cat["servers"]["weather"]["clients"]["claude_desktop"]
        repo.write(cat=cat)
        assert repo.keys() == ["launch-differs-unused weather"]

    def test_a_renamed_from_name_that_is_still_a_tool_fires(self, repo: Repo) -> None:
        cat = base_catalog()
        cat["servers"]["weather"]["tools"]["old_cast"] = {"tier": "scoped"}
        cat["servers"]["weather"]["tools"]["forecast"]["renamed_from"] = ["old_cast"]
        repo.write(cat=cat)
        assert repo.keys() == ["renamed-collision weather/old_cast"]


class TestSchema:
    def test_a_violation_is_a_finding_and_stops_the_rest(self, repo: Repo) -> None:
        cat = base_catalog()
        cat["servers"]["ops"]["tools"]["ops_get_health"]["tier"] = "bogus"
        repo.write(cat=cat, alpha="mcp__ops__nope")
        keys = repo.keys()
        assert len(keys) == 1
        assert keys[0].startswith("schema servers/ops/tools/ops_get_health")

    def test_read_only_with_destructive_is_refused(self, repo: Repo) -> None:
        cat = base_catalog()
        cat["servers"]["ops"]["tools"]["ops_get_health"]["destructive"] = True
        repo.write(cat=cat)
        assert repo.keys()[0].startswith("schema ")

    def test_a_gateway_server_and_its_misuses(self) -> None:
        gw = {
            "description": "d",
            "owner_repo": "x",
            "owned": False,
            "scope": "gateway",
            "gateway": {"repo": "x", "config": "c.yaml", "route": "r"},
            "tools": {"t_a": {"tier": "core"}},
        }
        http = {"claude_code": {"type": "http", "url": "https://hub.example.com/mcp"}}
        assert schema_findings({"version": 1, "servers": {"g": gw}}) == []
        no_gw = {k: v for k, v in gw.items() if k != "gateway"}
        assert schema_findings({"version": 1, "servers": {"g": no_gw}}) != []
        assert schema_findings({"version": 1, "servers": {"g": dict(gw, clients=http)}}) != []
        assert schema_findings({"version": 1, "servers": {"g": dict(gw, scope="user", clients=http)}}) != []

    def test_the_root_is_named_when_the_whole_document_is_wrong(self) -> None:
        assert next(f.key for f in schema_findings({"servers": {}})) == "schema (root)"


class TestBlind:
    @pytest.mark.parametrize(
        ("text", "why"), [("servers: [unclosed", "does not parse"), ("- a list\n", "not a mapping")]
    )
    def test_an_unreadable_catalog_is_blind(self, repo: Repo, text: str, why: str) -> None:
        (repo.root / "catalog" / "catalog.yaml").write_text(text, encoding="utf-8")
        with pytest.raises(Blind, match=why):
            repo.keys()

    def test_a_missing_catalog_is_blind(self, repo: Repo) -> None:
        (repo.root / "catalog" / "catalog.yaml").unlink()
        with pytest.raises(Blind, match="cannot read"):
            repo.keys()
