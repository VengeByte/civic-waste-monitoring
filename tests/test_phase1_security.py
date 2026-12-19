"""
Phase 1 Security & Guardrail Tests (implemented at equal intervals per milestone).

Interval 1A: Upload size limits, magic-byte validation, coordinate bounds.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from backend.evidence import EVIDENCE_STORE
from backend.main import OWNER_COOKIE_NAME, app, get_cors_allowed_origins
from backend.rate_limiter import RATE_LIMITER, SlidingWindowRateLimiter
from backend.vlm_router import VLMResult
from tests.test_privacy import generate_synthetic_pavement_image

client = TestClient(app)
VALID_JPEG = generate_synthetic_pavement_image(width=128, height=128)


@pytest.fixture(autouse=True)
def _reset_phase1_state():
    EVIDENCE_STORE.clear()
    client.cookies.clear()
    yield
    EVIDENCE_STORE.clear()
    client.cookies.clear()


# ============================================================================
# Interval 1A: Upload Size, Magic-Byte & Coordinate Validation
# ============================================================================

def test_1a_rejects_oversized_upload_with_413(monkeypatch):
    monkeypatch.setenv("MAX_UPLOAD_BYTES", "1024")
    oversized = b"\xff\xd8\xff\xe0" + (b"0" * 2048)

    with patch("backend.main.analyze_with_vlm") as mock_vlm:
        response = client.post(
            "/api/report",
            files={"file": ("huge.jpg", oversized, "image/jpeg")},
            data={"lat": "30.7500", "lon": "76.7700"},
        )

    assert response.status_code == 413
    assert "exceeds maximum allowed size" in response.json()["detail"]
    mock_vlm.assert_not_called()


def test_1a_rejects_spoofed_non_image_file_with_400():
    spoofed_txt = b"<html><script>alert(1)</script></html>"

    with patch("backend.main.analyze_with_vlm") as mock_vlm:
        response = client.post(
            "/api/report",
            files={"file": ("exploit.jpg", spoofed_txt, "image/jpeg")},
            data={"lat": "30.7500", "lon": "76.7700"},
        )

    assert response.status_code == 400
    assert "unsupported or invalid image format" in response.json()["detail"].lower()
    mock_vlm.assert_not_called()


@pytest.mark.parametrize(
    "lat,lon",
    [
        ("91.0", "76.77"),
        ("-90.5", "76.77"),
        ("30.75", "181.0"),
        ("30.75", "-180.1"),
        ("nan", "76.77"),
        ("inf", "76.77"),
    ],
)
def test_1a_rejects_out_of_range_or_nonfinite_coordinates(lat, lon):
    with patch("backend.main.analyze_with_vlm") as mock_vlm:
        response = client.post(
            "/api/report",
            files={"file": ("photo.jpg", VALID_JPEG, "image/jpeg")},
            data={"lat": lat, "lon": lon},
        )

    assert response.status_code == 422
    mock_vlm.assert_not_called()


def test_1a_accepts_valid_image_within_size_and_coordinate_bounds():
    mock_vlm_data = {
        "garbage_detected": False,
        "confidence": 0.95,
        "waste_types": [],
        "severity": "low",
        "official_complaint_description": "Clean street.",
    }
    with patch("backend.main.analyze_with_vlm", return_value=VLMResult(mock_vlm_data, provider="Google Gemini")):
        response = client.post(
            "/api/report",
            files={"file": ("clean.jpg", VALID_JPEG, "image/jpeg")},
            data={"lat": "30.7500", "lon": "76.7700"},
        )

    assert response.status_code == 200
    assert response.json()["garbage_detected"] is False


# ============================================================================
# Interval 1B: Strict CORS Policy
# ============================================================================

def test_1b_cors_allows_exact_dev_origin_not_wildcard():
    response = client.options(
        "/api/report",
        headers={
            "Origin": "http://localhost:8000",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert response.status_code == 200
    assert response.headers.get("access-control-allow-origin") == "http://localhost:8000"
    assert response.headers.get("access-control-allow-credentials") == "true"


def test_1b_cors_rejects_untrusted_origin():
    response = client.options(
        "/api/report",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert "access-control-allow-origin" not in response.headers


def test_1b_cors_origin_parser_strips_wildcard_and_adds_public_base(monkeypatch):
    monkeypatch.setenv("CORS_ALLOW_ORIGINS", "*, https://app.example.org/ ")
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://civic.onrender.com/")
    origins = get_cors_allowed_origins()
    assert "*" not in origins
    assert origins == ["https://app.example.org", "https://civic.onrender.com"]


# ============================================================================
# Interval 1C: Per-IP Sliding-Window Rate Limiting
# ============================================================================

def test_1c_rate_limiter_sliding_window_unit():
    now = [100.0]
    limiter = SlidingWindowRateLimiter(clock=lambda: now[0])

    assert limiter.check_and_record("report:1.2.3.4", limit=2, window_seconds=10) == (True, 0)
    now[0] = 104.0
    assert limiter.check_and_record("report:1.2.3.4", limit=2, window_seconds=10) == (True, 0)

    allowed, retry_after = limiter.check_and_record("report:1.2.3.4", limit=2, window_seconds=10)
    assert allowed is False
    assert retry_after == 6

    # Different IP remains unaffected
    assert limiter.check_and_record("report:5.6.7.8", limit=2, window_seconds=10) == (True, 0)

    # First request expires at t=110.01
    now[0] = 110.01
    assert limiter.check_and_record("report:1.2.3.4", limit=2, window_seconds=10) == (True, 0)


def test_1c_report_endpoint_enforces_rate_limit(monkeypatch):
    RATE_LIMITER.clear()
    monkeypatch.setenv("RATE_LIMIT_REPORT_MAX", "2")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")

    mock_vlm_data = {
        "garbage_detected": False,
        "confidence": 0.95,
        "waste_types": [],
        "severity": "low",
        "official_complaint_description": "Clean street.",
    }
    with patch("backend.main.analyze_with_vlm", return_value=VLMResult(mock_vlm_data, provider="Google Gemini")):
        for _ in range(2):
            res = client.post(
                "/api/report",
                files={"file": ("clean.jpg", VALID_JPEG, "image/jpeg")},
                data={"lat": "30.7500", "lon": "76.7700"},
            )
            assert res.status_code == 200

        blocked = client.post(
            "/api/report",
            files={"file": ("clean.jpg", VALID_JPEG, "image/jpeg")},
            data={"lat": "30.7500", "lon": "76.7700"},
        )

    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers
    assert "rate limit exceeded" in blocked.json()["detail"].lower()


def test_1c_email_endpoint_enforces_ip_rate_limit(monkeypatch):
    RATE_LIMITER.clear()
    monkeypatch.setenv("RATE_LIMIT_EMAIL_MAX", "2")
    monkeypatch.setenv("RATE_LIMIT_WINDOW_SECONDS", "60")

    for _ in range(2):
        res = client.post("/api/reports/nonexistent-token/email", json={})
        assert res.status_code == 404

    blocked = client.post("/api/reports/nonexistent-token/email", json={})
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


# ============================================================================
# Interval 1D: Report Ownership Binding on Mutable Endpoints
# ============================================================================

def _submit_positive_report_as(test_client: TestClient) -> str:
    positive_vlm = {
        "garbage_detected": True,
        "confidence": 0.95,
        "waste_types": ["plastic bags"],
        "severity": "medium",
        "official_complaint_description": "Accumulated plastic refuse on walkway.",
    }
    with patch("backend.main.analyze_with_vlm", return_value=VLMResult(positive_vlm, provider="Google Gemini")), \
         patch("backend.authority_router.lookup_address", return_value="Sector 15, Chandigarh"):
        res = test_client.post(
            "/api/report",
            files={"file": ("waste.jpg", VALID_JPEG, "image/jpeg")},
            data={"lat": "30.7500", "lon": "76.7700"},
        )
    assert res.status_code == 200, res.text
    return res.json()["report_id"]


def test_1d_report_sets_owner_cookie_and_allows_owner_mutations(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    owner_client = TestClient(app)
    report_id = _submit_positive_report_as(owner_client)

    assert OWNER_COOKIE_NAME in owner_client.cookies
    record = EVIDENCE_STORE.get(report_id)
    assert record is not None
    assert record.owner_token == owner_client.cookies[OWNER_COOKIE_NAME]

    patch_res = owner_client.patch(
        f"/api/reports/{report_id}/draft",
        json={"body": "Owner-edited complaint body."},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["draft"]["body"] == "Owner-edited complaint body."

    delivery = {
        "recipients": ["sanitation.ward12@chd.nic.in"],
        "attachment_bytes": 123,
        "message_bytes": 456,
        "used_starttls": True,
        "used_ssl": False,
    }
    with patch("backend.main.send_complaint_email", return_value=delivery):
        email_res = owner_client.post(f"/api/reports/{report_id}/email", json={})
    assert email_res.status_code == 200


def test_1d_rejects_missing_or_forged_owner_cookie_on_draft_and_email(monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "smtp.test")
    owner_client = TestClient(app)
    report_id = _submit_positive_report_as(owner_client)
    original_body = EVIDENCE_STORE.get(report_id).draft["body"]

    attacker_client = TestClient(app)
    # Missing cookie -> 403
    assert attacker_client.patch(
        f"/api/reports/{report_id}/draft",
        json={"body": "Tampered body"},
    ).status_code == 403
    assert attacker_client.post(
        f"/api/reports/{report_id}/email",
        json={},
    ).status_code == 403

    # Forged cookie -> 403
    attacker_client.cookies.set(OWNER_COOKIE_NAME, "forged-owner-token-12345")
    assert attacker_client.patch(
        f"/api/reports/{report_id}/draft",
        json={"body": "Tampered body"},
    ).status_code == 403
    assert attacker_client.post(
        f"/api/reports/{report_id}/email",
        json={},
    ).status_code == 403

    # Draft body remains untouched
    assert EVIDENCE_STORE.get(report_id).draft["body"] == original_body

    # Evidence photo remains readable as a shareable bearer link without owner cookie
    evidence_res = attacker_client.get(f"/api/evidence/{report_id}")
    assert evidence_res.status_code == 200
    assert evidence_res.headers["content-type"] == "image/jpeg"
