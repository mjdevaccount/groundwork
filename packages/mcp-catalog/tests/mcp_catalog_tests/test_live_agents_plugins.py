"""Live plugin hooks, installed charters and the agent-inline probe, each both ways."""

from __future__ import annotations

import dataclasses
import json
import pathlib
import shutil
from typing import TYPE_CHECKING

import pytest

from mcp_catalog import agents, run
from mcp_catalog.catalog import Index, load_catalog
from mcp_catalog.errors import Blind
from mcp_catalog.layout import DEFAULT_AGENT_MARK
from mcp_catalog_tests._fixture import Repo
from mcp_catalog_tests.test_agents import agent_catalog
from mcp_catalog_tests.test_live_clients import Workstation

if TYPE_CHECKING:
    from collections.abc import Sequence

    from mcp_catalog.catalog import Json

#: A token-shaped string, assembled so no scanner reads this file as holding one.
TOKEN = "gh" + "p_" + "ABCDEFGHIJKLMNOP1234"


@pytest.fixture
def repo(tmp_path: pathlib.Path) -> Repo:
    r = Repo(tmp_path)
    r.write()
    return r


@pytest.fixture
def ws(repo: Repo) -> Workstation:
    return Workstation(repo)


def _hooks(matcher: str) -> str:
    return json.dumps({"hooks": {"PreToolUse": [{"matcher": matcher, "hooks": []}]}})


class Plugins:
    """Three installed plugins (on, off, project-only), one gone, and one account-synced plugin."""

    def __init__(self, repo: Repo) -> None:
        self.base = repo.home / ".claude" / "plugins"
        self.on, self.off = repo.root / "plug-on", repo.root / "plug-off"
        self.synced = self.base / "synced" / "acct_x" / "core"
        for r in (self.on, self.off, self.synced):
            (r / "hooks").mkdir(parents=True)
            (r / ".claude-plugin").mkdir()
            (r / ".claude-plugin" / "plugin.json").write_text("{}", encoding="utf-8")
        index = {
            "on@m": [{"scope": "user", "installPath": str(self.on)}],
            "off@m": [{"scope": "user", "installPath": str(self.off)}],
            "gone@m": [{"scope": "user", "installPath": str(repo.root / "no-such-dir")}],
            "proj@m": [{"scope": "project", "installPath": str(self.off), "projectPath": "C:/x"}],
        }
        self.index = self.base / "installed_plugins.json"
        self.index.write_text(json.dumps({"version": 2, "plugins": index}), encoding="utf-8")
        (self.on / "hooks" / "hooks.json").write_text(_hooks("mcp__ops__ops_run_cmd"), encoding="utf-8")
        (self.off / "hooks" / "hooks.json").write_text(_hooks("mcp__ops__nope_off"), encoding="utf-8")
        (self.synced / "hooks" / "hooks.json").write_text(_hooks("Write|mcp__weather__forecast"), encoding="utf-8")
        (self.synced / "hooks" / "gate.py").write_text("T = 'mcp__ops__ops_run_cmd'\n", encoding="utf-8")
        self.pjson = self.on / ".claude-plugin" / "plugin.json"


ON = {"on@m": True, "off@m": False}


class TestPlugins:
    def test_known_names_in_enabled_and_synced_plugins_are_clean(self, repo: Repo, ws: Workstation) -> None:
        Plugins(repo)
        assert repo.keys(ws.live(desktop={}, enabled=ON)) == []

    def test_unknown_names_in_matchers_and_scripts_fire(self, repo: Repo, ws: Workstation) -> None:
        p = Plugins(repo)
        (p.synced / "hooks" / "hooks.json").write_text(_hooks("mcp__nosrv_x__reset_board"), encoding="utf-8")
        (p.synced / "hooks" / "gate.py").write_text("T = 'mcp__ops__old_exec'\n", encoding="utf-8")
        (p.on / "hooks" / "hooks.json").write_text(_hooks("mcp__ops__nope_on"), encoding="utf-8")
        keys = repo.keys(ws.live(desktop={}, enabled=ON))
        assert "matcher-unknown plugin:core@synced PreToolUse mcp__nosrv_x__reset_board" in keys
        assert "plugin-hook-unknown core@synced hooks/gate.py mcp__ops__old_exec" in keys
        assert "matcher-unknown plugin:on@m PreToolUse mcp__ops__nope_on" in keys
        assert not any("nope_off" in k for k in keys)  # a disabled plugin is not read

    def test_an_enabled_plugin_with_no_install_dir_fires(self, repo: Repo, ws: Workstation) -> None:
        Plugins(repo)
        assert "plugin-missing gone@m" in repo.keys(ws.live(desktop={}, enabled={"gone@m": True}))

    def test_an_enabled_key_with_no_user_scope_install_fires(self, repo: Repo, ws: Workstation) -> None:
        Plugins(repo)
        keys = repo.keys(ws.live(desktop={}, enabled={"proj@m": True, "never@m": True}))
        assert [k for k in keys if k.startswith("plugin-unresolved")] == [
            "plugin-unresolved never@m",
            "plugin-unresolved proj@m",
        ]

    @pytest.mark.parametrize(
        "decl",
        [
            {"PreToolUse": [{"matcher": "mcp__ops__nope_inl"}]},
            {"hooks": {"PreToolUse": [{"matcher": "mcp__ops__nope_inl"}]}},
        ],
    )
    def test_plugin_json_inline_hooks_are_read(self, repo: Repo, ws: Workstation, decl: Json) -> None:
        p = Plugins(repo)
        (p.on / "hooks" / "hooks.json").unlink()
        p.pjson.write_text(json.dumps({"name": "on", "hooks": decl}), encoding="utf-8")
        assert repo.keys(ws.live(desktop={}, enabled=ON)) == [
            "matcher-unknown plugin:on@m PreToolUse mcp__ops__nope_inl"
        ]

    @pytest.mark.parametrize("decl", ["./cfg/h.json", ["${CLAUDE_PLUGIN_ROOT}/cfg/h.json"]])
    def test_plugin_json_hook_paths_are_read(self, repo: Repo, ws: Workstation, decl: str | list[str]) -> None:
        p = Plugins(repo)
        (p.on / "hooks" / "hooks.json").unlink()
        (p.on / "cfg").mkdir()
        (p.on / "cfg" / "h.json").write_text(_hooks("mcp__ops__nope_path"), encoding="utf-8")
        p.pjson.write_text(json.dumps({"name": "on", "hooks": decl}), encoding="utf-8")
        assert repo.keys(ws.live(desktop={}, enabled=ON)) == [
            "matcher-unknown plugin:on@m PreToolUse mcp__ops__nope_path"
        ]

    def test_a_declared_path_already_read_as_hooks_json_is_read_once(self, repo: Repo, ws: Workstation) -> None:
        p = Plugins(repo)
        (p.on / "hooks" / "hooks.json").write_text(_hooks("mcp__ops__nope_once"), encoding="utf-8")
        p.pjson.write_text(json.dumps({"hooks": "hooks/hooks.json"}), encoding="utf-8")
        assert repo.keys(ws.live(desktop={}, enabled=ON)) == [
            "matcher-unknown plugin:on@m PreToolUse mcp__ops__nope_once"
        ]

    @pytest.mark.parametrize(
        ("pjson", "why"),
        [
            ({"hooks": "./cfg/absent.json"}, "cannot read plugin on@m hook config"),
            ({"hooks": [3]}, "lists a non-path"),
            ({"hooks": 3}, "is not a mapping"),
        ],
    )
    def test_a_plugin_hook_config_that_cannot_be_read_is_blind(
        self, repo: Repo, ws: Workstation, pjson: Json, why: str
    ) -> None:
        p = Plugins(repo)
        p.pjson.write_text(json.dumps(pjson), encoding="utf-8")
        with pytest.raises(Blind, match=why):
            repo.keys(ws.live(desktop={}, enabled=ON))

    @pytest.mark.parametrize(
        ("content", "why"),
        [("{not json", "cannot read installed_plugins.json"), (json.dumps({"version": 3}), "no 'plugins' mapping")],
    )
    def test_an_unreadable_plugin_index_is_blind(self, repo: Repo, ws: Workstation, content: str, why: str) -> None:
        p = Plugins(repo)
        p.index.write_text(content, encoding="utf-8")
        with pytest.raises(Blind, match=why):
            repo.keys(ws.live(desktop={}, enabled=ON))

    def test_plugins_enabled_but_no_index_is_blind_and_nothing_enabled_is_clean(
        self, repo: Repo, ws: Workstation
    ) -> None:
        p = Plugins(repo)
        p.index.unlink()
        with pytest.raises(Blind, match="does not exist"):
            repo.keys(ws.live(desktop={}, enabled=ON))
        assert repo.keys(ws.live(desktop={})) == []

    def test_a_synced_plugin_with_no_manifest_is_still_read(self, repo: Repo, ws: Workstation) -> None:
        p = Plugins(repo)
        shutil.rmtree(p.synced / ".claude-plugin")
        (p.synced / "hooks" / "hooks.json").write_text(_hooks("mcp__ops__nope_nomanifest"), encoding="utf-8")
        want = ["matcher-unknown plugin:core@synced PreToolUse mcp__ops__nope_nomanifest"]
        assert repo.keys(ws.live(desktop={})) == want

    def test_a_plugin_with_no_hooks_dir_and_a_stray_file_under_synced(self, repo: Repo, ws: Workstation) -> None:
        p = Plugins(repo)
        shutil.rmtree(p.synced / "hooks")
        (p.base / "synced" / "acct_x" / "notes.txt").write_text("x", encoding="utf-8")
        assert repo.keys(ws.live(desktop={})) == []

    def test_matchers_without_home_skip_plugins(self, repo: Repo, ws: Workstation) -> None:
        Plugins(repo)
        live = dataclasses.replace(ws.live(desktop={}, enabled={"gone@m": True}), home=None)
        assert repo.keys(live) == []


def fake_probe(argv: Sequence[str], cwd: pathlib.Path) -> set[str]:
    """Stands in for an MCP handshake: serves the `--tools=` list, shaped by `extra`/`drop`/`die`."""
    assert cwd.is_dir()
    if not pathlib.Path(argv[0]).exists() and argv[0] != "srv":
        raise FileNotFoundError(2, "No such file or directory", argv[0])
    if "die" in argv:
        raise agents.ProbeFailed(f"exited 3\nboom token {TOKEN}\nline3\nline4\nline5")
    tools = next(a.split("=", 1)[1] for a in argv if a.startswith("--tools=")).split(",")
    tools += ["zz_extra"] if "extra" in argv else []
    return {t for t in tools if not ("drop" in argv and t == "forecast")}


def _agent_cat(*mode: str) -> Json:
    cat = agent_catalog()
    cat["servers"]["weather"]["clients"]["claude_code"]["args"] = ["--tools={agent_tools}", *mode]
    return cat


class TestInstalledAndProbe:
    def _live(self, ws: Workstation, agents_dir: pathlib.Path | None, probe: bool) -> object:
        live = ws.live({"ops": ws.good["ops"]}, {})  # `weather` is agent-scope: in no client config
        return dataclasses.replace(live, agents_dir=agents_dir, probe=fake_probe if probe else None)

    def test_installed_charters_equal_the_render(self, repo: Repo, ws: Workstation) -> None:
        repo.write(cat=_agent_cat())
        agents_dir = repo.home / ".claude" / "agents"
        live = self._live(ws, agents_dir, probe=False)
        assert repo.keys(live) == ["installed-missing alpha", "installed-missing beta"]  # type: ignore[arg-type]
        idx = Index(load_catalog(repo.layout().catalog))
        agents_dir.mkdir(parents=True)
        for nm in ("alpha", "beta"):
            src = (repo.root / "agents" / f"{nm}.md").read_text(encoding="utf-8")
            out = agents.render_charter(idx, src, f"{nm}.md", repo.vars(), DEFAULT_AGENT_MARK)
            (agents_dir / f"{nm}.md").write_text(out, encoding="utf-8")
        assert repo.keys(live) == []  # type: ignore[arg-type]
        raw = (repo.root / "agents" / "beta.md").read_text(encoding="utf-8")
        (agents_dir / "beta.md").write_text(raw, encoding="utf-8")
        assert repo.keys(live) == ["installed-drift beta"]  # type: ignore[arg-type]
        assert not repo.found(live)[0].message.endswith(")")  # type: ignore[arg-type]
        toml = repo.root / "mcp-catalog.toml"
        toml.write_text(
            'install_hint = "scripts/install-agents"\n' + toml.read_text(encoding="utf-8"), encoding="utf-8"
        )
        (agents_dir / "alpha.md").unlink()
        msgs = [f.message for f in repo.found(live)]  # type: ignore[arg-type]
        assert len(msgs) == 2
        assert all(m.endswith(" (scripts/install-agents)") for m in msgs)

    @pytest.mark.parametrize(
        ("mode", "want"),
        [
            ((), []),
            (("extra",), ["probe-extra beta weather/zz_extra"]),
            (("drop",), ["probe-missing beta weather/forecast"]),
        ],
    )
    def test_the_inline_server_serves_exactly_the_profile(
        self, repo: Repo, ws: Workstation, mode: tuple[str, ...], want: list[str]
    ) -> None:
        repo.write(cat=_agent_cat(*mode))
        assert repo.keys(self._live(ws, None, probe=True)) == want  # type: ignore[arg-type]

    def test_an_unfiltered_server_may_serve_more(self, repo: Repo, ws: Workstation) -> None:
        cat = _agent_cat("extra", "--tools=forecast")
        cat["servers"]["weather"]["clients"]["claude_code"]["args"].remove("--tools={agent_tools}")
        repo.write(cat=cat)
        assert repo.keys(self._live(ws, None, probe=True)) == []  # type: ignore[arg-type]

    def test_a_server_that_does_not_answer_fires_with_the_token_redacted(self, repo: Repo, ws: Workstation) -> None:
        repo.write(cat=_agent_cat("die"))
        found = repo.found(self._live(ws, None, probe=True))  # type: ignore[arg-type]
        assert [f.key for f in found] == ["probe-failed beta weather"]
        assert TOKEN[:8] not in found[0].message
        assert "[REDACTED]" in found[0].message
        assert "line5" not in found[0].message  # four lines at most

    def test_a_missing_program_fires_and_the_runs_other_findings_survive(self, repo: Repo, ws: Workstation) -> None:
        cat = _agent_cat()
        cat["servers"]["weather"]["clients"]["claude_code"]["command"] = (repo.root / "no-such-venv" / "py").as_posix()
        repo.write(cat=cat)
        found = repo.found(self._live(ws, repo.home / ".claude" / "agents", probe=True))  # type: ignore[arg-type]
        got = {f.key: f.message for f in found}
        assert sorted(got) == ["installed-missing alpha", "installed-missing beta", "probe-failed beta weather"]
        assert "no-such-venv" in got["probe-failed beta weather"]

    def test_an_http_inline_server_is_not_probed(self, repo: Repo, ws: Workstation) -> None:
        cat = agent_catalog()
        cat["servers"]["weather"]["clients"] = {"claude_code": {"type": "http", "url": "https://w.example.com/mcp"}}
        repo.write(cat=cat)
        assert repo.keys(self._live(ws, None, probe=True)) == []  # type: ignore[arg-type]
        notes: list[str] = []
        assert run.run(repo.layout(), self._live(ws, None, probe=True), repo.vars(), notes=notes) == []  # type: ignore[arg-type]
        assert notes == ["probe: skipped beta/weather (http: only stdio inline servers are started)"]

    def test_no_probe_is_said_never_silent(self, repo: Repo, ws: Workstation) -> None:
        repo.write(cat=_agent_cat())
        notes: list[str] = []
        run.run(repo.layout(), self._live(ws, None, probe=False), repo.vars(), notes=notes)  # type: ignore[arg-type]
        assert notes == [run.PROBE_NOT_RUN]
        notes.clear()
        run.run(repo.layout(), self._live(ws, None, probe=True), repo.vars(), notes=notes)  # type: ignore[arg-type]
        assert notes == []
