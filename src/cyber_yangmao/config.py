"""Configuration loader combining YAML config and .env secrets safely."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


def find_project_root(start: Path | None = None) -> Path:
    """Walk upward from start (or cwd) to locate pyproject.toml / config.example.yaml."""
    cur = (start or Path.cwd()).resolve()
    for candidate in (cur, *cur.parents):
        if (candidate / "pyproject.toml").exists() or (candidate / "config.example.yaml").exists():
            return candidate
    return cur


@dataclass
class GuardConfig:
    fail_closed_keywords: list[str] = field(default_factory=list)
    captcha_keywords: list[str] = field(default_factory=list)
    delay_min_sec: float = 1.2
    delay_max_sec: float = 3.0
    captcha_wait_timeout_sec: int = 120
    max_flow_duration_sec: int = 480
    auto_cleanup_screenshots: bool = True


@dataclass
class AndroidFlowConfig:
    name: str
    enabled: bool
    entry: str
    description: str = ""
    package: str = ""


@dataclass
class AndroidConfig:
    engine: str = "maaframework"
    resource_dir: str = "assets/resource/base"
    recommend_gkd: bool = True
    flows: dict[str, AndroidFlowConfig] = field(default_factory=dict)


@dataclass
class SilentTaskConfig:
    name: str
    enabled: bool
    upstream_id: str
    description: str = ""


@dataclass
class SilentConfig:
    timeout_sec: int = 180
    tasks: dict[str, SilentTaskConfig] = field(default_factory=dict)


@dataclass
class ReminderItem:
    name: str
    hint: str


@dataclass
class ReminderConfig:
    enabled: bool = True
    items: list[ReminderItem] = field(default_factory=list)


@dataclass
class NotifyConfig:
    macos_desktop_alert: bool = True
    apprise_urls_env: str = "CYM_NOTIFY_URLS"
    send_on_success: bool = True
    send_on_failure: bool = True


@dataclass
class AppConfig:
    root_dir: Path
    config_path: Path
    guards: GuardConfig
    android: AndroidConfig
    silent: SilentConfig
    reminders: ReminderConfig
    notify: NotifyConfig
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def resource_path(self) -> Path:
        p = Path(self.android.resource_dir)
        return p if p.is_absolute() else (self.root_dir / p)

    @property
    def ocr_model_dir(self) -> Path:
        return self.resource_path / "model" / "ocr"

    @property
    def pipeline_dir(self) -> Path:
        return self.resource_path / "pipeline"

    @property
    def adb_address(self) -> str:
        return os.getenv("CYM_ADB_ADDRESS", "").strip()

    @property
    def adb_path(self) -> str:
        return os.getenv("CYM_ADB_PATH", "").strip()

    @property
    def apprise_urls(self) -> list[str]:
        raw_urls = os.getenv(self.notify.apprise_urls_env, "").strip()
        if not raw_urls:
            return []
        return [u.strip() for u in raw_urls.split(",") if u.strip()]


def load_config(config_path: Path | None = None, root_dir: Path | None = None) -> AppConfig:
    """Load .env (if present) and YAML config (preferring config.local.yaml over example)."""
    root = (root_dir or find_project_root()).resolve()
    env_file = root / ".env"
    if env_file.exists():
        load_dotenv(env_file, override=False)

    if config_path is not None:
        cfg_file = config_path.resolve()
    elif (root / "config.local.yaml").exists():
        cfg_file = root / "config.local.yaml"
    elif (root / "config.yaml").exists():
        cfg_file = root / "config.yaml"
    else:
        cfg_file = root / "config.example.yaml"

    data: dict[str, Any] = {}
    if cfg_file.exists():
        loaded = yaml.safe_load(cfg_file.read_text(encoding="utf-8"))
        if isinstance(loaded, dict):
            data = loaded

    guards_raw = data.get("guards", {})
    guards = GuardConfig(
        fail_closed_keywords=list(guards_raw.get("fail_closed_keywords", [])),
        captcha_keywords=list(guards_raw.get("captcha_keywords", [])),
        delay_min_sec=float(guards_raw.get("delay_min_sec", 1.2)),
        delay_max_sec=float(guards_raw.get("delay_max_sec", 3.0)),
        captcha_wait_timeout_sec=int(guards_raw.get("captcha_wait_timeout_sec", 120)),
        max_flow_duration_sec=int(guards_raw.get("max_flow_duration_sec", 480)),
        auto_cleanup_screenshots=bool(guards_raw.get("auto_cleanup_screenshots", True)),
    )

    android_raw = data.get("android", {})
    flows: dict[str, AndroidFlowConfig] = {}
    for fname, fcfg in (android_raw.get("flows") or {}).items():
        flows[fname] = AndroidFlowConfig(
            name=fname,
            enabled=bool(fcfg.get("enabled", False)),
            entry=str(fcfg.get("entry", "")),
            description=str(fcfg.get("description", "")),
            package=str(fcfg.get("package", "")),
        )
    android = AndroidConfig(
        engine=str(android_raw.get("engine", "maaframework")),
        resource_dir=str(android_raw.get("resource_dir", "assets/resource/base")),
        recommend_gkd=bool(android_raw.get("recommend_gkd", True)),
        flows=flows,
    )

    silent_raw = data.get("silent", {})
    tasks: dict[str, SilentTaskConfig] = {}
    for tname, tcfg in (silent_raw.get("tasks") or {}).items():
        tasks[tname] = SilentTaskConfig(
            name=tname,
            enabled=bool(tcfg.get("enabled", False)),
            upstream_id=str(tcfg.get("upstream_id", "")),
            description=str(tcfg.get("description", "")),
        )
    silent = SilentConfig(
        timeout_sec=int(silent_raw.get("timeout_sec", 180)),
        tasks=tasks,
    )

    rem_raw = data.get("reminders", {})
    rem_items = [
        ReminderItem(name=str(it.get("name", "")), hint=str(it.get("hint", "")))
        for it in (rem_raw.get("items") or [])
        if it.get("name")
    ]
    reminders = ReminderConfig(
        enabled=bool(rem_raw.get("enabled", True)),
        items=rem_items,
    )

    not_raw = data.get("notify", {})
    notify = NotifyConfig(
        macos_desktop_alert=bool(not_raw.get("macos_desktop_alert", True)),
        apprise_urls_env=str(not_raw.get("apprise_urls_env", "CYM_NOTIFY_URLS")),
        send_on_success=bool(not_raw.get("send_on_success", True)),
        send_on_failure=bool(not_raw.get("send_on_failure", True)),
    )

    return AppConfig(
        root_dir=root,
        config_path=cfg_file,
        guards=guards,
        android=android,
        silent=silent,
        reminders=reminders,
        notify=notify,
        raw=data,
    )
