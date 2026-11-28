"""Phase 1 comprehensive security, integrity, gating, and guardrail tests."""
from __future__ import annotations

import hashlib
import hmac
import importlib
import io
import json
import logging
import os
import pickle
import sys
import time
from pathlib import Path

import joblib
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.main import app
from src.security.auth import replay_cache
from src.security.config_guard import (
    get_admin_token,
    get_api_token,
    get_bind_host,
    get_trusted_origins,
    is_reload_enabled,
    is_telegram_enabled,
)
from src.security.middleware import (
    RequestSizeLimitMiddleware,
    RequestTimeoutMiddleware,
    SlidingWindowRateLimitMiddleware,
)
from src.security.redaction import (
    SecretRedactingFilter,
    redact_filesystem_paths,
    redact_secrets,
)
from src.security.validation import (
    safe_content_disposition,
    safe_path_within,
    validate_exchange,
    validate_identifier,
    validate_outbound_webhook_url,
    validate_ticker,
)


def _api_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {get_api_token()}"}


def _admin_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {get_api_token()}",
        "X-Dakota-Admin-Token": get_admin_token(),
    }


def _reset_rate_limiter() -> None:
    """Clear in-memory rate-limit buckets between tests so burst tests stay isolated."""
    cur = app.middleware_stack
    while cur is not None:
        if isinstance(cur, SlidingWindowRateLimitMiddleware):
            cur.reset()
        cur = getattr(cur, "app", None)


@pytest.fixture(autouse=True)
def _clean_security_state(monkeypatch: pytest.MonkeyPatch):
    replay_cache.clear()
    _reset_rate_limiter()
    yield
    replay_cache.clear()
    _reset_rate_limiter()


# ------------------------------------------------------------------------------
# 1. Runtime Security Defaults & Telegram Gating
# ------------------------------------------------------------------------------


def test_secure_defaults(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.delenv("TELEGRAM_ENABLED", raising=False)
    monkeypatch.delenv("DAKOTA_BIND_HOST", raising=False)
    monkeypatch.delenv("DAKOTA_RELOAD", raising=False)
    assert is_telegram_enabled() is False
    assert get_bind_host() == "127.0.0.1"
    assert is_reload_enabled() is False
    origins = get_trusted_origins()
    assert "*" not in origins
    assert "http://localhost:3000" in origins

    monkeypatch.setenv("TELEGRAM_ENABLED", "true")
    assert is_telegram_enabled() is True


def test_telegram_disabled_across_connectors_notifiers_and_reader(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("TELEGRAM_ENABLED", "false")
    from src.connectors.config import public_status
    from src.connectors.telegram import send_message, set_webhook, verify_webhook_secret
    from src.alerts.models import AlertRecord, AlertSeverity
    from src.alerts.telegram_notifier import TelegramAlertNotifier
    from src.campaign.notifier import CampaignTelegramNotifier
    from src.campaign.models import CampaignRecord, CampaignStatus, CampaignTier

    assert public_status()["telegram"] == "disabled"
    assert send_message(12345, "test")["status"] == "disabled"
    assert set_webhook("https://example.com/hook")["status"] == "disabled"
    assert verify_webhook_secret("anything") is False

    alert_notifier = TelegramAlertNotifier(default_chat_id="123456")
    assert alert_notifier.is_configured() is False
    assert alert_notifier.get_diagnostic_status()["status"] == "disabled"
    alert = AlertRecord(
        alert_id="a1",
        rule_id="r1",
        rule_name="test",
        rule_type="risk_threshold",
        ticker="INFY",
        severity=AlertSeverity.WARNING,
        title="t",
        message="m",
        dedup_key="infy_r1",
        created_at="2026-01-01T00:00:00Z",
    )
    assert alert_notifier.dispatch(alert)["status"] == "disabled"

    camp_notifier = CampaignTelegramNotifier(default_chat_id="123456")
    assert camp_notifier.is_configured() is False
    camp = CampaignRecord(
        campaign_id="c1",
        name="Test Campaign",
        status=CampaignStatus.ACTIVE,
        tier=CampaignTier.CANDIDATE,
        confidence_score=0.5,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
    )
    assert camp_notifier.dispatch(camp, "update")["status"] == "disabled"

    # Importing channel_reader must NOT open Telethon client or require API credentials
    monkeypatch.delenv("TELEGRAM_API_ID", raising=False)
    monkeypatch.delenv("TELEGRAM_API_HASH", raising=False)
    import scripts.telegram.channel_reader as cr
    importlib.reload(cr)
    assert cr.client is None


# ------------------------------------------------------------------------------
# 2. Authentication (401) & Role Authorization (403 vs 200)
# ------------------------------------------------------------------------------


def test_authentication_and_authorization_matrix():
    unauth = TestClient(app)

    # Intentional minimal public routes
    assert unauth.get("/").status_code == 200
    h = unauth.get("/health")
    assert h.status_code == 200
    h_json = h.json()
    assert h_json["status"] == "ok"
    assert "raw_data_root_exists" not in h_json
    assert "connectors" not in h_json
    assert "market_sync" not in h_json

    # All protected endpoints must reject unauthenticated callers with 401
    protected_gets = [
        "/api/stocks?limit=1",
        "/api/portfolio",
        "/api/connectors/status",
        "/api/intelligence/status",
        "/api/intelligence/test-provider",
        "/api/surveillance/qn/universe",
        "/api/intelligence/jev/models",
        "/api/campaigns",
        "/api/alerts",
    ]
    for path in protected_gets:
        resp = unauth.get(path)
        assert resp.status_code == 401, f"Expected 401 on GET {path}, got {resp.status_code}"

    assert unauth.post("/api/intelligence/query", json={"query": "test"}).status_code == 401
    assert unauth.post("/api/intelligence/warmup").status_code == 401
    assert unauth.post("/api/surveillance/qn/train", json={"purge_days": 15}).status_code == 401

    # Invalid token rejected
    bad_client = TestClient(app, headers={"Authorization": "Bearer wrong-token-value"})
    assert bad_client.get("/api/stocks?limit=1").status_code == 401

    # Regular API user allowed on normal endpoints, denied (403) on admin-only mutations
    user_client = TestClient(app, headers=_api_headers())
    assert user_client.get("/api/stocks?limit=1").status_code == 200
    assert user_client.get("/api/intelligence/status").status_code == 200
    assert user_client.get("/api/surveillance/qn/universe").status_code == 200

    admin_only_calls = [
        ("GET", "/api/intelligence/test-provider", None),
        ("POST", "/api/intelligence/warmup", None),
        ("POST", "/api/surveillance/qn/train", {"purge_days": 15, "random_state": 42}),
        ("POST", "/api/market/sync/trigger", None),
        ("POST", "/api/stocks/sync-batch", None),
        ("POST", "/api/campaigns/rebuild", None),
        ("DELETE", "/api/portfolio/holdings/RELIANCE", None),
        ("DELETE", "/api/alerts/rules/nonexistent_rule_1", None),
        ("DELETE", "/api/intelligence/conversations/nonexistent_conv_1", None),
        ("POST", "/api/connectors/telegram/set-webhook?webhook_url=https://example.com/hook", None),
    ]
    for method, path, body in admin_only_calls:
        resp = user_client.request(method, path, json=body)
        assert resp.status_code == 403, f"Expected 403 for user on {method} {path}, got {resp.status_code}"

    # Admin token passes admin-only endpoint authz check (404 expected for missing rule ID)
    admin_client = TestClient(app, headers=_admin_headers())
    assert admin_client.delete("/api/alerts/rules/nonexistent_rule_1").status_code == 404


# ------------------------------------------------------------------------------
# 3. CORS Policy Hardening
# ------------------------------------------------------------------------------


def test_cors_blocks_untrusted_origins_and_allows_trusted():
    client = TestClient(app)

    trusted_resp = client.options(
        "/api/stocks",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert trusted_resp.headers.get("access-control-allow-origin") == "http://localhost:3000"

    evil_resp = client.options(
        "/api/stocks",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert evil_resp.headers.get("access-control-allow-origin") is None


# ------------------------------------------------------------------------------
# 4. Fail-Closed & Replay-Protected Webhooks + SSRF Blocking
# ------------------------------------------------------------------------------


def test_whatsapp_webhook_fail_closed_and_replay_protection(monkeypatch: pytest.MonkeyPatch):
    client = TestClient(app)

    # Empty secret/token must FAIL CLOSED (no longer pass!)
    monkeypatch.delenv("WHATSAPP_VERIFY_TOKEN", raising=False)
    monkeypatch.delenv("WHATSAPP_APP_SECRET", raising=False)
    assert (
        client.get("/api/connectors/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=&hub.challenge=123").status_code
        == 403
    )
    assert client.post("/api/connectors/whatsapp/webhook", json={"entry": []}).status_code == 401

    # Valid verify token works via Meta's hub.* dotted query params
    monkeypatch.setenv("WHATSAPP_VERIFY_TOKEN", "verify_tok_phase1_test")
    ok_verify = client.get(
        "/api/connectors/whatsapp/webhook?hub.mode=subscribe&hub.verify_token=verify_tok_phase1_test&hub.challenge=chal_999"
    )
    assert ok_verify.status_code == 200
    assert ok_verify.text == "chal_999"

    # Valid HMAC-SHA256 works once; identical replay returns duplicate_ignored
    app_secret = "wa_super_secret_phase1"
    monkeypatch.setenv("WHATSAPP_APP_SECRET", app_secret)
    body = json.dumps({"entry": [{"changes": [{"value": {"messages": []}}]}]}).encode("utf-8")
    sig = "sha256=" + hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()

    first = client.post("/api/connectors/whatsapp/webhook", content=body, headers={"X-Hub-Signature-256": sig})
    assert first.status_code == 200
    assert first.json()["status"] == "received"

    replay = client.post("/api/connectors/whatsapp/webhook", content=body, headers={"X-Hub-Signature-256": sig})
    assert replay.status_code == 200
    assert replay.json()["status"] == "duplicate_ignored"


def test_telegram_webhook_disabled_fail_closed_and_replay(monkeypatch: pytest.MonkeyPatch):
    client = TestClient(app)

    # Disabled by default -> 503
    monkeypatch.setenv("TELEGRAM_ENABLED", "false")
    assert client.post("/api/connectors/telegram/webhook", json={"update_id": 1001}).status_code == 503

    # Enabled with missing secret -> 401 fail closed
    monkeypatch.setenv("TELEGRAM_ENABLED", "true")
    monkeypatch.delenv("TELEGRAM_WEBHOOK_SECRET", raising=False)
    assert client.post("/api/connectors/telegram/webhook", json={"update_id": 1002}).status_code == 401

    # Enabled with secret -> 401 on wrong secret, 200 once then duplicate_ignored
    monkeypatch.setenv("TELEGRAM_WEBHOOK_SECRET", "tg_secret_phase1")
    assert (
        client.post(
            "/api/connectors/telegram/webhook",
            json={"update_id": 1003},
            headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"},
        ).status_code
        == 401
    )

    ok_1 = client.post(
        "/api/connectors/telegram/webhook",
        json={"update_id": 1003},
        headers={"X-Telegram-Bot-Api-Secret-Token": "tg_secret_phase1"},
    )
    assert ok_1.status_code == 200
    assert ok_1.json()["status"] == "ignored"

    ok_replay = client.post(
        "/api/connectors/telegram/webhook",
        json={"update_id": 1003},
        headers={"X-Telegram-Bot-Api-Secret-Token": "tg_secret_phase1"},
    )
    assert ok_replay.status_code == 200
    assert ok_replay.json()["status"] == "duplicate_ignored"


def test_ssrf_outbound_webhook_url_validation():
    assert validate_outbound_webhook_url("https://hooks.example.com/telegram") == "https://hooks.example.com/telegram"
    for bad_url in [
        "http://hooks.example.com/tg",
        "https://127.0.0.1/admin",
        "https://localhost:8000/api",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/internal",
        "https://user:pass@hooks.example.com/tg",
        "file:///etc/passwd",
    ]:
        with pytest.raises(ValueError):
            validate_outbound_webhook_url(bad_url)


# ------------------------------------------------------------------------------
# 5. Ticker, Path Traversal, Header & Unknown Equity Validation
# ------------------------------------------------------------------------------


def test_input_and_path_traversal_validation(tmp_path: Path):
    assert validate_ticker(" hdfcbank ") == "HDFCBANK"
    assert validate_ticker("M&M") == "M&M"
    assert validate_ticker("BAJAJ-AUTO") == "BAJAJ-AUTO"
    assert validate_ticker("NIFTY_50") == "NIFTY_50"

    for bad in ["../secret", "..\\secret", "INFY;DROP", "INFY/foo", "INFY\x00", ""]:
        with pytest.raises(ValueError):
            validate_ticker(bad)

    with pytest.raises(ValueError):
        validate_exchange("NASDAQ")
    with pytest.raises(ValueError):
        validate_identifier("../evil", "campaign_id")
    with pytest.raises(ValueError):
        safe_path_within(tmp_path, "../escape.parquet")

    cd = safe_content_disposition("dakota", "camp../\r\nEvil", "pdf")
    assert "\r" not in cd and "\n" not in cd and ".." not in cd

    client = TestClient(app, headers=_api_headers())
    assert client.get("/api/stocks/..%5Cevil").status_code in (400, 404)
    assert client.get("/api/stocks/INFY;DROP/risk").status_code == 400
    assert client.get("/api/market/NASDAQ/INFY/analysis").status_code == 400
    assert client.post("/api/stock/risk", json={"ticker": "../../etc/passwd"}).status_code == 400
    assert client.get("/api/surveillance/qn/analyze/INFY;BAD").status_code == 400

    # Non-existent random ticker returns 404 without creating spurious DB record
    missing = client.get("/api/stocks/ZZZNONEXISTENT999")
    assert missing.status_code == 404


# ------------------------------------------------------------------------------
# 6. Secret Redaction, Path Scrubbing, PII Scrubbing & Provider Safety
# ------------------------------------------------------------------------------


def test_secret_log_and_error_redaction(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture):
    fake_secret = "AIzaSyFAKEPHASE1TESTSECRETKEY99999"
    monkeypatch.setenv("GEMINI_API_KEY", fake_secret)

    raw = f"Request failed against https://api.telegram.org/bot123456:ABCdefGHIjklMNOpqr with key {fake_secret} and Authorization: Bearer tok_secret_12345"
    scrubbed = redact_secrets(raw)
    assert fake_secret not in scrubbed
    assert "ABCdefGHIjklMNOpqr" not in scrubbed
    assert "tok_secret_12345" not in scrubbed

    path_text = f"Traceback at {ROOT / 'backend' / 'main.py'} line 42"
    scrubbed_path = redact_filesystem_paths(path_text)
    assert "[DAKOTA_ROOT]" in scrubbed_path
    assert str(ROOT) not in scrubbed_path

    # Logging filter redacts secrets emitted through logger
    test_logger = logging.getLogger("dakota.phase1.test")
    test_logger.addFilter(SecretRedactingFilter())
    with caplog.at_level(logging.WARNING, logger="dakota.phase1.test"):
        test_logger.warning("Leaked key %s", fake_secret)
    assert fake_secret not in caplog.text

    # /api/intelligence/test-provider must never return key_masked
    monkeypatch.setenv("MESH_API_KEY", "sk_fake_mesh_secret_phase1_999")
    monkeypatch.setenv("MESH_BASE_URL", "http://127.0.0.1:9")  # fast closed port failure
    from src.intelligence.provider import test_provider_connectivity
    status = test_provider_connectivity()
    for section in ("google_gemini", "mesh_api", "xai_grok"):
        assert "key_masked" not in status[section]
        assert fake_secret not in json.dumps(status)
        assert "sk_fake_mesh_secret_phase1_999" not in json.dumps(status)

    # /api/tip/check failure must NOT leak Python traceback
    def _boom(_tip: str):
        raise RuntimeError("boom C:\\Users\\Admin\\secret.db AIzaSyFAKEPHASE1TESTSECRETKEY99999")

    import backend.main as bm
    monkeypatch.setattr(bm, "check_tip", _boom)
    client = TestClient(app, headers=_api_headers())
    err_resp = client.post("/api/tip/check", json={"tip": "BUY INFY NOW"})
    assert err_resp.status_code == 500
    detail = err_resp.json()["detail"]
    assert "Traceback" not in detail
    assert "secret.db" not in detail
    assert fake_secret not in detail


def test_universal_investigator_scrubs_pii_in_social_signals(monkeypatch: pytest.MonkeyPatch):
    captured: dict = {}

    class _DummyTask:
        def classify(self, _adapter, ctx):
            captured["ctx"] = ctx
            return {"label": "C"}

    class _DummyAnalyzer:
        def analyze(self, _pred, _ctx):
            class _Rep:
                def model_dump(self):
                    return {"executive_summary": "ok"}
            return _Rep()

    import src.investigation.universal_investigator as ui
    import src.intelligence.jev.api as jev_api
    import src.intelligence.jev.tasks.sentiment as jev_sent
    import src.intelligence.jev.analysis_layer as jev_al
    import src.ingest.market_data as md

    monkeypatch.setattr(md, "get_daily_cache_status", lambda *_a, **_k: {"status": "unavailable", "meta": {}})
    monkeypatch.setattr(jev_api, "get_active_adapter", lambda: object())
    monkeypatch.setattr(jev_sent, "SentimentDivergenceTask", lambda: _DummyTask())
    monkeypatch.setattr(jev_al, "EvidenceGroundedAnalyzer", lambda: _DummyAnalyzer())

    raw_tip = "Buy INFY target 2000 call +91 9876543210 or email scammer@example.com or t.me/fakechannel"
    ui._attach_jev_assessment({"ticker": "INFY"}, raw_text=raw_tip, source_label="test", timestamp=None)
    signals = captured.get("ctx", {}).get("social_signals", [])
    assert signals
    assert "9876543210" not in signals[0]
    assert "scammer@example.com" not in signals[0]


# ------------------------------------------------------------------------------
# 7. Verified Model Artifact Loading & Anti-Deserialization-RCE Defense
# ------------------------------------------------------------------------------


def test_model_sha256_verification_and_safe_unpickler(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    from src.surveillance.model import (
        MODEL_ARTIFACT_PATH,
        _verify_and_safe_load_model,
        qn_inference,
    )

    assert qn_inference.is_model_available() is True
    bundle = _verify_and_safe_load_model(MODEL_ARTIFACT_PATH)
    assert "model" in bundle

    # 1. Tampered model bytes must fail SHA-256 verification
    fake_artifact = tmp_path / "qn_manipulation_v1.joblib"
    fake_artifact.write_bytes(b"tampered-bytes")
    with pytest.raises(ValueError, match="SHA-256"):
        _verify_and_safe_load_model(fake_artifact)

    # 2. Rogue pickle class (RCE attempt) must be blocked by _SafeNumpyUnpickler even if strict hash is off
    class _Exploit:
        def __reduce__(self):
            return (os.system, ("echo pwned",))

    malicious_artifact = tmp_path / "malicious_model.joblib"
    joblib.dump(_Exploit(), malicious_artifact)
    monkeypatch.setenv("DAKOTA_STRICT_MODEL_VERIFICATION", "false")
    with pytest.raises(ValueError, match="Blocked untrusted pickle global"):
        _verify_and_safe_load_model(malicious_artifact)


# ------------------------------------------------------------------------------
# 8. ASGI Middleware Guardrails (413 Payload Cap, 429 Rate Limit, 504 Timeout)
# ------------------------------------------------------------------------------


def test_middleware_size_rate_limit_and_timeout(monkeypatch: pytest.MonkeyPatch):
    # Isolated mini FastAPI app using the exact Phase 1 security middlewares
    mini = FastAPI()
    mini.add_middleware(RequestTimeoutMiddleware, timeout_seconds=0.15)
    mini.add_middleware(SlidingWindowRateLimitMiddleware)
    mini.add_middleware(RequestSizeLimitMiddleware, max_body_bytes=128)

    @mini.get("/fast")
    async def fast():
        return {"ok": True}

    @mini.post("/echo")
    async def echo(body: dict):
        return body

    @mini.get("/slow")
    async def slow():
        import asyncio
        await asyncio.sleep(0.5)
        return {"ok": True}

    monkeypatch.setenv("DAKOTA_RATE_LIMIT_ENABLED", "true")
    monkeypatch.setenv("DAKOTA_RATE_LIMIT_DEFAULT", "3")

    client = TestClient(mini)

    # 413 payload limit
    big_payload = json.dumps({"data": "A" * 512})
    too_big = client.post("/echo", content=big_payload, headers={"Content-Type": "application/json"})
    assert too_big.status_code == 413

    # 429 rate limit
    assert client.get("/fast").status_code == 200
    assert client.get("/fast").status_code == 200
    assert client.get("/fast").status_code == 200
    limited = client.get("/fast")
    assert limited.status_code == 429
    assert "retry-after" in limited.headers

    # 504 timeout (use fresh timeout-only app so rate bucket doesn't interfere)
    timeout_app = FastAPI()
    timeout_app.add_middleware(RequestTimeoutMiddleware, timeout_seconds=0.1)

    @timeout_app.get("/slow")
    async def _slow():
        import asyncio
        await asyncio.sleep(0.4)
        return {"ok": True}

    assert TestClient(timeout_app).get("/slow").status_code == 504
