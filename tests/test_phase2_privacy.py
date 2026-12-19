"""
Phase 2 Privacy & Computer Vision Reliability Tests (implemented at equal intervals).

Interval 2A: EXIF orientation normalization and metadata stripping.
"""

from __future__ import annotations

import struct
from pathlib import Path

from unittest.mock import patch

import cv2
import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.main import app
from backend.privacy import (
    PLATE_ONNX_FILENAME,
    PrivacyAnonymizationError,
    YUNET_MODEL_FILENAME,
    apply_exif_orientation,
    blur_pii_in_image,
    detect_onnx_pii_regions,
    detect_pii_regions,
    extract_exif_orientation,
    get_model_path,
    load_onnx_detectors,
    pad_bounding_box,
)
from tests.test_privacy import generate_synthetic_pavement_image


def _inject_exif_orientation(jpeg_bytes: bytes, orientation: int, endian: str = ">") -> bytes:
    """Inject a minimal EXIF APP1 segment containing Orientation + GPS marker."""
    if endian == ">":
        tiff_header = b"MM\x00*" + struct.pack(">I", 8)
    else:
        tiff_header = b"II*\x00" + struct.pack("<I", 8)

    ifd_count = struct.pack(f"{endian}H", 1)
    # Tag 0x0112 (Orientation), type SHORT (3), count 1, value left-aligned
    entry = struct.pack(f"{endian}HHII", 0x0112, 3, 1, 0)[:8] + struct.pack(f"{endian}HH", orientation, 0)
    next_ifd = struct.pack(f"{endian}I", 0)
    exif_payload = b"Exif\x00\x00" + tiff_header + ifd_count + entry + next_ifd
    app1 = b"\xff\xe1" + struct.pack(">H", len(exif_payload) + 2) + exif_payload
    assert jpeg_bytes.startswith(b"\xff\xd8")
    return jpeg_bytes[:2] + app1 + jpeg_bytes[2:]


# ============================================================================
# Interval 2A: EXIF Orientation Normalization & Metadata Stripping
# ============================================================================

@pytest.mark.parametrize("orientation", [1, 3, 6, 8])
@pytest.mark.parametrize("endian", [">", "<"])
def test_2a_extracts_exif_orientation(orientation: int, endian: str):
    canvas = np.zeros((40, 20, 3), dtype=np.uint8)
    ok, buf = cv2.imencode(".jpg", canvas)
    assert ok
    tagged = _inject_exif_orientation(buf.tobytes(), orientation=orientation, endian=endian)
    assert extract_exif_orientation(tagged) == orientation


def test_2a_blur_pii_normalizes_rotated_face_and_strips_exif():
    face_path = Path(__file__).resolve().parent / "sample_face.jpg"
    upright = cv2.imread(str(face_path))
    assert upright is not None

    # Store pixel buffer rotated 90 degrees CCW, tagged with EXIF Orientation 6 (90 CW to restore).
    ccw = cv2.rotate(upright, cv2.ROTATE_90_COUNTERCLOCKWISE)
    ok, buf = cv2.imencode(".jpg", ccw, [int(cv2.IMWRITE_JPEG_QUALITY), 95])
    assert ok
    rotated_with_exif = _inject_exif_orientation(buf.tobytes(), orientation=6)

    out_bytes, pii_found = blur_pii_in_image(rotated_with_exif)

    assert pii_found is True
    # Output must have all EXIF APP1 segments stripped
    assert b"Exif\x00\x00" not in out_bytes
    assert extract_exif_orientation(out_bytes) == 1

    # Output pixel dimensions must match upright orientation
    decoded = cv2.imdecode(np.frombuffer(out_bytes, np.uint8), cv2.IMREAD_COLOR)
    assert decoded is not None
    assert decoded.shape[:2] == upright.shape[:2]


def test_2a_apply_exif_orientation_all_codes():
    img = np.arange(36, dtype=np.uint8).reshape(3, 4, 3)
    assert apply_exif_orientation(img, 1).shape == (3, 4, 3)
    assert apply_exif_orientation(img, 3).shape == (3, 4, 3)
    assert apply_exif_orientation(img, 6).shape == (4, 3, 3)
    assert apply_exif_orientation(img, 8).shape == (4, 3, 3)


# ============================================================================
# Interval 2B: Fail-Closed PII Policy
# ============================================================================

def test_2b_fail_closed_aborts_on_detector_failure_without_calling_vlm(monkeypatch):
    monkeypatch.delenv("PRIVACY_FAIL_CLOSED", raising=False)
    sample = generate_synthetic_pavement_image(width=128, height=128)
    test_client = TestClient(app)

    with patch("backend.privacy.load_cascades", side_effect=RuntimeError("cascade missing")), \
         patch("backend.main.analyze_with_vlm") as mock_vlm:
        response = test_client.post(
            "/api/report",
            files={"file": ("photo.jpg", sample, "image/jpeg")},
            data={"lat": "30.7500", "lon": "76.7700"},
        )

    assert response.status_code == 503
    assert "protect bystander pii" in response.json()["detail"].lower()
    mock_vlm.assert_not_called()


def test_2b_fail_open_opt_out_logs_and_returns_empty_boxes(monkeypatch):
    monkeypatch.setenv("PRIVACY_FAIL_CLOSED", "0")
    gray = np.zeros((100, 100), dtype=np.uint8)

    with patch("backend.privacy.load_cascades", side_effect=RuntimeError("cascade missing")):
        boxes = detect_pii_regions(gray)

    assert boxes == []


def test_2b_detect_pii_raises_anonymization_error_by_default():
    gray = np.zeros((100, 100), dtype=np.uint8)
    with patch("backend.privacy.load_cascades", side_effect=FileNotFoundError("missing xml")):
        with pytest.raises(PrivacyAnonymizationError):
            detect_pii_regions(gray)


# ============================================================================
# Interval 2C: Bundled ONNX Detectors & Padded Redaction
# ============================================================================

def test_2c_onnx_models_resolve_and_load():
    assert Path(get_model_path(YUNET_MODEL_FILENAME)).is_file()
    assert Path(get_model_path(PLATE_ONNX_FILENAME)).is_file()
    yunet, plate_sess = load_onnx_detectors()
    assert yunet is not None
    assert plate_sess is not None


def test_2c_onnx_detects_tilted_face_and_car_plate():
    tests_dir = Path(__file__).resolve().parent
    face_img = cv2.imread(str(tests_dir / "sample_face.jpg"))
    car_img = cv2.imread(str(tests_dir / "sample_car.jpg"))
    assert face_img is not None and car_img is not None

    # Tilt face 25 degrees (angle where frontal Haar typically struggles)
    h, w = face_img.shape[:2]
    mat = cv2.getRotationMatrix2D((w / 2.0, h / 2.0), 25.0, 1.0)
    tilted_face = cv2.warpAffine(face_img, mat, (w, h))

    face_boxes = detect_onnx_pii_regions(tilted_face)
    plate_boxes = detect_onnx_pii_regions(car_img)

    assert len(face_boxes) >= 1, "YuNet ONNX should detect tilted face"
    assert len(plate_boxes) >= 1, "YOLOv9-T ONNX should detect vehicle license plate"


def test_2c_onnx_fail_closed_on_missing_model():
    bgr = np.zeros((100, 100, 3), dtype=np.uint8)
    with patch("backend.privacy.load_onnx_detectors", side_effect=FileNotFoundError("missing onnx")):
        with pytest.raises(PrivacyAnonymizationError):
            detect_onnx_pii_regions(bgr)


def test_2c_pad_bounding_box_expands_and_clamps():
    x1, y1, x2, y2 = pad_bounding_box(100, 100, 100, 50, frame_width=300, frame_height=200, pad_ratio=0.12)
    assert (x1, y1, x2, y2) == (88, 94, 212, 156)

    # Clamped at image borders
    cx1, cy1, cx2, cy2 = pad_bounding_box(2, 2, 40, 40, frame_width=45, frame_height=45, pad_ratio=0.2)
    assert (cx1, cy1, cx2, cy2) == (0, 0, 45, 45)
