"""Research modes: what each may do, and that auto is the uncapped default."""

import time

import anyio
import pytest
from claude_agent_sdk.types import RateLimitInfo
from fastapi.testclient import TestClient

from intelligence.db import repo
from intelligence.jobs import research as research_job
from intelligence.profiles import build_profile, build_prompt
from intelligence.runtime import RateLimitMonitor
from intelligence.seed import run_seed

from .conftest import TEST_DSN

WS = {"name": "Wine", "description": "d", "config": {}}


def job(mode):
    return {"id": "0123456789", "prompt": "Why?", "mode": mode}


def test_auto_has_no_cap_and_lets_the_lead_decide():
    p = build_profile(job("auto"), {})
    assert p.multi_agent and "Agent" in p.tools and set(p.agents) == {"researcher", "challenger", "verifier"}
    assert p.max_turns is None and p.max_budget_usd is None
    assert int(p.env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"]) > 1000
    assert int(p.env["CLAUDE_CODE_MAX_WEB_SEARCHES_PER_SESSION"]) > 1000
    text = build_prompt(job("auto"), WS)
    assert "Plan:" in text and "no limit on how many" in text and "job-01234567-consolidated" in text


def test_auto_alone_and_the_fixed_modes():
    p = build_profile(job("auto"), {}, alone=True)
    assert not p.multi_agent and p.agents is None and "Agent" not in p.allowed_tools
    assert "Work alone" in build_prompt(job("auto"), WS, alone=True)
    assert build_profile(job("quick"), {}).agents is None and build_profile(job("quick"), {}).env == {}
    r = build_profile(job("research"), {})
    assert r.max_budget_usd == 5.0 and r.env["CLAUDE_CODE_MAX_CONCURRENT_SUBAGENTS"] == "3"


def test_auto_is_the_default_everywhere(conn, monkeypatch):
    monkeypatch.setenv("INTELLIGENCE_DSN", TEST_DSN)
    from intelligence.api import app

    with TestClient(app) as client:
        client.post("/api/seed")
        url = "/api/workspaces/wine-sensory-analysis/jobs"
        jid = client.post(url, json={"prompt": "Why does wine fade?"}).json()["id"]
        assert client.get(f"/api/jobs/{jid}").json()["mode"] == "auto"
        assert client.post(url, json={"prompt": "Why?", "mode": "turbo"}).status_code == 422
        new = client.post(f"/api/jobs/{jid}/follow-up", json={"prompt": "And then?"}).json()["id"]
        assert client.get(f"/api/jobs/{new}").json()["mode"] == "auto"


@pytest.mark.parametrize("status,helpers", [("allowed", True), ("allowed_warning", False)])
def test_auto_works_alone_near_the_limit(conn, status, helpers):
    run_seed(conn)
    jid = repo.enqueue_job(conn, "wine-sensory-analysis", "Why does wine fade?")
    monitor = RateLimitMonitor()
    monitor.observe(RateLimitInfo(status=status, rate_limit_type="seven_day", resets_at=int(time.time()) + 3600))
    seen = {}

    class Stop(Exception):
        pass

    class Ctx:
        id, ws = jid, "wine-sensory-analysis"
        workspace = repo.get_workspace(conn, ws)

        async def session(self, prompt, profile, notes=None):
            seen.update(prompt=prompt, profile=profile)
            raise Stop

    ctx = Ctx()
    ctx.conn, ctx.job, ctx.monitor = conn, repo.get_job(conn, jid), monitor
    with pytest.raises(Stop):
        anyio.run(research_job.research, ctx)
    assert seen["profile"].multi_agent is helpers and ("Plan:" in seen["prompt"]) is helpers
    assert bool(repo.get_job(conn, jid)["status_reason"]) is not helpers
