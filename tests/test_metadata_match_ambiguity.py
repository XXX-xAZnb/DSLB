"""0.69.13：自动匹配阈值与同名/多候选歧义判重。"""
from __future__ import annotations

from dslb.core.metadata_scraper import (
    AUTO_MATCH_MIN_SCORE,
    ScrapeCandidate,
    choose_best_candidate,
    score_candidate,
)


def _cand(title: str, source_id: str = "1", **overrides) -> ScrapeCandidate:
    data = dict(
        source="bangumi",
        source_id=source_id,
        subject_type=2,
        title=title,
        name=title,
        creator="导演A",
        description="",
        tags=[],
        aliases=[],
        year=2023,
        platform="",
        collection_total=100,
    )
    data.update(overrides)
    return ScrapeCandidate.from_dict(data)


def test_threshold_raised_to_090_and_rejects_borderline_candidate():
    assert AUTO_MATCH_MIN_SCORE == 0.90
    borderline = _cand("葬送的芙莉莲剧场", "2")
    score = score_candidate("葬送的芙莉莲", borderline)
    assert 0.85 <= score < AUTO_MATCH_MIN_SCORE
    assert choose_best_candidate("葬送的芙莉莲", [borderline]) == (None, "review")


def test_multiple_high_score_same_title_different_year_needs_review():
    a = _cand("葬送的芙莉莲", "11", year=2023)
    b = _cand("葬送的芙莉莲", "12", year=2024, collection_total=999)
    assert score_candidate("葬送的芙莉莲", a) == 1.0
    assert score_candidate("葬送的芙莉莲", b) == 1.0
    assert choose_best_candidate("葬送的芙莉莲", [a, b]) == (None, "review")


def test_missing_year_or_creator_is_not_treated_as_equivalent():
    no_year_a = _cand("葬送的芙莉莲", "11", year=None)
    no_year_b = _cand("葬送的芙莉莲", "12", year=None)
    assert choose_best_candidate("葬送的芙莉莲", [no_year_a, no_year_b]) == (None, "review")

    no_creator_a = _cand("葬送的芙莉莲", "11", creator="")
    no_creator_b = _cand("葬送的芙莉莲", "12", creator="")
    assert choose_best_candidate("葬送的芙莉莲", [no_creator_a, no_creator_b]) == (None, "review")


def test_same_source_different_version_platform_needs_review():
    tv = _cand("葬送的芙莉莲", "11", platform="TV")
    movie = _cand("葬送的芙莉莲", "12", platform="剧场版", collection_total=999)
    assert choose_best_candidate("葬送的芙莉莲", [tv, movie]) == (None, "review")


def test_alias_exact_match_from_different_version_needs_review():
    tv = _cand("葬送的芙莉莲", "11")
    movie = _cand("葬送的芙莉莲 剧场版", "12", aliases=["葬送的芙莉莲"])
    assert score_candidate("葬送的芙莉莲", movie) == 1.0
    assert choose_best_candidate("葬送的芙莉莲", [tv, movie]) == (None, "review")


def test_equivalent_duplicate_across_sources_still_matches():
    bangumi = _cand("葬送的芙莉莲", "11", source="bangumi", platform="TV")
    wikipedia = _cand("葬送的芙莉莲", "葬送的芙莉莲", source="wikipedia", platform="维基百科")
    top, state = choose_best_candidate("葬送的芙莉莲", [bangumi, wikipedia])
    assert state == "matched" and top is not None and top.source_id == "11"
