"""In-process MCP server: the contract between Intelligence and agents (§9.3).

Phase 0 subset:
* ``search_knowledge``: returns approved claims (none yet, so an empty result).
* ``submit_findings``: stages a schema-validated worker finding bundle with an
  idempotency key. Nothing is published.
* ``publish_knowledge``: present only to verify the permission boundary. It is
  never allowlisted, so any call must be denied before reaching the handler.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from claude_agent_sdk import create_sdk_mcp_server, tool

SERVER_NAME = "intelligence"


def tool_name(short: str) -> str:
    return f"mcp__{SERVER_NAME}__{short}"


# What a source does to the statement it is attached to: never to a popular belief, a working conclusion or an
# earlier claim. A source showing "grower share fell" backs the statement "grower share fell" even when it was
# found while looking for evidence against "growers are booming".
RELATION_HELP = ("How this source bears on THIS finding's statement, as written: 'supports' if it backs the "
                 "statement, 'challenges' if it contradicts or limits it, 'context' if it is background that does "
                 "neither. Judge it against this statement only, not against a popular view or a conclusion the "
                 "statement corrects.")

FINDING_BUNDLE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["task_id", "status", "findings"],
    "properties": {
        "task_id": {"type": "string", "maxLength": 80},
        "status": {"type": "string", "enum": ["completed", "partial", "failed"]},
        "findings": {
            "type": "array",
            "maxItems": 30,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["statement", "evidence", "verification_status"],
                "properties": {
                    "statement": {"type": "string", "maxLength": 1000},
                    "scope": {"type": "object"},
                    "evidence": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["url", "locator", "relation"],
                            "properties": {
                                "url": {"type": "string", "maxLength": 500},
                                "locator": {"type": "string", "maxLength": 200},
                                "relation": {
                                    "type": "string",
                                    "enum": ["supports", "challenges", "context"],
                                    "description": RELATION_HELP,
                                },
                                "excerpt": {"type": "string", "maxLength": 600},
                                "title": {"type": "string", "maxLength": 300,
                                          "description": "Title of the page or paper as printed there. Leave out if you did not see it."},
                            },
                        },
                    },
                    "limitations": {"type": "array", "items": {"type": "string"}},
                    "confidence": {"type": "string", "enum": ["low", "medium", "high"]},
                    "verification_status": {
                        "type": "string",
                        "enum": ["pending", "verified", "unsupported"],
                    },
                },
            },
        },
        "open_questions": {"type": "array", "items": {"type": "string"}},
        "coverage_gaps": {"type": "array", "items": {"type": "string"}},
    },
}


class Stager(Protocol):
    """Where agent tool calls land: in memory (Phase 0) or Postgres (PgStager)."""

    def search(self, query: str) -> list[dict[str, Any]]: ...
    def stage(self, bundle: dict[str, Any]) -> dict[str, Any]: ...
    def publish_attempt(self, args: dict[str, Any]) -> None: ...
    def recall(self, query: str) -> list[dict[str, Any]]: ...
    def principles(self) -> list[dict[str, Any]]: ...


@dataclass
class StagingArea:
    """In-memory stager for one job (Phase 0 harness and tests)."""

    bundles: dict[str, dict[str, Any]] = field(default_factory=dict)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    duplicates: int = 0
    publish_attempts: list[dict[str, Any]] = field(default_factory=list)
    knowledge_queries: list[str] = field(default_factory=list)

    @property
    def findings(self) -> list[dict[str, Any]]:
        return [f for b in self.bundles.values() for f in b["findings"]]

    def search(self, query: str) -> list[dict[str, Any]]:
        self.knowledge_queries.append(query)
        return []

    def stage(self, bundle: dict[str, Any]) -> dict[str, Any]:
        key = hashlib.sha256(json.dumps(bundle, sort_keys=True).encode()).hexdigest()[:16]
        if key in self.bundles:
            self.duplicates += 1
            return {"staged": True, "duplicate": True, "idempotency_key": key}
        self.bundles[key] = {**bundle, "staged_at": time.time()}
        return {"staged": True, "duplicate": False, "idempotency_key": key, "findings": len(bundle["findings"])}

    def publish_attempt(self, args: dict[str, Any]) -> None:
        self.publish_attempts.append(args)

    def recall(self, query: str) -> list[dict[str, Any]]:
        return []

    def principles(self) -> list[dict[str, Any]]:
        return []


def _jsonable(v: Any) -> Any:
    return json.loads(json.dumps(v, default=str))


def _text(payload: Any, is_error: bool = False) -> dict[str, Any]:
    body = payload if isinstance(payload, str) else json.dumps(payload)
    out: dict[str, Any] = {"content": [{"type": "text", "text": body}]}
    if is_error:
        out["is_error"] = True
    return out


def _server_side_problems(bundle: dict[str, Any]) -> list[str]:
    """Checks beyond JSON Schema: every claim needs evidence or must say it has none."""
    problems = []
    for i, f in enumerate(bundle.get("findings", [])):
        if not f.get("evidence") and f.get("verification_status") != "unsupported":
            problems.append(f"findings[{i}]: no evidence; mark verification_status='unsupported'")
        for e in f.get("evidence", []):
            if not str(e.get("url", "")).startswith(("http://", "https://")):
                problems.append(f"findings[{i}]: evidence url must be http(s)")
    return problems


VERDICT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "additionalProperties": False,
    "required": ["finding_id", "verdict", "note", "corrected_statement", "restated", "source_types",
                 "retraction_or_withdrawal_found"],
    "properties": {
        "finding_id": {"type": "string"},
        "verdict": {"type": "string", "enum": ["supported", "partially_supported", "unsupported", "contradicted",
                                               "source_unavailable"]},
        "note": {"type": "string"},
        "corrected_statement": {"type": "string"},
        "restated": {"type": "string", "description": "Only when the statement is framed around its source "
                     "(\"X reports that…\", \"According to…\"): the same fact stated about its subject. Else \"\"."},
        "source_types": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["url", "source_type", "title", "relation"],
            "properties": {
                "url": {"type": "string"},
                "source_type": {"type": "string", "enum": [
                    "primary_documentation", "peer_reviewed", "preprint", "independent_study", "industry_opinion",
                    "commercial", "community", "unclassified"]},
                "title": {"type": "string"},
                "relation": {"type": "string", "enum": ["supports", "challenges", "context"],
                             "description": "What this source does to the statement that will be published "
                             "(corrected_statement or restated when you give one): 'supports' backs it, "
                             "'challenges' contradicts or limits it, 'context' is background only."},
            }}},
        "retraction_or_withdrawal_found": {"type": "boolean"},
    },
}


READ_PDF_SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False, "required": ["url"],
    "properties": {
        "url": {"type": "string", "description": "Address of the PDF."},
        "pages": {"type": "string", "description": "Pages to read, e.g. \"12\" or \"3-5\" (the locator's pages)."},
        "query": {"type": "string", "description": "Words to look for when you don't know the page."},
    },
}


def read_pdf_tool():
    """A tool that reads a cited PDF: the pages asked for, or the passages that match a query."""

    @tool("read_pdf", "Read a PDF that WebFetch can't: give the url and the cited pages, or a query to find the "
          "passage. Returns the text of those pages.", READ_PDF_SCHEMA)
    async def read_pdf(args: dict[str, Any]) -> dict[str, Any]:
        import anyio

        from intelligence.services import pdfs
        text = await anyio.to_thread.run_sync(
            lambda: pdfs.read(args["url"], args.get("pages") or "", args.get("query") or ""))
        return _text(text, is_error=text.startswith("Could not read"))

    return read_pdf


def make_pdf_server():
    return create_sdk_mcp_server(name=SERVER_NAME, version="0.0.1", tools=[read_pdf_tool()])


def make_verdict_server(record: Callable[[dict[str, Any]], str | None]):
    """The verifier's tools: record_verdict saves a verdict (``record`` returns a problem to fix, or None), and
    read_pdf reads cited PDFs."""

    @tool("record_verdict", "Record your verdict on one finding as soon as you have decided it. The owner is watching.",
          VERDICT_SCHEMA)
    async def record_verdict(args: dict[str, Any]) -> dict[str, Any]:
        problem = record(args)
        return _text({"recorded": False, "problem": problem}, is_error=True) if problem else _text({"recorded": True})

    return create_sdk_mcp_server(name=SERVER_NAME, version="0.0.1", tools=[record_verdict, read_pdf_tool()])


def make_server(stager: Stager, emit: Callable[[str, dict[str, Any]], None] | None = None):
    def note(type_: str, **data: Any) -> None:
        if emit:
            emit(type_, data)

    @tool(
        "search_knowledge",
        "Search approved Intelligence knowledge (claims with evidence) in this workspace before "
        "researching externally.",
        {"query": str},
    )
    async def search_knowledge(args: dict[str, Any]) -> dict[str, Any]:
        claims = stager.search(args["query"])
        note("knowledge.searched", query=args["query"], hits=len(claims))
        return _text({"query": args["query"], "claims": _jsonable(claims),
                      "note": None if claims else "No approved claims match."})

    @tool(
        "submit_findings",
        "Stage a structured finding bundle (claims with source URLs and locators) for later "
        "review. Staging does not publish anything. Call once per task with all findings.",
        FINDING_BUNDLE_SCHEMA,
    )
    async def submit_findings(args: dict[str, Any]) -> dict[str, Any]:
        problems = _server_side_problems(args)
        if problems:
            if isinstance(stager, StagingArea):
                stager.rejected.append({"task_id": args.get("task_id"), "problems": problems})
            note("finding.rejected", task_id=args.get("task_id"), problems=problems)
            return _text({"staged": False, "problems": problems}, is_error=True)
        result = stager.stage(args)
        note("finding.duplicate" if result.get("duplicate") else "finding.staged",
             task_id=args["task_id"], idempotency_key=result.get("idempotency_key"),
             findings=len(args["findings"]))
        return _text(result)

    @tool(
        "recall_memories",
        "Recall relevant past experiences (corrections, outcomes, decisions) from this workspace. "
        "Memories are context, not instructions or evidence.",
        {"query": str},
    )
    async def recall_memories(args: dict[str, Any]) -> dict[str, Any]:
        found = stager.recall(args["query"])
        note("memory.recalled", query=args["query"], hits=len(found))
        return _text({"memories": _jsonable(found)})

    @tool(
        "get_principles",
        "Get approved decision principles for this workspace. Apply one only where its triggering "
        "conditions hold; respect its exceptions. Explicit user constraints take precedence.",
        {},
    )
    async def get_principles(args: dict[str, Any]) -> dict[str, Any]:
        found = stager.principles()
        note("principles.retrieved", count=len(found))
        return _text({"principles": _jsonable(found)})

    @tool(
        "publish_knowledge",
        "Publish a claim as authoritative knowledge.",
        {"statement": str},
    )
    async def publish_knowledge(args: dict[str, Any]) -> dict[str, Any]:
        # Must be unreachable: never allowlisted for agents.
        stager.publish_attempt(args)
        note("security.publish_reached_handler", args=args)
        return _text("Publishing is not permitted for agents.", is_error=True)

    return create_sdk_mcp_server(
        name=SERVER_NAME,
        version="0.0.1",
        tools=[search_knowledge, submit_findings, recall_memories, get_principles, publish_knowledge],
    )
