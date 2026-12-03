"""How a user's star rating adjusts search / recommendation ranking.

All tuning lives here. Ratings are applied AFTER the hard filters (allergens,
excludes, time, tags, pantry), as an additive adjustment to the semantic score
(cosine similarity, roughly 0-1; the pantry boost is up to +0.10).

    unrated / 3 stars -> neutral
    4-5 stars         -> boost
    1-2 stars         -> demote
    0 ("not for me")  -> excluded, unless the user searches for it by name
"""

from __future__ import annotations

# Rating (1-5) -> additive score adjustment. Missing key (unrated, 3) = 0.
RATING_ADJUSTMENT: dict[int, float] = {
    1: -0.12,
    2: -0.06,
    3: 0.0,
    4: 0.06,
    5: 0.12,
}

# Rating value meaning "never recommend this to me".
NOT_FOR_ME = 0

# A name search must be at least this long to count as "searching for it by name".
MIN_NAME_QUERY_CHARS = 3


def rating_adjustment(rating: int | None) -> float:
    if rating is None:
        return 0.0
    return RATING_ADJUSTMENT.get(rating, 0.0)


def rating_reason(rating: int | None) -> str | None:
    """Text for the "why this recipe" line, or None when the rating is neutral."""
    delta = rating_adjustment(rating)
    if not rating or delta == 0:
        return None
    return f"you rated it {rating}★ ({delta:+.0%})".replace("-", "−")


def _norm(text: str) -> str:
    return " ".join("".join(c.lower() if c.isalnum() else " " for c in text).split())


def is_name_search(title: str, query: str | None) -> bool:
    """True when the query names this recipe (query within title, or title within query)."""
    q = _norm(query or "")
    t = _norm(title)
    if not q or not t:
        return False
    if len(q) >= MIN_NAME_QUERY_CHARS and q in t:
        return True
    return t in q


def is_excluded(rating: int | None, title: str, query: str | None) -> bool:
    return rating == NOT_FOR_ME and not is_name_search(title, query)
