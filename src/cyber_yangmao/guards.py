"""Safety guards for primary Android phone automation.

Principles:
1. Fail-closed on financial / checkout / authorization screens.
2. Human-in-the-loop on CAPTCHA / slider verification (NEVER attempt to bypass).
3. Humanized random timing and bounded swipe trajectories.
"""

from __future__ import annotations

import random
import re
import time
from dataclasses import dataclass
from typing import Iterable

from cyber_yangmao.config import GuardConfig


@dataclass(frozen=True)
class GuardVerdict:
    status: str  # "safe" | "fail_closed" | "captcha"
    matched_keyword: str | None = None
    reason: str = ""

    @property
    def is_safe(self) -> bool:
        return self.status == "safe"


def evaluate_screen_texts(texts: Iterable[str], guards: GuardConfig) -> GuardVerdict:
    """Inspect OCR text fragments from a screen and decide if automation may continue."""
    joined = " ".join(t.strip() for t in texts if t and t.strip())
    if not joined:
        return GuardVerdict(status="safe")

    for kw in guards.fail_closed_keywords:
        if kw and kw in joined:
            return GuardVerdict(
                status="fail_closed",
                matched_keyword=kw,
                reason=f"检测到高危词「{kw}」，已触发防误触熔断并中止当前子任务。",
            )

    for kw in guards.captcha_keywords:
        if kw and kw in joined:
            return GuardVerdict(
                status="captcha",
                matched_keyword=kw,
                reason=f"检测到人机验证「{kw}」，暂停等待人工手动完成。",
            )

    return GuardVerdict(status="safe")


def humanized_sleep(min_sec: float, max_sec: float) -> float:
    """Sleep a randomized duration to avoid robotic cadence."""
    low = max(0.05, min(min_sec, max_sec))
    high = max(low, max_sec)
    duration = random.uniform(low, high)
    time.sleep(duration)
    return duration


def humanized_swipe_coords(
    width: int,
    height: int,
    direction: str = "up",
) -> tuple[int, int, int, int, int]:
    """Generate continuously randomized thumb swipe coordinates & speed (ms).

    Uses triangular continuous distributions across landing zone, amplitude, and duration
    so no two swipes share a predictable rhythm or fixed bucket.
    Returns (x1, y1, x2, y2, duration_ms).
    """
    x_center = int(width * random.uniform(0.22, 0.78))
    x_drift = int(width * random.uniform(-0.12, 0.12))
    x1 = max(20, min(width - 20, x_center))
    x2 = max(20, min(width - 20, x_center + x_drift))

    if direction == "down":
        amplitude = random.triangular(0.08, 0.42, 0.20)
        y1_frac = random.uniform(0.18, 0.48)
        y2_frac = min(0.86, y1_frac + amplitude)
        duration_ms = int(random.triangular(160, 500, 290))
    else:
        amplitude = random.triangular(0.08, 0.62, 0.26)
        y1_frac = random.uniform(0.46, 0.85)
        y2_frac = max(0.14, y1_frac - amplitude)
        # Shorter nudges tend to be slower; bigger flicks can be crisp or lazy
        duration_ms = int(random.triangular(120, 520, 240))

    y1 = max(20, min(height - 20, int(height * y1_frac)))
    y2 = max(20, min(height - 20, int(height * y2_frac)))
    return x1, y1, x2, y2, duration_ms


def humanized_browse_pause(remaining_sec: float) -> float:
    """Return a log-normal human dwell pause (seconds) between browse swipes.

    HCI studies show real reading/scrolling inter-event intervals follow a skewed
    log-normal distribution: irregular mix of quick bursts and longer product dwells.
    """
    if remaining_sec <= 0.15:
        return 0.0
    raw = random.lognormvariate(0.22, 0.78)
    clamped = max(0.18, min(4.8, raw))
    return min(clamped, remaining_sec)


def humanized_swipe_path(
    width: int,
    height: int,
    direction: str = "up",
    steps: int | None = None,
) -> list[tuple[int, int, float]]:
    """Generate a thumb-like quadratic Bezier touch path with ease-in-out timing.

    Returns a list of (x, y, step_delay_sec) waypoints suitable for touch_down/move/up.
    """
    x1, y1, x2, y2, total_ms = humanized_swipe_coords(width, height, direction=direction)
    n_steps = steps if steps is not None else random.randint(9, 14)
    n_steps = max(4, n_steps)

    # Subtle thumb arc offset perpendicular to vertical movement
    arc_offset = int(width * random.uniform(-0.08, 0.08))
    cx = max(20, min(width - 20, (x1 + x2) // 2 + arc_offset))
    cy = max(20, min(height - 20, (y1 + y2) // 2 + int(height * random.uniform(-0.04, 0.04))))

    total_sec = total_ms / 1000.0
    points: list[tuple[int, int, float]] = []
    prev_eased = 0.0

    for idx in range(n_steps + 1):
        u = idx / n_steps
        # Smoothstep ease-in-out: 3u^2 - 2u^3 (slower finger landing/liftoff, faster mid-swipe)
        t = u * u * (3.0 - 2.0 * u)
        inv = 1.0 - t
        bx = inv * inv * x1 + 2.0 * inv * t * cx + t * t * x2
        by = inv * inv * y1 + 2.0 * inv * t * cy + t * t * y2

        # Tiny natural finger micro-tremor on intermediate points
        if 0 < idx < n_steps:
            bx += random.uniform(-3.0, 3.0)
            by += random.uniform(-3.0, 3.0)

        px = max(10, min(width - 10, int(round(bx))))
        py = max(10, min(height - 10, int(round(by))))
        delta_t = max(0.012, (t - prev_eased) * total_sec) if idx > 0 else 0.0
        prev_eased = t
        points.append((px, py, delta_t))

    return points


_SECRET_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("Cookie / Token assignment", re.compile(r"(?i)(cookie|token|authorization|pt_key|pt_pin|wps_sid)\s*[:=]\s*['\"]?[A-Za-z0-9._\-%;=/+]{12,}")),
    ("API Key", re.compile(r"\b(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{20,}|AIza[0-9A-Za-z\-_]{20,})\b")),
    ("Phone number", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
]


def redact_secrets(text: str) -> str:
    """Mask likely cookies, tokens, API keys, and phone numbers in logs or notifications."""
    redacted = text
    for _, pattern in _SECRET_PATTERNS:
        redacted = pattern.sub("[REDACTED]", redacted)
    return redacted
