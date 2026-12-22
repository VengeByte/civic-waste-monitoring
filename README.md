# Civic Waste Reporter

**Spot uncollected garbage. Snap a photo. Get a ready-to-send municipal complaint in seconds.**

Civic Waste Reporter is a web app designed for Indian cities that takes the friction out of reporting overflowing bins, street litter, and illegal dumping. Upload a photo, drop a pin on the map, and the app automatically protects bystanders' privacy, checks the photo with AI, figures out which local municipal office handles that exact spot, and prepares a formal complaint with your photo attached inside Gmail — ready for you to review and hit **Send**.

* **Live App:** [civic-waste-monitoring.onrender.com](https://civic-waste-monitoring.onrender.com)
* **Privacy Policy:** [civic-waste-monitoring.onrender.com/privacy](https://civic-waste-monitoring.onrender.com/privacy)
* **API Explorer:** [civic-waste-monitoring.onrender.com/docs](https://civic-waste-monitoring.onrender.com/docs)
* **AI Provider Health:** [civic-waste-monitoring.onrender.com/api/health/providers](https://civic-waste-monitoring.onrender.com/api/health/providers)

---

## How It Works (Step by Step)

Think of the app as a helpful pipeline that turns a quick phone photo into a clean, formal complaint:

1. **You pick a photo and location** — Drag and drop (or upload) a photo of the waste and mark where it is using the interactive map, your device's GPS, your photo's built-in GPS tag (if it has one), or manual coordinates.
2. **Safety checks run at the door** — Before doing heavy work, the server checks that the file is a real image, stays under 10 MB, and has valid map coordinates. Basic traffic limits stop spam or accidental double-clicks from overloading the service.
3. **Privacy comes first (on our own server)** — Before any outside AI sees the photo, the app rotates phone photos upright, resizes huge images so they process fast, strips hidden camera/GPS tags (EXIF data), and blurs human faces and vehicle number plates.
4. **AI inspects the waste** — A vision AI checks whether garbage is actually present, lists what kinds of waste it sees (like plastic bags or household refuse), estimates severity (`low`, `medium`, or `high`), and drafts a polite, formal description. If one AI service is busy or down, the app automatically switches to a backup.
5. **It finds the right authority** — Using your map pin, the app searches from most specific to broadest: exact **Ward** → **Municipal Corporation** → **State/City Directory** → **National Grievance Fallback**. It also checks if someone already reported waste within 30 meters recently and lets you know.
6. **You stay in control of sending** — You review the blurred photo, the suggested recipient (with clear confidence badges and warnings if a match needs double-checking), and edit the complaint text if you'd like. Click **Create Gmail draft** to open the email pre-filled with the photo attached in Gmail — **nothing is ever sent without you pressing Send.**

---

## What Makes This Project Solid

### Friendly, Modern Citizen Interface (`frontend/`)
* **Light & dark themes** with saved preference, clean typography, keyboard/screen-reader support, and no heavy build step (`frontend/index.html`, `frontend/app.js`, `frontend/styles.css`).
* **Guided 3-step workspace** with a photo preview zoom dialog, live character count, copy-to-clipboard, one-click downloads for both the complaint text and blurred evidence photo, and a **Reset** button.
* **No fake progress or frozen screens** — A clean indeterminate loading bar runs while the server works, you can cancel anytime, and requests time out cleanly after 45 seconds (`AbortController`). Once a waste report is ready, the **How it works** panel steps out of the way so your draft takes center stage (and comes back if you reset, change the photo/pin, or if no waste is found).
* **Honest status & warnings** — Shows routing tier/confidence badges, warns you if a boundary is flagged for manual review or has no verified email, and shows a heads-up if a report was already filed within 30 meters.
* **Restyled Privacy Policy** (`frontend/privacy.html`) matching the main app theme and Google's privacy disclosure requirements.

### Local Privacy Protection That Fails Safely
* **Fixes sideways phone photos & removes hidden metadata** — Phone cameras often store orientation and GPS coordinates inside hidden photo tags (EXIF). The app rotates the picture upright first, caps huge resolutions at `1600px` (`MAX_IMAGE_EDGE_PX`) to save memory and upload time, and strips all hidden metadata when re-saving the JPEG.
* **Modern AI detectors running locally on CPU** — Uses two small, MIT-licensed ONNX models bundled right inside the repo (no external API call for privacy redaction):
  * **YuNet** (`face_detection_yunet_2023mar.onnx`) catches tilted, side-profile, and small background faces that older detectors miss.
  * **YOLOv9-T** (`yolo-v9-t-384-license-plates-end2end.onnx` via `onnxruntime`) spots vehicle license plates more accurately than classical rules.
  * **Haar cascades** (`backend/data/cascades/`) stay bundled as an extra backup pass.
* **Extra margin around blurred spots** — Every detected face or plate box is expanded by 12% (at least 4 pixels) before applying a heavy `51×51` Gaussian blur so edges can't be read.
* **Fail-closed safety (`PRIVACY_FAIL_CLOSED=1`)** — If a privacy detector ever fails to load, the server refuses the upload (`HTTP 503`) rather than risking sending an unblurred photo of a bystander to an outside AI service.

### Backup-Ready AI Inspection (`Gemini → Groq → OpenRouter`)
Relying on a single AI provider means one outage breaks your whole app. Instead, the router ([`backend/vlm_router.py`](backend/vlm_router.py)) reads an ordered list from [`backend/vlm_providers.json`](backend/vlm_providers.json) — **Google Gemini → Groq → OpenRouter** — and handles hiccups gracefully:

| What went wrong | Plain-English meaning | What the app does |
|---|---|---|
| `401` / `403` | Bad or expired API key | Temporarily pauses that provider for 10 min and moves to the next |
| `404` / `410` / "retired" | That AI model was removed | Skips that model for 15 min and tries the next model |
| `429` | Too many requests right now | Respects the provider's `Retry-After` wait, retries once, then switches |
| `5xx` | Provider server hiccup | Waits briefly, retries once, then switches |
| Timeout / network drop | Connection stalled or failed | Retries once, then switches |
| `400` | Provider rejected an optional setting | Retries once without `response_format` and `reasoning_effort`, then moves on |
| `200` + messy output | AI replied with invalid text instead of clean JSON | Strips `<think>...</think>` notes and code fences; retries once, then switches |

* **Per-model settings** — Individual models can tune `max_tokens` and `reasoning_effort` (for example, `gemini-4-hydrogen` uses `reasoning_effort: "low"` and `max_tokens: 4096`).
* **Smart timeouts & circuit breakers** — Keeps track of failing providers so the app stops wasting time calling a broken endpoint, all within `VLM_TOTAL_TIMEOUT_SECONDS` (default `30` s; raise to `45` s if you want extra room for Groq/OpenRouter after a slow primary timeout).
* **Live diagnostics** — Visit `/api/health/providers` to check which models are available without ever exposing secret API keys.

### Practical Security & Reliability Guardrails
* **Upload limits & file checks** — Reads uploads in small chunks and rejects anything over `MAX_UPLOAD_BYTES` (10 MB, `HTTP 413`), rejects renamed non-image files by checking file signatures (`HTTP 400`), and blocks impossible coordinates (`HTTP 422`).
* **Safe browser sharing (CORS) & rate limits** — Only allows trusted origins configured via `CORS_ALLOW_ORIGINS` (never pairs wildcard `*` with cookies) and limits how fast a single IP address can hit `/api/report` or `/api/reports/{id}/email` (`HTTP 429` + `Retry-After`).
* **Report ownership cookie (`civic_owner`)** — When you create a report, your browser receives a secure `HttpOnly` cookie tied to that report. Someone else who happens to see your report link can **view** the blurred evidence photo (`/api/evidence/{token}`), but cannot edit your draft or trigger server emails (`HTTP 403`).
* **Data that survives restarts** — Instead of losing everything in temporary memory, report records, edited drafts, Gmail login sessions, OAuth state tokens, and cached street addresses are saved in a lightweight SQLite database (`STATE_DB_PATH`, default `.data/civic_state.db`), with blurred JPEGs stored on bounded disk (`EVIDENCE_DATA_DIR`, default `.data/evidence`) and automatically deleted after 24 hours.
* **Kind to OpenStreetMap** — Street address lookups (Nominatim) are cached on an ~11 m coordinate grid for 7 days and spaced at least 1 second apart on live requests so the app respects OpenStreetMap's free usage policy.

---

## How Complaints Reach the Right Municipal Office

Every map pin goes through a 4-level lookup so the app tries its hardest to find the most local, relevant office across India:

1. **Tier 1 — Exact Ward Boundary** *(High confidence)*: Matches street-level ward polygons (such as Chandigarh) to find the local Sanitary Inspector and Medical Officer of Health.
2. **Tier 2 — Municipal Corporation Polygon** *(30 covered cities)*: Checks your pin against city boundaries:
   * **11 `verified_community`** boundaries sourced from DataMeet (CC BY 4.0)
   * **2 `verified_osm`** boundaries (Jaipur, Bhubaneswar)
   * **17 `needs_review`** boundaries — still usable, but the app flags them (`needs_manual_review: true`) and asks you to double-check the recipient email before sending.
3. **Tier 3 — State & City Directory** *(Pan-India)*: Uses OpenStreetMap's structured address fields (`address_dict`), curated city keywords, and official Directorate of Urban Local Bodies contacts across all 28 States & 8 Union Territories (supplemented with verified `.gov`/`.nic` CSV contacts). If address lookup is offline, rough GPS bounding boxes provide a low-confidence estimate and flag it for review.
4. **Tier 4 — Neutral National Fallback**: For locations outside every map and directory, the app does **not** guess a random city email. Unless you set `CENTRAL_GRIEVANCE_EMAIL`, it leaves the recipient blank and links you to India's official national portal, **CPGRAMS** (`https://pgportal.gov.in`).

Every positive report also checks active reports within **30 meters** (using Haversine spherical distance) and adds a gentle heads-up if a nearby complaint was already filed.

For details on how the city boundary maps are built and verified, see [`scripts/gis/README.md`](scripts/gis/README.md).

---

## Quick Start (Run It Locally)

```powershell
# 1. Create and activate a virtual environment
python -m venv .venv
.\.venv\Scripts\Activate.ps1

# 2. Install dependencies
pip install -r requirements.txt

# 3. Create your local config file
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
# Add GEMINI_API_KEY, optional GROQ_API_KEY, OPENROUTER_API_KEY,
# and Google OAuth credentials inside .env

# 4. Start the server
uvicorn backend.main:app --reload --port 8000
```

Open **http://127.0.0.1:8000/** in your browser (or **http://localhost:8000/** if your Google OAuth redirect URI uses `localhost`).

> **Security note:** `.env` and `.data/` are ignored by Git and should never be committed. Keep your API keys only in your local `.env` or your hosting dashboard.

---

## Gmail Draft Setup (Google Cloud Console)

Why create a Gmail **draft** instead of using a normal `mailto:` link? Because standard email links cannot attach photos — using the Gmail API lets the app pre-attach your blurred evidence JPEG while keeping you in full control of pressing **Send**.

1. Create or open a project in [Google Cloud Console](https://console.cloud.google.com/).
2. Under **APIs & Services → Library**, enable the **Gmail API**.
3. Under **OAuth Consent Screen / Google Auth Platform**:
   * Set app name, support email, home page, and privacy policy URL (`/privacy`).
   * Add only one email permission: `https://www.googleapis.com/auth/gmail.compose`.
   * Publish the app if you want anyone (not just test accounts) to sign in.
4. Under **Credentials → Create OAuth client ID** (*Web application*), add your **Authorized redirect URIs**:
   * Local: `http://localhost:8000/auth/google/callback`
   * Production: `https://civic-waste-monitoring.onrender.com/auth/google/callback`

**Privacy promise:** The `gmail.compose` permission can **only** create drafts. The app cannot read your inbox, delete messages, or send emails behind your back. Returning browsers with an active session cookie jump straight to their new draft without repeating sign-in (use `?switch_account=true` on `/auth/google/start` to change accounts). If sign-in is cancelled or expires, the app redirects smoothly back to the home page with a clear message.

---

## Deploying on Render

Deploy as a standard Python web service (no Docker required):

* **Build Command:** `pip install -r requirements.txt`
* **Start Command:** `uvicorn backend.main:app --host 0.0.0.0 --port $PORT`
* **Recommended env vars:** `GEMINI_API_KEY`, `OPENROUTER_API_KEY`, optional `GROQ_API_KEY`, `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`, `PUBLIC_BASE_URL`, and optionally `VLM_TOTAL_TIMEOUT_SECONDS=45`.

> **Scaling note:** SQLite + disk persistence survives restarts and serves single-instance deployments smoothly. If you ever run multiple separate cloud containers side by side, mount shared storage or swap [`backend/storage.py`](backend/storage.py) for Postgres/Redis and object storage.

---

## Configuration Reference

| Setting | Default | What it does in plain terms |
|---|---|---|
| `GEMINI_API_KEY` | — | Key for Google Gemini (primary vision AI) |
| `GROQ_API_KEY` | — | Optional key for Groq (fast backup vision AI) |
| `OPENROUTER_API_KEY` | — | Key for OpenRouter (secondary backup vision AI) |
| `VLM_CONFIG_PATH` | `backend/vlm_providers.json` | File listing AI providers, model order, and retries |
| `VLM_TOTAL_TIMEOUT_SECONDS` | `30` | Maximum total seconds to spend trying AI providers |
| `VLM_HEALTH_CACHE_SECONDS` | `60` | How long `/api/health/providers` caches catalog checks |
| `VLM_STARTUP_CHECK` | `0` | Set `1` to verify AI model availability on server boot |
| `VLM_STRICT_STARTUP_CHECK` | `0` | Set `1` to fail boot if a configured model is missing |
| `GOOGLE_CLIENT_ID` / `GOOGLE_CLIENT_SECRET` | — | Google OAuth web credentials for Gmail drafts |
| `GOOGLE_REDIRECT_URI` | derived | Must match Google Cloud Console word-for-word |
| `PUBLIC_BASE_URL` | request origin | Public address used for OAuth, CORS, and evidence links |
| `CORS_ALLOW_ORIGINS` | local dev URLs | Comma-separated list of websites allowed to call the API |
| `MAX_UPLOAD_BYTES` | `10485760` | Maximum photo upload size (10 MiB) |
| `MAX_IMAGE_EDGE_PX` | `1600` | Shrinks giant photos so memory and AI calls stay fast |
| `PRIVACY_FAIL_CLOSED` | `1` | Stops uploads (`503`) if face/plate detectors fail to load |
| `RATE_LIMIT_REPORT_MAX` | `15` | Max report submissions per IP per window |
| `RATE_LIMIT_EMAIL_MAX` | `10` | Max SMTP send attempts per IP per window |
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | Length of the rate-limit time window in seconds |
| `TRUST_PROXY_HEADERS` | `0` | Set `1` behind a trusted proxy to read `X-Forwarded-For` |
| `STATE_DB_PATH` | `.data/civic_state.db` | Location of the SQLite database file |
| `EVIDENCE_DATA_DIR` | `.data/evidence` | Folder storing blurred evidence JPEGs temporarily |
| `EVIDENCE_TTL_SECONDS` | `86400` | How long evidence links stay valid (24 hours) |
| `EVIDENCE_MAX_ENTRIES` | `500` | Maximum retained reports before oldest are cleared |
| `NOMINATIM_CACHE_TTL_SECONDS` | `604800` | How long street-address lookups are cached (7 days) |
| `NOMINATIM_MIN_INTERVAL_SECONDS` | `1.0` | Minimum gap between live OpenStreetMap requests |
| `CENTRAL_GRIEVANCE_EMAIL` | `""` (empty) | Optional fallback inbox for unmapped locations |
| `PRIVACY_CONTACT_EMAIL` | `""` (empty) | Optional fallback contact if `privacy.html` is missing |
| `SMTP_HOST` / `SMTP_PORT` | — | Optional legacy server-side email delivery |

---

## API Overview

| Route | Method | What it does |
|---|---|---|
| `/` | `GET` | Main citizen web app |
| `/privacy` | `GET` | Public privacy policy page |
| `/api/report` | `POST` | Takes photo + coordinates → blurs PII, analyzes waste, finds authority, checks duplicates, returns draft & ownership cookie |
| `/api/evidence/{token}` | `GET` | Serves the blurred JPEG evidence behind a 24-hour shareable link |
| `/api/reports/{id}/draft` | `PATCH` | Saves your edited complaint text (requires `civic_owner` cookie) |
| `/api/reports/{id}/email` | `POST` | Optional legacy SMTP dispatch (requires `civic_owner` cookie, rate-limited) |
| `/auth/google/status` | `GET` | Tells the UI if Gmail OAuth is configured and connected |
| `/auth/google/start` | `GET` | Reuses an active Gmail session to create a draft, or starts Google sign-in |
| `/auth/google/callback` | `GET` | Finishes Google sign-in, builds the photo-attached draft, and redirects to Gmail |
| `/api/health` | `GET` | Quick liveness check, unified app version (`2.1.0`), and provider count |
| `/api/health/providers` | `GET` | Live model catalog, circuit breaker state, and VLM metrics |

---

## Running the Automated Tests

The test suite mocks all external APIs (Gemini, Groq, OpenRouter, OpenStreetMap, Google, SMTP), so it runs fast, offline, and without spending API quota:

```powershell
.\.venv\Scripts\python.exe -m pytest -q
```

All **185 collected tests** pass on a fresh clone (even without a `.env` file). The full phase-by-phase testing strategy is documented in [`tests/TEST_PLAN.md`](tests/TEST_PLAN.md).

---

## Project Layout

| Path | What lives here |
|---|---|
| [`backend/main.py`](backend/main.py) | FastAPI app, validation, complaint compiler, evidence & OAuth routes |
| [`backend/privacy.py`](backend/privacy.py) | Photo uprighting, resizing, ONNX + Haar detection, padded blur, fail-closed checks |
| [`backend/data/models/`](backend/data/models/) | Bundled MIT-licensed ONNX models (YuNet + YOLOv9-T) & attribution |
| [`backend/data/cascades/`](backend/data/cascades/) | Bundled Haar cascade XML fallback models |
| [`backend/vlm_router.py`](backend/vlm_router.py) | Multi-provider AI fallback, `<think>` stripping, retries & timeouts |
| [`backend/vlm_config.py`](backend/vlm_config.py) | Safe JSON config loader (env var names only, never raw secrets) |
| [`backend/vlm_providers.json`](backend/vlm_providers.json) | Ordered AI providers: Gemini → Groq → OpenRouter |
| [`backend/circuit_breaker.py`](backend/circuit_breaker.py) | Pauses failing models/providers temporarily so requests stay snappy |
| [`backend/vlm_metrics.py`](backend/vlm_metrics.py) | Tracks AI latency, retries, fallbacks, and error counts |
| [`backend/provider_check.py`](backend/provider_check.py) | Live `/models` catalog checker for `/api/health/providers` |
| [`backend/authority_router.py`](backend/authority_router.py) | Ward lookup, cached/rate-limited Nominatim, deduplication & central fallback |
| [`backend/municipal_directory.py`](backend/municipal_directory.py) | Fast polygon lookup across 30 cities with confidence & review flags |
| [`backend/state_authority_router.py`](backend/state_authority_router.py) | Pan-India 28 State & 8 UT directory + verified `.gov`/`.nic` CSV enrichment |
| [`backend/storage.py`](backend/storage.py) | SQLite WAL helper shared across evidence, sessions, and geocode cache |
| [`backend/evidence.py`](backend/evidence.py) | Persistent TTL store for blurred photos, drafts, owners & 30m duplicate checks |
| [`backend/rate_limiter.py`](backend/rate_limiter.py) | Sliding-window per-IP rate limiter |
| [`backend/gmail_draft.py`](backend/gmail_draft.py) | Google OAuth 2.0 flow, persistent sessions, and Gmail MIME draft creation |
| [`backend/email_dispatch.py`](backend/email_dispatch.py) | MIME email builder & optional legacy SMTP sender |
| [`backend/data/municipal/`](backend/data/municipal/) | City polygons, verified contacts, QA report, and clean `manifest.json` |
| [`frontend/index.html`](frontend/index.html) | Main responsive 3-step citizen interface |
| [`frontend/app.js`](frontend/app.js) | Interactive map, EXIF GPS, upload guards, cancelable requests, Gmail draft flow |
| [`frontend/styles.css`](frontend/styles.css) | Clean light/dark theme styling with accessibility & reduced-motion support |
| [`frontend/privacy.html`](frontend/privacy.html) | Public privacy policy matching the app theme |
| [`scripts/gis/`](scripts/gis/) | Offline tools that build the municipal boundary dataset |
| [`tests/`](tests/) | Automated test suite (185 tests) & [`TEST_PLAN.md`](tests/TEST_PLAN.md) |
| [`LICENSE`](LICENSE) | MIT License (code) with third-party data/model notes |

---

## License & Credits

* **Application Code:** Licensed under the [MIT License](LICENSE).
* **DataMeet Municipal Spatial Data** (`scripts/gis/vendor/datameet/`): **CC BY 4.0** ([ATTRIBUTION.md](scripts/gis/vendor/datameet/ATTRIBUTION.md)).
* **OpenStreetMap / Overpass Boundaries** (`backend/data/municipal/`): **ODbL 1.0**.
* **ONNX Privacy Models** (`backend/data/models/`): **MIT License** ([ATTRIBUTION.md](backend/data/models/ATTRIBUTION.md)).
