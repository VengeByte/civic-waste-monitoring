"""
Phase 5 Authority Data Quality & Routing Transparency Tests (equal intervals).

Interval 5A: GIS metadata hygiene, email validity, and neutral central fallback.
"""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from backend.authority_router import CENTRAL_GRIEVANCE_EMAIL_DEFAULT, resolve_authority
from backend.main import app, compile_complaint_letter
from backend.state_authority_router import get_state_authority_resolver

DATA_DIR = Path(__file__).resolve().parent.parent / "backend" / "data" / "municipal"
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ============================================================================
# Interval 5A: GIS & Contact Audit + Neutral Central Fallback
# ============================================================================

def test_5a_manifest_contains_no_local_machine_paths():
    manifest = json.loads((DATA_DIR / "manifest.json").read_text(encoding="utf-8"))
    input_file = manifest.get("input_file", "")
    assert ":\\" not in input_file
    assert not input_file.startswith(("/Users/", "/home/", "C:"))
    assert input_file == "scripts/gis/input/countrywide_municipal_corporation_directory.txt"
    assert manifest["summary"]["total_corporations"] == 30
    assert manifest["summary"]["flagged_for_manual_review"] == 17


def test_5a_all_municipal_corporations_have_valid_emails_and_status():
    corps = json.loads((DATA_DIR / "municipal_corporations.json").read_text(encoding="utf-8"))
    assert len(corps) == 30
    valid_statuses = {"verified_community", "verified_osm", "needs_review"}
    for corp in corps:
        emails = corp.get("emails", [])
        assert emails, f"Missing emails for {corp['id']}"
        for addr in emails:
            assert EMAIL_RE.match(addr), f"Invalid email '{addr}' in {corp['id']}"
        assert corp.get("boundary_status") in valid_statuses, corp["id"]


def test_5a_central_fallback_is_neutral_and_respects_env_override(monkeypatch):
    monkeypatch.delenv("CENTRAL_GRIEVANCE_EMAIL", raising=False)
    assert CENTRAL_GRIEVANCE_EMAIL_DEFAULT == ""
    assert "chd.nic.in" not in CENTRAL_GRIEVANCE_EMAIL_DEFAULT

    with patch("backend.authority_router.lookup_address", return_value="Unmapped Ocean"):
        neutral = asyncio.run(resolve_authority(0.0, 0.0))
    assert neutral["match_type"] == "central_fallback"
    assert neutral["sanitary_inspector_email"] == ""
    assert neutral["website"] == "https://pgportal.gov.in"

    monkeypatch.setenv("CENTRAL_GRIEVANCE_EMAIL", "nodal@custom.gov.in")
    with patch("backend.authority_router.lookup_address", return_value="Unmapped Ocean"):
        overridden = asyncio.run(resolve_authority(0.0, 0.0))
    assert overridden["sanitary_inspector_email"] == "nodal@custom.gov.in"


def test_5a_compile_complaint_letter_does_not_fabricate_email():
    authority = {
        "municipality_name": "Municipal Grievance Cell (Central)",
        "ward_number": "Unmapped",
        "ward_name": "Central Grievance Zone",
        "sanitary_inspector_email": "",
        "moh_email": "",
        "commissioner_email": "",
        "website": "https://pgportal.gov.in",
        "match_type": "central_fallback",
        "formatted_address": "Unmapped Location",
    }
    vlm = {
        "waste_types": ["plastic"],
        "severity": "medium",
        "official_complaint_description": "Refuse accumulation observed.",
    }
    _, body, to_email, cc = compile_complaint_letter(authority, vlm, 0.0, 0.0)
    assert to_email == ""
    assert "sanitation-grievance@municipal.gov.in" not in body
    assert cc == []
    assert "https://pgportal.gov.in" in body


# ============================================================================
# Interval 5B: Routing Tier, Manual-Review Flag & UI Transparency
# ============================================================================

def test_5b_routing_tier_and_review_flags_across_all_tiers():
    # Tier 1: Ward polygon (Chandigarh Ward 12)
    with patch("backend.authority_router.lookup_address", return_value="Sector 15, Chandigarh"):
        t1 = asyncio.run(resolve_authority(30.7520, 76.7750))
    assert t1["routing_tier"] == 1
    assert t1["needs_manual_review"] is False
    assert t1["confidence"] == "high"

    # Tier 2: Verified community polygon (Mumbai BMC) vs flagged polygon (Delhi MCD)
    with patch("backend.authority_router.lookup_address", return_value="Mumbai"):
        t2_verified = asyncio.run(resolve_authority(19.0760, 72.8777))
    assert t2_verified["routing_tier"] == 2
    assert t2_verified["boundary_status"] == "verified_community"
    assert t2_verified["needs_manual_review"] is False

    with patch("backend.authority_router.lookup_address", return_value="Delhi"):
        t2_flagged = asyncio.run(resolve_authority(28.6468, 77.1122))
    assert t2_flagged["routing_tier"] == 2
    assert t2_flagged["boundary_status"] == "needs_review"
    assert t2_flagged["needs_manual_review"] is True

    # Tier 3: Text-matched state directorate vs GPS bounds estimate
    resolver = get_state_authority_resolver()
    t3_text = resolver.resolve(25.86, 85.78, address_dict={"state": "Bihar"}, resolved_address="Bihar")
    assert t3_text is not None
    assert t3_text["routing_tier"] == 3
    assert t3_text["needs_manual_review"] is False

    t3_bounds = resolver.resolve(15.3, 73.9, address_dict={}, resolved_address="")
    assert t3_bounds is not None
    assert t3_bounds["routing_tier"] == 3
    assert t3_bounds["needs_manual_review"] is True

    # Tier 4: Central fallback
    with patch("backend.authority_router.lookup_address", return_value="Unmapped"):
        t4 = asyncio.run(resolve_authority(0.0, 0.0))
    assert t4["routing_tier"] == 4
    assert t4["needs_manual_review"] is True
    assert t4["confidence"] == "low"


def test_5b_frontend_exposes_routing_tier_and_review_warning():
    client = TestClient(app)
    res = client.get("/")
    assert res.status_code == 200
    assert "routing-tier-badge" in res.text
    assert "routing-review-warning" in res.text
