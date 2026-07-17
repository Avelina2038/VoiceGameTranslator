import tempfile
import threading
import keyboard
import ctypes
import logging
import os
import queue
import re
import shutil
import time
import numpy as np

from pathlib import Path

from PySide6.QtCore import Qt, Signal, QObject, QTimer, QSize
from PySide6.QtGui import (
    QAction, QColor, QIcon, QImage, QPainter, QPainterPath, QTextCursor
)
from PySide6.QtWidgets import (
    QMainWindow, QWidget, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
    QComboBox, QCheckBox, QFrame, QScrollArea, QMessageBox, QLineEdit,
    QSizePolicy, QProgressBar, QSlider, QApplication, QFileDialog, QTextEdit,
    QMenu, QSystemTrayIcon,
)

from app.config import APP_DIR, load_settings, save_settings
from app.styles import DARK_STYLE, LIGHT_STYLE
from app.models import (
    LANGUAGES, SPEECH_MODELS,
    DownloadCancelledError,
    delete_speech_model,
    download_speech_model,
    format_bytes,
    get_installed_translation_pairs,
    get_speech_model_size,
    get_total_models_size,
    get_translation_model_size,
    install_translation_pair,
    is_speech_model_installed,
    uninstall_translation_pair,
)
from app.recorder import AudioRecorder, AudioRecordingError, get_microphones
from app.speech import SpeechRecognizer, is_common_whisper_hallucination
from app.translator import OfflineTranslator
from app.history import (
    load_history, add_history, clear_history,
    load_screen_history, add_screen_history, clear_screen_history,
    load_listening_history, add_listening_history, clear_listening_history,
)
from app.paste import paste_text
from app.hotkeys import HotkeyManager
from app.sounds import SoundManager, resource_path
from app.translations import language_name, tr
from app.autostart import sync_autostart
from app.screen_overlay import ScreenTranslationOverlay
from app.screen_translate import (
    ScreenTextRecognizer, get_monitor_options, merge_ocr_lines,
    prepare_ocr_paragraphs,
)
from app.system_audio import (
    SystemAudioCaptureError,
    SystemAudioListener,
    get_loopback_devices,
)
from app.process_audio import (
    ProcessAudioCaptureError,
    ProcessAudioListener,
    get_capturable_windows,
    get_foreground_application,
    get_fullscreen_application,
)


LOGGER = logging.getLogger("voice_game_translator")


class PageScrollComboBox(QComboBox):
    """Do not change a closed selection with the page scroll wheel."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self.setMinimumContentsLength(8)
        self.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )

    def wheelEvent(self, event):
        if self.view().isVisible():
            super().wheelEvent(event)
            return
        event.ignore()


class DictationTextEdit(QTextEdit):
    """Text editor with a compact microphone button in its lower corner."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.dictation_button = QPushButton(self)
        self.dictation_button.setObjectName("MicButton")
        self.dictation_button.setFixedSize(32, 32)
        self.dictation_button.setIconSize(QSize(19, 19))
        self.dictation_button.raise_()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        margin = 10
        self.dictation_button.move(
            self.width() - self.dictation_button.width() - margin,
            self.height() - self.dictation_button.height() - margin,
        )
        self.dictation_button.raise_()


class DiskUsageBar(QWidget):
    """A compact stacked view of other files, app files, and free space."""

    def __init__(self, total, used, app_used, dark=True, parent=None):
        super().__init__(parent)
        self.total = max(1, int(total))
        self.used = max(0, min(int(used), self.total))
        self.app_used = max(0, min(int(app_used), self.used))
        self.dark = dark
        self.setFixedHeight(15)

    def paintEvent(self, event):
        del event
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        rect = self.rect().adjusted(0, 1, -1, -1)
        path = QPainterPath()
        path.addRoundedRect(rect, 7, 7)
        painter.setClipPath(path)

        free_color = QColor("#1a2230" if self.dark else "#e2e7f0")
        other_color = QColor("#3a4458" if self.dark else "#9aa7ba")
        app_color = QColor("#11c7ee" if self.dark else "#00a8cf")

        painter.fillRect(rect, free_color)
        used_width = round(rect.width() * self.used / self.total)
        if used_width > 0:
            painter.fillRect(
                rect.x(), rect.y(), used_width, rect.height(), other_color
            )

        app_width = round(rect.width() * self.app_used / self.total)
        if self.app_used and used_width:
            app_width = min(used_width, max(4, app_width))
            painter.fillRect(
                rect.x() + used_width - app_width,
                rect.y(),
                app_width,
                rect.height(),
                app_color,
            )

        painter.setClipping(False)
        painter.setPen(QColor("#30384c" if self.dark else "#cbd3e1"))
        painter.drawRoundedRect(rect, 7, 7)


class WorkerSignals(QObject):
    done = Signal(str, str, str)
    error = Signal(str)
    status = Signal(str)
    refresh = Signal()
    hotkey_preview = Signal(str)
    hotkey_saved = Signal(str)
    hotkey_cancelled = Signal()
    hotkey_pressed = Signal()
    screen_hotkey_pressed = Signal()
    screen_captured = Signal()
    screen_status = Signal(str)
    screen_done = Signal(str, str)
    screen_error = Signal(str)
    voice_error = Signal(str)
    voice_finished = Signal()
    model_download_progress = Signal(str, str)
    model_download_finished = Signal(str, bool, str)
    text_translation_done = Signal(str, str)
    text_translation_error = Signal(str)
    text_dictation_done = Signal(str)
    text_dictation_error = Signal(str)
    listening_status = Signal(str)
    listening_result = Signal(str, str)
    listening_error = Signal(str)
    listening_finished = Signal()
    wizard_progress = Signal(str)
    wizard_finished = Signal(bool, str)

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()

        self.settings = load_settings()

        self.recorder = AudioRecorder()
        self.text_recorder = AudioRecorder()
        self.system_audio_listener = SystemAudioListener()
        self.process_audio_listener = ProcessAudioListener()
        self.speech = SpeechRecognizer()
        self.listening_speech = SpeechRecognizer()
        self.listening_model_loading = False
        self.translator = OfflineTranslator()
        self.listening_translator = OfflineTranslator()
        self.hotkeys = HotkeyManager()
        self.screen_hotkeys = HotkeyManager()
        self.screen_recognizer = ScreenTextRecognizer()
        self.screen_overlay = ScreenTranslationOverlay()
        self.screen_overlay.set_position(
            self.settings.get("overlay_position_x", 1.0),
            self.settings.get("overlay_position_y", 1.0),
        )
        self.sounds = SoundManager(
            enabled=self.settings.get("sound_notifications", True),
            volume=self.settings.get("sound_volume", 70),
            parent=self,
        )
        self.recording = False
        self.voice_processing = False
        self.screen_processing = False
        self.active_downloads = 0
        self.download_cancellations = {}
        self.download_status = {}
        self.model_status_labels = {}
        self.is_closing = False
        self.exit_requested = False
        self.tray_paused = False
        self.screen_status_text = tr(
            self.settings.get("ui_language", "en"), "ready"
        )
        self.last_screen_original = ""
        self.last_screen_translation = ""
        self.last_voice_original = ""
        self.last_voice_translation = ""
        self.last_voice_paste_status = ""
        self.last_text_original = ""
        self.last_text_translation = ""
        self.text_processing = False
        self.text_dictation_recording = False
        self.text_dictation_processing = False
        self._text_before_dictation = ""
        self.listening_active = False
        self.listening_processing = False
        # Real-time translations are more useful than a delayed transcript.
        # Keep at most two recent phrases so a fast video cannot create a long
        # burst of stale overlays after playback stops.
        self.listening_audio_queue = queue.Queue(maxsize=2)
        self.last_listening_original = ""
        self.last_listening_translation = ""
        self.listening_status_text = tr(
            self.settings.get("ui_language", "en"), "listening_stopped"
        )
        self._last_listening_normalized = ""
        self.hotkey_capture_target = "voice"
        self._screen_was_visible = False
        self._screen_previous_foreground = None
        self._screen_result_show_overlay = True
        self.wizard_step = 0
        self.wizard_installing = False
        self.wizard_cancel_event = None

        self.capturing_hotkey = False
        self.pending_hotkey = []

        self.setWindowTitle("Voice Game Translator")
        self.setMinimumSize(560, 760)
        self.resize(600, 820)

        self.signals = WorkerSignals()
        self.signals.done.connect(self.on_translation_done)
        self.signals.error.connect(self.show_error)
        self.signals.status.connect(self.set_status)
        self.signals.refresh.connect(self.refresh_current_view)
        self.signals.hotkey_preview.connect(self.update_hotkey_preview)
        self.signals.hotkey_saved.connect(self.save_captured_hotkey)
        self.signals.hotkey_cancelled.connect(self.cancel_hotkey_capture)
        self.signals.hotkey_pressed.connect(self.toggle_recording)
        self.signals.screen_hotkey_pressed.connect(self.begin_screen_translation)
        self.signals.screen_captured.connect(self.on_screen_captured)
        self.signals.screen_status.connect(self.on_screen_status)
        self.signals.screen_done.connect(self.on_screen_translation_done)
        self.signals.screen_error.connect(self.on_screen_translation_error)
        self.signals.voice_error.connect(self.show_voice_error)
        self.signals.voice_finished.connect(self.on_voice_processing_finished)
        self.signals.model_download_progress.connect(
            self.on_model_download_progress
        )
        self.signals.model_download_finished.connect(
            self.on_model_download_finished
        )
        self.signals.text_translation_done.connect(
            self.on_text_translation_done
        )
        self.signals.text_translation_error.connect(
            self.on_text_translation_error
        )
        self.signals.text_dictation_done.connect(self.on_text_dictation_done)
        self.signals.text_dictation_error.connect(self.on_text_dictation_error)
        self.signals.listening_status.connect(self.on_listening_status)
        self.signals.listening_result.connect(self.on_listening_result)
        self.signals.listening_error.connect(self.on_listening_error)
        self.signals.listening_finished.connect(self.on_listening_finished)
        self.signals.wizard_progress.connect(self.on_wizard_progress)
        self.signals.wizard_finished.connect(self.on_wizard_finished)

        self.current_view = "translator"

        self.apply_theme()
        self.build_root()
        self.setup_system_tray()
        self.register_hotkey()
        self.register_screen_hotkey()

        if self.settings.get("first_launch", True):
            self.show_first_run_wizard(0)
        else:
            self.show_translator_view()

    def apply_theme(self):
        style = DARK_STYLE if self.settings["theme"] == "dark" else LIGHT_STYLE
        icons_directory = resource_path("assets/icons")
        style = re.sub(
            r"url\(assets/icons/([^)]+)\)",
            lambda match: (
                f'url("{(icons_directory / match.group(1)).as_posix()}")'
            ),
            style,
        )
        self.setStyleSheet(style)
        if hasattr(self, "record_btn"):
            self._set_record_button_state(self.recording)
        if hasattr(self, "text_dictation_button"):
            self._set_dictation_button_state(self.text_dictation_recording)

    def setup_system_tray(self):
        self.tray_icon = None
        if not QSystemTrayIcon.isSystemTrayAvailable():
            return

        icon_path = self._icon_path("app.ico")
        icon = QIcon(icon_path)
        if icon.isNull():
            icon = QIcon(self._icon_path("mic-on-accent.svg"))
        self.setWindowIcon(icon)

        self.tray_icon = QSystemTrayIcon(icon, self)
        self.tray_icon.activated.connect(self._on_tray_activated)
        self._rebuild_tray_menu()
        self.tray_icon.show()
        QApplication.instance().setQuitOnLastWindowClosed(False)

    def _rebuild_tray_menu(self):
        if self.tray_icon is None:
            return
        ui = self.settings.get("ui_language", "en")
        menu = QMenu()
        open_action = QAction(tr(ui, "tray_open"), menu)
        open_action.triggered.connect(self.restore_from_tray)
        self.tray_pause_action = QAction(
            tr(ui, "tray_resume" if self.tray_paused else "tray_pause"),
            menu,
        )
        self.tray_pause_action.triggered.connect(self.toggle_tray_pause)
        exit_action = QAction(tr(ui, "tray_exit"), menu)
        exit_action.triggered.connect(self.request_exit)
        menu.addAction(open_action)
        menu.addAction(self.tray_pause_action)
        menu.addSeparator()
        menu.addAction(exit_action)
        self.tray_icon.setContextMenu(menu)
        self.tray_icon.setToolTip(
            tr(ui, "tray_paused" if self.tray_paused else "tray_running")
        )

    def _on_tray_activated(self, reason):
        if reason in (
            QSystemTrayIcon.ActivationReason.Trigger,
            QSystemTrayIcon.ActivationReason.DoubleClick,
        ):
            self.restore_from_tray()

    def restore_from_tray(self):
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def toggle_tray_pause(self):
        self.tray_paused = not self.tray_paused
        if self.tray_paused:
            if self.listening_active:
                self.stop_continuous_listening()
            self.hotkeys.unregister()
            self.screen_hotkeys.unregister()
        else:
            self.register_hotkey()
            self.register_screen_hotkey()
        self._rebuild_tray_menu()

    def request_exit(self):
        self.exit_requested = True
        self.close()
        QApplication.instance().quit()

    def _icon_path(self, filename):
        return str(resource_path(f"assets/icons/{filename}"))

    def _set_record_button_state(self, recording):
        ui = self.settings.get("ui_language", "en")
        if recording:
            self.record_btn.setIcon(
                QIcon(self._icon_path("stop-on-accent.svg"))
            )
            self.record_btn.setText(
                tr(
                    ui,
                    "record_stop",
                    hotkey=self.settings["hotkey"].upper(),
                )
            )
        else:
            self.record_btn.setIcon(
                QIcon(self._icon_path("mic-on-accent.svg"))
            )
            self.record_btn.setText(
                tr(
                    ui,
                    "record_start",
                    hotkey=self.settings["hotkey"].upper(),
                )
            )
        self.record_btn.setIconSize(QSize(19, 19))

    def _set_dictation_button_state(self, recording):
        theme = self.settings.get("theme", "dark")
        filename = (
            f"stop-outline-{theme}.svg"
            if recording
            else f"mic-outline-{theme}.svg"
        )
        self.text_dictation_button.setText("")
        self.text_dictation_button.setIcon(QIcon(self._icon_path(filename)))
        self.text_dictation_button.setIconSize(QSize(19, 19))

    def build_root(self):
        self.root = QWidget()
        self.setCentralWidget(self.root)

        self.root_layout = QVBoxLayout(self.root)
        self.root_layout.setContentsMargins(18, 18, 18, 18)
        self.root_layout.setSpacing(12)

        header = QHBoxLayout()

        self.title_label = QLabel("●  VOICE GAME TRANSLATOR   v1.0")
        self.title_label.setObjectName("Title")

        self.settings_btn = QPushButton("⚙")
        self.settings_btn.setObjectName("Secondary")
        self.settings_btn.setFixedSize(46, 42)
        self.settings_btn.clicked.connect(self.show_settings_view)

        header.addWidget(self.title_label)
        header.addStretch()
        header.addWidget(self.settings_btn)

        self.root_layout.addLayout(header)

        self.mode_tabs = QFrame()
        mode_tabs_layout = QHBoxLayout(self.mode_tabs)
        mode_tabs_layout.setContentsMargins(0, 0, 0, 0)
        mode_tabs_layout.setSpacing(8)

        ui_language = self.settings.get("ui_language", "en")
        self.voice_tab_btn = QPushButton(
            f"🎤 {tr(ui_language, 'voice_tab_short')}"
        )
        self.screen_tab_btn = QPushButton(
            f"🖥 {tr(ui_language, 'screen_tab_short')}"
        )
        self.listening_tab_btn = QPushButton(
            f"🎧 {tr(ui_language, 'listening_tab_short')}"
        )
        self.text_tab_btn = QPushButton(
            f"⌨ {tr(ui_language, 'text_tab_short')}"
        )
        self.voice_tab_btn.clicked.connect(self.show_translator_view)
        self.screen_tab_btn.clicked.connect(self.show_screen_view)
        self.text_tab_btn.clicked.connect(self.show_text_view)
        self.listening_tab_btn.clicked.connect(self.show_listening_view)

        mode_tabs_layout.addWidget(self.voice_tab_btn)
        mode_tabs_layout.addWidget(self.screen_tab_btn)
        mode_tabs_layout.addWidget(self.listening_tab_btn)
        mode_tabs_layout.addWidget(self.text_tab_btn)
        self.root_layout.addWidget(self.mode_tabs)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)

        self.page = QWidget()
        self.page_layout = QVBoxLayout(self.page)
        self.page_layout.setContentsMargins(4, 4, 4, 4)
        self.page_layout.setSpacing(14)

        self.scroll.setWidget(self.page)
        self.root_layout.addWidget(self.scroll)

    def clear_page(self):
        while self.page_layout.count():
            item = self.page_layout.takeAt(0)
            widget = item.widget()
            layout = item.layout()

            if widget:
                widget.deleteLater()

            if layout:
                self.clear_layout(layout)

    def clear_layout(self, layout):
        while layout.count():
            item = layout.takeAt(0)
            widget = item.widget()
            child_layout = item.layout()

            if widget:
                widget.deleteLater()

            if child_layout:
                self.clear_layout(child_layout)

    def card(self):
        frame = QFrame()
        frame.setObjectName("Card")
        frame.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Maximum)

        layout = QVBoxLayout(frame)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        return frame, layout

    def section(self, text):
        label = QLabel(text)
        label.setObjectName("SectionTitle")
        return label

    def register_hotkey(self):
        try:
            self.hotkeys.register(
                self.settings["hotkey"],
                self.signals.hotkey_pressed.emit,
            )
        except Exception as e:
            LOGGER.exception("Voice hotkey registration failed")
            self.statusBar().showMessage(
                tr(
                    self.settings.get("ui_language", "en"),
                    "hotkey_register_error",
                    error=e,
                ),
                6000,
            )

    def register_screen_hotkey(self):
        try:
            self.screen_hotkeys.register(
                self.settings.get("screen_hotkey", "f9"),
                self.signals.screen_hotkey_pressed.emit,
            )
        except Exception as e:
            LOGGER.exception("Screen hotkey registration failed")
            self.statusBar().showMessage(
                tr(
                    self.settings.get("ui_language", "en"),
                    "hotkey_register_error",
                    error=e,
                ),
                6000,
            )

    def refresh_current_view(self):
        if self.current_view == "models":
            self.show_models_view()
        elif self.current_view == "settings":
            self.show_settings_view()
        elif self.current_view == "screen":
            self.show_screen_view()
        elif self.current_view == "text":
            self.show_text_view()
        elif self.current_view == "listening":
            self.show_listening_view()
        else:
            self.show_translator_view()

    def update_mode_tabs(self, active_mode):
        self.mode_tabs.setVisible(
            active_mode in {"voice", "screen", "listening", "text"}
        )
        self.voice_tab_btn.setObjectName(
            "" if active_mode == "voice" else "Secondary"
        )
        self.screen_tab_btn.setObjectName(
            "" if active_mode == "screen" else "Secondary"
        )
        self.listening_tab_btn.setObjectName(
            "" if active_mode == "listening" else "Secondary"
        )
        self.text_tab_btn.setObjectName(
            "" if active_mode == "text" else "Secondary"
        )
        for button in (
            self.voice_tab_btn,
            self.screen_tab_btn,
            self.listening_tab_btn,
            self.text_tab_btn,
        ):
            button.style().unpolish(button)
            button.style().polish(button)

    # ---------------- TRANSLATOR VIEW ----------------

    def show_translator_view(self):
        self.settings_btn.setEnabled(True)
        self.current_view = "translator"
        self.update_mode_tabs("voice")
        self.clear_page()
        ui = self.settings.get("ui_language", "en")

        self.page_layout.addWidget(self.section(tr(ui, "translation_direction")))

        lang_row = QHBoxLayout()
        lang_row.setSpacing(10)

        self.source_combo = PageScrollComboBox()
        self.target_combo = PageScrollComboBox()

        for code, name in LANGUAGES.items():
            del name
            display_name = language_name(ui, code)
            self.source_combo.addItem(f"{code.upper()}  {display_name}", code)
            self.target_combo.addItem(f"{code.upper()}  {display_name}", code)

        self.source_combo.setCurrentIndex(self.source_combo.findData(self.settings["source_lang"]))
        self.target_combo.setCurrentIndex(self.target_combo.findData(self.settings["target_lang"]))

        self.source_combo.currentIndexChanged.connect(self.save_language_choice)
        self.target_combo.currentIndexChanged.connect(self.save_language_choice)

        swap_btn = QPushButton("⇄")
        swap_btn.setObjectName("SwapButton")
        swap_btn.setFixedWidth(48)
        swap_btn.clicked.connect(self.swap_languages)

        lang_row.addWidget(self.source_combo, 1)
        lang_row.addWidget(swap_btn)
        lang_row.addWidget(self.target_combo, 1)

        self.page_layout.addLayout(lang_row)

        self.model_status = QLabel("")
        self.page_layout.addWidget(self.model_status)
        self.update_model_status()

        status_card, status_layout = self.card()
        status_card.setMinimumHeight(105)

        self.status_label = QLabel(f"● {tr(ui, 'ready')}")
        self.status_label.setAlignment(Qt.AlignCenter)
        status_layout.addWidget(self.status_label)

        self.page_layout.addWidget(status_card)

        preview_card, preview_layout = self.card()

        self.original_label = QLabel(
            f"{tr(ui, 'original')}\n{self.last_voice_original or '—'}"
        )
        self.original_label.setWordWrap(True)

        translated_preview = self.last_voice_translation or "—"
        translated_heading = tr(ui, "translated")
        if self.last_voice_paste_status:
            translated_heading += f" — {self.last_voice_paste_status}"
        self.translated_label = QLabel(
            f"{translated_heading}\n{translated_preview}"
        )
        self.translated_label.setWordWrap(True)

        preview_layout.addWidget(self.original_label)
        preview_layout.addWidget(self.translated_label)

        self.page_layout.addWidget(preview_card)

        self.record_btn = QPushButton(
            tr(
                ui,
                "record_start",
                hotkey=self.settings["hotkey"].upper(),
            )
        )
        self.record_btn.setMinimumHeight(56)
        self.record_btn.clicked.connect(self.toggle_recording)
        self._set_record_button_state(self.recording)
        self.page_layout.addWidget(self.record_btn)

        hint = QLabel(
            tr(
                ui,
                "record_hint",
                hotkey=self.settings["hotkey"].upper(),
            )
        )
        hint.setAlignment(Qt.AlignCenter)
        hint.setWordWrap(True)
        self.page_layout.addWidget(hint)

        self.page_layout.addSpacing(10)

        hist_header = QHBoxLayout()

        hist_title = QLabel(
            tr(ui, "translation_history", count=len(load_history()))
        )
        hist_title.setObjectName("SectionTitle")

        clear_btn = QPushButton(tr(ui, "clear"))
        clear_btn.setObjectName("Secondary")
        clear_btn.setFixedWidth(90)
        clear_btn.clicked.connect(self.clear_history_ui)

        hist_header.addWidget(hist_title)
        hist_header.addStretch()
        hist_header.addWidget(clear_btn)

        self.page_layout.addLayout(hist_header)

        history_card, history_layout = self.card()
        history_card.setMinimumHeight(230)

        self.history_layout = history_layout
        self.render_history()

        self.page_layout.addWidget(history_card)
        self.page_layout.addStretch()

    def update_model_status(self):
        ui = self.settings.get("ui_language", "en")
        installed = get_installed_translation_pairs()
        pair = (self.settings["source_lang"], self.settings["target_lang"])

        if pair in installed:
            self.model_status.setText(
                f"● {pair[0].upper()} → {pair[1].upper()} — "
                f"{tr(ui, 'offline_ready')}"
            )
        else:
            self.model_status.setText(
                f"⚠ {pair[0].upper()} → {pair[1].upper()} — "
                f"{tr(ui, 'pair_not_installed')}"
            )

    def save_language_choice(self):
        self.settings["source_lang"] = self.source_combo.currentData()
        self.settings["target_lang"] = self.target_combo.currentData()
        save_settings(self.settings)
        self.update_model_status()

    def swap_languages(self):
        src = self.source_combo.currentData()
        dst = self.target_combo.currentData()

        self.source_combo.setCurrentIndex(self.source_combo.findData(dst))
        self.target_combo.setCurrentIndex(self.target_combo.findData(src))

    def render_history(self):
        while self.history_layout.count():
            item = self.history_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        history = load_history()

        if not history:
            empty = QLabel(
                tr(self.settings.get("ui_language", "en"), "no_translations")
            )
            self.history_layout.addWidget(empty)
            return

        for item in history[:20]:
            label = QLabel(
                f"{item['source_lang'].upper()}  {item['original']}\n"
                f"{item['target_lang'].upper()}  {item['translated']}        {item['time']}"
            )
            label.setWordWrap(True)
            self.history_layout.addWidget(label)

    def clear_history_ui(self):
        clear_history()
        self.show_translator_view()

    # ---------------- SCREEN TRANSLATOR VIEW ----------------

    def show_screen_view(self):
        self.current_view = "screen"
        self.update_mode_tabs("screen")
        self.clear_page()
        ui = self.settings.get("ui_language", "en")

        screen_source = self.settings["target_lang"]
        screen_target = self.settings["source_lang"]
        monitor_index = self.settings.get("screen_monitor", 1)
        screen_hotkey = self.settings.get("screen_hotkey", "f9").upper()

        self.page_layout.addWidget(
            self.section(tr(ui, "screen_translation_section"))
        )

        direction_card, direction_layout = self.card()
        direction_layout.addWidget(
            QLabel(
                tr(
                    ui,
                    "screen_reverse_direction",
                    source=screen_source.upper(),
                    target=screen_target.upper(),
                )
            )
        )
        direction_layout.addWidget(
            QLabel(
                tr(
                    ui,
                    "monitor_hotkey_fullscreen",
                    monitor=monitor_index,
                    hotkey=screen_hotkey,
                )
            )
        )
        self.page_layout.addWidget(direction_card)

        status_card, status_layout = self.card()
        self.screen_status_label = QLabel(f"● {self.screen_status_text}")
        self.screen_status_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        status_layout.addWidget(self.screen_status_label)
        self.page_layout.addWidget(status_card)

        capture_btn = QPushButton(
            "🖥  " + tr(ui, "capture_screen", hotkey=screen_hotkey)
        )
        capture_btn.setMinimumHeight(56)
        capture_btn.setEnabled(not self.screen_processing)
        capture_btn.clicked.connect(self.begin_screen_translation)
        self.page_layout.addWidget(capture_btn)

        image_actions = QHBoxLayout()
        image_actions.setSpacing(8)

        clipboard_btn = QPushButton(tr(ui, "paste_image_clipboard"))
        clipboard_btn.setObjectName("Secondary")
        clipboard_btn.setEnabled(not self.screen_processing)
        clipboard_btn.clicked.connect(self.translate_clipboard_image)

        file_btn = QPushButton(tr(ui, "choose_image_file"))
        file_btn.setObjectName("Secondary")
        file_btn.setEnabled(not self.screen_processing)
        file_btn.clicked.connect(self.translate_image_file)

        image_actions.addWidget(clipboard_btn, 1)
        image_actions.addWidget(file_btn, 1)
        self.page_layout.addLayout(image_actions)

        hint = QLabel(tr(ui, "screen_hint"))
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hint.setWordWrap(True)
        self.page_layout.addWidget(hint)

        translated_card, translated_layout = self.card()
        translated_header = QHBoxLayout()
        translated_header.addWidget(self.section(
            tr(ui, "translated_result", target=screen_target.upper())
        ))
        translated_header.addStretch()
        copy_btn = QPushButton(tr(ui, "copy_all"))
        copy_btn.setObjectName("Secondary")
        copy_btn.setEnabled(bool(self.last_screen_translation))
        copy_btn.clicked.connect(self.copy_screen_translation)
        translated_header.addWidget(copy_btn)
        translated_layout.addLayout(translated_header)

        self.screen_translation_label = QLabel(
            self.last_screen_translation or tr(ui, "translation_placeholder")
        )
        self.screen_translation_label.setWordWrap(True)
        self.screen_translation_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        translated_layout.addWidget(self.screen_translation_label)
        self.page_layout.addWidget(translated_card)

        original_card, original_layout = self.card()
        original_layout.addWidget(self.section(
            tr(ui, "ocr_source", source=screen_source.upper())
        ))
        self.screen_original_label = QLabel(
            self.last_screen_original or tr(ui, "no_screen_capture")
        )
        self.screen_original_label.setWordWrap(True)
        self.screen_original_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        original_layout.addWidget(self.screen_original_label)
        self.page_layout.addWidget(original_card)

        history_header = QHBoxLayout()
        history_header.addWidget(self.section(
            tr(ui, "screen_history", count=len(load_screen_history()))
        ))
        history_header.addStretch()
        clear_screen_history_btn = QPushButton(tr(ui, "clear"))
        clear_screen_history_btn.setObjectName("Secondary")
        clear_screen_history_btn.clicked.connect(self.clear_screen_history_ui)
        history_header.addWidget(clear_screen_history_btn)
        self.page_layout.addLayout(history_header)

        for item in load_screen_history()[:10]:
            history_card, history_layout = self.card()
            history_text = QLabel(
                f"{item['source_lang'].upper()} → {item['target_lang'].upper()}  "
                f"{item['time']}\n{item['translated']}"
            )
            history_text.setWordWrap(True)
            history_layout.addWidget(history_text)
            self.page_layout.addWidget(history_card)

        self.page_layout.addStretch()

    def copy_screen_translation(self):
        if self.last_screen_translation:
            QApplication.clipboard().setText(self.last_screen_translation)
            self.on_screen_status(
                tr(
                    self.settings.get("ui_language", "en"),
                    "copied_to_clipboard",
                )
            )

    def clear_screen_history_ui(self):
        clear_screen_history()
        self.show_screen_view()

    # ---------------- CONTINUOUS LISTENING VIEW ----------------

    def show_listening_view(self):
        self.current_view = "listening"
        self.update_mode_tabs("listening")
        self.clear_page()
        ui = self.settings.get("ui_language", "en")

        self.page_layout.addWidget(
            self.section(tr(ui, "continuous_listening_section"))
        )

        direction_row = QHBoxLayout()
        direction_row.setSpacing(10)
        self.listening_source_combo = PageScrollComboBox()
        self.listening_target_combo = PageScrollComboBox()
        for code in LANGUAGES:
            display_name = language_name(ui, code)
            self.listening_source_combo.addItem(
                f"{code.upper()}  {display_name}", code
            )
            self.listening_target_combo.addItem(
                f"{code.upper()}  {display_name}", code
            )

        source = (
            self.settings.get("listening_source_lang")
            or self.settings["target_lang"]
        )
        target = (
            self.settings.get("listening_target_lang")
            or self.settings["source_lang"]
        )
        self.listening_source_combo.setCurrentIndex(
            self.listening_source_combo.findData(source)
        )
        self.listening_target_combo.setCurrentIndex(
            self.listening_target_combo.findData(target)
        )
        self.listening_source_combo.currentIndexChanged.connect(
            self.save_listening_choice
        )
        self.listening_target_combo.currentIndexChanged.connect(
            self.save_listening_choice
        )

        swap_button = QPushButton("⇄")
        swap_button.setObjectName("SwapButton")
        swap_button.setFixedWidth(48)
        swap_button.clicked.connect(self.swap_listening_languages)
        direction_row.addWidget(self.listening_source_combo, 1)
        direction_row.addWidget(swap_button)
        direction_row.addWidget(self.listening_target_combo, 1)
        self.page_layout.addLayout(direction_row)

        source_card, source_layout = self.card()
        source_layout.addWidget(self.section(tr(ui, "listening_audio_source")))
        self.listening_mode_combo = PageScrollComboBox()
        for key in ("fullscreen", "window", "foreground", "system"):
            self.listening_mode_combo.addItem(
                tr(ui, f"listening_mode_{key}"), key
            )
        mode = self.settings.get("listening_mode", "window")
        mode_index = self.listening_mode_combo.findData(mode)
        self.listening_mode_combo.setCurrentIndex(max(0, mode_index))
        self.listening_mode_combo.currentIndexChanged.connect(
            self.change_listening_mode
        )
        source_layout.addWidget(self.listening_mode_combo)

        self._listening_windows = []
        self.listening_window_combo = None
        if mode == "window":
            window_row = QHBoxLayout()
            self.listening_window_combo = PageScrollComboBox()
            self._listening_windows = get_capturable_windows(
                exclude_pid=os.getpid()
            )
            for window in self._listening_windows:
                self.listening_window_combo.addItem(
                    window["label"], window["pid"]
                )
            saved_pid = self.settings.get("listening_window_pid")
            saved_label = self.settings.get("listening_window_label", "")
            selected = self.listening_window_combo.findData(saved_pid)
            if selected < 0 and saved_label:
                selected = self.listening_window_combo.findText(saved_label)
            if selected >= 0:
                self.listening_window_combo.setCurrentIndex(selected)
            self.listening_window_combo.currentIndexChanged.connect(
                self.save_listening_choice
            )
            refresh_button = QPushButton(tr(ui, "refresh_windows"))
            refresh_button.setObjectName("Secondary")
            refresh_button.clicked.connect(self.refresh_listening_windows)
            window_row.addWidget(self.listening_window_combo, 1)
            window_row.addWidget(refresh_button)
            source_layout.addLayout(window_row)

        source_hint = QLabel(tr(ui, f"listening_mode_{mode}_hint"))
        source_hint.setWordWrap(True)
        source_layout.addWidget(source_hint)
        self.page_layout.addWidget(source_card)

        controls_enabled = not self.listening_active
        self.listening_source_combo.setEnabled(controls_enabled)
        self.listening_target_combo.setEnabled(controls_enabled)
        self.listening_mode_combo.setEnabled(controls_enabled)
        if self.listening_window_combo is not None:
            self.listening_window_combo.setEnabled(controls_enabled)
        swap_button.setEnabled(controls_enabled)

        status_card, status_layout = self.card()
        self.listening_status_label = QLabel(
            f"● {self.listening_status_text}"
        )
        self.listening_status_label.setAlignment(Qt.AlignCenter)
        self.listening_status_label.setWordWrap(True)
        self.listening_status_label.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Preferred,
        )
        status_layout.addWidget(self.listening_status_label)
        self.page_layout.addWidget(status_card)

        self.listening_start_button = QPushButton(
            tr(
                ui,
                "stop_continuous_listening"
                if self.listening_active
                else "start_continuous_listening",
            )
        )
        self.listening_start_button.setMinimumHeight(54)
        self.listening_start_button.setSizePolicy(
            QSizePolicy.Policy.Ignored,
            QSizePolicy.Policy.Fixed,
        )
        self.listening_start_button.clicked.connect(
            self.toggle_continuous_listening
        )
        self.listening_start_button.setEnabled(
            self.listening_active
            or (
                not self.listening_processing
                and (mode != "window" or bool(self._listening_windows))
            )
        )
        self.page_layout.addWidget(self.listening_start_button)

        hint = QLabel(tr(ui, "continuous_listening_hint"))
        hint.setAlignment(Qt.AlignCenter)
        hint.setWordWrap(True)
        self.page_layout.addWidget(hint)

        result_card, result_layout = self.card()
        self.listening_original_label = QLabel(
            f"{tr(ui, 'heard_original')}\n"
            f"{self.last_listening_original or '—'}"
        )
        self.listening_original_label.setWordWrap(True)
        self.listening_translation_label = QLabel(
            f"{tr(ui, 'translated')}\n"
            f"{self.last_listening_translation or '—'}"
        )
        self.listening_translation_label.setWordWrap(True)
        result_layout.addWidget(self.listening_original_label)
        result_layout.addWidget(self.listening_translation_label)
        self.page_layout.addWidget(result_card)

        history_header = QHBoxLayout()
        history_header.addWidget(
            self.section(
                tr(
                    ui,
                    "listening_history",
                    count=len(load_listening_history()),
                )
            )
        )
        history_header.addStretch()
        clear_button = QPushButton(tr(ui, "clear"))
        clear_button.setObjectName("Secondary")
        clear_button.clicked.connect(self.clear_listening_history_ui)
        history_header.addWidget(clear_button)
        self.page_layout.addLayout(history_header)

        history_card, self.listening_history_layout = self.card()
        self.render_listening_history()
        self.page_layout.addWidget(history_card)
        self.page_layout.addStretch()
        self._preload_listening_model()

    def _preload_listening_model(self):
        model_name = self.settings.get("speech_model", "small")
        if (
            self.listening_model_loading
            or not is_speech_model_installed(model_name)
            or (
                self.listening_speech.model is not None
                and self.listening_speech.model_name == model_name
            )
        ):
            return

        self.listening_model_loading = True

        def work():
            try:
                self.listening_speech.load_model(model_name)
                self.listening_speech.warm_up()
                LOGGER.info(
                    "Listening Whisper %s preloaded on %s",
                    model_name,
                    self.listening_speech.device,
                )
            except Exception as error:
                LOGGER.warning("Listening model preload failed: %s", error)
            finally:
                self.listening_model_loading = False

        threading.Thread(
            target=work,
            daemon=True,
            name="listening-model-preload",
        ).start()

    def save_listening_choice(self):
        if not hasattr(self, "listening_source_combo"):
            return
        self.settings["listening_source_lang"] = (
            self.listening_source_combo.currentData()
        )
        self.settings["listening_target_lang"] = (
            self.listening_target_combo.currentData()
        )
        if hasattr(self, "listening_mode_combo"):
            self.settings["listening_mode"] = (
                self.listening_mode_combo.currentData()
            )
        if self.listening_window_combo is not None:
            self.settings["listening_window_pid"] = (
                self.listening_window_combo.currentData()
            )
            self.settings["listening_window_label"] = (
                self.listening_window_combo.currentText()
            )
        save_settings(self.settings)

    def change_listening_mode(self):
        if self.listening_active:
            return
        self.settings["listening_mode"] = self.listening_mode_combo.currentData()
        save_settings(self.settings)
        self.show_listening_view()

    def refresh_listening_windows(self):
        self.save_listening_choice()
        self.show_listening_view()

    def swap_listening_languages(self):
        source = self.listening_source_combo.currentData()
        target = self.listening_target_combo.currentData()
        self.listening_source_combo.setCurrentIndex(
            self.listening_source_combo.findData(target)
        )
        self.listening_target_combo.setCurrentIndex(
            self.listening_target_combo.findData(source)
        )

    def render_listening_history(self):
        while self.listening_history_layout.count():
            item = self.listening_history_layout.takeAt(0)
            widget = item.widget()
            if widget:
                widget.deleteLater()

        ui = self.settings.get("ui_language", "en")
        history = load_listening_history()
        if not history:
            self.listening_history_layout.addWidget(
                QLabel(tr(ui, "no_listening_translations"))
            )
            return

        for item in history[:20]:
            text = QLabel(
                f"{item['source_lang'].upper()}  {item['original']}\n"
                f"{item['target_lang'].upper()}  {item['translated']}"
                f"        {item['time']}"
            )
            text.setWordWrap(True)
            self.listening_history_layout.addWidget(text)

    def clear_listening_history_ui(self):
        clear_listening_history()
        self.show_listening_view()

    def toggle_continuous_listening(self):
        if self.listening_active:
            self.stop_continuous_listening()
        else:
            self.start_continuous_listening()

    def start_continuous_listening(self):
        ui = self.settings.get("ui_language", "en")
        if self.listening_processing:
            self.on_listening_status(tr(ui, "finishing_last_phrase"))
            return
        speech_model = self.settings["speech_model"]
        if not is_speech_model_installed(speech_model):
            self.on_listening_error(
                tr(
                    ui,
                    "speech_model_missing",
                    model=speech_model.capitalize(),
                )
            )
            return

        source = self.listening_source_combo.currentData()
        target = self.listening_target_combo.currentData()
        if (
            source != target
            and (source, target) not in get_installed_translation_pairs()
        ):
            self.on_listening_error(
                tr(
                    ui,
                    "translation_model_missing",
                    source=source.upper(),
                    target=target.upper(),
                )
            )
            return

        mode = self.listening_mode_combo.currentData()
        process_window = None
        device_index = None
        if mode == "window":
            pid = (
                self.listening_window_combo.currentData()
                if self.listening_window_combo is not None else None
            )
            process_window = next(
                (item for item in self._listening_windows if item["pid"] == pid),
                None,
            )
        elif mode == "foreground":
            process_window = get_foreground_application(exclude_pid=os.getpid())
        elif mode == "fullscreen":
            process_window = get_fullscreen_application(exclude_pid=os.getpid())
        else:
            try:
                devices = get_loopback_devices()
                device = next(
                    (item for item in devices if item["default"]),
                    devices[0] if devices else None,
                )
                device_index = device["index"] if device else None
            except Exception:
                device_index = None

        if mode == "system" and device_index is None:
            self.on_listening_error(tr(ui, "no_system_audio_device"))
            return
        if mode != "system" and process_window is None:
            self.on_listening_error(tr(ui, "no_listening_application"))
            return

        self.save_listening_choice()
        while not self.listening_audio_queue.empty():
            try:
                self.listening_audio_queue.get_nowait()
            except queue.Empty:
                break

        self.listening_active = True
        self.listening_processing = True
        self.listening_status_text = tr(ui, "starting_continuous_listening")
        self._last_listening_normalized = ""
        self.show_listening_view()

        try:
            if mode == "system":
                self.system_audio_listener.start(
                    device_index,
                    self._queue_listening_segment,
                    lambda message: self._emit_worker_signal(
                        "listening_error", message
                    ),
                )
            else:
                self.process_audio_listener.start(
                    process_window["pid"],
                    self._queue_listening_segment,
                    lambda message: self._emit_worker_signal(
                        "listening_error", message
                    ),
                )
                self.listening_status_text = tr(
                    ui,
                    "listening_to_application",
                    application=process_window["label"],
                )
                self.on_listening_status(self.listening_status_text)
        except (SystemAudioCaptureError, ProcessAudioCaptureError, Exception) as error:
            self.on_listening_error(str(error))
            return

        self.sounds.play("record_start")
        threading.Thread(
            target=self._process_listening_queue,
            args=(source, target),
            daemon=True,
            name="continuous-listening-translator",
        ).start()

    def stop_continuous_listening(self):
        if not self.listening_active:
            return
        ui = self.settings.get("ui_language", "en")
        self.listening_status_text = tr(ui, "stopping_continuous_listening")
        self.on_listening_status(self.listening_status_text)
        self.system_audio_listener.stop()
        self.process_audio_listener.stop()
        self.listening_active = False
        self.listening_status_text = tr(ui, "listening_stopped")
        self.sounds.play("processing")
        self.show_listening_view()

    def _queue_listening_segment(self, audio):
        if not self.listening_active:
            return
        queued_item = (time.monotonic(), audio)
        try:
            self.listening_audio_queue.put_nowait(queued_item)
        except queue.Full:
            try:
                self.listening_audio_queue.get_nowait()
            except queue.Empty:
                pass
            try:
                self.listening_audio_queue.put_nowait(queued_item)
            except queue.Full:
                pass

    def _process_listening_queue(self, source, target):
        ui = self.settings.get("ui_language", "en")
        try:
            self._emit_worker_signal(
                "listening_status",
                tr(ui, "loading_speech_model")
            )
            self.listening_speech.load_model(self.settings["speech_model"])
            if self.is_closing:
                return
            self._emit_worker_signal(
                "listening_status", tr(ui, "listening_to_system")
            )

            while self.listening_active or not self.listening_audio_queue.empty():
                if self.is_closing:
                    break
                try:
                    captured_at, audio = self.listening_audio_queue.get(timeout=0.3)
                except queue.Empty:
                    continue

                if time.monotonic() - captured_at > 4.0:
                    LOGGER.info("Dropped a stale listening phrase")
                    continue

                # F8 gets CPU priority. Capture continues and the phrase waits
                # briefly in the queue instead of being lost.
                while self.voice_processing and self.listening_active:
                    if self.is_closing:
                        break
                    time.sleep(0.08)
                if self.is_closing:
                    break

                self._emit_worker_signal(
                    "listening_status",
                    tr(ui, "recognizing_heard_speech")
                )
                original, detected = self.listening_speech.transcribe(
                    audio,
                    "auto",
                    vad_filter=True,
                    strict_speech=True,
                )
                if self.is_closing:
                    break
                original = original.strip()
                if not original:
                    self._emit_worker_signal(
                        "listening_status",
                        tr(ui, "listening_to_system")
                    )
                    continue

                # Continuous listening is intentionally one-directional.
                # Ignore speech in every language except the selected source.
                language_confidence = (
                    self.listening_speech.last_language_probability
                )
                if detected != source or language_confidence < 0.55:
                    LOGGER.info(
                        "Ignored listening phrase in %s (expected %s, confidence %.2f)",
                        detected,
                        source,
                        language_confidence,
                    )
                    self._emit_worker_signal(
                        "listening_status",
                        tr(ui, "listening_to_system")
                    )
                    continue

                if is_common_whisper_hallucination(original):
                    LOGGER.info(
                        "Ignored a common Whisper hallucination: %r",
                        original,
                    )
                    self._emit_worker_signal(
                        "listening_status",
                        tr(ui, "listening_to_system")
                    )
                    continue

                normalized = " ".join(original.lower().split())
                if normalized == self._last_listening_normalized:
                    self._emit_worker_signal(
                        "listening_status",
                        tr(ui, "listening_to_system")
                    )
                    continue
                self._last_listening_normalized = normalized

                self._emit_worker_signal(
                    "listening_status", tr(ui, "translating")
                )
                translated = self.listening_translator.translate(
                    original,
                    source,
                    target,
                )
                if self.is_closing:
                    break
                self._emit_worker_signal(
                    "listening_result", original, translated
                )
                self._emit_worker_signal(
                    "listening_status",
                    tr(ui, "listening_to_system")
                )
        except Exception as error:
            self._emit_worker_signal("listening_error", str(error))
        finally:
            self.listening_processing = False
            self._emit_worker_signal("listening_finished")

    def _emit_worker_signal(self, signal_name, *args):
        """Emit from background work only while the Qt window still exists."""
        if self.is_closing:
            return False
        try:
            getattr(self.signals, signal_name).emit(*args)
            return True
        except RuntimeError:
            if not self.is_closing:
                LOGGER.exception("Could not emit worker signal %s", signal_name)
            return False

    def on_listening_finished(self):
        if self.is_closing:
            return
        if not self.listening_active:
            self.listening_status_text = tr(
                self.settings.get("ui_language", "en"),
                "listening_stopped",
            )
            if self.current_view == "listening":
                self.show_listening_view()

    def on_listening_status(self, text):
        if self.is_closing:
            return
        self.listening_status_text = text
        if self.current_view == "listening" and hasattr(
            self, "listening_status_label"
        ):
            try:
                self.listening_status_label.setText(f"● {text}")
            except RuntimeError:
                pass

    def on_listening_result(self, original, translated):
        if self.is_closing:
            return
        self.last_listening_original = original
        self.last_listening_translation = translated
        source = self.settings.get("listening_source_lang") or self.settings["target_lang"]
        target = self.settings.get("listening_target_lang") or self.settings["source_lang"]
        add_listening_history(source, target, original, translated)
        self.sounds.play("done")

        ui = self.settings.get("ui_language", "en")
        if self.settings.get("listening_overlay", True):
            self.screen_overlay.show_message(
                translated,
                self.settings.get("screen_monitor", 1),
                self.settings.get("screen_overlay_seconds", 12) * 1000,
                adaptive_duration=True,
                title=tr(ui, "listening_translation_title"),
            )

        if self.current_view == "listening":
            self.listening_original_label.setText(
                f"{tr(ui, 'heard_original')}\n{original}"
            )
            self.listening_translation_label.setText(
                f"{tr(ui, 'translated')}\n{translated}"
            )
            self.render_listening_history()

    def on_listening_error(self, message):
        if self.is_closing:
            return
        LOGGER.error("Continuous listening failed: %s", message)
        self.listening_active = False
        self.listening_processing = False
        self.system_audio_listener.stop()
        self.process_audio_listener.stop()
        ui = self.settings.get("ui_language", "en")
        self.listening_status_text = tr(
            ui,
            "listening_error_status",
            message=message,
        )
        self.sounds.play("denied")
        self.screen_overlay.show_denied_message(
            self.listening_status_text,
            self.settings.get("screen_monitor", 1),
            6000,
            title=tr(ui, "listening_translation_title"),
        )
        if self.current_view == "listening":
            self.show_listening_view()

    # ---------------- TEXT TRANSLATOR VIEW ----------------

    def show_text_view(self):
        self.current_view = "text"
        self.update_mode_tabs("text")
        self.clear_page()
        ui = self.settings.get("ui_language", "en")

        self.page_layout.addWidget(self.section(tr(ui, "text_translation_section")))

        language_row = QHBoxLayout()
        language_row.setSpacing(10)
        self.text_source_combo = PageScrollComboBox()
        self.text_target_combo = PageScrollComboBox()

        for code in LANGUAGES:
            display_name = language_name(ui, code)
            self.text_source_combo.addItem(f"{code.upper()}  {display_name}", code)
            self.text_target_combo.addItem(f"{code.upper()}  {display_name}", code)

        source = self.settings.get("text_source_lang") or self.settings["target_lang"]
        target = self.settings.get("text_target_lang") or self.settings["source_lang"]
        self.text_source_combo.setCurrentIndex(
            self.text_source_combo.findData(source)
        )
        self.text_target_combo.setCurrentIndex(
            self.text_target_combo.findData(target)
        )
        self.text_source_combo.currentIndexChanged.connect(
            self.save_text_language_choice
        )
        self.text_target_combo.currentIndexChanged.connect(
            self.save_text_language_choice
        )

        swap_button = QPushButton("⇄")
        swap_button.setObjectName("SwapButton")
        swap_button.setFixedWidth(48)
        swap_button.clicked.connect(self.swap_text_languages)
        language_row.addWidget(self.text_source_combo, 1)
        language_row.addWidget(swap_button)
        language_row.addWidget(self.text_target_combo, 1)
        self.page_layout.addLayout(language_row)

        input_card, input_layout = self.card()
        input_layout.addWidget(self.section(tr(ui, "text_source")))
        self.text_input = DictationTextEdit()
        self.text_dictation_button = self.text_input.dictation_button
        self._set_dictation_button_state(self.text_dictation_recording)
        self.text_dictation_button.setToolTip(
            tr(
                ui,
                "dictation_stop_tooltip"
                if self.text_dictation_recording
                else "dictation_start_tooltip",
            )
        )
        self.text_dictation_button.setEnabled(
            not self.text_dictation_processing
        )
        self.text_dictation_button.clicked.connect(self.toggle_text_dictation)
        self.text_input.setPlaceholderText(tr(ui, "text_input_placeholder"))
        self.text_input.setPlainText(self.last_text_original)
        self.text_input.setMinimumHeight(150)
        input_layout.addWidget(self.text_input)

        input_actions = QHBoxLayout()
        paste_button = QPushButton(tr(ui, "paste_text_clipboard"))
        paste_button.setObjectName("Secondary")
        paste_button.clicked.connect(self.paste_text_from_clipboard)
        clear_button = QPushButton(tr(ui, "clear"))
        clear_button.setObjectName("Secondary")
        clear_button.clicked.connect(self.clear_text_translation)
        input_actions.addWidget(paste_button)
        input_actions.addWidget(clear_button)
        input_layout.addLayout(input_actions)
        self.page_layout.addWidget(input_card)

        self.text_translate_button = QPushButton(tr(ui, "translate_text_button"))
        self.text_translate_button.setMinimumHeight(52)
        self.text_translate_button.clicked.connect(self.begin_text_translation)
        self.page_layout.addWidget(self.text_translate_button)

        self.text_status_label = QLabel(
            tr(ui, "translating") if self.text_processing else tr(ui, "ready")
        )
        self.text_status_label.setAlignment(Qt.AlignCenter)
        self.page_layout.addWidget(self.text_status_label)

        result_card, result_layout = self.card()
        result_header = QHBoxLayout()
        result_header.addWidget(self.section(tr(ui, "text_result")))
        result_header.addStretch()
        copy_button = QPushButton(tr(ui, "copy_all"))
        copy_button.setObjectName("Secondary")
        copy_button.clicked.connect(self.copy_text_translation)
        result_header.addWidget(copy_button)
        result_layout.addLayout(result_header)

        self.text_result = QTextEdit()
        self.text_result.setReadOnly(True)
        self.text_result.setPlaceholderText(tr(ui, "text_result_placeholder"))
        self.text_result.setPlainText(self.last_text_translation)
        self.text_result.setMinimumHeight(150)
        result_layout.addWidget(self.text_result)
        self.page_layout.addWidget(result_card)
        self.page_layout.addStretch()

    def save_text_language_choice(self):
        self.settings["text_source_lang"] = self.text_source_combo.currentData()
        self.settings["text_target_lang"] = self.text_target_combo.currentData()
        save_settings(self.settings)

    def swap_text_languages(self):
        source = self.text_source_combo.currentData()
        target = self.text_target_combo.currentData()
        self.text_source_combo.setCurrentIndex(
            self.text_source_combo.findData(target)
        )
        self.text_target_combo.setCurrentIndex(
            self.text_target_combo.findData(source)
        )

    def paste_text_from_clipboard(self):
        text = QApplication.clipboard().text()
        if text:
            self.text_input.setPlainText(text)

    def clear_text_translation(self):
        self.last_text_original = ""
        self.last_text_translation = ""
        self.text_input.clear()
        self.text_result.clear()

    def copy_text_translation(self):
        text = self.text_result.toPlainText().strip()
        if text:
            QApplication.clipboard().setText(text)
            self.text_status_label.setText(
                tr(
                    self.settings.get("ui_language", "en"),
                    "copied_to_clipboard",
                )
            )

    def begin_text_translation(self):
        if (
            self.text_processing
            or self.text_dictation_recording
            or self.text_dictation_processing
        ):
            return

        ui = self.settings.get("ui_language", "en")
        original = self.text_input.toPlainText().strip()
        if not original:
            self.text_status_label.setText(tr(ui, "text_empty"))
            self.sounds.play("denied")
            return

        source = self.text_source_combo.currentData()
        target = self.text_target_combo.currentData()
        if (
            source != target
            and (source, target) not in get_installed_translation_pairs()
        ):
            self.text_status_label.setText(
                tr(
                    ui,
                    "translation_model_missing",
                    source=source.upper(),
                    target=target.upper(),
                )
            )
            self.sounds.play("denied")
            return

        self.save_text_language_choice()
        self.last_text_original = original
        self.text_processing = True
        self.text_translate_button.setEnabled(False)
        self.text_translate_button.setText(tr(ui, "translating"))
        self.text_status_label.setText(tr(ui, "translating"))
        threading.Thread(
            target=self._translate_text_worker,
            args=(original, source, target),
            daemon=True,
        ).start()

    def _translate_text_worker(self, original, source, target):
        try:
            translated = OfflineTranslator().translate(original, source, target)
            self._emit_worker_signal(
                "text_translation_done", original, translated
            )
        except Exception as error:
            self._emit_worker_signal("text_translation_error", str(error))

    def on_text_translation_done(self, original, translated):
        self.text_processing = False
        self.last_text_original = original
        self.last_text_translation = translated
        self.sounds.play("done")
        if self.current_view == "text":
            self.text_result.setPlainText(translated)
            self.text_status_label.setText(
                tr(self.settings.get("ui_language", "en"), "done")
            )
            self.text_translate_button.setEnabled(True)
            self.text_translate_button.setText(
                tr(
                    self.settings.get("ui_language", "en"),
                    "translate_text_button",
                )
            )

    def on_text_translation_error(self, message):
        self.text_processing = False
        self.sounds.play("denied")
        if self.current_view == "text":
            self.text_status_label.setText(message)
            self.text_translate_button.setEnabled(True)
            self.text_translate_button.setText(
                tr(
                    self.settings.get("ui_language", "en"),
                    "translate_text_button",
                )
            )

    def toggle_text_dictation(self):
        if self.text_dictation_processing or self.text_processing:
            return

        if self.text_dictation_recording:
            self.stop_text_dictation()
        else:
            self.start_text_dictation()

    def _lock_navigation_for_dictation(self, locked):
        self.voice_tab_btn.setEnabled(not locked)
        self.screen_tab_btn.setEnabled(not locked)
        self.text_tab_btn.setEnabled(True)
        self.settings_btn.setEnabled(not locked)

    def start_text_dictation(self):
        ui = self.settings.get("ui_language", "en")
        if self.recording or self.voice_processing or self.screen_processing:
            self.text_status_label.setText(tr(ui, "dictation_busy"))
            self.sounds.play("denied")
            return

        speech_model = self.settings["speech_model"]
        if not is_speech_model_installed(speech_model):
            self.text_status_label.setText(
                tr(
                    ui,
                    "speech_model_missing",
                    model=speech_model.capitalize(),
                )
            )
            self.sounds.play("denied")
            return

        self._text_before_dictation = self.text_input.toPlainText().strip()
        try:
            self.text_recorder.start(
                device=self.settings.get("microphone", None)
            )
        except AudioRecordingError as error:
            self.text_status_label.setText(tr(ui, error.message_key))
            self.sounds.play("denied")
            return
        except Exception as error:
            LOGGER.exception("Could not start text dictation")
            self.text_status_label.setText(str(error))
            self.sounds.play("denied")
            return

        self.text_dictation_recording = True
        self._lock_navigation_for_dictation(True)
        self._set_dictation_button_state(True)
        self.text_dictation_button.setToolTip(tr(ui, "dictation_stop_tooltip"))
        self.text_status_label.setText(tr(ui, "dictating"))
        self.sounds.play("record_start")

    def stop_text_dictation(self):
        ui = self.settings.get("ui_language", "en")
        self.text_dictation_recording = False
        self._set_dictation_button_state(False)
        self.text_dictation_button.setToolTip(tr(ui, "dictation_start_tooltip"))
        audio_file = str(Path(tempfile.gettempdir()) / "vgt_text_dictation.wav")

        try:
            self.text_recorder.stop(audio_file)
        except AudioRecordingError as error:
            self._lock_navigation_for_dictation(False)
            self.text_status_label.setText(tr(ui, error.message_key))
            self.sounds.play("denied")
            return
        except Exception as error:
            self._lock_navigation_for_dictation(False)
            LOGGER.exception("Could not finish text dictation")
            self.text_status_label.setText(str(error))
            self.sounds.play("denied")
            return

        self.text_dictation_processing = True
        self.text_dictation_button.setEnabled(False)
        self.text_status_label.setText(tr(ui, "recognizing_dictation"))
        self.sounds.play("processing")
        source = self.text_source_combo.currentData()
        threading.Thread(
            target=self._recognize_text_dictation,
            args=(audio_file, source),
            daemon=True,
        ).start()

    def _recognize_text_dictation(self, audio_file, source):
        try:
            self.speech.load_model(self.settings["speech_model"])
            recognized, _detected = self.speech.transcribe(audio_file, source)
            if not recognized:
                raise RuntimeError(
                    tr(
                        self.settings.get("ui_language", "en"),
                        "speech_not_recognized",
                    )
                )
            self._emit_worker_signal("text_dictation_done", recognized)
        except Exception as error:
            self._emit_worker_signal("text_dictation_error", str(error))

    def on_text_dictation_done(self, recognized):
        self.text_dictation_processing = False
        self._lock_navigation_for_dictation(False)
        before = self._text_before_dictation.strip()
        combined = f"{before} {recognized}".strip()
        self.last_text_original = combined
        self.sounds.play("done")
        if self.current_view == "text":
            self.text_input.setPlainText(combined)
            self.text_input.moveCursor(QTextCursor.MoveOperation.End)
            self.text_dictation_button.setEnabled(True)
            self.text_status_label.setText(
                tr(self.settings.get("ui_language", "en"), "dictation_added")
            )

    def on_text_dictation_error(self, message):
        self.text_dictation_processing = False
        self._lock_navigation_for_dictation(False)
        self.sounds.play("denied")
        if self.current_view == "text":
            self.text_dictation_button.setEnabled(True)
            self.text_status_label.setText(message)

    def _screen_image_operation_allowed(self):
        ui = self.settings.get("ui_language", "en")
        title = tr(ui, "screen_translation_title")

        if self.screen_processing:
            message = tr(ui, "screen_already_processing")
        elif self.recording or self.voice_processing:
            message = tr(ui, "wait_voice_for_screen")
        else:
            source = self.settings["target_lang"]
            target = self.settings["source_lang"]
            if (
                source != target
                and (source, target) not in get_installed_translation_pairs()
            ):
                message = tr(
                    ui,
                    "translation_model_missing",
                    source=source.upper(),
                    target=target.upper(),
                )
            else:
                return True

        self.sounds.play("denied")
        self.screen_overlay.show_denied_message(
            message,
            self.settings.get("screen_monitor", 1),
            5000,
            title=title,
        )
        return False

    def _show_screen_image_error(self, message_key):
        ui = self.settings.get("ui_language", "en")
        message = tr(ui, message_key)
        self.screen_status_text = message
        self.sounds.play("denied")
        self.show_screen_view()
        self.screen_overlay.show_denied_message(
            message,
            self.settings.get("screen_monitor", 1),
            5000,
            title=tr(ui, "screen_translation_title"),
        )

    @staticmethod
    def _qimage_to_bgr(image):
        converted = image.convertToFormat(QImage.Format.Format_RGBA8888)
        if converted.isNull():
            return None
        buffer = np.frombuffer(
            converted.bits(),
            dtype=np.uint8,
            count=converted.sizeInBytes(),
        )
        pixels = buffer.reshape(
            converted.height(), converted.bytesPerLine() // 4, 4
        )[:, :converted.width(), :3]
        return pixels[:, :, ::-1].copy()

    def translate_clipboard_image(self):
        if not self._screen_image_operation_allowed():
            return
        clipboard = QApplication.clipboard()
        if not clipboard.mimeData().hasImage():
            self._show_screen_image_error("clipboard_no_image")
            return
        image = clipboard.image()
        if image.isNull():
            self._show_screen_image_error("clipboard_no_image")
            return
        self._start_imported_image_translation(image)

    def translate_image_file(self):
        if not self._screen_image_operation_allowed():
            return
        ui = self.settings.get("ui_language", "en")
        path, _selected_filter = QFileDialog.getOpenFileName(
            self,
            tr(ui, "choose_image_title"),
            "",
            tr(ui, "image_file_filter"),
        )
        if not path:
            return
        image = QImage(path)
        if image.isNull():
            self._show_screen_image_error("image_load_failed")
            return
        self._start_imported_image_translation(image)

    def _start_imported_image_translation(self, image):
        pixels = self._qimage_to_bgr(image)
        if pixels is None or pixels.size == 0:
            self._show_screen_image_error("image_load_failed")
            return

        ui = self.settings.get("ui_language", "en")
        self.screen_processing = True
        # Imported screenshots should behave like an F9 capture: the finished
        # translation is also visible over the game when overlays are enabled.
        self._screen_result_show_overlay = True
        self.screen_status_text = tr(ui, "processing_image")
        self.sounds.play("processing")
        self.show_screen_view()
        threading.Thread(
            target=self._process_imported_screen_image,
            args=(pixels,),
            daemon=True,
        ).start()

    def _process_imported_screen_image(self, image):
        try:
            self._recognize_and_translate_screen_image(image)
        except Exception as error:
            self._emit_worker_signal("screen_error", str(error))

    # ---------------- SETTINGS VIEW ----------------

    def show_settings_view(self):
        self.current_view = "settings"
        self.update_mode_tabs("settings")
        self.clear_page()
        ui = self.settings.get("ui_language", "en")

        back_btn = QPushButton(tr(ui, "settings_back"))
        back_btn.setObjectName("Secondary")
        back_btn.clicked.connect(self.show_translator_view)
        self.page_layout.addWidget(back_btn)

        self.page_layout.addWidget(self.section(tr(ui, "settings_title")))

        mic_label = QLabel(tr(ui, "microphone"))
        self.page_layout.addWidget(mic_label)

        self.mic_combo = PageScrollComboBox()
        self.mic_combo.addItem(tr(ui, "default_microphone"), None)

        for mic in get_microphones():
            self.mic_combo.addItem(mic["name"], mic["index"])

        current_mic = self.settings.get("microphone")
        if current_mic is not None:
            index = self.mic_combo.findData(current_mic)
            if index >= 0:
                self.mic_combo.setCurrentIndex(index)

        self.mic_combo.currentIndexChanged.connect(self.save_settings_from_ui)
        self.page_layout.addWidget(self.mic_combo)

        model_label = QLabel(tr(ui, "recognition_model"))
        self.page_layout.addWidget(model_label)

        self.model_combo = PageScrollComboBox()

        for model, size in SPEECH_MODELS.items():
            self.model_combo.addItem(f"Whisper {model.capitalize()}  {size}", model)

        self.model_combo.setCurrentIndex(self.model_combo.findData(self.settings["speech_model"]))
        self.model_combo.currentIndexChanged.connect(self.save_settings_from_ui)

        self.page_layout.addWidget(self.model_combo)

        hotkey_label = QLabel(tr(ui, "voice_hotkey"))
        self.page_layout.addWidget(hotkey_label)

        hotkey_layout = QHBoxLayout()

        self.hotkey_input = QLineEdit(self.settings["hotkey"])
        self.hotkey_input.setReadOnly(True)

        capture_btn = QPushButton(tr(ui, "change"))
        capture_btn.clicked.connect(
            lambda checked=False: self.capture_hotkey("voice")
        )

        hotkey_layout.addWidget(self.hotkey_input)
        hotkey_layout.addWidget(capture_btn)

        self.page_layout.addLayout(hotkey_layout)

        screen_hotkey_label = QLabel(tr(ui, "screen_hotkey"))
        self.page_layout.addWidget(screen_hotkey_label)

        screen_hotkey_layout = QHBoxLayout()
        self.screen_hotkey_input = QLineEdit(
            self.settings.get("screen_hotkey", "f9")
        )
        self.screen_hotkey_input.setReadOnly(True)

        capture_screen_hotkey_btn = QPushButton(tr(ui, "change"))
        capture_screen_hotkey_btn.clicked.connect(
            lambda checked=False: self.capture_hotkey("screen")
        )
        screen_hotkey_layout.addWidget(self.screen_hotkey_input)
        screen_hotkey_layout.addWidget(capture_screen_hotkey_btn)
        self.page_layout.addLayout(screen_hotkey_layout)

        monitor_label = QLabel(tr(ui, "screen_monitor"))
        self.page_layout.addWidget(monitor_label)

        self.screen_monitor_combo = PageScrollComboBox()
        try:
            for monitor in get_monitor_options():
                self.screen_monitor_combo.addItem(
                    tr(
                        ui,
                        "monitor_item",
                        index=monitor["index"],
                        details=monitor["name"].split("—", 1)[-1].strip(),
                    ),
                    monitor["index"],
                )
        except Exception:
            self.screen_monitor_combo.addItem(tr(ui, "primary_monitor"), 1)

        monitor_combo_index = self.screen_monitor_combo.findData(
            self.settings.get("screen_monitor", 1)
        )
        if monitor_combo_index >= 0:
            self.screen_monitor_combo.setCurrentIndex(monitor_combo_index)
        self.screen_monitor_combo.currentIndexChanged.connect(
            self.save_settings_from_ui
        )
        self.page_layout.addWidget(self.screen_monitor_combo)

        self.screen_overlay_check = QCheckBox(
            tr(ui, "show_screen_overlay")
        )
        self.screen_overlay_check.setChecked(
            self.settings.get("screen_overlay", True)
        )
        self.screen_overlay_check.stateChanged.connect(self.save_settings_from_ui)
        self.page_layout.addWidget(self.screen_overlay_check)

        self.voice_overlay_check = QCheckBox(
            tr(ui, "show_voice_overlay")
        )
        self.voice_overlay_check.setChecked(
            self.settings.get("voice_overlay", True)
        )
        self.voice_overlay_check.stateChanged.connect(self.save_settings_from_ui)
        self.page_layout.addWidget(self.voice_overlay_check)

        self.listening_overlay_check = QCheckBox(
            tr(ui, "show_listening_overlay")
        )
        self.listening_overlay_check.setChecked(
            self.settings.get("listening_overlay", True)
        )
        self.listening_overlay_check.stateChanged.connect(
            self.save_settings_from_ui
        )
        self.page_layout.addWidget(self.listening_overlay_check)

        overlay_position_label = QLabel(tr(ui, "overlay_position"))
        self.page_layout.addWidget(overlay_position_label)
        overlay_position_row = QHBoxLayout()
        configure_overlay_button = QPushButton(
            tr(ui, "configure_overlay_position")
        )
        configure_overlay_button.clicked.connect(
            self.configure_overlay_position
        )
        reset_overlay_button = QPushButton(
            tr(ui, "reset_overlay_position")
        )
        reset_overlay_button.setObjectName("Secondary")
        reset_overlay_button.clicked.connect(self.reset_overlay_position)
        overlay_position_row.addWidget(configure_overlay_button, 1)
        overlay_position_row.addWidget(reset_overlay_button, 1)
        self.page_layout.addLayout(overlay_position_row)

        self.paste_check = QCheckBox(tr(ui, "paste_into_chat"))
        self.paste_check.setChecked(self.settings["paste_to_chat"])
        self.paste_check.stateChanged.connect(self.save_settings_from_ui)
        self.page_layout.addWidget(self.paste_check)

        self.sound_check = QCheckBox(tr(ui, "sound_notifications"))
        self.sound_check.setChecked(
            self.settings.get("sound_notifications", True)
        )
        self.sound_check.stateChanged.connect(self.save_settings_from_ui)
        self.page_layout.addWidget(self.sound_check)

        sound_volume_label = QLabel(tr(ui, "notification_volume"))
        self.page_layout.addWidget(sound_volume_label)

        self.sound_volume_slider = QSlider(Qt.Orientation.Horizontal)
        self.sound_volume_slider.setRange(0, 100)
        self.sound_volume_slider.setValue(
            self.settings.get("sound_volume", 70)
        )
        self.sound_volume_slider.setTickInterval(10)
        self.sound_volume_slider.valueChanged.connect(self.change_sound_volume)
        self.page_layout.addWidget(self.sound_volume_slider)

        self.autostart_check = QCheckBox(tr(ui, "autostart_windows"))
        self.autostart_check.setChecked(self.settings["autostart"])
        self.autostart_check.stateChanged.connect(self.save_settings_from_ui)
        self.page_layout.addWidget(self.autostart_check)

        self.minimize_to_tray_check = QCheckBox(
            tr(ui, "minimize_to_tray")
        )
        self.minimize_to_tray_check.setChecked(
            self.settings.get("minimize_to_tray", True)
        )
        self.minimize_to_tray_check.stateChanged.connect(
            self.save_settings_from_ui
        )
        self.page_layout.addWidget(self.minimize_to_tray_check)

        self.theme_check = QCheckBox(tr(ui, "light_theme"))
        self.theme_check.setChecked(self.settings["theme"] == "light")
        self.theme_check.stateChanged.connect(self.change_theme)
        self.page_layout.addWidget(self.theme_check)

        lang_label = QLabel(tr(ui, "interface_language"))
        self.page_layout.addWidget(lang_label)

        self.ui_lang_combo = PageScrollComboBox()

        self.ui_lang_combo.addItem("English", "en")
        self.ui_lang_combo.addItem("Русский", "ru")
        self.ui_lang_combo.addItem("Polski", "pl")
        self.ui_lang_combo.addItem("Українська", "uk")

        index = self.ui_lang_combo.findData(
            self.settings.get("ui_language", "en")
        )

        if index >= 0:
            self.ui_lang_combo.setCurrentIndex(index)

        self.ui_lang_combo.currentIndexChanged.connect(
            self.change_ui_language
        )

        self.page_layout.addWidget(self.ui_lang_combo)

        models_btn = QPushButton(tr(ui, "manage_languages"))
        models_btn.clicked.connect(self.show_models_view)
        self.page_layout.addWidget(models_btn)

        cleanup_models_btn = QPushButton(tr(ui, "delete_unused_models"))
        cleanup_models_btn.setObjectName("Secondary")
        cleanup_models_btn.clicked.connect(self.delete_unused_models_ui)
        self.page_layout.addWidget(cleanup_models_btn)

        self.page_layout.addStretch()

    def save_settings_from_ui(self):
        if hasattr(self, "mic_combo"):
            self.settings["microphone"] = self.mic_combo.currentData()

        if hasattr(self, "model_combo"):
            self.settings["speech_model"] = self.model_combo.currentData()

        if hasattr(self, "paste_check"):
            self.settings["paste_to_chat"] = self.paste_check.isChecked()

        if hasattr(self, "sound_check"):
            enabled = self.sound_check.isChecked()
            self.settings["sound_notifications"] = enabled
            self.sounds.set_enabled(enabled)

        if hasattr(self, "screen_monitor_combo"):
            self.settings["screen_monitor"] = (
                self.screen_monitor_combo.currentData() or 1
            )

        if hasattr(self, "screen_overlay_check"):
            self.settings["screen_overlay"] = (
                self.screen_overlay_check.isChecked()
            )

        if hasattr(self, "voice_overlay_check"):
            self.settings["voice_overlay"] = (
                self.voice_overlay_check.isChecked()
            )

        if hasattr(self, "listening_overlay_check"):
            self.settings["listening_overlay"] = (
                self.listening_overlay_check.isChecked()
            )

        if hasattr(self, "autostart_check"):
            requested_autostart = self.autostart_check.isChecked()
            try:
                if not sync_autostart(requested_autostart):
                    raise RuntimeError("Windows startup state was not saved.")
                self.settings["autostart"] = requested_autostart
            except Exception:
                LOGGER.exception("Could not update Windows autostart")
                self.autostart_check.blockSignals(True)
                self.autostart_check.setChecked(
                    self.settings.get("autostart", False)
                )
                self.autostart_check.blockSignals(False)
                self.statusBar().showMessage(
                    tr(
                        self.settings.get("ui_language", "en"),
                        "autostart_failed",
                    ),
                    6000,
                )

        if hasattr(self, "minimize_to_tray_check"):
            self.settings["minimize_to_tray"] = (
                self.minimize_to_tray_check.isChecked()
            )

        save_settings(self.settings)

    def configure_overlay_position(self):
        ui = self.settings.get("ui_language", "en")
        monitor_index = self.settings.get("screen_monitor", 1)
        if hasattr(self, "screen_monitor_combo"):
            monitor_index = self.screen_monitor_combo.currentData() or 1
            self.settings["screen_monitor"] = monitor_index
            save_settings(self.settings)

        self.screen_overlay.begin_position_edit(
            monitor_index,
            tr(ui, "overlay_position_preview_title"),
            tr(ui, "overlay_position_preview_text"),
            on_saved=self.save_overlay_position,
            on_cancelled=self.cancel_overlay_position,
        )

    def save_overlay_position(self, x_ratio, y_ratio):
        self.settings["overlay_position_x"] = x_ratio
        self.settings["overlay_position_y"] = y_ratio
        save_settings(self.settings)
        ui = self.settings.get("ui_language", "en")
        self.statusBar().showMessage(
            tr(ui, "overlay_position_saved"), 5000
        )
        self.screen_overlay.show_message(
            tr(ui, "overlay_preview_message"),
            self.settings.get("screen_monitor", 1),
            4000,
            title=tr(ui, "overlay_position_preview_title"),
        )

    def cancel_overlay_position(self):
        self.settings["overlay_position_x"] = self.screen_overlay.position_x
        self.settings["overlay_position_y"] = self.screen_overlay.position_y
        save_settings(self.settings)
        ui = self.settings.get("ui_language", "en")
        self.statusBar().showMessage(
            tr(ui, "overlay_position_cancelled"), 4000
        )

    def reset_overlay_position(self):
        if self.screen_overlay.editing_position:
            self.screen_overlay.finish_position_edit(save=False)
        self.settings["overlay_position_x"] = 1.0
        self.settings["overlay_position_y"] = 1.0
        save_settings(self.settings)
        self.screen_overlay.set_position(1.0, 1.0)
        ui = self.settings.get("ui_language", "en")
        self.statusBar().showMessage(
            tr(ui, "overlay_position_reset_done"), 5000
        )
        self.screen_overlay.show_message(
            tr(ui, "overlay_preview_message"),
            self.settings.get("screen_monitor", 1),
            4000,
            title=tr(ui, "overlay_position_preview_title"),
        )

    def change_sound_volume(self, volume):
        self.settings["sound_volume"] = volume
        self.sounds.set_volume(volume)
        save_settings(self.settings)

    def capture_hotkey(self, target="voice"):
        self.capturing_hotkey = True
        self.pending_hotkey = []
        self.hotkey_capture_target = target

        if target == "screen":
            self.screen_hotkeys.unregister()
            hotkey_input = self.screen_hotkey_input
        else:
            self.hotkeys.unregister()
            hotkey_input = self.hotkey_input

        hotkey_input.setText(
            tr(self.settings.get("ui_language", "en"), "hotkey_prompt")
        )

        threading.Thread(
            target=self.hotkey_capture_worker,
            daemon=True
        ).start()

    def hotkey_capture_worker(self):
        keys = []

        modifiers = {
            "ctrl", "shift", "alt", "windows"
        }

        modifier_aliases = {
            "left ctrl": "ctrl",
            "right ctrl": "ctrl",
            "ctrl": "ctrl",
            "left shift": "shift",
            "right shift": "shift",
            "shift": "shift",
            "left alt": "alt",
            "right alt": "alt",
            "alt": "alt",
            "windows": "windows",
            "left windows": "windows",
            "right windows": "windows",
        }

        while self.capturing_hotkey:
            event = keyboard.read_event()

            if not self.capturing_hotkey or self.is_closing:
                return

            if event.event_type != keyboard.KEY_DOWN:
                continue

            name = event.name.lower()

            if name == "esc":
                self._emit_worker_signal("hotkey_cancelled")
                return

            if name == "enter":
                normal_keys = [
                    key for key in keys
                    if key not in modifiers
                ]

                if not keys or not normal_keys:
                    self._emit_worker_signal(
                        "hotkey_preview",
                        tr(
                            self.settings.get("ui_language", "en"),
                            "hotkey_add_key",
                        )
                    )
                    continue

                hotkey = "+".join(keys)
                self._emit_worker_signal("hotkey_saved", hotkey)
                return

            name = modifier_aliases.get(name, name)

            if name not in keys:
                keys.append(name)

            ordered = []

            for mod in ["ctrl", "shift", "alt", "windows"]:
                if mod in keys:
                    ordered.append(mod)

            for key in keys:
                if key not in ordered:
                    ordered.append(key)

            keys = ordered

            self._emit_worker_signal("hotkey_preview", "+".join(keys))

    def update_hotkey_preview(self, text):
        if self.hotkey_capture_target == "screen":
            self.screen_hotkey_input.setText(text)
        else:
            self.hotkey_input.setText(text)

    def save_captured_hotkey(self, hotkey):
        self.capturing_hotkey = False
        self.pending_hotkey = []

        if self.hotkey_capture_target == "screen":
            if hotkey == self.settings["hotkey"]:
                self.screen_hotkey_input.setText(
                    self.settings.get("screen_hotkey", "f9")
                )
                self.register_screen_hotkey()
                QMessageBox.warning(
                    self,
                    tr(
                        self.settings.get("ui_language", "en"),
                        "hotkey_conflict_title",
                    ),
                    tr(
                        self.settings.get("ui_language", "en"),
                        "hotkey_conflict",
                    ),
                )
                return
            self.settings["screen_hotkey"] = hotkey
            self.screen_hotkey_input.setText(hotkey)
            register_callback = self.register_screen_hotkey
        else:
            if hotkey == self.settings.get("screen_hotkey", "f9"):
                self.hotkey_input.setText(self.settings["hotkey"])
                self.register_hotkey()
                QMessageBox.warning(
                    self,
                    tr(
                        self.settings.get("ui_language", "en"),
                        "hotkey_conflict_title",
                    ),
                    tr(
                        self.settings.get("ui_language", "en"),
                        "hotkey_conflict",
                    ),
                )
                return
            self.settings["hotkey"] = hotkey
            self.hotkey_input.setText(hotkey)
            register_callback = self.register_hotkey

        save_settings(self.settings)
        register_callback()

    def cancel_hotkey_capture(self):
        self.capturing_hotkey = False
        self.pending_hotkey = []

        if self.hotkey_capture_target == "screen":
            self.screen_hotkey_input.setText(
                self.settings.get("screen_hotkey", "f9")
            )
            self.register_screen_hotkey()
        else:
            self.hotkey_input.setText(self.settings["hotkey"])
            self.register_hotkey()

    def change_theme(self):
        self.settings["theme"] = "light" if self.theme_check.isChecked() else "dark"
        save_settings(self.settings)
        self.apply_theme()

    def change_ui_language(self):
        self.settings["ui_language"] = (
            self.ui_lang_combo.currentData()
        )

        save_settings(self.settings)
        ui = self.settings["ui_language"]
        self.voice_tab_btn.setText(f"🎤 {tr(ui, 'voice_tab_short')}")
        self.screen_tab_btn.setText(f"🖥 {tr(ui, 'screen_tab_short')}")
        self.listening_tab_btn.setText(
            f"🎧 {tr(ui, 'listening_tab_short')}"
        )
        self.text_tab_btn.setText(f"⌨ {tr(ui, 'text_tab_short')}")
        self.screen_status_text = tr(ui, "ready")
        self._rebuild_tray_menu()
        self.show_settings_view()

    # ---------------- FIRST-RUN WIZARD ----------------

    def show_first_run_wizard(self, step=0):
        self.wizard_step = max(0, min(3, int(step)))
        self.current_view = "wizard"
        self.update_mode_tabs("wizard")
        self.clear_page()
        self.settings_btn.setEnabled(False)
        ui = self.settings.get("ui_language", "en")

        self.page_layout.addWidget(self.section(tr(ui, "wizard_title")))
        progress = QLabel(
            tr(ui, "wizard_step", step=self.wizard_step + 1, total=4)
        )
        progress.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.page_layout.addWidget(progress)

        card, layout = self.card()
        if self.wizard_step == 0:
            title = QLabel(tr(ui, "wizard_welcome_title"))
            title.setObjectName("Title")
            description = QLabel(tr(ui, "wizard_welcome_text"))
            description.setWordWrap(True)
            layout.addWidget(title)
            layout.addWidget(description)
            layout.addWidget(QLabel(tr(ui, "interface_language")))

            self.wizard_language_combo = PageScrollComboBox()
            for code, label in (
                ("ru", "Русский"),
                ("en", "English"),
                ("pl", "Polski"),
                ("uk", "Українська"),
            ):
                self.wizard_language_combo.addItem(label, code)
            index = self.wizard_language_combo.findData(ui)
            self.wizard_language_combo.setCurrentIndex(max(0, index))
            self.wizard_language_combo.currentIndexChanged.connect(
                self._wizard_language_changed
            )
            layout.addWidget(self.wizard_language_combo)

        elif self.wizard_step == 1:
            title = QLabel(tr(ui, "wizard_audio_title"))
            title.setObjectName("Title")
            description = QLabel(tr(ui, "wizard_audio_text"))
            description.setWordWrap(True)
            layout.addWidget(title)
            layout.addWidget(description)
            layout.addWidget(QLabel(tr(ui, "microphone")))

            self.wizard_microphone_combo = PageScrollComboBox()
            self.wizard_microphone_combo.addItem(
                tr(ui, "default_microphone"), None
            )
            for microphone in get_microphones():
                self.wizard_microphone_combo.addItem(
                    microphone["name"], microphone["index"]
                )
            current_mic = self.settings.get("microphone")
            mic_index = self.wizard_microphone_combo.findData(current_mic)
            self.wizard_microphone_combo.setCurrentIndex(max(0, mic_index))
            layout.addWidget(self.wizard_microphone_combo)

            layout.addWidget(QLabel(tr(ui, "recognition_model")))
            self.wizard_model_combo = PageScrollComboBox()
            for model, size in SPEECH_MODELS.items():
                self.wizard_model_combo.addItem(
                    f"Whisper {model.capitalize()} · {size}", model
                )
            model_index = self.wizard_model_combo.findData(
                self.settings.get("speech_model", "small")
            )
            self.wizard_model_combo.setCurrentIndex(max(0, model_index))
            layout.addWidget(self.wizard_model_combo)

        elif self.wizard_step == 2:
            title = QLabel(tr(ui, "wizard_pair_title"))
            title.setObjectName("Title")
            description = QLabel(tr(ui, "wizard_pair_text"))
            description.setWordWrap(True)
            layout.addWidget(title)
            layout.addWidget(description)

            pair_row = QHBoxLayout()
            self.wizard_source_combo = PageScrollComboBox()
            self.wizard_target_combo = PageScrollComboBox()
            for code in LANGUAGES:
                label = f"{code.upper()}  {language_name(ui, code)}"
                self.wizard_source_combo.addItem(label, code)
                self.wizard_target_combo.addItem(label, code)
            source_index = self.wizard_source_combo.findData(
                self.settings.get("source_lang", "ru")
            )
            target_index = self.wizard_target_combo.findData(
                self.settings.get("target_lang", "en")
            )
            self.wizard_source_combo.setCurrentIndex(max(0, source_index))
            self.wizard_target_combo.setCurrentIndex(max(0, target_index))
            swap = QPushButton("⇄")
            swap.setObjectName("Secondary")
            swap.setFixedWidth(48)
            swap.clicked.connect(self._wizard_swap_languages)
            pair_row.addWidget(self.wizard_source_combo, 1)
            pair_row.addWidget(swap)
            pair_row.addWidget(self.wizard_target_combo, 1)
            layout.addLayout(pair_row)

        else:
            title = QLabel(tr(ui, "wizard_install_title"))
            title.setObjectName("Title")
            description = QLabel(tr(ui, "wizard_install_text"))
            description.setWordWrap(True)
            layout.addWidget(title)
            layout.addWidget(description)
            model = self.settings.get("speech_model", "small")
            source = self.settings.get("source_lang", "ru")
            target = self.settings.get("target_lang", "en")
            summary = QLabel(
                tr(
                    ui,
                    "wizard_summary",
                    model=model.capitalize(),
                    source=language_name(ui, source),
                    target=language_name(ui, target),
                )
            )
            summary.setWordWrap(True)
            layout.addWidget(summary)
            self.wizard_status_label = QLabel(
                tr(ui, "wizard_ready_to_install")
            )
            self.wizard_status_label.setWordWrap(True)
            layout.addWidget(self.wizard_status_label)

        self.page_layout.addWidget(card)

        navigation = QHBoxLayout()
        if self.wizard_step > 0:
            back = QPushButton(tr(ui, "wizard_back"))
            back.setObjectName("Secondary")
            back.setEnabled(not self.wizard_installing)
            back.clicked.connect(
                lambda: self.show_first_run_wizard(self.wizard_step - 1)
            )
            navigation.addWidget(back)
        navigation.addStretch()

        if self.wizard_step < 3:
            next_button = QPushButton(tr(ui, "wizard_next"))
            if self.wizard_step == 1:
                next_button.clicked.connect(self._wizard_save_audio)
            elif self.wizard_step == 2:
                next_button.clicked.connect(self._wizard_save_pair)
            else:
                next_button.clicked.connect(
                    lambda: self.show_first_run_wizard(1)
                )
            navigation.addWidget(next_button)
        else:
            self.wizard_install_button = QPushButton(
                tr(ui, "wizard_install_button")
            )
            self.wizard_install_button.setEnabled(not self.wizard_installing)
            self.wizard_install_button.clicked.connect(
                self.start_wizard_installation
            )
            navigation.addWidget(self.wizard_install_button)
        self.page_layout.addLayout(navigation)
        self.page_layout.addStretch()

    def _wizard_language_changed(self):
        language = self.wizard_language_combo.currentData() or "en"
        if language == self.settings.get("ui_language"):
            return
        self.settings["ui_language"] = language
        save_settings(self.settings)
        self._rebuild_tray_menu()
        self.voice_tab_btn.setText(f"🎤 {tr(language, 'voice_tab_short')}")
        self.screen_tab_btn.setText(f"🖥 {tr(language, 'screen_tab_short')}")
        self.listening_tab_btn.setText(
            f"🎧 {tr(language, 'listening_tab_short')}"
        )
        self.text_tab_btn.setText(f"⌨ {tr(language, 'text_tab_short')}")
        self.show_first_run_wizard(0)

    def _wizard_save_audio(self):
        self.settings["microphone"] = self.wizard_microphone_combo.currentData()
        self.settings["speech_model"] = (
            self.wizard_model_combo.currentData() or "small"
        )
        save_settings(self.settings)
        self.show_first_run_wizard(2)

    def _wizard_swap_languages(self):
        source = self.wizard_source_combo.currentData()
        target = self.wizard_target_combo.currentData()
        self.wizard_source_combo.setCurrentIndex(
            self.wizard_source_combo.findData(target)
        )
        self.wizard_target_combo.setCurrentIndex(
            self.wizard_target_combo.findData(source)
        )

    def _wizard_save_pair(self):
        source = self.wizard_source_combo.currentData() or "ru"
        target = self.wizard_target_combo.currentData() or "en"
        if source == target:
            target = "en" if source != "en" else "ru"
        self.settings["source_lang"] = source
        self.settings["target_lang"] = target
        self.settings["text_source_lang"] = source
        self.settings["text_target_lang"] = target
        self.settings["listening_source_lang"] = target
        self.settings["listening_target_lang"] = source
        save_settings(self.settings)
        self.show_first_run_wizard(3)

    def start_wizard_installation(self):
        if self.wizard_installing:
            return
        self.wizard_installing = True
        self.wizard_cancel_event = threading.Event()
        self.active_downloads += 1
        self.wizard_install_button.setEnabled(False)
        self.wizard_status_label.setText(
            tr(self.settings.get("ui_language", "en"), "preparing_download")
        )
        threading.Thread(
            target=self._wizard_install_worker,
            daemon=True,
            name="first-run-model-installer",
        ).start()

    def _wizard_install_worker(self):
        ui = self.settings.get("ui_language", "en")
        model = self.settings.get("speech_model", "small")
        source = self.settings.get("source_lang", "ru")
        target = self.settings.get("target_lang", "en")
        try:
            if not is_speech_model_installed(model):
                def speech_progress(percent, done, total):
                    self._emit_worker_signal(
                        "wizard_progress",
                        tr(
                            ui,
                            "wizard_downloading_speech",
                            model=model.capitalize(),
                            percent=percent,
                            done=done,
                            total=total,
                        ),
                    )

                download_speech_model(
                    model,
                    speech_progress,
                    self.wizard_cancel_event,
                )

            if (
                source != target
                and (source, target) not in get_installed_translation_pairs()
            ):
                def pair_progress(percent, done, total):
                    self._emit_worker_signal(
                        "wizard_progress",
                        tr(
                            ui,
                            "wizard_downloading_pair",
                            source=source.upper(),
                            target=target.upper(),
                            percent=percent,
                            done=done,
                            total=total,
                        ),
                    )

                install_translation_pair(
                    source,
                    target,
                    pair_progress,
                    self.wizard_cancel_event,
                )
            self._emit_worker_signal("wizard_finished", True, "")
        except Exception as error:
            self._emit_worker_signal("wizard_finished", False, str(error))

    def on_wizard_progress(self, text):
        if self.current_view == "wizard" and hasattr(
            self, "wizard_status_label"
        ):
            try:
                self.wizard_status_label.setText(text)
            except RuntimeError:
                pass

    def on_wizard_finished(self, success, error_message):
        self.wizard_installing = False
        self.active_downloads = max(0, self.active_downloads - 1)
        self.wizard_cancel_event = None
        ui = self.settings.get("ui_language", "en")
        if not success:
            LOGGER.error("First-run installation failed: %s", error_message)
            if self.current_view != "wizard":
                self.show_first_run_wizard(3)
            self.wizard_status_label.setText(
                tr(ui, "wizard_install_failed", error=error_message)
            )
            self.wizard_install_button.setEnabled(True)
            self.sounds.play("denied")
            return

        self.translator.refresh()
        self.listening_translator.refresh()
        self.settings["first_launch"] = False
        save_settings(self.settings)
        self.settings_btn.setEnabled(True)
        self.sounds.play("done")
        self.show_translator_view()

    # ---------------- MODELS VIEW ----------------

    def show_models_view(self):
        self.current_view = "models"
        self.update_mode_tabs("models")
        self.clear_page()
        self.model_status_labels = {}
        ui = self.settings.get("ui_language", "en")

        back_btn = QPushButton(tr(ui, "models_back"))
        back_btn.setObjectName("Secondary")
        back_btn.clicked.connect(self.finish_first_launch_and_go_home)
        self.page_layout.addWidget(back_btn)

        self.page_layout.addWidget(self.section(tr(ui, "models_title")))

        welcome_card, welcome_layout = self.card()

        welcome = QLabel(tr(ui, "models_welcome"))
        welcome.setWordWrap(True)
        welcome_layout.addWidget(welcome)

        self.page_layout.addWidget(welcome_card)

        disk_card, disk_layout = self.card()
        installed_pairs = get_installed_translation_pairs()

        speech_count = sum(
            is_speech_model_installed(model) for model in SPEECH_MODELS
        )
        app_used = get_total_models_size()
        drive_usage = shutil.disk_usage(APP_DIR)
        drive_name = APP_DIR.drive or str(APP_DIR.anchor)
        other_used = max(0, drive_usage.used - app_used)

        disk_label = QLabel(
            tr(ui, "disk_usage_title", drive=drive_name) + "\n"
            + tr(
                ui,
                "disk_usage_summary",
                total=format_bytes(drive_usage.total),
                used=format_bytes(drive_usage.used),
                free=format_bytes(drive_usage.free),
            )
            + "\n"
            + tr(
                ui,
                "model_counts",
                speech=speech_count,
                pairs=len(installed_pairs),
            )
        )
        disk_label.setWordWrap(True)
        disk_layout.addWidget(disk_label)

        disk_layout.addWidget(
            DiskUsageBar(
                drive_usage.total,
                drive_usage.used,
                app_used,
                dark=self.settings.get("theme", "dark") == "dark",
            )
        )

        legend = QHBoxLayout()
        legend.setSpacing(12)
        legend_items = (
            ("#3a4458", tr(ui, "other_files"), other_used),
            ("#11c7ee", tr(ui, "app_files"), app_used),
            ("#1a2230", tr(ui, "free_space"), drive_usage.free),
        )
        if self.settings.get("theme") == "light":
            legend_items = (
                ("#9aa7ba", tr(ui, "other_files"), other_used),
                ("#00a8cf", tr(ui, "app_files"), app_used),
                ("#e2e7f0", tr(ui, "free_space"), drive_usage.free),
            )
        for color, title, size in legend_items:
            item = QLabel(
                f'<span style="color:{color};">■</span> {title}<br>'
                f"{format_bytes(size)}"
            )
            item.setWordWrap(True)
            legend.addWidget(item, 1)
        disk_layout.addLayout(legend)

        self.page_layout.addWidget(disk_card)

        self.page_layout.addWidget(self.section(tr(ui, "speech_recognition")))

        for model, size in SPEECH_MODELS.items():
            key = f"speech:{model}"
            installed = is_speech_model_installed(model)
            row_card, row_layout = self.card()
            row = QHBoxLayout()

            if key in self.download_status:
                detail = self.download_status[key]
            elif installed:
                detail = tr(
                    ui,
                    "model_installed",
                    size=format_bytes(get_speech_model_size(model)),
                )
            else:
                detail = tr(ui, "model_not_installed", size=size)

            quality = tr(ui, f"speech_quality_{model}")
            label = QLabel(
                f"Whisper {model.capitalize()}\n{detail}\n{quality}"
            )
            label.setWordWrap(True)
            self.model_status_labels[key] = label
            row.addWidget(label, 1)

            if key in self.download_cancellations:
                cancel_btn = QPushButton(tr(ui, "cancel"))
                cancel_btn.setFixedWidth(110)
                cancel_btn.clicked.connect(
                    lambda checked=False, k=key: self.cancel_model_download(k)
                )
                row.addWidget(cancel_btn)
            elif installed:
                use_btn = QPushButton(
                    tr(ui, "active")
                    if self.settings["speech_model"] == model
                    else tr(ui, "use")
                )
                use_btn.setObjectName(
                    "Secondary" if self.settings["speech_model"] == model else ""
                )
                use_btn.setFixedWidth(100)
                use_btn.clicked.connect(
                    lambda checked=False, m=model: self.set_speech_model(m)
                )
                row.addWidget(use_btn)

                delete_btn = QPushButton(tr(ui, "delete"))
                delete_btn.setObjectName("Secondary")
                delete_btn.setFixedWidth(100)
                delete_btn.clicked.connect(
                    lambda checked=False, m=model: self.delete_speech_model_ui(m)
                )
                row.addWidget(delete_btn)
            else:
                download_btn = QPushButton(tr(ui, "download"))
                download_btn.setFixedWidth(110)
                download_btn.clicked.connect(
                    lambda checked=False, m=model: self.start_speech_download(m)
                )
                row.addWidget(download_btn)

            row_layout.addLayout(row)
            self.page_layout.addWidget(row_card)

        self.page_layout.addWidget(self.section(tr(ui, "installed_languages")))

        if not installed_pairs:
            empty_card, empty_layout = self.card()
            empty_layout.addWidget(QLabel(tr(ui, "no_translation_models")))
            self.page_layout.addWidget(empty_card)
        else:
            for src, dst in installed_pairs:
                key = f"translation:{src}-{dst}"
                row_card, row_layout = self.card()
                row = QHBoxLayout()

                label = QLabel(
                    f"✓ {src.upper()} → {dst.upper()}\n"
                    f"{format_bytes(get_translation_model_size(src, dst))}"
                )
                row.addWidget(label)
                row.addStretch()

                delete_btn = QPushButton(tr(ui, "delete"))
                delete_btn.setObjectName("Secondary")
                delete_btn.setFixedWidth(100)
                delete_btn.clicked.connect(
                    lambda checked=False, s=src, d=dst: (
                        self.delete_translation_model_ui(s, d)
                    )
                )
                row.addWidget(delete_btn)

                row_layout.addLayout(row)
                self.page_layout.addWidget(row_card)

        self.page_layout.addWidget(self.section(tr(ui, "available_languages")))

        pairs = [
            ("ru", "en"), ("en", "ru"),
            ("pl", "en"), ("en", "pl"),
            ("uk", "en"), ("en", "uk"),
            ("de", "en"), ("en", "de"),
            ("fr", "en"), ("en", "fr"),
            ("es", "en"), ("en", "es"),
            ("it", "en"), ("en", "it"),
            ("tr", "en"), ("en", "tr"),
        ]

        for src, dst in pairs:
            if (src, dst) in installed_pairs:
                continue

            row_card, row_layout = self.card()
            row = QHBoxLayout()

            key = f"translation:{src}-{dst}"
            detail = self.download_status.get(
                key,
                tr(ui, "model_not_installed", size="~100–150 MB"),
            )
            label = QLabel(f"{src.upper()} → {dst.upper()}\n{detail}")
            label.setWordWrap(True)
            self.model_status_labels[key] = label

            btn = QPushButton(
                tr(ui, "cancel")
                if key in self.download_cancellations
                else tr(ui, "download")
            )
            btn.setFixedWidth(120)
            if key in self.download_cancellations:
                btn.clicked.connect(
                    lambda checked=False, k=key: self.cancel_model_download(k)
                )
            else:
                btn.clicked.connect(
                    lambda checked=False, s=src, d=dst: (
                        self.start_translation_download(s, d)
                    )
                )

            row.addWidget(label, 1)
            row.addWidget(btn)

            row_layout.addLayout(row)
            self.page_layout.addWidget(row_card)

        self.page_layout.addStretch()

    def set_speech_model(self, model):
        if not self._model_change_allowed():
            return
        if not is_speech_model_installed(model):
            self.show_error(
                tr(
                    self.settings.get("ui_language", "en"),
                    "speech_not_installed",
                    model=model.capitalize(),
                )
            )
            return
        self.settings["speech_model"] = model
        save_settings(self.settings)
        self.speech.unload_model()
        self.listening_speech.unload_model()
        self.show_models_view()

    def _model_change_allowed(self):
        busy = (
            self.recording
            or self.voice_processing
            or self.screen_processing
            or self.text_processing
            or self.text_dictation_recording
            or self.text_dictation_processing
            or self.listening_active
            or self.listening_processing
            or self.listening_model_loading
        )
        if not busy:
            return True

        ui = self.settings.get("ui_language", "en")
        self.sounds.play("denied")
        QMessageBox.information(
            self,
            tr(ui, "model_change_busy_title"),
            tr(ui, "model_change_busy_message"),
        )
        return False

    def _begin_model_download(self, key):
        if key in self.download_cancellations:
            return None
        cancel_event = threading.Event()
        self.download_cancellations[key] = cancel_event
        self.download_status[key] = tr(
            self.settings.get("ui_language", "en"),
            "preparing_download",
        )
        self.active_downloads += 1
        self.show_models_view()
        return cancel_event

    def start_speech_download(self, model):
        key = f"speech:{model}"
        cancel_event = self._begin_model_download(key)
        if cancel_event is None:
            return

        def progress(percent, downloaded_mb, total_mb):
            self._emit_worker_signal(
                "model_download_progress",
                key,
                tr(
                    self.settings.get("ui_language", "en"),
                    "downloading_progress",
                    percent=percent,
                    done=downloaded_mb,
                    total=total_mb,
                ),
            )

        def work():
            try:
                download_speech_model(model, progress, cancel_event)
                self._emit_worker_signal(
                    "model_download_finished", key, True, ""
                )
            except DownloadCancelledError:
                self._emit_worker_signal(
                    "model_download_finished", key, False, ""
                )
            except Exception as error:
                self._emit_worker_signal(
                    "model_download_finished", key, False, str(error)
                )

        threading.Thread(target=work, daemon=True).start()

    def start_translation_download(self, src, dst):
        key = f"translation:{src}-{dst}"
        cancel_event = self._begin_model_download(key)
        if cancel_event is None:
            return
        pair_text = f"{src.upper()} → {dst.upper()}"

        def progress(percent, downloaded_mb, total_mb):
            self._emit_worker_signal(
                "model_download_progress",
                key,
                tr(
                    self.settings.get("ui_language", "en"),
                    "downloading_progress",
                    percent=percent,
                    done=downloaded_mb,
                    total=total_mb,
                ),
            )

        def work():
            try:
                install_translation_pair(
                    src, dst, progress, cancel_event
                )
                self._emit_worker_signal(
                    "model_download_finished", key, True, ""
                )
            except DownloadCancelledError:
                self._emit_worker_signal(
                    "model_download_finished", key, False, ""
                )
            except Exception as error:
                self._emit_worker_signal(
                    "model_download_finished",
                    key,
                    False,
                    f"{pair_text}: {error}",
                )

        threading.Thread(target=work, daemon=True).start()

    def cancel_model_download(self, key):
        cancel_event = self.download_cancellations.get(key)
        if cancel_event:
            cancel_event.set()
            text = tr(
                self.settings.get("ui_language", "en"), "cancelling"
            )
            self.download_status[key] = text
            self.on_model_download_progress(key, text)

    def on_model_download_progress(self, key, text):
        self.download_status[key] = text
        self.statusBar().showMessage(text)
        label = self.model_status_labels.get(key)
        if label is not None:
            try:
                first_line = label.text().split("\n", 1)[0]
                label.setText(f"{first_line}\n{text}")
            except RuntimeError:
                pass

    def on_model_download_finished(self, key, success, error_message):
        self.download_cancellations.pop(key, None)
        self.download_status.pop(key, None)
        self.active_downloads = max(0, self.active_downloads - 1)
        if key.startswith("translation:"):
            self.translator.refresh()
        ui = self.settings.get("ui_language", "en")
        if success:
            self.statusBar().showMessage(tr(ui, "download_complete"), 5000)
        elif error_message:
            LOGGER.error("Model download failed for %s: %s", key, error_message)
            self.download_status[key] = tr(ui, "download_failed_detail")
            self.statusBar().showMessage(
                tr(ui, "download_failed_status"), 7000
            )
        else:
            self.statusBar().showMessage(tr(ui, "download_cancelled"), 5000)
        self.show_models_view()

    def delete_speech_model_ui(self, model):
        if not self._model_change_allowed():
            return
        ui = self.settings.get("ui_language", "en")
        answer = QMessageBox.question(
            self,
            tr(ui, "delete_speech_title"),
            tr(ui, "delete_speech_message", model=model.capitalize()),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        if self.speech.model_name == model:
            self.speech.unload_model()
        if self.listening_speech.model_name == model:
            self.listening_speech.unload_model()
        try:
            delete_speech_model(model)
        except Exception as error:
            self.show_error(str(error))
            self.show_models_view()
            return

        if self.settings.get("speech_model") == model:
            fallback = next(
                (
                    candidate
                    for candidate in ("small", "base", "tiny")
                    if candidate != model
                    and is_speech_model_installed(candidate)
                ),
                None,
            )
            if fallback is not None:
                self.settings["speech_model"] = fallback
                save_settings(self.settings)
        self.show_models_view()

    def delete_translation_model_ui(self, src, dst):
        if not self._model_change_allowed():
            return
        ui = self.settings.get("ui_language", "en")
        answer = QMessageBox.question(
            self,
            tr(ui, "delete_translation_title"),
            tr(
                ui,
                "delete_translation_message",
                source=src.upper(),
                target=dst.upper(),
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            uninstall_translation_pair(src, dst)
            self.translator.refresh()
        except Exception as error:
            self.show_error(str(error))
        self.show_models_view()

    def delete_unused_models_ui(self):
        if not self._model_change_allowed():
            return
        ui = self.settings.get("ui_language", "en")
        active_speech = self.settings.get("speech_model", "small")
        used_pairs = {
            (self.settings.get("source_lang"), self.settings.get("target_lang")),
            (self.settings.get("target_lang"), self.settings.get("source_lang")),
            (
                self.settings.get("text_source_lang"),
                self.settings.get("text_target_lang"),
            ),
            (
                self.settings.get("listening_source_lang"),
                self.settings.get("listening_target_lang"),
            ),
        }
        used_pairs = {
            pair for pair in used_pairs
            if pair[0] and pair[1] and pair[0] != pair[1]
        }
        unused_speech = [
            model for model in SPEECH_MODELS
            if model != active_speech and is_speech_model_installed(model)
        ]
        unused_pairs = [
            pair for pair in get_installed_translation_pairs()
            if pair not in used_pairs
        ]
        if not unused_speech and not unused_pairs:
            self.statusBar().showMessage(tr(ui, "no_unused_models"), 5000)
            return

        answer = QMessageBox.question(
            self,
            tr(ui, "delete_unused_models"),
            tr(
                ui,
                "delete_unused_models_message",
                speech=len(unused_speech),
                pairs=len(unused_pairs),
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        freed = 0
        try:
            for model in unused_speech:
                freed += get_speech_model_size(model)
                delete_speech_model(model)
            for source, target in unused_pairs:
                freed += get_translation_model_size(source, target)
                uninstall_translation_pair(source, target)
            self.translator.refresh()
            self.listening_translator.refresh()
            self.statusBar().showMessage(
                tr(ui, "unused_models_deleted", size=format_bytes(freed)),
                7000,
            )
        except Exception as error:
            LOGGER.exception("Could not delete unused models")
            self.show_error(str(error))

    def finish_first_launch_and_go_home(self):
        if self.settings.get("first_launch", True):
            self.show_first_run_wizard(3)
            return
        self.show_translator_view()

    # ---------------- SCREEN CAPTURE / OCR ----------------

    def begin_screen_translation(self):
        ui_language = self.settings.get("ui_language", "en")
        screen_title = tr(ui_language, "screen_translation_title")

        if self.screen_processing:
            self.sounds.play("denied")
            self.screen_overlay.show_denied_message(
                tr(ui_language, "screen_already_processing"),
                self.settings.get("screen_monitor", 1),
                title=screen_title,
            )
            self.statusBar().showMessage(
                tr(ui_language, "screen_already_processing"), 3500
            )
            return

        if self.recording or self.voice_processing:
            self.sounds.play("denied")
            self.screen_overlay.show_denied_message(
                tr(ui_language, "wait_voice_for_screen"),
                self.settings.get("screen_monitor", 1),
                4000,
                title=screen_title,
            )
            return

        source = self.settings["target_lang"]
        target = self.settings["source_lang"]
        if (
            source != target
            and (source, target) not in get_installed_translation_pairs()
        ):
            self.sounds.play("denied")
            self.screen_overlay.show_denied_message(
                tr(
                    ui_language,
                    "translation_model_missing",
                    source=source.upper(),
                    target=target.upper(),
                ),
                self.settings.get("screen_monitor", 1),
                6000,
                title=screen_title,
            )
            return

        self.screen_processing = True
        self._screen_result_show_overlay = True
        self.screen_status_text = tr(ui_language, "capturing_screen")
        self.sounds.play("record_start")
        self._screen_was_visible = self.isVisible() and not self.isMinimized()

        # Never let a previous result become part of the next screenshot.
        self.screen_overlay.hide()

        try:
            self._screen_previous_foreground = (
                ctypes.windll.user32.GetForegroundWindow()
            )
        except Exception:
            self._screen_previous_foreground = None

        # Keep the application itself out of the screenshot.
        if self._screen_was_visible:
            self.hide()

        # Give Windows enough time to remove both Qt windows from the frame.
        QApplication.processEvents()
        QTimer.singleShot(180, self._start_screen_translation_worker)

    def _start_screen_translation_worker(self):
        threading.Thread(
            target=self._process_screen_translation,
            daemon=True,
        ).start()

    def _process_screen_translation(self):
        try:
            monitor_index = self.settings.get("screen_monitor", 1)
            image = self.screen_recognizer.capture_monitor(monitor_index)
            self._emit_worker_signal("screen_captured")
            self._recognize_and_translate_screen_image(image)
        except Exception as error:
            self._emit_worker_signal("screen_error", str(error))

    def _recognize_and_translate_screen_image(self, image):
        ui = self.settings.get("ui_language", "en")
        source = self.settings["target_lang"]
        target = self.settings["source_lang"]

        self._emit_worker_signal(
            "screen_status", tr(ui, "recognizing_screen")
        )
        # The Cyrillic OCR model also reads Latin accurately and preserves
        # localized game channel labels such as (Команда) and (Радио).
        recognition_language = (
            target
            if source == "en" and target in {"ru", "uk"}
            else source
        )
        lines = self.screen_recognizer.recognize_image(
            image, recognition_language
        )
        # Small game chat is re-read from a native-resolution crop. The full
        # frame is still used for ordinary pages and Discord, while Valorant /
        # Overwatch chat no longer loses wrapped lines during downscaling.
        detailed_chat_lines = self.screen_recognizer.recognize_game_chat_region(
            image,
            source,
            lines,
        )
        if detailed_chat_lines:
            lines = merge_ocr_lines(lines, detailed_chat_lines)
        paragraph_items = prepare_ocr_paragraphs(
            lines,
            source,
            image_height=image.shape[0],
            preserve_chat_language=(target if target != source else None),
            with_languages=True,
        )
        paragraphs = [item["text"] for item in paragraph_items]
        original = "\n\n".join(paragraphs).strip()

        if not original:
            raise RuntimeError(tr(ui, "no_screen_text"))

        self._emit_worker_signal(
            "screen_status",
            tr(
                ui,
                "translating_pair",
                source=source.upper(),
                target=target.upper(),
            )
        )
        if source == target:
            translated = original
        else:
            source_paragraphs = [
                item["text"] for item in paragraph_items
                if item["language"] == source
            ]
            translated_source = iter(self.translator.translate_many(
                source_paragraphs,
                source,
                target,
            ))
            translated_paragraphs = [
                next(translated_source)
                if item["language"] == source
                else item["text"]
                for item in paragraph_items
            ]
            translated = "\n\n".join(translated_paragraphs).strip()

        self._emit_worker_signal("screen_done", original, translated)

    def on_screen_captured(self):
        ui = self.settings.get("ui_language", "en")
        self.screen_status_text = tr(ui, "recognizing_screen")
        self.sounds.play("processing")
        self.show_screen_view()
        self._restore_window_after_screen_capture()

        if (
            self._screen_result_show_overlay
            and self.settings.get("screen_overlay", True)
        ):
            self.screen_overlay.show_message(
                tr(ui, "recognizing_and_translating_screen"),
                self.settings.get("screen_monitor", 1),
                30000,
                title=tr(
                    self.settings.get("ui_language", "en"),
                    "screen_translation_title",
                ),
            )

    def on_screen_status(self, text):
        self.screen_status_text = text
        if self.current_view == "screen" and hasattr(self, "screen_status_label"):
            try:
                self.screen_status_label.setText(f"● {text}")
            except RuntimeError:
                pass

    def on_screen_translation_done(self, original, translated):
        self.screen_processing = False
        self.last_screen_original = original
        self.last_screen_translation = translated
        self.screen_status_text = tr(
            self.settings.get("ui_language", "en"), "done"
        )
        add_screen_history(
            self.settings["target_lang"],
            self.settings["source_lang"],
            original,
            translated,
        )
        self.show_screen_view()

        if (
            self._screen_result_show_overlay
            and self.settings.get("screen_overlay", True)
        ):
            self.screen_overlay.show_message(
                translated,
                self.settings.get("screen_monitor", 1),
                self.settings.get("screen_overlay_seconds", 12) * 1000,
                adaptive_duration=True,
                title=tr(
                    self.settings.get("ui_language", "en"),
                    "screen_translation_title",
                ),
            )

        self.sounds.play("done")
        self._restore_window_after_screen_capture()

    def on_screen_translation_error(self, message):
        self.screen_processing = False
        LOGGER.error("Screen translation failed: %s", message)
        self.sounds.play("denied")
        self.screen_status_text = tr(
            self.settings.get("ui_language", "en"),
            "screen_error_status",
            message=message,
        )
        self.show_screen_view()
        self.screen_overlay.show_message(
            self.screen_status_text,
            self.settings.get("screen_monitor", 1),
            6000,
            title=tr(
                self.settings.get("ui_language", "en"),
                "screen_translation_title",
            ),
        )
        self._restore_window_after_screen_capture()

    def _restore_window_after_screen_capture(self):
        if self._screen_was_visible:
            self.show()
            self._screen_was_visible = False

        previous_window = self._screen_previous_foreground
        if previous_window:
            QTimer.singleShot(
                50,
                lambda: ctypes.windll.user32.SetForegroundWindow(previous_window),
            )

    # ---------------- RECORDING / TRANSLATION ----------------

    def toggle_recording(self):
        ui_language = self.settings.get("ui_language", "en")
        voice_title = tr(ui_language, "voice_translation_title")

        if self.text_dictation_recording or self.text_dictation_processing:
            self.sounds.play("denied")
            message = tr(ui_language, "wait_dictation_for_voice")
            self.screen_overlay.show_denied_message(
                message,
                self.settings.get("screen_monitor", 1),
                title=voice_title,
            )
            self.statusBar().showMessage(message, 3500)
            return

        if self.screen_processing:
            self.sounds.play("denied")
            self.screen_overlay.show_denied_message(
                tr(ui_language, "wait_screen_for_voice"),
                self.settings.get("screen_monitor", 1),
                title=voice_title,
            )
            self.statusBar().showMessage(
                tr(ui_language, "wait_screen_for_voice"), 3500
            )
            return

        if self.voice_processing:
            self.sounds.play("denied")
            self.screen_overlay.show_denied_message(
                tr(ui_language, "voice_already_processing"),
                self.settings.get("screen_monitor", 1),
                title=voice_title,
            )
            self.statusBar().showMessage(
                tr(ui_language, "voice_already_processing"), 3500
            )
            return

        if self.current_view != "translator":
            self.show_translator_view()

        if self.recording:
            self.stop_recording()
        else:
            self.start_recording()

    def start_recording(self):
        if self.recording or self.voice_processing or self.screen_processing:
            return

        ui_language = self.settings.get("ui_language", "en")
        speech_model = self.settings["speech_model"]
        if not is_speech_model_installed(speech_model):
            self.show_voice_error(
                tr(
                    ui_language,
                    "speech_model_missing",
                    model=speech_model.capitalize(),
                )
            )
            return

        source = self.settings["source_lang"]
        target = self.settings["target_lang"]
        if (
            source != target
            and (source, target) not in get_installed_translation_pairs()
        ):
            self.show_voice_error(
                tr(
                    ui_language,
                    "translation_model_missing",
                    source=source.upper(),
                    target=target.upper(),
                )
            )
            return

        self.recording = True
        self.set_status(f"● {tr(ui_language, 'listening')}")

        self._set_record_button_state(True)

        mic_device = self.settings.get("microphone", None)

        try:
            self.recorder.start(device=mic_device)
            self.sounds.play("record_start")
        except AudioRecordingError as error:
            self.recording = False
            LOGGER.exception("Could not start audio recording")
            self.show_voice_error(
                tr(
                    self.settings.get("ui_language", "en"),
                    error.message_key,
                )
            )
        except Exception as e:
            self.recording = False
            LOGGER.exception("Could not start audio recording")
            self.show_voice_error(str(e))

    def stop_recording(self):
        self.recording = False
        ui = self.settings.get("ui_language", "en")

        self._set_record_button_state(False)

        self.set_status(f"● {tr(ui, 'saving_audio')}")

        temp_file = str(Path(tempfile.gettempdir()) / "vgt_voice.wav")

        try:
            self.recorder.stop(temp_file)
        except AudioRecordingError as error:
            self.voice_processing = False
            self.set_status(f"● {tr(ui, 'ready')}")
            self.show_voice_error(
                tr(
                    self.settings.get("ui_language", "en"),
                    error.message_key,
                )
            )
            return
        except Exception as error:
            LOGGER.exception("Could not finish audio recording")
            self.voice_processing = False
            self.set_status(f"● {tr(ui, 'ready')}")
            self.show_voice_error(
                tr(
                    self.settings.get("ui_language", "en"),
                    "recording_save_failed",
                    error=error,
                )
            )
            return

        self.voice_processing = True
        self.sounds.play("processing")
        threading.Thread(target=self.process_audio, args=(temp_file,), daemon=True).start()

    def process_audio(self, audio_file):
        try:
            ui = self.settings.get("ui_language", "en")
            source = self.settings["source_lang"]
            target = self.settings["target_lang"]

            self._emit_worker_signal(
                "status",
                f"● {tr(ui, 'loading_speech_model')}"
            )
            self.speech.load_model(self.settings["speech_model"])

            self._emit_worker_signal(
                "status", f"● {tr(ui, 'recognizing')}"
            )
            original, detected = self.speech.transcribe(audio_file, source)

            if not original:
                raise Exception(tr(ui, "speech_not_recognized"))

            self._emit_worker_signal(
                "status", f"● {tr(ui, 'translating')}"
            )
            translated = self.translator.translate(original, source, target)

            paste_status = tr(ui, "not_pasted")

            if self.settings["paste_to_chat"]:
                paste_text(translated)
                paste_status = tr(ui, "pasted")

            add_history(source, target, original, translated)

            self._emit_worker_signal(
                "done", original, translated, paste_status
            )

        except Exception as e:
            self._emit_worker_signal("voice_error", str(e))
        finally:
            self._emit_worker_signal("voice_finished")

    def on_voice_processing_finished(self):
        self.voice_processing = False

    def on_translation_done(self, original, translated, paste_status):
        self.last_voice_original = original
        self.last_voice_translation = translated
        self.last_voice_paste_status = paste_status
        ui = self.settings.get("ui_language", "en")
        self.set_status(f"● {tr(ui, 'done')}")
        self.sounds.play("done")

        if self.settings.get("voice_overlay", True):
            self.screen_overlay.show_message(
                translated,
                self.settings.get("screen_monitor", 1),
                self.settings.get("screen_overlay_seconds", 12) * 1000,
                adaptive_duration=True,
                title=tr(ui, "voice_translation_title"),
            )

        if self.current_view == "translator":
            try:
                self.original_label.setText(
                    f"{tr(ui, 'original')}\n{original}"
                )
                self.translated_label.setText(
                    f"{tr(ui, 'translated')} — {paste_status}\n{translated}"
                )
                self.render_history()
            except RuntimeError:
                self.show_translator_view()

        QTimer.singleShot(
            1500,
            lambda: self.set_status(
                f"● {tr(self.settings.get('ui_language', 'en'), 'ready')}"
            ),
        )

    def set_status(self, text):
        if self.is_closing:
            return
        if self.current_view == "translator" and hasattr(self, "status_label"):
            try:
                self.status_label.setText(text)
            except RuntimeError:
                pass

    def update_download_progress(self, text):
        self.statusBar().showMessage(text)

    def show_error(self, text):
        LOGGER.error("Operation failed: %s", text)
        self.set_status(
            f"● {tr(self.settings.get('ui_language', 'en'), 'error')}"
        )
        QMessageBox.critical(
            self,
            tr(self.settings.get("ui_language", "en"), "error_title"),
            text,
        )

    def show_voice_error(self, text):
        LOGGER.error("Voice operation failed: %s", text)
        self.set_status(
            f"● {tr(self.settings.get('ui_language', 'en'), 'error')}"
        )
        self.sounds.play("denied")
        self.screen_overlay.show_denied_message(
            text,
            self.settings.get("screen_monitor", 1),
            6000,
            title=tr(
                self.settings.get("ui_language", "en"),
                "voice_translation_title",
            ),
        )

    def _perform_shutdown_cleanup(self):
        if self.is_closing:
            return
        self.is_closing = True
        self.recording = False
        self.text_dictation_recording = False
        self.recorder.abort()
        self.text_recorder.abort()
        for cancel_event in list(self.download_cancellations.values()):
            cancel_event.set()
        if self.wizard_cancel_event is not None:
            self.wizard_cancel_event.set()
        if (
            self.listening_active
            or self.system_audio_listener.running
            or self.process_audio_listener.running
        ):
            self.listening_active = False
            self.system_audio_listener.stop()
            self.process_audio_listener.stop()
        while not self.listening_audio_queue.empty():
            try:
                self.listening_audio_queue.get_nowait()
            except queue.Empty:
                break
        self.capturing_hotkey = False
        self.hotkeys.unregister()
        self.screen_hotkeys.unregister()
        self.screen_overlay.close()
        self.sounds.stop()
        LOGGER.info("Main window closed")

    def closeEvent(self, event):
        ui = self.settings.get("ui_language", "en")
        can_hide_to_tray = (
            not self.exit_requested
            and self.tray_icon is not None
            and self.settings.get("minimize_to_tray", True)
            and not self.settings.get("first_launch", True)
        )
        if can_hide_to_tray:
            event.ignore()
            self.hide()
            if not self.settings.get("tray_notice_shown", False):
                self.tray_icon.showMessage(
                    tr(ui, "tray_hidden_title"),
                    tr(ui, "tray_hidden_message"),
                    QSystemTrayIcon.MessageIcon.Information,
                    5000,
                )
                self.settings["tray_notice_shown"] = True
                save_settings(self.settings)
            return

        self._perform_shutdown_cleanup()
        if self.tray_icon is not None:
            self.tray_icon.hide()
        event.accept()
        super().closeEvent(event)
