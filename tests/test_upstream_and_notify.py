"""Tests for upstream silent task orchestrator and daily report rendering."""

from pathlib import Path

from cyber_yangmao.config import SilentTaskConfig, load_config
from cyber_yangmao.engines.upstream_runner import (
    UpstreamSpec,
    load_upstream_manifest,
    run_silent_tasks,
    run_single_silent_task,
)
from cyber_yangmao.notify import DailyReport, TaskOutcome


def test_all_configured_silent_tasks_exist_in_manifest() -> None:
    cfg = load_config()
    specs = load_upstream_manifest(cfg.root_dir)
    for tname, task in cfg.silent.tasks.items():
        assert task.upstream_id in specs, (
            f"Silent task '{tname}' references unknown upstream_id '{task.upstream_id}'"
        )


def test_silent_task_skips_when_env_missing(monkeypatch) -> None:
    cfg = load_config()
    monkeypatch.delenv("WPS_COOKIE", raising=False)
    specs = load_upstream_manifest(cfg.root_dir)
    outcome = run_single_silent_task(cfg, cfg.silent.tasks["wps"], specs)
    assert outcome.status == "skipped"
    assert "WPS_COOKIE" in outcome.summary


def test_silent_local_script_runs_and_redacts_output(tmp_path: Path, monkeypatch) -> None:
    script = tmp_path / "dummy_checkin.py"
    script.write_text('print("签到成功 +5 积分 token=secret_abcdef1234567890")', encoding="utf-8")

    cfg = load_config()
    cfg.root_dir = tmp_path
    monkeypatch.setenv("DUMMY_TOKEN", "hello")
    task = SilentTaskConfig(name="dummy", enabled=True, upstream_id="dummy_up")
    specs = {
        "dummy_up": UpstreamSpec(
            upstream_id="dummy_up",
            name="Dummy",
            kind="local_script",
            script="dummy_checkin.py",
            required_env=["DUMMY_TOKEN"],
        )
    }

    outcome = run_single_silent_task(cfg, task, specs)
    assert outcome.status == "ok"
    assert "签到成功" in outcome.summary
    assert "secret_abcdef1234567890" not in outcome.summary
    assert "[REDACTED]" in outcome.summary


def test_daily_report_renders_outcomes_and_reminders() -> None:
    report = DailyReport(
        outcomes=[
            TaskOutcome(category="silent", name="wps", status="ok", summary="已领 +1 天会员", duration_sec=1.2),
            TaskOutcome(category="android", name="taobao_coin", status="guard_stopped", summary="检测到高危词「立即支付」"),
        ],
        reminders=[("云闪付", "每日签到领积点")],
    )
    md = report.render_markdown()
    assert "cyber-yangmao 每日战报" in md
    assert "wps" in md
    assert "🛡️" in md
    assert "云闪付" in md


def test_unknown_silent_task_reports_clear_failure() -> None:
    cfg = load_config()
    outcomes = run_silent_tasks(cfg, selected_tasks=["unknown_service"])
    assert len(outcomes) == 1
    assert outcomes[0].status == "failed"
    assert "unknown_service" in outcomes[0].summary
