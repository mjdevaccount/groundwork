"""Live client configs against the render: user-wide servers, project servers and placeholders.

Every message carries catalog values only: a live arg, env or header VALUE never reaches a finding.
"""

from __future__ import annotations

import copy
import json
import pathlib
from typing import TYPE_CHECKING, Any

import pytest

from mcp_catalog import clients, run
from mcp_catalog.catalog import Index
from mcp_catalog.errors import Blind
from mcp_catalog_tests._fixture import Repo, base_catalog

if TYPE_CHECKING:
    from mcp_catalog.catalog import Json


class Workstation:
    """The live inputs of one run: `~/.claude.json`, the desktop config and `settings.json`."""

    def __init__(self, repo: Repo) -> None:
        self.repo = repo
        self.home = repo.home
        (self.home / ".claude").mkdir(parents=True, exist_ok=True)
        self.desktop = repo.root / "appdata" / "Claude" / "claude_desktop_config.json"
        self.desktop.parent.mkdir(parents=True, exist_ok=True)
        dll = f"{repo.root.as_posix()}\\gw.dll"
        self.good: Json = {
            "ops": {"type": "stdio", "command": "dotnet", "args": [dll], "env": {"KEY_A": "secret-value-1"}},
            "weather": {"type": "http", "url": "https://weather.example.com/mcp", "headers": {"H1": "secret-value-2"}},
        }

    def live(
        self,
        code: Json | None = None,
        desktop: Json | None = None,
        hooks: Json | None = None,
        projects: Json | None = None,
        enabled: dict[str, bool] | None = None,
    ) -> run.Live:
        """Write the configs (`desktop=None` leaves that file as it is) and return the inputs."""
        cfg = {"mcpServers": self.good if code is None else code, "projects": projects or {}}
        (self.home / ".claude.json").write_text(json.dumps(cfg), encoding="utf-8")
        if desktop is not None:
            self.desktop.write_text(json.dumps({"mcpServers": desktop}), encoding="utf-8")
        default = {"PreToolUse": [{"matcher": "Bash|mcp__ops__ops_run_cmd", "hooks": []}]}
        settings = {"enabledPlugins": enabled or {}, "hooks": default if hooks is None else hooks}
        (self.home / ".claude" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
        configs = {"claude_code": self.home / ".claude.json", "claude_desktop": self.desktop}
        return run.Live(configs=configs, settings=self.home / ".claude" / "settings.json", home=self.home)


@pytest.fixture
def repo(tmp_path: pathlib.Path) -> Repo:
    r = Repo(tmp_path)
    r.write()
    return r


@pytest.fixture
def ws(repo: Repo) -> Workstation:
    return Workstation(repo)


def test_matching_configs_are_clean(repo: Repo, ws: Workstation) -> None:
    assert repo.keys(ws.live(desktop={})) == []


def test_drift_is_named_and_no_live_value_is_printed(repo: Repo, ws: Workstation) -> None:
    bad = copy.deepcopy(ws.good)
    bad["ops"]["args"] = ["C:/elsewhere/gw.dll"]
    bad["ops"]["env"] = {"KEY_Z": "v"}
    bad["extra"] = {"command": "npx", "args": ["--token", "SECRETTOKEN123"]}
    found = repo.found(ws.live(bad, {}))
    keys = sorted(f.key for f in found)
    assert "client-drift claude_code ops arg[0]" in keys
    assert keys.count("client-drift claude_code ops env") == 2  # lacks KEY_A, carries KEY_Z
    assert "client-uncatalogued claude_code extra" in keys
    text = " ".join(f.message for f in found)
    for value in ("SECRETTOKEN123", "elsewhere", "secret-value", 'KEY_Z": "v'):
        assert value not in text


def test_type_command_arg_count_url_and_header_drift(repo: Repo, ws: Workstation) -> None:
    bad = copy.deepcopy(ws.good)
    bad["ops"]["command"] = "other"
    bad["ops"]["args"] = []
    bad["weather"] = {"url": "https://weather.example.com/v2", "headers": {"H2": "x"}}
    keys = repo.keys(ws.live(bad, {}))
    assert keys == [
        "client-drift claude_code ops 0",
        "client-drift claude_code ops command",
        "client-drift claude_code weather header",
        "client-drift claude_code weather url",
    ]
    bad["weather"] = {"command": "npx"}
    assert repo.keys(ws.live(bad, {}))[-1] == "client-drift claude_code weather type"


def test_a_catalog_server_absent_from_its_client_fires(repo: Repo, ws: Workstation) -> None:
    assert repo.keys(ws.live({"ops": ws.good["ops"]}, {})) == ["client-missing claude_code weather"]


def test_a_baseline_line_cannot_hide_machine_state(repo: Repo, ws: Workstation) -> None:
    repo.write(baseline=["client-missing claude_code weather"])
    rc, lines = repo.check(ws.live({"ops": ws.good["ops"]}, {}))
    assert rc == 1
    assert "BASELINE STALE: 'client-missing claude_code weather'" in " ".join(lines)
    assert lines[-1].endswith("| repo + live clients/matchers")


def test_a_renamed_tool_in_a_live_matcher_fires(repo: Repo, ws: Workstation) -> None:
    live = ws.live(desktop={}, hooks={"PreToolUse": [{"matcher": "mcp__ops__old_exec|Edit"}]})
    assert repo.keys(live) == ["matcher-unknown PreToolUse mcp__ops__old_exec"]


def _desktop_server(repo: Repo) -> Json:
    """Add a user-scope `files` server launched only by Claude Desktop; return its launch."""
    cat = base_catalog()
    launch = {"type": "stdio", "command": "npx", "args": ["files-mcp"]}
    cat["servers"]["files"] = {
        "description": "d",
        "owner_repo": "upstream",
        "owned": False,
        "scope": "user",
        "inventory": "referenced",
        "clients": {"claude_desktop": launch},
        "tools": {},
    }
    repo.write(cat=cat)
    return launch


def test_a_user_server_on_the_desktop_is_compared_there(repo: Repo, ws: Workstation) -> None:
    launch = _desktop_server(repo)
    assert repo.keys(ws.live(desktop={"files": launch})) == []
    assert repo.keys(ws.live(desktop={})) == ["client-missing claude_desktop files"]
    assert repo.keys(ws.live(desktop={"files": launch, "ops": {}})) == ["client-scope claude_desktop ops"]


def test_an_absent_config_is_skipped_when_nothing_is_expected_there(repo: Repo, ws: Workstation) -> None:
    live = ws.live()
    assert not ws.desktop.exists()
    assert repo.keys(live) == []  # no catalog server launches on the desktop


def test_an_absent_config_with_nothing_expected_is_said_not_silent(repo: Repo, ws: Workstation) -> None:
    notes: list[str] = []
    assert run.run(repo.layout(), ws.live(), repo.vars(), notes=notes) == []
    said = f"claude_desktop: {ws.desktop} does not exist (nothing expected there; extras not looked for)"
    assert said in notes
    _desktop_server(repo)
    notes.clear()
    run.run(repo.layout(), ws.live(), repo.vars(), notes=notes)
    assert said not in notes  # expected servers make it a finding instead


def test_a_config_denied_to_read_is_blind_never_absent(
    repo: Repo, ws: Workstation, monkeypatch: pytest.MonkeyPatch
) -> None:
    live = ws.live()
    real = pathlib.Path.read_text

    def denied(self: pathlib.Path, *a: Any, **k: Any) -> str:
        if self == ws.desktop:
            raise PermissionError("denied")
        return real(self, *a, **k)

    # a denied stat makes Path.exists() False: the read itself must decide
    monkeypatch.setattr(pathlib.Path, "exists", lambda self: self != ws.desktop and pathlib.Path.is_file(self))
    monkeypatch.setattr(pathlib.Path, "read_text", denied)
    with pytest.raises(Blind, match="denied"):
        repo.found(live)


def test_read_json_names_a_missing_file(tmp_path: pathlib.Path) -> None:
    with pytest.raises(Blind, match="does not exist"):
        clients.read_json(tmp_path / "gone.json", "a config")
    assert clients.read_json_if_present(tmp_path / "gone.json", "a config") is None


def test_an_absent_config_misses_every_server_expected_there(repo: Repo, ws: Workstation) -> None:
    _desktop_server(repo)
    live = ws.live()
    found = repo.found(live)
    assert [f.key for f in found] == ["client-missing claude_desktop files"]
    assert f"({ws.desktop} does not exist)" in found[0].message
    (repo.home / ".claude.json").unlink()  # the same holds for every client config
    assert repo.keys(live) == [
        "client-missing claude_code ops",
        "client-missing claude_code weather",
        "client-missing claude_desktop files",
    ]


@pytest.mark.parametrize(
    ("text", "why"),
    [(None, "cannot read claude_desktop config"), ("{bad", "cannot read"), ("[]", "is not a JSON object")],
)
def test_a_config_that_exists_but_cannot_be_read_is_blind(
    repo: Repo, ws: Workstation, text: str | None, why: str
) -> None:
    live = ws.live()
    if text is None:
        ws.desktop.mkdir()  # exists, and is no file
    else:
        ws.desktop.write_text(text, encoding="utf-8")
    with pytest.raises(Blind, match=why):
        repo.keys(live)


def test_user_desktop_config_reads_appdata(tmp_path: pathlib.Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", str(tmp_path / "roam"))
    want = tmp_path / "roam" / "Claude" / "claude_desktop_config.json"
    assert clients.user_desktop_config(tmp_path / "home", "win32") == want
    assert run.live_inputs(tmp_path / "home", platform="win32").configs["claude_desktop"] == want


def test_a_file_backed_placeholder_reads_its_file_or_is_blind(repo: Repo, ws: Workstation) -> None:
    cat = base_catalog()
    cat["servers"]["ops"]["clients"]["claude_code"]["args"] = ["{live_dll}"]
    repo.write(cat=cat)
    with pytest.raises(Blind, match=r"\{live_dll\} needs"):
        repo.keys(ws.live(desktop={}))
    ptr = repo.root / "build" / "live" / "current.txt"
    ptr.parent.mkdir(parents=True)
    ptr.write_text(f"\ufeff{repo.root}\\gw.dll\r\n", encoding="utf-8")
    assert repo.keys(ws.live(desktop={})) == []


def test_an_unknown_placeholder_is_blind(repo: Repo, ws: Workstation) -> None:
    cat = base_catalog()
    cat["servers"]["ops"]["clients"]["claude_code"]["args"] = ["{nowhere}"]
    repo.write(cat=cat)
    with pytest.raises(Blind, match=r"placeholder \{nowhere\} has no value"):
        repo.keys(ws.live(desktop={}))


def _with_project_server(repo: Repo) -> Json:
    cat = base_catalog()
    cat["servers"]["browser"] = {
        "description": "d",
        "owner_repo": "upstream",
        "owned": False,
        "scope": "project:site",
        "inventory": "referenced",
        "tools": {},
        "clients": {"claude_code": {"type": "stdio", "command": "npx", "args": ["@example/browser-mcp"]}},
    }
    repo.write(cat=cat)
    return {"type": "stdio", "command": "npx", "args": ["@example/browser-mcp"], "env": {}}


class TestProjects:
    def test_a_project_entry_and_a_worktree_of_it_are_clean(self, repo: Repo, ws: Workstation) -> None:
        br = _with_project_server(repo)
        assert repo.keys(ws.live(desktop={}, projects={"C:/x/site": {"mcpServers": {"browser": br}}})) == []
        wt = "C:/x/site/.claude/worktrees/wt-1"
        assert repo.keys(ws.live(desktop={}, projects={wt: {"mcpServers": {"browser": br}}})) == []

    def test_a_project_server_configured_nowhere_fires(self, repo: Repo, ws: Workstation) -> None:
        _with_project_server(repo)
        assert repo.keys(ws.live(desktop={}, projects={"C:/x/site": None})) == [
            "client-missing claude_code@site browser"
        ]

    def test_arg_drift_and_an_uncatalogued_local_server_fire(self, repo: Repo, ws: Workstation) -> None:
        br = _with_project_server(repo)
        servers = {"browser": {**br, "args": ["@example/browser-mcp@9"]}, "zz": br}
        keys = repo.keys(ws.live(desktop={}, projects={"C:/x/site": {"mcpServers": servers}}))
        assert keys == ["client-drift claude_code@site browser arg[0]", "client-uncatalogued claude_code@site zz"]

    def test_scope_mismatches_fire_both_ways(self, repo: Repo, ws: Workstation) -> None:
        br = _with_project_server(repo)
        projects: dict[str, Any] = {"C:/x/site": {"mcpServers": {"browser": br}}}
        assert repo.keys(ws.live({**ws.good, "browser": br}, {}, projects=projects)) == [
            "client-scope claude_code browser"
        ]
        projects = {"C:/x/site": {"mcpServers": {"browser": br, "ops": ws.good["ops"]}}}
        assert "client-scope claude_code@site ops" in repo.keys(ws.live(desktop={}, projects=projects))

    def test_a_repos_mcp_json_is_a_project_source(self, repo: Repo, ws: Workstation) -> None:
        br = _with_project_server(repo)
        site = repo.repos / "site"
        site.mkdir()
        (site / ".mcp.json").write_text(json.dumps({"mcpServers": {"browser": br}}), encoding="utf-8")
        assert repo.keys(ws.live(desktop={})) == []
        (site / ".mcp.json").write_text("{bad", encoding="utf-8")
        with pytest.raises(Blind, match=r"project \.mcp\.json"):
            repo.keys(ws.live(desktop={}))
        (site / ".mcp.json").write_text("{}", encoding="utf-8")
        assert repo.keys(ws.live(desktop={})) == ["client-missing claude_code@site browser"]

    def test_an_opened_project_outside_repos_root_is_read(self, repo: Repo, ws: Workstation) -> None:
        br = _with_project_server(repo)
        elsewhere = repo.root / "elsewhere" / "site"
        elsewhere.mkdir(parents=True)
        (elsewhere / ".mcp.json").write_text(json.dumps({"mcpServers": {"browser": br}}), encoding="utf-8")
        projects: Json = {str(elsewhere).replace("/", "\\"): {}}
        assert repo.keys(ws.live(desktop={}, projects=projects)) == []


def test_project_name_maps_a_worktree_to_its_repository() -> None:
    assert clients.project_name("C:\\src\\site\\.claude\\worktrees\\wt-1") == "site"
    assert clients.project_name("/home/u/src/site") == "site"


@pytest.mark.parametrize(
    ("platform", "appdata", "tail"),
    [
        ("win32", None, "AppData/Roaming/Claude/claude_desktop_config.json"),
        ("win32", "D:/roam", "roam/Claude/claude_desktop_config.json"),
        ("darwin", None, "Library/Application Support/Claude/claude_desktop_config.json"),
        ("linux", None, ".config/Claude/claude_desktop_config.json"),
    ],
)
def test_desktop_config_follows_the_platform(
    tmp_path: pathlib.Path, platform: str, appdata: str | None, tail: str
) -> None:
    assert clients.desktop_config(tmp_path, platform, appdata).as_posix().endswith(tail)


def test_compare_servers_can_skip_the_uncatalogued_rule(repo: Repo) -> None:
    idx = Index(base_catalog())
    out = clients.compare_servers(idx, "c", {"zz": {}}, {}, where="w", vars_=repo.vars(), uncatalogued=False)
    assert out == []
