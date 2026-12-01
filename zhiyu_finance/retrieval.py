"""Lexical scoring and rank fusion over the chunks eligible for one lookup."""

from collections import Counter
from collections.abc import Iterable, Iterator
from math import log1p
import re
from unicodedata import normalize

import numpy as np


TOKEN = re.compile(r"[\u3400-\u9fff]+|[a-z0-9]+(?:[._/-][a-z0-9]+)*")
BM25_K1, BM25_B = 1.2, 0.75
RRF_K, RRF_DEPTH = 60, 50


def tokens(text: str) -> Iterator[str]:
    """Overlapping CJK bigrams and whole Latin tokens such as 01398.hk."""
    for match in TOKEN.finditer(text.casefold()):
        word = match[0]
        if "\u3400" <= word[0] <= "\u9fff":
            for pos in range(max(1, len(word) - 1)):
                yield word[pos:pos + 2]
        else:
            yield word


def lexical_scores(
    query: str, documents: Iterable[str], *, with_bm25: bool,
) -> tuple[np.ndarray, np.ndarray | None]:
    """Return IDF-weighted query coverage and optional Okapi BM25 scores."""
    def tokenize(text: str) -> list[str]:
        return list(tokens(normalize("NFKC", text) if with_bm25 else text))

    terms = set(tokenize(query))
    doc_freq = Counter()
    matches, lengths = [], []
    for document in documents:
        parts = tokenize(document)
        counts = Counter(term for term in parts if term in terms)
        doc_freq.update(counts.keys())
        matches.append(counts)
        lengths.append(len(parts))

    size = len(matches)
    idf = {term: log1p((size - doc_freq[term] + 0.5) / (doc_freq[term] + 0.5))
           for term in terms}
    total = sum(idf.values()) or 1.0
    coverage = np.array([sum(idf[t] for t in sorted(counts)) / total for counts in matches])
    if not with_bm25:
        return coverage, None

    average = sum(lengths) / max(1, size) or 1.0
    scores = []
    for counts, length in zip(matches, lengths):
        norm = BM25_K1 * (1 - BM25_B + BM25_B * length / average)
        scores.append(sum(idf[t] * tf * (BM25_K1 + 1) / (tf + norm) for t, tf in counts.items()))
    return coverage, np.array(scores)


def ranked_candidates(scores: np.ndarray, eligible: np.ndarray, depth: int) -> np.ndarray:
    indices = np.flatnonzero(eligible)
    return indices[np.argsort(-scores[indices], kind="stable")[:depth]]


def reciprocal_rank_fusion(*rankings: Iterable[int]) -> list[int]:
    """Fuse distinct chunk indices. Each input is ordered best first, without duplicates."""
    fused = Counter()
    for ranking in rankings:
        for rank, index in enumerate(ranking, start=1):
            fused[index] += 1 / (RRF_K + rank)
    # Counter retains first appearance on ties (semantic ranking first).
    return [index for index, _ in fused.most_common()]
