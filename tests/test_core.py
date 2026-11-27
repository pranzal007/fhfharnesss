"""Run with:  python -m unittest discover -s tests -v   (no network, no API key needed)."""
from __future__ import annotations

import csv
import json
import tempfile
import unittest
from pathlib import Path

from qa_harness.business_context import BusinessContext
from qa_harness.config import Settings
from qa_harness.exporters import write_testrail_csv
from qa_harness.flake_lint import lint_source
from qa_harness.generators.testcases import validate_test_cases
from qa_harness.harness import ContextHarness
from qa_harness.sources.jira import JiraTicket, adf_to_text, extract_acceptance_criteria
from qa_harness.sources.testrail import TestRailStore, load_cases_from_csv

ROOT = Path(__file__).resolve().parent.parent
EXAMPLE_CSV = ROOT / "examples" / "testrail_format_reference.csv"


class FakeLLM:
    """Returns queued responses per tool name and records every prompt."""

    def __init__(self, responses: dict[str, list[dict]]):
        self.responses = {k: list(v) for k, v in responses.items()}
        self.calls: list[dict] = []

    def call_tool(self, system, user, tool_name, tool_description, schema, max_tokens=None):
        self.calls.append({"tool": tool_name, "user": user})
        queue = self.responses[tool_name]
        return json.loads(json.dumps(queue.pop(0) if len(queue) > 1 else queue[0]))


def make_settings(home: Path) -> Settings:
    s = Settings(home=home)
    s.output_dir, s.cache_dir, s.knowledge_dir = home / "output", home / ".cache", home / "knowledge"
    s.business_md_path = home / "BUSINESS_CONTEXT.md"
    return s


class JiraParsingTests(unittest.TestCase):
    def test_adf_keeps_bold_headings_and_lists(self):
        adf = {"type": "doc", "content": [
            {"type": "paragraph", "content": [{"type": "text", "text": "Acceptance Criteria:", "marks": [{"type": "strong"}]}]},
            {"type": "bulletList", "content": [
                {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Panel passes with Bank Statement"}]}]},
                {"type": "listItem", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "Stipulation is cleared"}]}]},
            ]},
        ]}
        text = adf_to_text(adf)
        self.assertIn("**Acceptance Criteria:**", text)
        self.assertEqual(extract_acceptance_criteria(text), ["Panel passes with Bank Statement", "Stipulation is cleared"])

    def test_parse_real_issue_payload(self):
        from qa_harness.sources.jira import JiraClient
        s = make_settings(Path(tempfile.gettempdir()))
        s.jira_base_url = "https://firsthelpfinancial.atlassian.net"
        raw = {"key": "EL-7952", "names": {"customfield_10020": "Sprint", "customfield_10111": "QA Assignee"},
               "fields": {"summary": "Accept Passport", "issuetype": {"name": "Story"}, "status": {"name": "In QA"},
                          "description": {"type": "doc", "content": [{"type": "paragraph", "content": [{"type": "text", "text": "See https://www.figma.com/file/abc"}]}]},
                          "customfield_10020": [{"name": "Sprint 26.2.5 EL", "state": "closed"}, {"name": "Sprint 26.2.6 EL", "state": "active"}],
                          "customfield_10111": {"displayName": "Pranjal Timsina"},
                          "comment": {"comments": [
                              {"author": {"displayName": "PO"}, "created": "2026-11-01T10:00:00.000+0000", "body": "old"},
                              {"author": {"displayName": "Dev"}, "created": "2026-11-20T10:00:00.000+0000", "body": "new decision"}]}}}
        tk = JiraClient(s)._parse_issue(raw)
        self.assertEqual((tk.sprint, tk.qa_assignee, tk.comments[0].body), ("Sprint 26.2.6 EL", "Pranjal Timsina", "new decision"))
        self.assertEqual(tk.design_links, ["https://www.figma.com/file/abc"])
        self.assertEqual(tk.url, "https://firsthelpfinancial.atlassian.net/browse/EL-7952")

    def test_ac_fallback_to_bullets(self):
        self.assertEqual(extract_acceptance_criteria("Intro\n- first rule\n- second rule"), ["first rule", "second rule"])
        self.assertEqual(extract_acceptance_criteria("just prose"), [])


class CsvAndTestRailTests(unittest.TestCase):
    def test_reference_csv_round_trip(self):
        cases = load_cases_from_csv(EXAMPLE_CSV)
        self.assertEqual(len(cases), 9)
        self.assertTrue(all(c.title.startswith("Verify that") for c in cases))
        self.assertEqual(len(cases[0].steps.splitlines()), 5)
        with EXAMPLE_CSV.open(encoding="utf-8") as fh:
            self.assertEqual(next(csv.reader(fh)), ["Title", "Pre-Condition", "Steps", "Expected Result"])

    def test_numbered_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_testrail_csv([{"title": "Verify that x", "pre_conditions": ["a", "b"], "steps": ["s1", "s2"],
                                        "expected_result": "x should be y"}], Path(tmp) / "o.csv", numbered=True)
            with path.open(encoding="utf-8") as fh:
                row = list(csv.DictReader(fh))[0]
            self.assertEqual(row["Steps"], "1. s1\n2. s2")

    def test_refs_match_ranks_first(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = TestRailStore(make_settings(Path(tmp)))
            store.import_csv(EXAMPLE_CSV)
            store.cases[8].refs = "EL-9001"
            hits = store.find_relevant("EL-9001", "pay-stub time in country")
            self.assertTrue(hits[0][2].startswith("References"))
            self.assertIn("Pay-stub", hits[1][0].title)


class BusinessContextTests(unittest.TestCase):
    def test_dedupe_supersede_and_notes(self):
        with tempfile.TemporaryDirectory() as tmp:
            md = Path(tmp) / "B.md"
            bc = BusinessContext(Path(tmp) / "b.json", md)
            bc.apply_updates("EL-1", "t", "Time in Country", {
                "rules": [{"area": "Time in Country", "rule": "Document must be dated more than 9 months prior to today."}],
                "glossary": [{"term": "IIQ", "meaning": "extraction"}]}, {"test_cases": 3}, "testcases")
            md.write_text(md.read_text().replace("_Add team knowledge here", "Use QA env 2 for IIQ. _Add team knowledge here"))
            changes = bc.apply_updates("EL-2", "t2", "Time in Country", {
                "rules": [{"area": "Time in Country", "rule": "Document must be dated more than 9 months prior to today."}],
                "superseded_rules": [{"area": "Time in Country",
                                      "old_rule": "Document must be dated more than 9 months prior to today.",
                                      "new_rule": "Document must be dated more than 12 months prior to today."}],
                "glossary": [{"term": "iiq", "meaning": "dup"}]}, {"test_cases": 4}, "testcases")
            self.assertEqual(changes["glossary_added"], 0)
            self.assertEqual(changes["rules_superseded"], 1)
            text = md.read_text()
            self.assertIn("12 months", text)
            self.assertIn("~~Document must be dated more than 9 months", text)
            self.assertIn("Use QA env 2 for IIQ.", text)          # team notes preserved
            self.assertEqual(len(bc.data["ticket_log"]), 2)


class LintAndValidationTests(unittest.TestCase):
    BAD = """describe('EL-1', () => {
  it.only('Verify that x', () => {
    cy.visit('/apps/1');
    cy.wait(3000);
    cy.get('.btn-primary').click({ force: true });
    cy.get('[data-testid="ghost-button"]').should('be.visible');
  });
});"""
    GOOD = """describe('EL-1 | Time in Country', () => {
  beforeEach(() => { cy.intercept('POST', '**/documents').as('upload'); });
  it('Verify that x', () => {
    cy.visit('/apps/1');
    cy.get('[data-testid="tic-upload-input"]').selectFile('cypress/fixtures/tic/bank.pdf');
    cy.wait('@upload').its('response.statusCode').should('eq', 201);
    cy.get('[data-testid="tic-status"]').should('have.text', 'Passed');
  });
});"""

    def test_lint_flags_flaky_patterns(self):
        rules = {i.rule for i in lint_source("x.cy.js", self.BAD, {"tic-status"})}
        self.assertTrue({"hard-wait", "force-click", "focused-or-skipped", "class-selector", "unknown-selector", "no-intercepts"} <= rules)

    def test_lint_passes_stable_spec(self):
        issues = lint_source("x.cy.js", self.GOOD, {"tic-upload-input", "tic-status"})
        self.assertEqual([str(i) for i in issues], [])

    def test_validation_finds_uncovered_ac(self):
        acs = [{"id": "AC-01", "statement": "a"}, {"id": "AC-02", "statement": "b"}]
        cases = [{"title": "Verify that a", "pre_conditions": ["p"], "steps": ["1", "2"], "expected_result": "x should be y", "ac_ids": ["AC-01"]}]
        issues = validate_test_cases(cases, acs)
        self.assertEqual(len(issues), 1)
        self.assertIn("AC-02", issues[0])


# --------------------------------------------------------------------------- end-to-end
AC_RESPONSE = {
    "feature_area": "Time in Country Verification",
    "area_summary": "Proving US residency.",
    "acceptance_criteria": [
        {"id": "1", "statement": "Bank Statement older than 9 months passes the panel", "gherkin": "Given..When..Then..", "source": "jira_description"},
        {"id": "2", "statement": "Passport is accepted as US issued photo ID", "gherkin": "Given..When..Then..", "source": "jira_comment"},
    ],
    "conflicts": [{"topic": "Passport", "jira": "accepted", "testrail": "not listed", "resolution": "Jira wins"}],
    "outdated_testrail_cases": [{"case_id": "C3", "reason": "no passport", "suggested_update": "add passport"}],
    "open_questions": ["Expired passports?"],
    "business_updates": {"rules": [{"area": "Time in Country Verification", "rule": "Passport: Form of Proof = 'US issued photo ID', Date Proved = issue_date."}],
                         "glossary": [{"term": "IIQ", "meaning": "dup"}]},
}
TC_FIRST = {"test_cases": [
    {"title": "Verify that Time in Country panel passes with Bank Statement document", "pre_conditions": ["Application exists in VM with Applicant"],
     "steps": ["Navigate to the VM application", "Upload a Bank Statement"], "expected_result": "Time in Country panel status should be 'Passed'",
     "ac_ids": ["AC-01"], "case_type": "positive", "priority": "High", "testrail_link": {"action": "duplicate_of_existing", "case_id": "C1"}},
]}
TC_FIXED = {"test_cases": TC_FIRST["test_cases"] + [
    {"title": "Verify that Time in Country panel passes with Passport document", "pre_conditions": ["Application exists in VM with Applicant"],
     "steps": ["Navigate to the VM application", "Upload a Passport with issue_date more than 9 months prior to today"],
     "expected_result": "Form of Proof field should be 'US issued photo ID'", "ac_ids": ["AC-02"], "case_type": "positive",
     "priority": "High", "testrail_link": {"action": "new"}},
]}
FLAKY_FILES = {"feature_slug": "time-in-country", "test_case_mapping": [{"test_case_title": "x", "automated": True}],
               "missing_test_ids": [], "assumptions": [], "files": [
                   {"kind": "fixture", "path": "cypress/fixtures/tic/el-9001.json", "content": "{}"},
                   {"kind": "ui", "path": "cypress/support/ui/TicUI.js", "content": "export const sel = { panel: '[data-testid=\"made-up-id\"]' };"},
                   {"kind": "commands", "path": "../../etc/evil.js", "content": "Cypress.Commands.add('x', () => {});"},
                   {"kind": "spec", "path": "cypress/e2e/tic/el-9001.cy.js", "content": "it('x', () => { cy.visit('/'); cy.wait(5000); });"}]}
STABLE_FILES = {**FLAKY_FILES, "files": [
    {"kind": "fixture", "path": "cypress/fixtures/tic/el-9001.json", "content": "{\"docType\": \"Passport\"}"},
    {"kind": "ui", "path": "cypress/support/ui/TicUI.js", "content": "export const sel = { status: '[data-testid=\"tic-status\"]' };"},
    {"kind": "commands", "path": "cypress/support/commands/tic.commands.js", "content": "Cypress.Commands.add('seedTic', () => cy.request('POST', '/api/test/seed'));"},
    {"kind": "spec", "path": "cypress/e2e/tic/el-9001.cy.js", "content": LintAndValidationTests.GOOD}]}


class EndToEndTests(unittest.TestCase):
    def test_full_pipeline_with_fake_llm(self):
        from qa_harness import pipeline

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            s = make_settings(home)
            # Jira ticket from cache (offline), TestRail from the reference CSV, a tiny fake frontend repo.
            s.jira_cache_dir.mkdir(parents=True)
            ticket = JiraTicket(key="EL-9001", summary="Accept Passport as proof in Time in Country panel", issue_type="Story",
                                description="**Acceptance Criteria:**\n- Passport is accepted\n- Bank Statement still passes", url="https://x/browse/EL-9001")
            (s.jira_cache_dir / "EL-9001.json").write_text(json.dumps(ticket.to_json()))
            TestRailStore(s).import_csv(EXAMPLE_CSV)
            s.knowledge_dir.mkdir(parents=True)
            (s.knowledge_dir / "business_context.json").write_text((ROOT / "knowledge" / "business_context.json").read_text())
            fe = home / "fe" / "src" / "vm"
            fe.mkdir(parents=True)
            (fe / "TimeInCountryPanel.tsx").write_text(
                'export const P = () => <div data-testid="tic-panel"><input data-testid="tic-upload-input"/>'
                '<span data-testid="tic-status">{status}</span><label label="Form of Proof"/></div>;\n'
                "const save = (id) => axios.post(`/api/v1/applications/${id}/documents`, body);\n")
            s.frontend_repo_path = home / "fe"
            s.automation_repo_path = home / "cy"
            s.automation_repo_path.mkdir()
            (s.automation_repo_path / "cypress.config.js").write_text("module.exports = {}")

            llm = FakeLLM({"submit_acceptance_criteria": [AC_RESPONSE], "submit_test_cases": [TC_FIRST, TC_FIXED],
                           "submit_automation": [FLAKY_FILES, STABLE_FILES]})
            harness = ContextHarness(s)

            res = pipeline.run_testcases(s, "EL-9001", offline=True, llm=llm, harness=harness)
            self.assertTrue(res.ok, res.text())
            # Context harness put all sources in front of the model
            first_prompt = llm.calls[0]["user"]
            for marker in ("<jira_ticket", "tic-status", "/api/v1/applications", "<testrail_existing_cases", "Time in Country Verification"):
                self.assertIn(marker, first_prompt)
            # Validation triggered one repair round (AC-02 uncovered at first)
            self.assertEqual([c["tool"] for c in llm.calls].count("submit_test_cases"), 2)

            out = home / "output" / "EL-9001"
            with (out / "EL-9001_testcases.csv").open(encoding="utf-8") as fh:
                self.assertEqual(len(list(csv.DictReader(fh))), 2)
            with (out / "EL-9001_testcases_new_only.csv").open(encoding="utf-8") as fh:
                self.assertEqual(len(list(csv.DictReader(fh))), 1)
            report = (out / "EL-9001_report.md").read_text()
            self.assertIn("Jira wins", report)
            self.assertIn("| AC-02 | TC02 |", report)
            business = s.business_md_path.read_text()
            self.assertIn("Passport: Form of Proof", business)
            self.assertIn("| EL-9001 | testcases |", business)

            res = pipeline.run_automation(s, "EL-9001", offline=True, llm=llm, harness=harness, write_to_repo=True)
            self.assertTrue(res.ok, res.text())
            self.assertEqual([c["tool"] for c in llm.calls].count("submit_automation"), 2)   # flaky -> repaired
            self.assertTrue((s.automation_repo_path / "cypress/e2e/tic/el-9001.cy.js").exists())
            self.assertFalse((home / "etc").exists())                                      # path traversal blocked
            self.assertIn("Passed - no anti-patterns", (out / "EL-9001_automation_report.md").read_text())


class TestCsvIdentity(unittest.TestCase):
    """Exports without an ID column must not collapse distinct cases onto their title."""

    HEADER = "Title,Preconditions,Steps,Expected Result\n"

    def _load(self, body: str) -> list:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "export.csv"
            path.write_text(self.HEADER + body, encoding="utf-8")
            return load_cases_from_csv(path)

    def test_same_title_different_body_are_distinct(self):
        cases = self._load(
            "Test plan,,Open the dealer portal,Portal opens\n"
            "Test plan,,Open the funding dashboard,Dashboard opens\n"
        )
        self.assertEqual(len({c.uid for c in cases}), 2)

    def test_identical_rows_share_a_uid(self):
        cases = self._load(
            "Test plan,,Open the dealer portal,Portal opens\n"
            "test  plan ,,Open the dealer portal,Portal opens\n"
        )
        self.assertEqual(len({c.uid for c in cases}), 1)

    def test_case_id_still_wins_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "export.csv"
            path.write_text("ID,Title,Steps\nC12,A title,step one\n", encoding="utf-8")
            self.assertEqual(load_cases_from_csv(path)[0].uid, "C12")

    def test_reimport_replaces_rather_than_layers(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            (home / ".env").write_text(f"QA_OUTPUT_DIR={home}/out\nQA_KNOWLEDGE_DIR={home}/kn\n", encoding="utf-8")
            s = Settings.load(home / ".env")
            s.home = home
            s.cache_dir = home / ".cache"
            path = home / "export.csv"
            path.write_text(self.HEADER + "A case,,do a thing,it happens\n", encoding="utf-8")
            store = TestRailStore(s)
            store.import_csv(path)
            path.write_text(self.HEADER + "A renamed case,,do a thing,it happens\n", encoding="utf-8")
            store.import_csv(path)
            self.assertEqual([c.title for c in store.cases], ["A renamed case"])


class TestSeedContext(unittest.TestCase):
    def _cases(self):
        from qa_harness.sources.testrail import TestRailCase
        cases = []
        for i in range(40):
            cases.append(TestRailCase(case_id=f"C{i}", title=f"Verify the down payment floor for deal {i}",
                                      steps=f"set down payment {i}", expected="floor applied", source="csv:x.csv"))
        for i in range(40):
            cases.append(TestRailCase(case_id=f"D{i}", title=f"Verify stipulation wording for document {i}",
                                      steps=f"open stipulation {i}", expected="wording matches", source="csv:x.csv"))
        return cases

    def test_clusters_split_on_domain_vocabulary(self):
        from qa_harness.seed_context import build_clusters
        cases = self._cases()
        clusters = build_clusters(cases, max_clusters=8, min_size=5)
        self.assertGreaterEqual(len(clusters), 2)
        # Each cluster is about one topic: no cluster mixes down-payment with stipulation cases.
        for cluster in clusters:
            topics = {"payment" if "down payment" in cases[i].title else "stipulation"
                      for i in cluster.case_idx}
            self.assertEqual(len(topics), 1, f"{cluster.keywords} mixes {topics}")
        self.assertEqual({t for c in clusters for t in
                          ({"payment"} if "down payment" in cases[c.case_idx[0]].title else {"stipulation"})},
                         {"payment", "stipulation"})

    def test_tracker_ids_never_form_a_cluster(self):
        from qa_harness.seed_context import build_clusters
        from qa_harness.sources.testrail import TestRailCase
        cases = [TestRailCase(case_id=f"C{i}", title=f"NLOSI-{i} Sprint_25.3.5_EL_{i} regression check")
                 for i in range(40)]
        for cluster in build_clusters(cases, max_clusters=8, min_size=5):
            for kw in cluster.keywords:
                self.assertFalse(any(ch.isdigit() for ch in kw), kw)
                self.assertNotIn(kw, {"nlosi", "sprint", "regression"})

    def test_seed_writes_areas_rules_and_glossary(self):
        from qa_harness.seed_context import SEED_TOOL, seed_from_cases
        with tempfile.TemporaryDirectory() as tmp:
            bc = BusinessContext(Path(tmp) / "bc.json", Path(tmp) / "BC.md")
            llm = FakeLLM({SEED_TOOL: [{
                "feature_area": "Down Payment", "area_summary": "How the floor is applied.",
                "glossary": [{"term": "DP", "meaning": "Down payment"}],
                "rules": [{"area": "Down Payment", "rule": "The down payment never falls below the absolute minimum."}],
            }]})
            totals = seed_from_cases(self._cases(), bc, llm, max_clusters=8, per_cluster=5, min_size=5)
            self.assertGreaterEqual(totals["areas"], 2)
            self.assertEqual(totals["failed"], 0)
            md = (Path(tmp) / "BC.md").read_text()
            self.assertIn("Down Payment", md)
            self.assertIn("absolute minimum", md)
            self.assertIn("testrail-seed", md)
            # Deduped across clusters: the same rule/term is recorded once.
            self.assertEqual(totals["glossary_added"], 1)
            self.assertEqual(totals["rules_added"], 1)

    def test_one_failing_cluster_does_not_abort_the_rest(self):
        from qa_harness.seed_context import seed_from_cases

        class Boom:
            def __init__(self):
                self.n = 0

            def call_tool(self, *a, **kw):
                self.n += 1
                if self.n == 1:
                    raise RuntimeError("overloaded")
                return {"feature_area": "Later Area", "area_summary": "", "glossary": [], "rules": []}

        with tempfile.TemporaryDirectory() as tmp:
            bc = BusinessContext(Path(tmp) / "bc.json", Path(tmp) / "BC.md")
            totals = seed_from_cases(self._cases(), bc, Boom(), max_clusters=8, per_cluster=5, min_size=5)
            self.assertEqual(totals["failed"], 1)
            self.assertGreaterEqual(totals["areas"], 1)


if __name__ == "__main__":
    unittest.main()
