"""Static stability gate for generated Cypress code.

Catches the patterns that cause most flaky Cypress suites, and - when the frontend repo is
available - rejects any data-testid / data-cy selector that does not exist in fhf-dashboard.
Run standalone:  qagen lint path/to/spec.cy.js [more files...]
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass
class LintIssue:
    file: str
    line: int
    rule: str
    severity: str       # "error" | "warning"
    message: str
    snippet: str = ""

    def __str__(self) -> str:
        return f"{self.file}:{self.line} [{self.severity}] {self.rule}: {self.message}" + (f"  -> `{self.snippet}`" if self.snippet else "")


# (rule id, regex, severity, message)
RULES: list[tuple[str, re.Pattern, str, str]] = [
    ("hard-wait", re.compile(r"cy\.wait\(\s*\d"), "error",
     "Hard-coded wait. Wait on an intercepted alias (cy.wait('@alias')) or a retry-able assertion."),
    ("set-timeout", re.compile(r"\bsetTimeout\s*\("), "error", "setTimeout in tests is a timing race."),
    ("force-click", re.compile(r"force\s*:\s*true"), "error", "{ force: true } hides real actionability problems."),
    ("focused-or-skipped", re.compile(r"\b(?:it|describe|context|specify)\.(?:only|skip)\s*\("), "error",
     ".only/.skip must not be committed."),
    ("xpath", re.compile(r"cy\.xpath\s*\(|['\"`]//[a-zA-Z*]"), "error", "XPath selectors are brittle."),
    ("class-selector", re.compile(r"cy\.(?:get|find)\(\s*['\"`]\s*\.[A-Za-z_-]"), "error",
     "CSS class selectors change with styling. Use data-testid / data-cy."),
    ("id-or-tag-chain", re.compile(r"cy\.(?:get|find)\(\s*['\"`](?:#[A-Za-z]|(?:div|span|button|input|table|tr|td|li|ul|a)\b[^'\"`\]]*[ >])"),
     "error", "Tag/id selector chains are brittle. Use data-testid / data-cy."),
    ("positional-selector", re.compile(r":nth-(?:child|of-type)\(|\.eq\(\s*-?\d+\s*\)"), "warning",
     "Positional targeting breaks when order changes. Target by test id or scoped exact text."),
    ("jquery", re.compile(r"Cypress\.\$\s*\("), "error", "Cypress.$ bypasses retry-ability."),
    ("async-await", re.compile(r"\bawait\s+cy\.|async\s*\(\s*\)\s*=>\s*\{\s*\n?\s*(?:await\s+)?cy\."), "error",
     "async/await does not work with the cy command queue."),
    ("conditional-dom", re.compile(r"\$body\.find\(|if\s*\(\s*\$\w+\.(?:find|is|hasClass|text)\("), "error",
     "Conditional testing on DOM state is non-deterministic. Seed state via API instead."),
    ("swallow-exceptions", re.compile(r"uncaught:exception['\"`]\s*,\s*\(\s*\)\s*=>\s*(?:\{\s*return\s+)?false"), "warning",
     "Swallowing all app exceptions hides real failures; scope it to a known error message."),
    ("reload-wait", re.compile(r"cy\.reload\(\s*\)\s*;?\s*\n\s*cy\.wait"), "warning", "Reload-and-wait polling is flaky."),
    ("hardcoded-date", re.compile(r"""['"`](?:19|20)\d\d-\d\d-\d\d(?:T[\d:.]+Z?)?['"`]|new Date\(\s*['"`](?:19|20)\d\d"""), "warning",
     "Hard-coded calendar date. Compute time-relative data from today with a helper."),
    ("long-timeout", re.compile(r"timeout\s*:\s*(?:[3-9]\d{4}|\d{6,})"), "warning",
     "Very long timeout usually masks a missing intercept/alias wait."),
]

MULTILINE_RULES = {"reload-wait", "async-await"}

SELECTOR_PATTERNS = [
    re.compile(r"""data-(?:testid|test-id|test|cy|qa)\s*=\s*\\?["']?([A-Za-z0-9_\-:.]+)"""),
    re.compile(r"""(?:getBySel|getByTestId|findByTestId|getByCy|dataCy|bySel|testId)\(\s*['"`]([A-Za-z0-9_\-:.]+)['"`]"""),
]


def lint_source(name: str, text: str, inventory: set[str] | None = None) -> list[LintIssue]:
    issues: list[LintIssue] = []
    lines = text.splitlines()
    for idx, line in enumerate(lines, start=1):
        stripped = line.strip()
        if stripped.startswith("//") or stripped.startswith("*"):
            continue
        for rule, pattern, severity, message in RULES:
            if pattern.search(line):
                issues.append(LintIssue(name, idx, rule, severity, message, stripped[:120]))
    # multi-line rules are matched against the whole file
    for rule, pattern, severity, message in RULES:
        if rule not in MULTILINE_RULES:
            continue
        for m in pattern.finditer(text):
            line_no = text[: m.start()].count("\n") + 1
            if not any(i.rule == rule and i.line == line_no for i in issues):
                issues.append(LintIssue(name, line_no, rule, severity, message))

    is_spec = name.endswith((".cy.js", ".cy.ts", ".spec.js", ".spec.ts"))
    if is_spec and "cy.visit" in text and "cy.intercept" not in text and "intercept" not in text.lower():
        issues.append(LintIssue(name, 1, "no-intercepts", "warning",
                                "Spec visits pages but never intercepts network calls; waits will be timing-based."))
    if is_spec and re.search(r"^\s*let\s+\w+\s*;?\s*$", text, re.M) and re.search(r"\bit\(", text):
        issues.append(LintIssue(name, 1, "shared-state", "warning",
                                "Top-level `let` shared across tests couples them; use aliases or beforeEach."))

    if inventory:
        for pattern in SELECTOR_PATTERNS:
            for m in pattern.finditer(text):
                sel = m.group(1)
                if sel and sel not in inventory and "${" not in sel:
                    line_no = text[: m.start()].count("\n") + 1
                    issues.append(LintIssue(name, line_no, "unknown-selector", "error",
                                            f"'{sel}' is not a test id that exists in the frontend repo.", sel))
    return issues


def lint_files(files: dict[str, str], inventory: set[str] | None = None) -> list[LintIssue]:
    issues: list[LintIssue] = []
    for name, text in files.items():
        if name.endswith((".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs")):
            issues.extend(lint_source(name, text, inventory))
    return issues


def lint_paths(paths: list[Path], inventory: set[str] | None = None) -> list[LintIssue]:
    return lint_files({str(p): p.read_text(encoding="utf-8") for p in paths}, inventory)
