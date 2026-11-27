"""Configuration for the FHF QA harness.

Settings come from environment variables, optionally loaded from a `.env` file at the
repo root. Every source (Jira, TestRail, frontend repo, automation repo) is optional so the
harness degrades gracefully: whatever is configured becomes part of the source of truth.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_HOME = PACKAGE_DIR.parent


def load_env_file(path: Path) -> None:
    """Minimal .env loader (no external dependency). Existing env vars win."""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _bool(name: str, default: bool = False) -> bool:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _int(name: str, default: int) -> int:
    value = os.environ.get(name, "").strip()
    try:
        return int(value) if value else default
    except ValueError:
        return default


def _str(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _path(home: Path, name: str, default: str = "") -> Path | None:
    value = _str(name, default)
    if not value:
        return None
    p = Path(os.path.expanduser(value))
    return p if p.is_absolute() else (home / p).resolve()


def _list(name: str, default: str = "") -> list[str]:
    return [part.strip() for part in _str(name, default).split(",") if part.strip()]


@dataclass
class Settings:
    home: Path

    # Jira
    jira_base_url: str = ""
    jira_email: str = ""
    jira_api_token: str = ""
    jira_ac_field: str = ""            # optional custom field id; FHF keeps ACs in the description
    jira_default_project: str = "EL"
    jira_max_comments: int = 5

    # TestRail
    testrail_url: str = ""
    testrail_user: str = ""
    testrail_api_key: str = ""
    testrail_project_id: str = ""
    testrail_suite_id: str = ""
    testrail_top_k: int = 15

    # Frontend (fhf-dashboard) and automation repos
    frontend_repo_path: Path | None = None
    frontend_include_dirs: list[str] = field(default_factory=lambda: ["src"])
    frontend_top_files: int = 8
    frontend_char_budget: int = 45000
    automation_repo_path: Path | None = None

    # LLM
    anthropic_api_key: str = ""
    anthropic_model: str = "claude-sonnet-5-5"
    llm_max_tokens: int = 16000

    # Network
    ssl_ca_bundle: str = ""

    # Output / knowledge
    output_dir: Path = Path("output")
    cache_dir: Path = Path(".cache")
    knowledge_dir: Path = Path("knowledge")
    business_md_path: Path = Path("BUSINESS_CONTEXT.md")
    csv_number_lines: bool = False

    @classmethod
    def load(cls, env_file: Path | None = None) -> "Settings":
        home = Path(os.environ.get("QA_HOME") or DEFAULT_HOME).resolve()
        load_env_file(env_file or home / ".env")

        s = cls(home=home)
        s.jira_base_url = _str("JIRA_BASE_URL").rstrip("/")
        s.jira_email = _str("JIRA_EMAIL")
        s.jira_api_token = _str("JIRA_API_TOKEN")
        s.jira_ac_field = _str("JIRA_AC_FIELD")
        s.jira_default_project = _str("JIRA_DEFAULT_PROJECT", "EL")
        s.jira_max_comments = _int("JIRA_MAX_COMMENTS", 5)

        s.testrail_url = _str("TESTRAIL_URL").rstrip("/")
        s.testrail_user = _str("TESTRAIL_USER")
        s.testrail_api_key = _str("TESTRAIL_API_KEY")
        s.testrail_project_id = _str("TESTRAIL_PROJECT_ID")
        s.testrail_suite_id = _str("TESTRAIL_SUITE_ID")
        s.testrail_top_k = _int("TESTRAIL_TOP_K", 15)

        s.frontend_repo_path = _path(home, "FRONTEND_REPO_PATH")
        s.frontend_include_dirs = _list("FRONTEND_INCLUDE_DIRS", "src") or ["src"]
        s.frontend_top_files = _int("FRONTEND_TOP_FILES", 8)
        s.frontend_char_budget = _int("FRONTEND_CHAR_BUDGET", 45000)
        s.automation_repo_path = _path(home, "AUTOMATION_REPO_PATH")

        s.anthropic_api_key = _str("ANTHROPIC_API_KEY")
        s.anthropic_model = _str("ANTHROPIC_MODEL", "claude-sonnet-5-5")
        s.llm_max_tokens = _int("LLM_MAX_TOKENS", 16000)

        s.ssl_ca_bundle = _str("SSL_CA_BUNDLE")
        if s.ssl_ca_bundle:
            # Corporate TLS inspection: make requests/httpx trust the company root CA.
            os.environ.setdefault("REQUESTS_CA_BUNDLE", s.ssl_ca_bundle)
            os.environ.setdefault("SSL_CERT_FILE", s.ssl_ca_bundle)

        s.output_dir = _path(home, "QA_OUTPUT_DIR", "output") or home / "output"
        s.cache_dir = _path(home, "QA_CACHE_DIR", ".cache") or home / ".cache"
        s.knowledge_dir = _path(home, "QA_KNOWLEDGE_DIR", "knowledge") or home / "knowledge"
        s.business_md_path = _path(home, "BUSINESS_CONTEXT_MD", "BUSINESS_CONTEXT.md") or home / "BUSINESS_CONTEXT.md"
        s.csv_number_lines = _bool("CSV_NUMBER_LINES", False)
        return s

    # ---- capability flags -------------------------------------------------
    @property
    def jira_enabled(self) -> bool:
        return bool(self.jira_base_url and self.jira_email and self.jira_api_token)

    @property
    def testrail_api_enabled(self) -> bool:
        return bool(self.testrail_url and self.testrail_user and self.testrail_api_key and self.testrail_project_id)

    @property
    def frontend_enabled(self) -> bool:
        return bool(self.frontend_repo_path and self.frontend_repo_path.exists())

    @property
    def automation_repo_enabled(self) -> bool:
        return bool(self.automation_repo_path and self.automation_repo_path.exists())

    @property
    def requests_verify(self) -> bool | str:
        return self.ssl_ca_bundle or True

    @property
    def testrail_cache_path(self) -> Path:
        return self.cache_dir / "testrail" / "cases.json"

    @property
    def jira_cache_dir(self) -> Path:
        return self.cache_dir / "jira"

    @property
    def business_json_path(self) -> Path:
        return self.knowledge_dir / "business_context.json"
