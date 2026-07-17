from pathlib import Path
import json
import os
import locale
import ctypes

from app.storage import write_json

APP_NAME = "VoiceGameTranslator"

APP_DIR = Path(os.getenv("APPDATA")) / APP_NAME
MODELS_DIR = APP_DIR / "models"
SPEECH_MODELS_DIR = MODELS_DIR / "speech"
TRANSLATION_MODELS_DIR = MODELS_DIR / "translation"

SETTINGS_FILE = APP_DIR / "settings.json"
HISTORY_FILE = APP_DIR / "history.json"
SCREEN_HISTORY_FILE = APP_DIR / "screen_history.json"
LISTENING_HISTORY_FILE = APP_DIR / "listening_history.json"

def detect_system_language():
    system_lang = None
    if os.name == "nt":
        try:
            buffer = ctypes.create_unicode_buffer(85)
            if ctypes.windll.kernel32.GetUserDefaultLocaleName(buffer, len(buffer)):
                system_lang = buffer.value
        except Exception:
            pass
    if not system_lang:
        system_lang = locale.getlocale()[0]

    if not system_lang:
        return "en"

    system_lang = system_lang.lower()

    if system_lang.startswith("ru"):
        return "ru"

    if system_lang.startswith("pl"):
        return "pl"

    if system_lang.startswith("uk"):
        return "uk"

    return "en"

DEFAULT_SETTINGS = {
    "first_launch": True,
    "theme": "dark",
    "ui_language": detect_system_language(),
    "hotkey": "f8",
    "screen_hotkey": "f9",
    "screen_monitor": 1,
    "screen_overlay": True,
    "voice_overlay": True,
    "listening_overlay": True,
    "overlay_position_x": 1.0,
    "overlay_position_y": 1.0,
    "screen_overlay_seconds": 12,
    "paste_to_chat": True,
    "sound_notifications": True,
    "sound_volume": 70,
    "autostart": False,
    "minimize_to_tray": True,
    "tray_notice_shown": False,
    "microphone": None,
    "speech_model": "small",
    "source_lang": "ru",
    "target_lang": "en",
    "text_source_lang": None,
    "text_target_lang": None,
    "listening_device": None,
    "listening_mode": "window",
    "listening_window_pid": None,
    "listening_window_label": "",
    "listening_source_lang": None,
    "listening_target_lang": None,
}


def ensure_app_dirs():
    APP_DIR.mkdir(parents=True, exist_ok=True)
    MODELS_DIR.mkdir(parents=True, exist_ok=True)
    SPEECH_MODELS_DIR.mkdir(parents=True, exist_ok=True)
    TRANSLATION_MODELS_DIR.mkdir(parents=True, exist_ok=True)

    if not SETTINGS_FILE.exists():
        save_settings(DEFAULT_SETTINGS)

    if not HISTORY_FILE.exists():
        HISTORY_FILE.write_text("[]", encoding="utf-8")

    if not SCREEN_HISTORY_FILE.exists():
        SCREEN_HISTORY_FILE.write_text("[]", encoding="utf-8")

    if not LISTENING_HISTORY_FILE.exists():
        LISTENING_HISTORY_FILE.write_text("[]", encoding="utf-8")


def load_settings():
    if not SETTINGS_FILE.exists():
        return DEFAULT_SETTINGS.copy()

    try:
        data = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        return {**DEFAULT_SETTINGS, **data}
    except Exception:
        return DEFAULT_SETTINGS.copy()


def save_settings(settings):
    write_json(SETTINGS_FILE, settings)
