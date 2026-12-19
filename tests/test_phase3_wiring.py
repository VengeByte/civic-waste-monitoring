"""
Phase 3 Tests: Wire Dead Features & Fix Broken Flows (implemented at equal intervals).

Interval 3A: Spatial deduplication via Haversine proximity (30m threshold).
"""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from backend.authority_router import resolve_authority
from backend.evidence import EVIDENCE_STORE
from backend.gmail_draft import (
    GMAIL_SESSIONS,
    GMAIL_STATES,
    GoogleOAuthConfig,
    SESSION_COOKIE_NAME,
)
from backend.main import app
from backend.state_authority_router import StateAuthorityResolver
from backend.vlm_router import VLMResult
from tests.test_privacy import generate_synthetic_pavement_image

client = TestClient(app)
SAMPLE_JPEG = generate_synthetic_pavement_image(width=128, height=128)


@pytest.fixture(autouse=True)
def _clean_phase3_state():
    EVIDENCE_STORE.clear()
    GMAIL_SESSIONS.clear()
    GMAIL_STATES.clear()
    client.cookies.clear()
    yield
    EVIDENCE_STORE.clear()
    GMAIL_SESSIONS.clear()
    GMAIL_STATES.clear()
    client.cookies.clear()


def _submit_at(lat: float, lon: float) -> dict:
    vlm_payload = {
        "garbage_detected": True,
        "confidence": 0.95,
        "waste_types": ["plastic bags"],
        "severity": "medium",
        "official_complaint_description": "Uncollected plastic waste on roadside.",
    }
    with patch("backend.main.analyze_with_vlm", return_value=VLMResult(vlm_payload, provider="Google Gemini")), \
         patch("backend.authority_router.lookup_address", return_value="Sector 15, Chandigarh"):
        res = client.post(
            "/api/report",
            files={"file": ("waste.jpg", SAMPLE_JPEG, "image/jpeg")},
            data={"lat": str(lat), "lon": str(lon)},
        )
    assert res.status_code == 200, res.text
    return res.json()


# ============================================================================
# Interval 3A: Spatial Deduplication (30m Haversine)
# ============================================================================

def test_3a_detects_duplicate_within_30_meters_and_distinct_beyond_30_meters():
    first = _submit_at(30.75200, 76.77500)
    assert first["duplicate_detected"] is False
    assert first["duplicate_of"] is None
    assert first["duplicate_distance_meters"] is None

    # ~11 meters north (0.0001 deg lat) -> flagged as duplicate of first
    nearby = _submit_at(30.75210, 76.77500)
    assert nearby["duplicate_detected"] is True
    assert nearby["duplicate_of"] == first["report_id"]
    assert nearby["duplicate_distance_meters"] is not None
    assert nearby["duplicate_distance_meters"] <= 30.0

    # ~111 meters north (0.001 deg lat) -> distinct incident
    far = _submit_at(30.75310, 76.77500)
    assert far["duplicate_detected"] is False
    assert far["duplicate_of"] is None


# ============================================================================
# Interval 3B: Structured address_dict & CSV Gov Contact Wiring
# ============================================================================

def test_3b_resolve_authority_forwards_structured_address_dict():
    # Coordinates in Bihar (outside ward/municipal polygons) with sparse display string
    # where city/state live in Nominatim address_dict.
    mock_details = AsyncMock(
        return_value=(
            "Ward 4 Road",
            {"town": "Samastipur", "state": "Bihar", "country": "India"},
        )
    )
    with patch("backend.authority_router.lookup_address_details", new=mock_details):
        authority = asyncio.run(resolve_authority(lat=25.86, lon=85.78))

    assert mock_details.await_count == 1
    assert authority["match_type"] == "state_directorate"
    assert authority["municipality_name"] == "Urban Development & Housing Department, Bihar"
    assert authority["ward_name"] == "Samastipur, Bihar"


def test_3b_state_resolver_indexes_verified_gov_csv_contacts(tmp_path):
    csv_file = tmp_path / "scraped.csv"
    csv_file.write_text(
        "State,Email,Is_Gov_Domain,Source_URL\n"
        "Uttarakhand,random.user@gmail.com,False,https://example.test\n"
        "Uttarakhand,urban.gov@uk.gov.in,True,https://udd.uk.gov.in\n",
        encoding="utf-8",
    )
    resolver = StateAuthorityResolver(contacts_path=csv_file)
    match = resolver.resolve(
        lat=30.0668,
        lon=79.0193,
        address_dict={"state": "Uttarakhand", "town": "Almora"},
        resolved_address="Almora, Uttarakhand",
    )
    assert match is not None
    # Non-gov Gmail ignored; verified gov CSV contact fills empty CC slot
    assert match["moh_email"] == "urban.gov@uk.gov.in"


# ============================================================================
# Interval 3C: Gmail OAuth Session Reuse & Clean Error Redirects
# ============================================================================

def test_3c_google_start_reuses_active_session_without_reauth():
    record = EVIDENCE_STORE.create(
        b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9",
        draft={"to": "sanitation@city.gov", "cc": [], "subject": "Waste", "body": "Clear refuse."},
    )
    session = GMAIL_SESSIONS.create(
        {"access_token": "live-access-token", "refresh_token": "live-refresh", "expires_in": 3600},
        email="citizen.reuse@gmail.com",
    )
    oauth_cfg = GoogleOAuthConfig(
        client_id="cid",
        client_secret="csec",
        redirect_uri="http://testserver/auth/google/callback",
    )

    client.cookies.set(SESSION_COOKIE_NAME, session.session_id)
    with patch("backend.main.GoogleOAuthConfig.from_env", return_value=oauth_cfg), \
         patch(
             "backend.main.create_gmail_draft",
             new=AsyncMock(return_value={"id": "draft-reused", "message": {"id": "msg-reused"}}),
         ) as mock_create:
        response = client.get(f"/auth/google/start?report_id={record.token}", follow_redirects=False)

    assert response.status_code == 302
    assert mock_create.await_count == 1
    assert "mail.google.com" in response.headers["location"]
    assert "#inbox?compose=msg-reused" in response.headers["location"]


def test_3c_google_start_switch_account_forces_oauth_consent():
    record = EVIDENCE_STORE.create(
        b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9",
        draft={"to": "sanitation@city.gov", "cc": [], "subject": "Waste", "body": "Clear refuse."},
    )
    session = GMAIL_SESSIONS.create(
        {"access_token": "live-access-token", "refresh_token": "live-refresh", "expires_in": 3600},
        email="citizen.reuse@gmail.com",
    )
    oauth_cfg = GoogleOAuthConfig(
        client_id="cid",
        client_secret="csec",
        redirect_uri="http://testserver/auth/google/callback",
    )

    client.cookies.set(SESSION_COOKIE_NAME, session.session_id)
    with patch("backend.main.GoogleOAuthConfig.from_env", return_value=oauth_cfg):
        response = client.get(
            f"/auth/google/start?report_id={record.token}&switch_account=true",
            follow_redirects=False,
        )

    assert response.status_code == 302
    assert response.headers["location"].startswith("https://accounts.google.com/o/oauth2/v2/auth?")


def test_3c_google_callback_error_redirects_cleanly_to_ui():
    state = GMAIL_STATES.create(report_id="any", redirect_uri="http://testserver/auth/google/callback")
    response = client.get(
        f"/auth/google/callback?error=access_denied&state={state}",
        follow_redirects=False,
    )
    assert response.status_code == 302
    assert response.headers["location"] == "/?error=access_denied"
