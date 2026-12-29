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
    """Generate slight random jittered swipe start/end points and duration (ms).

    Returns (x1, y1, x2, y2, duration_ms).
    """
    x_center = int(width * random.uniform(0.42, 0.58))
    x_drift = int(width * random.uniform(-0.05, 0.05))
    x1 = max(20, min(width - 20, x_center))
    x2 = max(20, min(width - 20, x_center + x_drift))

    if direction == "down":
        y1 = int(height * random.uniform(0.28, 0.36))
        y2 = int(height * random.uniform(0.68, 0.78))
    else:
        y1 = int(height * random.uniform(0.70, 0.80))
        y2 = int(height * random.uniform(0.24, 0.35))

    duration_ms = random.randint(380, 720)
    return x1, y1, x2, y2, duration_ms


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
