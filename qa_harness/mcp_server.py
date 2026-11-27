"""MCP server: lets Claude Code / Copilot agent mode in VS Code call the harness as tools.

Registered in .mcp.json (Claude Code) and .vscode/mcp.json (VS Code). stdout is the MCP
channel, so all logging goes to stderr.
"""
from __future__ import annotations

import logging
import sys
from pathlib import Path

from mcp.server.fastmcp import FastMCP

from . import pipeline
from .config import Settings
from .flake_lint import lint_paths
from .sources.frontend import FrontendIndex

logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(message)s")
mcp = FastMCP("fhf-qa-harness")


def _settings() -> Settings:
    return Settings.load()


def _safe(fn, *args, **kwargs) -> str:
    try:
        return fn(*args, **kwargs).text()
    except Exception as exc:  # surface the reason to the chat instead of a protocol error
        return f"ERROR: {type(exc).__name__}: {exc}"


@mcp.tool()
def generate_test_cases(ticket_key: str, focus: str = "", offline: bool = False) -> str:
    """Generate acceptance criteria and TestRail-format test cases (CSV) for a Jira ticket, using the Jira ticket,
    the fhf-dashboard frontend code, existing TestRail cases and BUSINESS_CONTEXT.md as sources of truth.
    Updates BUSINESS_CONTEXT.md. Returns a summary and the output file paths."""
    return _safe(pipeline.run_testcases, _settings(), ticket_key, focus, offline)


@mcp.tool()
def generate_acceptance_criteria(ticket_key: str, focus: str = "", offline: bool = False) -> str:
    """Generate testable acceptance criteria (with Gherkin), source conflicts and outdated TestRail cases for a ticket."""
    return _safe(pipeline.run_acceptance, _settings(), ticket_key, focus, offline)


@mcp.tool()
def generate_automation(ticket_key: str, write_to_repo: bool = False, force: bool = False) -> str:
    """Generate stability-gated Cypress automation (fixture, UI page object, commands, spec) for a ticket's
    generated test cases. Set write_to_repo to copy files into AUTOMATION_REPO_PATH."""
    return _safe(pipeline.run_automation, _settings(), ticket_key, write_to_repo=write_to_repo, force=force)


@mcp.tool()
def read_generated_output(ticket_key: str, kind: str = "csv") -> str:
    """Read a generated artifact for a ticket. kind: csv | acs | report | automation_report | json."""
    s = _settings()
    key = ticket_key.upper()
    names = {"csv": f"{key}_testcases.csv", "acs": f"{key}_acceptance_criteria.md", "report": f"{key}_report.md",
             "automation_report": f"{key}_automation_report.md", "json": f"{key}_generation.json"}
    path = s.output_dir / key / names.get(kind, names["csv"])
    return path.read_text(encoding="utf-8") if path.exists() else f"Not generated yet: {path}"


@mcp.tool()
def get_business_context() -> str:
    """Return BUSINESS_CONTEXT.md - accumulated FHF business rules, glossary and generation log."""
    s = _settings()
    return s.business_md_path.read_text(encoding="utf-8") if s.business_md_path.exists() else "(empty)"


@mcp.tool()
def lint_cypress(paths: list[str]) -> str:
    """Run the stability gate (anti-flake rules + selector existence in fhf-dashboard) on Cypress files."""
    s = _settings()
    inventory = None
    if s.frontend_enabled:
        inventory = set(FrontendIndex(s.frontend_repo_path, s.frontend_include_dirs).build().inventory)
    base = s.automation_repo_path or s.home
    files = [Path(p) if Path(p).is_absolute() else base / p for p in paths]
    issues = lint_paths([f for f in files if f.exists()], inventory)
    return "\n".join(str(i) for i in issues) or "No issues found."


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
