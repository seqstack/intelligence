"""Research runtime adapter (design §9.1).

Isolates Claude Code invocation, session IDs, normalized events, rate-limit
handling, cancellation and resumption behind one interface.
"""

from .events import EventNormalizer, RuntimeEvent
from .ratelimit import Decision, RateLimitMonitor
from .claude_runtime import JobOutcome, RuntimeProfile, run_job

__all__ = [
    "Decision",
    "EventNormalizer",
    "JobOutcome",
    "RateLimitMonitor",
    "RuntimeEvent",
    "RuntimeProfile",
    "run_job",
]
