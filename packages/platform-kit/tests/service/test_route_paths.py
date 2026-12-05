"""route_paths: a router's SERVED prefix, joined from source the way FastAPI joins it at import.

Each case is a shape a real service has or a reader once got wrong: an own APIRouter prefix, a
router-to-router include, an include prefix, nesting two deep, the application's root-level loop,
and every input that must RAISE instead of guessing "". The last test proves the join against
FastAPI itself: the same sources, imported, must serve the paths this reads."""

from __future__ import annotations

import ast
import sys
import textwrap
from typing import TYPE_CHECKING

import pytest

from platform_kit.service import route_paths as rp

if TYPE_CHECKING:
    from pathlib import Path


def _p(**mods: str) -> dict[str, dict[str, str]]:
    return rp.prefixes({f"app/routes/{k}.py": ast.parse(v) for k, v in mods.items()})


def test_own_prefix_and_none() -> None:
    got = _p(a='router = APIRouter(prefix="/admin/run")', b="router = fastapi.APIRouter()")
    assert got == {"app/routes/a.py": {"router": "/admin/run"}, "app/routes/b.py": {"router": ""}}


def test_router_prefixes_reads_one_module_alone() -> None:
    tree = ast.parse('router = APIRouter(prefix="/x")\nother = APIRouter()\nnot_a_router = dict(prefix="/y")')
    assert rp.router_prefixes(tree) == {"router": "/x", "other": ""}


def test_include_composes_parent_full_prefix_include_prefix_and_own() -> None:
    got = _p(
        child='router = APIRouter(prefix="/c")',
        parent=(
            "from app.routes.child import router as kid\n"
            'router = APIRouter(prefix="/p")\nrouter.include_router(kid, prefix="/i")'
        ),
    )
    assert got["app/routes/child.py"] == {"router": "/p/i/c"}
    assert got["app/routes/parent.py"] == {"router": "/p"}


def test_nesting_two_deep_and_module_attribute_form() -> None:
    got = _p(
        leaf='router = APIRouter(prefix="/leaf")',
        mid=('from app.routes import leaf\nrouter = APIRouter(prefix="/mid")\nrouter.include_router(leaf.router)'),
        top=(
            'from app.routes.mid import router as m\nrouter = APIRouter(prefix="/top")\nrouter.include_router(router=m)'
        ),
    )
    assert got["app/routes/leaf.py"] == {"router": "/top/mid/leaf"}


def test_same_module_include() -> None:
    got = _p(one='inner = APIRouter(prefix="/in")\nrouter = APIRouter(prefix="/out")\nrouter.include_router(inner)')
    assert got["app/routes/one.py"] == {"inner": "/out/in", "router": "/out"}


def test_an_imported_receiver_mounts_its_child() -> None:
    """`from x import router as n; n.include_router(child)` is a mount under n, not the root."""
    got = _p(
        parent='router = APIRouter(prefix="/p")',
        child='router = APIRouter(prefix="/c")',
        wiring=(
            "from app.routes.parent import router as n\nfrom app.routes.child import router as kid\n"
            "n.include_router(kid)"
        ),
    )
    assert got["app/routes/child.py"] == {"router": "/p/c"}


def test_app_root_include_without_prefix_moves_nothing() -> None:
    """`for r in (...): app.include_router(r)`: an unresolvable child, mounted at the root."""
    got = _p(main="for r in (a, b):\n    app.include_router(r)", a='router = APIRouter(prefix="/x")')
    assert got["app/routes/a.py"] == {"router": "/x"}


def test_app_include_with_prefix_is_composed() -> None:
    got = _p(
        main='from app.routes.a import router as a\napp.include_router(a, prefix="/v1")',
        a='router = APIRouter(prefix="/x")',
    )
    assert got["app/routes/a.py"] == {"router": "/v1/x"}


def test_non_router_assignments_and_other_keywords_are_ignored() -> None:
    got = _p(a='x = 1\nrouter = APIRouter(tags=["t"], prefix="/a", deprecated=False)')
    assert got == {"app/routes/a.py": {"router": "/a"}}


def test_a_plain_module_import_alias_resolves_the_child() -> None:
    got = _p(
        kid='router = APIRouter(prefix="/k")',
        p='import app.routes.kid as kmod\nrouter = APIRouter(prefix="/p")\nrouter.include_router(kmod.router)',
    )
    assert got["app/routes/kid.py"] == {"router": "/p/k"}


def test_an_imported_receiver_that_is_not_a_router_mounts_at_the_root() -> None:
    """`api.include_router(r, prefix=)` where `api` is imported but no module-level APIRouter: the root."""
    got = _p(
        kid='router = APIRouter(prefix="/k")',
        main=(
            "from app.routes.factory import api\nfrom app.routes.kid import router as k\n"
            'api.include_router(k, prefix="/v2")'
        ),
    )
    assert got["app/routes/kid.py"] == {"router": "/v2/k"}


def test_the_same_mount_twice_is_one_mount() -> None:
    got = _p(
        kid='router = APIRouter(prefix="/k")',
        p=(
            'from app.routes.kid import router as k\nrouter = APIRouter(prefix="/p")\n'
            "router.include_router(k)\nrouter.include_router(k)"
        ),
    )
    assert got["app/routes/kid.py"] == {"router": "/p/k"}


@pytest.mark.parametrize(
    "mods",
    [
        {"a": "router = APIRouter(prefix=PREFIX)"},
        {"a": "router = APIRouter()\nrouter.include_router(make(), prefix='/x')"},
        {"a": "router = APIRouter()\nrouter.include_router(make())"},
        {"a": "router = APIRouter()\nfrom app.routes.b import router as b\nrouter.include_router(b, prefix=P)"},
        {"a": "from app.routes.gone import router as g\napp.include_router(g, prefix='/x')"},
        {
            "a": "router = APIRouter()\nother = APIRouter(prefix='/o')\nkid = APIRouter()\n"
            "router.include_router(kid)\nother.include_router(kid)"
        },
        {"a": "x = APIRouter()\ny = APIRouter()\nx.include_router(y)\ny.include_router(x)"},
        {"a": "kid = APIRouter()\ndef make():\n    r = APIRouter(prefix='/x')\n    r.include_router(kid)"},
        {"a": "router = APIRouter()\nrouter.include_router()"},
    ],
    ids=[
        "non_literal_own",
        "unresolved_with_prefix",
        "unresolved_under_router",
        "non_literal_include",
        "child_module_absent",
        "mounted_twice",
        "cycle",
        "function_local_receiver",
        "no_child_argument",
    ],
)
def test_what_it_cannot_place_raises(mods: dict[str, str]) -> None:
    with pytest.raises(rp.PrefixNotStatic):
        _p(**mods)


def test_prefix_not_static_is_a_value_error_naming_the_site() -> None:
    with pytest.raises(ValueError, match=r"app/routes/a\.py:1: APIRouter\(prefix=\.\.\.\)"):
        _p(a="router = APIRouter(prefix=PREFIX)")


_PKG = {
    "leaf": (
        'from fastapi import APIRouter\nrouter = APIRouter(prefix="/leaf")\n'
        'def x(): ...\nrouter.add_api_route("/x", x)\n'
    ),
    "mid": (
        "from fastapi import APIRouter\nfrom rpk_app.routes import leaf\n"
        'router = APIRouter(prefix="/mid")\nrouter.include_router(leaf.router, prefix="/inc")\n'
        'def y(): ...\nrouter.add_api_route("/y", y)\n'
    ),
    "top": (
        "from fastapi import APIRouter\nfrom rpk_app.routes.mid import router as m\n"
        'router = APIRouter(prefix="/top")\nrouter.include_router(router=m)\n'
    ),
    "main": (
        "from fastapi import FastAPI\nfrom rpk_app.routes import top\n"
        'app = FastAPI()\napp.include_router(top.router, prefix="/v1")\n'
    ),
}


def test_must_fire_the_join_matches_what_fastapi_serves(tmp_path: Path) -> None:
    """The same sources, IMPORTED: every route FastAPI serves starts with the prefix this read for
    its router. A join that dropped one level (the last-segment reader's bug) fails here."""
    pytest.importorskip("fastapi")
    pkg = tmp_path / "rpk_app" / "routes"
    pkg.mkdir(parents=True)
    (tmp_path / "rpk_app" / "__init__.py").write_text("")
    (pkg / "__init__.py").write_text("")
    for name, src in _PKG.items():
        (pkg / f"{name}.py").write_text(textwrap.dedent(src))
    trees = {f"rpk_app/routes/{n}.py": ast.parse(s) for n, s in _PKG.items()}
    got = rp.prefixes(trees)
    assert got["rpk_app/routes/leaf.py"]["router"] == "/v1/top/mid/inc/leaf"
    assert got["rpk_app/routes/mid.py"]["router"] == "/v1/top/mid"

    sys.path.insert(0, str(tmp_path))
    try:
        from rpk_app.routes.main import app  # type: ignore[import-not-found]

        served = sorted(app.openapi()["paths"])  # the composed paths, whatever routes FastAPI keeps lazy
    finally:
        sys.path.remove(str(tmp_path))
        for mod in [m for m in sys.modules if m == "rpk_app" or m.startswith("rpk_app.")]:
            del sys.modules[mod]
    assert served == [got["rpk_app/routes/leaf.py"]["router"] + "/x", got["rpk_app/routes/mid.py"]["router"] + "/y"]
