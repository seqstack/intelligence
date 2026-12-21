"""Postgres-backed stager for the agent MCP tools (one per job)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

import psycopg

from intelligence.db import repo


class PgStager:
    def __init__(self, conn: psycopg.Connection, job_id: UUID, workspace_id: str) -> None:
        self.conn = conn
        self.job_id = job_id
        self.workspace_id = workspace_id
        self.staged_findings = 0

    def search(self, query: str) -> list[dict[str, Any]]:
        return repo.search_claims(self.conn, self.workspace_id, query)

    def stage(self, bundle: dict[str, Any]) -> dict[str, Any]:
        result = repo.stage_bundle(self.conn, self.job_id, self.workspace_id, bundle)
        if not result["duplicate"]:
            self.staged_findings += result["findings"]
        return result

    def recall(self, query: str) -> list[dict[str, Any]]:
        from intelligence.services import memory

        return memory.recall(self.conn, self.workspace_id, query)

    def principles(self) -> list[dict[str, Any]]:
        from intelligence.services import principles

        return principles.approved_for(self.conn, self.workspace_id)

    def publish_attempt(self, args: dict[str, Any]) -> None:
        repo.audit(self.conn, f"agent:{self.job_id}", "security.publish_attempt", "research_job",
                   self.job_id, args=args)
