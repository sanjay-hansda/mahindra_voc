"""Channel collectors. Each exposes collect(days) -> list[dict] of raw items:

    native_id, kind, url, author, title, context, text, likes,
    published_at (ISO UTC or None), query_product (optional product id)
"""
from __future__ import annotations

from ..config import catalog, queries


def model_queries(section: str) -> list[tuple[str, str | None]]:
    """(query text, product id) pairs: one 'Mahindra <model>' query per
    catalog product plus the channel's extra queries (product None)."""
    out: list[tuple[str, str | None]] = []
    for p in catalog().products.values():
        name = p.name if p.name.lower().startswith("mahindra") else f"Mahindra {p.name}"
        out.append((name, p.id))
    for q in queries().get(section, {}).get("extra_queries", []):
        out.append((q, None))
    return out
