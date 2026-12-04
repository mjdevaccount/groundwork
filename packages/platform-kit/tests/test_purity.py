"""The package is general: what it imports is declared, and nothing in it names a consumer.

Two rules, each read from the files (so a new import or a pasted name fails the moment it is
written, not when a consumer first notices), and each proven to fire:

1. IMPORTS. The core modules import the standard library only; a module behind an extra imports
   only that extra's declared dependencies. Imports between the package's own modules follow the
   same rule (a core module may not reach into an extra's module, at import time or inside a
   function), and `import platform_kit.notify` really loads no third-party module.
2. METADATA. The installed distribution declares exactly `DECLARED`, per extra, and every import
   root the allowlist grants an extra is one that extra installs.

The third rule, NO CONSUMER KNOWLEDGE, is the workspace's: `tests/test_no_consumer_knowledge.py`
at the repository root scans every package with one deny-list.
"""

from __future__ import annotations

import ast
import pathlib
import re
import subprocess
import sys
from importlib.metadata import requires

import platform_kit

SRC = pathlib.Path(platform_kit.__file__).parent
PKG_DIR = pathlib.Path(__file__).resolve().parents[1]

#: what the distribution declares: None = the core requirements, else the extra's name
DECLARED: dict[str | None, set[str]] = {
    None: {"tzdata"},
    "sql": {"sqlalchemy", "primitives-kit"},
    "config": {"pydantic", "pydantic-settings"},
    # opentelemetry-api is a version CAP on fastapi's own dependency (pyproject [service]), not an import
    "service": {"fastapi", "opentelemetry-api", "pydantic", "pydantic-settings", "sqlalchemy", "structlog"},
    "plugins": {"pluggy"},
    "packs": {"pluggy", "pack-contracts"},
    "dlt": {"dlt", "structlog"},
    "alertmanager": {"pyyaml"},
    "daemon": {"tenacity"},
    "windmill": {"pyyaml", "croniter"},
    "http": {"httpx"},
    "auth": {"pyjwt", "httpx"},
    "otel": {
        "opentelemetry-api",
        "opentelemetry-sdk",
        "opentelemetry-exporter-otlp-proto-grpc",
        "opentelemetry-instrumentation-fastapi",
        "opentelemetry-instrumentation-httpx",
        "opentelemetry-instrumentation-sqlalchemy",
        "structlog",
    },
}

#: module path (relative to the package, "/"-separated, no ".py"; a trailing "/" = the subpackage) -> its extra
MODULE_EXTRA: dict[str, str] = {
    "budget": "sql",
    "notify/ledger": "sql",
    "watch/state": "sql",
    "sqlkit/column_watch/reads": "sql",
    "jobs/queue/store": "sql",
    "jobs/queue/journal": "sql",
    "jobs/queue/client": "sql",
    "jobs/queue/worker": "sql",
    "jobs/queue/background": "sql",
    "queue/pgmq": "sql",
    "sqlkit/migrations/ledger_store": "sql",
    "sqlkit/migrations/catalog_store": "sql",
    "config/overrides/store": "config+sql",
    "config/": "config",
    "service/auth/jwks": "auth",
    # under `service/`, so they sit beside it: "a+b" = a module that needs both extras installed
    "service/auth/directory": "service+auth",
    "service/auth/store": "service+sql",
    "service/auth/key_usage": "service+sql",
    "service/": "service",
    "plugins": "plugins",
    "packs": "packs",
    "testing/plugin_conformance": "plugins",
    "lanes/land": "dlt",
    "lanes/destination": "dlt",
    "notify/alertmanager": "alertmanager",
    "notify/ntfy": "http",
    "daemon/loop": "daemon",
    "daemon/wake": "daemon",
    "daemon/publish": "daemon",
    "daemon/contention": "daemon",
    "daemon/gauge_session": "sql",
    "windmill/tree": "windmill",
    "windmill/sql_yaml": "windmill",
    "windmill/cron": "windmill",
    "otel/": "otel",
    "testing/otel": "otel",
    "http/": "http",
}

#: import root -> the distribution that installs it (a declared dependency, or the one that pulls it in)
ROOT_DIST: dict[str, str] = {
    "sqlalchemy": "sqlalchemy",
    "primitives_kit": "primitives-kit",
    "pydantic": "pydantic",
    "pydantic_core": "pydantic",  # pydantic pins it
    "pydantic_settings": "pydantic-settings",
    "fastapi": "fastapi",
    "starlette": "fastapi",  # fastapi pins it
    "structlog": "structlog",
    "pluggy": "pluggy",
    "pack_contracts": "pack-contracts",
    "dlt": "dlt",
    "yaml": "pyyaml",
    "tenacity": "tenacity",
    "httpx": "httpx",
    "jwt": "pyjwt",
    "croniter": "croniter",
    # A namespace root shared by every OpenTelemetry distribution: granted through the API, which
    # each of [otel]'s distributions installs (the metadata test pins the exact set).
    "opentelemetry": "opentelemetry-api",
}

#: shipped Windmill step templates: DATA the package copies into a consumer's tree and never imports
#: (they run inside Windmill, which provides their imports). Every other file is checked.
TEMPLATE_DIR = "windmill/_templates/"

#: core module -> the extra modules it may reach INSIDE A FUNCTION BODY: a stdlib CLI
#: whose one subcommand needs an extra (the CLI turns the missing extra into exit 2, never a pass).
#: A module-level import along one of these edges is still an offence.
#: The check is SYNTACTIC: a function CALLED at module scope is not caught here; the fresh-interpreter
#: probe `_CORE_PROBE` (which imports notify.cli and notify.alertmanager) is what catches that load.
LAZY_EXTRA_EDGES: dict[str, frozenset[str]] = {
    "notify/cli": frozenset({"notify/alertmanager"}),
    "windmill/__main__": frozenset({"windmill/tree"}),
    "windmill/sql": frozenset({"windmill/sql_yaml"}),
}

#: the conformance suite is a test helper: it runs under the consumer's pytest, never in production
TEST_HELPER_ROOTS: dict[str, frozenset[str]] = {"testing/plugin_conformance": frozenset({"pytest"})}

_CORE_PROBE = ["platform_kit", "platform_kit.registry", "platform_kit.stamp", "platform_kit.sqlkit",
               "platform_kit.sqlkit.column_watch",
               "platform_kit.notify", "platform_kit.notify.cli", "platform_kit.notify.alertmanager",
               "platform_kit.watch", "platform_kit.watch.runner",
               "platform_kit.watch.pager", "platform_kit.lanes", "platform_kit.lanes.spec",
               "platform_kit.lanes.gate", "platform_kit.lanes.freshness", "platform_kit.windmill",
               "platform_kit.windmill.client", "platform_kit.windmill.__main__", "platform_kit.jobs",
               "platform_kit.jobs.judge", "platform_kit.testing.jobs",
               "platform_kit.daemon", "platform_kit.daemon.heartbeat", "platform_kit.daemon.requeue",
               "platform_kit.daemon.lock", "platform_kit.daemon.gauges", "platform_kit.io",
               "platform_kit.daemon.gauge_store", "platform_kit.daemon.gauge_publish",
               "platform_kit.daemon.cadence", "platform_kit.daemon.producers", "platform_kit.daemon.loop_lag",
               "platform_kit.windmill.shed", "platform_kit.sqlkit.migrations",
               "platform_kit.sqlkit.migrations.files", "platform_kit.sqlkit.migrations.ledger",
               "platform_kit.sqlkit.migrations.rollback", "platform_kit.sqlkit.migrations.catalog",
               "platform_kit.sqlkit.migrations.policies"]  # fmt: skip


# -- imports ---------------------------------------------------------------------------------------
def _rel(path: pathlib.Path) -> str:
    return path.relative_to(SRC).with_suffix("").as_posix()


def _extra_of(rel: str) -> str | None:
    for prefix, extra in MODULE_EXTRA.items():
        if rel == prefix or (prefix.endswith("/") and rel.startswith(prefix)):
            return extra
    return None


def _module_level(tree: ast.Module) -> list[ast.AST]:
    """Every node outside a function or lambda body: what runs when the module is imported."""
    out: list[ast.AST] = []
    todo: list[ast.AST] = list(tree.body)
    while todo:
        node = todo.pop()
        out.append(node)
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef | ast.Lambda):
            todo.extend(ast.iter_child_nodes(node))
    return out


def _imports(path: pathlib.Path, rel: str, *, module_level: bool = False) -> tuple[set[str], set[str]]:
    """(third-party roots, first-party module paths) imported ANYWHERE in the file, function bodies
    included (`module_level=True`: only what runs at import time). Relative imports resolve against
    the module's package."""
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    pkg = rel.split("/")[:-1]  # a module's package; for `x/__init__` that is `x` itself
    roots: set[str] = set()
    first: set[str] = set()

    def own(parts: list[str]) -> None:
        first.add("/".join(p for p in parts if p) or "__init__")

    for node in _module_level(tree) if module_level else ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top, *rest = alias.name.split(".")
                (own(rest) if top == "platform_kit" else roots.add(top))
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module:
                top, *rest = node.module.split(".")
                if top != "platform_kit":
                    roots.add(top)
                    continue
                base = rest
            elif node.level > 0:
                up = pkg[: len(pkg) - (node.level - 1)] if node.level > 1 else pkg
                base = [*up, *(node.module.split(".") if node.module else [])]
            else:  # pragma: no cover - `from . import` always has a level
                continue
            for alias in node.names:
                cand = [*base, alias.name]
                is_mod = SRC.joinpath(*cand).with_suffix(".py").is_file() or SRC.joinpath(*cand).is_dir()
                own(cand if is_mod else base)
    return roots, first


def _module_extra(target: str) -> str | None:
    if (SRC / target).is_dir():
        return _extra_of(target + "/")
    return _extra_of(target)


def _may_use(source_extra: str | None, target_extra: str | None) -> bool:
    if target_extra is None or target_extra == source_extra:
        return True
    return source_extra is not None and _declared(target_extra) <= _declared(source_extra)


def _declared(extra: str) -> set[str]:
    """The distributions an extra installs; "a+b" (a module needing both) is their union."""
    return set().union(*(DECLARED[e] for e in extra.split("+")))


def _roots_for(rel: str) -> frozenset[str]:
    extra = _extra_of(rel)
    dists = _declared(extra) if extra else set()
    granted = {root for root, dist in ROOT_DIST.items() if dist in dists}
    return frozenset(granted | TEST_HELPER_ROOTS.get(rel, frozenset()))


def _import_offences(path: pathlib.Path, rel: str | None = None) -> set[str]:
    rel = rel or _rel(path)
    roots, first = _imports(path, rel)
    allowed = set(sys.stdlib_module_names) | {"__future__"} | _roots_for(rel)
    bad = {f"{rel}: imports {r}" for r in roots if r not in allowed}
    src_extra = _extra_of(rel)
    lazy = LAZY_EXTRA_EDGES.get(rel, frozenset())
    bad |= {f"{rel}: reaches into {t} ([{_module_extra(t)}])" for t in first
            if not _may_use(src_extra, _module_extra(t)) and t not in lazy}  # fmt: skip
    eager = _imports(path, rel, module_level=True)[1] & lazy
    bad |= {f"{rel}: imports {t} ([{_module_extra(t)}]) at import time; only a function may" for t in eager}
    return bad


def _loaded_third_party(modules: list[str]) -> list[str]:
    """In a FRESH interpreter, import `modules` and return the third-party roots that got loaded."""
    probe = (
        f"import importlib, sys\nfor m in {modules!r}: importlib.import_module(m)\n"
        f"print(' '.join(sorted({{m.split('.')[0] for m in sys.modules}} & set({sorted(ROOT_DIST)!r}))))\n"
    )
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True, check=True).stdout
    return out.split()


def test_every_import_is_stdlib_or_its_extras_declared_dependency() -> None:
    files = sorted(p for p in SRC.rglob("*.py") if not _rel(p).startswith(TEMPLATE_DIR))
    assert len(files) > 20, f"no source found under {SRC}"
    offenders = set().union(*(_import_offences(p) for p in files))
    assert not offenders, sorted(offenders)


def test_the_core_planes_load_no_third_party_module() -> None:
    assert _loaded_third_party(_CORE_PROBE) == []


def test_the_import_checks_fire(tmp_path: pathlib.Path) -> None:
    """Must-fire, each way: a third-party import in a core module, a core module reaching into an
    extra's module (at import time, relatively, and inside a function body), and the fresh-interpreter
    probe seeing an extra's library load. The allowed shapes pass."""
    bad = tmp_path / "stamp.py"
    bad.write_text(
        "import httpx\nfrom platform_kit.budget import PgWindowBudget\n"
        "def f():\n    from .service import db\n    from . import sqlkit\n",
        encoding="utf-8",
    )
    roots, first = _imports(bad, "stamp")
    assert roots == {"httpx"} and first == {"budget", "service/db", "sqlkit"}
    assert not _may_use(None, _module_extra("budget")) and not _may_use(None, _module_extra("service/db"))
    assert _may_use(None, _module_extra("sqlkit")) and _may_use("service", _module_extra("sqlkit"))
    assert not _may_use("service", "sql")  # service does not install primitives-kit
    # an "a+b" module needs BOTH: neither half alone may import it, the union may
    assert not _may_use("service", _module_extra("service/auth/store"))
    assert not _may_use("sql", _module_extra("service/auth/store"))
    assert not _may_use("service", _module_extra("service/auth/directory"))
    assert _may_use("service+sql", _module_extra("service/auth/store"))
    assert "sqlalchemy" not in _roots_for("registry") and "sqlalchemy" in _roots_for("service/db")
    assert "pytest" in _roots_for("testing/plugin_conformance") and "pytest" not in _roots_for("plugins")
    # notify.ledger, not budget: an [sql] module that loads without primitives-kit, so this check
    # also runs on the 3.11 leg (where the first-party siblings, at >=3.12, are not installed).
    assert "sqlalchemy" in _loaded_third_party(["platform_kit.notify.ledger"])


def test_a_lazy_extra_edge_is_allowed_only_inside_a_function(tmp_path: pathlib.Path) -> None:
    """Must-fire both ways for `LAZY_EXTRA_EDGES`: the CLI may reach the extra's module inside a
    function, an import-time reach along the same edge is an offence, and the edge grants nothing
    else (a function-body reach into another extra's module still fails)."""
    cli = SRC / "notify" / "cli.py"
    assert "notify/alertmanager" in _imports(cli, "notify/cli")[1], "the CLI no longer reaches the extra"
    assert "notify/alertmanager" not in _imports(cli, "notify/cli", module_level=True)[1]
    assert not _import_offences(cli)
    eager = tmp_path / "notify" / "cli.py"
    eager.parent.mkdir()
    eager.write_text("from .alertmanager import am_night_findings\n", encoding="utf-8")
    assert _imports(eager, "notify/cli", module_level=True)[1] == {"notify/alertmanager"}
    assert _import_offences(eager, "notify/cli") == {
        "notify/cli: imports notify/alertmanager ([alertmanager]) at import time; only a function may"
    }
    other = tmp_path / "other.py"
    other.write_text("def f():\n    from .ledger import SqlLedger\ng = lambda: 1\n", encoding="utf-8")
    assert _imports(other, "notify/cli", module_level=True) == (set(), set())
    assert _import_offences(other, "notify/cli") == {"notify/cli: reaches into notify/ledger ([sql])"}


# -- metadata --------------------------------------------------------------------------------------
def test_the_distribution_declares_exactly_these_dependencies() -> None:
    got: dict[str | None, set[str]] = {}
    for req in requires("platform-kit") or []:
        name = re.split(r"[\s;<>=!~\[]", req, maxsplit=1)[0].lower()
        extra = re.search(r"extra\s*==\s*['\"]([^'\"]+)['\"]", req)
        got.setdefault(extra.group(1) if extra else None, set()).add(name)
    assert got == DECLARED, got


def test_every_granted_root_is_installed_by_its_extra() -> None:
    assert {e for v in MODULE_EXTRA.values() for e in v.split("+")} <= {k for k in DECLARED if k}
    assert set(ROOT_DIST.values()) <= set().union(*DECLARED.values())
