"""Search over the knowledge: keywords, trigrams and meaning, fused by rank, grouped by wiki page.

The index (table search_unit) holds one unit per current claim and per wiki page:

* a claim is embedded together with where it sits: "Subject › Page: statement", so "how long is it aged?" can find a
  claim on the Vin jaune page that never says "vin jaune";
* a page is embedded as "Subject › Title: summary. Lead".

refresh() brings the index up to date by hashing each unit's text and embedding only what changed. The embedding
model runs locally (INTELLIGENCE_EMBED_MODEL, default Qwen/Qwen3-Embedding-0.6B): free, private, and the same on a
Mac and a Linux server.

rank() runs five ranked lists and fuses them with reciprocal rank fusion (k=60):
claim full-text, claim trigram similarity, claim embeddings, page embeddings, and page-title similarity. A page's
score adds its own lists to the scores of its claims, so Ask can show whole pages around the best matches.
"""

from __future__ import annotations

import hashlib
import os
import re
import threading
from collections import defaultdict
from typing import Any, Protocol

import psycopg

EMBED_MODEL = os.environ.get("INTELLIGENCE_EMBED_MODEL", "Qwen/Qwen3-Embedding-0.6B")
DIM = 1024
RRF_K = 60
LIST_K = 50
PAGE_BEST_CLAIMS = 3
PAGE_WEIGHT = 3.0  # a page that matches as a whole (its title, its summary) counts more than any one claim on it
STOP = set("""a an and are as at be but by can could do does did for from has have how i if in into is it its
me my need needs no not of on or our should so than that the their them then there these this to under up us
was we what when where which who why will with would you your yes about know tell""".split())


class Embedder(Protocol):
    name: str

    def documents(self, texts: list[str]) -> list[list[float]]: ...

    def query(self, text: str) -> list[float]: ...


class LocalEmbedder:
    """Sentence-transformers model, loaded on first use and shared. Queries get the model's query prompt."""

    def __init__(self, name: str = EMBED_MODEL) -> None:
        self.name = name
        self._model: Any = None
        self._lock = threading.Lock()

    def _load(self) -> Any:
        with self._lock:
            if self._model is None:
                import torch
                from sentence_transformers import SentenceTransformer
                device = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"
                self._model = SentenceTransformer(self.name, device=device)
            return self._model

    def documents(self, texts: list[str]) -> list[list[float]]:
        m = self._load()
        with self._lock:
            return m.encode(texts, batch_size=16, normalize_embeddings=True).tolist()

    def query(self, text: str) -> list[float]:
        m = self._load()
        prompts = getattr(m, "prompts", None) or {}
        with self._lock:
            v = m.encode([text], prompt_name="query" if "query" in prompts else None, normalize_embeddings=True)
        return v[0].tolist()


_embedder: Embedder | None = None


def embedder() -> Embedder:
    global _embedder
    if _embedder is None:
        _embedder = LocalEmbedder()
    return _embedder


def _vec(v: list[float]) -> str:
    return "[" + ",".join(f"{x:.6f}" for x in v) + "]"


# --------------------------------------------------------------------------- the index

def _clean(s: str | None) -> str:
    return " ".join((s or "").split())


def wanted_units(conn: psycopg.Connection) -> dict[tuple[str, str], dict[str, Any]]:
    """What the index should hold now: (kind, ref_id) -> {workspace_id, text}."""
    pages = {str(r["id"]): r for r in conn.execute(
        """SELECT t.id, t.workspace_id, t.title, t.summary, t.parent_id,
                  (SELECT a.lede FROM topic_article a WHERE a.topic_id = t.id ORDER BY a.version DESC LIMIT 1) AS lede
           FROM topic t WHERE t.kind = 'topic' AND t.status = 'live'""")}
    def where(p: dict[str, Any]) -> str:
        """The page with the encyclopedia area it sits in, so the same words in two areas stay apart."""
        top, seen = p, set()
        while str(top["parent_id"]) in pages and top["id"] not in seen:
            seen.add(top["id"])
            top = pages[str(top["parent_id"])]
        return p["title"] if top is p else f"{top['title']} › {p['title']}"

    home: dict[str, str] = {}
    for r in conn.execute("SELECT claim_id, topic_id FROM claim_topic ORDER BY created_at, topic_id"):
        if str(r["topic_id"]) in pages:
            home.setdefault(str(r["claim_id"]), str(r["topic_id"]))
    units: dict[tuple[str, str], dict[str, Any]] = {}
    for r in conn.execute(
            """SELECT DISTINCT ON (cv.claim_id) cv.claim_id, cv.statement, cv.status, c.workspace_id
               FROM claim_version cv JOIN claim c ON c.id = cv.claim_id ORDER BY cv.claim_id, cv.version DESC"""):
        if r["status"] not in ("provisional", "reviewed"):
            continue
        cid = str(r["claim_id"])
        page = pages.get(home.get(cid, ""))
        text = f"{where(page)}: {_clean(r['statement'])}" if page else _clean(r["statement"])
        units[("claim", cid)] = {"workspace_id": r["workspace_id"], "text": text}
    for pid, p in pages.items():
        body = ". ".join(x for x in (_clean(p["summary"]), _clean(p["lede"])) if x)
        units[("page", pid)] = {"workspace_id": p["workspace_id"],
                                "text": f"{where(p)}: {body}"}
    return units


def _hash(text: str, model: str) -> str:
    return hashlib.sha256(f"{model}\n{text}".encode()).hexdigest()[:32]


def refresh(conn: psycopg.Connection, emb: Embedder | None = None, batch: int = 64) -> dict[str, int]:
    """Embed new and changed units, drop units whose claim or page is gone. Cheap when nothing changed."""
    emb = emb or embedder()
    want = wanted_units(conn)
    have = {(r["kind"], str(r["ref_id"])): r["text_hash"]
            for r in conn.execute("SELECT kind, ref_id, text_hash FROM search_unit")}
    todo = [(k, u) for k, u in want.items() if have.get(k) != _hash(u["text"], emb.name)]
    gone = [k for k in have if k not in want]
    for i in range(0, len(todo), batch):
        part = todo[i:i + batch]
        vecs = emb.documents([u["text"] for _, u in part])
        with conn.transaction():
            for ((kind, ref), u), v in zip(part, vecs, strict=True):
                conn.execute(
                    """INSERT INTO search_unit (kind, ref_id, workspace_id, text, text_hash, model, embedding)
                       VALUES (%s,%s,%s,%s,%s,%s,%s::halfvec)
                       ON CONFLICT (kind, ref_id) DO UPDATE SET workspace_id = EXCLUDED.workspace_id,
                         text = EXCLUDED.text, text_hash = EXCLUDED.text_hash, model = EXCLUDED.model,
                         embedding = EXCLUDED.embedding, updated_at = now()""",
                    (kind, ref, u["workspace_id"], u["text"], _hash(u["text"], emb.name), emb.name, _vec(v)))
    if gone:
        with conn.transaction():
            for kind, ref in gone:
                conn.execute("DELETE FROM search_unit WHERE kind = %s AND ref_id = %s", (kind, ref))
    return {"embedded": len(todo), "removed": len(gone), "units": len(want)}


# --------------------------------------------------------------------------- ranking

def terms(text: str) -> list[str]:
    words = re.findall(r"[^\W_][\w\-]{2,}", text.lower())
    return list(dict.fromkeys(w for w in words if w not in STOP))[:16]


def _tsquery(text: str) -> str:
    parts = [re.sub(r"[^\w]", "", w) for w in terms(text)]
    # Prefix matching finds plurals and inflections ("producer" → "producers"), but on short words it overreaches
    # ("jura" → "jurassic"), so they match whole.
    return " | ".join(f"{p}:*" if len(p) > 4 else p for p in parts if p)


def rank(conn: psycopg.Connection, query: str, emb: Embedder | None = None,
         subjects: list[str] | None = None) -> dict[str, Any]:
    """Fused claim and page scores for a query: {"claims": [(claim_id, score)], "pages": [(topic_id, score)]}."""
    emb = emb or embedder()
    lists: dict[str, list[str]] = {}
    ws_filter = "AND c.workspace_id = ANY(%(ws)s)" if subjects else ""
    params: dict[str, Any] = {"q": query, "k": LIST_K, "ws": subjects}
    tq = _tsquery(query)
    cur = f"""WITH cur AS (SELECT DISTINCT ON (cv.claim_id) cv.claim_id, cv.statement, cv.tsv, cv.status
                          FROM claim_version cv JOIN claim c ON c.id = cv.claim_id WHERE true {ws_filter}
                          ORDER BY cv.claim_id, cv.version DESC)"""
    if tq:
        lists["claim_text"] = [str(r["claim_id"]) for r in conn.execute(
            cur + """ SELECT claim_id FROM cur WHERE status IN ('provisional','reviewed')
                      AND tsv @@ to_tsquery('simple', %(tq)s)
                      ORDER BY ts_rank(tsv, to_tsquery('simple', %(tq)s)) DESC LIMIT %(k)s""", {**params, "tq": tq})]
    lists["claim_trigram"] = [str(r["claim_id"]) for r in conn.execute(
        cur + """ SELECT claim_id FROM cur WHERE status IN ('provisional','reviewed')
                  AND word_similarity(%(q)s, statement) > 0.3
                  ORDER BY word_similarity(%(q)s, statement) DESC LIMIT %(k)s""", params)]
    qv = _vec(emb.query(query))
    unit_ws = "AND workspace_id = ANY(%(ws)s)" if subjects else ""
    for kind in ("claim", "page"):
        lists[f"{kind}_vector"] = [str(r["ref_id"]) for r in conn.execute(
            f"""SELECT ref_id FROM search_unit WHERE kind = %(kind)s {unit_ws}
                ORDER BY embedding <=> %(v)s::halfvec LIMIT %(k)s""", {**params, "kind": kind, "v": qv})]
    lists["page_title"] = [str(r["id"]) for r in conn.execute(
        f"""SELECT id FROM topic WHERE kind = 'topic' AND status = 'live'
            {unit_ws.replace('workspace_id', 'topic.workspace_id')}
            AND word_similarity(title, %(q)s) > 0.5 ORDER BY word_similarity(title, %(q)s) DESC LIMIT 10""", params)]

    claim_score: dict[str, float] = defaultdict(float)
    page_score: dict[str, float] = defaultdict(float)
    for name, ids in lists.items():
        target, w = (page_score, PAGE_WEIGHT) if name.startswith("page") else (claim_score, 1.0)
        for i, x in enumerate(ids):
            target[x] += w / (RRF_K + i + 1)
    if claim_score:
        # A page gains the average of its best few matching claims, so a long page of loosely related claims
        # doesn't outrank the page about the question.
        on_page: dict[str, list[float]] = defaultdict(list)
        for r in conn.execute("SELECT claim_id, topic_id FROM claim_topic WHERE claim_id = ANY(%s::uuid[])",
                              (list(claim_score),)):
            on_page[str(r["topic_id"])].append(claim_score[str(r["claim_id"])])
        for pid, scores in on_page.items():
            best = sorted(scores, reverse=True)[:PAGE_BEST_CLAIMS]
            page_score[pid] += sum(best) / PAGE_BEST_CLAIMS
    return {"claims": sorted(claim_score.items(), key=lambda x: -x[1]),
            "pages": sorted(page_score.items(), key=lambda x: -x[1]), "lists": {k: len(v) for k, v in lists.items()}}
