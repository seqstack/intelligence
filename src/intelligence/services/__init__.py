"""Domain services: governed operations shared by the API, CLI and worker.

Every state-changing operation writes an audit event; publication-type
operations also write a review record and, for versioned objects, a change
decision (design §6: change memory records the actual decision at decision time).
"""

from __future__ import annotations


class GateError(ValueError):
    """A governed operation was refused (e.g. publishing without evaluation)."""

    def __init__(self, message: str, reasons: list[str] | None = None) -> None:
        super().__init__(message)
        self.reasons = reasons or [message]
