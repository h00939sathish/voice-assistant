"""
Orb Animations - State visuals, animation timelines, particle bursts, and
screen-clamped panel layout helpers for Buddy's floating orb overlay.
"""

import math
from enum import Enum

if False:
    from PyQt6.QtGui import QColor


class OrbState(Enum):
    HIDDEN = "hidden"
    IDLE = "idle"
    WAKE = "wake"
    LISTENING = "listening"
    PROCESSING = "processing"
    SPEAKING = "speaking"
    SUCCESS = "success"
    ERROR = "error"


STATE_COLORS = {
    OrbState.HIDDEN: (0, 0, 0, 0),
    OrbState.IDLE: (110, 124, 148, 200),
    OrbState.WAKE: (168, 85, 247, 235),
    OrbState.LISTENING: (56, 189, 248, 235),
    OrbState.PROCESSING: (245, 158, 11, 235),
    OrbState.SPEAKING: (16, 185, 129, 235),
    OrbState.SUCCESS: (34, 197, 94, 235),
    OrbState.ERROR: (239, 68, 68, 235),
}

STATE_LABELS = {
    OrbState.HIDDEN: "",
    OrbState.IDLE: "READY",
    OrbState.WAKE: "WAKE",
    OrbState.LISTENING: "LISTENING",
    OrbState.PROCESSING: "THINKING",
    OrbState.SPEAKING: "SPEAKING",
    OrbState.SUCCESS: "DONE",
    OrbState.ERROR: "ERROR",
}

STATE_ANIM_SPEEDS = {
    OrbState.IDLE: 0.045,
    OrbState.WAKE: 0.18,
    OrbState.LISTENING: 0.14,
    OrbState.PROCESSING: 0.22,
    OrbState.SPEAKING: 0.12,
    OrbState.SUCCESS: 0.24,
    OrbState.ERROR: 0.32,
}


def compute_anchored_panel_geometry(
    orb_x: int,
    orb_y: int,
    orb_width: int,
    orb_height: int,
    panel_width: int,
    panel_height: int,
    screen_rect: tuple[int, int, int, int],
    placement: str = "vertical",
    gap: int = 12,
    margin: int = 12,
) -> tuple[int, int]:
    """Compute a screen-clamped (x, y) anchor for a panel adjacent to the orb.

    - ``placement == "vertical"``: places the panel above the orb when the orb
      is in the lower half of the screen, or below it when in the upper half.
    - ``placement == "horizontal"``: places the panel to the left of the orb
      when the orb is on the right half of the screen, or to the right when on
      the left half.
    """
    sx, sy, sw, sh = screen_rect
    orb_cx = orb_x + orb_width // 2
    orb_cy = orb_y + orb_height // 2
    screen_cx = sx + sw // 2
    screen_cy = sy + sh // 2

    if placement == "horizontal":
        if orb_cx >= screen_cx:
            x = orb_x - panel_width - gap
        else:
            x = orb_x + orb_width + gap
        y = orb_y + orb_height - panel_height
    else:
        x = orb_cx - panel_width // 2
        if orb_cy >= screen_cy:
            y = orb_y - panel_height - gap
        else:
            y = orb_y + orb_height + gap

    max_x = max(sx + margin, sx + sw - panel_width - margin)
    max_y = max(sy + margin, sy + sh - panel_height - margin)
    clamped_x = max(sx + margin, min(x, max_x))
    clamped_y = max(sy + margin, min(y, max_y))
    return clamped_x, clamped_y


class Particle:
    __slots__ = ("x", "y", "vx", "vy", "life", "max_life", "size", "color")

    def __init__(
        self,
        x: float,
        y: float,
        vx: float,
        vy: float,
        life: float,
        size: float,
        color: "QColor",
    ):
        self.x = x
        self.y = y
        self.vx = vx
        self.vy = vy
        self.life = life
        self.max_life = life
        self.size = size
        # Keep plain ints: QColor cannot be constructed at import time and a
        # copy is all the renderer needs.
        self.color = (color.red(), color.green(), color.blue())

    def update(self, dt: float) -> bool:
        self.x += self.vx * dt
        self.y += self.vy * dt
        self.life -= dt
        return self.life > 0

    def alpha(self) -> float:
        return max(0.0, self.life / self.max_life)


class ParticleSystem:
    def __init__(self):
        self._particles: list[Particle] = []

    def burst(
        self,
        cx: float,
        cy: float,
        count: int,
        color: "QColor",
        speed: float = 80.0,
        upward: bool = False,
        gravity: float = 0.0,
    ):
        for i in range(count):
            angle = (2 * math.pi * i / count) + (0.3 * (i % 3) * math.pi / count)
            spd = speed * (0.7 + 0.6 * (i % 4) / 3.0)
            vx = math.cos(angle) * spd
            vy = math.sin(angle) * spd
            if upward:
                vy -= speed * 0.4
            life = 0.8 + 0.4 * (i % 3) / 2.0
            size = 3.0 + 2.0 * (i % 2)
            p = Particle(cx, cy, vx, vy + gravity, life, size, color)
            self._particles.append(p)

    def starburst(self, cx: float, cy: float, count: int, color: "QColor"):
        for i in range(count):
            angle = 2 * math.pi * i / count
            spd = 120.0 * (0.8 + 0.4 * math.sin(i * math.pi / 3))
            vx = math.cos(angle) * spd
            vy = math.sin(angle) * spd - 60
            life = 0.6 + 0.3 * math.sin(i * math.pi / 4)
            size = 4.0 + 2.0 * (i % 2)
            p = Particle(cx, cy, vx, vy, life, size, color)
            self._particles.append(p)

    def update(self, dt: float):
        self._particles = [p for p in self._particles if p.update(dt)]

    def draw(self, painter):
        for p in self._particles:
            a = max(0, min(255, int(255 * p.alpha())))
            from PyQt6.QtGui import QColor

            red, green, blue = p.color
            c = QColor(red, green, blue)
            c.setAlpha(a)
            from PyQt6.QtCore import Qt

            painter.setBrush(c)
            painter.setPen(Qt.PenStyle.NoPen)
            r = p.size * p.alpha()
            painter.drawEllipse(int(p.x - r), int(p.y - r), int(r * 2), int(r * 2))


class OrbAnimations:
    def __init__(self):
        self._animation_phase = 0.0
        self._orbit_angle = 0.0
        self._pulse = 0.0
        self._audio_level = 0.0
        self._smooth_audio_level = 0.0
        self._hover_glow_multiplier = 1.0
        self._target_hover_glow = 1.0

    def update(self, state: OrbState, dt: float, audio_level: float, is_hovered: bool):
        speed = STATE_ANIM_SPEEDS.get(state, 0.08)
        self._animation_phase += speed
        if self._animation_phase > 2 * math.pi:
            self._animation_phase -= 2 * math.pi

        orbit_speed = 4.2 if state == OrbState.PROCESSING else (2.2 if state == OrbState.WAKE else 1.1)
        self._orbit_angle = (self._orbit_angle + orbit_speed * max(0.001, dt)) % (2 * math.pi)

        self._audio_level = max(0.0, min(1.0, audio_level))
        diff = self._audio_level - self._smooth_audio_level
        if diff > 0:
            self._smooth_audio_level += diff * 0.4
        else:
            self._smooth_audio_level += diff * 0.1

        self._target_hover_glow = 2.2 if is_hovered else 1.0
        glow_diff = self._target_hover_glow - self._hover_glow_multiplier
        self._hover_glow_multiplier += glow_diff * 0.15

        sine_pulse = (math.sin(self._animation_phase) + 1) / 2

        if state == OrbState.LISTENING:
            self._pulse = (sine_pulse * 0.3) + (self._smooth_audio_level * 1.5)
        elif state == OrbState.SPEAKING:
            self._pulse = 12 * sine_pulse
        elif state == OrbState.ERROR:
            self._pulse = 0.3 + 0.2 * sine_pulse
        else:
            self._pulse = sine_pulse

    def calculate_radius(
        self, state: OrbState, base_radius: int, max_radius: int
    ) -> float:
        if state == OrbState.LISTENING:
            pulse_amount = 5 + (25 * self._pulse)
        elif state == OrbState.SPEAKING:
            pulse_amount = 12 * self._pulse
        elif state == OrbState.ERROR:
            pulse_amount = 6 * self._pulse
        else:
            pulse_amount = 8 * self._pulse
        return min(base_radius + pulse_amount, max_radius)

    def get_glow_alpha(self, state: OrbState) -> int:
        glow_alpha = int(60 * (0.5 + 0.5 * self._pulse) * self._hover_glow_multiplier)
        if state == OrbState.LISTENING:
            glow_alpha = int(
                (80 + (60 * self._audio_level)) * self._hover_glow_multiplier
            )
        return max(0, min(255, glow_alpha))

    @property
    def pulse(self) -> float:
        return self._pulse

    @property
    def orbit_angle(self) -> float:
        return self._orbit_angle

    @property
    def animation_phase(self) -> float:
        return self._animation_phase

    @property
    def smooth_audio_level(self) -> float:
        return self._smooth_audio_level

    @property
    def hover_glow_multiplier(self) -> float:
        return self._hover_glow_multiplier
