"""Notification hub powered by Apprise (100+ services) + native macOS desktop alerts."""

from __future__ import annotations

import platform
import subprocess
from dataclasses import dataclass, field
from datetime import datetime

import apprise

from cyber_yangmao.config import AppConfig
from cyber_yangmao.guards import redact_secrets


@dataclass
class TaskOutcome:
    category: str  # "android" | "silent"
    name: str
    status: str  # "ok" | "skipped" | "failed" | "guard_stopped"
    summary: str = ""
    duration_sec: float = 0.0


@dataclass
class DailyReport:
    outcomes: list[TaskOutcome] = field(default_factory=list)
    reminders: list[tuple[str, str]] = field(default_factory=list)
    generated_at: str = field(default_factory=lambda: datetime.now().strftime("%Y-%m-%d %H:%M"))

    def render_markdown(self) -> str:
        lines = [f"### 🐑 cyber-yangmao 每日战报 ({self.generated_at})", ""]
        if not self.outcomes:
            lines.append("- 本次未执行任务。")
        else:
            icon_map = {
                "ok": "✅",
                "skipped": "⏭️",
                "guard_stopped": "🛡️",
                "failed": "❌",
            }
            for item in self.outcomes:
                icon = icon_map.get(item.status, "•")
                dur = f" ({item.duration_sec:.1f}s)" if item.duration_sec > 0 else ""
                detail = f" — {redact_secrets(item.summary)}" if item.summary else ""
                lines.append(f"- {icon} `[{item.category}]` **{item.name}**{dur}{detail}")

        if self.reminders:
            lines.append("")
            lines.append("#### 🏦 金融安全人工顺手清单（不建议自动化）")
            for name, hint in self.reminders:
                lines.append(f"- [ ] **{name}**：{hint}")

        return "\n".join(lines)


def send_macos_alert(title: str, message: str) -> bool:
    """Show a non-blocking macOS desktop notification via built-in osascript."""
    if platform.system() != "Darwin":
        return False
    safe_title = title.replace('"', "'")
    safe_msg = redact_secrets(message).replace('"', "'").replace("\n", " ")[:180]
    script = f'display notification "{safe_msg}" with title "{safe_title}"'
    try:
        subprocess.run(["osascript", "-e", script], check=False, timeout=5)
        return True
    except Exception:
        return False


def dispatch_notifications(config: AppConfig, title: str, body: str) -> tuple[bool, str]:
    """Send report through Apprise (if URLs configured) and optional macOS desktop alert."""
    safe_body = redact_secrets(body)
    sent_any = False
    notes: list[str] = []

    if config.notify.macos_desktop_alert and platform.system() == "Darwin":
        if send_macos_alert(title, safe_body):
            sent_any = True
            notes.append("macOS desktop")

    urls = config.apprise_urls
    if urls:
        ap = apprise.Apprise()
        for url in urls:
            ap.add(url)
        ok = ap.notify(title=title, body=safe_body)
        if ok:
            sent_any = True
            notes.append(f"Apprise ({len(urls)} channel(s))")
        else:
            notes.append("Apprise failed")

    if not notes:
        return False, "未配置通知渠道（可在 .env 中设置 CYM_NOTIFY_URLS）"
    return sent_any, ", ".join(notes)
