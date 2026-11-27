"""Cypress automation generation: fixture + UI (page object) + commands + spec.

Generated code goes through the flake linter (anti-patterns + selectors that must exist in the
frontend repo). Error-level findings are sent back to the model for up to two repair rounds.
"""
from __future__ import annotations

import logging
from pathlib import PurePosixPath
from typing import Any

from ..flake_lint import LintIssue, lint_files
from ..harness import HarnessContext
from ..llm import LLM
from ..text_utils import pascal_case, slugify
from .. import prompts

log = logging.getLogger("qa_harness.automation")

REQUIRED_KINDS = ("fixture", "ui", "commands", "spec")


def default_path(kind: str, feature_slug: str, ticket_key: str) -> str:
    key = ticket_key.lower()
    return {
        "fixture": f"cypress/fixtures/{feature_slug}/{key}.json",
        "ui": f"cypress/support/ui/{pascal_case(feature_slug)}UI.js",
        "commands": f"cypress/support/commands/{feature_slug}.commands.js",
        "spec": f"cypress/e2e/{feature_slug}/{key}.cy.js",
    }[kind]


def safe_path(path: str, kind: str, feature_slug: str, ticket_key: str) -> str:
    p = PurePosixPath((path or "").replace("\\", "/").lstrip("/"))
    if not str(p) or str(p) == "." or ".." in p.parts:
        return default_path(kind, feature_slug, ticket_key)
    return str(p)


def structural_issues(result: dict[str, Any]) -> list[str]:
    kinds = [f.get("kind") for f in result.get("files", [])]
    issues = [f"missing a '{k}' file" for k in REQUIRED_KINDS if k not in kinds]
    issues += [f"more than one '{k}' file" for k in REQUIRED_KINDS if kinds.count(k) > 1]
    issues += [f"file {f.get('path')} is empty" for f in result.get("files", []) if not (f.get("content") or "").strip()]
    return issues


def check_automation(result: dict[str, Any], feature_area: str, ticket_key: str,
                     inventory: set[str] | None) -> tuple[list[LintIssue], list[str]]:
    slug = slugify(result.get("feature_slug") or feature_area)
    result["feature_slug"] = slug
    for f in result.get("files", []):
        f["path"] = safe_path(f.get("path", ""), f.get("kind", "spec"), slug, ticket_key)
    lint = lint_files({f["path"]: f.get("content", "") for f in result.get("files", [])}, inventory)
    return lint, structural_issues(result)


def generate_automation(llm: LLM, ctx: HarnessContext, test_cases: list[dict[str, Any]], feature_area: str,
                        max_repairs: int = 2) -> tuple[dict[str, Any], list[LintIssue], list[str]]:
    inventory = ctx.frontend.inventory if ctx.frontend else None
    result = llm.call_tool(
        system=prompts.SYSTEM_QA,
        user=prompts.automation_prompt(ctx.render(include_testrail=False), test_cases, ctx.ticket.key, feature_area),
        tool_name=prompts.AUTO_TOOL,
        tool_description="Submit the four Cypress files (fixture, ui, commands, spec) and the mapping/report fields.",
        schema=prompts.AUTO_SCHEMA,
    )
    lint, structural = check_automation(result, feature_area, ctx.ticket.key, inventory)
    attempt = 0
    while attempt < max_repairs and (structural or any(i.severity == "error" for i in lint)):
        attempt += 1
        problems = structural + [str(i) for i in lint if i.severity == "error"]
        log.info("stability gate: %d blocking issue(s); repair round %d", len(problems), attempt)
        result = llm.call_tool(
            system=prompts.SYSTEM_QA,
            user=prompts.automation_repair_prompt(result, problems),
            tool_name=prompts.AUTO_TOOL,
            tool_description="Submit the corrected four Cypress files and the mapping/report fields.",
            schema=prompts.AUTO_SCHEMA,
        )
        lint, structural = check_automation(result, feature_area, ctx.ticket.key, inventory)
    return result, lint, structural
