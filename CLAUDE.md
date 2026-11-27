# CLAUDE.md - FHF QA harness

This repo generates QA assets for First Help Financial tickets. When working here in Claude Code:

## Generating QA assets
- Test cases / ACs: call the `fhf-qa-harness` MCP tool `generate_test_cases` (or run `qagen testcases <KEY>`).
  Do not hand-write TestRail CSVs - the harness enforces the team format, AC coverage and the business-file update.
- Read results with `read_generated_output` (`csv`, `acs`, `report`) and summarise conflicts / outdated TestRail cases
  from the report for the user.
- Automation: `generate_automation` (or `qagen automate <KEY> --write-to-repo`). Then run `qagen lint` on the files and
  `qagen burnin <spec> --runs 10` before calling anything "stable".
- Use the `atlassian` MCP server for ad-hoc Jira questions (comments, linked tickets); the harness itself reads Jira via REST.

## Source-of-truth precedence (see `qa_harness/harness.py`)
Jira comments > Jira ticket (intended behaviour) > frontend code (implemented behaviour, exact labels, selectors)
> TestRail (historical baseline, may be outdated) > BUSINESS_CONTEXT.md (accumulated domain knowledge).
Never invent field names, stipulation codes, statuses, endpoints or selectors that no source contains.

## Cypress stability contract (enforced by `qa_harness/flake_lint.py`)
data-testid / data-cy selectors that exist in fhf-dashboard only, all selectors in the UI file; no `cy.wait(ms)` - intercept,
alias and `cy.wait('@alias')`; API seeding in `beforeEach`; `cy.session` login; runtime-relative dates; no `force: true`,
no `.only/.skip`, no conditional DOM logic, no async/await with cy.

## Files
- `BUSINESS_CONTEXT.md` is generated from `knowledge/business_context.json` - only edit inside the TEAM-NOTES markers.
- `.env` holds secrets - never print or commit it.
- Code style: Python 3.10+, stdlib-first, tests in `tests/` (`python -m unittest discover -s tests`). Keep tests offline.
