from __future__ import annotations

import asyncio
import json
import logging
import time
from collections import deque
from datetime import datetime, timezone
from itertools import count
from typing import Any, Callable, Dict, Mapping

import pyautogui
from mcp.server import NotificationOptions, Server
from mcp.server.models import InitializationOptions
from mcp.server.stdio import stdio_server
from mcp.shared.exceptions import McpError
from mcp.types import (
    ErrorData,
    TextContent,
    ImageContent,
    Tool,
    INVALID_PARAMS,
    INTERNAL_ERROR,
)
from pydantic import BaseModel, ConfigDict, Field, field_validator

from . import actions

logger = logging.getLogger("pyautogui_mcp_server")

# Add debug logging for imports and dependencies
try:
    import pyperclip
    logger.info("pyperclip imported successfully")
except ImportError as e:
    logger.warning(f"pyperclip import failed: {e}")

try:
    import pytesseract
    logger.info("pytesseract imported successfully")
except ImportError as e:
    logger.warning(f"pytesseract import failed: {e}")

try:
    import cv2
    logger.info("cv2 imported successfully")
except ImportError as e:
    logger.warning(f"cv2 import failed: {e}")

# Check platform and PyAutoGUI settings
import platform
logger.info(f"Platform: {platform.system()} {platform.release()}")
logger.info(f"PyAutoGUI failsafe: {pyautogui.FAILSAFE}")
logger.info(f"PyAutoGUI pause: {pyautogui.PAUSE}")


EVENT_HISTORY: deque[dict[str, Any]] = deque(maxlen=200)
_EVENT_COUNTER = count(1)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sanitize_for_storage(value: Any, *, max_string: int = 512, max_items: int = 10) -> Any:
    if isinstance(value, str):
        if value.startswith("data:image/") and ";base64," in value:
            header, data = value.split(",", 1)
            mime = header[5: header.index(";")] if ";" in header else header[5:]
            return {
                "type": "image",
                "mime": mime,
                "base64_length": len(data),
            }
        if len(value) > max_string:
            return value[:max_string] + f"...(+{len(value) - max_string} chars)"
        return value
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    if isinstance(value, Mapping):
        return {
            str(key): _sanitize_for_storage(val, max_string=max_string, max_items=max_items)
            for key, val in value.items()
        }
    if isinstance(value, (list, tuple)):
        limited = list(value[:max_items])
        sanitized = [
            _sanitize_for_storage(item, max_string=max_string, max_items=max_items)
            for item in limited
        ]
        if len(value) > max_items:
            sanitized.append(f"...(#{len(value) - max_items} more)")
        return sanitized
    return repr(value)


def _record_event(
    tool: str,
    *,
    arguments: Mapping[str, Any] | None,
    duration_ms: float,
    status: str,
    result: Any | None = None,
    error: str | None = None,
) -> None:
    event: dict[str, Any] = {
        "id": next(_EVENT_COUNTER),
        "timestamp": _now_iso(),
        "tool": tool,
        "duration_ms": round(duration_ms, 2),
        "status": status,
    }
    if arguments is not None:
        event["arguments"] = _sanitize_for_storage(dict(arguments))
    if result is not None:
        event["result"] = _sanitize_for_storage(result)
    if error is not None:
        event["error"] = error
    EVENT_HISTORY.append(event)
    logger.info(
        "tool_event=%s",
        json.dumps(event, separators=(",", ":"), ensure_ascii=False),
    )


def _get_recent_events(limit: int, tool: str | None) -> list[dict[str, Any]]:
    selected: list[dict[str, Any]] = []
    for event in reversed(EVENT_HISTORY):
        if tool and event.get("tool") != tool:
            continue
        selected.append(event)
        if len(selected) >= limit:
            break
    encoded = json.dumps(selected, separators=(",", ":"), ensure_ascii=False)
    return json.loads(encoded)


def _fetch_recent_events_tool(limit: int, tool: str | None) -> dict[str, Any]:
    safe_limit = max(1, limit)
    events = _get_recent_events(safe_limit, tool)
    return {"count": len(events), "events": events}


def _maybe_parse_data_image(value: str) -> tuple[str, str] | None:
    """Extract mime and base64 payload from a data:image URL when present."""
    if not isinstance(value, str):
        return None
    if not (value.startswith("data:image/") and ";base64," in value):
        return None
    header, data = value.split(",", 1)
    mime = header[5: header.index(";")] if ";" in header else header[5:]
    return mime, data


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RegionModel(StrictModel):
    left: int = Field(description="Left coordinate of the capture region", ge=0)
    top: int = Field(description="Top coordinate of the capture region", ge=0)
    width: int = Field(description="Width of the capture region", gt=0)
    height: int = Field(description="Height of the capture region", gt=0)


class CaptureScreenArgs(StrictModel):
    region: RegionModel | None = Field(
        default=None,
        description="Optional region to capture. Defaults to the primary monitor.",
    )
    mode: str = Field(
        default="image",
        description="Capture mode: 'image' for screenshot or 'text' for OCR text extraction.",
        pattern="^(image|text)$",
    )
    encoding: str = Field(
        default="jpeg",
        description="Image encoding to use when mode='image'.",
        pattern="^(jpeg|png)$",
    )


class ReadTextArgs(StrictModel):
    region: RegionModel | None = Field(
        default=None,
        description="Optional region to capture. Defaults to the primary monitor.",
    )


class MoveMouseArgs(StrictModel):
    x: int = Field(description="Target X coordinate")
    y: int = Field(description="Target Y coordinate")
    duration: float | None = Field(
        default=None,
        description="Optional duration for the move in seconds",
        ge=0.0,
    )
    relative: bool = Field(
        default=False,
        description="Interpret x/y as relative offsets instead of absolute screen coordinates",
    )


class ClickMouseArgs(StrictModel):
    button: str = Field(
        default="left",
        description="Mouse button to use",
        pattern="^(left|right|middle)$",
    )
    clicks: int = Field(default=1, ge=1, description="Number of clicks to perform")
    interval: float = Field(
        default=0.0, ge=0.0, description="Delay between clicks in seconds"
    )
    x: int | None = Field(
        default=None,
        description="Optional X coordinate to move to before clicking",
    )
    y: int | None = Field(
        default=None,
        description="Optional Y coordinate to move to before clicking",
    )
    duration: float | None = Field(
        default=None,
        ge=0.0,
        description="Optional duration when moving to the X/Y coordinate",
    )

    @field_validator("button")
    @classmethod
    def _normalize_button(cls, value: str) -> str:
        allowed = {"left", "right", "middle"}
        lowered = value.lower()
        if lowered not in allowed:
            raise ValueError(f"Unsupported mouse button: {value}")
        return lowered


class ScrollMouseArgs(StrictModel):
    clicks: int = Field(description="Scroll units. Positive for up, negative for down.")
    x: int | None = Field(
        default=None,
        description="Optional X coordinate to move to before scrolling",
    )
    y: int | None = Field(
        default=None,
        description="Optional Y coordinate to move to before scrolling",
    )


class TypeTextArgs(StrictModel):
    text: str = Field(description="Text to type")
    interval: float = Field(
        default=0.0, ge=0.0, description="Delay between each character"
    )


class PressKeysArgs(StrictModel):
    keys: list[str] = Field(
        description="List of keys to press (e.g. ['ctrl', 'c'])", min_length=1
    )
    mode: str = Field(
        default="hotkey",
        description="Whether to press keys together ('hotkey') or sequentially ('sequence')",
        pattern="^(hotkey|sequence)$",
    )
    interval: float = Field(
        default=0.0,
        ge=0.0,
        description="Delay between keys when using hotkey mode",
    )


class LocateElementArgs(StrictModel):
    template: str = Field(
        description="Base64 encoded PNG image to locate on screen"
    )
    region: RegionModel | None = Field(
        default=None,
        description="Optional region to limit the search",
    )
    confidence: float | None = Field(
        default=None,
        ge=0.0,
        le=1.0,
        description="Confidence threshold (requires opencv-python)",
    )
    grayscale: bool = Field(
        default=False, description="Search using grayscale comparison"
    )


class EmptyArgs(StrictModel):
    pass


class PartialPointArgs(StrictModel):
    x: int | None = Field(
        default=None, description="Optional X coordinate; defaults to current position"
    )
    y: int | None = Field(
        default=None, description="Optional Y coordinate; defaults to current position"
    )


class DragMouseArgs(StrictModel):
    x: int = Field(description="Target X coordinate")
    y: int = Field(description="Target Y coordinate")
    duration: float | None = Field(
        default=None,
        ge=0.0,
        description="Optional duration of the drag in seconds",
    )
    start: PartialPointArgs | None = Field(
        default=None,
        description="Optional starting coordinate to move to before dragging",
    )
    button: str = Field(
        default="left",
        description="Mouse button to hold during the drag",
        pattern="^(left|right|middle)$",
    )
    relative: bool = Field(
        default=False,
        description="Interpret x/y as relative drag offsets instead of absolute coordinates",
    )


class MouseButtonArgs(StrictModel):
    button: str = Field(
        default="left",
        description="Mouse button to act on",
        pattern="^(left|right|middle)$",
    )
    x: int | None = Field(
        default=None, description="Optional X coordinate to move to before the action"
    )
    y: int | None = Field(
        default=None, description="Optional Y coordinate to move to before the action"
    )


class KeyNameArgs(StrictModel):
    key: str = Field(description="Key name understood by PyAutoGUI (e.g. 'ctrl', 'enter')")


class PixelColorArgs(StrictModel):
    x: int = Field(description="Screen X coordinate")
    y: int = Field(description="Screen Y coordinate")


class LocateElementsArgs(LocateElementArgs):
    limit: int | None = Field(
        default=None,
        ge=1,
        description="Stop searching after this many matches are collected",
    )


class OffsetArgs(StrictModel):
    x: int = Field(default=0, description="Horizontal offset from the located center point.")
    y: int = Field(default=0, description="Vertical offset from the located center point.")


class LocateAndClickArgs(LocateElementArgs):
    button: str = Field(
        default="left",
        description="Mouse button to use when clicking the located target.",
        pattern="^(left|right|middle)$",
    )
    clicks: int = Field(default=1, ge=1, description="Number of clicks to perform.")
    interval: float = Field(
        default=0.0, ge=0.0, description="Delay between clicks in seconds."
    )
    move_duration: float | None = Field(
        default=None,
        ge=0.0,
        description="Optional duration for moving the cursor to the target.",
    )
    offset: OffsetArgs | None = Field(
        default=None,
        description="Optional offset applied to the located center before clicking.",
    )


class ClipboardSetArgs(StrictModel):
    text: str = Field(description="Text to place on the system clipboard")


class CaptureRegionFromLastActionArgs(StrictModel):
    width: int | None = Field(
        default=None,
        gt=0,
        description="Optional width of the region to capture around the last action point.",
    )
    height: int | None = Field(
        default=None,
        gt=0,
        description="Optional height of the region to capture around the last action point.",
    )
    padding: int = Field(
        default=60,
        ge=0,
        description="Padding in pixels applied when width/height are not specified.",
    )


class WaitForImageArgs(LocateElementArgs):
    timeout: float = Field(
        default=10.0,
        ge=0.0,
        description="Maximum number of seconds to wait for the image to appear.",
    )
    poll_interval: float = Field(
        default=0.5,
        gt=0.0,
        description="Delay in seconds between repeated image searches.",
    )


class WaitForTextArgs(ReadTextArgs):
    pattern: str = Field(description="Regular expression to locate within the OCR output")
    timeout: float = Field(
        default=10.0,
        ge=0.0,
        description="Maximum number of seconds to wait for the text to appear.",
    )
    poll_interval: float = Field(
        default=0.5,
        gt=0.0,
        description="Delay in seconds between OCR attempts.",
    )
    case_sensitive: bool = Field(
        default=False,
        description="Treat the pattern as case-sensitive when true.",
    )
    max_returned_text: int = Field(
        default=2000,
        ge=100,
        description="Maximum number of characters of OCR output to include in responses.",
    )


class VerifyWindowArgs(StrictModel):
    title_regex: str = Field(description="Regular expression applied to the active window title")
    timeout: float = Field(
        default=0.0,
        ge=0.0,
        description="Maximum number of seconds to wait for a matching window. Zero performs a single check.",
    )
    poll_interval: float = Field(
        default=0.5,
        gt=0.0,
        description="Delay in seconds between window checks when waiting.",
    )
    case_sensitive: bool = Field(
        default=False,
        description="Treat the regular expression as case-sensitive when true.",
    )


class FetchRecentEventsArgs(StrictModel):
    limit: int = Field(
        default=10,
        ge=1,
        le=100,
        description="Maximum number of recent events to return.",
    )
    tool: str | None = Field(
        default=None,
        description="Optional tool name to filter events.",
    )


async def serve() -> None:
    logger.info("Starting PyAutoGUI MCP server")
    pyautogui.FAILSAFE = True
    pyautogui.PAUSE = 0.0

    server = Server("pyautogui-mcp")

    tool_definitions: Dict[str, tuple[Tool, Callable[[Any], dict[str, Any]]]] = {
        "capture_screen": (
            Tool(
                name="capture_screen",
                description="Capture a screenshot of the primary display or a specific region.",
                inputSchema=CaptureScreenArgs.model_json_schema(),
            ),
            lambda args: actions.capture_screen(
                args.region.model_dump() if args.region else None,
                mode=args.mode,
                encoding=args.encoding,
            ),
        ),
        "capture_region_from_last_action": (
            Tool(
                name="capture_region_from_last_action",
                description="Capture a high-fidelity region around the most recent action context.",
                inputSchema=CaptureRegionFromLastActionArgs.model_json_schema(),
            ),
            lambda args: actions.capture_region_from_last_action(
                width=args.width,
                height=args.height,
                padding=args.padding,
            ),
        ),
        "mouse_position": (
            Tool(
                name="mouse_position",
                description="Report the current mouse cursor coordinates.",
                inputSchema=EmptyArgs.model_json_schema(),
            ),
            lambda args: actions.mouse_position(),
        ),
        "move_mouse": (
            Tool(
                name="move_mouse",
                description="Move the mouse pointer to an absolute coordinate or relative offset.",
                inputSchema=MoveMouseArgs.model_json_schema(),
            ),
            lambda args: actions.move_mouse(
                x=args.x,
                y=args.y,
                duration=args.duration,
                relative=args.relative,
            ),
        ),
        "click_mouse": (
            Tool(
                name="click_mouse",
                description="Click the mouse using the specified button, optionally moving first.",
                inputSchema=ClickMouseArgs.model_json_schema(),
            ),
            lambda args: actions.click_mouse(
                button=args.button,
                clicks=args.clicks,
                interval=args.interval,
                move_to={
                    key: value
                    for key, value in (("x", args.x), ("y", args.y))
                    if value is not None
                }
                or None,
                duration=args.duration,
            ),
        ),
        "drag_mouse": (
            Tool(
                name="drag_mouse",
                description="Click and drag the mouse to an absolute coordinate or by relative offset.",
                inputSchema=DragMouseArgs.model_json_schema(),
            ),
            lambda args: actions.drag_mouse(
                x=args.x,
                y=args.y,
                duration=args.duration,
                start=args.start.model_dump() if args.start else None,
                button=args.button,
                relative=args.relative,
            ),
        ),
        "mouse_down": (
            Tool(
                name="mouse_down",
                description="Press and hold a mouse button at the current or specified coordinate.",
                inputSchema=MouseButtonArgs.model_json_schema(),
            ),
            lambda args: actions.mouse_down(button=args.button, x=args.x, y=args.y),
        ),
        "mouse_up": (
            Tool(
                name="mouse_up",
                description="Release a mouse button at the current or specified coordinate.",
                inputSchema=MouseButtonArgs.model_json_schema(),
            ),
            lambda args: actions.mouse_up(button=args.button, x=args.x, y=args.y),
        ),
        "scroll_mouse": (
            Tool(
                name="scroll_mouse",
                description="Scroll vertically at the cursor or at a specified coordinate.",
                inputSchema=ScrollMouseArgs.model_json_schema(),
            ),
            lambda args: actions.scroll_mouse(args.clicks, x=args.x, y=args.y),
        ),
        "type_text": (
            Tool(
                name="type_text",
                description="Type the provided text via the keyboard.",
                inputSchema=TypeTextArgs.model_json_schema(),
            ),
            lambda args: actions.type_text(args.text, interval=args.interval),
        ),
        "press_keys": (
            Tool(
                name="press_keys",
                description="Press multiple keys either together or in sequence.",
                inputSchema=PressKeysArgs.model_json_schema(),
            ),
            lambda args: actions.press_keys(args.keys, mode=args.mode, interval=args.interval),
        ),
        "key_down": (
            Tool(
                name="key_down",
                description="Press and hold a single key down.",
                inputSchema=KeyNameArgs.model_json_schema(),
            ),
            lambda args: actions.key_down(args.key),
        ),
        "key_up": (
            Tool(
                name="key_up",
                description="Release a single key.",
                inputSchema=KeyNameArgs.model_json_schema(),
            ),
            lambda args: actions.key_up(args.key),
        ),
        "locate_element": (
            Tool(
                name="locate_element",
                description="Locate a smaller template image on the screen and return its coordinates.",
                inputSchema=LocateElementArgs.model_json_schema(),
            ),
            lambda args: actions.locate_element(
                template_base64=args.template,
                region=args.region.model_dump() if args.region else None,
                confidence=args.confidence,
                grayscale=args.grayscale,
            ),
        ),
        "locate_elements": (
            Tool(
                name="locate_elements",
                description="Locate all instances of a template image on the screen.",
                inputSchema=LocateElementsArgs.model_json_schema(),
            ),
            lambda args: actions.locate_elements(
                template_base64=args.template,
                region=args.region.model_dump() if args.region else None,
                confidence=args.confidence,
                grayscale=args.grayscale,
                limit=args.limit,
            ),
        ),
        "locate_and_click": (
            Tool(
                name="locate_and_click",
                description="Locate a template image and click its center (with optional offset).",
                inputSchema=LocateAndClickArgs.model_json_schema(),
            ),
            lambda args: actions.locate_and_click(
                template_base64=args.template,
                region=args.region.model_dump() if args.region else None,
                confidence=args.confidence,
                grayscale=args.grayscale,
                button=args.button,
                clicks=args.clicks,
                interval=args.interval,
                move_duration=args.move_duration,
                offset=args.offset.model_dump() if args.offset else None,
            ),
        ),
        "wait_for_image": (
            Tool(
                name="wait_for_image",
                description="Wait for a template image to appear on screen within a timeout.",
                inputSchema=WaitForImageArgs.model_json_schema(),
            ),
            lambda args: actions.wait_for_image(
                template_base64=args.template,
                region=args.region.model_dump() if args.region else None,
                confidence=args.confidence,
                grayscale=args.grayscale,
                timeout=args.timeout,
                poll_interval=args.poll_interval,
            ),
        ),
        "wait_for_text": (
            Tool(
                name="wait_for_text",
                description="Wait for OCR output to match a regular expression within a timeout.",
                inputSchema=WaitForTextArgs.model_json_schema(),
            ),
            lambda args: actions.wait_for_text(
                pattern=args.pattern,
                region=args.region.model_dump() if args.region else None,
                timeout=args.timeout,
                poll_interval=args.poll_interval,
                case_sensitive=args.case_sensitive,
                max_returned_text=args.max_returned_text,
            ),
        ),
        "screen_size": (
            Tool(
                name="screen_size",
                description="Report the primary screen dimensions.",
                inputSchema=EmptyArgs.model_json_schema(),
            ),
            lambda args: actions.screen_size(),
        ),
        "active_window_info": (
            Tool(
                name="active_window_info",
                description="Retrieve details about the current foreground window.",
                inputSchema=EmptyArgs.model_json_schema(),
            ),
            lambda args: actions.active_window_info(),
        ),
        "verify_window": (
            Tool(
                name="verify_window",
                description="Wait for the active window title to match a regular expression.",
                inputSchema=VerifyWindowArgs.model_json_schema(),
            ),
            lambda args: actions.verify_window(
                title_regex=args.title_regex,
                timeout=args.timeout,
                poll_interval=args.poll_interval,
                case_sensitive=args.case_sensitive,
            ),
        ),
        "get_pixel_color": (
            Tool(
                name="get_pixel_color",
                description="Read the RGB color of a specific pixel.",
                inputSchema=PixelColorArgs.model_json_schema(),
            ),
            lambda args: actions.get_pixel_color(x=args.x, y=args.y),
        ),
        "ocr_text": (
            Tool(
                name="ocr_text",
                description="Run OCR on the screen or a region to extract text.",
                inputSchema=ReadTextArgs.model_json_schema(),
            ),
            lambda args: actions.read_text(args.region.model_dump() if args.region else None),
        ),
        "clipboard_get": (
            Tool(
                name="clipboard_get",
                description="Read the current text contents of the system clipboard.",
                inputSchema=EmptyArgs.model_json_schema(),
            ),
            lambda args: actions.clipboard_get(),
        ),
        "clipboard_set": (
            Tool(
                name="clipboard_set",
                description="Write text to the system clipboard.",
                inputSchema=ClipboardSetArgs.model_json_schema(),
            ),
            lambda args: actions.clipboard_set(args.text),
        ),
        "fetch_recent_events": (
            Tool(
                name="fetch_recent_events",
                description="Return recent tool invocation metadata for observability.",
                inputSchema=FetchRecentEventsArgs.model_json_schema(),
            ),
            lambda args: _fetch_recent_events_tool(limit=args.limit, tool=args.tool),
        ),
    }

    schema_map: dict[str, type[BaseModel]] = {
        "capture_screen": CaptureScreenArgs,
        "capture_region_from_last_action": CaptureRegionFromLastActionArgs,
        "mouse_position": EmptyArgs,
        "move_mouse": MoveMouseArgs,
        "click_mouse": ClickMouseArgs,
        "drag_mouse": DragMouseArgs,
        "mouse_down": MouseButtonArgs,
        "mouse_up": MouseButtonArgs,
        "scroll_mouse": ScrollMouseArgs,
        "type_text": TypeTextArgs,
        "press_keys": PressKeysArgs,
        "key_down": KeyNameArgs,
        "key_up": KeyNameArgs,
        "locate_element": LocateElementArgs,
        "locate_elements": LocateElementsArgs,
        "locate_and_click": LocateAndClickArgs,
        "wait_for_image": WaitForImageArgs,
        "wait_for_text": WaitForTextArgs,
        "screen_size": EmptyArgs,
        "active_window_info": EmptyArgs,
        "verify_window": VerifyWindowArgs,
        "get_pixel_color": PixelColorArgs,
        "ocr_text": ReadTextArgs,
        "clipboard_get": EmptyArgs,
        "clipboard_set": ClipboardSetArgs,
        "fetch_recent_events": FetchRecentEventsArgs,
    }

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [tool for tool, _ in tool_definitions.values()]

    @server.call_tool()
    async def call_tool(
        name: str, arguments: dict[str, Any] | None
    ) -> list[TextContent | ImageContent]:
        logger.debug("Tool request received: %s", name)
        if name not in schema_map:
            raise McpError(
                ErrorData(
                    code=INVALID_PARAMS,
                    message=f"Unknown tool: {name}",
                )
            )

        model = schema_map[name]
        args_payload = arguments or {}
        start_time = time.perf_counter()
        try:
            parsed = model(**args_payload)
        except Exception as exc:
            duration_ms = (time.perf_counter() - start_time) * 1000.0
            _record_event(
                name,
                arguments=dict(args_payload),
                duration_ms=duration_ms,
                status="invalid_arguments",
                error=str(exc),
            )
            raise McpError(
                ErrorData(
                    code=INVALID_PARAMS,
                    message=f"Invalid arguments for {name}: {exc}",
                )
            ) from exc

        try:
            _, handler = tool_definitions[name]
            result = await asyncio.to_thread(handler, parsed)
            duration_ms = (time.perf_counter() - start_time) * 1000.0
            _record_event(
                name,
                arguments=parsed.model_dump(),
                duration_ms=duration_ms,
                status="ok",
                result=result,
            )
        except Exception as exc:  # pragma: no cover - defensive
            logger.exception("Tool execution failed: %s", exc)
            duration_ms = (time.perf_counter() - start_time) * 1000.0
            _record_event(
                name,
                arguments=parsed.model_dump(),
                duration_ms=duration_ms,
                status="error",
                error=str(exc),
            )
            raise McpError(
                ErrorData(
                    code=INTERNAL_ERROR,
                    message=f"Execution failure in {name}: {exc}",
                )
            ) from exc

        if name == "capture_screen" and isinstance(result, str):
            if result.startswith("data:image/") and ";base64," in result:
                header, data = result.split(",", 1)
                mime = header[5: header.index(";")] if ";" in header else header[5:]
                return [ImageContent(type="image", data=data, mimeType=mime)]
            return [TextContent(type="text", text=result)]
        elif name == "ocr_text":
            if isinstance(result, str):
                return [TextContent(type="text", text=result)]
            else:
                payload = json.dumps(result, separators=(",", ":"))
                return [TextContent(type="text", text=payload)]
        elif name == "capture_region_from_last_action":
            contents: list[TextContent | ImageContent] = []
            if isinstance(result, Mapping):
                image_entry = result.get("image")
                parsed = _maybe_parse_data_image(image_entry) if isinstance(image_entry, str) else None
                if parsed:
                    mime, data = parsed
                    contents.append(ImageContent(type="image", data=data, mimeType=mime))
                    # Exclude the raw image string to keep the text payload small.
                    meta = {k: v for k, v in result.items() if k != "image"}
                    payload = json.dumps(meta, separators=(",", ":"))
                    contents.append(TextContent(type="text", text=payload))
                    return contents
            payload = json.dumps(result, separators=(",", ":"))
            return [TextContent(type="text", text=payload)]
        else:
            payload = json.dumps(result, separators=(",", ":"))
            return [TextContent(type="text", text=payload)]

    options = server.get_capabilities(
        notification_options=NotificationOptions(),
        experimental_capabilities={},
    )

    init_options = InitializationOptions(
        server_name="pyautogui-mcp",
        server_version="0.1.0",
        capabilities=options,
    )

    async with stdio_server() as (reader, writer):
        await server.run(reader, writer, init_options, raise_exceptions=True)


def main() -> None:
    asyncio.run(serve())
