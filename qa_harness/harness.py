"""The context harness: one place that gathers every source of truth for a ticket and renders
it for the model with explicit precedence rules. Generators never talk to sources directly.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from pathlib import Path

from .business_context import BusinessContext
from .config import Settings
from .sources.frontend import FrontendContext, FrontendIndex
from .sources.jira import JiraClient, JiraError, JiraTicket
from .sources.testrail import TestRailCase, TestRailStore
from .text_utils import truncate

log = logging.getLogger("qa_harness.harness")

SOURCE_PRECEDENCE = """\
SOURCE-OF-TRUTH PRECEDENCE (apply strictly):
1. JIRA COMMENTS (newest first) override the Jira description when they conflict - they carry the latest decisions.
2. JIRA TICKET (description + acceptance criteria + comments) defines the INTENDED behaviour of this change.
3. FRONTEND CODE (fhf-dashboard) defines the IMPLEMENTED behaviour: exact on-screen labels, field names, dropdown
   options, validation messages, routes, API calls and selectors. Use its wording verbatim. If it contradicts Jira,
   Jira still defines the expected result - record a conflict (possible defect or not-yet-implemented).
4. TESTRAIL CASES are the HISTORICAL regression baseline and the house style. They can be OUTDATED. Reuse their
   terminology, pre-conditions and data setup where still valid; where they contradict Jira or frontend, list them
   as outdated with a concrete suggested update - never copy an outdated expectation into a new case.
5. BUSINESS CONTEXT is accumulated domain knowledge from earlier tickets. Keep terminology consistent with it and
   add regression checks where this change touches an existing rule.
Never invent field names, option values, stipulation codes, statuses, endpoints or selectors that appear in none of
the sources. If something is genuinely unknown, make the smallest reasonable assumption and list it in open_questions.
"""


@dataclass
class HarnessContext:
    ticket: JiraTicket
    acceptance_criteria: list[str]
    testrail: list[tuple[TestRailCase, float, str]] = field(default_factory=list)
    frontend: FrontendContext | None = None
    business: str = ""
    automation_conventions: str = ""
    status: dict[str, str] = field(default_factory=dict)
    focus: str = ""

    @property
    def query(self) -> str:
        t = self.ticket
        return " ".join([t.summary, t.summary, self.focus, self.focus, " ".join(self.acceptance_criteria),
                         t.description[:3000], " ".join(c.body[:500] for c in t.comments[:3]), " ".join(t.components)])

    def render(self, include_frontend_code: bool = True, include_testrail: bool = True) -> str:
        t = self.ticket
        out = ["\n".join([
            f"<jira_ticket key=\"{t.key}\">",
            f"Title: {t.summary}",
            f"Type: {t.issue_type or '-'} | Status: {t.status or '-'} | Priority: {t.priority or '-'} | Sprint: {t.sprint or '-'}"
            + (f" | QA Assignee: {t.qa_assignee}" if t.qa_assignee else ""),
            f"Components: {', '.join(t.components) or '-'} | Labels: {', '.join(t.labels) or '-'}",
            f"URL: {t.url}"])]
        if t.linked_issues:
            out.append("Linked issues:\n" + "\n".join(f"- {l}" for l in t.linked_issues[:15]))
        if t.design_links:
            out.append("Design links: " + ", ".join(t.design_links))
        out.append("Description:\n" + (truncate(t.description, 9000) or "(empty - infer from title, type and comments)"))
        if self.acceptance_criteria:
            out.append("ACCEPTANCE CRITERIA EXTRACTED FROM THE TICKET (each must be covered):\n"
                       + "\n".join(f"- {a}" for a in self.acceptance_criteria))
        if t.comments:
            out.append("LATEST COMMENTS (newest first - these override the description):\n" + "\n".join(
                f"[{c.created}] {c.author}: {truncate(c.body, 1500)}" for c in t.comments))
        out.append("</jira_ticket>")

        if self.focus:
            out.append(f"<qa_focus>\n{self.focus}\n</qa_focus>")

        if self.frontend is not None:
            out.append("<frontend_code>\n" + self.frontend.render(include_code=include_frontend_code) + "\n</frontend_code>")
        else:
            out.append("<frontend_code>NOT AVAILABLE for this run - derive UI wording from Jira and TestRail.</frontend_code>")

        if include_testrail:
            if self.testrail:
                cases = "\n\n".join(f"(relevance: {reason}, score {score:.1f})\n{c.to_prompt()}" for c, score, reason in self.testrail)
                out.append("<testrail_existing_cases note=\"historical baseline - may be outdated\">\n" + cases + "\n</testrail_existing_cases>")
            else:
                out.append("<testrail_existing_cases>None matched this ticket.</testrail_existing_cases>")

        out.append("<business_context>\n" + (self.business or "(empty - this is the first run)") + "\n</business_context>")
        if self.automation_conventions:
            out.append("<automation_repo_conventions>\n" + self.automation_conventions + "\n</automation_repo_conventions>")
        return "\n\n".join(out)


class ContextHarness:
    def __init__(self, settings: Settings, jira: JiraClient | None = None, testrail: TestRailStore | None = None,
                 frontend: FrontendIndex | None = None, business: BusinessContext | None = None):
        self.s = settings
        self.jira = jira or JiraClient(settings)
        self.testrail = testrail or TestRailStore(settings)
        self._frontend = frontend
        self.business = business or BusinessContext(settings.business_json_path, settings.business_md_path)

    @property
    def frontend(self) -> FrontendIndex | None:
        if self._frontend is None and self.s.frontend_enabled:
            self._frontend = FrontendIndex(self.s.frontend_repo_path, self.s.frontend_include_dirs).build()
        return self._frontend

    def build(self, ticket_key: str, focus: str = "", offline: bool = False, frontend_path_filter: str = "",
              with_automation_conventions: bool = False) -> HarnessContext:
        status: dict[str, str] = {}
        if not offline and not self.s.jira_enabled:
            cached = self.s.jira_cache_dir / f"{ticket_key.upper()}.json"
            if not cached.exists():
                raise JiraError("Jira is not configured (JIRA_BASE_URL / JIRA_EMAIL / JIRA_API_TOKEN) and no cached copy exists.")
            offline = True
        ticket = self.jira.get_ticket(ticket_key, offline=offline)
        status["jira"] = f"{'cache' if offline else 'live'}: {len(ticket.comments)} comments, {len(ticket.description)} chars description"

        ctx = HarnessContext(ticket=ticket, acceptance_criteria=ticket.extracted_acceptance_criteria, focus=focus, status=status)

        ctx.testrail = self.testrail.find_relevant(ticket.key, ctx.query)
        linked = sum(1 for _, _, r in ctx.testrail if r.startswith("References"))
        status["testrail"] = (f"{len(ctx.testrail)} relevant of {len(self.testrail.cases)} cached ({linked} linked by References)"
                              if self.testrail.cases else "no cached cases - run `qagen testrail sync` or `qagen testrail import <csv>`")

        if self.frontend is not None:
            ctx.frontend = self.frontend.relevant(ctx.query, self.s.frontend_top_files, self.s.frontend_char_budget, frontend_path_filter)
            status["frontend"] = f"{len(ctx.frontend.files)} files, {len(ctx.frontend.test_ids)} test ids, {len(ctx.frontend.api_endpoints)} endpoints"
        else:
            status["frontend"] = "not configured (set FRONTEND_REPO_PATH)"

        ctx.business = self.business.relevant_excerpt(ctx.query)
        status["business"] = f"{len(self.business.data['areas'])} areas, {len(self.business.data['glossary'])} terms"

        if with_automation_conventions:
            ctx.automation_conventions = read_automation_conventions(self.s.automation_repo_path)
            status["automation_repo"] = "conventions loaded" if ctx.automation_conventions else "not configured (set AUTOMATION_REPO_PATH)"
        for k, v in status.items():
            log.info("source %-15s %s", k, v)
        return ctx


def read_automation_conventions(repo: Path | None, budget: int = 18000) -> str:
    """Sample the existing Cypress repo so generated code matches its structure and style."""
    if not repo or not repo.exists():
        return ""
    picks: list[Path] = []
    patterns = ["cypress.config.*", "cypress/support/commands.*", "cypress/support/e2e.*",
                "cypress/support/**/*UI.*", "cypress/support/**/*Page.*", "cypress/pages/**/*.*", "cypress/ui/**/*.*",
                "cypress/e2e/**/*.cy.*", "cypress/fixtures/*.json", "package.json"]
    for pat in patterns:
        found = sorted(repo.glob(pat), key=lambda p: p.stat().st_mtime, reverse=True)
        picks.extend(found[:2 if "e2e" in pat or "UI" in pat or "pages" in pat else 1])
    tree = sorted({str(p.relative_to(repo).parent) for p in repo.glob("cypress/**/*") if p.is_file()})
    parts = ["Directory layout:\n" + "\n".join(f"- {d}/" for d in tree[:60])]
    per_file = max(1500, budget // max(len(picks), 1))
    for p in dict.fromkeys(picks):
        try:
            parts.append(f"--- {p.relative_to(repo)} ---\n" + truncate(p.read_text(encoding='utf-8', errors='ignore'), per_file))
        except OSError:
            continue
    return truncate("\n\n".join(parts), budget)
