"""A fixture repository the checks run over, and the workstation a live run reads.

`Repo.write()` with no arguments is a CLEAN repository: a catalog of three servers (an owned C#
`ops` server, an upstream http `weather` server, a claude.ai connector `notes`), two charters whose
`tools:` match the catalog's profiles, hook files that name only live tools, and C# sources that
serve exactly the catalog's tools. Each test breaks one thing and asserts the one finding.
"""

from __future__ import annotations

import copy
import json
from typing import TYPE_CHECKING, Any

import yaml

from mcp_catalog import run
from mcp_catalog.layout import Layout, Vars, load_layout

if TYPE_CHECKING:
    import pathlib

    from mcp_catalog.catalog import Json
    from mcp_catalog.errors import Finding

#: A made-up claude.ai connector id: sessions see its tools as `mcp__<id>__<tool>`.
CONNECTOR = "00000000-0000-4000-8000-000000000001"
NOTES_REF = f"mcp__{CONNECTOR}__search-pages"
ALPHA = "mcp__ops__ops_run_cmd"
BETA = f"mcp__weather__forecast, {NOTES_REF}"

LAYOUT_TOML = """catalog = "catalog/catalog.yaml"
baseline = "catalog/baseline.txt"
charters = "agents/MANIFEST.json"
hooks = ["hooks/*.py", "scripts/*.ps1"]

[vars_from_file]
live_dll = "{repo_root}/build/live/current.txt"
"""

OPS_CS = (
    "[McpServerToolType]\npublic sealed class OpsTools {\n"
    '  [McpServerTool, Description("x")]\n  public async Task<string> OpsRunCmd(string c) => c;\n'
    '  [McpServerTool(Name = "ops_get_health"), Description("y")]\n  public string Whatever() => "";\n'
)
MISC_CS = (
    '[McpServerToolType]\npublic static class M {\n  [McpServerTool, Description("h")]\n'
    '  public static string MiscSayHi() => "hi";\n}\n'
)


def base_catalog() -> Json:
    """The clean catalog (a fresh deep copy each call)."""
    return copy.deepcopy(
        {
            "version": 1,
            "servers": {
                "ops": {
                    "description": "d",
                    "owner_repo": "tools",
                    "owned": True,
                    "scope": "user",
                    "source": {"kind": "csharp", "path": "Servers"},
                    "clients": {
                        "claude_code": {
                            "type": "stdio",
                            "command": "dotnet",
                            "args": ["{repo_root}/gw.dll"],
                            "env": ["KEY_A"],
                            "env_optional": ["KEY_B"],
                        }
                    },
                    "tools": {
                        "ops_run_cmd": {
                            "tier": "core",
                            "toolset": "ops",
                            "read_only": False,
                            "destructive": True,
                            "profiles": ["alpha"],
                            "renamed_from": ["old_exec"],
                        },
                        "ops_get_health": {"tier": "core", "toolset": "ops", "read_only": True},
                        "misc_say_hi": {"tier": "parked", "toolset": "misc", "read_only": True},
                    },
                },
                "weather": {
                    "description": "d",
                    "owner_repo": "upstream",
                    "owned": False,
                    "scope": "user",
                    "clients": {
                        "claude_code": {"type": "http", "url": "https://weather.example.com/mcp", "headers": ["H1"]}
                    },
                    "tools": {"forecast": {"tier": "core", "profiles": ["beta"]}},
                },
                "notes": {
                    "description": "d",
                    "owner_repo": "upstream",
                    "owned": False,
                    "scope": "connector",
                    "connector_id": CONNECTOR,
                    "inventory": "referenced",
                    "tools": {"search-pages": {"tier": "core", "profiles": ["beta"]}},
                },
            },
        }
    )


class Repo:
    """A fixture repository under `root`, with `home/` and `repos/` beside its files."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.home = root / "home"
        self.repos = root / "repos"
        for d in ("catalog", "agents", "hooks", "scripts", "Servers/Servers.Ops", "Servers/Servers.Misc"):
            (root / d).mkdir(parents=True, exist_ok=True)
        self.home.mkdir(exist_ok=True)
        self.repos.mkdir(exist_ok=True)
        (root / "mcp-catalog.toml").write_text(LAYOUT_TOML, encoding="utf-8")

    def write(
        self,
        cat: Json | None = None,
        alpha: str = ALPHA,
        beta: str = BETA,
        hook: str = "X = 'mcp__ops__ops_run_cmd'\n",
        cs_extra: str = "",
        baseline: list[str] | None = None,
    ) -> None:
        """(Re)write every repository file; `baseline=None` deletes the baseline."""
        self.write_catalog(cat if cat is not None else base_catalog())
        agents = self.root / "agents"
        (agents / "MANIFEST.json").write_text(json.dumps({"charters": ["alpha.md", "beta.md"]}), encoding="utf-8")
        (agents / "alpha.md").write_text(f"---\nname: alpha\ntools: Bash, Read, {alpha}\n---\nbody\n", encoding="utf-8")
        (agents / "beta.md").write_text(f"---\nname: beta\ntools: Read, {beta}\n---\n", encoding="utf-8")
        (self.root / "hooks" / "g.py").write_text(hook, encoding="utf-8")
        (self.root / "scripts" / "register.ps1").write_text(
            '$m = "Bash|mcp__ops__ops_run_cmd|Write"\n', encoding="utf-8"
        )
        (self.root / "Servers" / "Servers.Ops" / "OpsTools.cs").write_text(OPS_CS + cs_extra + "}\n", encoding="utf-8")
        (self.root / "Servers" / "Servers.Misc" / "M.cs").write_text(MISC_CS, encoding="utf-8")
        bp = self.root / "catalog" / "baseline.txt"
        if baseline is None:
            bp.unlink(missing_ok=True)
        else:
            bp.write_text("# h\n" + "".join(f"{k}\n" for k in baseline), encoding="utf-8")

    def write_catalog(self, cat: Json) -> None:
        """Only the catalog file."""
        (self.root / "catalog" / "catalog.yaml").write_text(yaml.safe_dump(cat, sort_keys=False), encoding="utf-8")

    @property
    def baseline(self) -> pathlib.Path:
        """The layout's baseline file."""
        return self.root / "catalog" / "baseline.txt"

    def layout(self) -> Layout:
        """The layout the repository's `mcp-catalog.toml` declares."""
        return load_layout(self.root)

    def vars(self) -> Vars:
        """Placeholder values pinned to the fixture (never the real home or checkout)."""
        base = {"repo_root": self.root.as_posix(), "repos_root": self.repos.as_posix(), "home": self.home.as_posix()}
        return Vars(base, self.layout().vars_from_file)

    def found(self, live: run.Live | None = None) -> list[Finding]:
        """Every finding of a run."""
        return run.run(self.layout(), live, self.vars())

    def keys(self, live: run.Live | None = None) -> list[str]:
        """The sorted finding keys of a run."""
        return sorted(f.key for f in self.found(live))

    def check(self, live: run.Live | None = None, **opts: Any) -> tuple[int, list[str]]:
        """`run.check` with the baseline options in `opts`: (exit code, printed lines)."""
        lines: list[str] = []
        rc = run.check(self.layout(), live, run.CheckOptions(**opts), vars_=self.vars(), out=lines.append)
        return rc, lines
