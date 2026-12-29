"""Financial safety reminders (UnionPay & Banking apps stay manual by design)."""

from __future__ import annotations

from cyber_yangmao.config import AppConfig


def get_financial_reminders(config: AppConfig) -> list[tuple[str, str]]:
    """Return manual checklist items for banking/UnionPay apps."""
    if not config.reminders.enabled:
        return []
    return [(item.name, item.hint) for item in config.reminders.items]
