"""Deduplication — the defence against alerting on the same story ten times."""

from __future__ import annotations

from app.database import Database
from app.dedup import (
    Deduplicator,
    content_hash,
    domain_of,
    jaccard,
    normalize_title,
    normalize_url,
    title_tokens,
    url_hash,
)
from app.models import SourceArticle

from tests.conftest import make_item

HEADLINE = "Microsoft slows data center leasing, raising questions on AI capacity"


def test_normalize_url_strips_tracking() -> None:
    a = normalize_url("https://www.reuters.com/tech/story/?utm_source=x&utm_medium=y#top")
    b = normalize_url("http://reuters.com/tech/story")
    assert a.split("://", 1)[1] == b.split("://", 1)[1]


def test_normalize_url_keeps_meaningful_query() -> None:
    assert "id=42" in normalize_url("https://example.com/a?id=42&utm_source=news")


def test_domain_of() -> None:
    assert domain_of("https://www.ft.com/content/abc") == "ft.com"
    assert domain_of("https://ir.crowdstrike.com/news") == "ir.crowdstrike.com"


def test_normalize_title_drops_publisher_suffix() -> None:
    assert normalize_title("NVIDIA beats estimates - Reuters") == normalize_title(
        "NVIDIA beats estimates"
    )


def test_content_hash_ignores_publisher_and_case() -> None:
    assert content_hash("NVIDIA Beats Estimates | Reuters") == content_hash(
        "nvidia beats estimates"
    )


def test_jaccard_bounds() -> None:
    assert jaccard(set(), {"a"}) == 0.0
    assert jaccard({"a", "b"}, {"a", "b"}) == 1.0


def test_exact_url_duplicate_detected(db: Database) -> None:
    dedup = Deduplicator(db)
    item = make_item("https://reuters.com/a", HEADLINE)

    first = dedup.assess(item)
    assert first.is_exact_duplicate is False
    _store(db, item.url, item.title, first.dedup_group)
    dedup.commit(first)

    second = dedup.assess(item)
    assert second.is_exact_duplicate is True
    assert second.dedup_group == first.dedup_group


def test_same_story_different_outlets_share_a_group(db: Database) -> None:
    dedup = Deduplicator(db)
    first = dedup.assess(make_item("https://reuters.com/a", HEADLINE))
    _store(db, "https://reuters.com/a", HEADLINE, first.dedup_group)
    dedup.commit(first)

    # Same headline, different publisher and URL.
    second = dedup.assess(make_item("https://cnbc.com/b", f"{HEADLINE} - CNBC"))
    assert second.is_exact_duplicate is False
    assert second.dedup_group == first.dedup_group
    assert second.matched_via == "title"


def test_reworded_headline_matches_by_similarity(db: Database) -> None:
    dedup = Deduplicator(db)
    original = "Microsoft slows data center leasing raising questions on AI capacity plans"
    reworded = "Microsoft slows data center leasing, raising questions over AI capacity plans"

    first = dedup.assess(make_item("https://reuters.com/a", original))
    _store(db, "https://reuters.com/a", original, first.dedup_group)
    dedup.commit(first)

    second = dedup.assess(make_item("https://bloomberg.com/b", reworded))
    assert second.dedup_group == first.dedup_group
    assert second.matched_via in ("title", "similarity")


def test_unrelated_stories_stay_separate(db: Database) -> None:
    dedup = Deduplicator(db)
    first = dedup.assess(make_item("https://reuters.com/a", HEADLINE))
    _store(db, "https://reuters.com/a", HEADLINE, first.dedup_group)
    dedup.commit(first)

    other = dedup.assess(
        make_item("https://reuters.com/c", "Eli Lilly expands Zepbound manufacturing in Ireland")
    )
    assert other.dedup_group != first.dedup_group
    assert other.is_new_group is True


def test_in_batch_duplicates_collapse_before_storage(db: Database) -> None:
    """Two outlets in the same fetch cycle must not both open a group."""
    dedup = Deduplicator(db)
    a = dedup.assess(make_item("https://reuters.com/a", HEADLINE))
    b = dedup.assess(make_item("https://cnbc.com/b", HEADLINE))
    assert a.dedup_group == b.dedup_group


def test_short_titles_do_not_fuzzy_match(db: Database) -> None:
    dedup = Deduplicator(db)
    first = dedup.assess(make_item("https://reuters.com/a", "NVIDIA up"))
    _store(db, "https://reuters.com/a", "NVIDIA up", first.dedup_group)
    dedup.commit(first)

    second = dedup.assess(make_item("https://cnbc.com/b", "NVIDIA down"))
    assert second.dedup_group != first.dedup_group


def test_title_tokens_drop_stopwords() -> None:
    assert "the" not in title_tokens("The NVIDIA of the future")
    assert "nvidia" in title_tokens("The NVIDIA of the future")


def _store(db: Database, url: str, title: str, group: str) -> None:
    db.add_article(
        SourceArticle(
            url=url,
            url_hash=url_hash(url),
            content_hash=content_hash(title),
            title=title,
            source_domain=domain_of(url),
            source_tier=2,
            source_score=85,
            dedup_group=group,
        )
    )
