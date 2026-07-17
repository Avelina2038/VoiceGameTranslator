import logging
import os
import sys
import threading
from logging.handlers import RotatingFileHandler

from PySide6.QtWidgets import QApplication, QMessageBox

from app.config import APP_DIR
from app.translations import tr


LOGS_DIR = APP_DIR / "logs"
LOG_FILE = LOGS_DIR / "app.log"
_FALLBACK_STREAMS = []


def ensure_standard_streams():
    """Give GUI-only pythonw processes safe stdout/stderr targets."""
    for name in ("stdout", "stderr"):
        if getattr(sys, name) is not None:
            continue
        stream = open(os.devnull, "w", encoding="utf-8")
        _FALLBACK_STREAMS.append(stream)
        setattr(sys, name, stream)


def setup_logging():
    ensure_standard_streams()
    LOGS_DIR.mkdir(parents=True, exist_ok=True)

    logger = logging.getLogger("voice_game_translator")
    logger.setLevel(logging.INFO)
    logger.propagate = False

    if not logger.handlers:
        handler = RotatingFileHandler(
            LOG_FILE,
            maxBytes=1_000_000,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(
            logging.Formatter(
                "%(asctime)s | %(levelname)s | %(threadName)s | %(message)s"
            )
        )
        logger.addHandler(handler)

    return logger


def install_exception_hooks(logger, ui_language="en"):
    def main_exception_hook(error_type, error, traceback):
        if issubclass(error_type, KeyboardInterrupt):
            sys.__excepthook__(error_type, error, traceback)
            return

        logger.critical(
            "Unhandled application error",
            exc_info=(error_type, error, traceback),
        )

        if QApplication.instance() is not None:
            QMessageBox.critical(
                None,
                "Voice Game Translator",
                tr(
                    ui_language,
                    "unexpected_error",
                    error=error,
                    log_file=LOG_FILE,
                ),
            )

    def thread_exception_hook(args):
        logger.critical(
            "Unhandled background error",
            exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
        )

    sys.excepthook = main_exception_hook
    threading.excepthook = thread_exception_hook
