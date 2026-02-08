#!/usr/bin/env python3

import logging
import sys
import os

# Add the module path
sys.path.insert(0, os.path.dirname(__file__))

# Set up logging
logging.basicConfig(level=logging.DEBUG, format='%(levelname)s: %(message)s')

from pyautogui_mcp.actions import _opencv_available, locate_element

print("Testing cv2 availability...")
available = _opencv_available()
print(f"cv2 available: {available}")

if available:
    print("Testing locate_element without confidence...")
    # Create a dummy base64 image (small 1x1 pixel)
    import base64
    from PIL import Image  # type: ignore[import]
    import io

    # Create a tiny image
    img = Image.new('RGB', (1, 1), color='red')  # type: ignore[import]
    buffer = io.BytesIO()
    img.save(buffer, format='PNG')
    img_b64 = base64.b64encode(buffer.getvalue()).decode('ascii')

    try:
        result = locate_element(img_b64, confidence=None)
        print(f"locate_element result: {result}")
    except Exception as e:
        print(f"locate_element failed: {e}")

    print("Testing locate_element with confidence...")
    try:
        result = locate_element(img_b64, confidence=0.8)
        print(f"locate_element with confidence result: {result}")
    except Exception as e:
        print(f"locate_element with confidence failed: {e}")
else:
    print("cv2 not available, skipping tests")