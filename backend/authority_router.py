"""
Municipal Authority Routing and Spatial Deduplication Engine.

This module provides geographic authority resolution for municipal civic reporting:
1. Performs asynchronous reverse geocoding via OpenStreetMap Nominatim.
2. Evaluates point-in-polygon containment using Shapely against municipal ward GeoJSON boundaries.
3. Routes reports to designated sanitary inspectors, medical officers of health (MOH), and commissioners.
4. Provides spatial deduplication using the Haversine formula to detect duplicate incidents within 30 meters.
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import httpx
from shapely.geometry import Point, shape

from backend.env_loader import load_env_file
from backend.municipal_directory import get_municipal_directory
from backend.state_authority_router import get_state_authority_resolver
from backend.storage import SQLiteConnectionManager, resolve_state_db_path

# Configure logger
logger = logging.getLogger("backend.authority_router")
if not logger.handlers:
    handler = logging.StreamHandler()
    formatter = logging.Formatter("[%(asctime)s] [%(levelname)s] [authority_router]: %(message)s")
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

# Default paths and API constants
DEFAULT_GEOJSON_PATH = Path(__file__).resolve().parent / "data" / "ward_directory.geojson"
NOMINATIM_REVERSE_URL = "https://nominatim.openstreetmap.org/reverse"
NOMINATIM_USER_AGENT = "GarbageCivicMonitor/2.0"
NOMINATIM_TIMEOUT_SECONDS = 5.0
DEFAULT_NOMINATIM_CACHE_TTL_SECONDS = 7 * 24 * 60 * 60
DEFAULT_NOMINATIM_MIN_INTERVAL_SECONDS = 1.0


def _nominatim_cache_ttl() -> float:
    raw = os.getenv("NOMINATIM_CACHE_TTL_SECONDS", "").strip()
    if not raw:
        return float(DEFAULT_NOMINATIM_CACHE_TTL_SECONDS)
    try:
        return max(60.0, float(raw))
    except ValueError:
        return float(DEFAULT_NOMINATIM_CACHE_TTL_SECONDS)


def _nominatim_min_interval() -> float:
    raw = os.getenv("NOMINATIM_MIN_INTERVAL_SECONDS", "").strip()
    if not raw:
        return DEFAULT_NOMINATIM_MIN_INTERVAL_SECONDS
    try:
        return max(0.0, float(raw))
    except ValueError:
        return DEFAULT_NOMINATIM_MIN_INTERVAL_SECONDS


class NominatimCache:
    """SQLite-backed spatial reverse-geocode cache keyed on ~11m coordinate grid."""

    def __init__(
        self,
        db_path: Optional[Path | str] = ":memory:",
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._mem: dict[str, tuple[str, dict[str, Any], float]] = {}
        self._db = SQLiteConnectionManager(resolve_state_db_path(db_path))

    @staticmethod
    def make_key(lat: float, lon: float) -> str:
        return f"{round(float(lat), 4):.4f},{round(float(lon), 4):.4f}"

    def get(self, lat: float, lon: float) -> Optional[tuple[str, dict[str, Any]]]:
        key = self.make_key(lat, lon)
        now = self._clock()
        with self._lock:
            entry = self._mem.get(key)
            if entry is not None:
                display_name, addr_dict, expires_at = entry
                if expires_at > now:
                    return display_name, dict(addr_dict)
                del self._mem[key]

            conn = self._db.connect()
            try:
                row = conn.execute(
                    "SELECT display_name, address_json, expires_at FROM nominatim_cache WHERE cache_key = ?",
                    (key,),
                ).fetchone()
                if row is None:
                    return None
                if float(row["expires_at"]) <= now:
                    conn.execute("DELETE FROM nominatim_cache WHERE cache_key = ?", (key,))
                    conn.commit()
                    return None
                addr_dict = json.loads(row["address_json"])
                self._mem[key] = (row["display_name"], addr_dict, float(row["expires_at"]))
                return row["display_name"], dict(addr_dict)
            finally:
                self._db.close_if_owned(conn)

    def put(
        self,
        lat: float,
        lon: float,
        display_name: str,
        address_dict: dict[str, Any],
        ttl_seconds: Optional[float] = None,
    ) -> None:
        key = self.make_key(lat, lon)
        ttl = ttl_seconds if ttl_seconds is not None else _nominatim_cache_ttl()
        expires_at = self._clock() + max(60.0, float(ttl))
        with self._lock:
            self._mem[key] = (display_name, dict(address_dict), expires_at)
            conn = self._db.connect()
            try:
                conn.execute(
                    """
                    INSERT OR REPLACE INTO nominatim_cache (cache_key, display_name, address_json, expires_at)
                    VALUES (?, ?, ?, ?)
                    """,
                    (key, display_name, json.dumps(address_dict), expires_at),
                )
                conn.commit()
            finally:
                self._db.close_if_owned(conn)

    def clear(self) -> None:
        with self._lock:
            self._mem.clear()
            conn = self._db.connect()
            try:
                conn.execute("DELETE FROM nominatim_cache")
                conn.commit()
            finally:
                self._db.close_if_owned(conn)


NOMINATIM_CACHE = NominatimCache(db_path=resolve_state_db_path())
_nominatim_rate_lock: Optional[asyncio.Lock] = None
_last_nominatim_request_at: float = 0.0


async def _wait_nominatim_rate_limit(min_interval: Optional[float] = None) -> None:
    """Enforce >= min_interval seconds between uncached live Nominatim requests."""
    global _nominatim_rate_lock, _last_nominatim_request_at
    interval = _nominatim_min_interval() if min_interval is None else max(0.0, float(min_interval))
    if interval <= 0.0:
        return
    if _nominatim_rate_lock is None:
        _nominatim_rate_lock = asyncio.Lock()
    async with _nominatim_rate_lock:
        now = time.monotonic()
        elapsed = now - _last_nominatim_request_at
        if _last_nominatim_request_at > 0.0 and elapsed < interval:
            await asyncio.sleep(interval - elapsed)
        _last_nominatim_request_at = time.monotonic()

# Central fallback authority when report coordinates fall outside all covered municipalities.
# Kept neutral (empty) by default unless the deployment sets CENTRAL_GRIEVANCE_EMAIL.
CENTRAL_GRIEVANCE_EMAIL_DEFAULT = ""
CENTRAL_GRIEVANCE_PORTAL = "https://pgportal.gov.in"


def central_grievance_email() -> str:
    """Resolve the central fallback email, allowing a deployment override."""
    load_env_file()
    return os.getenv("CENTRAL_GRIEVANCE_EMAIL", CENTRAL_GRIEVANCE_EMAIL_DEFAULT).strip()


CENTRAL_FALLBACK_AUTHORITY: dict[str, Any] = {
    "municipality_name": "Municipal Grievance Cell (Central)",
    "ward_number": "Unmapped",
    "ward_name": "Central Grievance Zone",
    "sanitary_inspector_email": "",
    "moh_email": "",
    "commissioner_email": "",
    "website": CENTRAL_GRIEVANCE_PORTAL,
    "helpline": "",
    "ward_matched": False,
}

# In-memory cached ward boundaries: list of (shapely_geometry, properties_dict)
_cached_wards: Optional[List[Tuple[Any, Dict[str, Any]]]] = None


def load_ward_directory(geojson_path: Optional[Path | str] = None) -> List[Tuple[Any, Dict[str, Any]]]:
    """
    Load and parse municipal ward polygons from a GeoJSON FeatureCollection.

    Args:
        geojson_path: Optional path to GeoJSON file. Defaults to backend/data/ward_directory.geojson.

    Returns:
        List of tuples: [(shapely_geometry, properties_dict), ...]

    Raises:
        FileNotFoundError: If the specified GeoJSON file does not exist.
        ValueError: If GeoJSON structure is invalid.
    """
    global _cached_wards

    path = Path(geojson_path) if geojson_path else DEFAULT_GEOJSON_PATH
    if not path.is_file():
        raise FileNotFoundError(f"Ward directory GeoJSON file not found at: {path}")

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    if data.get("type") != "FeatureCollection" or "features" not in data:
        raise ValueError("Invalid GeoJSON: Expected FeatureCollection with 'features' list.")

    wards: list[tuple[Any, dict[str, Any]]] = []
    for feature in data["features"]:
        geom = shape(feature["geometry"])
        props = feature.get("properties", {})
        wards.append((geom, props))

    _cached_wards = wards
    logger.info("Loaded %d municipal ward polygons from %s", len(wards), path.name)
    return _cached_wards


def get_cached_wards() -> List[Tuple[Any, Dict[str, Any]]]:
    """Retrieve preloaded ward polygons or load from default path."""
    global _cached_wards
    if _cached_wards is None:
        _cached_wards = load_ward_directory()
    return _cached_wards


async def lookup_address_details(
    lat: float,
    lon: float,
    client: Optional[httpx.AsyncClient] = None,
    timeout: float = NOMINATIM_TIMEOUT_SECONDS,
    use_cache: bool = True,
    min_interval: Optional[float] = None,
) -> tuple[str, dict[str, Any]]:
    """
    Asynchronously query OpenStreetMap Nominatim for reverse geocoded address and detailed metadata.
    Uses a spatial grid cache (~11m) and enforces rate spacing on live requests.
    """
    if use_cache:
        cached = NOMINATIM_CACHE.get(lat, lon)
        if cached is not None:
            return cached

    fallback_address = f"Lat: {lat:.6f}, Lon: {lon:.6f}"
    url = f"{NOMINATIM_REVERSE_URL}?format=json&lat={lat}&lon={lon}&zoom=18&addressdetails=1"
    user_agent = os.getenv("NOMINATIM_USER_AGENT", NOMINATIM_USER_AGENT).strip() or NOMINATIM_USER_AGENT
    headers = {"User-Agent": user_agent}

    owns_client = client is None
    http_client = client or httpx.AsyncClient(timeout=timeout)

    try:
        # Respect OSM Nominatim rate policy for live network calls (skip artificial sleep on injected test clients unless requested).
        if owns_client or min_interval is not None:
            await _wait_nominatim_rate_limit(min_interval=min_interval)

        response = await http_client.get(url, headers=headers)
        if response.status_code == 200:
            data = response.json()
            display_name = data.get("display_name")
            addr_dict = data.get("address", {}) if isinstance(data.get("address"), dict) else {}
            if display_name and isinstance(display_name, str):
                cleaned = display_name.strip()
                if use_cache:
                    NOMINATIM_CACHE.put(lat, lon, cleaned, addr_dict)
                return cleaned, addr_dict
            return fallback_address, addr_dict
        else:
            logger.warning(
                "Nominatim reverse lookup returned HTTP %d. Falling back to coordinates.",
                response.status_code,
            )
            return fallback_address, {}
    except Exception as exc:
        logger.warning("Nominatim reverse lookup failed or timed out (%s). Using coordinate fallback.", exc)
        return fallback_address, {}
    finally:
        if owns_client:
            await http_client.aclose()


async def lookup_address(
    lat: float,
    lon: float,
    client: Optional[httpx.AsyncClient] = None,
    timeout: float = NOMINATIM_TIMEOUT_SECONDS,
) -> str:
    """
    Asynchronously query OpenStreetMap Nominatim for human-readable reverse geocoded address.
    Falls back to formatted coordinates if Nominatim fails or times out.
    """
    address, _ = await lookup_address_details(lat=lat, lon=lon, client=client, timeout=timeout)
    return address


_ORIG_LOOKUP_ADDRESS = lookup_address


async def resolve_authority(
    lat: float,
    lon: float,
    client: Optional[httpx.AsyncClient] = None,
    geojson_path: Optional[Path | str] = None,
) -> dict[str, Any]:
    """
    Resolve municipal authority contacts and human-readable address for given coordinates.

    1. Reverse geocodes coordinates via OpenStreetMap Nominatim with a 5.0s timeout.
    2. Performs point-in-polygon containment against Chandigarh ward polygons.
    3. If no ward matches, checks the 30 covered countrywide municipal polygons.
    4. If no municipal corporation matches, returns the central grievance fallback so the
       complaint is still emailed to the central municipal address.

    Args:
        lat: Latitude (float).
        lon: Longitude (float).
        client: Optional httpx.AsyncClient.
        geojson_path: Optional custom GeoJSON path for ward directory.

    Returns:
        dict: Complete municipal authority details and resolved street address.
    """
    # 1. Reverse address lookup with 5.0s timeout and coordinate fallback.
    # Honor mocked `lookup_address` if patched in tests; otherwise fetch both
    # display_name and structured address_dict in a single Nominatim request.
    if lookup_address is not _ORIG_LOOKUP_ADDRESS:
        resolved_address = await lookup_address(lat=lat, lon=lon, client=client)
        address_dict: dict[str, Any] = {}
    else:
        resolved_address, address_dict = await lookup_address_details(lat=lat, lon=lon, client=client)

    # 2. Point-in-polygon evaluation using Shapely (lon first as per GeoJSON specification)
    point = Point(float(lon), float(lat))
    wards = load_ward_directory(geojson_path) if geojson_path else get_cached_wards()

    matched_properties: Optional[dict[str, Any]] = None
    for geom, props in wards:
        if geom.contains(point):
            matched_properties = props
            break

    # 3. Matched Ward Result
    if matched_properties is not None:
        logger.info(
            "Point (%.5f, %.5f) matched Ward %s (%s).",
            lat,
            lon,
            matched_properties.get("ward_number"),
            matched_properties.get("ward_name"),
        )
        return {
            "municipality_name": matched_properties.get("municipality_name", "Municipal Corporation"),
            "ward_number": matched_properties.get("ward_number", "Unknown"),
            "ward_name": matched_properties.get("ward_name", "Unknown"),
            "sanitary_inspector_email": matched_properties.get("sanitary_inspector_email", ""),
            "moh_email": matched_properties.get("moh_email", ""),
            "commissioner_email": matched_properties.get("commissioner_email", ""),
            "helpline": matched_properties.get("helpline", ""),
            "ward_matched": True,
            "municipal_matched": False,
            "match_type": "ward",
            "routing_tier": 1,
            "needs_manual_review": False,
            "boundary_quality": "ward",
            "confidence": "high",
            "latitude": float(lat),
            "longitude": float(lon),
            "resolved_address": resolved_address,
            "formatted_address": resolved_address,
        }

    # 3b. Countrywide municipal corporation lookup (30 covered polygons)
    municipal_directory = get_municipal_directory()
    municipal_match = municipal_directory.resolve(lat, lon)
    if municipal_match is not None:
        logger.info(
            "Point (%.5f, %.5f) matched municipal corporation %s (%s).",
            lat,
            lon,
            municipal_match.name,
            municipal_match.boundary_quality,
        )
        return municipal_directory.match_to_authority(
            municipal_match,
            lat=lat,
            lon=lon,
            address=resolved_address,
        )

    # 3c. Countrywide State & City Directory Lookup (from scraped ULB directory)
    state_resolver = get_state_authority_resolver()
    state_match = state_resolver.resolve(
        lat=lat,
        lon=lon,
        address_dict=address_dict,
        resolved_address=resolved_address,
    )
    if state_match is not None:
        logger.info(
            "Point (%.5f, %.5f) matched State/City authority %s (%s).",
            lat,
            lon,
            state_match.get("municipality_name"),
            state_match.get("sanitary_inspector_email"),
        )
        return state_match

    # 4. Safe Central Fallback Result (outside all covered polygons)
    logger.info(
        "Point (%.5f, %.5f) outside all covered municipalities. "
        "Assigning central grievance fallback.",
        lat,
        lon,
    )
    return {
        **CENTRAL_FALLBACK_AUTHORITY,
        "sanitary_inspector_email": central_grievance_email(),
        "ward_matched": False,
        "municipal_matched": False,
        "match_type": "central_fallback",
        "routing_tier": 4,
        "needs_manual_review": True,
        "boundary_quality": "fallback",
        "confidence": "low",
        "latitude": float(lat),
        "longitude": float(lon),
        "resolved_address": resolved_address,
        "formatted_address": resolved_address,
    }


def haversine_distance_meters(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    """
    Calculate the great circle distance between two points on the Earth's surface
    in meters using the spherical Haversine formula.

    Args:
        lat1, lon1: Latitude and longitude of point 1 (in degrees).
        lat2, lon2: Latitude and longitude of point 2 (in degrees).

    Returns:
        Distance in meters (float).
    """
    earth_radius_meters = 6371000.0  # Earth's mean radius

    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    delta_phi = math.radians(lat2 - lat1)
    delta_lambda = math.radians(lon2 - lon1)

    a = (
        math.sin(delta_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * (math.sin(delta_lambda / 2.0) ** 2)
    )
    c = 2.0 * math.atan2(math.sqrt(a), math.sqrt(1.0 - a))
    return earth_radius_meters * c


def is_duplicate_incident(
    lat1: float,
    lon1: float,
    lat2: float,
    lon2: float,
    threshold_meters: float = 30.0,
) -> bool:
    """
    Determine if two civic incident reports are spatial duplicates based on
    a proximity threshold in meters (default: 30.0 meters).

    Args:
        lat1, lon1: Coordinates of the first incident.
        lat2, lon2: Coordinates of the second incident.
        threshold_meters: Maximum distance in meters to consider incidents duplicates (default 30.0m).

    Returns:
        bool: True if distance is within threshold_meters, False otherwise.
    """
    distance = haversine_distance_meters(lat1, lon1, lat2, lon2)
    return distance <= threshold_meters
