"""Where a FastAPI route is MOUNTED, read from source: one copy of the prefix join.

A route's served path is every prefix above it: its own `APIRouter(prefix=...)`, plus each
router-to-router `include_router(child, prefix=...)` that mounts it, plus the parent router's own
mounted prefix, recursively. FastAPI composes them at import; a gate that reads source without
importing the service has to compose them the same way, or it judges a route on a path nothing
serves. The two ways that went wrong before this was one function: a per-module reader went blind
to every route under a prefixed router, and a reader that compared only a route's last segment
passed a route whose full path differed.

Pure and standard library only: the caller parses, this takes `{relative path: ast.Module}`, where
a module's dotted name maps to its path by `a.b.c` -> `a/b/c.py` (the caller's source root).

Anything it cannot place RAISES `PrefixNotStatic`, never guesses "": a non-literal prefix, an
include whose child it cannot resolve when that include would move paths, a router mounted at two
different prefixes, an include cycle, and an include on a router built inside a function. A
receiver may be a module-level router in the same module or one imported from another module.
`include_router` on anything else (the application object) mounts at the root, so with no
`prefix=` it moves nothing and is skipped.

    trees = {rel: ast.parse(src) for rel, src in sources.items()}
    prefixes(trees)["app/routes/jobs.py"]["router"]   # -> "/admin/run"
"""

from __future__ import annotations

import ast
from collections.abc import Mapping

__all__ = ["Key", "PrefixNotStatic", "prefixes", "router_prefixes"]

#: (relative module path, router variable name): one router, placed.
Key = tuple[str, str]


class PrefixNotStatic(ValueError):
    """A router's mounted prefix cannot be read from source."""


def _is_router_call(node: ast.AST) -> bool:
    if not isinstance(node, ast.Call):
        return False
    fn = node.func
    return getattr(fn, "id", None) == "APIRouter" or getattr(fn, "attr", None) == "APIRouter"


def _literal(node: ast.expr, what: str, where: str, line: int) -> str:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    raise PrefixNotStatic(
        f"{where}:{line}: {what}(prefix=...) is not a string literal, "
        "so the routes under it cannot be placed from source"
    )


def router_prefixes(tree: ast.Module, where: str = "<module>") -> dict[str, str]:
    """`name -> own prefix` for every module-level `<name> = APIRouter(prefix=...)` ("" when none).

    Raises:
        PrefixNotStatic: an own prefix that is not a string literal.
    """
    out: dict[str, str] = {}
    for node in tree.body:
        if not isinstance(node, ast.Assign) or not _is_router_call(node.value):
            continue
        assert isinstance(node.value, ast.Call)
        prefix = ""
        for kw in node.value.keywords:
            if kw.arg == "prefix":
                prefix = _literal(kw.value, "APIRouter", where, node.lineno)
        out.update({t.id: prefix for t in node.targets if isinstance(t, ast.Name)})
    return out


def _imports(tree: ast.Module) -> dict[str, str]:
    """local name -> dotted target: `from a.b import c as d` -> d: "a.b.c"; `import a.b as m` -> m: "a.b"."""
    out: dict[str, str] = {}
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.update({(a.asname or a.name): f"{node.module}.{a.name}" for a in node.names})
        elif isinstance(node, ast.Import):
            out.update({a.asname: a.name for a in node.names if a.asname})
    return out


def _module_rel(dotted: str) -> str:
    return dotted.replace(".", "/") + ".py"


def _child(expr: ast.expr | None, rel: str, local: Mapping[str, str], imports: Mapping[str, str]) -> Key | None:
    """The (module, name) an include_router argument names, or None when it is not a plain name."""
    if isinstance(expr, ast.Name):
        if expr.id in local:
            return rel, expr.id
        if expr.id in imports:  # from pkg.routes.x import router as y
            mod, _, name = imports[expr.id].rpartition(".")
            return _module_rel(mod), name
    if isinstance(expr, ast.Attribute) and isinstance(expr.value, ast.Name) and expr.value.id in imports:
        return _module_rel(imports[expr.value.id]), expr.attr  # from pkg.routes import x; x.router
    return None


def _function_local_routers(tree: ast.Module, own: Mapping[str, str]) -> set[str]:
    """Names bound to an APIRouter(...) anywhere BUT module level: a receiver this cannot place."""
    return {
        tg.id
        for n in ast.walk(tree)
        if isinstance(n, ast.Assign) and _is_router_call(n.value)
        for tg in n.targets
        if isinstance(tg, ast.Name)
    } - set(own)


def prefixes(trees: Mapping[str, ast.Module]) -> dict[str, dict[str, str]]:
    """rel -> {router name: FULL served prefix} for every module-level APIRouter in `trees`.

    Raises:
        PrefixNotStatic: a router whose mount cannot be placed (see the module docstring).
    """
    own = {rel: router_prefixes(t, rel) for rel, t in trees.items()}
    local_routers = {rel: _function_local_routers(t, own[rel]) for rel, t in trees.items()}
    parent_of: dict[Key, tuple[Key | None, str, str]] = {}  # child -> (parent, include prefix, site)
    for rel, tree in trees.items():
        imports = _imports(tree)
        for call in ast.walk(tree):
            if not (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "include_router"
            ):
                continue
            site = f"{rel}:{call.lineno}"
            recv = call.func.value
            parent = _child(recv, rel, own[rel], imports)  # a local OR imported module-level router
            if parent is not None and parent[1] not in own.get(parent[0], {}):
                parent = None
            if parent is None and isinstance(recv, ast.Name) and recv.id in local_routers[rel]:
                raise PrefixNotStatic(
                    f"{site}: include_router on {recv.id}, an APIRouter built inside a function -- "
                    "its mount cannot be placed"
                )
            inc = next(
                (_literal(k.value, "include_router", rel, call.lineno) for k in call.keywords if k.arg == "prefix"),
                "",
            )
            arg = call.args[0] if call.args else next((k.value for k in call.keywords if k.arg == "router"), None)
            child = _child(arg, rel, own[rel], imports)
            if parent is None and not inc:
                continue  # app.include_router(r): mounts at the root
            if child is None or child[1] not in own.get(child[0], {}):
                shown = ast.unparse(arg) if arg is not None else "?"
                raise PrefixNotStatic(
                    f"{site}: include_router mounts a router this cannot resolve ({shown}), "
                    "so its routes cannot be placed"
                )
            if child in parent_of and parent_of[child][:2] != (parent, inc):
                raise PrefixNotStatic(
                    f"{site}: {child[0]}:{child[1]} is mounted at two prefixes (also {parent_of[child][2]})"
                )
            parent_of[child] = (parent, inc, site)

    def full(key: Key, seen: frozenset[Key] = frozenset()) -> str:
        if key in seen:
            raise PrefixNotStatic(f"{key[0]}:{key[1]}: include_router cycle")
        mount = ""
        if key in parent_of:
            parent, inc, _site = parent_of[key]
            mount = (full(parent, seen | {key}) if parent else "") + inc
        return mount + own[key[0]][key[1]]

    return {rel: {name: full((rel, name)) for name in names} for rel, names in own.items()}
