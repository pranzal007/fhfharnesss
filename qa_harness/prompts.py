"""Prompts and JSON schemas. The style guide and examples mirror the team's TestRail format
(Title / Pre-Condition / Steps / Expected Result) - see examples/testrail_format_reference.csv."""
from __future__ import annotations

import json

from .harness import SOURCE_PRECEDENCE

ROLE = """\
You are a senior QA engineer on First Help Financial (FHF), a US auto-loan fintech platform. You know its
underwriting/verification vocabulary (for example: VM verification panels, stipulations such as
APPLICANT_MUST_PROVE_9_MONTHS_CONSECUTIVE_RESIDENCY_IN_US, document extraction by IIQ, Applicant / Coapplicant).
You write precise, executable, regression-ready test assets that a teammate can run without asking questions.
"""

SYSTEM_QA = ROLE + "\n" + SOURCE_PRECEDENCE

STYLE_GUIDE = """\
HOUSE STYLE (match exactly - this is how the team's TestRail cases are written):
- Title: starts with "Verify that", names the panel/screen, the behaviour and the variant, e.g.
  "Verify that Time in Country panel auto-populates and passes with Pay-stub document".
  One variant per case (one document type, one party, one failure mode) - never combine variants.
- Pre-Condition: a list of STATES, not actions, one per item, e.g. "Application exists in VM with Applicant",
  "Time in Country verification panel is triggered by <STIPULATION_CODE> stipulation", "No Time in Country panel has been passed yet".
- Steps: a list of single imperative actions, one per item ("Navigate to ...", "Upload a ... with <field_name> more than
  9 months prior to today", "Verify the document is extracted by IIQ", "Observe ..."). Put the test-data condition
  inside the step that uses it, using the system's real field names (snake_case where the system uses it).
- Expected Result: ONE line of comma-separated assertions using "should be" / "should not be" / "should remain",
  exact UI values in single quotes, e.g. "Form of Proof field should be 'Pay-stub', Document is acceptable field
  should be 'Yes', Date Proved field should be populated with pay_date value, Time in Country panel status should be 'Passed'".
- Every positive case has a negative counterpart where it makes sense (e.g. extraction/validation fails -> fields not
  auto-populated, status remains pending).
- Use exact labels from the frontend code when available; otherwise from Jira; otherwise from TestRail.
"""

FEW_SHOT = [
    {
        "title": "Verify that Time in Country panel auto-populates and passes with Bank Statement document",
        "pre_conditions": [
            "Application exists in VM with Applicant",
            "Time in Country verification panel is triggered by APPLICANT_MUST_PROVE_9_MONTHS_CONSECUTIVE_RESIDENCY_IN_US stipulation",
            "No Time in Country panel has been passed yet",
        ],
        "steps": [
            "Navigate to the VM application with active Time in Country panel",
            "Upload a Bank Statement document with statement_begin_date more than 9 months prior to today",
            "Verify the document is extracted by IIQ",
            "Observe the IIQ questions are passed",
            "Observe the Time in Country panel fields auto-populate",
        ],
        "expected_result": "Form of Proof field should be 'Bank Statements', Document is acceptable field should be 'Yes', "
                           "Date Proved field should be populated with statement_begin_date value, Time in Country panel status should be 'Passed'",
    },
    {
        "title": "Verify that Time in Country panels pass for both Applicant and Coapplicant when valid documents are uploaded",
        "pre_conditions": [
            "Application exists in VM with Applicant and Coapplicant",
            "Time in Country verification panels are triggered by both APPLICANT_MUST_PROVE_9_MONTHS_CONSECUTIVE_RESIDENCY_IN_US "
            "and COAPPLICANT_MUST_PROVE_9_MONTHS_CONSECUTIVE_RESIDENCY_IN_US stipulations",
            "No Time in Country panels have been passed yet",
        ],
        "steps": [
            "Navigate to the VM application with active Time in Country panels for Applicant and Coapplicant",
            "Upload a qualifying document for Applicant (e.g., Bank Statement) with date more than 9 months prior to today",
            "Verify Applicant document is extracted by IIQ and observe the IIQ questions are passed",
            "Observe Applicant Time in Country panel fields auto-populate",
            "Upload a qualifying document for Coapplicant with date more than 9 months prior to today",
            "Verify Coapplicant document is extracted by IIQ and observe the IIQ questions are passed",
            "Observe Coapplicant Time in Country panel fields auto-populate",
        ],
        "expected_result": "Applicant Time in Country panel status should be 'Passed', Coapplicant Time in Country panel status should be 'Passed', "
                           "both APPLICANT_MUST_PROVE_9_MONTHS_CONSECUTIVE_RESIDENCY_IN_US and COAPPLICANT_MUST_PROVE_9_MONTHS_CONSECUTIVE_RESIDENCY_IN_US stipulations should be cleared",
    },
    {
        "title": "Verify that Time in Country panel does not auto-populate when Pay-stub document fails IIQ questions",
        "pre_conditions": [
            "Application exists in VM with Applicant",
            "Time in Country verification panel is triggered by APPLICANT_MUST_PROVE_9_MONTHS_CONSECUTIVE_RESIDENCY_IN_US stipulation",
            "No Time in Country panel has been passed yet",
        ],
        "steps": [
            "Navigate to the VM application with active Time in Country panel",
            "Upload a Pay-stub document with invalid or incomplete data that fails IIQ question validation",
            "Verify the document is extracted by IIQ",
            "Observe the IIQ questions fail",
            "Observe the Time in Country panel fields",
        ],
        "expected_result": "Document is acceptable field should not be populated, Form of Proof field should not be auto-populated, "
                           "Date Proved field should not be auto-populated, Time in Country panel status should remain pending",
    },
]

COVERAGE_RULES = """\
COVERAGE RULES:
- Every acceptance criterion must be covered by at least one test case (reference it in ac_ids).
- For each rule: happy path, the failure/negative path, and boundary values for any threshold in the sources
  (e.g. a "more than 9 months" rule gets: comfortably over, exactly at the threshold, just under).
- Cover every variant the sources list (each document type, each party - Applicant AND Coapplicant - each role/status).
- Add a regression case when the change touches an existing rule in the business context or an existing TestRail case.
- If an existing TestRail case covers the same scenario, set testrail_link.case_id and action "update_existing" (when its
  expectation is outdated) or "duplicate_of_existing" (when it is still correct) instead of silently duplicating it.
- Add UI cases only for what the design links / frontend code actually show.
- No vague steps ("check it works"). No assertions without a concrete expected value.
"""

ANTI_FLAKE_RULES = """\
STABILITY CONTRACT (generated code is linted against this; violations are rejected):
1. Selectors: only data-testid / data-cy values that exist in the <frontend_code> test-id list. Every selector lives
   in the UI file. Never CSS classes, tag chains, XPath, :nth-child, .eq(n), .first()/.last() for targeting, or
   un-scoped text. cy.contains() is allowed only scoped inside a test-id container and with exact frontend wording.
   If an element has no test id, do NOT invent one in code - list it in missing_test_ids and use a scoped cy.contains().
2. Waiting: never cy.wait(<number>), setTimeout, or arbitrary timeouts. cy.intercept() every backend call a step
   triggers (use endpoints from <frontend_code>), alias it, then cy.wait('@alias') and assert its status code.
   Prefer retry-able .should() assertions over .then() + expect for DOM state.
3. Isolation: every it() is independent and order-free. Create/reset test data through the API (cy.request or a custom
   command) in beforeEach - never through another feature's UI. Log in with cy.session() (with validate).
   No shared mutable variables between tests; use aliases.
4. Data: static data in the fixture. Time-relative rules (e.g. "more than 9 months prior to today") are computed at
   runtime from today with a date helper - never hard-coded calendar dates. Keep >= 2 days margin from a threshold
   except in the dedicated boundary test.
5. Forbidden: { force: true }, it.only/describe.only/.skip, Cypress.$, conditional logic on DOM state,
   async/await with cy, swallowing uncaught:exception globally, cy.reload() as a wait strategy.
6. File uploads: cy.get(<input test id>).selectFile('cypress/fixtures/...', ...) then wait on the upload alias.
7. Naming: it() titles = the test case title, prefixed with the TestRail case id when known: "C1234 | Verify that ...".
   describe() title = "<JIRA-KEY> | <feature>".
8. Commands file: only feature-specific reusable flows (API seeding, upload+wait), JSDoc on each, idempotent, never
   redefining a command that already exists in the automation repo conventions.
9. UI file: one page-object for the feature: a selectors map + small action/getter methods returning cy chains.
   No test assertions inside the UI file.
10. Spec: assert both the API response (status/body fields) and the final user-visible state.
"""


def _few_shot_block() -> str:
    return "EXAMPLES OF THE EXACT FORMAT:\n" + json.dumps(FEW_SHOT, indent=2)


# ----------------------------------------------------------------------------- schemas
AC_TOOL = "submit_acceptance_criteria"
AC_SCHEMA = {
    "type": "object",
    "properties": {
        "feature_area": {"type": "string", "description": "Stable business feature area name, e.g. 'Time in Country Verification'. Reuse an existing area name from the business context when it matches."},
        "area_summary": {"type": "string", "description": "One or two sentences describing the feature area (business view)."},
        "acceptance_criteria": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "AC-01, AC-02, ..."},
                    "statement": {"type": "string", "description": "Single testable statement with concrete values."},
                    "gherkin": {"type": "string", "description": "Given ... When ... Then ... form of the same criterion."},
                    "source": {"type": "string", "enum": ["jira_description", "jira_comment", "jira_ac_field", "frontend", "testrail", "business_context", "inferred"]},
                    "notes": {"type": "string"},
                },
                "required": ["id", "statement", "gherkin", "source"],
            },
        },
        "conflicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "topic": {"type": "string"}, "jira": {"type": "string"}, "frontend": {"type": "string"},
                    "testrail": {"type": "string"}, "resolution": {"type": "string"},
                },
                "required": ["topic", "resolution"],
            },
        },
        "outdated_testrail_cases": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"}, "title": {"type": "string"},
                    "reason": {"type": "string"}, "suggested_update": {"type": "string"},
                },
                "required": ["case_id", "reason", "suggested_update"],
            },
        },
        "open_questions": {"type": "array", "items": {"type": "string"}},
        "business_updates": {
            "type": "object",
            "description": "Durable domain knowledge only (no test data, no ticket logistics).",
            "properties": {
                "glossary": {"type": "array", "items": {"type": "object", "properties": {"term": {"type": "string"}, "meaning": {"type": "string"}}, "required": ["term", "meaning"]}},
                "rules": {"type": "array", "items": {"type": "object", "properties": {"area": {"type": "string"}, "rule": {"type": "string"}}, "required": ["area", "rule"]}},
                "superseded_rules": {"type": "array", "items": {"type": "object", "properties": {"area": {"type": "string"}, "old_rule": {"type": "string"}, "new_rule": {"type": "string"}}, "required": ["old_rule", "new_rule"]}},
            },
        },
    },
    "required": ["feature_area", "acceptance_criteria", "conflicts", "outdated_testrail_cases", "open_questions", "business_updates"],
}

TC_TOOL = "submit_test_cases"
TC_SCHEMA = {
    "type": "object",
    "properties": {
        "test_cases": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "pre_conditions": {"type": "array", "items": {"type": "string"}},
                    "steps": {"type": "array", "items": {"type": "string"}},
                    "expected_result": {"type": "string"},
                    "ac_ids": {"type": "array", "items": {"type": "string"}},
                    "case_type": {"type": "string", "enum": ["positive", "negative", "boundary", "regression", "ui"]},
                    "priority": {"type": "string", "enum": ["High", "Medium", "Low"]},
                    "testrail_link": {
                        "type": "object",
                        "properties": {
                            "case_id": {"type": "string"},
                            "action": {"type": "string", "enum": ["new", "update_existing", "duplicate_of_existing"]},
                        },
                        "required": ["action"],
                    },
                },
                "required": ["title", "pre_conditions", "steps", "expected_result", "ac_ids", "case_type", "priority", "testrail_link"],
            },
        },
        "coverage_notes": {"type": "string"},
    },
    "required": ["test_cases"],
}

AUTO_TOOL = "submit_automation"
AUTO_SCHEMA = {
    "type": "object",
    "properties": {
        "feature_slug": {"type": "string", "description": "kebab-case feature folder name, e.g. time-in-country"},
        "files": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": ["fixture", "ui", "commands", "spec"]},
                    "path": {"type": "string", "description": "Path relative to the automation repo root."},
                    "content": {"type": "string"},
                },
                "required": ["kind", "path", "content"],
            },
        },
        "test_case_mapping": {"type": "array", "items": {"type": "object", "properties": {"test_case_title": {"type": "string"}, "it_title": {"type": "string"}, "automated": {"type": "boolean"}, "reason_if_not": {"type": "string"}}, "required": ["test_case_title", "automated"]}},
        "missing_test_ids": {"type": "array", "items": {"type": "object", "properties": {"element": {"type": "string"}, "suggested_test_id": {"type": "string"}, "file_hint": {"type": "string"}}, "required": ["element", "suggested_test_id"]}},
        "support_file_imports": {"type": "array", "items": {"type": "string"}, "description": "Lines to add to cypress/support/e2e.js, if any."},
        "assumptions": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["feature_slug", "files", "test_case_mapping", "missing_test_ids", "assumptions"],
}


# ----------------------------------------------------------------------------- builders
def acceptance_prompt(context_text: str) -> str:
    return f"""{context_text}

TASK: Produce the complete, testable acceptance criteria for this ticket.
- Start from the ACs extracted from the ticket (keep their meaning, sharpen wording, add concrete values).
- Add ACs the sources clearly imply (negative/validation paths, each variant, each party, status changes, side effects
  such as stipulations being cleared). Do not add speculative ACs - put those in open_questions.
- Record every disagreement between Jira, frontend and TestRail in conflicts, with the resolution per the precedence rules.
- List TestRail cases from <testrail_existing_cases> whose expectations this ticket makes outdated.
- business_updates: durable domain facts a new QA engineer should know (glossary terms, business rules per feature area,
  and superseded_rules when this ticket changes a rule already present in <business_context>).
Return via the {AC_TOOL} tool."""


def testcase_prompt(context_text: str, acs: dict, number_hint: str = "") -> str:
    ac_block = json.dumps(
        {"feature_area": acs.get("feature_area"), "acceptance_criteria": acs.get("acceptance_criteria", []),
         "conflicts": acs.get("conflicts", []), "outdated_testrail_cases": acs.get("outdated_testrail_cases", [])},
        indent=2,
    )
    return f"""{context_text}

<acceptance_criteria>
{ac_block}
</acceptance_criteria>

{STYLE_GUIDE}
{COVERAGE_RULES}
{_few_shot_block()}

TASK: Write the TestRail test cases for this ticket. {number_hint}
pre_conditions and steps are arrays (one item per line, no numbering - the exporter handles formatting).
Return via the {TC_TOOL} tool."""


def testcase_repair_prompt(previous: dict, issues: list[str]) -> str:
    return f"""Your previous test cases failed validation:
{chr(10).join('- ' + i for i in issues)}

Previous output:
{json.dumps(previous, indent=2)}

Fix every issue (add cases for uncovered ACs, correct titles/expected results), keep everything that was valid,
and return the COMPLETE corrected set via the {TC_TOOL} tool.

{STYLE_GUIDE}"""


def automation_prompt(context_text: str, test_cases: list[dict], ticket_key: str, feature_area: str) -> str:
    return f"""{context_text}

<test_cases_to_automate>
{json.dumps(test_cases, indent=2)}
</test_cases_to_automate>

{ANTI_FLAKE_RULES}

TASK: Generate Cypress automation for {ticket_key} ({feature_area}) as exactly four files:
- kind "fixture":  test data JSON            (default path: cypress/fixtures/<feature_slug>/{ticket_key.lower()}.json)
- kind "ui":       page object + selectors   (default path: cypress/support/ui/<FeaturePascal>UI.js)
- kind "commands": feature custom commands   (default path: cypress/support/commands/<feature_slug>.commands.js)
- kind "spec":     the spec                  (default path: cypress/e2e/<feature_slug>/{ticket_key.lower()}.cy.js)
If <automation_repo_conventions> shows a different layout, module style (import/require), naming or existing helper
commands, follow the repo instead of the defaults and reuse its existing commands.
Automate every case that is automatable at UI+API level; mark the rest automated=false with the reason.
Return via the {AUTO_TOOL} tool."""


def automation_repair_prompt(previous: dict, issues: list[str]) -> str:
    return f"""The generated automation violated the stability contract:
{chr(10).join('- ' + i for i in issues)}

Previous files:
{json.dumps(previous.get('files', []), indent=2)}

Fix every violation without weakening coverage. If a selector does not exist in the frontend test-id list, move the
element to missing_test_ids and use a scoped cy.contains() with exact frontend wording instead.
Return ALL four files again (complete contents) plus the other fields via the {AUTO_TOOL} tool.

{ANTI_FLAKE_RULES}"""
