"""Subscription rate-limit awareness, driven by the SDK's RateLimitEvent.

The CLI emits a RateLimitEvent whenever the subscription's rate-limit state
changes. The monitor turns that into decisions for the job runner:

* CONTINUE: within limits.
* THROTTLE: approaching a limit (``allowed_warning`` or utilization above the
  warning threshold). Running jobs continue; new multi-agent jobs are refused
  at preflight so parallel workers don't burn the remaining allowance.
* HALT: limit reached, or continuing would draw on overage (paid) usage.
  The runner interrupts the job; preflight refuses new jobs until reset.

Design rule (§9.4): no silent fallback to paid usage. Overage is refused
unless ``allow_overage`` is explicitly set.

State is kept by a pluggable store: a JSON file (Phase 0 harness) or Postgres
(``intelligence.db.repo.PgRateLimitStore``).
"""

from __future__ import annotations

import json
import time
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from claude_agent_sdk.types import RateLimitInfo

ALLOWED = {"allowed", "allowed_warning"}


class Decision(str, Enum):
    CONTINUE = "continue"
    THROTTLE = "throttle"
    HALT = "halt"


@dataclass
class Snapshot:
    status: str
    rate_limit_type: str | None
    utilization: float | None
    resets_at: int | None
    overage_status: str | None
    overage_disabled_reason: str | None
    observed_at: float


class RateLimitStore(Protocol):
    def load(self) -> dict[str, Snapshot]: ...
    def save(self, snap: Snapshot, decision: Decision, reason: str) -> None: ...


class JsonFileStore:
    """Latest snapshot per limit type in a JSON file."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def load(self) -> dict[str, Snapshot]:
        if not self.path.exists():
            return {}
        raw = json.loads(self.path.read_text())
        return {k: Snapshot(**v) for k, v in raw.get("snapshots", {}).items()}

    def save(self, snap: Snapshot, decision: Decision, reason: str) -> None:
        current = self.load()
        current[snap.rate_limit_type or "unknown"] = snap
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps({"snapshots": {k: asdict(v) for k, v in current.items()}}, indent=2))


class RateLimitMonitor:
    def __init__(
        self,
        store: RateLimitStore | Path | None = None,
        *,
        warn_utilization: float = 0.8,
        allow_overage: bool = False,
    ) -> None:
        self.store = JsonFileStore(store) if isinstance(store, Path) else store
        self.warn_utilization = warn_utilization
        self.allow_overage = allow_overage
        self.history: list[dict[str, Any]] = []
        self.snapshots: dict[str, Snapshot] = self.store.load() if self.store else {}

    def refresh(self) -> None:
        """Reload shared state (other workers may have observed newer events)."""
        if self.store:
            self.snapshots = self.store.load()

    # -- observation -------------------------------------------------------
    def observe(self, info: RateLimitInfo, now: float | None = None) -> tuple[Decision, str]:
        now = time.time() if now is None else now
        snap = Snapshot(
            status=info.status,
            rate_limit_type=info.rate_limit_type,
            utilization=info.utilization,
            resets_at=info.resets_at,
            overage_status=info.overage_status,
            overage_disabled_reason=info.overage_disabled_reason,
            observed_at=now,
        )
        self.snapshots[info.rate_limit_type or "unknown"] = snap
        decision, reason = self._decide(snap)
        self.history.append({**asdict(snap), "decision": decision.value, "reason": reason})
        if self.store:
            self.store.save(snap, decision, reason)
        return decision, reason

    def _decide(self, s: Snapshot) -> tuple[Decision, str]:
        if s.rate_limit_type == "overage" and not self.allow_overage:
            return Decision.HALT, "session would draw on overage (paid) usage; overage not allowed"
        if s.status == "rejected":
            if s.overage_status in ALLOWED and not self.allow_overage:
                return Decision.HALT, (
                    f"{s.rate_limit_type} limit reached; continuing would use overage, which is not allowed"
                )
            return Decision.HALT, f"{s.rate_limit_type} limit reached; resets at {_fmt(s.resets_at)}"
        if s.status == "allowed_warning" or (
            s.utilization is not None and s.utilization >= self.warn_utilization
        ):
            return Decision.THROTTLE, (
                f"{s.rate_limit_type} approaching limit (utilization={s.utilization}); "
                "refusing new multi-agent jobs"
            )
        return Decision.CONTINUE, "within limits"

    # -- gating ------------------------------------------------------------
    def preflight(self, *, multi_agent: bool, now: float | None = None) -> tuple[bool, str]:
        now = time.time() if now is None else now
        for key, s in self.snapshots.items():
            active = s.resets_at is None or s.resets_at > now
            if not active:
                continue
            decision, reason = self._decide(s)
            if decision is Decision.HALT:
                return False, f"blocked ({key}): {reason}"
            if decision is Decision.THROTTLE and multi_agent:
                return False, f"throttled ({key}): {reason}; run single-agent or wait"
        return True, "ok"

    def summary(self) -> dict[str, Any]:
        return {
            "snapshots": {k: asdict(v) for k, v in self.snapshots.items()},
            "events_observed": len(self.history),
            "history": self.history,
        }

    def blocked_until(self, now: float | None = None) -> int | None:
        """Earliest reset time among active HALT conditions, if any."""
        now = time.time() if now is None else now
        resets = [s.resets_at for s in self.snapshots.values()
                  if s.resets_at and s.resets_at > now and self._decide(s)[0] is Decision.HALT]
        return min(resets) if resets else None


def _fmt(ts: int | None) -> str:
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts)) if ts else "unknown"
