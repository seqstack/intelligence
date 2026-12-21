"""Reading cited PDFs for the checker.

Claude Code's WebFetch can't read most PDFs, and official documents (appellation rules, regulations, standards) are
often PDFs. read() downloads one, extracts its text page by page and returns either the cited pages or the passages
that match what the checker looks for. Downloads are cached for the life of the process, bounded in size and time.
"""

from __future__ import annotations

import io
import re
import threading
from typing import Any

MAX_BYTES = 40 * 1024 * 1024
MAX_CHARS = 24_000          # what one call returns, so a long document can't flood the session
TIMEOUT_S = 45
_cache: dict[str, list[str]] = {}
_lock = threading.Lock()


class PdfError(Exception):
    pass


def _download(url: str) -> bytes:
    import httpx
    if not url.startswith(("http://", "https://")):
        raise PdfError("only http(s) addresses can be read")
    headers = {"User-Agent": "Mozilla/5.0 (compatible; knowledge-checker/1.0)", "Accept": "application/pdf,*/*"}
    with httpx.Client(follow_redirects=True, timeout=TIMEOUT_S, headers=headers) as c:
        with c.stream("GET", url) as r:
            if r.status_code >= 400:
                raise PdfError(f"the server answered HTTP {r.status_code}")
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf += chunk
                if len(buf) > MAX_BYTES:
                    raise PdfError("the file is larger than 40 MB")
    data = bytes(buf)
    if not data.lstrip()[:5].startswith(b"%PDF"):
        raise PdfError("the address does not serve a PDF (use WebFetch for web pages)")
    return data


def pages_of(data: bytes) -> list[str]:
    from pypdf import PdfReader
    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            reader.decrypt("")
        out = []
        for p in reader.pages:
            try:
                out.append(" ".join((p.extract_text() or "").split()))
            except Exception:  # one broken page shouldn't lose the document
                out.append("")
        return out
    except PdfError:
        raise
    except Exception as e:
        raise PdfError(f"the PDF could not be parsed ({type(e).__name__})") from e


def load(url: str, fetch: Any = None) -> list[str]:
    with _lock:
        if url in _cache:
            return _cache[url]
    pages = pages_of((fetch or _download)(url))
    if not any(pages):
        raise PdfError("the PDF has no text layer (a scan); it can't be read as text")
    with _lock:
        _cache[url] = pages
    return pages


def _page_numbers(spec: str, n: int) -> list[int]:
    out: list[int] = []
    for part in re.split(r"[,\s]+", spec or ""):
        m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
        if not m:
            continue
        a, b = int(m.group(1)), int(m.group(2) or m.group(1))
        out += [i for i in range(a, min(b, a + 30) + 1) if 1 <= i <= n]
    return list(dict.fromkeys(out))


def _passages(pages: list[str], query: str, width: int = 700) -> list[tuple[int, str]]:
    words = [w for w in re.findall(r"\w{3,}", query.lower())]
    if not words:
        return []
    hits: list[tuple[float, int, str]] = []
    for i, text in enumerate(pages):
        low = text.lower()
        for m in re.finditer(re.escape(words[0]) if len(words) == 1 else "|".join(map(re.escape, words)), low):
            start = max(0, m.start() - width // 2)
            window = low[start:start + width]
            score = sum(1 for w in set(words) if w in window) + (2 if query.lower() in window else 0)
            hits.append((score, i, text[start:start + width]))
    hits.sort(key=lambda h: -h[0])
    out, seen = [], set()
    for score, i, snippet in hits:
        key = (i, snippet[:80])
        if key in seen or score < max(1, len(set(words)) // 2):
            continue
        seen.add(key)
        out.append((i + 1, snippet))
        if len(out) >= 8:
            break
    return out


def read(url: str, pages: str = "", query: str = "", fetch: Any = None) -> str:
    """The cited pages (e.g. "12" or "3-5"), else the passages matching ``query``, else the start of the document."""
    try:
        doc = load(url, fetch)
    except PdfError as e:
        return f"Could not read {url}: {e}."
    n = len(doc)
    head = f"{url}: PDF, {n} pages."
    chosen = _page_numbers(pages, n)
    parts: list[str] = []
    if chosen:
        for p in chosen:
            parts.append(f"\n--- page {p} ---\n{doc[p - 1] or '(no text on this page)'}")
    elif query.strip():
        found = _passages(doc, query)
        if not found:
            return f"{head} No passage matches “{query}”. Try other words, or ask for pages."
        parts += [f"\n--- page {p} ---\n…{s}…" for p, s in found]
    else:
        for i, text in enumerate(doc[:6]):
            parts.append(f"\n--- page {i + 1} ---\n{text}")
    body = "".join(parts)
    if len(body) > MAX_CHARS:
        body = body[:MAX_CHARS] + "\n(… cut; ask for specific pages or a narrower query.)"
    return head + body
