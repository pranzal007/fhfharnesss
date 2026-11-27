# FHF Business Context

> Auto-maintained by `qagen` from `knowledge/business_context.json` - regenerated on every run.
> It is fed back into every generation so terminology and rules stay consistent.
> Edit only inside the **Team Notes** markers; everything else is overwritten.

_Last updated: 2026-11-27 07:42 · last run: TestRail-baseline (seed) · 1 feature areas · 7 glossary terms · 1 runs logged_

## Contents

- [Glossary](#glossary)
- [Feature areas](#feature-areas)
  - [Time in Country Verification](#time-in-country-verification)
- [Generation log](#generation-log)
- [Team notes](#team-notes)

## Glossary

| Term | Meaning | Sources |
|---|---|---|
| Applicant / Coapplicant | The primary and secondary parties on a loan application; each has its own panels and stipulations. | TestRail-baseline |
| Date Proved | Panel field populated from the date field extracted from the proof document. | TestRail-baseline |
| Form of Proof | Panel field recording which document type proved the requirement. | TestRail-baseline |
| IIQ | Document extraction step that reads fields from uploaded documents and evaluates the IIQ questions used to auto-populate verification panels. | TestRail-baseline |
| Stipulation | A condition raised on an application that verification must satisfy (clear), identified by codes such as APPLICANT_MUST_PROVE_9_MONTHS_CONSECUTIVE_RESIDENCY_IN_US. | TestRail-baseline |
| Time in Country panel | VM verification panel that proves 9 months of consecutive US residency for a party on the application. | TestRail-baseline |
| VM | Verification Module - where application verification panels and stipulations are worked. | TestRail-baseline |

## Feature areas

### Time in Country Verification

Proving 9 months of consecutive US residency for the Applicant and Coapplicant in VM using uploaded documents extracted by IIQ.

**Business rules**

- The Time in Country verification panel in VM is triggered by the APPLICANT_MUST_PROVE_9_MONTHS_CONSECUTIVE_RESIDENCY_IN_US stipulation for the Applicant and the COAPPLICANT_MUST_PROVE_9_MONTHS_CONSECUTIVE_RESIDENCY_IN_US stipulation for the Coapplicant. _(TestRail-baseline)_
- Uploaded proof documents are extracted by IIQ; the panel auto-populates only when the IIQ questions pass. _(TestRail-baseline)_
- A qualifying document must be dated more than 9 months prior to today. _(TestRail-baseline)_
- Bank Statement: Form of Proof = 'Bank Statements', Date Proved = statement_begin_date. _(TestRail-baseline)_
- Pay-stub: Form of Proof = 'Pay-stub', Date Proved = pay_date. _(TestRail-baseline)_
- US Driver's License: Form of Proof = 'US issued photo ID', Date Proved = issue_date. _(TestRail-baseline)_
- Utility Bill or Phone Bill: Form of Proof = 'Utility/Cell bill', Date Proved = bill_issue_date. _(TestRail-baseline)_
- On a pass, Document is acceptable = 'Yes' and the panel status becomes 'Passed'. _(TestRail-baseline)_
- When IIQ questions fail, Document is acceptable, Form of Proof and Date Proved are not auto-populated and the panel status remains pending. _(TestRail-baseline)_
- When both Applicant and Coapplicant Time in Country panels pass, both residency stipulations are cleared. _(TestRail-baseline)_

**Tickets:** TestRail-baseline

## Generation log

| Date | Ticket | Command | Area | ACs | Test cases | Conflicts | Outdated TestRail |
|---|---|---|---|---|---|---|---|
| 2026-11-27 07:42 | TestRail-baseline | seed | Time in Country Verification | - | 9 | - | - |

## Team notes

<!-- TEAM-NOTES:START -->
_Add team knowledge here (environments, test data tips, gotchas). This block is never overwritten._
<!-- TEAM-NOTES:END -->
