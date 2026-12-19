# Civic Waste Monitoring — Remediation & Quality Test Plan

This test plan defines the verification strategy across all 6 remediation phases for `civic-waste-monitoring`. Tests are implemented and executed at **equal intervals within each phase** (after every sub-milestone) rather than deferred to the end.

All tests run offline against FastAPI `TestClient` with mocked external HTTP services (VLMs, Nominatim, Google OAuth, SMTP).

---

## Phase 1: Security Guardrails & Input/Auth Hardening
Target modules: `backend/main.py`, `backend/evidence.py`, `backend/rate_limiter.py` (new), `tests/test_phase1_security.py` (new).

| Interval | Milestone | Test Cases | Expected Outcome |
|---|---|---|---|
| **1A** | Upload Size, Magic-Byte & Coordinate Validation | 1. Empty upload (`0` bytes) -> HTTP `400`<br>2. Oversized upload (`> MAX_UPLOAD_BYTES`) -> HTTP `413`<br>3. Non-image/corrupt payload (e.g., `.txt` spoofed as `image/jpeg`) -> HTTP `400`<br>4. Out-of-bounds `lat` (`95.0`, `-91.0`, `NaN`) or `lon` (`181.0`, `-181.0`) -> HTTP `400`/`422`<br>5. Valid JPEG within size & coordinate bounds -> HTTP `200` | Rejects malformed, spoofed, oversized, and out-of-range inputs before VLM calls. |
| **1B** | Strict CORS Policy | 1. Preflight `OPTIONS /api/report` from allowed origin (`http://localhost:3000`, `http://localhost:8000`, or `CORS_ALLOW_ORIGINS`) -> `Access-Control-Allow-Origin` reflects exact origin (never `*` with credentials)<br>2. Preflight from disallowed origin (`https://evil.example`) -> no `Access-Control-Allow-Origin` header<br>3. `PUBLIC_BASE_URL` automatically permitted when configured | Eliminates wildcard `*` + `allow_credentials=True` misconfiguration. |
| **1C** | Per-IP Sliding-Window Rate Limiting | 1. Unit tests on `RateLimiter` (allow up to limit, block over limit, reset after window expires via fake clock)<br>2. Endpoint tests: burst `POST /api/report` beyond `RATE_LIMIT_REPORT_MAX` -> HTTP `429` with `Retry-After` header<br>3. Burst `POST /api/reports/{id}/email` beyond `RATE_LIMIT_EMAIL_MAX` -> HTTP `429`<br>4. Separate client IPs remain isolated | Protects OpenCV CPU, VLM quotas, and SMTP dispatch from flooding. |
| **1D** | Report Ownership Binding on Mutable Endpoints | 1. `POST /api/report` sets `HttpOnly` `civic_owner` cookie and stores `owner_token` on `EvidenceRecord`<br>2. Same client (`civic_owner` cookie) succeeds on `PATCH /api/reports/{id}/draft` and `POST /api/reports/{id}/email`<br>3. Request without cookie or with wrong `civic_owner` cookie -> HTTP `403`<br>4. `GET /api/evidence/{token}` remains shareable read-only bearer link (`200` without owner cookie) | Prevents unauthorized draft tampering or SMTP dispatch via leaked `report_id`. |

---

## Phase 2: Privacy & Computer Vision Reliability
Target modules: `backend/privacy.py`, `backend/main.py`, `tests/test_privacy.py`.

| Interval | Milestone | Test Cases | Expected Outcome |
|---|---|---|---|
| **2A** | EXIF Orientation Normalization & Metadata Stripping | 1. Rotated JPEG (EXIF Orientation `6` / `8` / `3`) is transposed upright before detection<br>2. Re-encoded output JPEG contains zero EXIF GPS/device tags | Portrait smartphone photos are properly oriented and stripped of EXIF metadata. |
| **2B** | Fail-Closed PII Policy | 1. Simulate cascade/model load failure with `PRIVACY_FAIL_CLOSED=1` -> raises / returns HTTP `503` without calling VLM<br>2. Explicit opt-out (`PRIVACY_FAIL_CLOSED=0`) logs warning and proceeds | Guarantees unredacted images never leak to external VLMs on detector failure. |
| **2C** | Detector Upgrade & Padded Redaction | 1. Bundled YuNet/modern face detector catches angled/profile faces<br>2. Padded bounding-box blur covers margins around detected faces/plates | Higher recall on real street photos and no unblurred edge leakage. |

---

## Phase 3: Wire Dead Features & Fix Broken Flows
Target modules: `backend/main.py`, `backend/authority_router.py`, `backend/state_authority_router.py`, `backend/gmail_draft.py`.

| Interval | Milestone | Test Cases | Expected Outcome |
|---|---|---|---|
| **3A** | Spatial Deduplication (`is_duplicate_incident`) | 1. Second report within `30m` -> returns duplicate metadata flag & reference<br>2. Report beyond `30m` -> treated as distinct incident | Activates existing Haversine deduplication logic. |
| **3B** | Structured `address_dict` & CSV Wiring | 1. `resolve_authority` passes `address_dict` from `lookup_address_details` to `StateAuthorityResolver.resolve`<br>2. City/state resolution works via structured fields even when `resolved_address` string is sparse | Removes silent discard of Nominatim `address` dictionary. |
| **3C** | Gmail OAuth Session Reuse & Clean Redirects | 1. `/auth/google/start` with active session cookie calls `ensure_active_session` and creates draft directly without redundant consent prompt<br>2. OAuth `access_denied` / expired report redirects to `/?error=...` cleanly | Eliminates redundant OAuth prompts and raw JSON errors in OAuth tabs. |

---

## Phase 4: Persistence, Caching & Multi-Worker Readiness
Target modules: `backend/storage.py` (new), `backend/evidence.py`, `backend/gmail_draft.py`, `backend/authority_router.py`.

| Interval | Milestone | Test Cases | Expected Outcome |
|---|---|---|---|
| **4A** | SQLite-Backed Evidence & Session Stores | 1. Records & OAuth sessions survive store re-instantiation (simulated restart)<br>2. Expired records are purged cleanly from DB and disk | Eliminates `--workers 1` in-memory data loss. |
| **4B** | Nominatim Spatial Cache & Rate Guard | 1. Nearby queries (rounded to 4 decimal places) hit cache with 1 HTTP call<br>2. Enforces >=1s spacing on uncached Nominatim requests | Prevents OSM Nominatim IP blocking. |
| **4C** | Image Downscaling | 1. Oversized resolution (e.g., `4000x3000`) downscaled to max `1600px` edge before VLM & storage | Reduces memory footprint and VLM latency. |

---

## Phase 5: Authority Data Quality & Routing Transparency
Target modules: `backend/data/municipal/*`, `backend/authority_router.py`, `frontend/index.html`.

| Interval | Milestone | Test Cases | Expected Outcome |
|---|---|---|---|
| **5A** | GIS & Contact Audit | 1. `manifest.json` contains no local machine paths and audited boundary metadata<br>2. Neutral configurable central fallback email | Removes hardcoded developer paths and Chandigarh bias from central fallback. |
| **5B** | Routing Tier & Confidence Visibility | 1. API and UI display exact `match_type` and confidence badge | Citizens can verify authority routing accuracy before dispatch. |

---

## Phase 6: Frontend Modularization, Hygiene & Packaging
Target modules: `frontend/index.html`, `frontend/app.js`, `README.md`, `LICENSE`.

| Interval | Milestone | Test Cases | Expected Outcome |
|---|---|---|---|
| **6A** | Frontend Extraction & Timeout Handling | 1. `GET /` and `GET /app.js` return `200`<br>2. Frontend enforces client-side size validation and `AbortController` timeout | Aligns codebase with `README.md` and improves UX reliability. |
| **6B** | Metadata, Versioning & License | 1. `app.version` matches `/api/health` version<br>2. `LICENSE` exists and `README.md` accurately reflects current layout | Clean, consistent repository hygiene. |
