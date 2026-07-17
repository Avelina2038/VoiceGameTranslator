from PySide6.QtCore import Qt, QTimer, QRect, QPoint
from PySide6.QtGui import QCursor, QFontMetrics, QGuiApplication
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout, QWidget
import mss


class ScreenTranslationOverlay(QWidget):
    READING_CHARACTERS_PER_SECOND = 18
    MAX_READING_SECONDS = 90
    NORMAL_CARD_STYLE = (
        "QFrame#OverlayCard {"
        "background-color: rgba(10, 14, 22, 235);"
        "border: 1px solid #11c7ee;"
        "border-radius: 12px;"
        "}"
        "QLabel { color: #f5f7ff; font-family: 'Segoe UI'; }"
        "QLabel#OverlayTitle { color: #11c7ee; font-weight: 700; }"
    )
    DENIED_CARD_STYLE = (
        "QFrame#OverlayCard {"
        "background-color: rgba(10, 14, 22, 255);"
        "border: 2px solid #ff5c7a;"
        "border-radius: 12px;"
        "}"
        "QLabel { color: #ffffff; font-family: 'Segoe UI'; }"
        "QLabel#OverlayTitle { color: #ff5c7a; font-weight: 800; }"
    )

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Screen translation")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self._passive_flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self._edit_flags = (
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setWindowFlags(self._passive_flags)
        self.position_x = 1.0
        self.position_y = 1.0
        self.editing_position = False
        self._drag_offset = None
        self._edit_geometry = None
        self._edit_original_position = (1.0, 1.0)
        self._position_saved_callback = None
        self._position_cancelled_callback = None
        self._position_change_ready = False
        self._clamping_position = False

        root_layout = QVBoxLayout(self)
        root_layout.setContentsMargins(0, 0, 0, 0)

        self.card = QFrame()
        self.card.setObjectName("OverlayCard")
        self.card.setStyleSheet(self.NORMAL_CARD_STYLE)
        card_layout = QVBoxLayout(self.card)
        card_layout.setContentsMargins(16, 12, 16, 14)
        card_layout.setSpacing(8)
        card_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        self.title_label = QLabel("SCREEN TRANSLATION")
        self.title_label.setObjectName("OverlayTitle")
        self.text_label = QLabel()
        self.text_label.setWordWrap(True)
        self.text_label.setTextInteractionFlags(Qt.TextInteractionFlag.NoTextInteraction)

        card_layout.addWidget(self.title_label)
        card_layout.addWidget(self.text_label)
        root_layout.addWidget(self.card)

        self.resize(460, 220)
        self.hide_timer = QTimer(self)
        self.hide_timer.setSingleShot(True)
        self.hide_timer.timeout.connect(self.hide)
        self.flash_timer = QTimer(self)
        self.flash_timer.setSingleShot(True)
        self.flash_timer.timeout.connect(self._restore_normal_appearance)
        self.position_save_timer = QTimer(self)
        self.position_save_timer.setSingleShot(True)
        self.position_save_timer.timeout.connect(
            self._save_position_while_editing
        )
        self.edit_timeout_timer = QTimer(self)
        self.edit_timeout_timer.setSingleShot(True)
        self.edit_timeout_timer.timeout.connect(
            lambda: self.finish_position_edit(save=False)
        )

    def set_position(self, x_ratio, y_ratio):
        self.position_x = max(0.0, min(1.0, float(x_ratio)))
        self.position_y = max(0.0, min(1.0, float(y_ratio)))

    def _selected_screen(self, monitor_index):
        screens = QGuiApplication.screens()
        screen_index = max(0, min(int(monitor_index) - 1, len(screens) - 1))
        selected_screen = screens[screen_index]

        try:
            with mss.mss() as capture:
                monitor = capture.monitors[int(monitor_index)]
            for screen in screens:
                candidate = screen.geometry()
                if (
                    candidate.x() == monitor["left"]
                    and candidate.y() == monitor["top"]
                ):
                    selected_screen = screen
                    break
        except Exception:
            pass
        return selected_screen

    def _move_to_saved_position(self, geometry, margin=24):
        available_x = max(0, geometry.width() - self.width() - margin * 2)
        available_y = max(0, geometry.height() - self.height() - margin * 2)
        x = geometry.left() + margin + round(available_x * self.position_x)
        y = geometry.top() + margin + round(available_y * self.position_y)
        self.move(x, y)

    def begin_position_edit(
        self,
        monitor_index,
        title,
        instructions,
        on_saved=None,
        on_cancelled=None,
    ):
        self.hide_timer.stop()
        self.flash_timer.stop()
        self._restore_normal_appearance()
        self._edit_original_position = (self.position_x, self.position_y)
        self._position_saved_callback = on_saved
        self._position_cancelled_callback = on_cancelled
        self.editing_position = True
        self._position_change_ready = False
        self._drag_offset = None

        self.setWindowFlags(self._edit_flags)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.card.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self.setCursor(QCursor(Qt.CursorShape.SizeAllCursor))
        self.title_label.setText(title)
        self.text_label.setText(instructions)
        self.resize(540, 170)
        self._edit_geometry = self._selected_screen(
            monitor_index
        ).availableGeometry()
        self._move_to_saved_position(self._edit_geometry)
        self.show()
        self.raise_()
        self.activateWindow()
        self.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        QTimer.singleShot(200, self._enable_position_tracking)
        self.edit_timeout_timer.start(30000)

    def _enable_position_tracking(self):
        if self.editing_position:
            self._position_change_ready = True

    def _current_position_ratios(self):
        geometry = self._edit_geometry
        if geometry is None:
            return self.position_x, self.position_y
        margin = 24
        available_x = max(1, geometry.width() - self.width() - margin * 2)
        available_y = max(1, geometry.height() - self.height() - margin * 2)
        return (
            (self.x() - geometry.left() - margin) / available_x,
            (self.y() - geometry.top() - margin) / available_y,
        )

    def _save_position_while_editing(self):
        if not self.editing_position or not self._position_change_ready:
            return
        self.finish_position_edit(save=True)

    def _clamp_edit_position(self, point):
        geometry = self._edit_geometry
        if geometry is None:
            return point
        margin = 8
        x = max(
            geometry.left() + margin,
            min(point.x(), geometry.right() - self.width() - margin + 1),
        )
        y = max(
            geometry.top() + margin,
            min(point.y(), geometry.bottom() - self.height() - margin + 1),
        )
        point.setX(x)
        point.setY(y)
        return point

    def mousePressEvent(self, event):
        if (
            self.editing_position
            and event.button() == Qt.MouseButton.LeftButton
        ):
            self._drag_offset = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            window_handle = self.windowHandle()
            if window_handle is not None and window_handle.startSystemMove():
                self._drag_offset = None
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event):
        if (
            self.editing_position
            and self._drag_offset is not None
            and event.buttons() & Qt.MouseButton.LeftButton
        ):
            point = event.globalPosition().toPoint() - self._drag_offset
            self.move(self._clamp_edit_position(point))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event):
        if self.editing_position and event.button() == Qt.MouseButton.LeftButton:
            self._drag_offset = None
            self._save_position_while_editing()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def moveEvent(self, event):
        super().moveEvent(event)
        if self.editing_position and self._position_change_ready:
            if not self._clamping_position:
                current = self.pos()
                clamped = self._clamp_edit_position(QPoint(current))
                if clamped != current:
                    self._clamping_position = True
                    self.move(clamped)
                    self._clamping_position = False
            # Native Windows dragging does not always send a Qt mouse-release
            # event. Save shortly after movement stops instead.
            self.position_save_timer.start(250)

    def keyPressEvent(self, event):
        if self.editing_position:
            if event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.finish_position_edit(save=True)
                return
            if event.key() == Qt.Key.Key_Escape:
                self.finish_position_edit(save=False)
                return
        super().keyPressEvent(event)

    def finish_position_edit(self, save):
        if not self.editing_position:
            return

        saved_callback = self._position_saved_callback
        cancelled_callback = self._position_cancelled_callback
        if save and self._edit_geometry is not None:
            self.set_position(*self._current_position_ratios())
        else:
            self.set_position(*self._edit_original_position)

        self.editing_position = False
        self._drag_offset = None
        self._position_change_ready = False
        self.position_save_timer.stop()
        self.edit_timeout_timer.stop()
        self._edit_geometry = None
        self._position_saved_callback = None
        self._position_cancelled_callback = None
        self.card.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, False
        )
        self.unsetCursor()
        self.hide()
        self.setWindowFlags(self._passive_flags)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        if save and saved_callback:
            saved_callback(self.position_x, self.position_y)
        elif not save and cancelled_callback:
            cancelled_callback()

    def _restore_normal_appearance(self):
        self.card.setStyleSheet(self.NORMAL_CARD_STYLE)
        self.setWindowOpacity(0.94)

    def _text_height(self, text, width):
        metrics = QFontMetrics(self.text_label.font())
        bounds = metrics.boundingRect(
            QRect(0, 0, max(80, width), 10000),
            int(Qt.TextFlag.TextWordWrap),
            text,
        )
        return bounds.height()

    def _fit_latest_text(self, text, width, height):
        """Fit the result while keeping the newest messages at the bottom."""
        for point_size in (10, 9, 8):
            font = self.text_label.font()
            font.setPointSize(point_size)
            self.text_label.setFont(font)
            if self._text_height(text, width) <= height:
                return text

        # A very long conversation cannot fit in a non-interactive game
        # overlay. Keep the longest suffix that fits so recent chat is shown.
        low, high = 0, len(text)
        while low < high:
            middle = (low + high) // 2
            candidate = "…\n" + text[middle:].lstrip()
            if self._text_height(candidate, width) <= height:
                high = middle
            else:
                low = middle + 1

        start = low
        while start < len(text) and not text[start].isspace():
            start += 1
        return "…\n" + text[start:].lstrip()

    def _reading_duration_ms(self, text, minimum_ms):
        visible_characters = sum(
            1 for character in text if not character.isspace()
        )
        estimated_seconds = 3 + (
            visible_characters / self.READING_CHARACTERS_PER_SECOND
        )
        estimated_ms = int(estimated_seconds * 1000)
        maximum_ms = self.MAX_READING_SECONDS * 1000
        return min(maximum_ms, max(int(minimum_ms), estimated_ms))

    def show_message(
        self,
        text,
        monitor_index=1,
        duration_ms=12000,
        adaptive_duration=False,
        title=None,
    ):
        if self.editing_position:
            return
        self.flash_timer.stop()
        self._restore_normal_appearance()
        clean_text = text.strip() or "No text found"
        self.title_label.setText(title or "SCREEN TRANSLATION")

        selected_screen = self._selected_screen(monitor_index)
        geometry = selected_screen.availableGeometry()

        # Adapt to monitor size: large enough for a conversation while still
        # leaving most of the game visible.
        overlay_width = max(520, min(760, int(geometry.width() * 0.34)))
        max_overlay_height = max(
            320, min(720, int(geometry.height() * 0.52))
        )
        text_width = overlay_width - 40

        fitted_text = self._fit_latest_text(
            clean_text,
            text_width,
            max_overlay_height - 70,
        )
        self.text_label.setText(fitted_text)

        # Shrink the card to its actual content. It only reaches the maximum
        # height when the translated text genuinely needs that much room.
        content_height = self._text_height(fitted_text, text_width)
        overlay_height = max(
            140,
            min(max_overlay_height, content_height + 70),
        )
        self.resize(overlay_width, overlay_height)

        self._move_to_saved_position(geometry)

        self.show()
        self.raise_()
        if adaptive_duration:
            duration_ms = self._reading_duration_ms(
                fitted_text,
                duration_ms,
            )
        self.hide_timer.start(max(1000, int(duration_ms)))

    def show_denied_message(
        self,
        text,
        monitor_index=1,
        duration_ms=3000,
        title=None,
    ):
        self.show_message(
            text,
            monitor_index,
            duration_ms,
            title=title,
        )
        self.card.setStyleSheet(self.DENIED_CARD_STYLE)
        self.setWindowOpacity(1.0)
        self.flash_timer.start(450)
