"""content_rag_corpus (content 1.11): a pack's retrieval corpus as data. Every refusal the kind names
is proven to fire, the holding shapes are proven to pass (a check only ever seen refusing proves
nothing), and the scope a host searches with reads exactly the declared tags."""

from __future__ import annotations

import re

import pytest

from content_data.contract import CONTENT_CONTRACT, check
from content_data.rag import corpus
from content_data.rag.corpus import (
    RAG_CORPUS,
    RagCorpus,
    corpus_errors,
    corpus_errors_across,
    owner_of_source,
    sources_of,
)
from content_data.registry.loader import ContentRegistryError
from content_data_tests.synthetic.report import Report, report
from pack_contracts.contract import ContractVersion
from pack_contracts.hooks import Contribution, contribution_key


def _corpus(name: str = "notes", sources: object = ("notes", "notes_daily"), **kw: object) -> RagCorpus:
    fields: dict[str, object] = {"label": "House notes"} | kw
    return RagCorpus(name, sources, **fields)


# --- one corpus ------------------------------------------------------------------------------------


def test_a_well_formed_corpus_holds() -> None:
    assert corpus_errors(_corpus()) == []
    assert corpus_errors(_corpus(space="embed-v2")) == []


@pytest.mark.parametrize(
    ("change", "needle"),
    [
        ({"name": "House Notes"}, "is not a slug"),
        ({"sources": ()}, "declares no sources"),
        ({"sources": ["notes"]}, "declares no sources"),
        ({"sources": ("Notes",)}, "are not source tags"),
        ({"sources": ("notes", "notes")}, "declares a source tag twice"),
        ({"label": " "}, "has no label"),
        ({"space": ""}, "is neither None nor an embedder stamp"),
    ],
    ids=["name", "no-sources", "sources-list", "source-shape", "source-twice", "label", "space"],
)
def test_each_malformed_field_is_named(change: dict[str, object], needle: str) -> None:
    errors = corpus_errors(_corpus(**change))
    assert len(errors) == 1 and needle in errors[0], errors


def test_a_corpus_is_a_pack_contribution_keyed_by_kind_and_name() -> None:
    c = _corpus()
    assert isinstance(c, Contribution)
    assert contribution_key(c) == (RAG_CORPUS, "notes")


# --- the set ---------------------------------------------------------------------------------------


def test_one_source_tag_claimed_twice_is_named_and_disjoint_corpora_hold() -> None:
    assert corpus_errors_across([_corpus(), _corpus("mail", ("mail",))]) == []
    errors = corpus_errors_across([_corpus(), _corpus("digest", ("digest", "notes_daily"))])
    assert errors == ["corpora 'digest' and 'notes' both claim source 'notes_daily'"]


def test_sources_of_reads_exactly_the_named_scope_and_refuses_an_unknown_name() -> None:
    held = {"notes": _corpus(), "mail": _corpus("mail", ("mail",))}
    assert sources_of(held, "notes") == ("notes", "notes_daily")
    assert sources_of(held, "mail", "notes") == ("mail", "notes", "notes_daily")
    assert sources_of(held) == ("notes", "notes_daily", "mail")
    with pytest.raises(KeyError, match=re.escape("no rag corpus named ['radar']")):
        sources_of(held, "radar")


def test_owner_of_source_maps_a_tag_back_to_its_corpus() -> None:
    held = [_corpus(), _corpus("mail", ("mail",))]
    owner = owner_of_source(held, "notes_daily")
    assert owner is not None and owner.name == "notes"
    assert owner_of_source(held, "elsewhere") is None


# --- through check ---------------------------------------------------------------------------------


def test_check_holds_a_corpus_under_its_own_name() -> None:
    c = _corpus()
    assert check(report({(RAG_CORPUS, "notes"): c}))[RAG_CORPUS] == {"notes": c}


def test_check_refuses_a_misnamed_malformed_or_mistyped_corpus() -> None:
    with pytest.raises(ContentRegistryError, match="names corpus 'notes'"):
        check(report({(RAG_CORPUS, "other"): _corpus()}))
    with pytest.raises(ContentRegistryError, match="has no label"):
        check(report({(RAG_CORPUS, "notes"): _corpus(label="")}))
    with pytest.raises(ContentRegistryError, match="a str, not a RagCorpus"):
        check(report({(RAG_CORPUS, "notes"): "notes"}))


def test_two_packs_side_by_side_and_a_shared_tag_refused_across_packs() -> None:
    pins = {"pack-a": {"content": CONTENT_CONTRACT}, "pack-b": {"content": CONTENT_CONTRACT}}
    ka, kb = (RAG_CORPUS, "notes"), (RAG_CORPUS, "mail")
    two = Report({ka: _corpus(), kb: _corpus("mail", ("mail",))}, {ka: "pack-a", kb: "pack-b"}, pins)
    assert sorted(check(two)[RAG_CORPUS]) == ["mail", "notes"]
    clash = Report({ka: _corpus(), kb: _corpus("mail", ("mail", "notes"))}, {ka: "pack-a", kb: "pack-b"}, pins)
    with pytest.raises(ContentRegistryError, match=re.escape("(packs ['pack-a', 'pack-b']): corpora 'mail' and")):
        check(clash)


def test_a_pack_pinning_an_older_contract_cannot_contribute_the_kind() -> None:
    old = report({(RAG_CORPUS, "notes"): _corpus()}, pin=ContractVersion(1, 10))
    with pytest.raises(ContentRegistryError, match=re.escape("arrived in 1.11; the pack pins 1.10")):
        check(old)


def test_the_module_says_what_it_exports() -> None:
    assert set(corpus.__all__) == {
        "RAG_CORPUS", "RagCorpus", "corpus_errors", "corpus_errors_across", "owner_of_source", "sources_of",
    }  # fmt: skip
