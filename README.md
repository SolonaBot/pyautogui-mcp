# PyAutoGUI MCP Server

Python implementation of an MCP server that exposes local desktop automation through [PyAutoGUI](https://pyautogui.readthedocs.io/en/latest/).

## Features

- Capture full-screen or region-based PNG screenshots.
- Query the current mouse position and move, click, drag, or scroll the cursor.
- Type text, press key combinations, or manage individual key states with configurable pacing.
- Locate one or multiple template matches on screen (supports OpenCV confidence matching when available).
- Inspect the environment (screen size, active window details, pixel colors) to plan actions.
- Run OCR on-screen and read/write the clipboard to exchange data across workflows.

## Prerequisites

- Python 3.10+
- `pyautogui` and its transitive dependencies (Pillow, pyobjc on macOS, etc.).
- Optional: `opencv-python` to enable the `confidence` parameter for image matching.
- Optional: [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) binary to enable the `ocr_text` and `capture_screen(mode='text')` tools. The server will use `TESSERACT_CMD` when provided; otherwise it searches common macOS paths such as `/opt/homebrew/bin/tesseract` and `/usr/local/bin/tesseract`.
- Optional: Clipboard support uses `pyperclip`; some Linux distros require `xclip` or `xsel` for it to function.
- [`modelcontextprotocol`](https://github.com/modelcontextprotocol/python-sdk) so the `mcp` Python SDK is available. Until the package is published to PyPI, clone the repository locally and add its `src` directory to `PYTHONPATH` (see below).

Install dependencies (adjust interpreter/path as needed):

```bash
python3.11 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
# Temporary until PyPI release:
export PYTHONPATH="/path/to/python-sdk/src:${PYTHONPATH:-}"
```

### macOS screen recording permission

PyAutoGUI (and the MCP screenshot tools) require macOS Screen Recording permission. If `capture_screen` or `capture_region_from_last_action` fails with messages like `could not create image from display 0` or `Screen capture failed`, open **System Settings → Privacy & Security → Screen Recording** and enable your terminal application (or the specific `python` binary), then restart it.

### macOS Catalina (10.15) Tesseract notes

- Catalina (Intel, /usr/local) no longer gets Homebrew bottles for the latest `tesseract` (5.5.x), so `brew install tesseract` will try to compile from source and can hang or fail. Version **5.3.x** is known to work reliably on this laptop.
- If you install manually under `~/.local/tesseract-5.3.3`, point the MCP to it:

```bash
export TESSERACT_CMD="$HOME/.local/tesseract-5.3.3/bin/tesseract"
export PATH="$HOME/.local/tesseract-5.3.3/bin:$PATH"
export TESSDATA_PREFIX="${TESSDATA_PREFIX:-$HOME/.local/share/tessdata}"
```

- Verify the install with `tesseract --version` (should report 5.3.x) and `which tesseract` (e.g., `/usr/local/bin/tesseract`). The server now checks common Catalina paths automatically, but exporting `TESSERACT_CMD` avoids any ambiguity.

## Running the server

```bash
cd /Users/apple/Documents/Cline/MCP/pyautogui-mcp
PYTHONPATH="/path/to/python-sdk/src:${PYTHONPATH:-}" .venv/bin/python server.py
```

The entrypoint launches an MCP stdio server named `pyautogui-mcp`.

## Exposed tools

| Tool            | Description                                                        |
|-----------------|--------------------------------------------------------------------|
| `capture_screen`              | Returns a base64 PNG of the full display or supplied region.                     |
| `capture_region_from_last_action` | Captures a screenshot around the last recorded positional action.         |
| `mouse_position`              | Reports the current cursor coordinates.                                         |
| `move_mouse`                  | Moves the mouse to absolute coordinates or relative offsets.                    |
| `click_mouse`                 | Clicks using the requested button, optionally after moving.                     |
| `drag_mouse`                  | Drags the mouse between coordinates (absolute or relative).                     |
| `mouse_down` / `mouse_up`     | Press or release a mouse button without an immediate click.                     |
| `scroll_mouse`                | Scrolls the mouse vertically.                                                   |
| `type_text`                   | Types plain text with an optional per-character delay.                          |
| `press_keys`                  | Presses keys together (`hotkey`) or one-by-one (`sequence`).                    |
| `key_down` / `key_up`         | Press or release individual keys for custom shortcuts.                          |
| `locate_element`              | Finds a template image on screen and returns bounding box + center.             |
| `locate_elements`             | Finds multiple matches of a template image (optionally limited).                |
| `locate_and_click`            | Locates a template and immediately clicks the result (with optional offset).    |
| `wait_for_image`              | Polls for a template image until it appears or a timeout elapses.               |
| `wait_for_text`               | Polls OCR output for a regular-expression match.                                |
| `screen_size`                 | Reports the primary screen dimensions.                                          |
| `active_window_info`          | Returns metadata about the focused window when available.                       |
| `verify_window`               | Waits for the active window title to match a regular expression.                |
| `get_pixel_color`             | Reads the RGB color at a screen coordinate.                                     |
| `ocr_text`                    | Extracts text from the screen/region via OCR (requires Tesseract).              |
| `clipboard_get`               | Reads text from the system clipboard.                                           |
| `clipboard_set`               | Writes text to the system clipboard.                                            |
| `fetch_recent_events`         | Returns telemetry about recent tool executions.                                 |

Each tool responds with a JSON payload encoded as a plain text MCP response.

## Safety considerations

- `pyautogui.FAILSAFE` is enabled, so moving the mouse to the top-left corner will abort any runaway action.
- All tools require explicit approval in the MCP settings (auto-approve is left empty by default).
- Review CLI logs when testing new flows; every MCP tool invocation is logged with the tool name.
