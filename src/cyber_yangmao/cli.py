"""Command-line interface (`cym` / `cyber-yangmao`)."""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
from pathlib import Path
from typing import Annotated

import typer
from maa.resource import Resource
from rich.console import Console
from rich.markdown import Markdown
from rich.panel import Panel
from rich.table import Table

from cyber_yangmao import __version__
from cyber_yangmao.config import AppConfig, load_config
from cyber_yangmao.engines.maa_engine import (
    check_gkd_installed,
    fetch_official_ocr_models,
    find_target_device,
    has_ocr_models,
    inspect_screen,
    run_android_flows,
)
from cyber_yangmao.engines.midscene_slot import is_midscene_available
from cyber_yangmao.engines.upstream_runner import (
    load_upstream_manifest,
    run_silent_tasks,
    sync_upstream_repo,
)
from cyber_yangmao.notify import DailyReport, TaskOutcome, dispatch_notifications
from cyber_yangmao.privacy import scan_privacy
from cyber_yangmao.reminders import get_financial_reminders

app = typer.Typer(
    name="cym",
    help="🐑 cyber-yangmao (赛博薅羊毛) — 离线 MaaFramework + 开源静默签到编排器",
    no_args_is_help=True,
)
run_app = typer.Typer(help="运行自动化任务（android / silent / all）", no_args_is_help=True)
app.add_typer(run_app, name="run")

console = Console()


def _load(config_file: Path | None = None) -> AppConfig:
    return load_config(config_path=config_file)


def _finalize_report(
    config: AppConfig,
    outcomes: list[TaskOutcome],
    send_notify: bool,
    include_reminders: bool = True,
) -> None:
    reminders = get_financial_reminders(config) if include_reminders else []
    report = DailyReport(outcomes=outcomes, reminders=reminders)
    md = report.render_markdown()
    console.print(Panel(Markdown(md), title="每日战报", border_style="green"))

    if not send_notify:
        return

    has_failure = any(o.status in ("failed", "guard_stopped") for o in outcomes)
    should_send = (has_failure and config.notify.send_on_failure) or (
        not has_failure and config.notify.send_on_success
    )
    if should_send:
        ok, detail = dispatch_notifications(config, "cyber-yangmao 每日战报", md)
        if ok:
            console.print(f"[green]✓ 通知已推送[/green] ({detail})")
        else:
            console.print(f"[dim]通知未发送: {detail}[/dim]")


@app.command()
def version() -> None:
    """显示版本与平台架构信息。"""
    console.print(
        f"[bold cyan]cyber-yangmao[/bold cyan] v{__version__} "
        f"({platform.system()} {platform.machine()}, Python {platform.python_version()})"
    )


@app.command()
def init(
    config_file: Annotated[Path | None, typer.Option("--config", "-c", help="自定义配置路径")] = None,
) -> None:
    """初始化本地配置文件（config.local.yaml 与 .env，均已加入 .gitignore）。"""
    cfg = _load(config_file)
    pairs = [
        (cfg.root_dir / "config.example.yaml", cfg.root_dir / "config.local.yaml"),
        (cfg.root_dir / ".env.example", cfg.root_dir / ".env"),
    ]
    for src, dst in pairs:
        if dst.exists():
            console.print(f"[yellow]⏭ 已存在，跳过:[/yellow] {dst.name}")
        elif src.exists():
            shutil.copyfile(src, dst)
            console.print(f"[green]✓ 已创建:[/green] {dst.name}")
        else:
            console.print(f"[red]✗ 缺少模板文件:[/red] {src}")
    console.print(
        "\n下一步建议:\n"
        "  1. 运行 [bold]cym setup-ocr[/bold] 下载官方离线 PP-OCRv5 中文模型\n"
        "  2. 在 [bold].env[/bold] 中填入你需要的通知 URL 或静默签到凭证\n"
        "  3. 运行 [bold]cym doctor[/bold] 检查 ADB、OCR 与隐私安全状态"
    )


@app.command("setup-ocr")
def setup_ocr(
    force: Annotated[bool, typer.Option("--force", help="强制重新下载模型")] = False,
) -> None:
    """从 MaaCommonAssets 一键下载官方 PP-OCRv5 简体中文离线模型（完全本地运行）。"""
    cfg = _load()
    if has_ocr_models(cfg.ocr_model_dir) and not force:
        console.print(f"[green]✓ 离线 OCR 模型已就绪:[/green] {cfg.ocr_model_dir}")
        return
    with console.status("[bold cyan]正在下载官方 MaaCommonAssets PP-OCRv5 中文模型...[/bold cyan]"):
        dest = fetch_official_ocr_models(cfg.ocr_model_dir)
    console.print(f"[green]✓ 离线 OCR 模型已安装至:[/green] {dest}")


@app.command("list")
def list_tasks(
    config_file: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """列出所有已配置的安卓离线流程、后台静默任务与金融人工提醒。"""
    cfg = _load(config_file)
    specs = load_upstream_manifest(cfg.root_dir)

    t1 = Table(title="📱 安卓离线流程（MaaFramework）")
    t1.add_column("名称", style="cyan")
    t1.add_column("状态")
    t1.add_column("入口节点")
    t1.add_column("说明")
    for name, flow in cfg.android.flows.items():
        status = "[green]启用[/green]" if flow.enabled else "[dim]停用[/dim]"
        t1.add_row(name, status, flow.entry, flow.description)
    console.print(t1)

    t2 = Table(title="☁️ 后台静默任务（复用开源上游仓库）")
    t2.add_column("名称", style="cyan")
    t2.add_column("状态")
    t2.add_column("上游 ID")
    t2.add_column("所需环境变量")
    t2.add_column("说明")
    for name, task in cfg.silent.tasks.items():
        status = "[green]启用[/green]" if task.enabled else "[dim]停用[/dim]"
        spec = specs.get(task.upstream_id)
        envs = ", ".join(spec.required_env) if spec else "-"
        t2.add_row(name, status, task.upstream_id, envs, task.description)
    console.print(t2)

    rems = get_financial_reminders(cfg)
    if rems:
        t3 = Table(title="🏦 金融安全人工提醒（不建议自动化）")
        t3.add_column("App", style="yellow")
        t3.add_column("每日提醒")
        for rname, hint in rems:
            t3.add_row(rname, hint)
        console.print(t3)


@app.command()
def doctor(
    privacy_only: Annotated[bool, typer.Option("--privacy", help="仅执行 GitHub 发版前隐私泄露体检")] = False,
    config_file: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """一键环境体检：检查 ADB、离线 OCR 模型、MaaFramework 流程语法、GKD 与隐私泄露风险。"""
    cfg = _load(config_file)

    findings = scan_privacy(cfg.root_dir)
    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity == "warning"]

    if privacy_only:
        if not findings:
            console.print("[green]✓ 隐私体检通过：未发现敏感文件或明文凭证被 Git 跟踪。[/green]")
            raise typer.Exit(0)
        for f in findings:
            color = "red" if f.severity == "error" else "yellow"
            console.print(f"[{color}][{f.severity.upper()}][/{color}] {f.path}: {f.message}")
        raise typer.Exit(1 if errors else 0)

    table = Table(title="🩺 cyber-yangmao 系统体检")
    table.add_column("检查项", style="cyan")
    table.add_column("状态")
    table.add_column("详情")

    table.add_row(
        "配置文件",
        "[green]OK[/green]",
        str(cfg.config_path.relative_to(cfg.root_dir)),
    )

    adb_bin = cfg.adb_path or shutil.which("adb")
    if adb_bin:
        table.add_row("ADB 工具", "[green]OK[/green]", adb_bin)
        try:
            dev = find_target_device(cfg)
            table.add_row("安卓设备", "[green]已连接[/green]", f"{dev.name} ({dev.address})")
            if cfg.android.recommend_gkd:
                gkd_ok = check_gkd_installed(str(dev.adb_path), dev.address)
                table.add_row(
                    "GKD 弹窗搭档",
                    "[green]已安装[/green]" if gkd_ok else "[dim]未安装[/dim]",
                    "已检测到 li.songe.gkd"
                    if gkd_ok
                    else "推荐安装 gkd-kit/gkd 自动清理开屏广告与浮窗",
                )
        except Exception as exc:
            table.add_row("安卓设备", "[yellow]未连接[/yellow]", str(exc)[:90])
    else:
        table.add_row(
            "ADB 工具",
            "[yellow]未安装[/yellow]",
            "请运行 `brew install android-platform-tools`",
        )

    if has_ocr_models(cfg.ocr_model_dir):
        table.add_row("离线 OCR 模型", "[green]已就绪[/green]", str(cfg.ocr_model_dir.relative_to(cfg.root_dir)))
    else:
        table.add_row("离线 OCR 模型", "[yellow]未下载[/yellow]", "请运行 `cym setup-ocr` 下载官方 PP-OCRv5")

    # Validate MaaFramework pipeline directory as a whole (supports cross-file Guard references)
    pipeline_files = sorted(cfg.pipeline_dir.glob("*.json")) if cfg.pipeline_dir.exists() else []
    res = Resource()
    pipeline_ok = bool(pipeline_files) and res.post_pipeline(cfg.pipeline_dir).wait().succeeded
    if pipeline_ok:
        table.add_row("MaaFramework 流程", "[green]OK[/green]", f"全部 {len(pipeline_files)} 份 JSON 校验通过")
    else:
        table.add_row(
            "MaaFramework 流程",
            "[red]异常[/red]",
            "流程校验失败或未找到 JSON 文件（请检查 assets/resource/base/pipeline/）",
        )

    table.add_row(
        "可选 Midscene 插槽",
        "[green]可用[/green]" if is_midscene_available() else "[dim]未启用[/dim]",
        "默认关闭（使用纯离线 MaaFramework）",
    )

    configured_envs = [
        k for k in ("WPS_COOKIE", "ANDROID_COOKIE", "SF_COOKIE", "MEITUAN_COOKIE", "ELEME_COOKIE", "CHAGEE_TOKEN", "JD_COOKIE")
        if os.getenv(k, "").strip()
    ]
    table.add_row(
        "静默签到凭证",
        "[green]已配置[/green]" if configured_envs else "[dim]未配置[/dim]",
        ", ".join(configured_envs) if configured_envs else "在 .env 中按需填入即可",
    )

    if errors:
        table.add_row("隐私安全扫描", "[red]发现风险[/red]", f"{len(errors)} 个高危项（运行 `cym doctor --privacy` 查看）")
    elif warnings:
        table.add_row("隐私安全扫描", "[yellow]有提醒[/yellow]", f"{len(warnings)} 条建议")
    else:
        table.add_row("隐私安全扫描", "[green]安全[/green]", "无敏感凭证或截图被 Git 跟踪")

    console.print(table)
    if errors or not pipeline_ok:
        raise typer.Exit(1)


@app.command()
def inspect(
    config_file: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """实时内存截屏 + 本地离线 OCR 透视（不落盘存图），方便快速适配新页面或改版按钮。"""
    cfg = _load(config_file)
    with console.status("[bold cyan]正在通过 ADB 内存截屏并运行本地 PP-OCRv5...[/bold cyan]"):
        result = inspect_screen(cfg)

    console.print(
        f"[bold]设备:[/bold] {result.device_name} ({result.device_address})  "
        f"[bold]分辨率:[/bold] {result.resolution[0]}x{result.resolution[1]}"
    )
    verdict_style = "green" if result.verdict.is_safe else "bold red"
    console.print(
        f"[bold]安全护栏判定:[/bold] [{verdict_style}]{result.verdict.status}[/{verdict_style}] "
        f"{result.verdict.reason}"
    )

    t = Table(title=f"🔍 离线 OCR 识别结果（共 {len(result.boxes)} 处文字）")
    t.add_column("#", justify="right", style="dim")
    t.add_column("文字内容", style="cyan")
    t.add_column("置信度", justify="right")
    t.add_column("区域 (x, y, w, h)")
    for idx, b in enumerate(result.boxes, 1):
        t.add_row(str(idx), b.text, f"{b.score:.2f}", str(b.box))
    console.print(t)


@app.command("sync-upstream")
def sync_upstream(
    upstream_ids: Annotated[list[str] | None, typer.Argument(help="指定要同步的上游 ID，留空则同步已配置的仓库")] = None,
    config_file: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """拉取/更新 upstream/manifest.yaml 中配置的开源静默签到仓库至 upstream/repos/。"""
    cfg = _load(config_file)
    specs = load_upstream_manifest(cfg.root_dir)
    targets = (
        [specs[u] for u in upstream_ids if u in specs]
        if upstream_ids
        else [s for s in specs.values() if s.repo_url]
    )
    if not targets:
        console.print("[yellow]没有已配置 repo_url 的上游仓库需要同步。[/yellow]")
        return

    for spec in targets:
        ok, msg = sync_upstream_repo(cfg, spec)
        mark = "[green]✓[/green]" if ok else "[red]✗[/red]"
        console.print(f"{mark} {spec.upstream_id} ({spec.name}): {msg}")


def _build_scrcpy_cmd(scrcpy_bin: str, serial: str = "") -> list[str]:
    cmd = [
        scrcpy_bin,
        "--window-title=cyber-yangmao 实时画面（可随时手动接管）",
        "--max-fps=30",
        "--stay-awake",
        "--window-width=380",
    ]
    if serial:
        cmd.extend(["-s", serial])
    return cmd


def _start_scrcpy_mirror(serial: str = "") -> subprocess.Popen | None:
    scrcpy_bin = shutil.which("scrcpy")
    if not scrcpy_bin:
        console.print("[yellow]提示: 未安装 scrcpy，无法自动弹出投屏窗口（可运行 `brew install scrcpy`）。[/yellow]")
        return None
    return subprocess.Popen(
        _build_scrcpy_cmd(scrcpy_bin, serial),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


@app.command()
def mirror(
    config_file: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """使用 scrcpy 在电脑桌面弹出安卓实时投屏窗口（可亲眼观看每步操作并随时手动接管）。"""
    cfg = _load(config_file)
    scrcpy_bin = shutil.which("scrcpy")
    if not scrcpy_bin:
        console.print("[red]✗ 未安装 scrcpy，请先运行 `brew install scrcpy`[/red]")
        raise typer.Exit(1)
    console.print("[green]✓ 正在打开安卓实时投屏窗口...[/green]（关闭窗口即可退出）")
    subprocess.run(_build_scrcpy_cmd(scrcpy_bin, cfg.adb_address), check=False)


@run_app.command("android")
def run_android(
    flows: Annotated[list[str] | None, typer.Argument(help="指定流程名（如 taobao_coin alipay_market），留空跑全部已启用流程")] = None,
    mirror_screen: Annotated[bool, typer.Option("--mirror", "-m", help="运行时自动弹出 scrcpy 实时投屏窗口")] = False,
    max_tasks: Annotated[int | None, typer.Option("--max-tasks", "-n", min=1, max=30, help="临时覆盖每个流程单轮最大浏览任务数（默认按温和防频控配置）")] = None,
    no_notify: Annotated[bool, typer.Option("--no-notify", help="本次不发送通知推送")] = False,
    config_file: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """运行离线 MaaFramework 安卓真机日常流程。"""
    cfg = _load(config_file)
    mirror_proc = _start_scrcpy_mirror(cfg.adb_address) if mirror_screen else None
    try:
        outcomes = run_android_flows(
            cfg,
            selected_flows=flows,
            on_step=lambda msg: console.print(f"[dim]{msg}[/dim]"),
            max_tasks=max_tasks,
        )
        _finalize_report(cfg, outcomes, send_notify=not no_notify, include_reminders=False)
    finally:
        if mirror_proc is not None and mirror_proc.poll() is None:
            mirror_proc.terminate()


@run_app.command("silent")
def run_silent(
    tasks: Annotated[list[str] | None, typer.Argument(help="指定任务名（如 wps smzdm），留空跑全部已启用任务")] = None,
    no_notify: Annotated[bool, typer.Option("--no-notify", help="本次不发送通知推送")] = False,
    config_file: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """运行后台静默签到任务（不亮手机屏，适合本机或 GitHub Actions）。"""
    cfg = _load(config_file)
    outcomes = run_silent_tasks(cfg, selected_tasks=tasks)
    _finalize_report(cfg, outcomes, send_notify=not no_notify, include_reminders=True)


@run_app.command("all")
def run_all(
    mirror_screen: Annotated[bool, typer.Option("--mirror", "-m", help="跑手机流程时自动弹出 scrcpy 实时投屏窗口")] = False,
    max_tasks: Annotated[int | None, typer.Option("--max-tasks", "-n", min=1, max=30, help="临时覆盖每个手机流程单轮最大浏览任务数")] = None,
    no_notify: Annotated[bool, typer.Option("--no-notify", help="本次不发送通知推送")] = False,
    config_file: Annotated[Path | None, typer.Option("--config", "-c")] = None,
) -> None:
    """一键串行执行后台静默签到 + 安卓真机离线流程 + 金融人工提醒战报。"""
    cfg = _load(config_file)
    outcomes = run_silent_tasks(cfg)
    mirror_proc = _start_scrcpy_mirror(cfg.adb_address) if mirror_screen else None
    try:
        outcomes.extend(
            run_android_flows(
                cfg,
                on_step=lambda msg: console.print(f"[dim]{msg}[/dim]"),
                max_tasks=max_tasks,
            )
        )
        _finalize_report(cfg, outcomes, send_notify=not no_notify, include_reminders=True)
    finally:
        if mirror_proc is not None and mirror_proc.poll() is None:
            mirror_proc.terminate()


if __name__ == "__main__":
    app()
