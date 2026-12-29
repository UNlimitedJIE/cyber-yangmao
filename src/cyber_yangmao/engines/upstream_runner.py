"""Zero-wheel-reinvention orchestrator for mature upstream silent check-in repos.

Instead of rewriting fragile HTTP APIs for WPS/SMZDM/SF/Meituan/Tea/JD/Carriers,
this module reads `upstream/manifest.yaml`, syncs user-approved GitHub repos into
the gitignored `upstream/repos/` directory, and runs them in isolated subprocesses
with `.env` credentials injected and output secrets redacted.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from cyber_yangmao.config import AppConfig, SilentTaskConfig
from cyber_yangmao.guards import redact_secrets
from cyber_yangmao.notify import TaskOutcome


@dataclass
class UpstreamSpec:
    upstream_id: str
    name: str
    kind: str  # "git_python" | "git_node" | "pypi_module" | "local_script"
    repo_url: str = ""
    branch: str = ""
    script: str = ""
    module: str = ""
    required_env: list[str] = field(default_factory=list)
    install_requirements: bool = False
    notes: str = ""


def load_upstream_manifest(root_dir: Path) -> dict[str, UpstreamSpec]:
    """Load curated upstream catalog from `upstream/manifest.yaml` (plus optional local override)."""
    specs: dict[str, UpstreamSpec] = {}
    for candidate in (
        root_dir / "upstream" / "manifest.yaml",
        root_dir / "upstream" / "manifest.local.yaml",
    ):
        if not candidate.exists():
            continue
        raw = yaml.safe_load(candidate.read_text(encoding="utf-8")) or {}
        for uid, item in (raw.get("upstreams") or {}).items():
            specs[uid] = UpstreamSpec(
                upstream_id=uid,
                name=str(item.get("name", uid)),
                kind=str(item.get("kind", "git_python")),
                repo_url=str(item.get("repo_url", "")),
                branch=str(item.get("branch", "")),
                script=str(item.get("script", "")),
                module=str(item.get("module", "")),
                required_env=list(item.get("required_env") or []),
                install_requirements=bool(item.get("install_requirements", False)),
                notes=str(item.get("notes", "")),
            )
    return specs


def sync_upstream_repo(config: AppConfig, spec: UpstreamSpec) -> tuple[bool, str]:
    """Clone or fast-forward pull a git-based upstream repo into gitignored `upstream/repos/`."""
    if spec.kind not in ("git_python", "git_node"):
        return True, f"无需 git 同步（类型: {spec.kind}）"
    if not spec.repo_url:
        return False, "尚未在 upstream/manifest.yaml 中配置 repo_url"

    repos_dir = config.root_dir / "upstream" / "repos"
    repos_dir.mkdir(parents=True, exist_ok=True)
    target_dir = repos_dir / spec.upstream_id

    try:
        if target_dir.exists() and (target_dir / ".git").exists():
            proc = subprocess.run(
                ["git", "pull", "--ff-only"],
                cwd=target_dir,
                capture_output=True,
                text=True,
                timeout=90,
                check=False,
            )
            action = "updated"
        else:
            cmd = ["git", "clone", "--depth", "1"]
            if spec.branch:
                cmd.extend(["-b", spec.branch])
            cmd.extend([spec.repo_url, str(target_dir)])
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
            action = "cloned"

        if proc.returncode != 0:
            err = redact_secrets((proc.stderr or proc.stdout).strip())
            return False, f"git {action} 失败: {err[:180]}"

        if spec.install_requirements and spec.kind == "git_python":
            req_file = target_dir / "requirements.txt"
            if req_file.exists():
                subprocess.run(
                    [sys.executable, "-m", "pip", "install", "-q", "-r", str(req_file)],
                    cwd=target_dir,
                    capture_output=True,
                    text=True,
                    timeout=180,
                    check=False,
                )
        return True, f"{action} -> {target_dir.relative_to(config.root_dir)}"
    except Exception as exc:
        return False, redact_secrets(str(exc))


def _missing_env_vars(spec: UpstreamSpec) -> list[str]:
    return [key for key in spec.required_env if not os.getenv(key, "").strip()]


def _summarize_output(stdout: str, stderr: str) -> str:
    lines = [ln.strip() for ln in (stdout + "\n" + stderr).splitlines() if ln.strip()]
    if not lines:
        return "执行完成（无输出）"
    tail = " | ".join(lines[-2:])
    return redact_secrets(tail)[:180]


def run_single_silent_task(
    config: AppConfig, task: SilentTaskConfig, specs: dict[str, UpstreamSpec]
) -> TaskOutcome:
    """Execute one silent check-in task using its configured upstream runner."""
    spec = specs.get(task.upstream_id)
    if spec is None:
        return TaskOutcome(
            category="silent",
            name=task.name,
            status="skipped",
            summary=f"未在 upstream/manifest.yaml 找到定义: {task.upstream_id}",
        )

    missing = _missing_env_vars(spec)
    if missing:
        return TaskOutcome(
            category="silent",
            name=task.name,
            status="skipped",
            summary=f"未配置环境变量 {', '.join(missing)}（请在 .env 中填入后启用）",
        )

    env = os.environ.copy()
    start = time.monotonic()

    try:
        if spec.kind == "pypi_module":
            if not spec.module:
                return TaskOutcome(
                    category="silent",
                    name=task.name,
                    status="skipped",
                    summary="未指定 Python 模块入口",
                )
            cmd = [sys.executable, "-m", spec.module]
            cwd = config.root_dir
        elif spec.kind == "git_python":
            if not spec.repo_url or not spec.script:
                return TaskOutcome(
                    category="silent",
                    name=task.name,
                    status="skipped",
                    summary="模板任务尚未绑定上游仓库 URL / 脚本路径（见 upstream/manifest.yaml）",
                )
            repo_dir = config.root_dir / "upstream" / "repos" / spec.upstream_id
            if not repo_dir.exists():
                ok, msg = sync_upstream_repo(config, spec)
                if not ok:
                    return TaskOutcome(
                        category="silent",
                        name=task.name,
                        status="failed",
                        summary=msg,
                        duration_sec=time.monotonic() - start,
                    )
            script_path = repo_dir / spec.script
            if not script_path.exists():
                return TaskOutcome(
                    category="silent",
                    name=task.name,
                    status="failed",
                    summary=f"上游脚本不存在: {spec.script}",
                    duration_sec=time.monotonic() - start,
                )
            cmd = [sys.executable, str(script_path)]
            cwd = repo_dir
        elif spec.kind == "git_node":
            if not spec.repo_url or not spec.script:
                return TaskOutcome(
                    category="silent",
                    name=task.name,
                    status="skipped",
                    summary="模板任务尚未绑定上游 Node 脚本（见 upstream/manifest.yaml）",
                )
            node_bin = shutil.which("node")
            if not node_bin:
                return TaskOutcome(
                    category="silent",
                    name=task.name,
                    status="failed",
                    summary="运行此上游脚本需要 Node.js",
                )
            repo_dir = config.root_dir / "upstream" / "repos" / spec.upstream_id
            if not repo_dir.exists():
                ok, msg = sync_upstream_repo(config, spec)
                if not ok:
                    return TaskOutcome(
                        category="silent",
                        name=task.name,
                        status="failed",
                        summary=msg,
                        duration_sec=time.monotonic() - start,
                    )
            script_path = repo_dir / spec.script
            if not script_path.exists():
                return TaskOutcome(
                    category="silent",
                    name=task.name,
                    status="failed",
                    summary=f"上游脚本不存在: {spec.script}",
                    duration_sec=time.monotonic() - start,
                )
            cmd = [node_bin, str(script_path)]
            cwd = repo_dir
        elif spec.kind == "local_script":
            script_path = config.root_dir / spec.script
            if not script_path.exists():
                return TaskOutcome(
                    category="silent",
                    name=task.name,
                    status="skipped",
                    summary=f"本地脚本不存在: {spec.script}",
                )
            runner = shutil.which("node") if script_path.suffix == ".js" else sys.executable
            if not runner:
                return TaskOutcome(
                    category="silent",
                    name=task.name,
                    status="failed",
                    summary="未找到对应脚本解释器",
                )
            cmd = [runner, str(script_path)]
            cwd = script_path.parent
        else:
            return TaskOutcome(
                category="silent",
                name=task.name,
                status="failed",
                summary=f"未知上游运行类型: {spec.kind}",
            )

        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            timeout=config.silent.timeout_sec,
            check=False,
        )
        elapsed = time.monotonic() - start
        summary = _summarize_output(proc.stdout, proc.stderr)
        status = "ok" if proc.returncode == 0 else "failed"
        return TaskOutcome(
            category="silent",
            name=task.name,
            status=status,
            summary=summary,
            duration_sec=elapsed,
        )
    except subprocess.TimeoutExpired:
        return TaskOutcome(
            category="silent",
            name=task.name,
            status="failed",
            summary=f"执行超时（>{config.silent.timeout_sec}s）",
            duration_sec=time.monotonic() - start,
        )
    except Exception as exc:
        return TaskOutcome(
            category="silent",
            name=task.name,
            status="failed",
            summary=redact_secrets(str(exc)),
            duration_sec=time.monotonic() - start,
        )


def run_silent_tasks(
    config: AppConfig, selected_tasks: list[str] | None = None
) -> list[TaskOutcome]:
    """Run all enabled (or explicitly selected) silent backend check-in tasks."""
    specs = load_upstream_manifest(config.root_dir)
    outcomes: list[TaskOutcome] = []
    for name, task in config.silent.tasks.items():
        if selected_tasks is not None:
            if name not in selected_tasks:
                continue
        elif not task.enabled:
            continue
        outcomes.append(run_single_silent_task(config, task, specs))
    return outcomes
