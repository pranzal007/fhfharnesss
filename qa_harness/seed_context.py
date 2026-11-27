"""Seed BUSINESS_CONTEXT.md from the cached TestRail corpus.

Per-ticket runs grow the business context one ticket at a time. That is too slow to
bootstrap from an existing suite of tens of thousands of cases, so this module does it
in bulk:

  1. cluster the cached cases into candidate feature areas (deterministic, no LLM),
  2. pick a diverse sample of cases per cluster,
  3. ask the model to name the area and extract durable glossary terms and business
     rules from those cases,
  4. feed the result through `BusinessContext.apply_updates`, so the normal dedupe,
     supersession and markdown rendering apply.

Step 1 is deterministic and inspectable with `--dry-run`; only steps 2-4 cost tokens.
Rules and glossary meanings are never synthesised locally: inventing domain rules from
case titles would put unverified claims into the file every later run is grounded on.
"""
from __future__ import annotations

import collections
import logging
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Iterable

from .text_utils import tokenize, truncate

if TYPE_CHECKING:  # pragma: no cover
    from .business_context import BusinessContext
    from .llm import LLM
    from .sources.testrail import TestRailCase

log = logging.getLogger("qa_harness.seed")

# Tokens that are everywhere in a QA corpus and so cluster nothing.
_QA_NOISE = {
    "verify", "validate", "check", "ensure", "confirm", "test", "tests", "testing",
    "case", "cases", "should", "when", "then", "given", "user", "users", "able",
    "correct", "correctly", "properly", "successfully", "display", "displayed",
    "displays", "show", "shown", "shows", "page", "screen", "field", "fields",
    "button", "value", "values", "data", "new", "old", "app", "apps",
    # Process/tracker vocabulary: it groups cases by when they were written, not by feature.
    "sprint", "bug", "story", "regression", "sanity", "smoke", "uat", "dev", "prod",
    "nlosi", "ticket", "jira", "defect", "retest", "pass", "fail", "failed", "passed",
    "scenario", "step", "steps", "precondition", "expected", "result", "results",
}

# Recorded as the "source" of every seeded term/rule, so BUSINESS_CONTEXT.md shows at a
# glance what came from the historical suite rather than from a ticket.
SEED_SOURCE = "testrail-seed"

SEED_TOOL = "submit_business_knowledge"
SEED_SCHEMA = {
    "type": "object",
    "properties": {
        "feature_area": {
            "type": "string",
            "description": "Stable business feature area name for this group of cases, e.g. 'Down Payment Calculation'. Title case, no ticket ids.",
        },
        "area_summary": {
            "type": "string",
            "description": "One or two sentences describing the feature area from a business point of view.",
        },
        "glossary": {
            "type": "array",
            "description": "Domain terms and acronyms that appear in these cases and whose meaning is evident FROM the cases (e.g. AF, DP, LOE, APC, ITIN). Omit any term you would have to guess at.",
            "items": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "meaning": {"type": "string", "description": "Plain-English meaning, grounded in how the cases use it."},
                },
                "required": ["term", "meaning"],
            },
        },
        "rules": {
            "type": "array",
            "description": "Durable business rules the cases demonstrate: thresholds, precedence, eligibility, state transitions. Concrete values, not test logistics. Omit anything the cases do not actually state.",
            "items": {
                "type": "object",
                "properties": {
                    "area": {"type": "string", "description": "Feature area the rule belongs to; usually the feature_area above."},
                    "rule": {"type": "string", "description": "One self-contained statement, e.g. 'An application is auto-declined when the amount financed exceeds the state maximum.'"},
                },
                "required": ["area", "rule"],
            },
        },
    },
    "required": ["feature_area", "area_summary", "glossary", "rules"],
}

SEED_SYSTEM = """\
You are a senior QA analyst reverse-engineering durable domain knowledge from an existing \
regression suite at First Help Financial, an auto-lending company.

You are shown a sample of real test cases that belong to one cluster. Extract only knowledge \
that is DURABLE and EVIDENT in the cases:
- business rules: thresholds, precedence, eligibility, state transitions, calculations;
- glossary: domain terms and acronyms, with meanings grounded in the cases' own usage.

Hard constraints:
- Never invent a rule, a threshold or a meaning that the cases do not show. Omit it instead.
  An empty list is a correct answer when the sample does not support anything.
- Do not record test logistics (login steps, navigation, environments, test data accounts).
- Do not record ticket ids, case ids or suite names as rules.
- Prefer one precise rule over three vague ones."""


def seed_prompt(cluster: "Cluster", sample: list["TestRailCase"], existing_areas: list[str]) -> str:
    cases = "\n\n".join(_render_case(c, i) for i, c in enumerate(sample, 1))
    known = ", ".join(existing_areas) if existing_areas else "(none yet)"
    return f"""\
CLUSTER KEYWORDS: {', '.join(cluster.keywords)}
CLUSTER SIZE: {cluster.size} cases in the suite ({len(sample)} sampled below)
EXISTING FEATURE AREAS (reuse a name verbatim if this cluster matches one): {known}

SAMPLED TEST CASES
------------------
{cases}

TASK: Name this feature area, summarise it, and extract the durable glossary terms and \
business rules these cases demonstrate. Follow the hard constraints in your instructions: \
omit anything the cases do not actually support."""


def _render_case(case: "TestRailCase", n: int) -> str:
    parts = [f"[{n}] {case.title}"]
    for label, text in (("Pre-Condition", case.preconditions), ("Steps", case.steps), ("Expected", case.expected)):
        text = (text or "").strip()
        if text:
            parts.append(f"  {label}: {truncate(text, 420)}")
    return "\n".join(parts)


@dataclass
class Cluster:
    keywords: list[str]
    case_idx: list[int]

    @property
    def size(self) -> int:
        return len(self.case_idx)


def _content_tokens(case: "TestRailCase") -> list[str]:
    # Title carries the feature vocabulary; section too when the export has one.
    raw = tokenize(f"{case.title} {case.title} {case.section}")
    return [t for t in raw if t not in _QA_NOISE and not _looks_like_id(t)]


def _looks_like_id(token: str) -> bool:
    # NLOSI-918, API-APPS-FN-024, S4-037, C12345, 4_el_2099_ ... identifiers, not vocabulary.
    # Any token carrying a digit is an id or a literal test value; neither names a feature.
    return any(ch.isdigit() for ch in token)


def build_clusters(cases: list["TestRailCase"], max_clusters: int = 24, min_size: int = 15) -> list[Cluster]:
    """Group cases by their most distinctive shared keyword.

    Deliberately simple and deterministic: pick the most frequent content keywords, then
    assign each case to the candidate keyword it uses most distinctively. Good enough to
    give the model coherent samples, and inspectable with --dry-run.
    """
    doc_tokens = [set(_content_tokens(c)) for c in cases]
    freq = collections.Counter(t for toks in doc_tokens for t in toks)
    # Drop tokens so common they carry no signal, and hapaxes.
    ceiling = max(min_size, int(len(cases) * 0.25))
    candidates = [t for t, n in freq.most_common() if min_size <= n <= ceiling]
    if not candidates:
        candidates = [t for t, _ in freq.most_common(max_clusters)]
    chosen = candidates[:max_clusters]
    rank = {t: i for i, t in enumerate(chosen)}
    if not chosen:
        return []

    buckets: dict[str, list[int]] = collections.defaultdict(list)
    for i, toks in enumerate(doc_tokens):
        hits = [t for t in toks if t in rank]
        if not hits:
            continue
        # Rarest candidate token wins: it is the most distinctive thing the case says.
        buckets[min(hits, key=lambda t: (freq[t], rank[t]))].append(i)

    clusters = [Cluster(keywords=_cluster_keywords(k, [doc_tokens[i] for i in idx], freq), case_idx=idx)
                for k, idx in buckets.items() if len(idx) >= min_size]
    clusters.sort(key=lambda c: c.size, reverse=True)
    return clusters


def _cluster_keywords(primary: str, member_tokens: list[set[str]], freq: collections.Counter, limit: int = 6) -> list[str]:
    local = collections.Counter(t for toks in member_tokens for t in toks)
    # Over-represented inside the cluster relative to the corpus.
    scored = sorted(local.items(), key=lambda kv: kv[1] / (freq[kv[0]] or 1) * kv[1], reverse=True)
    out = [primary] + [t for t, _ in scored if t != primary][: limit - 1]
    return out


def sample_cluster(cases: list["TestRailCase"], cluster: Cluster, size: int) -> list["TestRailCase"]:
    """Pick a spread of cases: greedy least-overlap against what is already picked."""
    pool = [cases[i] for i in cluster.case_idx]
    if len(pool) <= size:
        return pool
    # Prefer cases with real step/expected bodies - empty ones teach the model nothing.
    pool.sort(key=lambda c: len((c.steps or "") + (c.expected or "")), reverse=True)
    pool = pool[: max(size * 8, 80)]
    toks = [set(_content_tokens(c)) for c in pool]
    picked_idx = [0]
    seen = set(toks[0])
    remaining = set(range(1, len(pool)))
    while len(picked_idx) < size and remaining:
        best = max(remaining, key=lambda i: len(toks[i] - seen))
        picked_idx.append(best)
        seen |= toks[best]
        remaining.discard(best)
    return [pool[i] for i in picked_idx]


def seed_from_cases(cases: list["TestRailCase"], business: "BusinessContext", llm: "LLM",
                    max_clusters: int = 24, per_cluster: int = 25, min_size: int = 15,
                    on_progress=None) -> dict[str, Any]:
    clusters = build_clusters(cases, max_clusters=max_clusters, min_size=min_size)
    totals = {"clusters": len(clusters), "areas": 0, "glossary_added": 0, "rules_added": 0, "failed": 0}
    for n, cluster in enumerate(clusters, 1):
        sample = sample_cluster(cases, cluster, per_cluster)
        existing = [a["name"] for a in business.data["areas"]]
        if on_progress:
            on_progress(n, len(clusters), cluster, len(sample))
        try:
            result = llm.call_tool(SEED_SYSTEM, seed_prompt(cluster, sample, existing),
                                   SEED_TOOL, "Record durable business knowledge from this cluster.", SEED_SCHEMA)
        except Exception as exc:  # one bad cluster must not lose the rest
            log.warning("cluster %d (%s) failed: %s", n, cluster.keywords[0], exc)
            totals["failed"] += 1
            continue
        changes = business.apply_updates(
            ticket_key=SEED_SOURCE, ticket_title=f"TestRail cluster: {cluster.keywords[0]}",
            feature_area=result.get("feature_area") or "General",
            updates={"area_summary": result.get("area_summary", ""),
                     "glossary": result.get("glossary", []),
                     "rules": result.get("rules", [])},
            stats={"test_cases": cluster.size}, command="seed-context",
        )
        totals["areas"] += 1
        totals["glossary_added"] += changes["glossary_added"]
        totals["rules_added"] += changes["rules_added"]
    return totals
