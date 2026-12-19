# Civic Waste Reporter

A FastAPI + modern citizen-friendly web application that turns a photo of uncollected civic waste into an official municipal complaint with automatic local privacy anonymization (faces & license plates blurred) and a photo-attached Gmail draft preloaded for 1-click dispatch.

* **Live Cloud Service**: [https://civic-waste-monitoring.onrender.com](https://civic-waste-monitoring.onrender.com)
* **Privacy Policy**: [https://civic-waste-monitoring.onrender.com/privacy](https://civic-waste-monitoring.onrender.com/privacy)
* **Interactive API Docs**: [https://civic-waste-monitoring.onrender.com/docs](https://civic-waste-monitoring.onrender.com/docs)
* **Provider & Circuit Diagnostics**: [https://civic-waste-monitoring.onrender.com/api/health/providers](https://civic-waste-monitoring.onrender.com/api/health/providers)

```
photo + map location pin
   → EXIF orientation normalization, downscaling cap, & metadata stripping
   → Local ONNX (YuNet + YOLOv9-T) + Haar fallback PII redaction (padded 51×51 Gaussian blur, fail-closed)
   → multi-provider VLM inspection (Gemini → Groq → OpenRouter fallback)
   → strict JSON schema validation (strips <think> blocks & markdown fences)
   → 4-tier municipal authority routing (Ward → Corporation → State/City Directory → Central Fallback)
   → 30m Haversine spatial deduplication check + SQLite/disk persistence
   → official complaint letter with JPEG evidence attached
   → Gmail Compose opens directly with prefilled recipient, complaint body & photo attached (reuses active session)
```

---

## Quick start

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Fill in GEMINI_API_KEY, OPENROUTER_API_KEY, and Google OAuth credentials in .env
uvicorn backend.main:app --reload --port 8000
```

Open <http://127.0.0.1:8000/> in your browser. API docs are available at `/docs`.

> **Security Note:** `.env` is gitignored and credentials must never be committed to source control. Set API keys in your local `.env` or in your cloud provider's dashboard.

---

## Production Deployment (Render)

The application is configured for deployment on [Render](https://render.com) as a native Python web service without Docker overhead:

### Service Settings
* **Environment**: `Python 3`
* **Build Command**: `pip install -r requirements.txt`
* **Start Command**: `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`

> **Persistence Note:** Evidence metadata, Gmail OAuth sessions, OAuth CSRF states, and the Nominatim reverse-geocode cache are persisted in SQLite WAL mode (`STATE_DB_PATH`, default `.data/civic_state.db`) with sanitized JPEG evidence stored on bounded local disk (`EVIDENCE_DATA_DIR`, default `.data/evidence`). For multi-instance horizontal scaling, mount shared storage or swap `backend/storage.py` for Redis/Postgres + object storage.

### Required Environment Variables on Render

| Variable | Description / Source |
|---|---|
| `GEMINI_API_KEY` | Primary VLM key from [Google AI Studio](https://aistudio.google.com/app/apikey) |
| `GROQ_API_KEY` | Optional fast vision fallback key from [Groq](https://console.groq.com/) |
| `OPENROUTER_API_KEY` | Secondary fallback VLM key from [OpenRouter](https://openrouter.ai/) |
| `GOOGLE_CLIENT_ID` | OAuth 2.0 Web Client ID from Google Cloud Console |
| `GOOGLE_CLIENT_SECRET` | OAuth 2.0 Client Secret from Google Cloud Console |
| `GOOGLE_REDIRECT_URI` | `https://civic-waste-monitoring.onrender.com/auth/google/callback` |
| `PUBLIC_BASE_URL` | `https://civic-waste-monitoring.onrender.com` |

---

## Configuration Reference

| Variable | Default | Purpose |
|---|---|---|
| `GEMINI_API_KEY` | — | Google Gemini key (primary VLM provider) |
| `GROQ_API_KEY` | — | Groq key (optional fast vision fallback) |
| `OPENROUTER_API_KEY` | — | OpenRouter key (fallback VLM provider) |
| `VLM_CONFIG_PATH` | `backend/vlm_providers.json` | Path to provider/model routing registry |
| `VLM_TOTAL_TIMEOUT_SECONDS` | `30` | End-to-end VLM fallback deadline |
| `VLM_HEALTH_CACHE_SECONDS` | `60` | Cache TTL for `/api/health/providers` |
| `VLM_STARTUP_CHECK` | `0` | Validate model catalogs at boot (`1` to enable) |
| `VLM_STRICT_STARTUP_CHECK` | `0` | Fail startup if any configured model is missing |
| `GOOGLE_CLIENT_ID` | — | Gmail OAuth client ID |
| `GOOGLE_CLIENT_SECRET` | — | Gmail OAuth client secret |
| `GOOGLE_REDIRECT_URI` | derived | Redirect URI matching Google Cloud Console exactly |
| `PUBLIC_BASE_URL` | request origin | Public base URL used for OAuth, CORS, and evidence links |
| `CORS_ALLOW_ORIGINS` | localhost dev origins | Explicit allowed origins (wildcards stripped when credentials are enabled) |
| `MAX_UPLOAD_BYTES` | `10485760` | Maximum photo upload size (10 MiB) |
| `RATE_LIMIT_REPORT_MAX` | `15` | Per-IP `/api/report` requests per window |
| `RATE_LIMIT_EMAIL_MAX` | `10` | Per-IP `/api/reports/{id}/email` requests per window |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Sliding-window rate-limit duration |
| `TRUST_PROXY_HEADERS` | `0` | Set `1` behind a trusted reverse proxy to read `X-Forwarded-For` |
| `PRIVACY_FAIL_CLOSED` | `1` | Abort upload (`503`) if PII detectors fail to load |
| `MAX_IMAGE_EDGE_PX` | `1600` | Downscale oversized images before PII detection and VLM upload |
| `STATE_DB_PATH` | `.data/civic_state.db` | SQLite WAL database for reports, OAuth sessions, and geocode cache |
| `EVIDENCE_DATA_DIR` | `.data/evidence` | Bounded local directory for sanitized evidence JPEGs |
| `EVIDENCE_TTL_SECONDS` | `86400` | Evidence-link lifetime (24 hours) |
| `EVIDENCE_MAX_ENTRIES` | `500` | Maximum retained evidence records |
| `NOMINATIM_CACHE_TTL_SECONDS` | `604800` | Reverse-geocode spatial cache TTL (7 days) |
| `NOMINATIM_MIN_INTERVAL_SECONDS` | `1.0` | Minimum spacing between uncached Nominatim requests |
| `CENTRAL_GRIEVANCE_EMAIL` | `""` (empty) | Optional fallback recipient for unmapped coordinates (otherwise links CPGRAMS `https://pgportal.gov.in`) |
| `PRIVACY_CONTACT_EMAIL` | `""` (empty) | Optional contact email shown if `frontend/privacy.html` is absent |
| `SMTP_HOST` / `SMTP_PORT` | — | Optional legacy server-side SMTP delivery |

Provider and model selection lives in [`backend/vlm_providers.json`](backend/vlm_providers.json). Each provider names an environment variable, never a raw secret.

---

## Local Privacy & PII Anonymization

Before any image is sent to an external AI provider or saved as evidence, the backend runs local CPU-only computer vision anonymization:

1. **EXIF Normalization & Downscaling**: Rotates smartphone photos upright from EXIF Orientation (`1–8`), caps the longest edge (`MAX_IMAGE_EDGE_PX`, default `1600px`), and strips EXIF GPS/device metadata upon re-encoding.
2. **ONNX + Haar Detection**: Runs bundled MIT-licensed **YuNet** (`face_detection_yunet_2023mar.onnx`) for faces and **YOLOv9-T** (`yolo-v9-t-384-license-plates-end2end.onnx` via `onnxruntime` CPUExecutionProvider) for license plates, supplemented by bundled Haar cascades (`backend/data/cascades/`).
3. **Padded Heavy Gaussian Blurring**: Expands detected boxes by `12%` margin (min 4 px) and applies a `51×51` Gaussian blur kernel.
4. **Fail-Closed Policy**: Under `PRIVACY_FAIL_CLOSED=1` (default), detector initialization failures abort with HTTP `503` instead of forwarding unredacted photos to external VLMs.
5. **Model Attribution**: See [`backend/data/models/ATTRIBUTION.md`](backend/data/models/ATTRIBUTION.md) for upstream ONNX model licenses.

---

## Gmail Draft Setup & Google Cloud Configuration

The application provides a single-click dispatch action: **Send via Gmail**. The backend uses the Google Gmail API to compose a full draft with the formal municipal letter, recipient authority, and PII-blurred JPEG evidence attached. It then opens Gmail directly with the compose window popped up in front of the user (`#inbox?compose=<messageId>`).

### Google Cloud Console Configuration:
1. **Google Cloud Project**:
   - Go to [Google Cloud Console](https://console.cloud.google.com/) and create or select your project.
2. **Enable Gmail API**:
   - In **APIs & Services** &rarr; **Library**, search for **Gmail API** and click **Enable**.
3. **Configure OAuth Consent Screen**:
   - Go to **Google Auth Platform** &rarr; **Branding**:
     - **App name**: `Civic Waste Monitor`
     - **User support email**: Your developer email.
     - **Application home page**: `https://civic-waste-monitoring.onrender.com`
     - **Application privacy policy link**: `https://civic-waste-monitoring.onrender.com/privacy`
   - In **Data Access** / **Scopes**:
     - Add `https://www.googleapis.com/auth/gmail.compose`.
   - In **Audience**:
     - To allow citizens worldwide to log in, click **`Publish app`** &rarr; **Confirm** (transitions app from *Testing* to *In production*).
4. **Create OAuth 2.0 Web Credentials**:
   - In **Clients** / **Credentials** &rarr; **Create Credentials** &rarr; **OAuth client ID**.
   - Application type: **Web application**.
   - **Authorized redirect URIs**:
     - Local development: `http://localhost:8000/auth/google/callback`
     - Production: `https://civic-waste-monitoring.onrender.com/auth/google/callback`

### OAuth Scope & Privacy Compliance:
* **Scope**: `https://www.googleapis.com/auth/gmail.compose`
* **Limited Use Disclosure**: This scope only creates a draft in the user's Gmail account. The app **cannot** send emails autonomously, cannot read the user's inbox, and cannot delete emails. The citizen retains full control to review the draft and click **Send** inside Gmail.
* **Public Privacy Policy**: Served at [`/privacy`](https://civic-waste-monitoring.onrender.com/privacy) and defined in [`frontend/privacy.html`](frontend/privacy.html).

---

## VLM Fallback Semantics

The router ([`backend/vlm_router.py`](backend/vlm_router.py)) distinguishes failure types to ensure uninterrupted processing:

| Signal | Class | Action |
|---|---|---|
| 401 / 403 | auth | Open provider circuit for 10 min; do not retry |
| 404 / 410 / "decommissioned" | dead model | Open model circuit for 15 min; advance to next model |
| 429 | rate limit | Honour `Retry-After`, retry once, then advance |
| 5xx | upstream | Exponential backoff + retry once, then advance |
| Timeout / connection | transport | Retry once, then advance |
| 400 | bad request | Retry once without `response_format`; then advance |
| 200 + invalid JSON/schema | bad output | Retry once; then advance |

* **Total Timeout**: Bounded by `VLM_TOTAL_TIMEOUT_SECONDS` (default: 30 s).
* **Circuit Breakers**: Independent per-provider and per-model breakers with automated recovery.
* **Diagnostics Endpoint**: `GET /api/health/providers` reports live catalog availability, model health, and breaker status.

---

## Countrywide Municipal Authority Resolution

The system employs a 4-tier hierarchical authority routing engine to resolve any GPS coordinate across India:

```
Coordinates (lat, lon)
   │
   ├─► Tier 1: Granular Ward Polygons (e.g. Chandigarh Ward Directory)
   │     └─► Matches specific ward sanitary inspector & councillor
   │
   ├─► Tier 2: Municipal Corporation Boundaries (GIS Polygons)
   │     └─► Point-in-polygon matching against covered municipal GIS polygons (30 covered cities)
   │
   ├─► Tier 3: Pan-India State & City Authority Router (backend/state_authority_router.py)
   │     ├─► City-Level Directory: Matches recognized corporations (Mysuru, BBMP Bengaluru, Pune, Indore, Surat, etc.)
   │     ├─► State Nodal Directorates: Covers all 28 States & 8 Union Territories routing to the respective Directorate of Urban Local Bodies
   │     └─► Offline Bounding Boxes: Geofence fallback if reverse geocoding is unreachable
   │
   └─► Tier 4: Central Nodal Grievance Fallback
         └─► Fallback contact (grievance.central@chd.nic.in, configurable via CENTRAL_GRIEVANCE_EMAIL)
```

Spatial data preparation tools are located in [`scripts/gis/`](scripts/gis/). See [`scripts/gis/README.md`](scripts/gis/README.md) for details.

---

## API Endpoints

| Endpoint | Method | Purpose |
|---|---|---|
| `/` | `GET` | Citizen web interface |
| `/privacy` | `GET` | Google-compliant public Privacy Policy |
| `/api/report` | `POST` | Multipart photo + coordinates &rarr; PII blur, VLM analysis, authority routing, complaint letter, evidence token |
| `/api/evidence/{token}` | `GET` | View sanitized evidence JPEG behind a 24-hour bearer link |
| `/auth/google/status` | `GET` | Check Google OAuth status and login availability |
| `/auth/google/start` | `GET` | Initiate Google OAuth consent flow for report draft dispatch |
| `/auth/google/callback` | `GET` | OAuth callback &rarr; creates photo-attached draft & 302 redirects to Gmail compose |
| `/api/reports/{id}/draft` | `PATCH` | Sync citizen edits to complaint body before draft creation |
| `/api/reports/{id}/email` | `POST` | Optional legacy SMTP delivery with attached JPEG |
| `/api/health` | `GET` | System liveness and basic provider status |
| `/api/health/providers` | `GET` | Real-time VLM provider, model catalog, and circuit breaker health |

---

## Tests

The project includes an extensive automated test suite covering privacy redaction, VLM routing, authority resolution, Gmail MIME drafting, evidence expiration, and health endpoints:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

All 133 tests mock external HTTP requests, requiring zero network bandwidth and consuming zero API quota.

---

## Project Layout

| Path | Role |
|---|---|
| [`backend/main.py`](backend/main.py) | FastAPI application entry point, complaint compiler, evidence & OAuth routes |
| [`backend/gmail_draft.py`](backend/gmail_draft.py) | Google OAuth 2.0 flow, session management, MIME draft construction |
| [`backend/privacy.py`](backend/privacy.py) | EXIF normalization, downscaling, ONNX + Haar PII detection, fail-closed padded blur |
| [`backend/rate_limiter.py`](backend/rate_limiter.py) | Thread-safe sliding-window per-IP rate limiter |
| [`backend/storage.py`](backend/storage.py) | SQLite WAL persistence manager for reports, OAuth sessions, and geocode cache |
| [`backend/data/cascades/`](backend/data/cascades/) | Bundled Haar cascade XML fallback models |
| [`backend/data/models/`](backend/data/models/) | Bundled MIT-licensed ONNX models (YuNet face + YOLOv9-T plate) & `ATTRIBUTION.md` |
| [`backend/vlm_router.py`](backend/vlm_router.py) | Multi-provider VLM routing, fallbacks, retries, and timeouts |
| [`backend/vlm_config.py`](backend/vlm_config.py) | Provider registry loader and configuration parser |
| [`backend/vlm_providers.json`](backend/vlm_providers.json) | Priority-ordered VLM provider and model definitions |
| [`backend/circuit_breaker.py`](backend/circuit_breaker.py) | Provider and model circuit breakers |
| [`backend/vlm_metrics.py`](backend/vlm_metrics.py) | In-memory VLM attempt latency and error tracking |
| [`backend/provider_check.py`](backend/provider_check.py) | Live `/models` catalog inspection |
| [`backend/authority_router.py`](backend/authority_router.py) | Ward polygons, Nominatim reverse geocoding, spatial indexing |
| [`backend/state_authority_router.py`](backend/state_authority_router.py) | Pan-India 28 State & 8 UT nodal grievance routing |
| [`backend/evidence.py`](backend/evidence.py) | In-memory TTL-bounded photo evidence repository |
| [`backend/email_dispatch.py`](backend/email_dispatch.py) | Legacy SMTP transport with JPEG attachment |
| [`backend/data/municipal/`](backend/data/municipal/) | Municipal contacts and spatial boundary GeoJSON datasets |
| [`frontend/index.html`](frontend/index.html) | Modern citizen interface (map location, photo capture, 1-click Gmail dispatch) |
| [`frontend/privacy.html`](frontend/privacy.html) | Public privacy policy complying with Google API User Data Policy |
| [`frontend/app.js`](frontend/app.js) | Extracted frontend application logic, client-side size validation, `AbortController` timeout |
| [`frontend/styles.css`](frontend/styles.css) | Extracted custom frontend styles |
| [`scripts/gis/`](scripts/gis/) | Offline spatial dataset acquisition scripts (OSM & DataMeet) |
| [`tests/`](tests/) | Automated pytest suite & [`TEST_PLAN.md`](tests/TEST_PLAN.md) |
| [`LICENSE`](LICENSE) | MIT License (code) with third-party data/model carve-outs |

---

## License & Third-Party Attribution

* **Source Code**: Licensed under the [MIT License](LICENSE).
* **DataMeet Municipal Spatial Data** (`scripts/gis/vendor/datameet/`): **CC BY 4.0** ([ATTRIBUTION.md](scripts/gis/vendor/datameet/ATTRIBUTION.md)).
* **OpenStreetMap / Overpass Boundaries** (`backend/data/municipal/`): **ODbL 1.0**.
* **ONNX Privacy Models** (`backend/data/models/`): **MIT License** ([ATTRIBUTION.md](backend/data/models/ATTRIBUTION.md)).
