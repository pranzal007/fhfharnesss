"""Small, dependency-free text helpers: tokenizing, BM25 ranking, slugs, truncation."""
from __future__ import annotations

import math
import re
from collections import Counter
from typing import Iterable

STOPWORDS = set(
    """
    a an the and or but if then else when while of to in on at by for with from into onto over under
    is are was were be been being has have had do does did done can could should would will shall may might must
    this that these those it its they them their there here we our you your he she his her i me my
    not no yes as so than too very also just only any all each both few more most other some such own same
    verify that should navigate click observe open enter select user page field fields value values
    after before during within without about above below up down out off again further once
    test tests case cases step steps expected result results pre condition conditions precondition
    import export const let var function return true false null undefined props state class div span
    """.split()
)

_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_SPLIT = re.compile(r"[^A-Za-z0-9_]+")


def tokenize(text: str, keep_codes: bool = True) -> list[str]:
    """Lower-cased tokens; splits camelCase / snake_case but also keeps UPPER_SNAKE codes whole."""
    if not text:
        return []
    tokens: list[str] = []
    for raw in _SPLIT.split(text):
        if not raw:
            continue
        if keep_codes and "_" in raw and raw.isupper() and len(raw) > 6:
            tokens.append(raw.lower())  # stipulation codes etc.
        for part in raw.split("_"):
            for piece in _CAMEL.sub(" ", part).split():
                low = piece.lower()
                if len(low) > 2 and low not in STOPWORDS and not low.isdigit():
                    tokens.append(low)
    return tokens


def top_keywords(text: str, limit: int = 40) -> list[str]:
    counts = Counter(tokenize(text))
    return [word for word, _ in counts.most_common(limit)]


class BM25Index:
    """Tiny BM25 implementation for ranking TestRail cases, frontend files and business rules."""

    def __init__(self, docs: Iterable[tuple[str, str]], k1: float = 1.4, b: float = 0.75):
        self.k1, self.b = k1, b
        self.ids: list[str] = []
        self.tfs: list[Counter] = []
        self.lengths: list[int] = []
        df: Counter = Counter()
        for doc_id, text in docs:
            tf = Counter(tokenize(text))
            self.ids.append(doc_id)
            self.tfs.append(tf)
            self.lengths.append(sum(tf.values()) or 1)
            df.update(tf.keys())
        n = max(len(self.ids), 1)
        self.avgdl = (sum(self.lengths) / n) if self.lengths else 1.0
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def score(self, query: str | list[str], top_k: int = 10, min_score: float = 0.0) -> list[tuple[str, float]]:
        q = tokenize(query) if isinstance(query, str) else query
        q_terms = set(q)
        results = []
        for i, tf in enumerate(self.tfs):
            s = 0.0
            for t in q_terms:
                f = tf.get(t)
                if not f:
                    continue
                denom = f + self.k1 * (1 - self.b + self.b * self.lengths[i] / self.avgdl)
                s += self.idf.get(t, 0.0) * f * (self.k1 + 1) / denom
            if s > min_score:
                results.append((self.ids[i], s))
        results.sort(key=lambda x: x[1], reverse=True)
        return results[:top_k]


def slugify(text: str, max_len: int = 60) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return slug[:max_len].strip("-") or "general"


def pascal_case(text: str) -> str:
    return "".join(p.capitalize() for p in re.split(r"[^A-Za-z0-9]+", text or "") if p) or "Feature"


def normalize_for_dedupe(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def truncate(text: str, limit: int, marker: str = "\n…[truncated]") -> str:
    if text is None:
        return ""
    return text if len(text) <= limit else text[: max(0, limit - len(marker))] + marker
