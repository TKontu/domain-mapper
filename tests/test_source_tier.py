"""CV-08: source tier / page kind derivation and the design §7 confidence ceilings."""

from __future__ import annotations

import pytest

from core.source_tier import (
    PAGE_KINDS,
    SOURCE_TIERS,
    derive_source,
    tier_ceiling,
)


@pytest.mark.parametrize("tier", ["registry", "formal_document"])
def test_registry_and_formal_document_can_establish_high(tier: str) -> None:
    assert tier_ceiling(tier, None) == "high"


def test_dedicated_section_medium_alone_high_with_second_independent_quote() -> None:
    assert tier_ceiling("marketing_page", "dedicated") == "medium"
    assert tier_ceiling("marketing_page", "dedicated", independent_quotes=2) == "high"


@pytest.mark.parametrize("kind", ["about", "homepage"])
def test_about_and_homepage_medium_only_with_other_marker(kind: str) -> None:
    assert tier_ceiling("marketing_page", kind) == "low"
    assert tier_ceiling("marketing_page", kind, independent_quotes=3) == "low"
    assert tier_ceiling("marketing_page", kind, non_section_marker=True) == "medium"


def test_navigation_low_always() -> None:
    assert tier_ceiling("marketing_page", "navigation", independent_quotes=5) == "low"


def test_news_low_unless_entity_is_actor() -> None:
    assert tier_ceiling("marketing_page", "news") == "low"
    assert tier_ceiling("marketing_page", "news", entity_is_actor=True) == "medium"


def test_unknown_own_site_page_kind_is_low() -> None:
    assert tier_ceiling("marketing_page", None) == "low"


def test_third_party_low_formal_track_record_medium() -> None:
    assert tier_ceiling("third_party", None) == "low"
    assert tier_ceiling("third_party", None, independent_quotes=4) == "low"
    assert tier_ceiling("third_party", None, formal_track_record=True) == "medium"


def test_expert_note_has_no_ceiling() -> None:
    assert tier_ceiling("expert_note", None) is None


def test_unknown_tier_or_kind_raises() -> None:
    with pytest.raises(ValueError):
        tier_ceiling("blog", None)
    with pytest.raises(ValueError):
        tier_ceiling("marketing_page", "footer")
    with pytest.raises(ValueError):
        tier_ceiling("marketing_page", "dedicated", independent_quotes=0)


@pytest.mark.parametrize(
    ("url", "headings", "kind"),
    [
        ("https://example.com/", [], "homepage"),
        ("https://example.com", [], "homepage"),
        ("https://example.com/about-us", [], "about"),
        ("https://example.com/en/company/", [], "about"),
        ("https://example.com/news/2024/opening", [], "news"),
        ("https://example.com/blog/post", [], "news"),
        ("https://example.com/careers", [], "news"),
        ("https://example.com/references/case-a", [], "news"),
        ("https://example.com/services/widget-repair", [], "dedicated"),
        ("https://example.com/en/products/", ["Widgets"], "dedicated"),
        ("https://example.com/services/x", ["Footer"], "navigation"),
        ("https://example.com/page", ["Main menu", "Links"], "navigation"),
        ("https://example.com/widget-repair", [], None),
        ("https://example.com/doc.pdf", [], None),
    ],
)
def test_derive_own_site_page_kind(url: str, headings: list[str], kind: str | None) -> None:
    assert derive_source(url, headings, "web") == ("marketing_page", kind)


def test_derive_unknown_source_kind_or_missing_url() -> None:
    assert derive_source(None, [], "web") == ("marketing_page", None)
    assert derive_source("https://example.com/", [], None) == (None, None)
    assert derive_source("https://example.com/", [], "register") == (None, None)


def test_enums() -> None:
    assert SOURCE_TIERS == (
        "registry",
        "formal_document",
        "marketing_page",
        "third_party",
        "expert_note",
    )
    assert set(PAGE_KINDS) == {"dedicated", "about", "homepage", "navigation", "news"}
