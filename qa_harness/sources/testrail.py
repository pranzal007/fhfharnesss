"""TestRail source of truth (historical baseline - may be outdated).

Cases are pulled once with `qagen testrail sync` (API) or `qagen testrail import <csv>` and
cached locally, so generation runs are fast and work even when TestRail is unreachable.
Relevance: cases whose References field contains the Jira key come first, then BM25 ranking.
"""
from __future__ import annotations

import csv
import hashlib
import json
import logging
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import requests

from ..config import Settings
from ..text_utils import BM25Index, normalize_for_dedupe, truncate

log = logging.getLogger("qa_harness.testrail")


class TestRailError(RuntimeError):
    pass


@dataclass
class TestRailCase:
    case_id: str            # "C1234" (empty for CSV rows without IDs)
    title: str
    section: str = ""
    preconditions: str = ""
    steps: str = ""
    expected: str = ""
    refs: str = ""
    updated_on: int | None = None
    source: str = "api"

    @property
    def uid(self) -> str:
        if self.case_id:
            return self.case_id
        # No ID column (some CSV exports omit it): identify by content, not title alone.
        # Exports routinely reuse a title ("Test plan") for dozens of unrelated cases, and
        # keying on the title alone silently collapsed them into one.
        body = "\x1f".join(normalize_for_dedupe(p) for p in
                           (self.title, self.section, self.preconditions, self.steps, self.expected))
        return "sha:" + hashlib.sha1(body.encode("utf-8")).hexdigest()[:16]

    def index_text(self) -> str:
        # Title and section weighted x2: they carry the feature vocabulary.
        return " ".join([self.title, self.title, self.section, self.section, self.preconditions, self.steps, self.expected])

    def to_prompt(self, max_chars: int = 1400) -> str:
        age = ""
        if self.updated_on:
            days = int((time.time() - self.updated_on) / 86400)
            age = f" | last updated {days} days ago"
        header = f"[{self.case_id or 'no-id'}] {self.title}  (section: {self.section or '-'}{age}{' | refs: ' + self.refs if self.refs else ''})"
        body = f"Pre-Condition:\n{self.preconditions}\nSteps:\n{self.steps}\nExpected Result:\n{self.expected}"
        return truncate(header + "\n" + body, max_chars)


# --------------------------------------------------------------------------- API
class TestRailClient:
    def __init__(self, settings: Settings):
        self.s = settings
        self.session = requests.Session()
        self.session.auth = (settings.testrail_user, settings.testrail_api_key)
        self.session.headers.update({"Content-Type": "application/json"})
        self.session.verify = settings.requests_verify

    def _get(self, endpoint: str, **params: Any) -> Any:
        # TestRail URLs look like: https://x.testrail.io/index.php?/api/v2/get_cases/1&suite_id=2
        url = f"{self.s.testrail_url}/index.php?/api/v2/{endpoint}"
        url += "".join(f"&{k}={v}" for k, v in params.items() if v not in (None, ""))
        try:
            resp = self.session.get(url, timeout=60)
        except requests.exceptions.SSLError as exc:
            raise TestRailError(f"TLS error talking to TestRail ({exc}). Set SSL_CA_BUNDLE in .env.") from exc
        except requests.RequestException as exc:
            raise TestRailError(f"Network error talking to TestRail: {exc}") from exc
        if resp.status_code == 429:
            time.sleep(int(resp.headers.get("Retry-After", "5")))
            return self._get(endpoint, **params)
        if resp.status_code >= 400:
            raise TestRailError(f"TestRail {resp.status_code} for {endpoint}: {resp.text[:300]}")
        return resp.json()

    def _paged(self, endpoint: str, key: str, **params: Any) -> list[dict]:
        items: list[dict] = []
        offset = 0
        while True:
            data = self._get(endpoint, limit=250, offset=offset, **params)
            if isinstance(data, list):         # very old TestRail versions: un-paginated list
                return data
            batch = data.get(key, [])
            items.extend(batch)
            if not (data.get("_links") or {}).get("next") or not batch:
                return items
            offset += len(batch)

    def fetch_all_cases(self) -> list[TestRailCase]:
        pid, sid = self.s.testrail_project_id, self.s.testrail_suite_id or None
        sections = {s["id"]: s for s in self._paged(f"get_sections/{pid}", "sections", suite_id=sid)}

        def section_path(section_id: int | None) -> str:
            parts, seen = [], set()
            while section_id and section_id in sections and section_id not in seen:
                seen.add(section_id)
                parts.append(sections[section_id].get("name", ""))
                section_id = sections[section_id].get("parent_id")
            return " > ".join(reversed(parts))

        raw_cases = self._paged(f"get_cases/{pid}", "cases", suite_id=sid)
        return [case_from_api(c, section_path(c.get("section_id"))) for c in raw_cases]


def case_from_api(raw: dict[str, Any], section: str = "") -> TestRailCase:
    steps, expected = raw.get("custom_steps") or "", raw.get("custom_expected") or ""
    separated = raw.get("custom_steps_separated")
    if separated:
        steps = "\n".join((s.get("content") or "").strip() for s in separated if s.get("content"))
        exp_parts = [(s.get("expected") or "").strip() for s in separated if s.get("expected")]
        expected = expected or "\n".join(exp_parts)
    return TestRailCase(
        case_id=f"C{raw.get('id')}",
        title=raw.get("title", ""),
        section=section,
        preconditions=raw.get("custom_preconds") or "",
        steps=steps,
        expected=expected,
        refs=raw.get("refs") or "",
        updated_on=raw.get("updated_on"),
        source="api",
    )


# --------------------------------------------------------------------------- CSV
_HEADER_ALIASES = {
    "case_id": {"id", "case id", "caseid", "c id"},
    "title": {"title", "test case", "case title"},
    "section": {"section", "section hierarchy", "suite / section"},
    "preconditions": {"pre-condition", "pre-conditions", "precondition", "preconditions", "pre condition"},
    "steps": {"steps", "steps (step)", "test steps"},
    "expected": {"expected result", "expected results", "expected", "steps (expected result)", "expected result (step)"},
    "refs": {"references", "refs", "reference", "jira"},
}


def load_cases_from_csv(path: Path) -> list[TestRailCase]:
    with path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.DictReader(fh)
        mapping: dict[str, str] = {}
        for header in reader.fieldnames or []:
            norm = header.strip().lower()
            for target, aliases in _HEADER_ALIASES.items():
                if norm in aliases and target not in mapping:
                    mapping[target] = header
        if "title" not in mapping:
            raise TestRailError(f"{path}: no 'Title' column found (headers: {reader.fieldnames})")
        cases = []
        for row in reader:
            get = lambda k: (row.get(mapping[k]) or "").strip() if k in mapping else ""  # noqa: E731
            title = get("title")
            if not title:
                continue
            cid = get("case_id")
            if cid and not cid.upper().startswith("C"):
                cid = f"C{cid}"
            cases.append(TestRailCase(
                case_id=cid.upper() if cid else "", title=title, section=get("section"),
                preconditions=get("preconditions"), steps=get("steps"), expected=get("expected"),
                refs=get("refs"), source=f"csv:{path.name}",
            ))
        return cases


# --------------------------------------------------------------------------- store
class TestRailStore:
    def __init__(self, settings: Settings):
        self.s = settings
        self.path = settings.testrail_cache_path
        self.cases: list[TestRailCase] = []
        self.meta: dict[str, Any] = {}
        self._index: BM25Index | None = None
        self.load()

    def load(self) -> None:
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.cases = [TestRailCase(**c) for c in data.get("cases", [])]
            self.meta = data.get("meta", {})
        self._index = None

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.meta["saved_at"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self.meta["count"] = len(self.cases)
        self.path.write_text(json.dumps({"meta": self.meta, "cases": [asdict(c) for c in self.cases]}, indent=1), encoding="utf-8")
        self._index = None

    def merge(self, new_cases: list[TestRailCase]) -> tuple[int, int]:
        by_uid = {c.uid: i for i, c in enumerate(self.cases)}
        added = updated = 0
        for case in new_cases:
            if case.uid in by_uid:
                self.cases[by_uid[case.uid]] = case
                updated += 1
            else:
                by_uid[case.uid] = len(self.cases)
                self.cases.append(case)
                added += 1
        return added, updated

    def sync_from_api(self) -> tuple[int, int]:
        if not self.s.testrail_api_enabled:
            raise TestRailError("TestRail API not configured (TESTRAIL_URL/USER/API_KEY/PROJECT_ID).")
        fetched = TestRailClient(self.s).fetch_all_cases()
        # API is authoritative for API-sourced rows: drop stale API rows, keep CSV imports.
        self.cases = [c for c in self.cases if c.source != "api"]
        result = self.merge(fetched)
        self.meta["last_api_sync"] = time.strftime("%Y-%m-%d %H:%M:%S")
        self.save()
        return result

    def import_csv(self, path: Path) -> tuple[int, int]:
        cases = load_cases_from_csv(path)
        # Re-importing the same file replaces its previous rows rather than layering a
        # second copy on top (uids change if the export's columns change).
        source = f"csv:{path.name}"
        self.cases = [c for c in self.cases if c.source != source]
        result = self.merge(cases)
        self.save()
        return result

    def find_relevant(self, ticket_key: str, query: str, top_k: int | None = None) -> list[tuple[TestRailCase, float, str]]:
        top_k = top_k or self.s.testrail_top_k
        if not self.cases:
            return []
        key = ticket_key.upper()
        linked = [(c, 100.0, f"References contains {key}") for c in self.cases if key in (c.refs or "").upper()]
        linked_ids = {c.uid for c, _, _ in linked}
        if self._index is None:
            self._index = BM25Index((c.uid, c.index_text()) for c in self.cases)
        by_uid = {c.uid: c for c in self.cases}
        ranked = [
            (by_uid[uid], score, "keyword match")
            for uid, score in self._index.score(query, top_k=top_k * 2, min_score=1.0)
            if uid not in linked_ids
        ]
        return (linked + ranked)[:top_k]
