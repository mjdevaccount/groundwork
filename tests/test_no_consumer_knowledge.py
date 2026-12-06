"""No package names a consumer: the workspace rule (`CLAUDE.md`, "No consumer knowledge"), held
over EVERY package under `packages/` with one deny-list.

No word on the deny-list (application, host and account names, market symbols and vocabulary) in
any file of any package (source, data files, tests, docs, README, CHANGELOG, pyproject); no email
address and no IPv4 address outside the documentation ranges. The deny-list is kept as sha256
digests (`ci/consumer-words.json`) so no file carries the words it refuses. A package added under
`packages/` is scanned the moment it exists; the test also names the packages it must find, so a
walk that found nothing cannot pass. A word that is one package's own subject (`OWN_SUBJECT`) is
allowed in that package alone.
"""

from __future__ import annotations

import hashlib
import ipaddress
import json
import pathlib
import re

ROOT = pathlib.Path(__file__).resolve().parents[1]

#: The deny-list, ONE file (`ci/consumer-words.json`, ci-kit's deny-file shape), read here and by
#: the PR gate in `.github/workflows/ci.yml` (ci-kit `ci-consumer-words-pr`: a pull request's commit
#: messages, title and body), so the two can never hold different lists.
DENY_FILE = ROOT / "ci" / "consumer-words.json"
_DENY = json.loads(DENY_FILE.read_text(encoding="utf-8"))
#: sha256 of lowercase words no file in the package may contain. A word is checked whole, with its
#: `-`/`_` separators normalised to `-` and removed, and as every run of its `-`/`_`/camelCase/digit
#: pieces. The publishing account in the repository URL is the publisher, not a consumer: not listed.
DENIED = frozenset(_DENY["denied"])
#: sha256 of upper-case tokens denied case-sensitively (the lower-case word is ordinary English)
DENIED_EXACT = frozenset(_DENY["denied_exact"])
#: Deny-listed words that are one package's own SUBJECT, by digest -> that package (in the file:
#: digest -> ["packages/<name>"]). The word names the domain or the public vendor API the package
#: exists to adapt, so it is not a consumer there; every other package is still held to it. Market
#: symbols are never granted: a fixture uses generic ones. market-ports: the vendor its first
#: adapter speaks to, and the option Greek its option rows carry.
OWN_SUBJECT: dict[str, str] = {
    digest: prefix.removeprefix("packages/") for digest, (prefix,) in _DENY["own_subject"].items()
}

_RAW = re.compile(r"[A-Za-z0-9]+(?:[-_][A-Za-z0-9]+)*")
_PIECE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@((?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,})")
_IPV4 = re.compile(r"(?<![\d.])(\d{1,3}(?:\.\d{1,3}){3})(?!\.?\d)")
_RESERVED_TLDS = (".example", ".invalid", ".test", ".localhost")  # RFC 2606 / 6761
_DOC_NETS = tuple(ipaddress.ip_network(n) for n in ("127.0.0.0/8", "0.0.0.0/32", "192.0.2.0/24", "198.51.100.0/24",
                                                     "203.0.113.0/24"))  # fmt: skip
_SKIP_DIRS = {"__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache"}
_SKIP_SUFFIXES = {".pyc", ".pyo"}


def _sha(word: str) -> str:
    return hashlib.sha256(word.encode()).hexdigest()


def _candidates(raw: str) -> set[str]:
    pieces = [p.lower() for part in re.split(r"[-_]", raw) for p in _PIECE.findall(part)]
    out = {raw.lower(), re.sub(r"[-_]", "-", raw.lower()), re.sub(r"[-_]", "", raw.lower())}
    for i in range(len(pieces)):
        for j in range(i + 1, min(len(pieces), i + 4) + 1):
            run = pieces[i:j]
            out |= {"-".join(run), "".join(run)}
    return out


def _findings(text: str, denied: frozenset[str] = DENIED, exact: frozenset[str] = DENIED_EXACT) -> set[str]:
    """Every deny-listed word, email and non-documentation IPv4 in `text`, by kind and digest prefix."""
    found: set[str] = set()
    for raw in _RAW.findall(text):
        found |= {f"word sha256:{_sha(w)[:12]}" for w in _candidates(raw) if _sha(w) in denied}
        tokens = {t for part in re.split(r"[-_]", raw) for t in (part, *_PIECE.findall(part))}
        found |= {f"word sha256:{_sha(t)[:12]}" for t in tokens if _sha(t) in exact}
    for m in _EMAIL.finditer(text):
        if not m.group(1).lower().endswith(_RESERVED_TLDS):
            found.add(f"email at @{m.group(1)}")
    for ip in _IPV4.findall(text):
        try:
            addr = ipaddress.ip_address(ip)
        except ValueError:
            continue
        if not any(addr in net for net in _DOC_NETS):
            found.add(f"ipv4 {ip}")
    return found


def members() -> dict[str, pathlib.Path]:
    """Every workspace package directory (each `packages/*` with a `pyproject.toml`), by name."""
    return {p.name: p for p in sorted((ROOT / "packages").iterdir()) if (p / "pyproject.toml").is_file()}


def _scanned(pkg_dir: pathlib.Path) -> list[pathlib.Path]:
    """Every text file of one package: the source tree (data files included), the tests, the docs
    and the project metadata."""
    files = [
        p
        for top in ("src", "tests", "docs")
        for p in sorted((pkg_dir / top).rglob("*"))
        if p.is_file() and p.suffix not in _SKIP_SUFFIXES and not (_SKIP_DIRS & set(p.parts))
    ]
    return [*files, *(pkg_dir / n for n in ("README.md", "CHANGELOG.md", "pyproject.toml"))]


def _denied_for(package: str) -> frozenset[str]:
    """The deny-list one package is held to: every digest but those `OWN_SUBJECT` grants it."""
    return DENIED - {digest for digest, owner in OWN_SUBJECT.items() if owner == package}


def test_no_file_names_a_consumer() -> None:
    packages = members()
    expected = {
        "primitives-kit",
        "platform-kit",
        "pack-contracts",
        "market-ports",
        "content-data",
        "honesty-stats",
        "learn-kit",
        "mcp-catalog",
        "host-kit",
        "serve-profiles",
        "pr-events",
    }
    assert expected <= set(packages), packages
    hits: set[str] = set()
    for pkg_dir in packages.values():
        files = _scanned(pkg_dir)
        # each walk must find its own files: the three metadata files are always appended, so a
        # total count alone passes a package whose source walk found nothing
        for top in ("src", "tests"):
            assert any(p.suffix == ".py" and (pkg_dir / top) in p.parents for p in files), (pkg_dir, top)
        denied = _denied_for(pkg_dir.name)
        hits |= {
            f"{p.relative_to(ROOT).as_posix()}: {f}"
            for p in files
            for f in _findings(p.read_text(encoding="utf-8"), denied=denied)
        }  # fmt: skip
    assert not hits, sorted(hits)


def test_each_own_subject_grant_is_denied_elsewhere_and_still_used() -> None:
    """A grant names a deny-listed word (else it is stale), one package that exists, and a word that
    package's files still carry (else the grant is dropped: the list only shrinks). Every OTHER
    package is still held to the full list, so the word stays caught outside its owner."""
    packages = members()
    for digest, owner in OWN_SUBJECT.items():
        assert digest in DENIED, f"{digest[:12]}: not on the deny-list, so the grant is stale"
        assert owner in packages, f"{digest[:12]}: granted to {owner!r}, which is not a package here"
        hit = f"word sha256:{digest[:12]}"
        used = any(hit in _findings(p.read_text(encoding="utf-8")) for p in _scanned(packages[owner]))
        assert used, f"{digest[:12]}: {owner} no longer carries the word; drop the grant"
        for other in packages:
            if other != owner:
                assert digest in _denied_for(other), (digest[:12], other)


def test_the_name_checker_fires_both_ways() -> None:
    """Must-fire: a deny-listed word (assembled, so this file does not spell it) in every shape the
    tokenizer claims, the case-sensitive token, a real-looking email and a private address (also at a
    sentence end) are each found; the reserved and documentation forms, and the word inside a longer
    word, are not."""
    word, token = "q" * 3, "".join(reversed("EGDE"))
    pair = ("".join(reversed("edart")), "".join(reversed("atad")))  # a two-word deny-listed name
    hit = {f"word sha256:{_sha(word)[:12]}"}
    pair_hit = {f"word sha256:{_sha('-'.join(pair))[:12]}", f"word sha256:{_sha(''.join(pair))[:12]}"}
    assert _sha(word) in DENIED and _sha(token) in DENIED_EXACT and _sha("-".join(pair)) in DENIED
    for shape in (f"symbol {word.upper()} here", f"{word.upper()}Chain", f"{word}0dte", f"a_{word}_b"):
        assert _findings(shape) == hit, shape
    for joined in ("-".join(pair), "_".join(pair), "".join(pair), pair[0].title() + pair[1].title(),
                   f"x_{pair[0]}_{pair[1]}_test"):  # fmt: skip
        assert _findings(joined) >= {f"word sha256:{_sha(''.join(pair))[:12]}"}, joined
        assert _findings(joined) <= pair_hit, joined
    assert _findings(f"an {token}_FLAG env") == {f"word sha256:{_sha(token)[:12]}"}
    assert {f"word sha256:{_sha(token)[:12]}"} <= _findings(f"{token}Host")  # and the host-name run itself
    assert _findings(f"the {token.lower()} of the cliff, {word}x, {word}ueue") == set()
    mail, ip = "@".join(("ops", "corp.io")), ".".join(("10", "1", "2", "3"))  # neither spelled whole here
    assert _findings(f"{mail} and {ip}") == {"email at @corp.io", f"ipv4 {ip}"}
    assert _findings(f"connect to {ip}.") == {f"ipv4 {ip}"}
    assert _findings("ops@vendor.example, u:pw@db:5432, 127.0.0.1, 192.0.2.7, 300.1.1.1, 1.2.3.4.5") == set()
    assert _findings("zebra", denied=frozenset({_sha("zebra")})) == {f"word sha256:{_sha('zebra')[:12]}"}
