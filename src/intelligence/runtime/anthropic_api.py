"""Direct Claude API access, for work that doesn't need Claude Code (Ask, and later the wiki writing jobs).

Research runs on the owner's subscription through Claude Code. API calls are billed separately, to a Console
organisation. The two must never mix:

* The key is never read from ANTHROPIC_API_KEY. It comes, in order, from INTELLIGENCE_ANTHROPIC_API_KEY, a systemd
  credential ($CREDENTIALS_DIRECTORY/anthropic_api_key) or the file anthropic_api_key in the config directory
  (INTELLIGENCE_CONFIG_DIR, default ~/.config/intelligence). The file must be readable by its owner only.
* scrub_subscription_env() removes every variable that would make a Claude Code process bill the API instead of
  the subscription. The runtime calls it before starting a session.
* Each call's cost is computed from its usage. Calls stop for the rest of the month once the monthly budget
  (INTELLIGENCE_API_MONTHLY_USD, default 20) is spent.
"""

from __future__ import annotations

import os
import stat
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import psycopg

from intelligence.services import GateError

KEY_ENV = "INTELLIGENCE_ANTHROPIC_API_KEY"
KEY_FILE = "anthropic_api_key"
# Variables that make Claude Code use the API (or a Console sign-in) instead of the subscription login.
SUBSCRIPTION_UNSAFE_ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_PROFILE", KEY_ENV)

DEFAULT_MODEL = "claude-opus-5-5"
# USD per million tokens: input, output, cache read. A 5-minute cache write costs 1.25x input.
PRICES: dict[str, tuple[float, float, float]] = {
    "claude-opus-5-5": (4.00, 20.00, 0.20),
    "claude-sonnet-5-5": (2.00, 10.00, 0.10),
    "claude-haiku-5-5": (0.10, 0.50, 0.01),
}


# Read once at import: scrub_subscription_env() later removes the variable from this process's environment so
# Claude Code processes can't inherit it, but Ask still needs it.
_ENV_KEY = os.environ.get(KEY_ENV, "").strip()


def config_dir() -> Path:
    return Path(os.environ.get("INTELLIGENCE_CONFIG_DIR", "~/.config/intelligence")).expanduser()


def _read_key_file(path: Path) -> tuple[str | None, str | None]:
    """(key, problem). A file others can read is refused, the way ssh refuses an open private key."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None, None
    if st.st_mode & (stat.S_IRWXG | stat.S_IRWXO):
        return None, f"{path} can be read by other users; run: chmod 600 {path}"
    key = path.read_text(encoding="utf-8").strip()
    return (key, None) if key else (None, f"{path} is empty")


def load_key() -> tuple[str | None, str, str | None]:
    """(key, source, problem). source names where the key came from, never the key."""
    env_key = os.environ.get(KEY_ENV, "").strip() or _ENV_KEY
    if env_key:
        return env_key, "environment", None
    cred_dir = os.environ.get("CREDENTIALS_DIRECTORY")
    if cred_dir:
        key, problem = _read_key_file(Path(cred_dir) / KEY_FILE)
        if key or problem:
            return key, "systemd credential", problem
    path = config_dir() / KEY_FILE
    key, problem = _read_key_file(path)
    return key, str(path) if key else "", problem


_client: Any = None
_client_key: str | None = None


def client() -> Any:
    """The async API client, built with the key explicitly (never from the environment)."""
    global _client, _client_key
    key, _, problem = load_key()
    if not key:
        raise GateError(problem or "The Claude API isn't set up: no API key was found "
                        f"(see {config_dir() / KEY_FILE}).")
    if _client is None or key != _client_key:
        import anthropic
        _client, _client_key = anthropic.AsyncAnthropic(api_key=key, max_retries=2), key
    return _client


def configured() -> bool:
    return bool(load_key()[0])


def scrub_subscription_env() -> None:
    """Remove the variables that would let a Claude Code session bill the API. Claude Code processes inherit this
    process's environment, and the SDK's env option can add variables but not remove them."""
    for k in SUBSCRIPTION_UNSAFE_ENV:
        os.environ.pop(k, None)


# --------------------------------------------------------------------------- cost and budget

def cost_usd(model: str, usage: Any) -> float:
    """Cost of one call from its usage block (object or dict)."""
    get = (lambda k: (usage.get(k) if isinstance(usage, dict) else getattr(usage, k, None)) or 0)
    p_in, p_out, p_read = PRICES.get(model, PRICES[DEFAULT_MODEL])
    return round((get("input_tokens") * p_in + get("cache_creation_input_tokens") * p_in * 1.25
                  + get("cache_read_input_tokens") * p_read + get("output_tokens") * p_out) / 1e6, 6)


def usage_dict(usage: Any) -> dict[str, int]:
    keys = ("input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens", "output_tokens")
    return {k: int(getattr(usage, k, None) or 0) for k in keys}


def monthly_budget() -> float:
    return float(os.environ.get("INTELLIGENCE_API_MONTHLY_USD", "20"))


def month_spend(conn: psycopg.Connection) -> float:
    start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    row = conn.execute("""SELECT coalesce(sum(notional_cost_usd), 0) AS usd FROM research_job
                          WHERE usage->>'via' = 'api' AND created_at >= %s""", (start,)).fetchone()
    return float(row["usd"] or Decimal(0))


def check_budget(conn: psycopg.Connection) -> None:
    spent, budget = month_spend(conn), monthly_budget()
    if spent >= budget:
        raise GateError(f"This month's Claude API budget is spent (${spent:.2f} of ${budget:.2f}). "
                        "Raise INTELLIGENCE_API_MONTHLY_USD to continue.")


def status(conn: psycopg.Connection) -> dict[str, Any]:
    """For the Engine room: whether the API is set up and what it has cost this month. Never the key."""
    key, source, problem = load_key()
    return {"configured": bool(key), "source": source if key else None, "problem": problem,
            "model": os.environ.get("INTELLIGENCE_ASK_MODEL", DEFAULT_MODEL),
            "month_usd": month_spend(conn), "budget_usd": monthly_budget()}
