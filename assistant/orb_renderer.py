"""
Orb Renderer - Layered Siri/HUD orb drawing logic and state badge rendering.
"""

import math

from assistant.orb_animations import STATE_LABELS, OrbState

try:
    from PyQt6.QtCore import QPointF, QRectF, Qt
    from PyQt6.QtGui import (
        QColor,
        QFont,
        QPainter,
        QPen,
        QRadialGradient,
    )
    from PyQt6.QtWidgets import QApplication

    PYQT_AVAILABLE = True
except ImportError:
    PYQT_AVAILABLE = False


class OrbRenderer:
    def __init__(self, size: int, base_color: "QColor"):
        self._size = size
        self._base_color = base_color

    @property
    def size(self) -> int:
        return self._size

    @property
    def base_color(self) -> "QColor":
        return self._base_color

    @base_color.setter
    def base_color(self, value: "QColor"):
        self._base_color = value

    def draw_orb(
        self,
        painter: "QPainter",
        state,
        animations,
        is_hovered: bool,
        center_x: int | None = None,
        center_y: int | None = None,
        badge_y: int | None = None,
    ):
        if state.value == "hidden":
            return

        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        cx = self._size // 2 if center_x is None else center_x
        cy = self._size // 2 if center_y is None else center_y
        base_radius = max(36, int(self._size * 0.24))
        max_radius = max(base_radius + 10, int(self._size * 0.34))

        radius = animations.calculate_radius(state, base_radius, max_radius)
        glow_alpha = animations.get_glow_alpha(state)

        self._draw_ambient_glow(painter, cx, cy, radius, glow_alpha)
        self._draw_state_halo(painter, cx, cy, radius, state, animations)

        if is_hovered:
            self._draw_hover_rim(
                painter, cx, cy, radius, animations.hover_glow_multiplier
            )

        self._draw_main_orb(painter, cx, cy, radius, state)
        self._draw_state_glyph(painter, cx, cy, radius, state, animations)
        self._draw_inner_highlight(painter, cx, cy, radius)

        if badge_y is not None:
            self._draw_state_badge(painter, cx, badge_y, state)

    def _draw_ambient_glow(
        self,
        painter: "QPainter",
        cx: int,
        cy: int,
        radius: float,
        glow_alpha: int,
    ):
        glow_r = radius + 28
        grad = QRadialGradient(float(cx), float(cy), glow_r)
        c0 = QColor(self._base_color)
        c0.setAlpha(min(200, int(glow_alpha * 1.15)))
        c1 = QColor(self._base_color)
        c1.setAlpha(max(0, int(glow_alpha * 0.45)))
        c2 = QColor(self._base_color)
        c2.setAlpha(0)
        grad.setColorAt(0.25, c0)
        grad.setColorAt(0.65, c1)
        grad.setColorAt(1.0, c2)
        painter.setBrush(grad)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(cx, cy), glow_r, glow_r)

    def _draw_state_halo(
        self,
        painter: "QPainter",
        cx: int,
        cy: int,
        radius: float,
        state,
        animations,
    ):
        phase = getattr(animations, "animation_phase", 0.0)
        orbit_deg = math.degrees(getattr(animations, "orbit_angle", 0.0))
        audio = getattr(animations, "smooth_audio_level", 0.0)

        if state == OrbState.LISTENING:
            # Dual expanding sonar rings
            for offset in (0.0, 0.5):
                t = ((phase / (2 * math.pi)) + offset) % 1.0
                ring_r = radius + 6 + t * 22
                ring_alpha = int(170 * (1.0 - t) * (0.55 + 0.45 * audio))
                c = QColor(self._base_color)
                c.setAlpha(max(0, min(255, ring_alpha)))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(c, 2.0))
                painter.drawEllipse(QPointF(cx, cy), ring_r, ring_r)

            # Circular radial audio spectrum petals
            spoke_count = 24
            inner_r = radius + 4
            for i in range(spoke_count):
                ang = (2 * math.pi * i / spoke_count) + phase * 0.35
                wave = 0.35 + 0.65 * abs(math.sin(ang * 3 + phase * 2.0))
                spoke_len = 3.0 + (16.0 * max(0.08, audio) * wave)
                c = QColor(self._base_color)
                c.setAlpha(int(140 + 95 * min(1.0, audio + 0.2)))
                painter.setPen(
                    QPen(
                        c,
                        2.2,
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                    )
                )
                x1 = cx + math.cos(ang) * inner_r
                y1 = cy + math.sin(ang) * inner_r
                x2 = cx + math.cos(ang) * (inner_r + spoke_len)
                y2 = cy + math.sin(ang) * (inner_r + spoke_len)
                painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        elif state == OrbState.PROCESSING:
            # Dual rotating orbital comet arcs
            arc_r = radius + 9
            rect = QRectF(cx - arc_r, cy - arc_r, arc_r * 2, arc_r * 2)
            primary = QColor(self._base_color)
            primary.setAlpha(235)
            secondary = QColor(255, 255, 255, 175)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(
                QPen(
                    primary,
                    3.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawArc(rect, int(-orbit_deg * 16), 110 * 16)
            painter.setPen(
                QPen(
                    secondary,
                    2.2,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                )
            )
            painter.drawArc(rect, int((-orbit_deg + 180) * 16), 75 * 16)

        elif state == OrbState.SPEAKING:
            # Harmonic breathing voice rings
            for idx in range(2):
                wave = (math.sin(phase * 1.4 + idx * math.pi) + 1.0) / 2.0
                ring_r = radius + 6 + idx * 8 + wave * 6
                c = QColor(self._base_color)
                c.setAlpha(int(160 - idx * 55))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(c, 2.0 - idx * 0.5))
                painter.drawEllipse(QPointF(cx, cy), ring_r, ring_r)

        elif state == OrbState.WAKE:
            t = (phase / (2 * math.pi)) % 1.0
            ring_r = radius + 4 + t * 24
            c = QColor(self._base_color)
            c.setAlpha(int(210 * (1.0 - t)))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(c, 2.5))
            painter.drawEllipse(QPointF(cx, cy), ring_r, ring_r)

        elif state == OrbState.ERROR:
            ring_r = radius + 8
            c = QColor(239, 68, 68, 190)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(c, 2.2, Qt.PenStyle.DashLine))
            painter.drawEllipse(QPointF(cx, cy), ring_r, ring_r)

    def _draw_hover_rim(
        self,
        painter: "QPainter",
        cx: int,
        cy: int,
        radius: float,
        glow_multiplier: float,
    ):
        rim_color = QColor(255, 255, 255, min(140, int(55 * glow_multiplier)))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(rim_color, 1.5))
        painter.drawEllipse(QPointF(cx, cy), radius + 4, radius + 4)

    def _draw_main_orb(
        self, painter: "QPainter", cx: int, cy: int, radius: float, state
    ):
        # Deep glass backing + luminous core gradient
        grad = QRadialGradient(
            QPointF(cx - radius * 0.18, cy - radius * 0.18),
            radius * 1.15,
        )
        core = QColor(self._base_color)
        core = core.lighter(135)
        core.setAlpha(245)

        mid = QColor(self._base_color)
        mid.setAlpha(220)

        edge = QColor(self._base_color).darker(185)
        edge.setAlpha(235)

        grad.setColorAt(0.0, core)
        grad.setColorAt(0.55, mid)
        grad.setColorAt(1.0, edge)

        painter.setBrush(grad)
        border = QColor(255, 255, 255, 130 if state != OrbState.IDLE else 80)
        painter.setPen(QPen(border, 1.6))
        painter.drawEllipse(QPointF(cx, cy), radius, radius)

        # Subtle inner concentric ring for depth
        inner_ring = QColor(255, 255, 255, 45)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(inner_ring, 1.0))
        painter.drawEllipse(QPointF(cx, cy), radius * 0.72, radius * 0.72)

    def _draw_state_glyph(
        self,
        painter: "QPainter",
        cx: int,
        cy: int,
        radius: float,
        state,
        animations,
    ):
        phase = getattr(animations, "animation_phase", 0.0)
        audio = getattr(animations, "smooth_audio_level", 0.0)
        fg = QColor(255, 255, 255, 225)

        if state == OrbState.SPEAKING:
            # Symmetrical center equalizer bars
            heights = [0.35, 0.72, 1.0, 0.72, 0.35]
            bar_w = max(3.0, radius * 0.09)
            gap = bar_w * 0.75
            total_w = len(heights) * bar_w + (len(heights) - 1) * gap
            start_x = cx - total_w / 2.0
            painter.setBrush(fg)
            painter.setPen(Qt.PenStyle.NoPen)
            for idx, base_h in enumerate(heights):
                mod = 0.45 + 0.55 * abs(math.sin(phase * 1.8 + idx * 0.9))
                h = max(4.0, radius * 0.72 * base_h * mod)
                x = start_x + idx * (bar_w + gap)
                y = cy - h / 2.0
                painter.drawRoundedRect(QRectF(x, y, bar_w, h), bar_w / 2, bar_w / 2)

        elif state == OrbState.LISTENING:
            # Crisp microphone-pulse core dot + inner bars
            dot_r = radius * (0.16 + 0.14 * max(0.1, audio))
            painter.setBrush(fg)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawEllipse(QPointF(cx, cy), dot_r, dot_r)

        elif state == OrbState.SUCCESS:
            painter.setPen(
                QPen(
                    fg,
                    3.0,
                    Qt.PenStyle.SolidLine,
                    Qt.PenCapStyle.RoundCap,
                    Qt.PenJoinStyle.RoundJoin,
                )
            )
            s = radius * 0.34
            painter.drawLine(
                QPointF(cx - s * 0.7, cy + s * 0.05),
                QPointF(cx - s * 0.15, cy + s * 0.6),
            )
            painter.drawLine(
                QPointF(cx - s * 0.15, cy + s * 0.6),
                QPointF(cx + s * 0.75, cy - s * 0.45),
            )

        elif state == OrbState.ERROR:
            painter.setPen(
                QPen(fg, 3.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            )
            s = radius * 0.28
            painter.drawLine(QPointF(cx - s, cy - s), QPointF(cx + s, cy + s))
            painter.drawLine(QPointF(cx + s, cy - s), QPointF(cx - s, cy + s))

    def _draw_inner_highlight(
        self, painter: "QPainter", cx: int, cy: int, radius: float
    ):
        highlight_r = radius * 0.48
        hx = cx - radius * 0.24
        hy = cy - radius * 0.28
        highlight = QRadialGradient(QPointF(hx, hy), highlight_r)
        highlight.setColorAt(0.0, QColor(255, 255, 255, 95))
        highlight.setColorAt(1.0, QColor(255, 255, 255, 0))
        painter.setBrush(highlight)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.drawEllipse(QPointF(hx, hy), highlight_r, highlight_r)

    def _draw_state_badge(
        self, painter: "QPainter", cx: int, badge_y: int, state
    ):
        label = STATE_LABELS.get(state, "")
        if not label:
            return

        font = QFont("JetBrainsMono Nerd Font", 9, QFont.Weight.DemiBold)
        font.setStyleHint(QFont.StyleHint.SansSerif)
        painter.setFont(font)
        metrics = painter.fontMetrics()
        text_w = metrics.horizontalAdvance(label)
        dot_size = 7
        pad_x = 10
        gap = 6
        pill_w = pad_x * 2 + dot_size + gap + text_w
        pill_h = 22
        pill_x = cx - pill_w / 2.0
        pill_rect = QRectF(pill_x, float(badge_y), pill_w, pill_h)

        painter.setBrush(QColor(16, 19, 24, 225))
        border_c = QColor(self._base_color)
        border_c.setAlpha(155)
        painter.setPen(QPen(border_c, 1.2))
        painter.drawRoundedRect(pill_rect, pill_h / 2.0, pill_h / 2.0)

        dot_c = QColor(self._base_color)
        dot_c.setAlpha(245)
        painter.setBrush(dot_c)
        painter.setPen(Qt.PenStyle.NoPen)
        dot_cx = pill_x + pad_x + dot_size / 2.0
        dot_cy = badge_y + pill_h / 2.0
        painter.drawEllipse(QPointF(dot_cx, dot_cy), dot_size / 2.0, dot_size / 2.0)

        painter.setPen(QColor(232, 236, 242, 245))
        text_rect = QRectF(
            pill_x + pad_x + dot_size + gap,
            float(badge_y),
            text_w + 4,
            pill_h,
        )
        painter.drawText(
            text_rect,
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft,
            label,
        )

    def draw_snap_hint(self, painter: "QPainter"):
        if not PYQT_AVAILABLE:
            return
        screen = QApplication.primaryScreen().geometry()
        margin = 30
        current_pos = self._last_pos if hasattr(self, "_last_pos") else None
        if current_pos is None:
            return

        hw, hh = self._size // 2, self._size // 2

        for _name, cx, cy in [
            ("TL", 0, 0),
            ("TR", screen.width(), 0),
            ("BL", 0, screen.height()),
            ("BR", screen.width(), screen.height()),
        ]:
            dx = abs(current_pos.x() + hw - cx)
            dy = abs(current_pos.y() + hh - cy)
            if dx < margin and dy < margin:
                hint_color = QColor(255, 255, 255, 110)
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.setPen(QPen(hint_color, 2))
                r = 8
                painter.drawEllipse(cx - r, cy - r, r * 2, r * 2)

    def set_last_pos(self, pos):
        self._last_pos = pos
