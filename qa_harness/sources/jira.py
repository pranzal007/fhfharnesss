"""Jira source of truth.

The script talks to Jira Cloud's REST API (API token auth) - the same data the Atlassian MCP
exposes in chat, but usable headlessly from VS Code tasks, the CLI and CI. Every fetched ticket
is cached under .cache/jira/<KEY>.json so `--offline` works and runs are reproducible.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import requests

from ..config import Settings

log = logging.getLogger("qa_harness.jira")

KEY_RE = re.compile(r"^[A-Z][A-Z0-9]+-\d+$", re.I)
URL_RE = re.compile(r"https?://[^\s)\]>|\"']+")
AC_HEADING_RE = re.compile(
    r"acceptance criteria|expected behaviou?r|expected result|requirements?|current behaviou?r|"
    r"support team'?s analysis|definition of done|scope|business rules?",
    re.I,
)


class JiraError(RuntimeError):
    pass


@dataclass
class JiraComment:
    author: str
    created: str
    body: str


@dataclass
class JiraTicket:
    key: str
    summary: str
    issue_type: str = ""
    status: str = ""
    priority: str = ""
    description: str = ""
    acceptance_criteria_field: str = ""
    comments: list[JiraComment] = field(default_factory=list)   # newest first
    labels: list[str] = field(default_factory=list)
    components: list[str] = field(default_factory=list)
    links: list[str] = field(default_factory=list)              # remote links + URLs in text
    linked_issues: list[str] = field(default_factory=list)      # "EL-1 (blocks): summary"
    sprint: str = ""
    qa_assignee: str = ""
    url: str = ""

    @property
    def design_links(self) -> list[str]:
        return [u for u in self.links if "figma.com" in u or "lucid" in u]

    @property
    def extracted_acceptance_criteria(self) -> list[str]:
        if self.acceptance_criteria_field.strip():
            return _lines_as_items(self.acceptance_criteria_field)
        return extract_acceptance_criteria(self.description)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> "JiraTicket":
        data = dict(data)
        data["comments"] = [JiraComment(**c) for c in data.get("comments", [])]
        known = {f for f in cls.__dataclass_fields__}
        return cls(**{k: v for k, v in data.items() if k in known})


# --------------------------------------------------------------------------- ADF
def adf_to_text(node: Any, _list_prefix: str = "") -> str:
    """Convert Atlassian Document Format to readable text, preserving bold + list markers
    (bold headings are how FHF tickets mark their acceptance-criteria sections)."""
    if node is None:
        return ""
    if isinstance(node, str):
        return node
    if isinstance(node, list):
        return "".join(adf_to_text(n, _list_prefix) for n in node)

    ntype = node.get("type")
    content = node.get("content", [])
    attrs = node.get("attrs", {}) or {}

    if ntype == "text":
        text = node.get("text", "")
        marks = {m.get("type") for m in node.get("marks", []) or []}
        for m in node.get("marks", []) or []:
            if m.get("type") == "link" and m.get("attrs", {}).get("href") and m["attrs"]["href"] not in text:
                text = f"{text} ({m['attrs']['href']})"
        if "strong" in marks and text.strip():
            text = f"**{text}**"
        if "code" in marks:
            text = f"`{text}`"
        return text
    if ntype == "hardBreak":
        return "\n"
    if ntype == "heading":
        level = int(attrs.get("level", 2))
        return "#" * level + " " + adf_to_text(content).strip() + "\n\n"
    if ntype == "paragraph":
        return adf_to_text(content).strip() + "\n\n"
    if ntype in ("bulletList", "orderedList"):
        lines = []
        for i, item in enumerate(content, start=1):
            marker = f"{i}." if ntype == "orderedList" else "-"
            body = adf_to_text(item.get("content", []), _list_prefix + "  ").strip()
            body = body.replace("\n\n", "\n").replace("\n", "\n" + _list_prefix + "  ")
            lines.append(f"{_list_prefix}{marker} {body}")
        return "\n".join(lines) + "\n\n"
    if ntype == "taskList":
        lines = []
        for item in content:
            done = (item.get("attrs") or {}).get("state") == "DONE"
            lines.append(f"- [{'x' if done else ' '}] {adf_to_text(item.get('content', [])).strip()}")
        return "\n".join(lines) + "\n\n"
    if ntype == "codeBlock":
        return "```\n" + adf_to_text(content) + "\n```\n\n"
    if ntype == "blockquote":
        return "> " + adf_to_text(content).strip().replace("\n", "\n> ") + "\n\n"
    if ntype == "table":
        rows = []
        for row in content:
            cells = [adf_to_text(c.get("content", [])).strip().replace("\n", " ") for c in row.get("content", [])]
            rows.append("| " + " | ".join(cells) + " |")
        return "\n".join(rows) + "\n\n"
    if ntype == "mention":
        return "@" + str(attrs.get("text", "")).lstrip("@")
    if ntype in ("inlineCard", "blockCard", "embedCard"):
        return str(attrs.get("url", "")) + " "
    if ntype in ("media", "mediaSingle", "mediaGroup"):
        return "[image]\n"
    if ntype == "emoji":
        return str(attrs.get("text", ""))
    if ntype == "rule":
        return "\n---\n"
    return adf_to_text(content, _list_prefix)


# --------------------------------------------------------------------------- AC extraction
def _lines_as_items(text: str) -> list[str]:
    items = []
    for line in text.splitlines():
        clean = re.sub(r"^\s*(?:[-*•]|\d+[.)]|\[[ xX]\])\s*", "", line).strip()
        clean = clean.strip("*").strip()
        if len(clean) > 3:
            items.append(clean)
    return items


def extract_acceptance_criteria(description: str) -> list[str]:
    """FHF tickets keep ACs inside the description. Three strategies, in order:
    1. Bold `**Heading:**` / markdown `## Heading` sections matching AC-like headings.
    2. Plain heading lines (e.g. "Acceptance Criteria:") followed by a block.
    3. Bullet / checkbox / numbered lines (needs >= 2) as a last resort.
    """
    if not description or not description.strip():
        return []
    lines = description.splitlines()

    def is_heading(line: str) -> bool:
        s = line.strip()
        if not s:
            return False
        bold = re.match(r"^\*\*(.+?)\*\*:?\s*$", s) or re.match(r"^#{1,6}\s+(.+)$", s)
        plain = re.match(r"^([A-Za-z' ]{3,60}):\s*$", s)
        m = bold or plain
        return bool(m and AC_HEADING_RE.search(m.group(1)))

    def is_any_heading(line: str) -> bool:
        s = line.strip()
        return bool(re.match(r"^\*\*[^*]+\*\*:?\s*$", s) or re.match(r"^#{1,6}\s+", s) or re.match(r"^[A-Z][A-Za-z' ]{2,60}:\s*$", s))

    # Strategies 1 + 2
    collected: list[str] = []
    i = 0
    while i < len(lines):
        if is_heading(lines[i]):
            block = []
            i += 1
            while i < len(lines) and not is_any_heading(lines[i]):
                block.append(lines[i])
                i += 1
            collected.extend(_lines_as_items("\n".join(block)))
            continue
        i += 1
    if collected:
        return _dedupe(collected)

    # Strategy 3
    bullets = [l for l in lines if re.match(r"^\s*(?:[-*•]|\d+[.)]|- \[[ xX]\])\s+\S", l)]
    if len(bullets) >= 2:
        return _dedupe(_lines_as_items("\n".join(bullets)))
    return []


def _dedupe(items: list[str]) -> list[str]:
    seen, out = set(), []
    for item in items:
        k = item.lower()
        if k not in seen:
            seen.add(k)
            out.append(item)
    return out


# --------------------------------------------------------------------------- client
class JiraClient:
    def __init__(self, settings: Settings):
        self.settings = settings
        self.base = settings.jira_base_url
        self.session = requests.Session()
        self.session.auth = (settings.jira_email, settings.jira_api_token)
        self.session.headers.update({"Accept": "application/json", "Content-Type": "application/json"})
        self.session.verify = settings.requests_verify
        self.cache_dir: Path = settings.jira_cache_dir

    # -- low level
    def _request(self, method: str, path: str, **kwargs) -> Any:
        url = f"{self.base}{path}"
        try:
            resp = self.session.request(method, url, timeout=45, **kwargs)
        except requests.exceptions.SSLError as exc:
            raise JiraError(
                f"TLS error talking to Jira ({exc}). If your laptop uses corporate TLS inspection, "
                "set SSL_CA_BUNDLE in .env to the company root CA (.pem)."
            ) from exc
        except requests.RequestException as exc:
            raise JiraError(f"Network error talking to Jira: {exc}") from exc
        if resp.status_code == 401:
            raise JiraError("Jira returned 401 - check JIRA_EMAIL / JIRA_API_TOKEN.")
        if resp.status_code == 403:
            raise JiraError(f"Jira returned 403 for {path} - your account lacks permission.")
        if resp.status_code == 404:
            raise JiraError(f"Jira returned 404 for {path} - ticket/endpoint not found.")
        if resp.status_code >= 400:
            raise JiraError(f"Jira {resp.status_code} for {path}: {resp.text[:300]}")
        return resp.json() if resp.content else {}

    # -- tickets
    def get_ticket(self, key: str, offline: bool = False) -> JiraTicket:
        key = key.strip().upper()
        if not KEY_RE.match(key):
            raise JiraError(f"'{key}' is not a valid Jira key (expected e.g. EL-7952).")
        cache_file = self.cache_dir / f"{key}.json"
        if offline:
            if not cache_file.exists():
                raise JiraError(f"--offline: no cached copy of {key} at {cache_file}")
            return JiraTicket.from_json(json.loads(cache_file.read_text(encoding="utf-8")))

        raw = self._request("GET", f"/rest/api/3/issue/{key}", params={"fields": "*all", "expand": "names"})
        ticket = self._parse_issue(raw)
        try:
            remote = self._request("GET", f"/rest/api/3/issue/{key}/remotelink")
            for link in remote or []:
                url = (link.get("object") or {}).get("url")
                if url and url not in ticket.links:
                    ticket.links.append(url)
        except JiraError as exc:
            log.debug("remote links unavailable: %s", exc)

        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(json.dumps(ticket.to_json(), indent=2), encoding="utf-8")
        return ticket

    def _parse_issue(self, raw: dict[str, Any]) -> JiraTicket:
        f = raw.get("fields", {}) or {}
        names = raw.get("names", {}) or {}
        by_name = {str(v).lower(): k for k, v in names.items()}

        description = adf_to_text(f.get("description")) if isinstance(f.get("description"), dict) else (f.get("description") or "")

        comments_raw = ((f.get("comment") or {}).get("comments")) or []
        comments_raw = sorted(comments_raw, key=lambda c: c.get("created", ""), reverse=True)
        comments = [
            JiraComment(
                author=(c.get("author") or {}).get("displayName", "unknown"),
                created=c.get("created", "")[:16].replace("T", " "),
                body=(adf_to_text(c.get("body")) if isinstance(c.get("body"), dict) else str(c.get("body", ""))).strip(),
            )
            for c in comments_raw[: self.settings.jira_max_comments]
        ]

        ac_text = ""
        ac_field = self.settings.jira_ac_field or by_name.get("acceptance criteria", "")
        if ac_field and f.get(ac_field):
            val = f[ac_field]
            ac_text = adf_to_text(val) if isinstance(val, (dict, list)) else str(val)

        sprint = ""
        sprint_field = by_name.get("sprint")
        sprint_val = f.get(sprint_field) if sprint_field else None
        if isinstance(sprint_val, list) and sprint_val:
            active = [s for s in sprint_val if isinstance(s, dict) and s.get("state") == "active"]
            chosen = (active or sprint_val)[-1]
            sprint = chosen.get("name", "") if isinstance(chosen, dict) else str(chosen)

        qa = ""
        qa_field = by_name.get("qa assignee")
        qa_val = f.get(qa_field) if qa_field else None
        if isinstance(qa_val, dict):
            qa = qa_val.get("displayName", "")
        elif isinstance(qa_val, list) and qa_val:
            qa = ", ".join(v.get("displayName", "") for v in qa_val if isinstance(v, dict))

        linked = []
        for link in f.get("issuelinks", []) or []:
            ltype = (link.get("type") or {})
            other = link.get("outwardIssue") or link.get("inwardIssue") or {}
            rel = ltype.get("outward") if link.get("outwardIssue") else ltype.get("inward")
            if other:
                linked.append(f"{other.get('key')} ({rel}): {(other.get('fields') or {}).get('summary', '')}")

        text_blob = description + "\n" + "\n".join(c.body for c in comments)
        links = list(dict.fromkeys(URL_RE.findall(text_blob)))

        return JiraTicket(
            key=raw.get("key", ""),
            summary=f.get("summary", ""),
            issue_type=(f.get("issuetype") or {}).get("name", ""),
            status=(f.get("status") or {}).get("name", ""),
            priority=(f.get("priority") or {}).get("name", ""),
            description=description.strip(),
            acceptance_criteria_field=ac_text.strip(),
            comments=comments,
            labels=f.get("labels", []) or [],
            components=[c.get("name", "") for c in f.get("components", []) or []],
            links=links,
            linked_issues=linked,
            sprint=sprint,
            qa_assignee=qa,
            url=f"{self.base}/browse/{raw.get('key', '')}",
        )

    # -- search
    def search_keys(self, jql: str, max_results: int = 100) -> list[tuple[str, str]]:
        body = {"jql": jql, "fields": ["summary"], "maxResults": min(max_results, 100)}
        try:
            data = self._request("POST", "/rest/api/3/search/jql", data=json.dumps(body))
        except JiraError as exc:
            if "404" not in str(exc) and "410" not in str(exc):
                raise
            data = self._request("POST", "/rest/api/3/search", data=json.dumps(body))
        return [(i["key"], (i.get("fields") or {}).get("summary", "")) for i in data.get("issues", [])]

    def sprint_ticket_keys(self, sprint: str, project: str, qa_assignee: str = "") -> list[tuple[str, str]]:
        """Single combined query (never merge broader queries - that over-fetches other squads)."""
        jql = f'project = {project} AND sprint = "{sprint}"'
        if qa_assignee:
            jql += f' AND "QA Assignee" = "{qa_assignee}"'
        results = self.search_keys(jql + " ORDER BY key DESC")
        if not results and qa_assignee:
            log.warning('"QA Assignee" filter returned 0 - falling back to all tickets in "%s".', sprint)
            results = self.search_keys(f'project = {project} AND sprint = "{sprint}" ORDER BY key DESC')
        return results
