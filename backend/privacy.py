"""
Privacy and Anonymization Module for Civic Garbage Reporting System.

This module provides CPU-based image and video frame anonymization for personally
identifiable information (PII), specifically human faces and vehicle license plates.
It leverages OpenCV's pre-trained Haar Cascades and NumPy to detect PII regions and
apply a heavy Gaussian blur (kernel size 51x51) directly over bounding boxes before
storing or transmitting civic reports.

Execution is strictly CPU-bound with no external network calls or GPU dependencies.
"""

from __future__ import annotations

import logging
import os
import struct
from pathlib import Path
from typing import Any, List, Optional, Tuple
import cv2
import numpy as np

from backend.env_loader import env_bool

logger = logging.getLogger("civic.privacy")


class PrivacyAnonymizationError(RuntimeError):
    """Raised when PII detectors fail to initialize under fail-closed policy."""


def is_privacy_fail_closed() -> bool:
    """Whether detector initialization errors abort processing instead of passing raw images."""
    return env_bool("PRIVACY_FAIL_CLOSED", True)

# Enforce strictly CPU execution by disabling OpenCL GPU offloading
cv2.ocl.setUseOpenCL(False)

FACE_CASCADE_FILENAME = "haarcascade_frontalface_default.xml"
PLATE_CASCADE_FILENAME = "haarcascade_russian_plate_number.xml"
YUNET_MODEL_FILENAME = "face_detection_yunet_2023mar.onnx"
PLATE_ONNX_FILENAME = "yolo-v9-t-384-license-plates-end2end.onnx"

PLATE_ONNX_INPUT_SIZE = 384
PLATE_ONNX_CONF_THRESHOLD = 0.35
YUNET_SCORE_THRESHOLD = 0.60
YUNET_NMS_THRESHOLD = 0.30
DEFAULT_BOX_PAD_RATIO = 0.12

# Cached CascadeClassifier and ONNX detector instances
_face_cascade: cv2.CascadeClassifier | None = None
_plate_cascade: cv2.CascadeClassifier | None = None
_yunet_detector: Any = None
_plate_onnx_session: Any = None


def get_cascade_path(filename: str) -> str:
    """
    Resolve the filesystem path for a built-in OpenCV Haar Cascade XML file.

    Args:
        filename: Name of the Haar cascade XML file.

    Returns:
        Absolute filesystem path to the XML file.

    Raises:
        FileNotFoundError: If the cascade file cannot be located.
    """
    # 1. Primary location: Bundled package data directory (guaranteed cross-platform on Linux/Render/Docker)
    backend_dir = Path(__file__).resolve().parent
    search_dirs = [
        backend_dir / "data" / "cascades",
        backend_dir / "data",
        backend_dir,
        Path.cwd() / "backend" / "data" / "cascades",
        Path.cwd() / "backend" / "data",
        Path.cwd(),
    ]
    for directory in search_dirs:
        candidate = directory / filename
        if candidate.is_file():
            return str(candidate.resolve())

    # 2. Secondary fallback: OpenCV system/wheel bundled data directory
    if hasattr(cv2, "data") and hasattr(cv2.data, "haarcascades") and cv2.data.haarcascades:
        cascade_path = os.path.join(cv2.data.haarcascades, filename)
        if os.path.isfile(cascade_path):
            return os.path.abspath(cascade_path)

    raise FileNotFoundError(
        f"Haar cascade XML file '{filename}' could not be located in bundled directories "
        f"or cv2.data.haarcascades."
    )


def _get_cascade_classifier_class():
    """Retrieve the CascadeClassifier class from cv2 or cv2.objdetect."""
    cls = getattr(cv2, "CascadeClassifier", None)
    if cls is not None:
        return cls
    try:
        import importlib
        objdetect_mod = importlib.import_module("cv2.objdetect")
        return getattr(objdetect_mod, "CascadeClassifier", None)
    except Exception:
        return None


def load_cascades() -> tuple[Any, Any]:
    """
    Load and cache Haar Cascade classifiers for face and license plate detection.

    Returns:
        Tuple of (face_cascade, plate_cascade).

    Raises:
        AttributeError: If CascadeClassifier is not available in OpenCV.
        FileNotFoundError: If cascade XML files are missing.
        RuntimeError: If cascade classifiers fail to initialize.
    """
    global _face_cascade, _plate_cascade

    cascade_class = _get_cascade_classifier_class()
    if cascade_class is None:
        raise AttributeError("OpenCV build does not expose CascadeClassifier.")

    if _face_cascade is None or _face_cascade.empty():
        face_path = get_cascade_path(FACE_CASCADE_FILENAME)
        classifier = cascade_class(face_path)
        if classifier.empty():
            raise RuntimeError(f"Failed to load Haar cascade from '{face_path}'.")
        _face_cascade = classifier

    if _plate_cascade is None or _plate_cascade.empty():
        plate_path = get_cascade_path(PLATE_CASCADE_FILENAME)
        classifier = cascade_class(plate_path)
        if classifier.empty():
            raise RuntimeError(f"Failed to load Haar cascade from '{plate_path}'.")
        _plate_cascade = classifier

    return _face_cascade, _plate_cascade


def get_model_path(filename: str) -> str:
    """Resolve the filesystem path for a bundled ONNX privacy model."""
    backend_dir = Path(__file__).resolve().parent
    search_dirs = [
        backend_dir / "data" / "models",
        backend_dir / "data",
        Path.cwd() / "backend" / "data" / "models",
        Path.cwd() / "backend" / "data",
    ]
    for directory in search_dirs:
        candidate = directory / filename
        if candidate.is_file():
            return str(candidate.resolve())

    raise FileNotFoundError(
        f"ONNX model '{filename}' could not be located in bundled directories."
    )


def load_onnx_detectors() -> tuple[Any, Any]:
    """
    Load and cache CPU-only ONNX detectors (YuNet face + YOLOv9-T plate).

    Returns:
        Tuple of (yunet_detector, plate_onnx_session).
    """
    global _yunet_detector, _plate_onnx_session

    if _yunet_detector is None:
        face_yn_cls = getattr(cv2, "FaceDetectorYN", None)
        if face_yn_cls is None:
            raise AttributeError("OpenCV build does not expose FaceDetectorYN.")
        yunet_path = get_model_path(YUNET_MODEL_FILENAME)
        _yunet_detector = face_yn_cls.create(
            yunet_path,
            "",
            (320, 320),
            YUNET_SCORE_THRESHOLD,
            YUNET_NMS_THRESHOLD,
            5000,
        )

    if _plate_onnx_session is None:
        import onnxruntime as ort

        plate_path = get_model_path(PLATE_ONNX_FILENAME)
        opts = ort.SessionOptions()
        opts.log_severity_level = 3
        _plate_onnx_session = ort.InferenceSession(
            plate_path,
            sess_options=opts,
            providers=["CPUExecutionProvider"],
        )

    return _yunet_detector, _plate_onnx_session


def _letterbox_bgr(
    image: np.ndarray,
    target_size: int = PLATE_ONNX_INPUT_SIZE,
) -> tuple[np.ndarray, float, float, float]:
    """Resize BGR image preserving aspect ratio onto a target_size x target_size canvas."""
    h, w = image.shape[:2]
    scale = min(target_size / float(w), target_size / float(h))
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    resized = cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((target_size, target_size, 3), 114, dtype=np.uint8)
    pad_x = (target_size - new_w) / 2.0
    pad_y = (target_size - new_h) / 2.0
    x0 = int(round(pad_x))
    y0 = int(round(pad_y))
    canvas[y0 : y0 + new_h, x0 : x0 + new_w] = resized
    return canvas, scale, float(x0), float(y0)


def detect_onnx_pii_regions(bgr_frame: np.ndarray) -> list[tuple[int, int, int, int]]:
    """
    Detect faces (YuNet ONNX) and license plates (YOLOv9-T ONNX) on a BGR frame.
    """
    if bgr_frame is None or bgr_frame.size == 0:
        return []

    try:
        yunet, plate_sess = load_onnx_detectors()
    except Exception as exc:
        if is_privacy_fail_closed():
            raise PrivacyAnonymizationError(
                f"ONNX PII detectors could not be loaded under fail-closed policy: {exc}"
            ) from exc
        logger.warning("ONNX PII detectors unavailable (%s). Skipping ONNX pass.", exc)
        return []

    boxes: list[tuple[int, int, int, int]] = []
    h, w = bgr_frame.shape[:2]

    # 1. YuNet face detection (scale down large inputs to keep inference fast)
    max_dim = 1280
    scale_yn = 1.0
    yn_input = bgr_frame
    if max(h, w) > max_dim:
        scale_yn = max_dim / float(max(h, w))
        yn_input = cv2.resize(
            bgr_frame,
            (max(1, int(round(w * scale_yn))), max(1, int(round(h * scale_yn)))),
            interpolation=cv2.INTER_AREA,
        )
    yn_h, yn_w = yn_input.shape[:2]
    yunet.setInputSize((yn_w, yn_h))
    _, faces = yunet.detect(yn_input)
    if faces is not None and len(faces) > 0:
        inv_scale = 1.0 / scale_yn
        for face in faces:
            fx, fy, fw, fh = face[:4]
            if fw > 0 and fh > 0:
                boxes.append((
                    int(round(fx * inv_scale)),
                    int(round(fy * inv_scale)),
                    int(round(fw * inv_scale)),
                    int(round(fh * inv_scale)),
                ))

    # 2. YOLOv9-T license plate detection (aspect-ratio-preserving letterbox)
    canvas, lb_scale, pad_x, pad_y = _letterbox_bgr(bgr_frame, PLATE_ONNX_INPUT_SIZE)
    rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB).astype(np.float32) / 255.0
    inp = np.transpose(rgb, (2, 0, 1))[None, ...]
    input_name = plate_sess.get_inputs()[0].name
    outputs = plate_sess.run(None, {input_name: inp})
    detections = outputs[0] if outputs else None
    if detections is not None and len(detections) > 0:
        for row in detections:
            # end2end format: [batch_id, x1, y1, x2, y2, class_id, confidence]
            if len(row) < 7:
                continue
            conf = float(row[6])
            if conf < PLATE_ONNX_CONF_THRESHOLD:
                continue
            x1 = (float(row[1]) - pad_x) / lb_scale
            y1 = (float(row[2]) - pad_y) / lb_scale
            x2 = (float(row[3]) - pad_x) / lb_scale
            y2 = (float(row[4]) - pad_y) / lb_scale
            bw = int(round(x2 - x1))
            bh = int(round(y2 - y1))
            if bw > 2 and bh > 2:
                boxes.append((int(round(x1)), int(round(y1)), bw, bh))

    return boxes


def pad_bounding_box(
    x: int,
    y: int,
    w: int,
    h: int,
    frame_width: int,
    frame_height: int,
    pad_ratio: float = DEFAULT_BOX_PAD_RATIO,
) -> tuple[int, int, int, int]:
    """Expand a bounding box by pad_ratio (min 4 px) and clamp within frame bounds."""
    pad_x = max(4, int(round(w * pad_ratio)))
    pad_y = max(4, int(round(h * pad_ratio)))
    x1 = max(0, x - pad_x)
    y1 = max(0, y - pad_y)
    x2 = min(frame_width, x + w + pad_x)
    y2 = min(frame_height, y + h + pad_y)
    return x1, y1, x2, y2


def detect_pii_regions(
    gray_frame: np.ndarray,
    face_scale_factor: float = 1.1,
    face_min_neighbors: int = 5,
    face_min_size: tuple[int, int] = (30, 30),
    plate_scale_factor: float = 1.1,
    plate_min_neighbors: int = 4,
    plate_min_size: tuple[int, int] = (30, 15),
) -> list[tuple[int, int, int, int]]:
    """
    Detect bounding boxes for faces and license plates in a single grayscale frame.

    Args:
        gray_frame: Grayscale 2D numpy array representing the image.
        face_scale_factor: Scale factor parameter for face detection.
        face_min_neighbors: Minimum neighbors parameter for face detection.
        face_min_size: Minimum bounding box size for faces (width, height).
        plate_scale_factor: Scale factor parameter for plate detection.
        plate_min_neighbors: Minimum neighbors parameter for plate detection.
        plate_min_size: Minimum bounding box size for license plates.

    Returns:
        List of bounding box tuples: [(x, y, w, h), ...]
    """
    try:
        face_cascade, plate_cascade = load_cascades()
    except Exception as exc:
        if is_privacy_fail_closed():
            raise PrivacyAnonymizationError(
                f"PII cascades could not be loaded under fail-closed policy: {exc}"
            ) from exc
        logger.warning(
            "PII cascades could not be loaded (%s). Proceeding with zero detected regions.",
            exc,
        )
        return []

    boxes: list[tuple[int, int, int, int]] = []

    # Detect human faces
    faces = face_cascade.detectMultiScale(
        gray_frame,
        scaleFactor=face_scale_factor,
        minNeighbors=face_min_neighbors,
        minSize=face_min_size,
        flags=cv2.CASCADE_SCALE_IMAGE,
    )
    if len(faces) > 0:
        for (x, y, w, h) in faces:
            boxes.append((int(x), int(y), int(w), int(h)))

    # Detect vehicle license plates
    plates = plate_cascade.detectMultiScale(
        gray_frame,
        scaleFactor=plate_scale_factor,
        minNeighbors=plate_min_neighbors,
        minSize=plate_min_size,
        flags=cv2.CASCADE_SCALE_IMAGE,
    )
    if len(plates) > 0:
        for (x, y, w, h) in plates:
            boxes.append((int(x), int(y), int(w), int(h)))

    return boxes


def anonymize_frame(
    frame: np.ndarray,
    kernel_size: tuple[int, int] = (51, 51),
) -> tuple[np.ndarray, bool]:
    """
    Anonymize personally identifiable information (PII) in an OpenCV image or video frame.

    Runs multi-scale detection for faces and license plates on CPU and applies a
    heavy Gaussian blur directly over the detected bounding box regions.

    Args:
        frame: BGR or Grayscale numpy image array.
        kernel_size: Kernel dimensions for Gaussian blur (must be positive and odd).

    Returns:
        tuple[np.ndarray, bool]: (anonymized_frame, pii_detected)
    """
    if frame is None or not isinstance(frame, np.ndarray) or frame.size == 0:
        raise ValueError("Invalid frame: input must be a non-empty numpy array.")

    output_frame = frame.copy()

    # Convert to grayscale for Haar cascade fallback & BGR for ONNX detectors
    if len(frame.shape) == 2:
        gray = frame
        bgr = cv2.cvtColor(frame, cv2.COLOR_GRAY2BGR)
    elif len(frame.shape) == 3 and frame.shape[2] >= 3:
        bgr = frame[:, :, :3]
        gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    else:
        raise ValueError(f"Unsupported frame dimensions: {frame.shape}")

    onnx_boxes = detect_onnx_pii_regions(bgr)
    haar_boxes = detect_pii_regions(gray)
    boxes = onnx_boxes + haar_boxes
    pii_detected = len(boxes) > 0

    frame_height, frame_width = output_frame.shape[:2]

    for (x, y, w, h) in boxes:
        x1, y1, x2, y2 = pad_bounding_box(
            x, y, w, h, frame_width=frame_width, frame_height=frame_height
        )

        if x2 <= x1 or y2 <= y1:
            continue

        roi = output_frame[y1:y2, x1:x2]
        blurred_roi = cv2.GaussianBlur(roi, kernel_size, 0)
        output_frame[y1:y2, x1:x2] = blurred_roi

    return output_frame, pii_detected


def extract_exif_orientation(image_bytes: bytes) -> int:
    """
    Parse the EXIF Orientation tag (1..8) from raw JPEG bytes without external deps.

    Returns 1 (upright/default) when no valid EXIF orientation tag is found.
    """
    if len(image_bytes) < 12 or not image_bytes.startswith(b"\xff\xd8"):
        return 1

    pos = 2
    length = len(image_bytes)
    while pos + 4 <= length:
        if image_bytes[pos] != 0xFF:
            break
        marker = image_bytes[pos + 1]
        if marker in (0xD8, 0xD9):
            pos += 2
            continue
        if marker == 0xDA:  # Start of Scan (image data begins)
            break
        seg_len = struct.unpack(">H", image_bytes[pos + 2 : pos + 4])[0]
        if seg_len < 2 or pos + 2 + seg_len > length:
            break
        if marker == 0xE1:  # APP1
            seg = image_bytes[pos + 4 : pos + 2 + seg_len]
            if seg.startswith(b"Exif\x00\x00"):
                orientation = _parse_tiff_orientation(seg[6:])
                if 1 <= orientation <= 8:
                    return orientation
        pos += 2 + seg_len
    return 1


def _parse_tiff_orientation(tiff: bytes) -> int:
    """Extract tag 0x0112 (Orientation) from a TIFF header inside EXIF APP1."""
    if len(tiff) < 8:
        return 1
    byte_order = tiff[:2]
    if byte_order == b"II":
        endian = "<"
    elif byte_order == b"MM":
        endian = ">"
    else:
        return 1

    magic, ifd_offset = struct.unpack(f"{endian}HI", tiff[2:8])
    if magic != 42 or ifd_offset + 2 > len(tiff):
        return 1

    num_entries = struct.unpack(f"{endian}H", tiff[ifd_offset : ifd_offset + 2])[0]
    entry_start = ifd_offset + 2
    for i in range(num_entries):
        off = entry_start + i * 12
        if off + 12 > len(tiff):
            break
        tag, field_type, count, val_bytes = struct.unpack(f"{endian}HHII", tiff[off : off + 12])
        if tag == 0x0112 and field_type == 3 and count >= 1:
            # SHORT value is left-aligned in the 4-byte value/offset field.
            return struct.unpack(f"{endian}H", tiff[off + 8 : off + 10])[0]
    return 1


def apply_exif_orientation(image: np.ndarray, orientation: int) -> np.ndarray:
    """Transform decoded pixels according to EXIF Orientation (1..8)."""
    if orientation == 2:
        return cv2.flip(image, 1)
    if orientation == 3:
        return cv2.rotate(image, cv2.ROTATE_180)
    if orientation == 4:
        return cv2.flip(image, 0)
    if orientation == 5:
        return cv2.flip(cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE), 1)
    if orientation == 6:
        return cv2.rotate(image, cv2.ROTATE_90_CLOCKWISE)
    if orientation == 7:
        return cv2.flip(cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE), 1)
    if orientation == 8:
        return cv2.rotate(image, cv2.ROTATE_90_COUNTERCLOCKWISE)
    return image


DEFAULT_MAX_IMAGE_EDGE_PX = 1600


def get_max_image_edge_px() -> int:
    """Return the configured maximum image longest edge in pixels."""
    raw = os.getenv("MAX_IMAGE_EDGE_PX", "").strip()
    if not raw:
        return DEFAULT_MAX_IMAGE_EDGE_PX
    try:
        return max(256, int(raw))
    except ValueError:
        return DEFAULT_MAX_IMAGE_EDGE_PX


def downscale_if_oversized(image: np.ndarray, max_edge: Optional[int] = None) -> np.ndarray:
    """Resize image preserving aspect ratio when its longest edge exceeds max_edge."""
    cap = get_max_image_edge_px() if max_edge is None else max(256, int(max_edge))
    h, w = image.shape[:2]
    longest = max(h, w)
    if longest <= cap:
        return image
    scale = cap / float(longest)
    new_w = max(1, int(round(w * scale)))
    new_h = max(1, int(round(h * scale)))
    return cv2.resize(image, (new_w, new_h), interpolation=cv2.INTER_AREA)


def blur_pii_in_image(image_bytes: bytes) -> tuple[bytes, bool]:
    """
    Decode an image from raw bytes, normalize EXIF orientation deterministically,
    cap oversized resolution, detect PII (faces and license plates), apply a heavy
    Gaussian blur over the bounding boxes, and re-encode to EXIF-stripped JPEG bytes.
    """
    if not image_bytes or not isinstance(image_bytes, (bytes, bytearray)):
        raise ValueError("image_bytes must be non-empty bytes.")

    orientation = extract_exif_orientation(bytes(image_bytes))
    np_buffer = np.frombuffer(image_bytes, dtype=np.uint8)
    decode_flags = cv2.IMREAD_COLOR | getattr(cv2, "IMREAD_IGNORE_ORIENTATION", 0)
    image = cv2.imdecode(np_buffer, decode_flags)

    if image is None:
        raise ValueError("Failed to decode image from provided bytes.")

    if hasattr(cv2, "IMREAD_IGNORE_ORIENTATION"):
        image = apply_exif_orientation(image, orientation)

    image = downscale_if_oversized(image)
    blurred_image, pii_detected = anonymize_frame(image, kernel_size=(51, 51))

    # Re-encode to JPEG bytes with quality 85 (strips EXIF GPS/device metadata)
    encode_params = [int(cv2.IMWRITE_JPEG_QUALITY), 85]
    success, encoded_buffer = cv2.imencode(".jpg", blurred_image, encode_params)

    if not success or encoded_buffer is None:
        raise RuntimeError("Failed to re-encode anonymized image to JPEG format.")

    return encoded_buffer.tobytes(), pii_detected
