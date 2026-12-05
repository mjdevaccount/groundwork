from __future__ import annotations

from typing import TYPE_CHECKING

import pytest

from host_kit import vendor

if TYPE_CHECKING:
    from pathlib import Path

ENV_VAR = "APP_ENV_FILE"


def _config(tmp: Path, body: str) -> Path:
    p = tmp / "host-kit.toml"
    p.write_text(body, encoding="utf-8")
    return p


TOK = 'tokens = { HOST_KIT_ENV_FILE = "A_ENV" }'


def _two(a: str, b: str) -> str:
    nl = chr(10)
    one = "[[vendor]]" + nl + 'dest = "DEST"' + nl + 'files = ["lib-env.sh"]' + nl + TOK + nl
    return 'pin = "1"' + nl + one.replace("DEST", a) + one.replace("DEST", b)


GOOD = f"""pin = "9.9.9"

[[vendor]]
dest = "scripts"
files = ["lib_env.py", "lib-env.sh"]
tokens = {{ HOST_KIT_ENV_FILE = "{ENV_VAR}" }}

[[vendor]]
dest = "other/dir"
files = ["lib-env.sh"]
tokens = {{ HOST_KIT_ENV_FILE = "HOST_KIT_ENV_FILE" }}  # mapped to itself: keeps the kit's name
"""


def test_every_shipped_file_declares_its_tokens_and_uses_them() -> None:
    assert set(vendor.shipped()) == set(vendor.TOKENS)
    for name, tokens in vendor.TOKENS.items():
        text = (vendor.FILES_DIR / name).read_text(encoding="utf-8")
        for t in tokens:
            assert t in text, f"{name} declares {t} but never uses it"


def test_render_replaces_whole_words_only() -> None:
    got = vendor.render("lib_env.py", {"HOST_KIT_ENV_FILE": ENV_VAR}).decode("utf-8")
    assert f'DEFAULT_ENV_VAR = "{ENV_VAR}"' in got
    assert "HOST_KIT_ENV_FILE" not in got
    plain = vendor.render("lib_env.py", {})
    assert b'DEFAULT_ENV_VAR = "HOST_KIT_ENV_FILE"' in plain
    assert plain == (vendor.FILES_DIR / "lib_env.py").read_bytes()


def test_render_keeps_a_longer_identifier_that_contains_the_token(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    (tmp_path / "x.sh").write_bytes(b"A HOST_KIT_ENV_FILE_2 _HOST_KIT_ENV_FILE $HOST_KIT_ENV_FILE\n")
    monkeypatch.setattr(vendor, "FILES_DIR", tmp_path)
    monkeypatch.setattr(vendor, "TOKENS", {"x.sh": frozenset({"HOST_KIT_ENV_FILE"})})
    assert vendor.render("x.sh", {"HOST_KIT_ENV_FILE": "V"}) == b"A HOST_KIT_ENV_FILE_2 _HOST_KIT_ENV_FILE $V\n"


@pytest.mark.parametrize(
    ("name", "tokens", "why"),
    [
        ("nope.sh", {}, "ships no file"),
        ("lib_env.py", {"OTHER": "X"}, "no token"),
        ("lib_env.py", {"HOST_KIT_ENV_FILE": "not an ident"}, "not an identifier"),
        ("lib_env.py", {"HOST_KIT_ENV_FILE": ""}, "not an identifier"),
    ],
)
def test_render_refuses(name: str, tokens: dict[str, str], why: str) -> None:
    with pytest.raises(vendor.VendorError, match=why):
        vendor.render(name, tokens)


def test_write_then_check_is_clean_and_a_drift_or_a_loss_is_a_finding(tmp_path: Path) -> None:
    cfg = vendor.load(_config(tmp_path, GOOD))
    written = vendor.write(tmp_path, cfg, "9.9.9")
    assert len(written) == 3
    assert vendor.check(tmp_path, cfg, "9.9.9") == []
    copy = tmp_path / "scripts" / "lib-env.sh"
    copy.write_bytes(copy.read_bytes() + b"# a local edit\n")
    (tmp_path / "other" / "dir" / "lib-env.sh").unlink()
    assert vendor.check(tmp_path, cfg, "9.9.9") == [
        "scripts/lib-env.sh is not host-kit 9.9.9's lib-env.sh: edit the kit, then `host-kit vendor --write`",
        "other/dir/lib-env.sh is missing: run `host-kit vendor --write`",
    ]


def test_a_copy_rendered_with_another_value_is_drift(tmp_path: Path) -> None:
    cfg = vendor.load(_config(tmp_path, GOOD))
    vendor.write(tmp_path, cfg, "9.9.9")
    (tmp_path / "scripts" / "lib_env.py").write_bytes(vendor.render("lib_env.py", {"HOST_KIT_ENV_FILE": "WRONG"}))
    assert len(vendor.check(tmp_path, cfg, "9.9.9")) == 1


def test_check_refuses_a_running_kit_that_is_not_the_pin(tmp_path: Path) -> None:
    cfg = vendor.load(_config(tmp_path, GOOD))
    with pytest.raises(vendor.VendorError, match=r"pins host-kit 9\.9\.9, but 1\.0\.0 is running"):
        vendor.check(tmp_path, cfg, "1.0.0")


@pytest.mark.parametrize(
    ("body", "why"),
    [
        ("pin = ", "cannot read it"),
        ("vendor = []", "`pin`"),
        ('pin = "1"', r"no \[\[vendor\]\]"),
        ('pin = "1"' + chr(10) + "vendor = [1]", "is not a table"),
        (
            'pin = "1"'
            + chr(10)
            + "[[vendor]]"
            + chr(10)
            + 'dest = "a"'
            + chr(10)
            + 'files = ["lib-env.sh"]'
            + chr(10)
            + "mode = 1",
            "unknown key 'mode'",
        ),
        (
            'pin = "1"' + chr(10) + "[[vendor]]" + chr(10) + 'dest = "../up"' + chr(10) + 'files = ["lib-env.sh"]',
            "relative directory",
        ),
        (
            'pin = "1"' + chr(10) + "[[vendor]]" + chr(10) + 'dest = "/abs"' + chr(10) + 'files = ["lib-env.sh"]',
            "relative directory",
        ),
        ('pin = "1"' + chr(10) + "[[vendor]]" + chr(10) + 'dest = "a"' + chr(10) + "files = []", "non-empty list"),
        (
            'pin = "1"'
            + chr(10)
            + "[[vendor]]"
            + chr(10)
            + 'dest = "a"'
            + chr(10)
            + 'files = ["lib-env.sh"]'
            + chr(10)
            + "tokens = 3",
            "map a token",
        ),
        ('pin = "1"' + chr(10) + "[[vendor]]" + chr(10) + 'dest = "a"' + chr(10) + 'files = ["nope"]', "ships no file"),
        (
            'pin = "1"'
            + chr(10)
            + "[[vendor]]"
            + chr(10)
            + 'dest = "a"'
            + chr(10)
            + 'files = ["lib-env.sh", "lib-env.sh"]'
            + chr(10)
            + TOK,
            "declared twice",
        ),
        # one file under two spellings: a case-insensitive disk sees one path
        (_two("scripts", "Scripts"), "declared twice"),
        # `.` segments name the same directory: refused outright
        (_two("scripts", "./scripts"), "no `.` or `..`"),
        (_two("scripts", "scripts/."), "no `.` or `..`"),
        # a forgotten mapping would render the kit's own name and check clean
        (
            'pin = "1"' + chr(10) + "[[vendor]]" + chr(10) + 'dest = "a"' + chr(10) + 'files = ["lib-env.sh"]',
            "no value for token",
        ),
    ],
)
def test_load_refuses_a_config_it_cannot_act_on(tmp_path: Path, body: str, why: str) -> None:
    with pytest.raises(vendor.VendorError, match=why):
        vendor.load(_config(tmp_path, body + chr(10)))


def test_load_refuses_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(vendor.VendorError, match="cannot read it"):
        vendor.load(tmp_path / "absent.toml")


def test_write_refuses_a_running_kit_that_is_not_the_pin(tmp_path: Path) -> None:
    cfg = vendor.load(_config(tmp_path, GOOD))
    with pytest.raises(vendor.VendorError, match="install the pin"):
        vendor.write(tmp_path, cfg, "1.0.0")
    assert not (tmp_path / "scripts").exists()


def test_render_replaces_every_token_in_one_pass(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    (tmp_path / "x.sh").write_bytes(b"$TOK_A $TOK_B\n")
    monkeypatch.setattr(vendor, "FILES_DIR", tmp_path)
    monkeypatch.setattr(vendor, "TOKENS", {"x.sh": frozenset({"TOK_A", "TOK_B"})})
    # TOK_A's value spells TOK_B: a second pass would rewrite it to Z
    assert vendor.render("x.sh", {"TOK_A": "TOK_B", "TOK_B": "Z"}) == b"$TOK_B $Z\n"
