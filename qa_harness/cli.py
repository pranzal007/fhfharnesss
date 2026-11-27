"""qagen - FHF QA harness command line.

  qagen testcases EL-7952                 ACs + TestRail CSV + report, updates BUSINESS_CONTEXT.md
  qagen acs EL-7952                       acceptance criteria only
  qagen automate EL-7952 --write-to-repo  Cypress fixture / UI / commands / spec (stability-gated)
  qagen batch --sprint "Sprint 26.2.6 EL" --qa-assignee "Pranjal Timsina"
  qagen testrail sync | import cases.csv | search "time in country"
  qagen lint cypress/e2e/**/*.cy.js       run the stability gate on any spec
  qagen burnin cypress/e2e/x/el-1.cy.js --runs 10
  qagen business show | rebuild
  qagen doctor                            check every source connection
"""
from __future__ import annotations

import argparse
import logging
import shutil
import subprocess
import sys
from pathlib import Path

from .business_context import BusinessContext
from .config import Settings
from .flake_lint import lint_paths
from .llm import LLMError
from .sources.frontend import FrontendIndex
from .sources.jira import JiraClient, JiraError
from .sources.testrail import TestRailClient, TestRailError, TestRailStore


def _path(value: str) -> Path:
    """Path argument that expands a literal '~' (quoting stops the shell doing it)."""
    return Path(value).expanduser()


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(level=logging.DEBUG if verbose else logging.INFO, stream=sys.stderr,
                        format="%(asctime)s %(levelname)-7s %(message)s", datefmt="%H:%M:%S")


def _common(p: argparse.ArgumentParser) -> None:
    p.add_argument("ticket", help="Jira key, e.g. EL-7952")
    p.add_argument("--focus", default="", help="Extra QA focus / keywords, e.g. 'time in country, coapplicant'")
    p.add_argument("--offline", action="store_true", help="Use the cached Jira ticket instead of calling Jira")
    p.add_argument("--frontend-path", default="", help="Only rank frontend files whose path contains this, e.g. src/modules/vm")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="qagen", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-v", "--verbose", action="store_true")
    parser.add_argument("--env", type=_path, help="Path to a .env file (default: repo root .env)")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("acs", help="Generate acceptance criteria")
    _common(p)
    p.add_argument("--no-business-update", action="store_true")

    p = sub.add_parser("testcases", help="Generate ACs + TestRail test cases")
    _common(p)
    p.add_argument("--no-business-update", action="store_true")

    p = sub.add_parser("automate", help="Generate Cypress automation for a ticket")
    _common(p)
    p.add_argument("--from-json", type=_path, help="Use this *_generation.json instead of output/<KEY>/")
    p.add_argument("--write-to-repo", action="store_true", help="Copy files into AUTOMATION_REPO_PATH")
    p.add_argument("--force", action="store_true", help="Overwrite existing files in the automation repo")
    p.add_argument("--allow-no-frontend", action="store_true", help="Generate even without the frontend repo (unverified selectors)")

    p = sub.add_parser("batch", help="Generate test cases for every ticket in a sprint")
    p.add_argument("--sprint", required=True, help='Exact sprint name, e.g. "Sprint 26.2.6 EL"')
    p.add_argument("--project", default=None)
    p.add_argument("--qa-assignee", default="", help="QA Assignee accountId or display name")
    p.add_argument("--automate", action="store_true", help="Also generate automation for each ticket")

    p = sub.add_parser("testrail", help="Manage the local TestRail case cache")
    tsub = p.add_subparsers(dest="tr_command", required=True)
    tsub.add_parser("sync", help="Pull all cases from the TestRail API")
    imp = tsub.add_parser("import", help="Import a TestRail CSV export")
    imp.add_argument("csv", type=_path)
    seed = tsub.add_parser("seed-context", help="Bootstrap BUSINESS_CONTEXT.md from the cached cases")
    seed.add_argument("--clusters", type=int, default=24, help="Maximum feature-area clusters (default: 24)")
    seed.add_argument("--per-cluster", type=int, default=25, help="Cases sampled per cluster (default: 25)")
    seed.add_argument("--min-size", type=int, default=15, help="Ignore clusters smaller than this (default: 15)")
    seed.add_argument("--dry-run", action="store_true", help="Show the clusters and sample titles without calling the model")
    srch = tsub.add_parser("search", help="Show the cases the harness would pick")
    srch.add_argument("query")
    srch.add_argument("--ticket", default="NONE-0")

    p = sub.add_parser("lint", help="Run the Cypress stability gate on files")
    p.add_argument("files", nargs="+", type=_path)
    p.add_argument("--no-inventory", action="store_true", help="Skip checking selectors against the frontend repo")

    p = sub.add_parser("burnin", help="Run a spec N times to prove it is not flaky")
    p.add_argument("spec")
    p.add_argument("--runs", type=int, default=10)
    p.add_argument("--browser", default="electron")

    p = sub.add_parser("business", help="Business context file")
    bsub = p.add_subparsers(dest="b_command", required=True)
    bsub.add_parser("show", help="Print BUSINESS_CONTEXT.md")
    bsub.add_parser("rebuild", help="Re-render BUSINESS_CONTEXT.md from knowledge/business_context.json")

    sub.add_parser("doctor", help="Check configuration and connectivity of every source")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _setup_logging(args.verbose)
    settings = Settings.load(args.env)
    try:
        return _dispatch(args, settings)
    except (JiraError, TestRailError, LLMError) as exc:
        logging.getLogger("qa_harness").error("%s", exc)
        return 1
    except KeyboardInterrupt:
        return 130


def _dispatch(args: argparse.Namespace, settings: Settings) -> int:
    from . import pipeline  # lazy: keeps `qagen doctor` / `lint` fast and dependency-light

    if args.command == "acs":
        res = pipeline.run_acceptance(settings, args.ticket, args.focus, args.offline,
                                      update_business=not args.no_business_update, frontend_path_filter=args.frontend_path)
        print(res.text())
        return 0 if res.ok else 1

    if args.command == "testcases":
        res = pipeline.run_testcases(settings, args.ticket, args.focus, args.offline,
                                     update_business=not args.no_business_update, frontend_path_filter=args.frontend_path)
        print(res.text())
        return 0 if res.ok else 2

    if args.command == "automate":
        res = pipeline.run_automation(settings, args.ticket, args.focus, args.offline, from_json=args.from_json,
                                      write_to_repo=args.write_to_repo, force=args.force,
                                      allow_no_frontend=args.allow_no_frontend, frontend_path_filter=args.frontend_path)
        print(res.text())
        return 0 if res.ok else 1

    if args.command == "batch":
        jira = JiraClient(settings)
        tickets = jira.sprint_ticket_keys(args.sprint, args.project or settings.jira_default_project, args.qa_assignee)
        print(f"{len(tickets)} ticket(s) in {args.sprint}")
        from .harness import ContextHarness
        from .llm import ClaudeClient
        llm, harness, failures = ClaudeClient(settings), ContextHarness(settings, jira=jira), 0
        for key, summary in tickets:
            print(f"\n=== {key}: {summary}")
            try:
                print(pipeline.run_testcases(settings, key, llm=llm, harness=harness).text())
                if args.automate:
                    print(pipeline.run_automation(settings, key, llm=llm, harness=harness).text())
            except (JiraError, LLMError) as exc:
                failures += 1
                print(f"FAILED: {exc}")
        return 0 if not failures else 1

    if args.command == "testrail":
        store = TestRailStore(settings)
        if args.tr_command == "sync":
            added, updated = store.sync_from_api()
            print(f"TestRail sync: {added} added, {updated} updated, {len(store.cases)} cached -> {settings.testrail_cache_path}")
        elif args.tr_command == "import":
            added, updated = store.import_csv(args.csv)
            print(f"Imported {args.csv.name}: {added} added, {updated} updated, {len(store.cases)} cached")
        elif args.tr_command == "seed-context":
            return _seed_context(settings, store, args)
        else:
            for case, score, reason in store.find_relevant(args.ticket, args.query):
                print(f"{score:6.1f}  {case.case_id or '-':>8}  {case.title}   ({reason})")
        return 0

    if args.command == "lint":
        inventory = None
        if not args.no_inventory and settings.frontend_enabled:
            inventory = set(FrontendIndex(settings.frontend_repo_path, settings.frontend_include_dirs).build().inventory)
        issues = lint_paths(args.files, inventory)
        for issue in issues:
            print(issue)
        errors = sum(1 for i in issues if i.severity == "error")
        print(f"\n{errors} error(s), {len(issues) - errors} warning(s)"
              + ("" if inventory else "  (selectors not verified - FRONTEND_REPO_PATH not set)"))
        return 1 if errors else 0

    if args.command == "burnin":
        return _burnin(settings, args.spec, args.runs, args.browser)

    if args.command == "business":
        bc = BusinessContext(settings.business_json_path, settings.business_md_path)
        if args.b_command == "rebuild":
            bc.write_markdown()
            print(f"Rebuilt {settings.business_md_path}")
        else:
            print(settings.business_md_path.read_text(encoding="utf-8") if settings.business_md_path.exists() else "(not created yet)")
        return 0

    if args.command == "doctor":
        return _doctor(settings)
    return 1


def _seed_context(settings: Settings, store: TestRailStore, args: argparse.Namespace) -> int:
    from .llm import ClaudeClient
    from .seed_context import build_clusters, sample_cluster, seed_from_cases

    if not store.cases:
        print("No cached TestRail cases. Run `qagen testrail import <export.csv>` first.")
        return 1

    clusters = build_clusters(store.cases, max_clusters=args.clusters, min_size=args.min_size)
    if not clusters:
        print(f"No cluster reached --min-size {args.min_size}. Lower it or import more cases.")
        return 1
    covered = sum(c.size for c in clusters)
    print(f"{len(store.cases)} cases -> {len(clusters)} clusters covering {covered} cases "
          f"({covered * 100 // len(store.cases)}%)\n")

    if args.dry_run:
        for n, cluster in enumerate(clusters, 1):
            print(f"[{n:>2}] {cluster.size:>6} cases  keywords: {', '.join(cluster.keywords)}")
            for case in sample_cluster(store.cases, cluster, 3):
                print(f"            - {case.title[:100]}")
        print(f"\nDry run: no model calls made. Re-run without --dry-run to write "
              f"{settings.business_md_path.name} ({len(clusters)} model calls).")
        return 0

    bc = BusinessContext(settings.business_json_path, settings.business_md_path)
    try:
        llm = ClaudeClient(settings)
    except LLMError as exc:
        print(f"{exc}\nSeeding needs the model: glossary meanings and business rules are read "
              f"out of the cases, never guessed locally. Use --dry-run to inspect the clusters first.")
        return 1

    def progress(n: int, total: int, cluster, sampled: int) -> None:
        print(f"[{n}/{total}] {cluster.keywords[0]:<22} {cluster.size:>6} cases, {sampled} sampled ...", flush=True)

    totals = seed_from_cases(store.cases, bc, llm, max_clusters=args.clusters,
                             per_cluster=args.per_cluster, min_size=args.min_size, on_progress=progress)
    print(f"\nSeeded {totals['areas']} feature areas: +{totals['glossary_added']} glossary terms, "
          f"+{totals['rules_added']} business rules"
          + (f", {totals['failed']} cluster(s) failed" if totals["failed"] else ""))
    print(f"Wrote {settings.business_md_path}")
    return 0


def _burnin(settings: Settings, spec: str, runs: int, browser: str) -> int:
    if not settings.automation_repo_enabled:
        print("AUTOMATION_REPO_PATH is not set or does not exist.")
        return 1
    npx = shutil.which("npx")
    if not npx:
        print("npx not found on PATH - install Node.js.")
        return 1
    results = []
    for n in range(1, runs + 1):
        proc = subprocess.run([npx, "cypress", "run", "--spec", spec, "--browser", browser],
                              cwd=settings.automation_repo_path, capture_output=True, text=True)
        results.append(proc.returncode == 0)
        print(f"run {n:>2}/{runs}: {'PASS' if proc.returncode == 0 else 'FAIL'}")
        if proc.returncode != 0:
            tail = "\n".join(proc.stdout.splitlines()[-25:])
            print(f"--- failure output (tail) ---\n{tail}\n---")
    passed = sum(results)
    print(f"\nBurn-in: {passed}/{runs} passed -> {'STABLE' if passed == runs else 'FLAKY - do not merge'}")
    return 0 if passed == runs else 1


def _doctor(settings: Settings) -> int:
    ok = True

    def line(name: str, status: bool | None, detail: str) -> None:
        nonlocal ok
        mark = {True: "OK  ", False: "FAIL", None: "SKIP"}[status]
        ok = ok and status is not False
        print(f"[{mark}] {name:<16} {detail}")

    print(f"QA_HOME: {settings.home}\n")
    if settings.ssl_ca_bundle:
        line("CA bundle", Path(settings.ssl_ca_bundle).exists(), settings.ssl_ca_bundle)

    if settings.jira_enabled:
        try:
            me = JiraClient(settings)._request("GET", "/rest/api/3/myself")
            line("Jira", True, f"{settings.jira_base_url} as {me.get('displayName')}")
        except JiraError as exc:
            line("Jira", False, str(exc))
    else:
        line("Jira", False, "JIRA_BASE_URL / JIRA_EMAIL / JIRA_API_TOKEN not set")

    if settings.testrail_api_enabled:
        try:
            proj = TestRailClient(settings)._get(f"get_project/{settings.testrail_project_id}")
            line("TestRail API", True, f"project '{proj.get('name')}'")
        except TestRailError as exc:
            line("TestRail API", False, str(exc))
    else:
        line("TestRail API", None, "not configured (CSV import still works)")
    store = TestRailStore(settings)
    line("TestRail cache", bool(store.cases) or None,
         f"{len(store.cases)} cases (last saved {store.meta.get('saved_at', 'never')})")

    if settings.frontend_enabled:
        idx = FrontendIndex(settings.frontend_repo_path, settings.frontend_include_dirs).build()
        line("Frontend repo", True, f"{settings.frontend_repo_path} - {len(idx.texts)} files, {len(idx.inventory)} test ids")
        if not idx.inventory:
            print("       ! no data-testid/data-cy found - automation will report every element as a missing test id")
    else:
        line("Frontend repo", None, "FRONTEND_REPO_PATH not set (add it when fhf-dashboard access is ready)")

    if settings.automation_repo_enabled:
        has_cfg = any(settings.automation_repo_path.glob("cypress.config.*"))
        line("Automation repo", has_cfg, f"{settings.automation_repo_path}" + ("" if has_cfg else " - no cypress.config.* found"))
    else:
        line("Automation repo", None, "AUTOMATION_REPO_PATH not set (files are written to output/<KEY>/automation)")

    try:
        import anthropic  # noqa: F401
        line("Anthropic SDK", True, f"model {settings.anthropic_model}")
    except ImportError:
        line("Anthropic SDK", False, "pip install -r requirements.txt")
    line("Anthropic key", bool(settings.anthropic_api_key), "set" if settings.anthropic_api_key else "ANTHROPIC_API_KEY missing")
    line("Business file", settings.business_md_path.exists() or None, str(settings.business_md_path))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
