"""End-to-end runs shared by the CLI, VS Code tasks and the MCP server."""
from __future__ import annotations

import json
import logging
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Settings
from .exporters import acceptance_markdown, report_markdown, write_json, write_testrail_csv
from .generators.automation import generate_automation
from .generators.testcases import generate_acceptance_criteria, generate_test_cases
from .harness import ContextHarness, HarnessContext
from .llm import LLM, ClaudeClient

log = logging.getLogger("qa_harness.pipeline")


@dataclass
class RunResult:
    ticket_key: str
    summary: str
    files: dict[str, str] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    ok: bool = True

    def text(self) -> str:
        out = [self.summary]
        if self.files:
            out.append("Files:")
            out += [f"  {k:<22} {v}" for k, v in self.files.items()]
        if self.warnings:
            out.append("Warnings:")
            out += [f"  - {w}" for w in self.warnings]
        return "\n".join(out)


def _ticket_dir(settings: Settings, key: str) -> Path:
    d = settings.output_dir / key.upper()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _rel(settings: Settings, p: Path) -> str:
    try:
        return str(p.relative_to(settings.home))
    except ValueError:
        return str(p)


def _acceptance_phase(settings: Settings, ticket_key: str, focus: str, offline: bool, llm: LLM,
                      harness: ContextHarness, frontend_path_filter: str = "") -> tuple[HarnessContext, dict[str, Any]]:
    ctx = harness.build(ticket_key, focus=focus, offline=offline, frontend_path_filter=frontend_path_filter)
    log.info("generating acceptance criteria for %s - %s", ctx.ticket.key, ctx.ticket.summary)
    acs = generate_acceptance_criteria(llm, ctx)
    log.info("%d acceptance criteria, %d conflicts, %d outdated TestRail cases",
             len(acs["acceptance_criteria"]), len(acs["conflicts"]), len(acs["outdated_testrail_cases"]))
    return ctx, acs


def run_acceptance(settings: Settings, ticket_key: str, focus: str = "", offline: bool = False,
                   llm: LLM | None = None, harness: ContextHarness | None = None,
                   update_business: bool = True, frontend_path_filter: str = "") -> RunResult:
    llm = llm or ClaudeClient(settings)
    harness = harness or ContextHarness(settings)
    ctx, acs = _acceptance_phase(settings, ticket_key, focus, offline, llm, harness, frontend_path_filter)
    key = ctx.ticket.key
    out = _ticket_dir(settings, key)
    files = {
        "acceptance_criteria": out / f"{key}_acceptance_criteria.md",
        "report": out / f"{key}_report.md",
        "json": out / f"{key}_acceptance.json",
    }
    files["acceptance_criteria"].write_text(acceptance_markdown(ctx.ticket, acs), encoding="utf-8")
    write_json({"ticket": ctx.ticket.to_json(), "sources": ctx.status, "acceptance": acs}, files["json"])

    changes = None
    if update_business:
        changes = harness.business.apply_updates(key, ctx.ticket.summary, acs.get("feature_area", ""),
                                                 {**acs.get("business_updates", {}), "area_summary": acs.get("area_summary", "")},
                                                 _stats(acs), "acs")
        files["business_context"] = settings.business_md_path
    files["report"].write_text(report_markdown(ctx, acs, None, [], changes, {k: _rel(settings, v) for k, v in files.items()}), encoding="utf-8")
    return RunResult(
        key,
        f"{key}: {len(acs['acceptance_criteria'])} acceptance criteria · {len(acs['conflicts'])} source conflicts · "
        f"{len(acs['outdated_testrail_cases'])} outdated TestRail cases · {len(acs['open_questions'])} open questions",
        {k: _rel(settings, v) for k, v in files.items()},
    )


def run_testcases(settings: Settings, ticket_key: str, focus: str = "", offline: bool = False,
                  llm: LLM | None = None, harness: ContextHarness | None = None,
                  update_business: bool = True, frontend_path_filter: str = "") -> RunResult:
    llm = llm or ClaudeClient(settings)
    harness = harness or ContextHarness(settings)
    ctx, acs = _acceptance_phase(settings, ticket_key, focus, offline, llm, harness, frontend_path_filter)
    key = ctx.ticket.key
    log.info("generating test cases for %s", key)
    cases, coverage_notes, issues = generate_test_cases(llm, ctx, acs)

    out = _ticket_dir(settings, key)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    files: dict[str, Path] = {
        "testrail_csv": out / f"{key}_testcases.csv",
        "acceptance_criteria": out / f"{key}_acceptance_criteria.md",
        "report": out / f"{key}_report.md",
        "json": out / f"{key}_generation.json",
    }
    write_testrail_csv(cases, files["testrail_csv"], settings.csv_number_lines)
    not_new = [c for c in cases if (c.get("testrail_link") or {}).get("action", "new") != "new"]
    if not_new:
        files["testrail_csv_new_only"] = write_testrail_csv(
            [c for c in cases if c not in not_new], out / f"{key}_testcases_new_only.csv", settings.csv_number_lines)
    files["acceptance_criteria"].write_text(acceptance_markdown(ctx.ticket, acs), encoding="utf-8")

    payload = {"ticket": ctx.ticket.to_json(), "sources": ctx.status, "acceptance": acs,
               "test_cases": cases, "coverage_notes": coverage_notes, "validation_issues": issues, "generated_at": stamp}
    write_json(payload, files["json"])
    write_json(payload, out / "history" / f"{stamp}_generation.json")

    changes = None
    if update_business:
        changes = harness.business.apply_updates(key, ctx.ticket.summary, acs.get("feature_area", ""),
                                                 {**acs.get("business_updates", {}), "area_summary": acs.get("area_summary", "")},
                                                 _stats(acs, cases), "testcases")
        files["business_context"] = settings.business_md_path
    files["report"].write_text(
        report_markdown(ctx, acs, cases, issues, changes, {k: _rel(settings, v) for k, v in files.items()}), encoding="utf-8")

    by_type: dict[str, int] = {}
    for c in cases:
        by_type[c.get("case_type", "other")] = by_type.get(c.get("case_type", "other"), 0) + 1
    summary = (f"{key}: {len(cases)} test cases ({', '.join(f'{v} {k}' for k, v in sorted(by_type.items()))}) covering "
               f"{len(acs['acceptance_criteria'])} ACs · {len(acs['conflicts'])} conflicts · "
               f"{len(acs['outdated_testrail_cases'])} outdated TestRail cases")
    if not_new:
        summary += f" · {len(not_new)} map to existing TestRail cases (import *_new_only.csv, update the rest by hand)"
    return RunResult(key, summary, {k: _rel(settings, v) for k, v in files.items()}, issues, ok=not issues)


def _stats(acs: dict[str, Any], cases: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    return {
        "acceptance_criteria": len(acs.get("acceptance_criteria", [])),
        "test_cases": len(cases) if cases is not None else "-",
        "conflicts": len(acs.get("conflicts", [])),
        "outdated_testrail": len(acs.get("outdated_testrail_cases", [])),
    }


def run_automation(settings: Settings, ticket_key: str, focus: str = "", offline: bool = False,
                   llm: LLM | None = None, harness: ContextHarness | None = None, from_json: Path | None = None,
                   write_to_repo: bool = False, force: bool = False, allow_no_frontend: bool = False,
                   frontend_path_filter: str = "") -> RunResult:
    llm = llm or ClaudeClient(settings)
    harness = harness or ContextHarness(settings)
    key = ticket_key.upper()
    if not settings.frontend_enabled and not allow_no_frontend:
        return RunResult(key, "Automation needs the frontend repo as a source of truth for selectors and API calls. "
                              "Set FRONTEND_REPO_PATH in .env (or pass --allow-no-frontend to generate unverified code).", ok=False)

    gen_path = from_json or (settings.output_dir / key / f"{key}_generation.json")
    if not gen_path.exists():
        if from_json:
            return RunResult(key, f"{from_json} not found.", ok=False)
        log.info("no generated test cases for %s yet - running test case generation first", key)
        run_testcases(settings, key, focus, offline, llm, harness, frontend_path_filter=frontend_path_filter)
    generation = json.loads(gen_path.read_text(encoding="utf-8"))
    cases = generation.get("test_cases", [])
    feature_area = generation.get("acceptance", {}).get("feature_area", "") or "feature"

    ctx = harness.build(key, focus=focus, offline=offline, frontend_path_filter=frontend_path_filter,
                        with_automation_conventions=True)
    log.info("generating Cypress automation for %d test cases", len(cases))
    result, lint, structural = generate_automation(llm, ctx, cases, feature_area)

    out = _ticket_dir(settings, key) / "automation"
    written: dict[str, str] = {}
    for f in result.get("files", []):
        target = out / f["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(f["content"].rstrip() + "\n", encoding="utf-8")
        written[f"{f['kind']}"] = _rel(settings, target)

    warnings = structural + [str(i) for i in lint]
    copied, skipped = [], []
    if write_to_repo:
        if not settings.automation_repo_enabled:
            warnings.append("--write-to-repo ignored: AUTOMATION_REPO_PATH is not set or does not exist.")
        else:
            for f in result.get("files", []):
                dest = settings.automation_repo_path / f["path"]
                if dest.exists() and not force:
                    skipped.append(f["path"])
                    continue
                dest.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(out / f["path"], dest)
                copied.append(f["path"])
            if skipped:
                warnings.append(f"Not overwritten (use --force): {', '.join(skipped)}")

    report = out.parent / f"{key}_automation_report.md"
    report.write_text(_automation_report(key, result, lint, structural, copied), encoding="utf-8")
    written["automation_report"] = _rel(settings, report)

    automated = sum(1 for m in result.get("test_case_mapping", []) if m.get("automated"))
    harness.business.apply_updates(key, ctx.ticket.summary, feature_area, None,
                                   {"acceptance_criteria": "-", "test_cases": f"{automated} automated", "conflicts": "-",
                                    "outdated_testrail": "-"}, "automate")
    blocking = structural + [str(i) for i in lint if i.severity == "error"]
    summary = (f"{key}: Cypress files for {automated}/{len(cases)} test cases · "
               f"{sum(1 for i in lint if i.severity == 'error')} lint errors · {sum(1 for i in lint if i.severity == 'warning')} warnings · "
               f"{len(result.get('missing_test_ids', []))} missing test ids to request from devs"
               + (f" · copied {len(copied)} file(s) into the automation repo" if copied else ""))
    return RunResult(key, summary, written, warnings, ok=not blocking)


def _automation_report(key: str, result: dict[str, Any], lint: list, structural: list[str], copied: list[str]) -> str:
    lines = [f"# {key} - Automation report", "", f"Feature slug: `{result.get('feature_slug')}`", "", "## Files", ""]
    lines += [f"- **{f['kind']}**: `{f['path']}`" for f in result.get("files", [])]
    if copied:
        lines += ["", "Copied into the automation repo: " + ", ".join(f"`{c}`" for c in copied)]
    if result.get("support_file_imports"):
        lines += ["", "## Add to cypress/support/e2e.js", "", "```js"] + result["support_file_imports"] + ["```"]
    lines += ["", "## Stability gate", ""]
    if not lint and not structural:
        lines.append("Passed - no anti-patterns, every selector exists in the frontend repo.")
    lines += [f"- STRUCTURE: {s}" for s in structural] + [f"- {i}" for i in lint]
    lines += ["", "## Test case mapping", "", "| Test case | Automated | it() / reason |", "|---|---|---|"]
    for m in result.get("test_case_mapping", []):
        lines.append(f"| {m.get('test_case_title', '').replace('|', '/')} | {'yes' if m.get('automated') else 'no'} | "
                     f"{(m.get('it_title') or m.get('reason_if_not') or '').replace('|', '/')} |")
    if result.get("missing_test_ids"):
        lines += ["", "## Missing test ids (request from devs - add to fhf-dashboard)", "",
                  "| Element | Suggested data-testid | Where |", "|---|---|---|"]
        lines += [f"| {m.get('element')} | `{m.get('suggested_test_id')}` | {m.get('file_hint', '-')} |" for m in result["missing_test_ids"]]
    if result.get("assumptions"):
        lines += ["", "## Assumptions to verify", ""] + [f"- {a}" for a in result["assumptions"]]
    lines += ["", "## Before merging", "",
              "Run the burn-in to prove stability: `qagen burnin <spec path> --runs 10` (all runs must pass).", ""]
    return "\n".join(lines)
