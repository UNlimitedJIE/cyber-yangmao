"""Offline Android automation engine orchestrating MaaFramework 6.x sessions.

Zero wheel-reinvention:
- Device discovery, ADB input/screencap, offline PP-OCRv5, and state-machine pipelines
  are handled natively by `maafw` (https://github.com/MaaXYZ/MaaFramework).
- Custom recognizers live in `maa_recognizers.py`, actions in `maa_actions.py`,
  and OCR model management/caching in `maa_ocr.py`.
"""

from __future__ import annotations

import shutil
import subprocess
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Callable

from maa.context import Context, ContextEventSink
from maa.controller import AdbController
from maa.event_sink import NotificationType
from maa.pipeline import JOCR, JRecognitionType
from maa.resource import Resource
from maa.tasker import Tasker
from maa.toolkit import AdbDevice, Toolkit

from cyber_yangmao.config import AndroidFlowConfig, AppConfig
from cyber_yangmao.engines.maa_actions import (
    AbortFlowAction,
    CrossAppQuickVisitAction,
    HumanBrowseAction,
    HumanDelayAction,
    PauseForHumanAction,
)
from cyber_yangmao.engines.maa_ocr import (
    OFFICIAL_PPOCR_V5_ZH_URL,
    REQUIRED_OCR_FILES,
    FrameOcrCache,
    GuardRuntimeState,
    OcrTextBox,
    extract_ocr_boxes,
    fetch_official_ocr_models,
    has_ocr_models,
)
from cyber_yangmao.engines.maa_recognizers import (
    CachedOcrTextRecognition,
    CaptchaGuardRecognition,
    FailClosedGuardRecognition,
    SafeTaskButtonRecognition,
    SubstringOcrRecognition,
)
from cyber_yangmao.guards import GuardVerdict, evaluate_screen_texts, humanized_sleep
from cyber_yangmao.notify import TaskOutcome

__all__ = [
    "OFFICIAL_PPOCR_V5_ZH_URL",
    "REQUIRED_OCR_FILES",
    "GuardRuntimeState",
    "OcrTextBox",
    "ScreenInspectResult",
    "build_max_tasks_override",
    "check_gkd_installed",
    "fetch_official_ocr_models",
    "find_target_device",
    "has_ocr_models",
    "inspect_screen",
    "run_android_flows",
]

# Maps each flow name to its primary browse-loop node so `--max-tasks N` overrides cleanly
FLOW_BROWSE_NODES: dict[str, str] = {
    "taobao_coin": "TaobaoCoinDoBrowseTask",
    "taobao_redpacket": "TaobaoRedPacketDoBrowseTask",
    "alipay_market": "AlipayMarketDoBrowseTask",
    "sgcc_power": "SgccDoBrowseTask",
}


@dataclass
class ScreenInspectResult:
    device_name: str
    device_address: str
    resolution: tuple[int, int]
    boxes: list[OcrTextBox] = field(default_factory=list)
    verdict: GuardVerdict = field(default_factory=lambda: GuardVerdict(status="safe"))


def build_max_tasks_override(flow_name: str, max_tasks: int | None) -> dict[str, Any] | None:
    """Return a MaaFramework `pipeline_override` dict capping browse iterations, if applicable."""
    if max_tasks is None:
        return None
    node = FLOW_BROWSE_NODES.get(flow_name)
    if not node:
        return None
    return {node: {"max_hit": max(1, int(max_tasks))}}


def find_target_device(config: AppConfig) -> AdbDevice:
    """Locate an Android device via MaaFramework Toolkit.find_adb_devices()."""
    Toolkit.init_option(config.root_dir / "debug")
    adb_override = config.adb_path or shutil.which("adb")
    devices = Toolkit.find_adb_devices(specified_adb=adb_override)
    if not devices:
        raise RuntimeError(
            "未检测到已连接的安卓设备。请确认已安装 adb (`brew install android-platform-tools`) "
            "并在手机上开启 USB 调试或无线调试 (`adb connect IP:PORT`)。"
        )
    if config.adb_address:
        for dev in devices:
            if dev.address == config.adb_address:
                return dev
        available = ", ".join(d.address for d in devices)
        raise RuntimeError(
            f"未找到指定设备 {config.adb_address}，当前已发现设备: {available}"
        )
    return devices[0]


def check_gkd_installed(adb_path: str, address: str = "") -> bool:
    """Fast lightweight ADB check for recommended companion app GKD (li.songe.gkd)."""
    cmd = [adb_path]
    if address:
        cmd.extend(["-s", address])
    cmd.extend(["shell", "pm", "list", "packages", "li.songe.gkd"])
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=6, check=False)
        return proc.returncode == 0 and "li.songe.gkd" in proc.stdout
    except Exception:
        return False


class _LiveStepSink(ContextEventSink):
    """Streams real-time node execution progress to a user-provided callback."""

    def __init__(self, on_step: Callable[[str], None]) -> None:
        super().__init__()
        self._on_step = on_step

    def on_node_pipeline_node(
        self,
        context: Context,
        noti_type: NotificationType,
        detail: ContextEventSink.NodePipelineNodeDetail,
    ) -> None:
        ts = datetime.now().strftime("%H:%M:%S")
        if noti_type == NotificationType.Starting:
            self._on_step(f"[{ts}] → 执行节点: {detail.name}")
        elif noti_type == NotificationType.Succeeded:
            self._on_step(f"[{ts}] ✓ 节点完成: {detail.name}")


def _build_session(
    config: AppConfig,
    state: GuardRuntimeState,
    on_step: Callable[[str], None] | None = None,
) -> tuple[AdbDevice, AdbController, Resource, Tasker]:
    if not has_ocr_models(config.ocr_model_dir):
        raise RuntimeError(
            f"缺少离线 OCR 模型（{config.ocr_model_dir}）。请先执行 `cym setup-ocr` 一键下载官方 PP-OCRv5 中文模型。"
        )

    device = find_target_device(config)
    controller = AdbController(
        adb_path=device.adb_path,
        address=device.address,
        screencap_methods=device.screencap_methods,
        input_methods=device.input_methods,
        config=device.config,
    )
    controller.post_connection().wait()
    if not controller.connected:
        raise RuntimeError(f"无法通过 ADB 连接到设备 {device.address}。")

    resource = Resource()
    resource.use_auto_ep()

    ocr_cache = FrameOcrCache()
    resource.register_custom_recognition("CachedOcrText", CachedOcrTextRecognition(ocr_cache))
    resource.register_custom_recognition("SubstringOcr", SubstringOcrRecognition(ocr_cache))
    resource.register_custom_recognition("SafeTaskButton", SafeTaskButtonRecognition(ocr_cache))
    resource.register_custom_recognition(
        "FailClosedGuard", FailClosedGuardRecognition(config, state, ocr_cache)
    )
    resource.register_custom_recognition(
        "CaptchaGuard", CaptchaGuardRecognition(config, ocr_cache)
    )
    resource.register_custom_action("AbortFlow", AbortFlowAction(config, state))
    resource.register_custom_action(
        "PauseForHuman", PauseForHumanAction(config, state, ocr_cache)
    )
    resource.register_custom_action("HumanBrowse", HumanBrowseAction(config, state, ocr_cache))
    resource.register_custom_action(
        "CrossAppQuickVisit", CrossAppQuickVisitAction(config, state, ocr_cache)
    )
    resource.register_custom_action("HumanDelay", HumanDelayAction(config))

    bundle_job = resource.post_bundle(config.resource_path).wait()
    if not bundle_job.succeeded:
        raise RuntimeError(f"MaaFramework 资源加载失败: {config.resource_path}")

    Tasker.set_debug_mode(False)
    Tasker.set_save_draw(False)
    Tasker.set_save_on_error(False)

    tasker = Tasker()
    if not tasker.bind(resource, controller):
        raise RuntimeError("MaaFramework Tasker 绑定 Resource/Controller 失败。")
    if on_step is not None:
        tasker.add_context_sink(_LiveStepSink(on_step))

    return device, controller, resource, tasker


def inspect_screen(config: AppConfig) -> ScreenInspectResult:
    """Capture one live screenshot in memory and dump all offline OCR boxes + safety verdict."""
    state = GuardRuntimeState()
    device, controller, _resource, tasker = _build_session(config, state)
    controller.post_screencap().wait()
    image = controller.cached_image
    if image is None:
        raise RuntimeError("截屏失败（当前界面可能开启了禁止截屏保护，例如银行/支付密码页）。")

    reco_job = tasker.post_recognition(JRecognitionType.OCR, JOCR(expected=[".*"]), image).wait()
    boxes = extract_ocr_boxes(reco_job.get())
    boxes.sort(key=lambda b: (b.box[1], b.box[0]))
    verdict = evaluate_screen_texts([b.text for b in boxes], config.guards)
    return ScreenInspectResult(
        device_name=device.name,
        device_address=device.address,
        resolution=controller.resolution,
        boxes=boxes,
        verdict=verdict,
    )


def run_android_flows(
    config: AppConfig,
    selected_flows: list[str] | None = None,
    on_step: Callable[[str], None] | None = None,
    max_tasks: int | None = None,
) -> list[TaskOutcome]:
    """Execute enabled (or selected) offline MaaFramework life-app flows."""
    outcomes: list[TaskOutcome] = []
    targets: list[AndroidFlowConfig] = []

    if selected_flows is not None:
        for req_name in selected_flows:
            flow = config.android.flows.get(req_name)
            if flow is None:
                available = ", ".join(config.android.flows.keys())
                outcomes.append(
                    TaskOutcome(
                        category="android",
                        name=req_name,
                        status="failed",
                        summary=f"未找到流程「{req_name}」（可用流程: {available}）",
                    )
                )
            else:
                targets.append(flow)
    else:
        targets = [f for f in config.android.flows.values() if f.enabled]

    if not targets:
        return outcomes

    state = GuardRuntimeState()
    try:
        _device, _controller, _resource, tasker = _build_session(config, state, on_step=on_step)
    except Exception as exc:
        outcomes.append(
            TaskOutcome(
                category="android",
                name="maaframework-init",
                status="failed",
                summary=str(exc),
            )
        )
        return outcomes

    for flow in targets:
        state.stopped_by_guard = False
        state.guard_reason = ""
        state.captcha_pauses = 0

        start = time.monotonic()
        override = build_max_tasks_override(flow.name, max_tasks)
        try:
            job = tasker.post_task(flow.entry, pipeline_override=override)
            deadline = start + config.guards.max_flow_duration_sec
            while not job.done:
                if time.monotonic() > deadline:
                    tasker.post_stop().wait()
                    break
                time.sleep(0.5)

            elapsed = time.monotonic() - start
            if state.stopped_by_guard:
                outcomes.append(
                    TaskOutcome(
                        category="android",
                        name=flow.name,
                        status="guard_stopped",
                        summary=state.guard_reason,
                        duration_sec=elapsed,
                    )
                )
            elif job.succeeded:
                extra = f"（含 {state.captcha_pauses} 次人工验证）" if state.captcha_pauses else ""
                outcomes.append(
                    TaskOutcome(
                        category="android",
                        name=flow.name,
                        status="ok",
                        summary=f"{flow.description} 完成{extra}",
                        duration_sec=elapsed,
                    )
                )
            else:
                outcomes.append(
                    TaskOutcome(
                        category="android",
                        name=flow.name,
                        status="failed",
                        summary="流程未完全命中或超时（可运行 `cym inspect` 查看当前屏幕 OCR 文字）",
                        duration_sec=elapsed,
                    )
                )
        except Exception as exc:
            outcomes.append(
                TaskOutcome(
                    category="android",
                    name=flow.name,
                    status="failed",
                    summary=str(exc),
                    duration_sec=time.monotonic() - start,
                )
            )
        humanized_sleep(config.guards.delay_min_sec, config.guards.delay_max_sec)

    if config.guards.auto_cleanup_screenshots:
        debug_dir = config.root_dir / "debug"
        if debug_dir.exists():
            for img in debug_dir.rglob("*.png"):
                try:
                    img.unlink()
                except OSError:
                    pass

    return outcomes
