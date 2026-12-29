"""Tests for configuration loading and pre-publish privacy leak scanner."""

import subprocess
from pathlib import Path

from cyber_yangmao.config import load_config
from cyber_yangmao.privacy import scan_privacy
from cyber_yangmao.reminders import get_financial_reminders


def test_load_example_config() -> None:
    cfg = load_config()
    assert set(cfg.android.flows.keys()) >= {
        "taobao_coin",
        "taobao_redpacket",
        "alipay_market",
        "sgcc_power",
        "amap_checkin",
    }
    assert set(cfg.silent.tasks.keys()) >= {"wps", "smzdm", "sf_express", "meituan", "eleme"}
    rems = get_financial_reminders(cfg)
    assert any("云闪付" in name for name, _ in rems)


def test_repo_passes_privacy_scan() -> None:
    cfg = load_config()
    findings = scan_privacy(cfg.root_dir)
    errors = [f for f in findings if f.severity == "error"]
    assert not errors, f"Unexpected privacy errors: {errors}"


def test_privacy_scanner_catches_leaked_files(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-b", "main"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / ".gitignore").write_text(".env\nconfig.local.yaml\n*.png\ndebug/\nupstream/repos/\n", encoding="utf-8")
    (tmp_path / "oops.png").write_bytes(b"\x89PNG\r\n")
    (tmp_path / "leak.txt").write_text("pt_key=AAJk1234567890abcdef123456\n", encoding="utf-8")
    # Force-track oops.png to verify scanner flags tracked screenshots
    subprocess.run(["git", "add", "-f", "oops.png", "leak.txt", ".gitignore"], cwd=tmp_path, check=True)

    findings = scan_privacy(tmp_path)
    paths = {f.path for f in findings if f.severity == "error"}
    assert "oops.png" in paths
    assert "leak.txt" in paths
