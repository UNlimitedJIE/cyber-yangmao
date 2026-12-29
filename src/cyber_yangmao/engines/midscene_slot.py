"""Optional future slot for Midscene.js (`@midscene/cli`) visual automation.

Disabled by default: cyber-yangmao uses 100% offline MaaFramework for privacy and zero API cost.
If you ever want to test an unknown UI via Midscene YAML without writing OCR rules,
install `@midscene/cli` (Node >= 20) and invoke `run_midscene_yaml(...)`.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

from cyber_yangmao.notify import TaskOutcome


def is_midscene_available() -> bool:
    return shutil.which("midscene") is not None


def run_midscene_yaml(yaml_path: Path, timeout_sec: int = 300) -> TaskOutcome:
    if not is_midscene_available():
        return TaskOutcome(
            category="android",
            name=yaml_path.stem,
            status="skipped",
            summary="未安装 @midscene/cli（可选插槽，默认使用离线 MaaFramework）",
        )
    if not yaml_path.exists():
        return TaskOutcome(
            category="android",
            name=yaml_path.stem,
            status="failed",
            summary=f"YAML 流程不存在: {yaml_path}",
        )
    proc = subprocess.run(
        ["midscene", str(yaml_path)],
        capture_output=True,
        text=True,
        timeout=timeout_sec,
        check=False,
    )
    if proc.returncode == 0:
        return TaskOutcome(
            category="android",
            name=yaml_path.stem,
            status="ok",
            summary="Midscene YAML 流程执行完成",
        )
    err = (proc.stderr or proc.stdout or "").strip().splitlines()[-1:] or ["执行失败"]
    return TaskOutcome(
        category="android",
        name=yaml_path.stem,
        status="failed",
        summary=err[0][:160],
    )
