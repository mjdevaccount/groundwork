"""The fixture policy, its cases and a sender registry: the package ships none of them, so every
policy / publishers / CLI test runs against these files, passed by path or through the env var."""

from __future__ import annotations

from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures"
POLICY = FIXTURES / "notify-policy.json"
CASES = FIXTURES / "notify-policy.cases.json"
PUBLISHERS = FIXTURES / "notify-publishers.json"
