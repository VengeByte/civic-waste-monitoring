"""
Phase 6 Frontend Modularization, Repo Hygiene & Packaging Tests (equal intervals).

Interval 6A: Extracted frontend/app.js & frontend/styles.css, size check, AbortController timeout.
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from backend.main import APP_VERSION, app

PROJECT_ROOT = Path(__file__).resolve().parent.parent
client = TestClient(app)


# ============================================================================
# Interval 6A: Frontend Extraction & Request Timeout Handling
# ============================================================================

def test_6a_frontend_serves_external_app_js_and_styles_css():
    index_res = client.get("/")
    assert index_res.status_code == 200
    assert '<script src="/app.js"' in index_res.text
    assert '<link rel="stylesheet" href="/styles.css">' in index_res.text

    js_res = client.get("/app.js")
    assert js_res.status_code == 200
    assert "MAX_CLIENT_UPLOAD_BYTES" in js_res.text
    assert "AbortController" in js_res.text
    assert "REPORT_REQUEST_TIMEOUT_MS" in js_res.text
    assert "setTimeout(() => {\n          if (submitBtn.disabled)" not in js_res.text

    css_res = client.get("/styles.css")
    assert css_res.status_code == 200
    assert ".fade-enter" in css_res.text


# ============================================================================
# Interval 6B: Versioning, License & Repository Hygiene
# ============================================================================

def test_6b_app_version_matches_health_endpoint():
    health = client.get("/api/health").json()
    assert app.version == APP_VERSION
    assert health["version"] == APP_VERSION


def test_6b_mit_license_and_doc_cleanup_and_readme_sync():
    license_path = PROJECT_ROOT / "LICENSE"
    assert license_path.is_file()
    license_text = license_path.read_text(encoding="utf-8")
    assert "MIT License" in license_text
    assert "DataMeet" in license_text

    assert not (PROJECT_ROOT / "PROJECT_DOCUMENTATION_AND_WORKFLOW.txt").exists()

    readme = (PROJECT_ROOT / "README.md").read_text(encoding="utf-8")
    assert "frontend/app.js" in readme
    assert "frontend/styles.css" in readme
    assert "PRIVACY_FAIL_CLOSED" in readme
    assert "STATE_DB_PATH" in readme
    assert "MIT License" in readme
    assert "Groq" in readme
