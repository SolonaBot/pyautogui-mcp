from __future__ import annotations

import base64
import io
import logging
import os
import platform
import re
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, MutableMapping, Sequence

import pyautogui  # type: ignore[import]
from PIL import Image, UnidentifiedImageError  # type: ignore[import]

try:
    import pyscreeze  # type: ignore[import]
except Exception as e:  # pragma: no cover - optional dependency
    pyscreeze = None  # type: ignore[assignment]
    logger.warning("pyscreeze import failed: %s", e)

logger = logging.getLogger("pyautogui_mcp.actions")
logger.info("Running on platform: %s", platform.platform())

try:
    import pyperclip  # type: ignore[import]
    logger.info("pyperclip imported successfully")
except Exception as e:  # pragma: no cover - optional dependency
    logger.warning(f"pyperclip import failed: {e}")
    pyperclip = None  # type: ignore[assignment]

_DEFAULT_TESSERACT_PATHS = [
    os.getenv("TESSERACT_CMD"),
    str(Path.home() / ".local/tesseract-5.3.3/bin/tesseract"),
    str(Path.home() / ".local/bin/tesseract"),
    "/opt/homebrew/bin/tesseract",
    "/usr/local/bin/tesseract",
    "/opt/local/bin/tesseract",
    "/usr/bin/tesseract",
    "tesseract",
]

_DEFAULT_TESSDATA_PATHS = [
    os.getenv("TESSDATA_PREFIX"),
    str(Path.home() / ".local/share/tessdata"),
    "/opt/homebrew/share/tessdata",
    "/usr/local/share/tessdata",
    "/opt/local/share/tessdata",
    "/usr/share/tesseract-ocr/5/tessdata",
    "/usr/share/tesseract-ocr/4.00/tessdata",
]

_TESSERACT_SEARCH_PATHS = [entry for entry in _DEFAULT_TESSERACT_PATHS if entry]
_TESSDATA_SEARCH_PATHS = [entry for entry in _DEFAULT_TESSDATA_PATHS if entry]


def _resolve_executable(candidate: str | None) -> str | None:
    if not candidate:
        return None
    path = Path(candidate)
    if path.is_file() and os.access(path, os.X_OK):
        return str(path)
    resolved = shutil.which(candidate)
    return resolved if resolved else None


def _resolve_tesseract_cmd() -> str | None:
    attempted: list[str] = []
    for entry in _DEFAULT_TESSERACT_PATHS:
        if entry:
            attempted.append(entry)
        resolved = _resolve_executable(entry)
        if resolved:
            logger.info("Resolved tesseract executable: %s", resolved)
            return resolved
    if attempted:
        logger.warning("Tesseract not found; tried: %s", ", ".join(attempted))
    return None


def _resolve_tessdata_prefix() -> str | None:
    for entry in _DEFAULT_TESSDATA_PATHS:
        if entry and Path(entry).exists():
            logger.info("Resolved tessdata prefix: %s", entry)
            return entry
    if _TESSDATA_SEARCH_PATHS:
        logger.debug("No tessdata prefix found; tried: %s", ", ".join(_TESSDATA_SEARCH_PATHS))
    return None


try:
    import pytesseract  # type: ignore[import]

    if _TESSERACT_SEARCH_PATHS:
        logger.info("Tesseract search order: %s", ", ".join(_TESSERACT_SEARCH_PATHS))

    resolved_cmd = _resolve_tesseract_cmd()
    if resolved_cmd:
        pytesseract.pytesseract.tesseract_cmd = resolved_cmd
        logger.info("Tesseract cmd: %s", resolved_cmd)
        try:
            version_check = subprocess.run(
                [resolved_cmd, "--version"],
                capture_output=True,
                text=True,
                timeout=5,
            )
            first_line = (version_check.stdout or "").splitlines()
            if first_line:
                logger.info("Detected tesseract version: %s", first_line[0].strip())
        except Exception as version_error:  # pragma: no cover - best effort
            logger.debug("Unable to read tesseract version: %s", version_error)
    else:
        logger.warning(
            "Unable to locate tesseract executable automatically; set TESSERACT_CMD to override."
        )

    tessdata_prefix = os.environ.get("TESSDATA_PREFIX")
    if not tessdata_prefix:
        resolved_prefix = _resolve_tessdata_prefix()
        if resolved_prefix:
            os.environ["TESSDATA_PREFIX"] = resolved_prefix
            tessdata_prefix = resolved_prefix
            logger.info("Using TESSDATA_PREFIX=%s", resolved_prefix)

    _TESSERACT_AVAILABLE = bool(resolved_cmd)
    logger.info(
        "pytesseract imported successfully, tesseract available: %s", _TESSERACT_AVAILABLE
    )
except Exception as e:  # pragma: no cover - optional dependency
    logger.warning(f"pytesseract import failed: {e}")
    pytesseract = None  # type: ignore[assignment]
    _TESSERACT_AVAILABLE = False


_LAST_ACTION: dict[str, Any] | None = None
_IMAGE_NOT_FOUND_EXCEPTIONS: tuple[type[BaseException], ...] = ()
_tmp_exc: list[type[BaseException]] = []
if hasattr(pyautogui, "ImageNotFoundException"):
    _tmp_exc.append(pyautogui.ImageNotFoundException)  # type: ignore[arg-type]
if pyscreeze and hasattr(pyscreeze, "ImageNotFoundException"):
    _tmp_exc.append(pyscreeze.ImageNotFoundException)  # type: ignore[arg-type]
_IMAGE_NOT_FOUND_EXCEPTIONS = tuple(_tmp_exc)


def _isoformat_timestamp(timestamp: float | None) -> str | None:
    if timestamp is None:
        return None
    return datetime.fromtimestamp(timestamp, tz=timezone.utc).isoformat()


def _record_last_action(
    action: str,
    point: tuple[int, int] | None = None,
    region: tuple[int, int, int, int] | None = None,
    extra: Mapping[str, Any] | None = None,
) -> None:
    global _LAST_ACTION
    payload: dict[str, Any] = {
        "action": action,
        "timestamp": time.time(),
    }
    if point is not None:
        payload["point"] = {"x": int(point[0]), "y": int(point[1])}
    if region is not None:
        left, top, width, height = region
        payload["region"] = {
            "left": int(left),
            "top": int(top),
            "width": int(width),
            "height": int(height),
        }
    if extra:
        payload["extra"] = dict(extra)
    _LAST_ACTION = payload
    logger.debug("Recorded last action: %s", payload)


def get_last_action() -> Mapping[str, Any] | None:
    return _LAST_ACTION


def _clamp_region(left: int, top: int, width: int, height: int) -> tuple[int, int, int, int]:
    screen = pyautogui.size()
    max_left = max(0, min(left, screen.width - 1))
    max_top = max(0, min(top, screen.height - 1))
    adjusted_width = max(1, min(width, screen.width - max_left))
    adjusted_height = max(1, min(height, screen.height - max_top))
    return max_left, max_top, adjusted_width, adjusted_height


def _region_from_point(
    point: tuple[int, int],
    width: int | None,
    height: int | None,
    padding: int,
) -> tuple[int, int, int, int]:
    if padding < 0:
        raise ValueError("padding must be non-negative")
    w = int(width) if width is not None else padding * 2
    h = int(height) if height is not None else padding * 2
    if w <= 0 or h <= 0:
        raise ValueError("width and height must be positive once calculated")
    cx, cy = point
    left = cx - w // 2
    top = cy - h // 2
    return _clamp_region(left, top, w, h)


def _diagnose_capture_blocker() -> str:
    """Provide a user-friendly hint when macOS blocks screen recording."""
    if platform.system() == "Darwin":
        try:  # pragma: no cover - diagnostic best effort
            import Quartz  # type: ignore[import]

            if Quartz.CGDisplayCreateImage(Quartz.CGMainDisplayID()) is None:
                return (
                    "macOS blocked screen capture (Screen Recording permission missing or no attached display). "
                    "Allow the calling app (e.g. Terminal or python) under Privacy & Security > Screen Recording."
                )
        except Exception as exc:
            logger.debug("Unable to run macOS capture diagnostics: %s", exc)
        return (
            "macOS may be blocking screen capture. Grant Screen Recording permission to the calling app "
            "in Privacy & Security > Screen Recording, then retry."
        )
    return "Verify a display is attached and accessible to this session."


def _take_screenshot(region: tuple[int, int, int, int] | None = None) -> Image.Image:
    """Wrapper around pyautogui.screenshot with clearer diagnostics."""
    try:
        return pyautogui.screenshot(region=region)
    except (UnidentifiedImageError, OSError) as exc:
        hint = _diagnose_capture_blocker()
        message = f"Screen capture failed: {exc}. {hint}"
        logger.error(message)
        raise RuntimeError(message) from exc
    except Exception as exc:  # pragma: no cover - defensive
        hint = _diagnose_capture_blocker()
        message = f"Screen capture failed unexpectedly: {exc}. {hint}"
        logger.error(message)
        raise RuntimeError(message) from exc

# Maintain explicit type hints that map cleanly to JSON responses.
@dataclass
class Region:
    left: int
    top: int
    width: int
    height: int

    @classmethod
    def from_mapping(cls, raw: Mapping[str, int]) -> "Region":
        return cls(
            left=int(raw["left"]),
            top=int(raw["top"]),
            width=int(raw["width"]),
            height=int(raw["height"]),
        )

    def as_tuple(self) -> tuple[int, int, int, int]:
        return self.left, self.top, self.width, self.height

def _ensure_rgb(image: Image.Image) -> Image.Image:
    if image.mode not in ("RGB", "L"):
        return image.convert("RGB")
    return image


def _encode_image(
    image: Image.Image,
    format: str = "JPEG",
    quality: int = 85,
) -> tuple[str, int, int]:
    prepared = _ensure_rgb(image)
    buffer = io.BytesIO()
    fmt = format.upper()
    if fmt == "PNG":
        prepared.save(buffer, format="PNG", optimize=True)
    elif fmt in {"JPG", "JPEG"}:
        prepared.save(buffer, format="JPEG", quality=quality, optimize=True)
    else:
        raise ValueError(f"Unsupported image format: {format}")
    return base64.b64encode(buffer.getvalue()).decode("ascii"), prepared.width, prepared.height


def _perform_ocr(image: Image.Image) -> str:
    if pytesseract is None or not _TESSERACT_AVAILABLE:
        search_hint = ", ".join(_TESSERACT_SEARCH_PATHS) if _TESSERACT_SEARCH_PATHS else "<none>"
        raise RuntimeError(
            "Tesseract OCR executable not found. Install Tesseract (5.3.x is known to work on "
            "macOS 10.15 Intel) and ensure it is on PATH or set TESSERACT_CMD explicitly. "
            f"Search order: {search_hint}."
        )

    prepared = _ensure_rgb(image)
    logger.info("Performing OCR on image size: %dx%d", prepared.width, prepared.height)
    tmp_file: Path | None = None
    output_base: Path | None = None
    txt_file: Path | None = None

    try:
        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        tmp_file = Path(tmp.name)
        tmp.close()
        prepared.save(tmp_file)

        output_base = tmp_file.with_name(tmp_file.name + "_out")
        txt_file = Path(f"{output_base}.txt")

        cmd = [
            pytesseract.pytesseract.tesseract_cmd,
            str(tmp_file),
            str(output_base),
            "txt",
        ]
        env = os.environ.copy()
        if os.environ.get("TESSDATA_PREFIX"):
            env["TESSDATA_PREFIX"] = os.environ["TESSDATA_PREFIX"]
        logger.info("Running tesseract cmd: %s", cmd)
        logger.info("TESSDATA_PREFIX: %s", env.get("TESSDATA_PREFIX"))
        result = subprocess.run(cmd, capture_output=True, env=env, timeout=60)
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace")
            logger.error("Tesseract stderr: %s", stderr)
            raise RuntimeError(f"Tesseract failed: {stderr}")

        with txt_file.open("rb") as handle:
            raw = handle.read()
        text = raw.decode("utf-8", errors="replace")
        logger.info("OCR result length: %d", len(text))
        return text
    except subprocess.TimeoutExpired as exc:
        logger.error("Tesseract timed out after %s seconds", exc.timeout)
        raise RuntimeError("Tesseract timed out while processing OCR.") from exc
    except Exception as exc:
        logger.error("OCR execution failed: %s", exc)
        logger.error(
            "Tesseract cmd: %s", getattr(pytesseract.pytesseract, "tesseract_cmd", "<unknown>")
        )
        logger.error("TESSDATA_PREFIX: %s", os.environ.get("TESSDATA_PREFIX"))
        raise RuntimeError(
            "OCR execution failed: unable to decode Tesseract output. "
            "Verify that the Tesseract binary is correctly installed."
        ) from exc
    finally:
        for candidate in (txt_file, output_base, tmp_file):
            if candidate is None:
                continue
            try:
                if candidate.exists():
                    candidate.unlink()
            except FileNotFoundError:
                continue
            except OSError as cleanup_error:  # pragma: no cover - best effort cleanup
                logger.warning("Failed to remove temporary file %s: %s", candidate, cleanup_error)


def capture_screen(
    region: Mapping[str, int] | None = None,
    mode: str = "image",
    encoding: str = "jpeg",
) -> str:
    active_region = Region.from_mapping(region) if region else None
    screenshot = _take_screenshot(region=active_region.as_tuple() if active_region else None)
    if mode == "text":
        result = _perform_ocr(screenshot)
        _record_last_action(
            "capture_screen",
            region=active_region.as_tuple() if active_region else None,
            extra={"mode": mode},
        )
        return result

    image_format = "PNG" if encoding.lower() == "png" else "JPEG"
    encoded, width, height = _encode_image(screenshot, format=image_format)
    mime = "image/png" if image_format == "PNG" else "image/jpeg"
    _record_last_action(
        "capture_screen",
        region=active_region.as_tuple() if active_region else None,
        extra={"mode": mode, "encoding": encoding.lower(), "width": width, "height": height},
    )
    return f"data:{mime};base64,{encoded}"


def mouse_position() -> MutableMapping[str, int]:
    point = pyautogui.position()
    _record_last_action("mouse_position", point=(point.x, point.y))
    return {"x": point.x, "y": point.y}


def move_mouse(
    x: int,
    y: int,
    duration: float | None = None,
    relative: bool = False,
) -> MutableMapping[str, int | float | bool]:
    duration_value = max(duration or 0.0, 0.0)
    if relative:
        pyautogui.moveRel(x, y, duration=duration_value)
    else:
        pyautogui.moveTo(x, y, duration=duration_value)
    point = pyautogui.position()
    _record_last_action(
        "move_mouse",
        point=(point.x, point.y),
        extra={"relative": relative, "duration": duration_value},
    )
    return {"x": point.x, "y": point.y, "relative": relative, "duration": duration_value}


def click_mouse(
    button: str = "left",
    clicks: int = 1,
    interval: float = 0.0,
    move_to: Mapping[str, int] | None = None,
    duration: float | None = None,
) -> MutableMapping[str, int | float | str]:
    if move_to:
        move_duration = max(duration or 0.0, 0.0)
        current_pos = pyautogui.position()
        target_x = current_pos.x if move_to.get("x") is None else int(move_to["x"])
        target_y = current_pos.y if move_to.get("y") is None else int(move_to["y"])
        if target_x != current_pos.x or target_y != current_pos.y or move_duration > 0.0:
            pyautogui.moveTo(target_x, target_y, duration=move_duration)
    pyautogui.click(button=button, clicks=max(1, int(clicks)), interval=max(interval, 0.0))
    point = pyautogui.position()
    _record_last_action(
        "click_mouse",
        point=(point.x, point.y),
        extra={
            "button": button,
            "clicks": max(1, int(clicks)),
            "interval": max(interval, 0.0),
        },
    )
    return {
        "x": point.x,
        "y": point.y,
        "button": button,
        "clicks": max(1, int(clicks)),
        "interval": max(interval, 0.0),
    }


def scroll_mouse(clicks: int, x: int | None = None, y: int | None = None) -> MutableMapping[str, int]:
    if x is not None or y is not None:
        current_pos = pyautogui.position()
        target_x = current_pos.x if x is None else int(x)
        target_y = current_pos.y if y is None else int(y)
        if target_x != current_pos.x or target_y != current_pos.y:
            pyautogui.moveTo(target_x, target_y)
    pyautogui.scroll(int(clicks))
    point = pyautogui.position()
    _record_last_action(
        "scroll_mouse",
        point=(point.x, point.y),
        extra={"scroll": int(clicks)},
    )
    return {"x": point.x, "y": point.y, "scroll": int(clicks)}


def type_text(text: str, interval: float = 0.0) -> MutableMapping[str, int | float]:
    pyautogui.typewrite(text, interval=max(interval, 0.0))
    _record_last_action(
        "type_text",
        extra={"characters_sent": len(text), "interval": max(interval, 0.0)},
    )
    return {"characters_sent": len(text), "interval": max(interval, 0.0)}


def press_keys(
    keys: Sequence[str],
    mode: str = "hotkey",
    interval: float = 0.0,
) -> MutableMapping[str, str | Sequence[str] | float]:
    if not keys:
        raise ValueError("At least one key is required")

    cleaned_keys = [key.strip() for key in keys if key.strip()]
    if not cleaned_keys:
        raise ValueError("Keys cannot be empty strings")

    if mode == "hotkey":
        pyautogui.hotkey(*cleaned_keys, interval=max(interval, 0.0))
    elif mode == "sequence":
        pyautogui.press(cleaned_keys, interval=max(interval, 0.0))
    else:
        raise ValueError("Unsupported mode; use 'hotkey' or 'sequence'")

    payload = {"keys": cleaned_keys, "mode": mode, "interval": max(interval, 0.0)}
    _record_last_action("press_keys", extra=payload)
    return payload


def locate_element(
    template_base64: str,
    region: Mapping[str, int] | None = None,
    confidence: float | None = None,
    grayscale: bool = False,
) -> MutableMapping[str, object]:
    logger.debug("locate_element called with confidence=%s, grayscale=%s", confidence, grayscale)
    if confidence is not None and not _opencv_available():
        logger.error("confidence parameter requires opencv-python, but cv2 not available")
        raise RuntimeError("confidence parameter requires opencv-python to be installed")

    template_bytes = base64.b64decode(template_base64)
    template_image = Image.open(io.BytesIO(template_bytes))
    logger.debug("Template image loaded, size: %dx%d", template_image.width, template_image.height)

    active_region = Region.from_mapping(region) if region else None
    logger.debug("Searching in region: %s", active_region.as_tuple() if active_region else None)
    try:
        box = pyautogui.locateOnScreen(
            template_image,
            region=active_region.as_tuple() if active_region else None,
            confidence=confidence,
            grayscale=grayscale,
        )
        logger.debug("locateOnScreen returned: %s", box)
    except _IMAGE_NOT_FOUND_EXCEPTIONS as e:
        logger.info("locateOnScreen reported no match (exception): %s", e)
        return {"found": False}
    except Exception as e:
        logger.error("locateOnScreen failed: %s", e)
        raise
    if box is None:
        logger.info("No match found")
        return {"found": False}

    center_point = pyautogui.center(box)
    logger.info("Match found at center: (%d, %d)", center_point.x, center_point.y)
    _record_last_action(
        "locate_element",
        point=(center_point.x, center_point.y),
        region=(box.left, box.top, box.width, box.height),
        extra={"confidence": confidence, "grayscale": grayscale},
    )
    return {
        "found": True,
        "center": {"x": center_point.x, "y": center_point.y},
        "box": {
            "left": box.left,
            "top": box.top,
            "width": box.width,
            "height": box.height,
        },
        "confidence": confidence,
        "grayscale": grayscale,
    }


def locate_elements(
    template_base64: str,
    region: Mapping[str, int] | None = None,
    confidence: float | None = None,
    grayscale: bool = False,
    limit: int | None = None,
) -> MutableMapping[str, object]:
    if confidence is not None and not _opencv_available():
        raise RuntimeError("confidence parameter requires opencv-python to be installed")

    template_bytes = base64.b64decode(template_base64)
    template_image = Image.open(io.BytesIO(template_bytes))

    active_region = Region.from_mapping(region) if region else None
    try:
        matches_iter = pyautogui.locateAllOnScreen(
            template_image,
            region=active_region.as_tuple() if active_region else None,
            confidence=confidence,
            grayscale=grayscale,
        )
    except _IMAGE_NOT_FOUND_EXCEPTIONS as e:
        logger.info("locateAllOnScreen reported no matches (exception): %s", e)
        return {
            "count": 0,
            "boxes": [],
            "centers": [],
            "confidence": confidence,
            "grayscale": grayscale,
            "limited": False,
        }
    except Exception as e:
        logger.error("locateAllOnScreen failed: %s", e)
        raise

    matches: list[dict[str, int]] = []
    for match in matches_iter:
        matches.append(
            {
                "left": match.left,
                "top": match.top,
                "width": match.width,
                "height": match.height,
            }
        )
        if limit is not None and len(matches) >= limit:
            break

    centers = [
        {
            "x": box["left"] + box["width"] // 2,
            "y": box["top"] + box["height"] // 2,
        }
        for box in matches
    ]

    if matches:
        primary = matches[0]
        primary_center = centers[0]
        _record_last_action(
            "locate_elements",
            point=(primary_center["x"], primary_center["y"]),
            region=(primary["left"], primary["top"], primary["width"], primary["height"]),
            extra={"count": len(matches)},
        )

    return {
        "count": len(matches),
        "boxes": matches,
        "centers": centers,
        "confidence": confidence,
        "grayscale": grayscale,
        "limited": limit is not None and len(matches) >= limit,
    }


def locate_and_click(
    template_base64: str,
    region: Mapping[str, int] | None = None,
    confidence: float | None = None,
    grayscale: bool = False,
    button: str = "left",
    clicks: int = 1,
    interval: float = 0.0,
    move_duration: float | None = None,
    offset: Mapping[str, int] | None = None,
) -> MutableMapping[str, Any]:
    search_result = locate_element(
        template_base64,
        region=region,
        confidence=confidence,
        grayscale=grayscale,
    )

    if not search_result.get("found"):
        return {
            "success": False,
            "reason": "template_not_found",
            "match": search_result,
        }

    center = search_result["center"]
    offset_x = int(offset.get("x", 0)) if offset else 0
    offset_y = int(offset.get("y", 0)) if offset else 0
    target_x = int(center["x"]) + offset_x
    target_y = int(center["y"]) + offset_y
    move_duration_value = max(move_duration or 0.0, 0.0)
    pyautogui.moveTo(target_x, target_y, duration=move_duration_value)
    pyautogui.click(
        button=button,
        clicks=max(1, int(clicks)),
        interval=max(interval, 0.0),
    )

    box = search_result.get("box")
    region_tuple = None
    if isinstance(box, Mapping):
        region_tuple = (
            int(box.get("left", target_x)),
            int(box.get("top", target_y)),
            int(box.get("width", 1)),
            int(box.get("height", 1)),
        )

    _record_last_action(
        "locate_and_click",
        point=(target_x, target_y),
        region=region_tuple,
        extra={
            "button": button,
            "clicks": max(1, int(clicks)),
            "interval": max(interval, 0.0),
            "move_duration": move_duration_value,
            "offset": {"x": offset_x, "y": offset_y},
            "confidence": confidence,
            "grayscale": grayscale,
        },
    )

    return {
        "success": True,
        "target": {"x": target_x, "y": target_y},
        "button": button,
        "clicks": max(1, int(clicks)),
        "interval": max(interval, 0.0),
        "move_duration": move_duration_value,
        "offset": {"x": offset_x, "y": offset_y},
        "match": search_result,
    }


def drag_mouse(
    x: int,
    y: int,
    duration: float | None = None,
    start: Mapping[str, int] | None = None,
    button: str = "left",
    relative: bool = False,
) -> MutableMapping[str, object]:
    move_duration = max(duration or 0.0, 0.0)

    if start:
        current_pos = pyautogui.position()
        target_x = current_pos.x if start.get("x") is None else int(start["x"])
        target_y = current_pos.y if start.get("y") is None else int(start["y"])
        if target_x != current_pos.x or target_y != current_pos.y:
            pyautogui.moveTo(target_x, target_y)

    target_x = int(x)
    target_y = int(y)

    if relative:
        pyautogui.dragRel(target_x, target_y, duration=move_duration, button=button)
    else:
        pyautogui.dragTo(target_x, target_y, duration=move_duration, button=button)

    point = pyautogui.position()
    extra: dict[str, Any] = {
        "button": button,
        "relative": relative,
        "duration": move_duration,
        "target": {"x": target_x, "y": target_y},
    }
    if start:
        extra["start"] = {"x": int(start.get("x", point.x)), "y": int(start.get("y", point.y))}
    _record_last_action("drag_mouse", point=(point.x, point.y), extra=extra)
    return {
        "x": point.x,
        "y": point.y,
        "button": button,
        "relative": relative,
        "duration": move_duration,
    }


def mouse_down(
    button: str = "left",
    x: int | None = None,
    y: int | None = None,
) -> MutableMapping[str, object]:
    if x is not None or y is not None:
        current_pos = pyautogui.position()
        target_x = current_pos.x if x is None else int(x)
        target_y = current_pos.y if y is None else int(y)
        if target_x != current_pos.x or target_y != current_pos.y:
            pyautogui.moveTo(target_x, target_y)
    pyautogui.mouseDown(button=button)
    point = pyautogui.position()
    _record_last_action(
        "mouse_down",
        point=(point.x, point.y),
        extra={"button": button},
    )
    return {"x": point.x, "y": point.y, "button": button}


def mouse_up(
    button: str = "left",
    x: int | None = None,
    y: int | None = None,
) -> MutableMapping[str, object]:
    if x is not None or y is not None:
        current_pos = pyautogui.position()
        target_x = current_pos.x if x is None else int(x)
        target_y = current_pos.y if y is None else int(y)
        if target_x != current_pos.x or target_y != current_pos.y:
            pyautogui.moveTo(target_x, target_y)
    pyautogui.mouseUp(button=button)
    point = pyautogui.position()
    _record_last_action(
        "mouse_up",
        point=(point.x, point.y),
        extra={"button": button},
    )
    return {"x": point.x, "y": point.y, "button": button}


def key_down(key: str) -> MutableMapping[str, str]:
    cleaned = key.strip()
    if not cleaned:
        raise ValueError("Key cannot be empty")
    pyautogui.keyDown(cleaned)
    _record_last_action("key_down", extra={"key": cleaned})
    return {"key": cleaned}


def key_up(key: str) -> MutableMapping[str, str]:
    cleaned = key.strip()
    if not cleaned:
        raise ValueError("Key cannot be empty")
    pyautogui.keyUp(cleaned)
    _record_last_action("key_up", extra={"key": cleaned})
    return {"key": cleaned}


def screen_size() -> MutableMapping[str, int]:
    size = pyautogui.size()
    _record_last_action("screen_size", extra={"width": size.width, "height": size.height})
    return {"width": size.width, "height": size.height}


def _snapshot_active_window() -> MutableMapping[str, object]:
    logger.debug("Attempting to get active window")
    try:
        window = pyautogui.getActiveWindow()
    except Exception as exc:  # pragma: no cover - platform dependent
        logger.warning("Active window lookup failed (platform-specific): %s", exc)
        return {"active": False, "reason": f"unsupported: {exc}"}

    if window is None:
        return {"active": False}

    info: MutableMapping[str, object] = {
        "active": True,
        "title": getattr(window, "title", ""),
        "box": {
            "left": getattr(window, "left", 0),
            "top": getattr(window, "top", 0),
            "width": getattr(window, "width", 0),
            "height": getattr(window, "height", 0),
        },
    }
    process_id = getattr(window, "processId", None)
    if process_id is not None:
        info["processId"] = process_id
    return info


def active_window_info() -> MutableMapping[str, object]:
    info = _snapshot_active_window()
    _record_last_action("active_window_info", extra=info)
    return info


def get_pixel_color(x: int, y: int) -> MutableMapping[str, object]:
    pixel = pyautogui.pixel(x, y)
    _record_last_action(
        "get_pixel_color",
        point=(x, y),
        extra={"rgb": {"r": pixel.red, "g": pixel.green, "b": pixel.blue}},
    )
    return {
        "x": x,
        "y": y,
        "rgb": {"r": pixel.red, "g": pixel.green, "b": pixel.blue},
        "hex": f"#{pixel.red:02x}{pixel.green:02x}{pixel.blue:02x}",
    }


def read_text(region: Mapping[str, int] | None = None) -> str:
    active_region = Region.from_mapping(region) if region else None
    screenshot = _take_screenshot(region=active_region.as_tuple() if active_region else None)
    text = _perform_ocr(screenshot)
    logger.debug(
        "OCR extracted %d characters; snippet=%r",
        len(text),
        text[:100],
    )
    _record_last_action(
        "read_text",
        region=active_region.as_tuple() if active_region else None,
        extra={"characters": len(text)},
    )
    return text


def clipboard_get() -> MutableMapping[str, object]:
    if pyperclip is None:
        raise RuntimeError("pyperclip is required for clipboard support")
    text = pyperclip.paste()
    _record_last_action("clipboard_get", extra={"characters": len(text)})
    return {"text": text}


def clipboard_set(text: str) -> MutableMapping[str, object]:
    if pyperclip is None:
        raise RuntimeError("pyperclip is required for clipboard support")
    pyperclip.copy(text)
    _record_last_action("clipboard_set", extra={"characters": len(text)})
    return {"text": text}


_CV2_AVAILABLE: bool | None = None


def capture_region_from_last_action(
    width: int | None = None,
    height: int | None = None,
    padding: int = 60,
) -> MutableMapping[str, Any]:
    last = get_last_action()
    if last is None:
        return {
            "success": False,
            "reason": "No prior action recorded with positional context.",
        }

    region_tuple: tuple[int, int, int, int] | None = None
    last_region = last.get("region") if isinstance(last, Mapping) else None
    if isinstance(last_region, Mapping):
        try:
            region_tuple = (
                int(last_region["left"]),
                int(last_region["top"]),
                int(last_region["width"]),
                int(last_region["height"]),
            )
        except KeyError:
            region_tuple = None

    if region_tuple is None:
        point_info = last.get("point") if isinstance(last, Mapping) else None
        if isinstance(point_info, Mapping) and {
            "x",
            "y",
        } <= set(point_info.keys()):
            region_tuple = _region_from_point(
                (int(point_info["x"]), int(point_info["y"])),
                width,
                height,
                padding,
            )

    if region_tuple is None:
        return {
            "success": False,
            "reason": "Last action did not contain positional information.",
            "source_action": last.get("action") if isinstance(last, Mapping) else None,
        }

    left, top, region_width, region_height = _clamp_region(*region_tuple)
    screenshot = _take_screenshot(region=(left, top, region_width, region_height))
    encoded, _, _ = _encode_image(screenshot, format="PNG")
    center_x = left + region_width // 2
    center_y = top + region_height // 2
    source_timestamp = None
    if isinstance(last, Mapping):
        ts = last.get("timestamp")
        if isinstance(ts, (float, int)):
            source_timestamp = _isoformat_timestamp(float(ts))

    result: MutableMapping[str, Any] = {
        "success": True,
        "image": f"data:image/png;base64,{encoded}",
        "region": {
            "left": left,
            "top": top,
            "width": region_width,
            "height": region_height,
        },
        "source_action": last.get("action") if isinstance(last, Mapping) else None,
        "source_timestamp": source_timestamp,
        "padding": padding,
    }

    _record_last_action(
        "capture_region_from_last_action",
        point=(center_x, center_y),
        region=(left, top, region_width, region_height),
        extra={"source_action": result["source_action"]},
    )
    return result


def wait_for_image(
    template_base64: str,
    region: Mapping[str, int] | None = None,
    confidence: float | None = None,
    grayscale: bool = False,
    timeout: float = 10.0,
    poll_interval: float = 0.5,
) -> MutableMapping[str, Any]:
    if confidence is not None and not _opencv_available():
        raise RuntimeError("confidence parameter requires opencv-python to be installed")

    if timeout < 0:
        raise ValueError("timeout must be non-negative")

    poll_delay = max(poll_interval, 0.05)
    template_bytes = base64.b64decode(template_base64)
    template_image = Image.open(io.BytesIO(template_bytes))
    template_image.load()

    active_region = Region.from_mapping(region) if region else None
    search_region = active_region.as_tuple() if active_region else None
    start = time.monotonic()
    attempts = 0

    while True:
        attempts += 1
        try:
            box = pyautogui.locateOnScreen(
                template_image,
                region=search_region,
                confidence=confidence,
                grayscale=grayscale,
            )
        except _IMAGE_NOT_FOUND_EXCEPTIONS:
            box = None
        except Exception as e:
            logger.error("wait_for_image locate failed: %s", e)
            raise
        if box is not None:
            center = pyautogui.center(box)
            elapsed = time.monotonic() - start
            payload = {
                "success": True,
                "elapsed": elapsed,
                "attempts": attempts,
                "box": {
                    "left": box.left,
                    "top": box.top,
                    "width": box.width,
                    "height": box.height,
                },
                "center": {"x": center.x, "y": center.y},
                "confidence": confidence,
                "grayscale": grayscale,
            }
            _record_last_action(
                "wait_for_image",
                point=(center.x, center.y),
                region=(box.left, box.top, box.width, box.height),
                extra={"attempts": attempts, "elapsed": elapsed},
            )
            return payload

        if timeout == 0 or time.monotonic() - start >= timeout:
            break
        time.sleep(poll_delay)

    elapsed = time.monotonic() - start
    _record_last_action(
        "wait_for_image",
        extra={
            "success": False,
            "attempts": attempts,
            "elapsed": elapsed,
            "confidence": confidence,
            "grayscale": grayscale,
        },
    )
    return {
        "success": False,
        "elapsed": elapsed,
        "attempts": attempts,
        "confidence": confidence,
        "grayscale": grayscale,
        "message": "Image not detected before timeout expired.",
    }


def wait_for_text(
    pattern: str,
    region: Mapping[str, int] | None = None,
    timeout: float = 10.0,
    poll_interval: float = 0.5,
    case_sensitive: bool = False,
    max_returned_text: int = 2000,
) -> MutableMapping[str, Any]:
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        compiled = re.compile(pattern, flags)
    except re.error as exc:
        raise ValueError(f"Invalid regular expression: {exc}") from exc

    if timeout < 0:
        raise ValueError("timeout must be non-negative")

    poll_delay = max(poll_interval, 0.05)
    active_region = Region.from_mapping(region) if region else None
    start = time.monotonic()
    attempts = 0
    last_text = ""

    while True:
        attempts += 1
        screenshot = _take_screenshot(
            region=active_region.as_tuple() if active_region else None
        )
        text = _perform_ocr(screenshot)
        match = compiled.search(text)
        if match:
            elapsed = time.monotonic() - start
            region_tuple = (
                active_region.as_tuple() if active_region else (0, 0, screenshot.width, screenshot.height)
            )
            center_point = (
                region_tuple[0] + region_tuple[2] // 2,
                region_tuple[1] + region_tuple[3] // 2,
            )
            trimmed_text = (
                text
                if len(text) <= max_returned_text
                else text[:max_returned_text] + f"...(+{len(text) - max_returned_text} chars)"
            )
            payload = {
                "success": True,
                "elapsed": elapsed,
                "attempts": attempts,
                "pattern": pattern,
                "match": match.group(0),
                "text": trimmed_text,
            }
            _record_last_action(
                "wait_for_text",
                point=center_point,
                region=region_tuple,
                extra={"attempts": attempts, "elapsed": elapsed, "pattern": pattern},
            )
            return payload

        if timeout == 0 or time.monotonic() - start >= timeout:
            last_text = text
            break

        last_text = text
        time.sleep(poll_delay)

    elapsed = time.monotonic() - start
    snippet = (
        last_text
        if len(last_text) <= max_returned_text
        else last_text[:max_returned_text] + f"...(+{len(last_text) - max_returned_text} chars)"
    )
    _record_last_action(
        "wait_for_text",
        extra={
            "success": False,
            "attempts": attempts,
            "elapsed": elapsed,
            "pattern": pattern,
        },
    )
    return {
        "success": False,
        "elapsed": elapsed,
        "attempts": attempts,
        "pattern": pattern,
        "last_sample": snippet,
        "message": "Text not detected before timeout expired.",
    }


def verify_window(
    title_regex: str,
    timeout: float = 0.0,
    poll_interval: float = 0.5,
    case_sensitive: bool = False,
) -> MutableMapping[str, Any]:
    flags = 0 if case_sensitive else re.IGNORECASE
    try:
        compiled = re.compile(title_regex, flags)
    except re.error as exc:
        raise ValueError(f"Invalid regular expression: {exc}") from exc

    if timeout < 0:
        raise ValueError("timeout must be non-negative")

    poll_delay = max(poll_interval, 0.05)
    start = time.monotonic()
    attempts = 0
    last_info: MutableMapping[str, Any] | None = None

    while True:
        attempts += 1
        info = _snapshot_active_window()
        last_info = info
        title = str(info.get("title", "")) if info.get("active") else ""
        if info.get("active") and compiled.search(title):
            elapsed = time.monotonic() - start
            payload = {
                "success": True,
                "elapsed": elapsed,
                "attempts": attempts,
                "pattern": title_regex,
                "window": info,
            }
            _record_last_action(
                "verify_window",
                extra={
                    "success": True,
                    "pattern": title_regex,
                    "title": title,
                    "attempts": attempts,
                    "elapsed": elapsed,
                },
            )
            return payload

        if timeout == 0 or time.monotonic() - start >= timeout:
            break
        time.sleep(poll_delay)

    elapsed = time.monotonic() - start
    failure_payload = {
        "success": False,
        "elapsed": elapsed,
        "attempts": attempts,
        "pattern": title_regex,
        "last_observation": last_info,
        "message": "Active window did not match the requested pattern before timeout expired.",
    }
    _record_last_action(
        "verify_window",
        extra={
            "success": False,
            "pattern": title_regex,
            "attempts": attempts,
            "elapsed": elapsed,
        },
    )
    return failure_payload


def _opencv_available() -> bool:
    global _CV2_AVAILABLE
    if _CV2_AVAILABLE is not None:
        logger.debug("cv2 availability already checked: %s", _CV2_AVAILABLE)
        return _CV2_AVAILABLE
    try:
        import cv2  # noqa: F401  # type: ignore[import]
        logger.info("cv2 imported successfully, version: %s", cv2.__version__)
        _CV2_AVAILABLE = True
    except Exception as e:
        logger.warning("cv2 import failed: %s", e)
        _CV2_AVAILABLE = False
    return _CV2_AVAILABLE
