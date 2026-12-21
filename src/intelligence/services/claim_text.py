"""How a claim is worded: a fact about its subject, never a note about the research.

* process_note() spots statements about the research itself ("results could not be obtained", "the page could not be
  accessed"). They are limitations or open items, never claims, and the publish step refuses them.
* source_framed() spots statements framed around their source ("Goode reports that in Coates's study…"). The source
  belongs in the evidence; the verifier restates such a statement about its subject, and the restated wording is the
  one published.
"""

from __future__ import annotations

import re

_PROCESS = [re.compile(p, re.IGNORECASE) for p in (
    r"\b(could not|couldn[’']t|cannot|can[’']t|was unable to|were unable to|unable to|failed to)\s+(be\s+)?"
    r"(access|obtain|retriev|verif|locat|confirm|read|load|fetch|open|download|find)\w*",
    r"\b(results?|data|figures?|details?|information)\s+(were|was|could)\s+not\s+(be\s+)?"
    r"(obtained|found|retrieved|available|accessed|located|verified)",
    r"\bno\s+(results?|data|information|sources?)\s+(were|was|could be)\s+(found|obtained|returned|located)",
    r"\b(this|the|our)\s+(research|search|investigation|review)\s+(did not|could not|found no|was unable)",
    r"\b(behind a paywall|paywalled|returned (a )?(403|404|an error))\b",
    r"^\s*(I|we)\s+(could|was|were|did|found|searched|checked)\b",
)]

_FRAMED = [re.compile(p) for p in (
    r"^(According to|As reported by|As described by|As noted by|Per)\s",
    r"^[A-Z][\w.'’\- ]{1,60}?\s(reports?|reported|states?|stated|notes?|noted|claims?|claimed|says|said|writes|"
    r"wrote|found|finds|argues?|argued|describes?|described|concludes?|concluded|observes?|observed)\s+(that\s|how\s)",
    r"^In (his|her|their|its|a|the) (\d{4} )?(study|book|article|paper|review|report|survey)\b",
)]


def process_note(statement: str) -> str | None:
    """Why the statement is a note about the research rather than a fact, or None."""
    s = statement or ""
    for p in _PROCESS:
        if p.search(s):
            return "it describes the research, not the subject"
    return None


def source_framed(statement: str) -> bool:
    return any(p.search((statement or "").strip()) for p in _FRAMED)


WRITING_RULES = """- Write each claim as a fact about its subject, the way an encyclopedia states it: "Vin jaune ages at
  least six years and three months under a veil of yeast", not "The CIVJ guide says vin jaune…" or "Goode reports
  that in Coates's study…". Who said it goes in the evidence (url, locator, excerpt), not in the sentence. Name a
  study or author in the sentence only when the claim is about that study or person itself.
- Notes about the research are never claims: "results could not be obtained", "the page was paywalled", "no data
  was found". Put them in coverage_gaps instead."""
