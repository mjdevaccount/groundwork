"""Where a repository keeps its catalog, charters and hooks: `mcp-catalog.toml` at the repo root.

```toml
catalog = "catalog/catalog.yaml"          # required
baseline = "catalog/baseline.txt"         # optional: no baseline = nothing is held
charters = "agents/MANIFEST.json"         # optional: {"charters": ["x.md", ...]} beside the charters
hooks = ["hooks/*.py"]                    # optional: files whose literal mcp__ names are checked
agent_mark = "# mcpServers: rendered ..." # optional: the line that opens a rendered block
install_hint = "scripts/install-agents"   # optional: named in an installed-charter finding

[vars]                                    # launch placeholders, expanded against the built-ins
tools_root = "{repo_root}"

[vars_from_file]                          # a placeholder whose value is a file's first line,
current_build = "{repo_root}/build/current.txt"   # read only when a launch names it
```

Built-in placeholders: `{repo_root}` (the main checkout, also from a linked worktree), `{repos_root}`
(its parent) and `{home}`. A placeholder with no value, or a value file that cannot be read, is
`Blind`: a launch is never rendered with a hole in it.
"""

from __future__ import annotations

import dataclasses
import pathlib
import re
import subprocess
import tomllib
from typing import Any

from mcp_catalog.errors import Blind

#: The file a repository describes its layout in.
LAYOUT_FILE = "mcp-catalog.toml"
#: The default first line of a rendered `mcpServers:` block in an installed charter.
DEFAULT_AGENT_MARK = "# mcpServers: RENDERED from the MCP catalog (scope: agent) -- edit the catalog, never this block"
PLACEHOLDER = re.compile(r"\{([a-z_]+)\}")


@dataclasses.dataclass(frozen=True)
class Layout:
    """One repository's catalog layout, paths resolved against `root`."""

    root: pathlib.Path
    catalog: pathlib.Path
    baseline: pathlib.Path | None = None
    charters: pathlib.Path | None = None
    hooks: tuple[str, ...] = ()
    agent_mark: str = DEFAULT_AGENT_MARK
    install_hint: str | None = None
    vars: dict[str, str] = dataclasses.field(default_factory=dict[str, str])
    vars_from_file: dict[str, str] = dataclasses.field(default_factory=dict[str, str])

    def rel(self, path: pathlib.Path) -> str:
        """`path` relative to the root, POSIX-style (the root itself when it is outside)."""
        try:
            return path.relative_to(self.root).as_posix()
        except ValueError:
            return path.as_posix()


def _str(data: dict[str, Any], key: str, where: str) -> str | None:
    value = data.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise Blind(f"{where}: `{key}` must be a non-empty string")
    return value


def _table(data: dict[str, Any], key: str, where: str) -> dict[str, str]:
    value = data.get(key) or {}
    if not isinstance(value, dict) or not all(isinstance(v, str) for v in value.values()):
        raise Blind(f"{where}: [{key}] must map names to strings")
    return {str(k): str(v) for k, v in value.items()}


def load_layout(root: pathlib.Path) -> Layout:
    """The layout `root/mcp-catalog.toml` declares. A missing or malformed file is `Blind`."""
    path = root / LAYOUT_FILE
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise Blind(f"cannot read {path}: {exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise Blind(f"{path} does not parse: {exc}") from exc
    catalog = _str(data, "catalog", LAYOUT_FILE)
    if catalog is None:
        raise Blind(f"{LAYOUT_FILE}: `catalog` is required")
    hooks = data.get("hooks") or []
    if not isinstance(hooks, list) or not all(isinstance(h, str) for h in hooks):
        raise Blind(f"{LAYOUT_FILE}: `hooks` must be a list of glob strings")
    baseline, charters = _str(data, "baseline", LAYOUT_FILE), _str(data, "charters", LAYOUT_FILE)
    return Layout(
        root=root,
        catalog=root / catalog,
        baseline=root / baseline if baseline else None,
        charters=root / charters if charters else None,
        hooks=tuple(hooks),
        agent_mark=_str(data, "agent_mark", LAYOUT_FILE) or DEFAULT_AGENT_MARK,
        install_hint=_str(data, "install_hint", LAYOUT_FILE),
        vars=_table(data, "vars", LAYOUT_FILE),
        vars_from_file=_table(data, "vars_from_file", LAYOUT_FILE),
    )


def main_checkout(root: pathlib.Path) -> pathlib.Path:
    """The main checkout `root` belongs to (itself unless it is a linked git worktree)."""
    try:
        common = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--path-format=absolute", "--git-common-dir"],
            capture_output=True,
            text=True,
            timeout=30,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return root
    return pathlib.Path(common).parent


class Vars(dict[str, str]):
    """Placeholder values: plain entries, plus file-backed ones read on first use."""

    def __init__(self, values: dict[str, str], from_file: dict[str, str] | None = None) -> None:
        super().__init__(values)
        self.from_file: dict[str, str] = dict(from_file or {})

    def copy(self) -> Vars:
        """A copy that keeps the file-backed entries."""
        return Vars(dict(self), self.from_file)

    def value(self, key: str) -> str:
        """The value of `{key}`; a file-backed one is read once (utf-8, BOM and whitespace stripped)."""
        if key not in self and key in self.from_file:
            ptr = pathlib.Path(expand(self.from_file[key], self))
            try:
                self[key] = ptr.read_text(encoding="utf-8-sig").strip()
            except OSError as exc:
                raise Blind(f"{{{key}}} needs {ptr}: {exc}") from exc
        if key not in self:
            raise Blind(f"launch placeholder {{{key}}} has no value")
        return self[key]


def expand(value: str, vars_: Vars) -> str:
    """`value` with every `{name}` replaced; a name with no value is `Blind`."""
    return PLACEHOLDER.sub(lambda m: vars_.value(m.group(1)), value)


def layout_vars(layout: Layout, home: pathlib.Path | None = None, overrides: dict[str, str] | None = None) -> Vars:
    """The built-ins, then the layout's `[vars]` (expanded against the built-ins), then `overrides`."""
    repo_root = main_checkout(layout.root)
    base = Vars(
        {
            "repo_root": repo_root.as_posix(),
            "repos_root": repo_root.parent.as_posix(),
            "home": (home or pathlib.Path.home()).as_posix(),
        },
        layout.vars_from_file,
    )
    for key, raw in layout.vars.items():
        base[key] = expand(raw, base)
    base.update(overrides or {})
    return base
