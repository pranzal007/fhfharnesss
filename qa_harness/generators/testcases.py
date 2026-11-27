"""Acceptance-criteria and test-case generation with deterministic validation + one repair round."""
from __future__ import annotations

import logging
from typing import Any

from ..harness import HarnessContext
from ..llm import LLM
from .. import prompts

log = logging.getLogger("qa_harness.testcases")


def generate_acceptance_criteria(llm: LLM, ctx: HarnessContext) -> dict[str, Any]:
    result = llm.call_tool(
        system=prompts.SYSTEM_QA,
        user=prompts.acceptance_prompt(ctx.render()),
        tool_name=prompts.AC_TOOL,
        tool_description="Submit the acceptance criteria, source conflicts, outdated TestRail cases and business-context updates.",
        schema=prompts.AC_SCHEMA,
    )
    # Normalise ids (AC-01..) so traceability is stable even if the model numbers oddly.
    for n, ac in enumerate(result.get("acceptance_criteria", []), start=1):
        ac["id"] = f"AC-{n:02d}"
    for key in ("conflicts", "outdated_testrail_cases", "open_questions"):
        result.setdefault(key, [])
    result.setdefault("business_updates", {})
    return result


def validate_test_cases(cases: list[dict[str, Any]], acs: list[dict[str, Any]]) -> list[str]:
    issues: list[str] = []
    ac_ids = {a["id"] for a in acs}
    covered: set[str] = set()
    seen_titles: set[str] = set()
    if not cases:
        return ["No test cases were generated."]
    for i, c in enumerate(cases, start=1):
        tag = f"TC{i:02d}"
        title = (c.get("title") or "").strip()
        if not title.lower().startswith("verify that"):
            issues.append(f"{tag}: title must start with 'Verify that' (got: {title[:70]!r})")
        if title.lower() in seen_titles:
            issues.append(f"{tag}: duplicate title {title[:70]!r}")
        seen_titles.add(title.lower())
        if "should" not in (c.get("expected_result") or "").lower():
            issues.append(f"{tag}: expected result must assert with 'should be' / 'should not be' / 'should remain'")
        if len(c.get("steps") or []) < 2:
            issues.append(f"{tag}: needs at least 2 concrete steps")
        if not c.get("pre_conditions"):
            issues.append(f"{tag}: pre-conditions missing (use the setup state, or 'None')")
        unknown = set(c.get("ac_ids") or []) - ac_ids
        if unknown:
            issues.append(f"{tag}: references unknown AC ids {sorted(unknown)}")
        covered |= set(c.get("ac_ids") or []) & ac_ids
    for missing in sorted(ac_ids - covered):
        text = next((a["statement"] for a in acs if a["id"] == missing), "")
        issues.append(f"{missing} is not covered by any test case: {text[:120]}")
    return issues


def generate_test_cases(llm: LLM, ctx: HarnessContext, acs: dict[str, Any], max_repairs: int = 1
                        ) -> tuple[list[dict[str, Any]], str, list[str]]:
    result = llm.call_tool(
        system=prompts.SYSTEM_QA,
        user=prompts.testcase_prompt(ctx.render(), acs),
        tool_name=prompts.TC_TOOL,
        tool_description="Submit the TestRail test cases for this ticket.",
        schema=prompts.TC_SCHEMA,
    )
    issues = validate_test_cases(result.get("test_cases", []), acs.get("acceptance_criteria", []))
    attempt = 0
    while issues and attempt < max_repairs:
        attempt += 1
        log.info("validation found %d issue(s); repair round %d", len(issues), attempt)
        result = llm.call_tool(
            system=prompts.SYSTEM_QA,
            user=prompts.testcase_repair_prompt(result, issues),
            tool_name=prompts.TC_TOOL,
            tool_description="Submit the corrected, complete set of TestRail test cases.",
            schema=prompts.TC_SCHEMA,
        )
        issues = validate_test_cases(result.get("test_cases", []), acs.get("acceptance_criteria", []))
    return result.get("test_cases", []), result.get("coverage_notes", ""), issues
