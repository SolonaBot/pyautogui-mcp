#!/usr/bin/env python3

import pyautogui
import time

# Open Spotlight (cmd + space)
pyautogui.hotkey('command', 'space')
time.sleep(0.5)

# Type 'firefox'
pyautogui.typewrite('firefox', interval=0.1)
time.sleep(0.5)

# Press enter
pyautogui.press('enter')
time.sleep(2)  # Wait for Firefox to open

# Type 'apple.com' in the address bar
pyautogui.typewrite('apple.com', interval=0.1)
time.sleep(0.5)

# Press enter
pyautogui.press('enter')

print("Firefox opened and navigated to apple.com")