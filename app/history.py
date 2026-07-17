from datetime import datetime
import threading
from app.config import (
    HISTORY_FILE,
    LISTENING_HISTORY_FILE,
    SCREEN_HISTORY_FILE,
)
from app.storage import read_json, write_json


_HISTORY_LOCK = threading.RLock()


def load_history():
    return read_json(HISTORY_FILE, [])


def add_history(source_lang, target_lang, original, translated):
    with _HISTORY_LOCK:
        history = load_history()
        history.insert(0, {
            "time": datetime.now().strftime("%H:%M"),
            "source_lang": source_lang,
            "target_lang": target_lang,
            "original": original,
            "translated": translated,
        })
        write_json(HISTORY_FILE, history[:100])


def clear_history():
    with _HISTORY_LOCK:
        write_json(HISTORY_FILE, [])


def load_screen_history():
    return read_json(SCREEN_HISTORY_FILE, [])


def add_screen_history(source_lang, target_lang, original, translated):
    with _HISTORY_LOCK:
        history = load_screen_history()
        history.insert(0, {
            "time": datetime.now().strftime("%Y-%m-%d %H:%M"),
            "source_lang": source_lang,
            "target_lang": target_lang,
            "original": original,
            "translated": translated,
        })
        write_json(SCREEN_HISTORY_FILE, history[:30])


def clear_screen_history():
    with _HISTORY_LOCK:
        write_json(SCREEN_HISTORY_FILE, [])


def load_listening_history():
    return read_json(LISTENING_HISTORY_FILE, [])


def add_listening_history(source_lang, target_lang, original, translated):
    with _HISTORY_LOCK:
        history = load_listening_history()
        history.insert(0, {
            "time": datetime.now().strftime("%H:%M:%S"),
            "source_lang": source_lang,
            "target_lang": target_lang,
            "original": original,
            "translated": translated,
        })
        write_json(LISTENING_HISTORY_FILE, history[:100])


def clear_listening_history():
    with _HISTORY_LOCK:
        write_json(LISTENING_HISTORY_FILE, [])
