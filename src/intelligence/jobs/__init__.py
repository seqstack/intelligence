"""Job handlers by kind. Each returns (final status, status reason) or raises Interrupted."""

from __future__ import annotations

import importlib
from collections.abc import Awaitable, Callable

from intelligence.jobs.context import Interrupted, JobContext

Handler = Callable[[JobContext], Awaitable[tuple[str, str | None]]]

# kind -> (module, function). Imported by name so the package's attributes stay modules.
_ROUTES = {
    "research": ("research", "research"),
    "maintenance": ("research", "research"),
    "verification": ("research", "verification"),
    "skill_author": ("skills", "skill_author"),
    "eval_author": ("skills", "eval_author"),
    "evaluation": ("evaluation", "evaluation"),
    "skill_apply": ("apply", "skill_apply"),
    "reflection": ("reflection", "reflection"),
    "wiki_organize": ("wiki", "wiki_organize"),
    "topic_article": ("wiki", "topic_article"),
    "topic_banner": ("wiki", "topic_banner"),
    "ask": ("ask", "ask"),
    "recheck": ("recheck", "recheck"),
    "wiki_rebuild": ("rebuild", "wiki_rebuild"),
    "article_batch": ("rebuild", "article_batch"),
    "ask_eval": ("ask_eval", "ask_eval"),
    "today_facts": ("today", "today_facts"),
    "fact_art": ("today", "fact_art"),
    "relabel": ("relabel", "relabel"),
}

HANDLERS: dict[str, Handler] = {
    kind: getattr(importlib.import_module(f"intelligence.jobs.{mod}"), fn) for kind, (mod, fn) in _ROUTES.items()
}

__all__ = ["HANDLERS", "Interrupted", "JobContext"]
