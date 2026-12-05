"""Action plans: incidents from the DB + top knowledge-base sections → LLM → cited plan.

The LLM never sees coordinates and is told not to invent incidents; the incident table
with positions is appended from the database, and citations are checked afterwards.
"""

from __future__ import annotations

import json
import logging
import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

from . import config as C
from .config import Config, now_iso
from .i18n import lang, lang_name, t, type_label
from .incidents import list_incidents
from .llm import LLM
from .mapgen import write_atomic

log = logging.getLogger(__name__)

TOP_SECTIONS = 5
MAX_PLAN_INCIDENTS = 15
MAX_SECTION_CHARS = 1500

# Polish keywords per incident type (the knowledge base is in Polish).
TYPE_KEYWORDS = {
    "fire": "pożar ogień dym gaszenie gaśnicze spalanie",
    "flood": "powódź zalana zalane woda podtopienia łodzie ewakuacja",
    "collapsed_building": "zawalony zawalenie budynek gruz gruzowisko konstrukcja katastrofa budowlana",
    "traffic_incident": "wypadek drogowy pojazd pojazdy zderzenie droga ruch zakleszczone",
    "people_in_danger": "osoby uwięzione zagrożenie ewakuacja poszkodowani ratowanie",
    "unknown": "rozpoznanie weryfikacja niepotwierdzone",
}
GENERIC_KEYWORDS = "priorytety bezpieczeństwo ratowników służby"

HEADINGS = {
    "pl": ["Priorytety", "Przydział służb", "Kolejność reagowania", "Sprzęt", "Ostrzeżenia bezpieczeństwa"],
    "en": ["Priorities", "Service assignment", "Order of response", "Equipment", "Safety warnings"],
}
CITE_WORD = {"pl": "źródło", "en": "source"}
WORD_RE = re.compile(r"[a-ząćęłńóśźż]{3,}", re.I)


@dataclass
class Section:
    source: str        # e.g. "pozary.md#Pożar budynku mieszkalnego"
    heading: str
    text: str
    stems: set[str]
    heading_stems: set[str]


def stems(text: str) -> set[str]:
    """Crude Polish-friendly stemming: lowercase word prefixes of 5 letters."""
    return {w.lower()[:5] for w in WORD_RE.findall(text)}


def load_kb(kb_dir: Path) -> list[Section]:
    sections: list[Section] = []
    for f in sorted(kb_dir.rglob("*.md")):
        heading, buf = None, []

        def flush():
            if heading and "".join(buf).strip():
                body = "\n".join(line for line in buf if not line.startswith(">")).strip()
                src = f"{f.relative_to(kb_dir).as_posix()}#{heading}"
                sections.append(Section(src, heading, body, stems(heading + " " + body), stems(heading)))

        for line in f.read_text(encoding="utf-8").splitlines():
            m = re.match(r"^#{2,6}\s+(.*)", line)
            if m:
                flush()
                heading, buf = m.group(1).strip(), []
            elif heading:
                buf.append(line)
        flush()
    return sections


def search_kb(sections: list[Section], incidents: list[dict], k: int = TOP_SECTIONS) -> list[Section]:
    query: dict[str, float] = {}
    for inc in incidents:
        weight = 1 + inc["severity"]
        for s in stems(TYPE_KEYWORDS.get(inc["type"], "") + " " + (inc["description"] or "")):
            query[s] = query.get(s, 0) + weight
    for s in stems(GENERIC_KEYWORDS):
        query[s] = query.get(s, 0) + 1

    def score(sec: Section) -> float:
        return sum(w * (3 if s in sec.heading_stems else 1) for s, w in query.items() if s in sec.stems)

    ranked = sorted(sections, key=score, reverse=True)
    return [s for s in ranked[:k] if score(s) > 0]


def build_prompt(incidents: list[dict], sections: list[Section]) -> list[dict]:
    cite = CITE_WORD.get(lang(), "źródło")
    heads = HEADINGS.get(lang(), HEADINGS["pl"])
    system = (
        f"You are an emergency-response planning assistant. Write in {lang_name()}, concise markdown.\n"
        "Rules:\n"
        "- Use ONLY the incidents given. Refer to them as #ID. Never invent incidents, places, addresses or "
        "coordinates, and do not write any coordinates.\n"
        f"- Every recommendation is a bullet point ending with at least one citation [{cite}: SOURCE ID], "
        "copying a SOURCE ID exactly from the knowledge base below. Cite only the listed sources.\n"
        "- Incidents marked needs_review=true are unconfirmed: recommend verifying them first.\n"
        f"- Use exactly these sections (## headings): {', '.join(heads)}.\n"
        "- In the service assignment say which services (fire brigade, medical, police, technical rescue) go "
        "to which incident #ID. Most severe incidents and the most people at risk come first."
    )
    inc_json = json.dumps([
        {"id": i["id"], "type": i["type"], "type_label": type_label(i["type"]), "severity": i["severity"],
         "visible_people": i["visible_people"], "description": i["description"],
         "confidence": round(i["confidence"], 2), "needs_review": bool(i["needs_review"]),
         "photos": i["photo_count"], "last_seen": i["last_seen"]}
        for i in incidents
    ], ensure_ascii=False, indent=1)
    kb = "\n\n".join(f"### SOURCE: {s.source}\n{s.text[:MAX_SECTION_CHARS]}" for s in sections)
    user = f"INCIDENTS (from the database):\n{inc_json}\n\nKNOWLEDGE BASE:\n{kb}\n\nWrite the action plan."
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def check_plan(text: str, sections: list[Section], incidents: list[dict]) -> list[str]:
    """Return human-readable problems: unknown sources, uncited bullets, invented coordinates."""
    known = {s.source.lower() for s in sections}
    problems = []
    cited = re.findall(r"\[(?:źródło|zrodlo|source)\s*:\s*([^\]]+)\]", text, flags=re.I)
    unknown = sorted({c.strip() for group in cited for c in re.split(r";|,(?=\s*\S+\.md)", group)
                      if c.strip().lower() not in known})
    if unknown:
        problems.append(f"{t('plan.unknown_sources')}: " + "; ".join(unknown))
    bullets = [ln for ln in text.splitlines() if re.match(r"^\s*(?:[-*]|\d+\.)\s+\S", ln)]
    uncited = [b for b in bullets if not re.search(r"\[(?:źródło|zrodlo|source)\s*:", b, flags=re.I)]
    if uncited:
        problems.append(f"{t('plan.uncited')}: {len(uncited)}/{len(bullets)}")
    coords = {f"{v:.3f}" for i in incidents for v in (i["lat"], i["lon"])}
    for num in re.findall(r"\b\d{1,3}\.\d{3,}\b", text):
        if num[: num.index(".") + 4] not in coords:
            problems.append(t("plan.coords_warning"))
            break
    return problems


async def create_action_plan(conn: sqlite3.Connection, cfg: Config, llm: LLM, progress=None) -> str:
    incidents = list_incidents(conn, limit=MAX_PLAN_INCIDENTS)
    if not incidents:
        return t("msg.no_incidents")
    sections = search_kb(load_kb(C.path(cfg.kb_dir)), incidents)
    log.info("Plan: %d incidents, KB sections: %s", len(incidents), [s.source for s in sections])
    if progress:
        await progress(t("plan.thinking", n=len(incidents), k=len(sections)))

    res = await llm.chat(build_prompt(incidents, sections), model=cfg.text_model, purpose="plan")
    body = res.content.strip()
    problems = check_plan(body, sections, incidents)
    if not sections:
        log.warning("No matching knowledge-base sections in %s", C.path(cfg.kb_dir))
        problems.insert(0, t("plan.no_kb", kb=C.path(cfg.kb_dir)))

    out = [f"# {t('plan.title')} — {now_iso()}", "", body, "", f"## {t('plan.incidents_table')}", "",
           f"| # | {t('map.type')} | {t('map.severity')} | {t('map.people')} | {t('map.position')} | "
           f"{t('map.confidence')} |", "|---|---|---|---|---|---|"]
    for i in incidents:
        flag = " ⚠" if i["needs_review"] else ""
        out.append(f"| {i['id']} | {type_label(i['type'])}{flag} | {i['severity']}/5 | {i['visible_people']} | "
                   f"{i['lat']:.5f}, {i['lon']:.5f} | {i['confidence']:.0%} |")
    out += ["", f"## {t('plan.sources')}", ""] + [f"- {s.source}" for s in sections]
    out += ["", f"## {t('plan.check')}", ""] + ([f"- ⚠ {p}" for p in problems] or [f"- {t('plan.check_ok')}"])
    text = "\n".join(out)
    write_atomic(C.PLAN_PATH, text + f"\n\n_{t('plan.saved')} {C.PLAN_PATH}_\n")
    log.info("Plan written to %s (%d problems)", C.PLAN_PATH, len(problems))
    return text + f"\n\n_{t('plan.saved')} {C.PLAN_PATH.as_uri()}_"
