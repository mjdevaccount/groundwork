"""content.schema.json -- the editor's copy of the `content.yaml` model, and the check it is current.

`model_json_schema()` of the SAME model the boot validates with (`model.build` over the registered
kinds), so the editor (`# yaml-language-server: $schema=./content.schema.json`, the header
content.yaml carries) and the boot can never disagree on a field. A domain commits the rendered
file, so a model or kind change is a reviewable diff in the change that causes it; the domain's
tests pin it and its write step regenerates it.
"""

from __future__ import annotations

import json
from typing import Any

from content_data.registry import plugins as _plugins
from content_data.registry.model import SourceBase, build

DIALECT = "https://json-schema.org/draft/2020-12/schema"
HEADER = "# yaml-language-server: $schema=./content.schema.json"


def schema(found: _plugins.Plugins, base: type[SourceBase]) -> dict[str, Any]:
    """The JSON schema of `content.yaml` over the loaded kinds and the domain's source model."""
    body = build(found.kinds, base=base).model_json_schema()
    return {"$schema": DIALECT, **body}


def render(found: _plugins.Plugins, base: type[SourceBase]) -> str:
    return json.dumps(schema(found, base), indent=2, ensure_ascii=False) + "\n"
