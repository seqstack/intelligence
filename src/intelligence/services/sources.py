"""Which addresses are the same work. A paper is often opened as abstract, HTML and PDF, or through a mirror:
to a reader that is one source, so it gets one key and one name."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import unquote, urlsplit

import psycopg

from intelligence.db import repo

_ARXIV_ID = r"((?:[a-z\-]+(?:\.[a-z]{2})?/)?\d{7}|\d{4}\.\d{4,5})(?:v\d+)?"
_ARXIV_PATH = re.compile(rf"^/(?:abs|pdf|html|format|e-print|ps)/{_ARXIV_ID}(?:\.pdf)?/?$", re.IGNORECASE)
_ARXIV_DOI = re.compile(rf"10\.48550/arxiv\.{_ARXIV_ID}$", re.IGNORECASE)
_DOI = re.compile(r"(10\.\d{4,9}/[^\s?#]+)", re.IGNORECASE)
_DOI_TAIL = re.compile(r"(?:\.pdf|/(?:full|pdf|abstract|html|epdf|meta))+/?$", re.IGNORECASE)
_PMC = re.compile(r"PMC(\d+)", re.IGNORECASE)


def work_key(url: str) -> str:
    """The work an address leads to: ``arxiv:1801.06857``, ``pmc:…``, ``doi:…``, or the cleaned address itself."""
    try:
        u = urlsplit((url or "").strip())
        canon = repo.canonical_url(url)
    except ValueError:
        return url or ""
    host, path = u.netloc.lower().removeprefix("www."), unquote(u.path)
    if host == "arxiv.org" or host.endswith(".arxiv.org"):
        m = _ARXIV_PATH.match(path)
        if m:
            return f"arxiv:{m.group(1).lower()}"
    if host.endswith("ncbi.nlm.nih.gov") or host == "europepmc.org":
        m = _PMC.search(path)
        if m:
            return f"pmc:{m.group(1)}"
    if host in ("doi.org", "dx.doi.org") or "/doi/" in path:
        m = _DOI.search(path)
        if m:
            doi = _DOI_TAIL.sub("", m.group(1)).rstrip("/").lower()
            a = _ARXIV_DOI.match(doi)
            return f"arxiv:{a.group(1).lower()}" if a else f"doi:{doi}"
    return canon.replace("://www.", "://", 1)


def work_label(key: str) -> str | None:
    """What to call a paper whose title is not known."""
    kind, _, rest = key.partition(":")
    return {"arxiv": f"arXiv paper {rest}", "pmc": f"PubMed Central article {rest}", "doi": f"DOI {rest}"}.get(kind)


def clean_title(title: Any) -> str | None:
    t = " ".join(str(title or "").split()).strip(" \"“”")
    return None if len(t) < 4 or t.lower().startswith(("http://", "https://", "untitled", "unknown", "n/a")) else t[:300]


def set_title(conn: psycopg.Connection, workspace_id: str, url: str, title: Any) -> None:
    """Keep a source's title the first time an agent reports it."""
    t = clean_title(title)
    if t:
        conn.execute("UPDATE source SET title = %s WHERE workspace_id = %s AND canonical_url = %s AND title IS NULL",
                     (t, workspace_id, repo.canonical_url(url)))


def titles(conn: psycopg.Connection, workspace_id: str) -> dict[str, str]:
    """Known titles by work, so a title learned from the abstract also names the PDF."""
    out: dict[str, str] = {}
    for r in conn.execute("SELECT url, title FROM source WHERE workspace_id = %s AND title IS NOT NULL "
                          "ORDER BY first_seen_at", (workspace_id,)):
        out.setdefault(work_key(r["url"]), r["title"])
    return out
