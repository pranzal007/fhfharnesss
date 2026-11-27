"""Living business-context file.

`knowledge/business_context.json` is the canonical store; `BUSINESS_CONTEXT.md` is re-rendered
from it on every generation run. Each run can add glossary terms, add business rules to a
feature area, and supersede rules that a newer ticket changed (old rules are kept as history).
Anything written between the TEAM-NOTES markers in the markdown is preserved verbatim.
"""
from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from .text_utils import BM25Index, normalize_for_dedupe, slugify, tokenize

NOTES_START = "<!-- TEAM-NOTES:START -->"
NOTES_END = "<!-- TEAM-NOTES:END -->"
DEFAULT_NOTES = "_Add team knowledge here (environments, test data tips, gotchas). This block is never overwritten._"


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M")


def _similarity(a: str, b: str) -> float:
    ta, tb = set(tokenize(a)), set(tokenize(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


class BusinessContext:
    def __init__(self, json_path: Path, md_path: Path):
        self.json_path = json_path
        self.md_path = md_path
        self.data: dict[str, Any] = {"version": 1, "updated_at": "", "last_run": "", "glossary": [], "areas": [], "ticket_log": []}
        self.load()

    # ------------------------------------------------------------------ io
    def load(self) -> None:
        if self.json_path.exists():
            self.data.update(json.loads(self.json_path.read_text(encoding="utf-8")))

    def save(self) -> None:
        self.json_path.parent.mkdir(parents=True, exist_ok=True)
        self.json_path.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        self.write_markdown()

    # ------------------------------------------------------------------ helpers
    def _area(self, name: str) -> dict[str, Any]:
        slug = slugify(name)
        for area in self.data["areas"]:
            if area["slug"] == slug:
                return area
        area = {"name": name.strip() or "General", "slug": slug, "summary": "", "rules": [], "tickets": []}
        self.data["areas"].append(area)
        return area

    @staticmethod
    def _add_source(item: dict[str, Any], source: str) -> None:
        if source and source not in item.setdefault("sources", []):
            item["sources"].append(source)

    # ------------------------------------------------------------------ update
    def apply_updates(self, ticket_key: str, ticket_title: str, feature_area: str,
                      updates: dict[str, Any] | None, stats: dict[str, Any], command: str) -> dict[str, int]:
        updates = updates or {}
        changes = {"glossary_added": 0, "rules_added": 0, "rules_superseded": 0, "rules_confirmed": 0}
        area = self._area(feature_area or "General")
        if ticket_key and ticket_key not in area["tickets"]:
            area["tickets"].append(ticket_key)
        if updates.get("area_summary") and not area.get("summary"):
            area["summary"] = updates["area_summary"].strip()

        # Glossary
        existing_terms = {normalize_for_dedupe(g["term"]): g for g in self.data["glossary"]}
        for entry in updates.get("glossary", []) or []:
            term, meaning = (entry.get("term") or "").strip(), (entry.get("meaning") or "").strip()
            if not term or not meaning:
                continue
            g = existing_terms.get(normalize_for_dedupe(term))
            if g:
                self._add_source(g, ticket_key)
            else:
                g = {"term": term, "meaning": meaning, "sources": [ticket_key] if ticket_key else [], "added": _now()}
                self.data["glossary"].append(g)
                existing_terms[normalize_for_dedupe(term)] = g
                changes["glossary_added"] += 1

        # Supersessions (a ticket changed an existing rule)
        for sup in updates.get("superseded_rules", []) or []:
            old, new = (sup.get("old_rule") or "").strip(), (sup.get("new_rule") or "").strip()
            if not old or not new:
                continue
            target_area = self._area(sup.get("area") or area["name"])
            best, best_score = None, 0.0
            for rule in target_area["rules"]:
                if rule.get("status", "active") != "active":
                    continue
                score = _similarity(rule["text"], old)
                if score > best_score:
                    best, best_score = rule, score
            if best and best_score >= 0.45:
                best["status"] = "superseded"
                best["superseded_by"] = ticket_key
                best["superseded_on"] = _now()
                changes["rules_superseded"] += 1
            if self._add_rule(target_area, new, ticket_key):
                changes["rules_added"] += 1

        # New / confirmed rules
        for entry in updates.get("rules", []) or []:
            text = (entry.get("rule") or "").strip()
            if not text:
                continue
            target_area = self._area(entry.get("area") or area["name"])
            if ticket_key and ticket_key not in target_area["tickets"]:
                target_area["tickets"].append(ticket_key)
            if self._add_rule(target_area, text, ticket_key):
                changes["rules_added"] += 1
            else:
                changes["rules_confirmed"] += 1

        self.data["ticket_log"].append({
            "date": _now(), "ticket": ticket_key, "title": ticket_title, "command": command,
            "area": area["name"], **stats,
        })
        self.data["updated_at"] = _now()
        self.data["last_run"] = f"{ticket_key} ({command})"
        self.save()
        return changes

    def _add_rule(self, area: dict[str, Any], text: str, source: str) -> bool:
        norm = normalize_for_dedupe(text)
        for rule in area["rules"]:
            if rule.get("status", "active") == "active" and (
                normalize_for_dedupe(rule["text"]) == norm or _similarity(rule["text"], text) >= 0.85
            ):
                self._add_source(rule, source)
                return False
        area["rules"].append({"text": text, "sources": [source] if source else [], "added": _now(), "status": "active"})
        return True

    # ------------------------------------------------------------------ retrieval
    def relevant_excerpt(self, query: str, max_chars: int = 7000, top_areas: int = 4) -> str:
        if not self.data["areas"] and not self.data["glossary"]:
            return ""
        docs = []
        for area in self.data["areas"]:
            active = [r["text"] for r in area["rules"] if r.get("status", "active") == "active"]
            docs.append((area["slug"], area["name"] + " " + area.get("summary", "") + " " + " ".join(active)))
        ranked = [slug for slug, _ in BM25Index(docs).score(query, top_k=top_areas, min_score=0.5)]
        by_slug = {a["slug"]: a for a in self.data["areas"]}

        out = ["GLOSSARY:"] + [f"- {g['term']}: {g['meaning']}" for g in self.data["glossary"]]
        for slug in ranked:
            area = by_slug[slug]
            out.append(f"\nFEATURE AREA: {area['name']}" + (f" - {area['summary']}" if area.get("summary") else ""))
            for r in area["rules"]:
                if r.get("status", "active") == "active":
                    out.append(f"- {r['text']}  [{', '.join(r.get('sources', []))}]")
        text = "\n".join(out)
        return text[:max_chars]

    # ------------------------------------------------------------------ markdown
    def _existing_notes(self) -> str:
        if self.md_path.exists():
            m = re.search(re.escape(NOTES_START) + r"(.*?)" + re.escape(NOTES_END),
                          self.md_path.read_text(encoding="utf-8"), re.S)
            if m and m.group(1).strip():
                return m.group(1).strip()
        return DEFAULT_NOTES

    def render_markdown(self) -> str:
        d = self.data
        lines = [
            "# FHF Business Context",
            "",
            "> Auto-maintained by `qagen` from `knowledge/business_context.json` - regenerated on every run.",
            "> It is fed back into every generation so terminology and rules stay consistent.",
            "> Edit only inside the **Team Notes** markers; everything else is overwritten.",
            "",
            f"_Last updated: {d.get('updated_at') or '-'} · last run: {d.get('last_run') or '-'} · "
            f"{len(d['areas'])} feature areas · {len(d['glossary'])} glossary terms · {len(d['ticket_log'])} runs logged_",
            "",
            "## Contents",
            "",
            "- [Glossary](#glossary)",
            "- [Feature areas](#feature-areas)",
        ]
        for area in sorted(d["areas"], key=lambda a: a["name"].lower()):
            lines.append(f"  - [{area['name']}](#{slugify(area['name'], 200)})")
        lines += ["- [Generation log](#generation-log)", "- [Team notes](#team-notes)", "", "## Glossary", ""]
        if d["glossary"]:
            lines += ["| Term | Meaning | Sources |", "|---|---|---|"]
            for g in sorted(d["glossary"], key=lambda x: x["term"].lower()):
                lines.append(f"| {g['term']} | {g['meaning'].replace('|', '/')} | {', '.join(g.get('sources', []))} |")
        else:
            lines.append("_No terms yet._")

        lines += ["", "## Feature areas", ""]
        for area in sorted(d["areas"], key=lambda a: a["name"].lower()):
            active = [r for r in area["rules"] if r.get("status", "active") == "active"]
            old = [r for r in area["rules"] if r.get("status") == "superseded"]
            lines += [f"### {area['name']}", ""]
            if area.get("summary"):
                lines += [area["summary"], ""]
            lines.append("**Business rules**")
            lines.append("")
            lines += [f"- {r['text']} _({', '.join(r.get('sources', [])) or 'unknown'})_" for r in active] or ["- _none yet_"]
            lines += ["", f"**Tickets:** {', '.join(area['tickets']) or '-'}", ""]
            if old:
                lines += [f"<details><summary>Superseded rules ({len(old)})</summary>", ""]
                lines += [f"- ~~{r['text']}~~ → changed by {r.get('superseded_by', '?')} on {r.get('superseded_on', '?')}" for r in old]
                lines += ["", "</details>", ""]

        lines += ["## Generation log", "", "| Date | Ticket | Command | Area | ACs | Test cases | Conflicts | Outdated TestRail |",
                  "|---|---|---|---|---|---|---|---|"]
        for e in reversed(d["ticket_log"][-200:]):
            lines.append(
                f"| {e.get('date', '')} | {e.get('ticket', '')} | {e.get('command', '')} | {e.get('area', '')} | "
                f"{e.get('acceptance_criteria', '-')} | {e.get('test_cases', '-')} | {e.get('conflicts', '-')} | "
                f"{e.get('outdated_testrail', '-')} |"
            )
        lines += ["", "## Team notes", "", NOTES_START, self._existing_notes(), NOTES_END, ""]
        return "\n".join(lines)

    def write_markdown(self) -> None:
        self.md_path.parent.mkdir(parents=True, exist_ok=True)
        self.md_path.write_text(self.render_markdown(), encoding="utf-8")
