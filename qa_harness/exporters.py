"""Writers for generated artifacts: TestRail CSV, acceptance criteria markdown, run report."""
from __future__ import annotations

import csv
import json
from pathlib import Path
from typing import Any

CSV_COLUMNS = ["Title", "Pre-Condition", "Steps", "Expected Result"]


def _join(items: list[str] | str, numbered: bool) -> str:
    if isinstance(items, str):
        items = [line for line in items.splitlines() if line.strip()]
    clean = [str(i).strip() for i in items if str(i).strip()]
    if numbered:
        return "\n".join(f"{n}. {text}" for n, text in enumerate(clean, start=1))
    return "\n".join(clean)


def testcase_rows(cases: list[dict[str, Any]], numbered: bool = False) -> list[dict[str, str]]:
    return [
        {
            "Title": c["title"].strip(),
            "Pre-Condition": _join(c.get("pre_conditions") or ["None"], numbered),
            "Steps": _join(c.get("steps") or [], numbered),
            "Expected Result": c.get("expected_result", "").strip(),
        }
        for c in cases
    ]


def write_testrail_csv(cases: list[dict[str, Any]], path: Path, numbered: bool = False) -> Path:
    """Exactly the team's TestRail import format: Title, Pre-Condition, Steps, Expected Result.
    Multi-line cells (one pre-condition / step per line) are quoted per RFC 4180."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=CSV_COLUMNS, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
        writer.writeheader()
        writer.writerows(testcase_rows(cases, numbered))
    return path


def write_json(data: Any, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return path


def acceptance_markdown(ticket: Any, acs: dict[str, Any]) -> str:
    lines = [f"# {ticket.key} - Acceptance Criteria", "", f"**{ticket.summary}**  ", f"Jira: {ticket.url}  ",
             f"Feature area: {acs.get('feature_area', '-')}", ""]
    if acs.get("area_summary"):
        lines += [acs["area_summary"], ""]
    lines += ["| ID | Acceptance criterion | Source |", "|---|---|---|"]
    for ac in acs.get("acceptance_criteria", []):
        lines.append(f"| {ac['id']} | {ac['statement'].replace('|', '/')} | {ac.get('source', '')} |")
    lines += ["", "## Gherkin", ""]
    for ac in acs.get("acceptance_criteria", []):
        lines += [f"**{ac['id']}**", "```gherkin", ac.get("gherkin", "").strip(), "```", ""]
    if acs.get("open_questions"):
        lines += ["## Open questions for PO / Dev", ""] + [f"- {q}" for q in acs["open_questions"]] + [""]
    return "\n".join(lines)


def report_markdown(ctx: Any, acs: dict[str, Any], tcs: list[dict[str, Any]] | None,
                    validation: list[str], business_changes: dict[str, int] | None, files: dict[str, str]) -> str:
    t = ctx.ticket
    lines = [f"# {t.key} - Generation report", "", f"**{t.summary}** · {t.issue_type} · {t.status} · {t.url}", "",
             "## Sources used", "", "| Source | Status |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in ctx.status.items()]

    if ctx.testrail:
        lines += ["", "### TestRail cases considered", "", "| Case | Title | Why |", "|---|---|---|"]
        lines += [f"| {c.case_id or '-'} | {c.title.replace('|', '/')} | {reason} |" for c, _, reason in ctx.testrail]

    conflicts = acs.get("conflicts", [])
    lines += ["", f"## Conflicts between sources ({len(conflicts)})", ""]
    if conflicts:
        lines += ["| Topic | Jira | Frontend | TestRail | Resolution |", "|---|---|---|---|---|"]
        for c in conflicts:
            lines.append("| " + " | ".join(str(c.get(k, "-") or "-").replace("|", "/") for k in ("topic", "jira", "frontend", "testrail", "resolution")) + " |")
    else:
        lines.append("_None found._")

    outdated = acs.get("outdated_testrail_cases", [])
    lines += ["", f"## Outdated TestRail cases to update ({len(outdated)})", ""]
    if outdated:
        lines += ["| Case | Reason | Suggested update |", "|---|---|---|"]
        lines += [f"| {o.get('case_id')} | {o.get('reason', '').replace('|', '/')} | {o.get('suggested_update', '').replace('|', '/')} |" for o in outdated]
    else:
        lines.append("_None._")

    if tcs is not None:
        lines += ["", "## Traceability (AC → test cases)", "", "| AC | Test cases |", "|---|---|"]
        for ac in acs.get("acceptance_criteria", []):
            covering = [f"TC{i + 1:02d}" for i, tc in enumerate(tcs) if ac["id"] in tc.get("ac_ids", [])]
            lines.append(f"| {ac['id']} | {', '.join(covering) or '**NOT COVERED**'} |")
        lines += ["", "## Test cases", "", "| # | Type | Priority | TestRail | Title |", "|---|---|---|---|---|"]
        for i, tc in enumerate(tcs, start=1):
            link = tc.get("testrail_link") or {}
            tr = f"{link.get('action', 'new')}{' ' + link['case_id'] if link.get('case_id') else ''}"
            lines.append(f"| TC{i:02d} | {tc.get('case_type', '')} | {tc.get('priority', '')} | {tr} | {tc['title'].replace('|', '/')} |")

    if validation:
        lines += ["", "## Validation warnings", ""] + [f"- {v}" for v in validation]
    if business_changes:
        lines += ["", "## Business context updates", "",
                  ", ".join(f"{k.replace('_', ' ')}: {v}" for k, v in business_changes.items())]
    if files:
        lines += ["", "## Files", ""] + [f"- {k}: `{v}`" for k, v in files.items()]
    return "\n".join(lines) + "\n"
