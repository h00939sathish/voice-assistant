"""
Orb Overlay - Siri-like layered HUD orb, screen-clamped transcription pill,
and glassmorphic conversation drawer.
Runs in a separate process to avoid blocking the main assistant loop.
"""

import json
import logging
import os
import sys
from datetime import datetime
from multiprocessing import Process, Queue
from pathlib import Path

logger = logging.getLogger(__name__)

try:
    from PyQt6.QtCore import (
        QPoint,
        Qt,
        QTimer,
    )
    from PyQt6.QtGui import (
        QColor,
        QPainter,
        QPen,
    )
    from PyQt6.QtWidgets import (
        QApplication,
        QFrame,
        QHBoxLayout,
        QLabel,
        QPushButton,
        QScrollArea,
        QSizePolicy,
        QVBoxLayout,
        QWidget,
    )

    PYQT_AVAILABLE = True
except ImportError:
    PYQT_AVAILABLE = False
    logger.warning("PyQt6 not installed. Orb overlay disabled.")
    # Placeholder bases so the Qt widget subclasses below can still be
    # *defined* (they are never instantiated when PyQt6 is unavailable).
    QFrame = QWidget = QLabel = object

from assistant.orb_animations import (
    STATE_COLORS,
    STATE_LABELS,
    OrbAnimations,
    OrbState,
    ParticleSystem,
    compute_anchored_panel_geometry,
)
from assistant.orb_renderer import OrbRenderer


def _screen_rect() -> tuple[int, int, int, int]:
    if not PYQT_AVAILABLE:
        return (0, 0, 1920, 1080)
    screen = QApplication.primaryScreen()
    if screen is None:
        return (0, 0, 1920, 1080)
    geom = screen.availableGeometry()
    return (geom.x(), geom.y(), geom.width(), geom.height())


class MessageWidget(QFrame):
    """Sleek message bubble for the conversation drawer."""

    def __init__(self, text: str, is_user: bool = True, timestamp: str | None = None):
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(10, 8, 10, 8)
        layout.setSpacing(3)

        role_label = "You" if is_user else "Buddy"
        stamp = timestamp or datetime.now().strftime("%H:%M")

        bg_color = (
            "rgba(56, 189, 248, 34)" if is_user else "rgba(255, 255, 255, 16)"
        )
        border_color = (
            "rgba(56, 189, 248, 95)" if is_user else "rgba(255, 255, 255, 36)"
        )
        meta_color = "#7DD3FC" if is_user else "#94A3B8"

        self.setStyleSheet(f"""
            MessageWidget {{
                background-color: {bg_color};
                border: 1px solid {border_color};
                border-radius: 12px;
                margin: 2px 0px;
            }}
        """)

        meta = QLabel(f"{role_label} · {stamp}")
        meta.setStyleSheet(
            f"background: transparent; border: none; color: {meta_color}; "
            "font-family: 'JetBrainsMono Nerd Font', sans-serif; "
            "font-size: 10px; font-weight: 600;"
        )
        layout.addWidget(meta)

        label = QLabel(text)
        label.setWordWrap(True)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setStyleSheet(
            "background: transparent; border: none; color: #E8ECF2; "
            "font-family: 'JetBrainsMono Nerd Font', sans-serif; font-size: 12px;"
        )
        layout.addWidget(label)


class HistoryPanel(QWidget):
    """Glassmorphism conversation drawer anchored inside screen bounds."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("BuddyHistory")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setFixedSize(340, 420)

        self._state_color = QColor(*STATE_COLORS[OrbState.IDLE])
        self._state_label = STATE_LABELS[OrbState.IDLE]
        self._message_count = 0

        self.main_layout = QVBoxLayout(self)
        self.main_layout.setContentsMargins(12, 12, 12, 12)
        self.main_layout.setSpacing(8)

        # Header row
        header = QWidget()
        header.setStyleSheet("background: transparent;")
        header_layout = QHBoxLayout(header)
        header_layout.setContentsMargins(4, 2, 4, 4)
        header_layout.setSpacing(8)

        self._dot_label = QLabel("●")
        self._dot_label.setStyleSheet(
            "background: transparent; color: #6E7C94; font-size: 11px;"
        )
        header_layout.addWidget(self._dot_label)

        self._header_title = QLabel("Buddy · READY")
        self._header_title.setStyleSheet(
            "background: transparent; color: #E8ECF2; "
            "font-family: 'JetBrainsMono Nerd Font', sans-serif; "
            "font-size: 12px; font-weight: 700;"
        )
        header_layout.addWidget(self._header_title)
        header_layout.addStretch()

        close_btn = QPushButton("✕")
        close_btn.setFixedSize(22, 22)
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet("""
            QPushButton {
                background: rgba(255, 255, 255, 18);
                border: 1px solid rgba(255, 255, 255, 36);
                border-radius: 11px;
                color: #CBD5E1;
                font-size: 11px;
                font-weight: 700;
            }
            QPushButton:hover {
                background: rgba(239, 68, 68, 90);
                color: #FFFFFF;
            }
        """)
        close_btn.clicked.connect(self.hide_panel)
        header_layout.addWidget(close_btn)
        self.main_layout.addWidget(header)

        # Divider
        divider = QFrame()
        divider.setFixedHeight(1)
        divider.setStyleSheet("background: rgba(255, 255, 255, 24); border: none;")
        self.main_layout.addWidget(divider)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setStyleSheet("background: transparent; border: none;")
        self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self.container = QWidget()
        self.container.setStyleSheet("background: transparent;")
        self.container_layout = QVBoxLayout(self.container)
        self.container_layout.setContentsMargins(0, 0, 0, 0)
        self.container_layout.setSpacing(6)
        self.container_layout.addStretch()

        self._empty_label = QLabel("No conversation messages yet.\nRight-click the orb to toggle this drawer.")
        self._empty_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_label.setWordWrap(True)
        self._empty_label.setStyleSheet(
            "background: transparent; color: #94A3B8; "
            "font-family: 'JetBrainsMono Nerd Font', sans-serif; "
            "font-size: 11px; padding: 24px 12px;"
        )
        self.container_layout.insertWidget(0, self._empty_label)

        self.scroll.setWidget(self.container)
        self.main_layout.addWidget(self.scroll)

        self._is_visible = False
        self._auto_hide_timer = QTimer()
        self._auto_hide_timer.timeout.connect(self._auto_hide)
        self.hide()

    def set_orb_state(self, state: OrbState, color: QColor):
        self._state_color = QColor(color)
        self._state_label = STATE_LABELS.get(state, state.value.upper()) or "IDLE"
        hex_c = self._state_color.name()
        self._dot_label.setStyleSheet(
            f"background: transparent; color: {hex_c}; font-size: 11px;"
        )
        self._header_title.setText(f"Buddy · {self._state_label}")
        if self._is_visible:
            self.update()

    def add_message(self, text: str, is_user: bool = True):
        if self._message_count == 0 and self._empty_label is not None:
            self._empty_label.hide()
        self._message_count += 1
        msg = MessageWidget(text, is_user)
        self.container_layout.insertWidget(self.container_layout.count() - 1, msg)
        # Keep recent 40 messages in drawer so it stays light
        while self._message_count > 40:
            item = self.container_layout.takeAt(1)
            if item and item.widget():
                item.widget().deleteLater()
            self._message_count -= 1
        QTimer.singleShot(
            80,
            lambda: self.scroll.verticalScrollBar().setValue(
                self.scroll.verticalScrollBar().maximum()
            ),
        )
        if not self._is_visible:
            self.show_panel()

    def show_panel(self, auto_hide_ms: int = 10000):
        self._is_visible = True
        self._auto_hide_timer.stop()
        self.show()
        self.raise_()
        if auto_hide_ms > 0:
            self._auto_hide_timer.start(auto_hide_ms)

    def hide_panel(self):
        self._is_visible = False
        self._auto_hide_timer.stop()
        self.hide()

    def toggle(self):
        if self._is_visible:
            self.hide_panel()
        else:
            self.show_panel(auto_hide_ms=0)

    def _auto_hide(self):
        if self._is_visible:
            self.hide_panel()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg_color = QColor(16, 19, 24, 228)
        painter.setBrush(bg_color)
        border = QColor(self._state_color)
        border.setAlpha(95)
        painter.setPen(QPen(border, 1.4))
        painter.drawRoundedRect(self.rect().adjusted(1, 1, -1, -1), 16, 16)


class TranscriptionWidget(QLabel):
    """Floating glass transcription pill anchored above or below the orb."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("BuddyTranscript")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.Tool
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setWordWrap(True)
        self.setMaximumWidth(380)
        self._full_text = ""
        self._typed_chars = 0
        self._is_partial = False
        self._hide_timer = QTimer()
        self._hide_timer.timeout.connect(self.hide)
        self._type_timer = QTimer()
        self._type_timer.timeout.connect(self._advance_char)
        self._type_speed_ms = 24
        self.hide()

    def set_text(self, text: str, is_partial: bool = False):
        self._is_partial = is_partial
        self._hide_timer.stop()
        self._type_timer.stop()

        if is_partial:
            self._full_text = ""
            self._typed_chars = 0
            self.setText(text)
            self._apply_style(is_partial)
            self.show()
            self.raise_()
        else:
            self._full_text = text
            self._typed_chars = 0
            self._apply_style(is_partial)
            self.show()
            self.raise_()
            self._type_timer.start(self._type_speed_ms)

    def _advance_char(self):
        if self._typed_chars < len(self._full_text):
            self._typed_chars += 1
            self.setText(self._full_text[: self._typed_chars])
            self.adjustSize()
        else:
            self._type_timer.stop()
            self._hide_timer.start(4000)

    def _apply_style(self, is_partial: bool):
        bg_opacity = "185" if is_partial else "228"
        text_color = "#CBD5E1" if is_partial else "#F8FAFC"
        border_color = (
            "rgba(56, 189, 248, 120)" if is_partial else "rgba(255, 255, 255, 70)"
        )
        self.setStyleSheet(f"""
            QLabel {{
                color: {text_color};
                font-size: 13px;
                font-family: 'JetBrainsMono Nerd Font', sans-serif;
                background: rgba(16, 19, 24, {bg_opacity});
                padding: 9px 16px;
                border-radius: 16px;
                border: 1px solid {border_color};
            }}
        """)
        self.adjustSize()

    def position_near_orb(
        self, orb_x: int, orb_y: int, orb_width: int, orb_height: int
    ):
        self.adjustSize()
        w = max(self.width(), 120)
        h = max(self.height(), 36)
        x, y = compute_anchored_panel_geometry(
            orb_x,
            orb_y,
            orb_width,
            orb_height,
            w,
            h,
            _screen_rect(),
            placement="vertical",
            gap=8,
            margin=12,
        )
        self.move(x, y)

    def position_below(self, orb_x: int, orb_y: int, orb_size: int):
        self.position_near_orb(orb_x, orb_y, orb_size, orb_size)


if PYQT_AVAILABLE:

    class FullScreenOverlay(QWidget):
        """Full screen transparent black overlay that fades in/out."""

        def __init__(self):
            super().__init__()
            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
                | Qt.WindowType.WindowTransparentForInput
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            screen = QApplication.primaryScreen().geometry()
            self.setGeometry(screen)
            self.setStyleSheet("background-color: transparent;")
            self._target_opacity = 0.0
            self._current_opacity = 0.0
            self._animation_timer = QTimer(self)
            self._animation_timer.timeout.connect(self._animate_opacity)
            self._animation_timer.start(16)
            self.hide()

        def set_target_opacity(self, opacity: float):
            self._target_opacity = opacity
            if opacity > 0:
                self.show()

        def _animate_opacity(self):
            diff = self._target_opacity - self._current_opacity
            if abs(diff) > 0.01:
                self._current_opacity += diff * 0.1
                self.update()
            elif self._target_opacity == 0.0 and self._current_opacity < 0.01:
                self._current_opacity = 0.0
                self.hide()

        def paintEvent(self, event):
            if self._current_opacity <= 0:
                return
            painter = QPainter(self)
            painter.setOpacity(self._current_opacity)
            painter.fillRect(self.rect(), QColor(0, 0, 0, 160))

    class OrbWindow(QWidget):
        """Transparent floating window with redesigned HUD orb and state pill."""

        def __init__(self, size: int = 200):
            super().__init__()
            self.setWindowTitle("BuddyOrb")
            self._size = size
            self._win_width = size
            self._win_height = size + 30
            self._state = OrbState.HIDDEN
            self._base_color = QColor(*STATE_COLORS[OrbState.IDLE])
            self._emotion_tint: tuple[int, int, int] | None = None
            self._audio_level = 0.0

            self._is_hovered = False
            self._shake_offset = 0.0
            self._shake_timer = QTimer()
            self._shake_timer.timeout.connect(self._update_shake)

            self._show_snap_hint = False
            self._snap_hint_timer = QTimer()
            self._snap_hint_timer.timeout.connect(
                lambda: setattr(self, "_show_snap_hint", False)
            )

            self._particles = ParticleSystem()
            self._animations = OrbAnimations()
            self._renderer = OrbRenderer(size, self._base_color)

            self._drag_start = QPoint()
            self._dragging = False

            self._pos_file = str(Path.home() / ".buddy_orb_position.json")
            self._loaded_pos = self._load_position()

            self.setWindowFlags(
                Qt.WindowType.FramelessWindowHint
                | Qt.WindowType.WindowStaysOnTopHint
                | Qt.WindowType.Tool
            )
            self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
            self.setFixedSize(self._win_width, self._win_height)
            self.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            self.setMouseTracking(True)

            self._position_window()
            self.history = HistoryPanel()
            self._update_history_pos()

            self.transcription = TranscriptionWidget()

            self._timer = QTimer(self)
            self._timer.timeout.connect(self._animate)
            self._timer.start(16)

            self._last_dt = 0.016
            self._prev_state = self._state

        def _load_position(self) -> tuple[int, int] | None:
            try:
                with open(self._pos_file) as f:
                    data = json.load(f)
                    return data.get("x"), data.get("y")
            except Exception:
                return None

        def _save_position(self):
            try:
                with open(self._pos_file, "w") as f:
                    json.dump({"x": self.x(), "y": self.y()}, f)
            except Exception:
                pass

        def _position_window(self):
            sx, sy, sw, sh = _screen_rect()
            if self._loaded_pos:
                x, y = self._loaded_pos
                x = max(sx, min(x, sx + sw - self._win_width))
                y = max(sy, min(y, sy + sh - self._win_height))
            else:
                x = sx + sw - self._win_width - 20
                y = sy + sh - self._win_height - 24
            self.move(x, y)
            if hasattr(self, "history"):
                self._update_history_pos()
            if hasattr(self, "transcription"):
                self._update_transcription_pos()

        def _update_history_pos(self):
            if hasattr(self, "history"):
                x, y = compute_anchored_panel_geometry(
                    self.x(),
                    self.y(),
                    self._win_width,
                    self._win_height,
                    self.history.width(),
                    self.history.height(),
                    _screen_rect(),
                    placement="horizontal",
                    gap=12,
                    margin=12,
                )
                self.history.move(x, y)

        def _update_transcription_pos(self):
            if hasattr(self, "transcription"):
                self.transcription.position_near_orb(
                    self.x(), self.y(), self._win_width, self._win_height
                )

        def add_history(self, text: str, is_user: bool):
            self.history.add_message(text, is_user)

        def set_transcription(self, text: str, is_partial: bool = False):
            self.transcription.set_text(text, is_partial)
            self._update_transcription_pos()

        def set_audio_level(self, level: float):
            self._audio_level = max(0.0, min(1.0, level))

        def history_toggle(self):
            self._update_history_pos()
            self.history.toggle()

        def mousePressEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton:
                self._drag_start = event.globalPosition().toPoint() - self.pos()
                self._dragging = False
                self._show_snap_hint = False
                self._snap_hint_timer.stop()
                event.accept()
            elif event.button() == Qt.MouseButton.RightButton:
                self.history_toggle()
                event.accept()

        def mouseMoveEvent(self, event):
            if event.buttons() & Qt.MouseButton.LeftButton:
                delta = event.globalPosition().toPoint() - self._drag_start
                if not self._dragging and (delta - self.pos()).manhattanLength() > 5:
                    self._dragging = True
                if self._dragging:
                    sx, sy, sw, sh = _screen_rect()
                    cx = max(sx, min(delta.x(), sx + sw - self._win_width))
                    cy = max(sy, min(delta.y(), sy + sh - self._win_height))
                    self.move(cx, cy)
                    self._check_snap_hint(event.globalPosition().toPoint())
                    self._update_history_pos()
                    self._update_transcription_pos()
                    self._show_snap_hint = True
                    self.update()
            super().mouseMoveEvent(event)

        def mouseReleaseEvent(self, event):
            if event.button() == Qt.MouseButton.LeftButton:
                if self._dragging:
                    self._save_position()
                    self._dragging = False
                    self._show_snap_hint = False
                    self.update()
                else:
                    self.history_toggle()
                self._drag_start = QPoint()
            super().mouseReleaseEvent(event)

        def _check_snap_hint(self, global_pos: QPoint):
            screen = QApplication.primaryScreen().geometry()
            margin = 30
            for _corner_name, cx, cy in [
                ("top-left", 0, 0),
                ("top-right", screen.width(), 0),
                ("bottom-left", 0, screen.height()),
                ("bottom-right", screen.width(), screen.height()),
            ]:
                if (
                    abs(global_pos.x() - cx) < margin
                    and abs(global_pos.y() - cy) < margin
                ):
                    self._show_snap_hint = True
                    return

        def enterEvent(self, event):
            self._is_hovered = True
            super().enterEvent(event)

        def leaveEvent(self, event):
            self._is_hovered = False
            super().leaveEvent(event)

        def _update_shake(self):
            import random

            self._shake_offset = random.uniform(-4, 4)
            self.update()

        def moveEvent(self, event):
            self._update_history_pos()
            self._update_transcription_pos()
            super().moveEvent(event)

        def set_emotion_tint(self, rgb: tuple[int, int, int] | None):
            """Blend a subtle mood warmth without obscuring the state colour."""
            self._emotion_tint = rgb
            self._apply_base_color()
            self.update()

        def _apply_base_color(self):
            rgba = STATE_COLORS.get(self._state, (110, 124, 148, 200))
            if self._emotion_tint is None or self._state in {
                OrbState.LISTENING,
                OrbState.PROCESSING,
                OrbState.ERROR,
                OrbState.SUCCESS,
            }:
                self._base_color = QColor(*rgba)
            else:
                blend = 0.22
                r, g, b = self._emotion_tint
                mixed = tuple(
                    int(channel * (1 - blend) + tint * blend)
                    for channel, tint in zip(rgba[:3], (r, g, b), strict=True)
                )
                alpha = rgba[3] if len(rgba) > 3 else 220
                self._base_color = QColor(*mixed, alpha)
            self._renderer.base_color = self._base_color
            if hasattr(self, "history"):
                self.history.set_orb_state(self._state, self._base_color)

        def set_state(self, state: OrbState):
            old_state = self._state
            self._state = state

            self._apply_base_color()

            if state == OrbState.HIDDEN:
                self.hide()
                self.transcription.hide()
                self.history.hide_panel()
                self._shake_timer.stop()
                return

            if state == OrbState.ERROR:
                self._shake_timer.start(50)
            else:
                self._shake_timer.stop()
                self._shake_offset = 0.0

            cx = self._win_width // 2
            cy = self._size // 2

            if state == OrbState.SUCCESS:
                self._particles.starburst(
                    cx, cy, 12, QColor(*STATE_COLORS[OrbState.SUCCESS])
                )
                QTimer.singleShot(2000, lambda: self.set_state(OrbState.IDLE))

            if old_state != state:
                if state == OrbState.LISTENING:
                    self._particles.burst(
                        cx,
                        cy,
                        8,
                        QColor(*STATE_COLORS[OrbState.LISTENING]),
                        speed=60,
                        upward=True,
                    )
                elif state == OrbState.SPEAKING:
                    self._particles.burst(
                        cx,
                        cy,
                        6,
                        QColor(*STATE_COLORS[OrbState.SPEAKING]),
                        speed=40,
                        upward=True,
                        gravity=20,
                    )
                elif state == OrbState.WAKE:
                    self._particles.burst(
                        cx,
                        cy,
                        10,
                        QColor(*STATE_COLORS[OrbState.WAKE]),
                        speed=70,
                        upward=False,
                    )
                elif state == OrbState.PROCESSING:
                    self._particles.burst(
                        cx, cy, 5, QColor(*STATE_COLORS[OrbState.PROCESSING]), speed=50
                    )

            self._prev_state = old_state
            self.show()
            self.raise_()
            self._update_transcription_pos()

        def _animate(self):
            dt = self._last_dt
            self._animations.update(
                self._state, dt, self._audio_level, self._is_hovered
            )
            self._particles.update(dt)
            self.update()

        def paintEvent(self, event):
            if self._state == OrbState.HIDDEN:
                return

            painter = QPainter(self)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setClipRect(self.rect())

            if self._state == OrbState.ERROR:
                painter.save()
                painter.translate(self._shake_offset, 0)

            cx = self._win_width // 2
            cy = self._size // 2
            badge_y = self._win_height - 26

            self._particles.draw(painter)
            self._renderer.base_color = self._base_color
            self._renderer.draw_orb(
                painter,
                self._state,
                self._animations,
                self._is_hovered,
                center_x=cx,
                center_y=cy,
                badge_y=badge_y,
            )

            if self._show_snap_hint:
                self._renderer.set_last_pos(self.pos())
                self._renderer.draw_snap_hint(painter)

            if self._state == OrbState.ERROR:
                painter.restore()


def _run_orb_process(queue: Queue):
    """Entry point for the orb overlay process."""
    if not PYQT_AVAILABLE:
        logger.error("PyQt6 not available, orb process exiting")
        return

    # Wayland gives no window positioning. Run the orb through XWayland so the
    # compositor honours its geometry, then pin it with a Hyprland window rule.
    if sys.platform.startswith("linux") and os.environ.get("DISPLAY"):
        # Override "wayland;xcb" from the session: the orb needs XWayland.
        os.environ["QT_QPA_PLATFORM"] = "xcb"

    app = QApplication(sys.argv)
    app.setApplicationName("BuddyOrb")
    orb = OrbWindow(size=200)
    orb.set_state(OrbState.HIDDEN)

    def check_queue():
        max_batch = 20
        processed = 0
        while not queue.empty() and processed < max_batch:
            try:
                msg = queue.get_nowait()
                if msg == "quit":
                    app.quit()
                    return
                elif isinstance(msg, dict):
                    if "text" in msg:
                        orb.add_history(msg["text"], msg.get("is_user", True))
                    elif "transcription" in msg:
                        orb.set_transcription(
                            msg["transcription"], msg.get("is_partial", False)
                        )
                    elif "audio_level" in msg:
                        orb.set_audio_level(msg["audio_level"])
                    elif "emotion_tint" in msg:
                        tint = msg["emotion_tint"]
                        orb.set_emotion_tint(tuple(tint) if tint else None)
                    elif "action" in msg and msg["action"] == "toggle_history":
                        orb.history_toggle()
                elif isinstance(msg, float):
                    orb.set_audio_level(msg)
                elif msg in [s.value for s in OrbState]:
                    orb.set_state(OrbState(msg))
                processed += 1
            except Exception as e:
                logger.debug(f"Queue processing error: {e}")
                break

    timer = QTimer()
    timer.timeout.connect(check_queue)
    timer.start(16)

    app.exec()


class OrbOverlay:
    """Controller for the orb overlay process."""

    def __init__(self):
        self._queue: Queue | None = None
        self._process: Process | None = None

    def start(self):
        if not PYQT_AVAILABLE:
            logger.warning("Orb overlay disabled (PyQt6 not installed)")
            return

        self._queue = Queue()
        self._process = Process(
            target=_run_orb_process, args=(self._queue,), daemon=True
        )
        self._process.start()
        logger.info("   Orb overlay started")

    def set_state(self, state: str):
        if self._queue:
            try:
                self._queue.put_nowait(state)
            except Exception:
                pass

    def add_message(self, text: str, is_user: bool = True):
        if self._queue:
            try:
                self._queue.put_nowait({"text": text, "is_user": is_user})
            except Exception:
                pass

    def set_transcription(self, text: str, is_partial: bool = False):
        if self._queue:
            try:
                self._queue.put_nowait(
                    {"transcription": text, "is_partial": is_partial}
                )
            except Exception:
                pass

    def set_audio_level(self, level: float):
        if self._queue:
            try:
                self._queue.put_nowait({"audio_level": float(level)})
            except Exception:
                pass

    def set_emotion_tint(self, rgb: tuple[int, int, int] | None):
        """Ask the orb process to blend the current mood into its colour."""
        if self._queue:
            try:
                self._queue.put_nowait({"emotion_tint": list(rgb) if rgb else None})
            except Exception:
                pass

    def toggle_history(self):
        if self._queue:
            try:
                self._queue.put_nowait({"action": "toggle_history"})
            except Exception:
                pass

    def show(self):
        self.set_state("idle")

    def hide(self):
        self.set_state("hidden")

    def wake(self):
        self.set_state("wake")

    def listening(self):
        self.set_state("listening")

    def speaking(self):
        self.set_state("speaking")

    def processing(self):
        self.set_state("processing")

    def success(self):
        self.set_state("success")

    def error(self):
        self.set_state("error")

    def stop(self):
        if self._queue:
            self._queue.put("quit")
        if self._process:
            self._process.join(timeout=1.0)
            if self._process.is_alive():
                self._process.terminate()
