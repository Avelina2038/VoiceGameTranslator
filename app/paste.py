import time
import pyperclip
import keyboard


def paste_text(text: str):
    pyperclip.copy(text)
    time.sleep(0.25)

    try:
        keyboard.press_and_release("ctrl+v")
    except Exception:
        pass