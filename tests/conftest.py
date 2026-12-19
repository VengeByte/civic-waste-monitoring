import platform
import sys

# Work around Windows Python 3.14 alpha platform._wmi_query crash in Shapely/pytest
if sys.platform == "win32" and sys.version_info >= (3, 14):
    _uname_cls = getattr(platform, "uname_result", None)
    if _uname_cls is not None:
        platform.uname = lambda: _uname_cls("Windows", "localhost", "10", "10.0.22631", "AMD64")
    elif hasattr(platform, "_uname_result"):
        platform.uname = lambda: platform._uname_result(("Windows", "localhost", "10", "10.0.22631", "AMD64"))
    platform.system = lambda: "Windows"
    platform.win32_ver = lambda *args, **kwargs: ("10", "10.0.22631", "SP0", "Multiprocessor Free")

import pytest

from backend.authority_router import NOMINATIM_CACHE
from backend.circuit_breaker import CIRCUIT_BREAKER
from backend.provider_check import clear_health_cache
from backend.rate_limiter import RATE_LIMITER
from backend.vlm_metrics import VLM_METRICS


@pytest.fixture(autouse=True)
def _reset_vlm_globals():
    """Prevent circuit-breaker, rate-limiter, cache, and metric state leaking between tests."""
    CIRCUIT_BREAKER.reset()
    VLM_METRICS.reset()
    RATE_LIMITER.clear()
    NOMINATIM_CACHE.clear()
    clear_health_cache()
    yield
    CIRCUIT_BREAKER.reset()
    VLM_METRICS.reset()
    RATE_LIMITER.clear()
    NOMINATIM_CACHE.clear()
    clear_health_cache()
