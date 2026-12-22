# Municipal Boundary Map Builder (`scripts/gis/`)

This folder holds the **offline tools** that collect, clean, and double-check the city boundary shapes used by Civic Waste Reporter.

> **Important:** The live FastAPI web app never imports or runs these scripts. You only run them occasionally on your own machine to regenerate the ready-made map files inside `backend/data/municipal/`.

---

## What It Does in Plain Terms

When a citizen drops a pin on the map, the app needs to know which city corporation that pin falls inside. These scripts:

1. Read the master list of **54 Indian municipal corporations** (`scripts/gis/input/countrywide_municipal_corporation_directory.txt`).
2. Look up each city's outline using **OpenStreetMap** (Nominatim + Overpass), while carefully respecting OpenStreetMap's speed limits.
3. Swap in cleaner, community-drawn maps from **DataMeet** for 11 cities where OpenStreetMap was missing or incomplete.
4. Reject obvious mistakes (like accidentally grabbing an entire state boundary, or a tiny single building).
5. Save the validated maps, contact info, and a quality-assurance report directly into `backend/data/municipal/`.

---

## Setup

Install the optional GIS packages into your project virtual environment:

```powershell
.\.venv\Scripts\python.exe -m pip install -r scripts\gis\requirements-gis.txt
```

---

## How to Run It

### 1. Quick offline check (no internet needed)
Confirms the input directory still parses cleanly into **54 records**:

```powershell
.\.venv\Scripts\python.exe scripts\gis\build_municipal_dataset.py --parse-only
```

### 2. Test on just two cities
Good for checking that everything behaves properly before doing a long run:

```powershell
.\.venv\Scripts\python.exe scripts\gis\build_municipal_dataset.py `
  --limit 2 `
  --user-agent "CivicComplaintRouting/1.0 (YOUR_EMAIL@example.com)"
```

Look over `backend/data/municipal/review_report.csv` and `manifest.json` afterward.

### 3. Build the full dataset
```powershell
.\.venv\Scripts\python.exe scripts\gis\build_municipal_dataset.py `
  --user-agent "CivicComplaintRouting/1.0 (YOUR_EMAIL@example.com)"
```

To keep **only** cities with usable boundary shapes (the 30 cities shipped with the live app), add `--covered-only`:

```powershell
.\.venv\Scripts\python.exe scripts\gis\build_municipal_dataset.py `
  --covered-only `
  --user-agent "CivicComplaintRouting/1.0 (YOUR_EMAIL@example.com)"
```

**Good to know:** Runs are paced just above 1 request per second to be polite to OpenStreetMap, and progress is saved after every city in `.cache/gis/checkpoint.json` (ignored by Git). If your internet drops, just re-run the same command to pick up where you left off. Add `--force-refresh` only if you want to discard cached responses and re-fetch from scratch.

---

## DataMeet Community Overrides (11 Cities)

For 11 cities, OpenStreetMap either lacked a clean municipal corporation outline or only had district/subdistrict borders. In those cases, the script uses verified community GeoJSON files from DataMeet:

* **List of overrides:** [`datameet_sources.json`](datameet_sources.json)
* **Local map files:** [`vendor/datameet/`](vendor/datameet/)
* **Required credit:** [`vendor/datameet/ATTRIBUTION.md`](vendor/datameet/ATTRIBUTION.md)

The pipeline automatically:
* Fixes invalid polygon shapes with `make_valid` (needed for Vadodara).
* Merges individual ward polygons into one clean city outline using `unary_union` (Mumbai, Pune, PCMC, Ahmedabad, Vadodara, Coimbatore).
* Marks each result as `boundary_quality="community"` (`verified_community`) with its CC BY 4.0 credit.

To add another DataMeet city later, place its GeoJSON under `vendor/datameet/`, add an entry to `datameet_sources.json` matching its corporation `id`, and re-run the script.

---

## What Gets Generated (`backend/data/municipal/`)

| File | What's inside |
|---|---|
| `municipal_corporations.json` | Office emails, helplines, websites, aliases, centroids, and `boundary_status` |
| `municipal_boundaries.geojson` | Clean city outline shapes (`geometry: null` when a city isn't covered yet) |
| `review_report.csv` | Spreadsheet-friendly QA checklist flagging any shaky matches |
| `manifest.json` | Audit log of stats, skipped cities, and clean repo-relative `input_file` paths |

*(Raw cached responses and checkpoints stay in `.cache/gis/` and are never committed.)*

---

## Built-In Sanity Checks

Before accepting any city outline, the script checks that it:
* Is a valid, non-empty `Polygon` or `MultiPolygon`.
* Is not a state/district border (`admin_level` 2–6) and is smaller than **3,000 km²**.
* Is larger than **1.5 km²** (filters out tiny ward or building shapes).
* Handles coastal cities safely by picking an interior point if the geometric center falls in the water (flagged for review).
* Never invents fake outlines — missing cities stay honestly recorded as missing.

---

## Current City Coverage & Quality Audit

Out of **54** Indian municipal corporations on the list, **30 currently have usable city polygons** (and all 30 have syntactically validated email addresses):

* **11 `verified_community`** (DataMeet): Mumbai, Pune, PCMC, Ahmedabad, Vadodara, Lucknow, Kanpur, Kochi, Faridabad, Chandigarh, and Coimbatore.
* **2 `verified_osm`** (clean Overpass matches): Jaipur and Bhubaneswar.
* **17 `needs_review`** (flagged in `review_report.csv`): 13 matched through a broader city-name fallback query, plus 4 Overpass matches (Agra, Bhopal, Indore, Gwalior).

The **24 cities without polygons yet** (listed under `manifest.json → excluded_missing`) are: Nashik, Hubli-Dharwad, Warangal, Visakhapatnam, Surat, Rajkot, Ghaziabad, Varanasi, Howrah, Asansol, Gaya, Ludhiana, Amritsar, Gurugram, Thiruvananthapuram, Cuttack, Ranchi, Raipur, Guwahati, Dehradun, Shimla, Srinagar, Jammu, and Puducherry.

### What happens to pins outside those 30 polygons?
They are **never dropped**:
* At runtime, [`backend/municipal_directory.py`](../../backend/municipal_directory.py) passes each city's `boundary_status` and `needs_manual_review` flag straight to the app so citizens see a clear confidence badge and a reminder to verify the email on any `needs_review` city.
* Pins outside all 30 shapes automatically fall through to **Tier 3** ([`backend/state_authority_router.py`](../../backend/state_authority_router.py)), which checks OpenStreetMap's structured address details (`address_dict`), curated city keywords, official state Urban Local Body directorates across all 28 States & 8 UTs, and verified `.gov`/`.nic` CSV CC contacts (with rough GPS bounding boxes as a flagged low-confidence backup).
* Truly unmapped locations land on **Tier 4**, which stays neutral unless `CENTRAL_GRIEVANCE_EMAIL` is set and links to India's official **CPGRAMS** portal (`https://pgportal.gov.in`).

---

## After Running the Script

1. Compare counts in `manifest.json` against `review_report.csv`.
2. Preview `municipal_boundaries.geojson` in QGIS or [geojson.io](https://geojson.io).
3. Double-check major cities (Mumbai, Delhi/NDMC, Bengaluru, Pune/PCMC, Chennai, Kolkata, Hyderabad, Chandigarh) and review any `needs_manual_review` rows.

---

## Data Sources & Attribution

* Boundary shapes come from **OpenStreetMap contributors** (ODbL 1.0) and, for the 11 override cities, the **DataMeet Municipal Spatial Data** project (**CC BY 4.0**).
* Please respect the [Nominatim usage policy](https://operations.osmfoundation.org/policies/nominatim/) and Overpass API guidelines — always include a real contact email in `--user-agent`.

Required DataMeet credit:

> Maps provided by Spatial Data of Municipalities (Maps) Project by DataMeet.  
> Made available under CC BY 4.0.

See [`vendor/datameet/ATTRIBUTION.md`](vendor/datameet/ATTRIBUTION.md) for the full list of vendored files.
