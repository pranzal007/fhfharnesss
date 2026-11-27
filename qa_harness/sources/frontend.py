"""Frontend source of truth (fhf-dashboard) - what is actually implemented.

Indexes the local repo, ranks files against the ticket, and extracts what QA and automation
need: data-testid / data-cy selectors, UI labels, routes and API endpoints (for cy.intercept).
The full selector inventory is also used by the flake linter to reject invented selectors.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from ..text_utils import BM25Index, tokenize

log = logging.getLogger("qa_harness.frontend")

CODE_EXTS = {".ts", ".tsx", ".js", ".jsx", ".vue", ".html", ".graphql", ".gql", ".mjs"}
SKIP_DIRS = {"node_modules", "dist", "build", ".git", "coverage", ".next", "out", "storybook-static",
             "__snapshots__", ".turbo", ".cache", "public", "vendor"}
SKIP_SUFFIXES = (".min.js", ".d.ts", ".map")
MAX_FILE_BYTES = 300_000

TESTID_RE = re.compile(r"""data-(?:testid|test-id|test|cy|qa)\s*=\s*\{?\s*["'`]([^"'`$]+)["'`]""")
ARIA_RE = re.compile(r"""aria-label\s*=\s*\{?\s*["'`]([^"'`$]{2,80})["'`]""")
LABEL_RE = re.compile(r"""\b(?:label|title|placeholder|header|headerName)\s*[:=]\s*\{?\s*["'`]([^"'`$]{2,80})["'`]""")
ROUTE_RE = re.compile(r"""\bpath\s*[:=]\s*\{?\s*["'`](/[^"'`\s]*)["'`]""")
API_RE = re.compile(
    r"""(?:\.(?:get|post|put|patch|delete)\s*(?:<[^>]*>)?\(\s*|fetch\(\s*|url\s*:\s*)[`'"]([^`'"]*?/[^`'"]+)[`'"]"""
)
API_LITERAL_RE = re.compile(r"""[`'"]((?:\$\{[^}]+\})?/(?:api|v\d)/[^`'"\s]+)[`'"]""")


@dataclass
class FrontendContext:
    repo: str
    files: list[tuple[str, str]] = field(default_factory=list)       # (relative path, snippet)
    test_ids: list[tuple[str, str]] = field(default_factory=list)    # (id, file) for relevant files
    labels: list[str] = field(default_factory=list)
    routes: list[str] = field(default_factory=list)
    api_endpoints: list[str] = field(default_factory=list)
    inventory: set[str] = field(default_factory=set)                 # every test id in the repo

    def render(self, include_code: bool = True) -> str:
        parts = [f"Repository: {self.repo}"]
        if self.routes:
            parts.append("Routes:\n" + "\n".join(f"- {r}" for r in self.routes[:40]))
        if self.api_endpoints:
            parts.append("API endpoints called by relevant files (use for cy.intercept aliases):\n"
                         + "\n".join(f"- {a}" for a in self.api_endpoints[:60]))
        if self.test_ids:
            parts.append("Test IDs in relevant files (data-testid / data-cy) - the ONLY selectors automation may use:\n"
                         + "\n".join(f"- {tid}   ({f})" for tid, f in self.test_ids[:200]))
        else:
            parts.append("Test IDs in relevant files: NONE FOUND - automation must request test ids from devs.")
        if self.labels:
            parts.append("UI labels / titles / placeholders (exact on-screen wording):\n"
                         + "\n".join(f"- {l}" for l in self.labels[:120]))
        if include_code:
            for rel, snippet in self.files:
                parts.append(f"--- FILE: {rel} ---\n{snippet}")
        return "\n\n".join(parts)


class FrontendIndex:
    def __init__(self, repo_path: Path, include_dirs: list[str] | None = None):
        self.repo = repo_path
        self.include_dirs = include_dirs or ["src"]
        self.texts: dict[str, str] = {}
        self.inventory: dict[str, list[str]] = {}
        self._index: BM25Index | None = None

    def build(self) -> "FrontendIndex":
        roots = [self.repo / d for d in self.include_dirs if (self.repo / d).exists()] or [self.repo]
        for root in roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
                for name in filenames:
                    p = Path(dirpath) / name
                    if p.suffix not in CODE_EXTS or name.endswith(SKIP_SUFFIXES):
                        continue
                    if ".test." in name or ".spec." in name or ".stories." in name:
                        continue
                    try:
                        if p.stat().st_size > MAX_FILE_BYTES:
                            continue
                        text = p.read_text(encoding="utf-8", errors="ignore")
                    except OSError:
                        continue
                    rel = str(p.relative_to(self.repo))
                    self.texts[rel] = text
                    for tid in TESTID_RE.findall(text):
                        self.inventory.setdefault(tid, []).append(rel)
        # Path parts are repeated so a file named TimeInCountryPanel.tsx ranks for "time in country".
        self._index = BM25Index((rel, (rel + " ") * 3 + text) for rel, text in self.texts.items())
        log.info("frontend index: %d files, %d test ids", len(self.texts), len(self.inventory))
        return self

    def relevant(self, query: str, top_files: int = 8, char_budget: int = 45000,
                 path_filter: str = "") -> FrontendContext:
        if self._index is None:
            self.build()
        ranked = self._index.score(query, top_k=top_files * 3, min_score=0.5)
        if path_filter:
            ranked = [(r, s) for r, s in ranked if path_filter in r] or ranked
        chosen = [rel for rel, _ in ranked[:top_files]]

        ctx = FrontendContext(repo=str(self.repo), inventory=set(self.inventory))
        q_tokens = set(tokenize(query))
        per_file = max(2500, char_budget // max(len(chosen), 1))
        for rel in chosen:
            text = self.texts[rel]
            ctx.files.append((rel, _snippet(text, q_tokens, per_file)))
            ctx.test_ids.extend((tid, rel) for tid in dict.fromkeys(TESTID_RE.findall(text)))
            ctx.labels.extend(LABEL_RE.findall(text) + ARIA_RE.findall(text))
            ctx.routes.extend(ROUTE_RE.findall(text))
            ctx.api_endpoints.extend(API_RE.findall(text) + API_LITERAL_RE.findall(text))
        ctx.labels = list(dict.fromkeys(ctx.labels))
        ctx.routes = list(dict.fromkeys(ctx.routes))
        ctx.api_endpoints = list(dict.fromkeys(a for a in ctx.api_endpoints if "/" in a))
        return ctx


def _snippet(text: str, q_tokens: set[str], budget: int, radius: int = 30) -> str:
    """Whole file if it fits; otherwise windows around the lines that mention ticket terms."""
    if len(text) <= budget:
        return text
    lines = text.splitlines()
    hits = [i for i, line in enumerate(lines) if q_tokens & set(tokenize(line))]
    if not hits:
        return text[:budget] + "\n…[truncated]"
    windows: list[list[int]] = []
    for i in hits:
        lo, hi = max(0, i - radius), min(len(lines), i + radius)
        if windows and lo <= windows[-1][1]:
            windows[-1][1] = max(windows[-1][1], hi)
        else:
            windows.append([lo, hi])
    out, used = [], 0
    for lo, hi in windows:
        chunk = f"// lines {lo + 1}-{hi}\n" + "\n".join(lines[lo:hi])
        if used + len(chunk) > budget:
            break
        out.append(chunk)
        used += len(chunk)
    return "\n// …\n".join(out) or text[:budget]
