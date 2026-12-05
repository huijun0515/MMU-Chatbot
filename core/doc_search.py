"""
Keyword + semantic search over the indexed PDFs, for the Sources page.

Unlike the chat retriever this has no relevance gate and no location records:
the user is browsing documents, so we always return the best pages we have.
Results are one per (document, page), best first.
"""

import re

from core.retrieval import Bm25Index


def _page_of(metadata):
    page = metadata.get("page")
    return page + 1 if isinstance(page, int) else None  # stored 0-indexed, shown 1-indexed


def search_documents(vector_db, bm25, query, doc=None, limit=8):
    """[{doc, page, passage}] — vector and BM25 rankings interleaved, de-duplicated by page."""
    query = (query or "").strip()
    if not query:
        return []
    where = {"source_file": doc} if doc else {"type": {"$ne": "location"}}
    vec = vector_db.similarity_search(query, k=limit * 2, filter=where)
    keyword = [
        d for d, _ in bm25.search(query, limit * 6)
        if d.metadata.get("type") != "location" and (not doc or d.metadata.get("source_file") == doc)
    ][: limit * 2]

    merged = []
    for pair in zip(vec, keyword):  # round-robin: one from each ranking in turn
        merged.extend(pair)
    merged.extend(vec[len(keyword):] + keyword[len(vec):])

    # Rank by: share of the query's words present, then the exact phrase appearing,
    # then how densely the words occur; ties keep the merged order.
    words = [w for w in dict.fromkeys(re.findall(r"\w{3,}", query.lower()))]
    phrase = " ".join(query.lower().split())

    def key(item):
        i, d = item
        text = " ".join(d.page_content.lower().split())
        coverage = sum(w in text for w in words) / len(words) if words else 0.0
        density = sum(text.count(w) for w in words) / (len(text) ** 0.5 + 1)
        return (-coverage, -(phrase in text), -density, i)

    merged = [d for _, d in sorted(enumerate(merged), key=key)]

    seen, out = set(), []
    for d in merged:
        name, page = d.metadata.get("source_file"), _page_of(d.metadata)
        if not name or page is None or (name, page) in seen:
            continue
        seen.add((name, page))
        out.append({"doc": name, "page": page, "passage": d.page_content})
        if len(out) >= limit:
            break
    return out


def snippet_around(text, query, width=300):
    """A short excerpt centred on the first query word found (plain text, whitespace collapsed)."""
    flat = " ".join((text or "").split())
    words = [w for w in re.findall(r"\w{3,}", (query or "").lower())]
    at = min((i for i in (flat.lower().find(w) for w in words) if i >= 0), default=0)
    start = max(0, at - width // 3)
    piece = flat[start:start + width]
    return ("…" if start else "") + piece + ("…" if start + width < len(flat) else "")
