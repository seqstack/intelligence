import os

import pytest

from intelligence import db

TEST_DSN = os.environ.get("INTELLIGENCE_TEST_DSN", "postgresql:///intelligence_test")


@pytest.fixture(autouse=True)
def no_real_api_key(tmp_path, monkeypatch):
    """Tests never see the owner's Claude API key: Ask takes its search path unless a test sets a key itself."""
    from intelligence.runtime import anthropic_api
    monkeypatch.setenv("INTELLIGENCE_CONFIG_DIR", str(tmp_path / "config"))
    for k in ("INTELLIGENCE_ANTHROPIC_API_KEY", "CREDENTIALS_DIRECTORY"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setattr(anthropic_api, "_ENV_KEY", "")


@pytest.fixture(autouse=True)
def no_image_model(monkeypatch):
    """Tests never load the real image model; raster tests fake it."""
    monkeypatch.setenv("INTELLIGENCE_FLUX", "off")


class FakeEmbedder:
    """Bag of hashed words: deterministic, instant, and close enough to meaning for shared words to match."""
    name = "fake-embedder"

    def _vec(self, text):
        import hashlib
        import math
        import re
        v = [0.0] * 1024
        for w in re.findall(r"[a-z0-9]{3,}", text.lower()):
            v[int(hashlib.md5(w.encode()).hexdigest(), 16) % 1024] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v] if any(v) else [1.0 / 32] * 1024

    def documents(self, texts):
        return [self._vec(t) for t in texts]

    def query(self, text):
        return self._vec(text)


@pytest.fixture(autouse=True)
def fake_embedder(monkeypatch):
    """Tests never load the real embedding model."""
    from intelligence.services import search
    fake = FakeEmbedder()
    monkeypatch.setattr(search, "_embedder", fake)
    return fake


@pytest.fixture
def conn():
    c = db.connect(TEST_DSN)
    assert c.info.dbname.endswith("_test"), "refusing to reset a non-test database"
    c.execute("DROP SCHEMA public CASCADE; CREATE SCHEMA public;")
    db.migrate(c)
    yield c
    c.close()
