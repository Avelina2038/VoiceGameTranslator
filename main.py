import sys
import ctypes

from PySide6.QtCore import QLockFile, QTimer
from PySide6.QtWidgets import QApplication

from app.config import APP_DIR, ensure_app_dirs, load_settings
from app.autostart import sync_autostart
from app.diagnostics import install_exception_hooks, setup_logging
from app.runtime import configure_acceleration_runtime
from app.translations import tr

# CTranslate2 checks CUDA libraries while app.window is imported, so optional
# GPU runtime directories must be registered first.
configure_acceleration_runtime()

from app.window import MainWindow


APP_VERSION = "1.0.0"


def _activate_existing_window():
    try:
        user32 = ctypes.windll.user32
        window = user32.FindWindowW(None, "Voice Game Translator")
        if window:
            user32.ShowWindow(window, 9)
            user32.SetForegroundWindow(window)
    except Exception:
        pass


def main():
    ensure_app_dirs()
    logger = setup_logging()
    settings = load_settings()
    ui = settings.get("ui_language", "en")
    install_exception_hooks(logger, ui)

    background = "--background" in sys.argv
    smoke_test = "--smoke-test" in sys.argv
    internal_arguments = {"--background", "--smoke-test"}
    qt_arguments = [arg for arg in sys.argv if arg not in internal_arguments]
    app = QApplication(qt_arguments)
    app.setApplicationName("Voice Game Translator")
    app.setApplicationVersion(APP_VERSION)

    instance_lock = QLockFile(str(APP_DIR / "application.lock"))
    instance_lock.setStaleLockTime(30_000)
    if not instance_lock.tryLock(100):
        from PySide6.QtWidgets import QMessageBox

        _activate_existing_window()
        QMessageBox.information(
            None,
            "Voice Game Translator",
            tr(ui, "already_running"),
        )
        logger.info("A second application instance was prevented")
        return 0

    # Keep the lock alive for the complete Qt event loop.
    app.instance_lock = instance_lock
    logger.info("Application started")

    if not smoke_test:
        try:
            if not sync_autostart(settings.get("autostart", False)):
                logger.warning("Windows autostart state could not be synchronized")
        except Exception:
            logger.exception("Windows autostart synchronization failed")

    window = MainWindow()
    if smoke_test:
        window.show()
        QTimer.singleShot(1500, window.request_exit)
    elif background and not settings.get("first_launch", True):
        window.hide()
    else:
        window.show()

    exit_code = app.exec()
    logger.info("Application stopped with exit code %s", exit_code)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
