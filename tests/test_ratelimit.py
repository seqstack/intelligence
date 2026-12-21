from claude_agent_sdk.types import RateLimitInfo

from intelligence.runtime.ratelimit import Decision, RateLimitMonitor

NOW = 1_000_000.0
LATER = int(NOW) + 3600


def info(**kw):
    base = {"status": "allowed", "rate_limit_type": "five_hour", "utilization": 0.1, "resets_at": LATER}
    return RateLimitInfo(**{**base, **kw})


def test_allowed_continues_and_preflight_ok():
    m = RateLimitMonitor()
    assert m.observe(info(), now=NOW)[0] is Decision.CONTINUE
    assert m.preflight(multi_agent=True, now=NOW) == (True, "ok")


def test_warning_throttles_multi_agent_only():
    m = RateLimitMonitor()
    assert m.observe(info(status="allowed_warning", utilization=0.85), now=NOW)[0] is Decision.THROTTLE
    assert m.preflight(multi_agent=False, now=NOW)[0] is True
    assert m.preflight(multi_agent=True, now=NOW)[0] is False


def test_high_utilization_throttles_even_if_status_allowed():
    m = RateLimitMonitor(warn_utilization=0.8)
    assert m.observe(info(utilization=0.9), now=NOW)[0] is Decision.THROTTLE


def test_rejected_halts_and_blocks_until_reset():
    m = RateLimitMonitor()
    assert m.observe(info(status="rejected", utilization=1.0), now=NOW)[0] is Decision.HALT
    assert m.preflight(multi_agent=False, now=NOW)[0] is False
    assert m.preflight(multi_agent=False, now=LATER + 1)[0] is True  # window reset


def test_no_silent_overage():
    m = RateLimitMonitor()
    d, reason = m.observe(info(status="rejected", overage_status="allowed"), now=NOW)
    assert d is Decision.HALT and "overage" in reason
    assert m.observe(info(rate_limit_type="overage"), now=NOW)[0] is Decision.HALT


def test_overage_permitted_when_explicit():
    m = RateLimitMonitor(allow_overage=True)
    assert m.observe(info(rate_limit_type="overage"), now=NOW)[0] is Decision.CONTINUE


def test_state_persists(tmp_path):
    path = tmp_path / "rl.json"
    RateLimitMonitor(path).observe(info(status="rejected"), now=NOW)
    assert RateLimitMonitor(path).preflight(multi_agent=False, now=NOW)[0] is False
