# FHF QA Harness

Generate **acceptance criteria**, **TestRail test cases** (the team's `Title / Pre-Condition / Steps / Expected Result`
format) and **stability-gated Cypress automation** for a Jira ticket, using three sources of truth at once:

| Source | Role | How it is read |
|---|---|---|
| Jira ticket | Intended behaviour (comments override description) | Jira Cloud REST API, cached in `.cache/jira/` |
| fhf-dashboard frontend | Implemented behaviour: exact labels, selectors, API calls | Local clone, indexed and ranked per ticket |
| TestRail cases | Historical baseline and house style (may be outdated) | API sync or CSV import, cached in `.cache/testrail/` |
| `BUSINESS_CONTEXT.md` | Domain knowledge accumulated from every run | `knowledge/business_context.json` |

The **context harness** (`qa_harness/harness.py`) gathers all of them for a ticket and gives the model explicit
precedence rules, so it uses frontend wording, flags TestRail cases that a ticket made outdated, and records
conflicts between sources instead of guessing.

```
Jira ─┐
Frontend ─┼─> Context harness ─> ACs ─> Test cases ─> validation/repair ─> TestRail CSV + report
TestRail ─┤                                   │
Business ─┘                                   └─> Cypress fixture/UI/commands/spec ─> stability gate ─> burn-in
                       └──────────── every run updates BUSINESS_CONTEXT.md ────────────┘
```

## Setup (5 minutes)

```bash
git clone <your-repo-url> fhf-qa-harness && cd fhf-qa-harness
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[mcp]"          # installs the `qagen` command
cp .env.example .env             # fill in Jira, Anthropic key, (TestRail), (frontend path)
qagen doctor                     # checks every connection
```

Load existing TestRail cases once (either way works, both can be combined):

```bash
qagen testrail sync                          # via TestRail API
qagen testrail import ~/Downloads/suite.csv  # via a TestRail CSV export
```

Exports without an `ID` column are fine: cases are then identified by their full content, so
the dozens of unrelated cases a suite tends to share a title with (`Test plan`) stay separate.
Re-importing the same file replaces its rows rather than adding a second copy. An export that
*does* carry `ID`, `Section` and `References` is still worth asking for - `References` is what
lets the harness match a case to a Jira key exactly instead of by keyword.

Then bootstrap the business context from that suite in one pass (see below):

```bash
qagen testrail seed-context --dry-run        # inspect the clusters, no model calls
qagen testrail seed-context                  # one model call per cluster, writes BUSINESS_CONTEXT.md
```

## Daily use

```bash
qagen testcases EL-7952                       # ACs + TestRail CSV + report, updates BUSINESS_CONTEXT.md
qagen testcases EL-7952 --focus "coapplicant, boundary dates"
qagen acs EL-7952                             # acceptance criteria only
qagen batch --sprint "Sprint 26.2.6 EL" --qa-assignee "Pranjal Timsina"
qagen automate EL-7952 --write-to-repo        # Cypress files (needs FRONTEND_REPO_PATH)
qagen lint path/to/spec.cy.js                 # stability gate on any Cypress file
qagen burnin cypress/e2e/time-in-country/el-7952.cy.js --runs 10
```

Outputs land in `output/<KEY>/`:

| File | What it is |
|---|---|
| `<KEY>_testcases.csv` | Import into TestRail (exact 4-column format, one pre-condition/step per line) |
| `<KEY>_testcases_new_only.csv` | Only written when some cases map to existing TestRail cases - import this one, update the others by hand |
| `<KEY>_acceptance_criteria.md` | ACs as a table + Gherkin + open questions for PO/Dev |
| `<KEY>_report.md` | Sources used, conflicts, outdated TestRail cases, AC → test case traceability |
| `<KEY>_generation.json` | Machine-readable result (input for `automate`), plus `history/` snapshots |
| `automation/…` + `<KEY>_automation_report.md` | Cypress files, lint results, missing test ids for devs |

Format reference: `examples/testrail_format_reference.csv` holds the team's existing Time in Country cases; the
prompts use them as few-shot examples. Set `CSV_NUMBER_LINES=true` if you want `1. …` numbering inside cells.

## VS Code

- **Tasks**: `Cmd+Shift+P → Tasks: Run Task → QA: …`. "Generate test cases" is the default build task (`Cmd+Shift+B`)
  and prompts for the ticket key. "Lint current Cypress file" shows findings in the Problems panel.
- **Debug**: Run and Debug → "Debug qagen".
- **Chat (Claude Code or Copilot agent mode)**: `.mcp.json` (Claude Code) and `.vscode/mcp.json` (VS Code) register two
  MCP servers: `fhf-qa-harness` (tools: `generate_test_cases`, `generate_acceptance_criteria`, `generate_automation`,
  `read_generated_output`, `get_business_context`, `lint_cypress`) and the Atlassian MCP for ad-hoc Jira questions.
  Then just ask: *"generate test cases for EL-7952 and summarise the conflicts"*. `CLAUDE.md` tells Claude Code the rules.
  If Claude Code doesn't pick up `.mcp.json`, register it explicitly:
  `claude mcp add --scope project fhf-qa-harness -- "$(pwd)/.venv/bin/python" -m qa_harness.mcp_server`

## Business context file

`BUSINESS_CONTEXT.md` is regenerated on every `testcases` / `acs` / `automate` run from
`knowledge/business_context.json`. Each run can add glossary terms, add business rules to a feature area, and mark a
rule **superseded** when a ticket changes it (the old rule stays in a collapsed history with the ticket that changed it).
A generation log records every run. Write your own notes between the `TEAM-NOTES` markers - that block is never
overwritten. It ships seeded with the Time in Country rules from the existing TestRail cases. Commit both files so the
whole team shares the knowledge.

### Seeding it from an existing suite

Growing the file one ticket at a time is too slow to bootstrap from a suite that already has tens of thousands of
cases, so `qagen testrail seed-context` does it in bulk:

1. clusters the cached cases into candidate feature areas - deterministic, no model, inspectable with `--dry-run`;
2. samples a deliberately *diverse* set of cases per cluster (greedy least-overlap, bodies first);
3. asks the model to name the area and extract the glossary terms and business rules **those cases demonstrate**;
4. feeds the result through the normal `apply_updates` path, so dedupe, supersession and rendering all apply.

Everything it adds is sourced as `testrail-seed`, so it is obvious in `BUSINESS_CONTEXT.md` what came from the
historical suite rather than from a ticket. Glossary meanings and rules are never synthesised locally - inventing
domain rules from case titles would put unverified claims into the file that every later run is grounded on, so the
model is asked to omit anything the sampled cases do not actually support. A cluster that fails is logged and skipped;
the rest still land.

```bash
qagen testrail seed-context --dry-run                    # clusters + sample titles, free
qagen testrail seed-context --clusters 24 --per-cluster 25
```

Re-running is safe: identical rules and terms dedupe instead of piling up.

## Automation and "no flaky tests"

Nothing can guarantee zero flakiness, but three layers get you close and make it measurable:

1. **Generation contract** (`prompts.ANTI_FLAKE_RULES`): test-id selectors only, all in the UI file; intercept + alias
   waits instead of `cy.wait(ms)`; API seeding in `beforeEach`; `cy.session` login; runtime-relative dates (important
   for rules like "more than 9 months prior to today"); independent tests.
2. **Stability gate** (`qa_harness/flake_lint.py`): rejects hard waits, `force: true`, class/XPath/positional selectors,
   `.only`, conditional DOM logic, async/await with cy, and **any selector that does not exist in fhf-dashboard**.
   Blocking findings go back to the model for up to two repair rounds; what remains is listed in the automation report.
3. **Burn-in** (`qagen burnin`): runs the spec N times; anything below N/N is flaky and should not be merged.

Elements without a `data-testid` are never guessed - they are listed under "Missing test ids" with a suggested id to
request from the frontend team. If `AUTOMATION_REPO_PATH` is set, the generator samples your existing Cypress repo
(config, commands, a UI file, a spec) and follows its structure and reuses its commands.

## When frontend access arrives

Clone fhf-dashboard, set `FRONTEND_REPO_PATH=/abs/path/to/fhf-dashboard` (and `FRONTEND_INCLUDE_DIRS` if code is not
under `src`), run `qagen doctor` to see how many files and test ids were indexed. Test-case generation immediately
starts using exact UI wording, and `automate` becomes available. Use `--frontend-path src/modules/vm` to narrow
ranking for a ticket.

## Troubleshooting

- **TLS / certificate errors** on a company laptop with TLS inspection: export the corporate root CA (Keychain Access →
  System → the company root → Export as `.pem`), then build a full bundle and point `.env` at it:
  `cat "$(python -c 'import certifi; print(certifi.where())')" ~/corp-root.pem > ~/combined-ca.pem` →
  `SSL_CA_BUNDLE=/Users/you/combined-ca.pem`.
- **Jira 401**: the API token belongs to `JIRA_EMAIL`; regenerate it if it expired.
- **"Response hit LLM_MAX_TOKENS"**: raise `LLM_MAX_TOKENS` or narrow the ticket with `--focus`.
- **TestRail returns cases from the wrong suite**: set `TESTRAIL_SUITE_ID`.
- **Offline / retry without calling Jira**: add `--offline` to reuse the cached ticket.

## Development

```bash
python -m unittest discover -s tests -v      # offline; includes an end-to-end run with a fake LLM
```

CI runs the same on every push (`.github/workflows/tests.yml`). Main modules: `sources/` (Jira, TestRail, frontend),
`harness.py` (context + precedence), `prompts.py` (style guide, few-shot, schemas, stability contract),
`generators/` (ACs, test cases, automation), `flake_lint.py`, `business_context.py`, `pipeline.py`, `cli.py`,
`mcp_server.py`.
