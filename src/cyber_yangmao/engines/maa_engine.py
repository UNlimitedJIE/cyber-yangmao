"""Offline Android automation engine built directly on MaaFramework 6.x.

Zero wheel-reinvention:
- Device discovery, ADB input/screencap, offline PP-OCRv5, and state-machine pipelines
  are handled natively by `maafw` (https://github.com/MaaXYZ/MaaFramework).
- This module adds only:
  1. Primary-phone safety hooks (FailClosedGuard, CaptchaGuard, HumanBrowse).
  2. Official MaaCommonAssets PP-OCRv5 model downloader.
  3. Live in-memory `inspect_screen` helper for fast rule tuning without leaving images on disk.
"""

from __future__ import annotations

import json
import random
import shutil
import time
import zipfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import httpx
from maa.context import Context, ContextEventSink
from maa.controller import AdbController
from maa.custom_action import CustomAction
from maa.custom_recognition import CustomRecognition
from maa.event_sink import NotificationType
from maa.pipeline import JOCR, JRecognitionType
from maa.resource import Resource
from maa.tasker import Tasker
from maa.toolkit import AdbDevice, Toolkit

from cyber_yangmao.config import AndroidFlowConfig, AppConfig
from cyber_yangmao.guards import (
    GuardVerdict,
    evaluate_screen_texts,
    humanized_browse_pause,
    humanized_sleep,
    humanized_swipe_coords,
    humanized_swipe_path,
)
from cyber_yangmao.notify import TaskOutcome, send_macos_alert

OFFICIAL_PPOCR_V5_ZH_URL = (
    "https://download.maafw.xyz/MaaCommonAssets/OCR/ppocr_v5/ppocr_v5-zh_cn.zip"
)
REQUIRED_OCR_FILES = ("det.onnx", "rec.onnx", "keys.txt")


@dataclass
class GuardRuntimeState:
    """Shared per-run safety state updated by MaaFramework custom hooks."""

    stopped_by_guard: bool = False
    guard_reason: str = ""
    captcha_pauses: int = 0


@dataclass
class OcrTextBox:
    text: str
    score: float
    box: tuple[int, int, int, int]


@dataclass
class ScreenInspectResult:
    device_name: str
    device_address: str
    resolution: tuple[int, int]
    boxes: list[OcrTextBox] = field(default_factory=list)
    verdict: GuardVerdict = field(default_factory=lambda: GuardVerdict(status="safe"))


def has_ocr_models(ocr_dir: Path) -> bool:
    """Return True if all required PP-OCR ONNX files exist in ocr_dir."""
    return all((ocr_dir / fname).is_file() for fname in REQUIRED_OCR_FILES)


def fetch_official_ocr_models(ocr_dir: Path, url: str = OFFICIAL_PPOCR_V5_ZH_URL) -> Path:
    """Download official MaaCommonAssets PP-OCRv5 zh_cn ONNX models into ocr_dir."""
    ocr_dir.mkdir(parents=True, exist_ok=True)
    zip_path = ocr_dir / "_ppocr_v5_zh_cn.zip"

    with httpx.stream("GET", url, follow_redirects=True, timeout=120.0) as resp:
        resp.raise_for_status()
        with zip_path.open("wb") as fh:
            for chunk in resp.iter_bytes(chunk_size=65536):
                fh.write(chunk)

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for member in zf.infolist():
                if member.is_dir():
                    continue
                filename = Path(member.filename).name
                if filename in REQUIRED_OCR_FILES:
                    target = ocr_dir / filename
                    with zf.open(member) as src, target.open("wb") as dst:
                        shutil.copyfileobj(src, dst)
    finally:
        if zip_path.exists():
            zip_path.unlink()

    if not has_ocr_models(ocr_dir):
        missing = [f for f in REQUIRED_OCR_FILES if not (ocr_dir / f).is_file()]
        raise RuntimeError(f"OCR 模型解压不完整，缺少文件: {missing}")
    return ocr_dir


def _extract_ocr_boxes(reco_detail: Any) -> list[OcrTextBox]:
    """Convert MaaFramework RecognitionDetail (or TaskDetail wrapper) into OcrTextBox entries."""
    if reco_detail is None:
        return []
    # `tasker.post_recognition().wait().get()` returns TaskDetail(nodes=[NodeDetail(recognition=...)])
    if hasattr(reco_detail, "nodes") and getattr(reco_detail, "nodes", None):
        first_node = reco_detail.nodes[0]
        reco_detail = getattr(first_node, "recognition", None)
        if reco_detail is None:
            return []
    boxes: list[OcrTextBox] = []
    for item in getattr(reco_detail, "all_results", None) or []:
        text = str(getattr(item, "text", "") or "").strip()
        if not text:
            continue
        score = float(getattr(item, "score", 0.0) or 0.0)
        raw_box = getattr(item, "box", (0, 0, 0, 0))
        if hasattr(raw_box, "x"):
            rect = (int(raw_box.x), int(raw_box.y), int(raw_box.w), int(raw_box.h))
        else:
            rect = tuple(int(v) for v in raw_box[:4])  # type: ignore[assignment]
        boxes.append(OcrTextBox(text=text, score=score, box=rect))  # type: ignore[arg-type]
    return boxes


def _parse_custom_param(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return {}


class _FrameOcrCache:
    """Caches full-frame PP-OCRv5 results so guards/pickers share 1 OCR pass per screen frame."""

    def __init__(self) -> None:
        self._last_key: tuple[tuple[int, ...], int] | None = None
        self._last_boxes: list[OcrTextBox] = []

    @staticmethod
    def _fingerprint(image: Any) -> tuple[tuple[int, ...], int]:
        shape = tuple(int(s) for s in image.shape)
        sample = image[::16, ::16].tobytes()
        return shape, hash(sample)

    def get_boxes(self, context: Context, image: Any) -> list[OcrTextBox]:
        if image is None:
            return []
        key = self._fingerprint(image)
        if key == self._last_key:
            return self._last_boxes
        reco = context.run_recognition_direct(
            JRecognitionType.OCR, JOCR(expected=[".*"]), image
        )
        boxes = _extract_ocr_boxes(reco)
        self._last_key = key
        self._last_boxes = boxes
        return boxes


class _CachedOcrTextRecognition(CustomRecognition):
    """Fast regex/substring text matcher backed by the shared per-frame OCR cache."""

    def __init__(self, ocr_cache: _FrameOcrCache) -> None:
        super().__init__()
        self._ocr_cache = ocr_cache

    def analyze(
        self, context: Context, argv: CustomRecognition.AnalyzeArg
    ) -> CustomRecognition.AnalyzeResult | None:
        params = _parse_custom_param(argv.custom_recognition_param)
        expected = params.get("expected", [])
        if isinstance(expected, str):
            expected = [expected]
        require_screen = list(params.get("require_screen_keywords", []))
        min_x = int(params.get("min_x", 0))
        max_x = int(params.get("max_x", 99999))
        min_y = int(params.get("min_y", 0))
        max_y = int(params.get("max_y", 99999))
        boxes = self._ocr_cache.get_boxes(context, argv.image)
        if require_screen:
            joined = " ".join(b.text for b in boxes)
            if not any(kw in joined for kw in require_screen):
                return None
        for target in expected:
            for b in boxes:
                bx, by = b.box[0], b.box[1]
                if bx < min_x or bx > max_x or by < min_y or by > max_y:
                    continue
                if target in b.text:
                    return CustomRecognition.AnalyzeResult(
                        box=b.box,
                        detail={"matched": target, "text": b.text},
                    )
        return None


class _SubstringOcrRecognition(CustomRecognition):
    """Finds a substring inside a merged horizontal OCR line and returns its sub-box."""

    def __init__(self, ocr_cache: _FrameOcrCache) -> None:
        super().__init__()
        self._ocr_cache = ocr_cache

    def analyze(
        self, context: Context, argv: CustomRecognition.AnalyzeArg
    ) -> CustomRecognition.AnalyzeResult | None:
        params = _parse_custom_param(argv.custom_recognition_param)
        expected = params.get("expected", [])
        if isinstance(expected, str):
            expected = [expected]
        y_offset = int(params.get("y_offset", 0))
        min_y = int(params.get("min_y", 0))
        max_y = int(params.get("max_y", 99999))

        boxes = self._ocr_cache.get_boxes(context, argv.image)
        for target in expected:
            for b in boxes:
                idx = b.text.find(target)
                if idx == -1:
                    continue
                x, y, w, h = b.box
                if y < min_y or y > max_y:
                    continue
                total_len = max(1, len(b.text))
                sub_x = x + int(w * (idx / total_len))
                sub_w = max(24, int(w * (len(target) / total_len)))
                sub_y = max(10, y + y_offset)
                return CustomRecognition.AnalyzeResult(
                    box=(sub_x, sub_y, sub_w, max(24, h)),
                    detail={"matched": target, "full_text": b.text},
                )
        return None


class _SafeTaskButtonRecognition(CustomRecognition):
    """Pairs right-side task buttons with same-row left-side descriptions and filters unsafe rows."""

    DEFAULT_SKIP_ROW = (
        "下单",
        "下1单",
        "下2单",
        "购买",
        "充值",
        "立即支付",
        "确认支付",
        "去支付",
        "免密支付",
        "付款",
        "借款",
        "借用",
        "花呗",
        "开通",
        "实名",
        "绑卡",
        "邀请",
        "好友",
        "助力",
        "拼团",
        "小游戏",
        "玩游戏",
        "点外卖",
        "买菜",
        "淘宝秒杀",
        "语音",
        "找商品",
        "说话",
        "麦克风",
        "拍照",
        "拍立淘",
        "扫一扫",
    )

    def __init__(self, ocr_cache: _FrameOcrCache) -> None:
        super().__init__()
        self._ocr_cache = ocr_cache

    def analyze(
        self, context: Context, argv: CustomRecognition.AnalyzeArg
    ) -> CustomRecognition.AnalyzeResult | None:
        params = _parse_custom_param(argv.custom_recognition_param)
        button_texts = list(params.get("buttons", ["去完成", "去浏览", "去逛逛", "逛一逛", "去看看"]))
        skip_row = tuple(params.get("skip_row_keywords", self.DEFAULT_SKIP_ROW))
        extra_skip = tuple(params.get("extra_skip_keywords", ()))
        all_skip = skip_row + extra_skip
        min_btn_x = int(params.get("min_btn_x", 460))
        min_y = int(params.get("min_y", 450))
        max_y = int(params.get("max_y", 99999))
        row_tol = int(params.get("row_tolerance", 85))
        require_screen = list(params.get("require_screen_keywords", []))
        require_row = list(params.get("require_row_keywords", []))

        boxes = self._ocr_cache.get_boxes(context, argv.image)
        if require_screen:
            screen_joined = " ".join(b.text for b in boxes)
            if not any(kw in screen_joined for kw in require_screen):
                return None
        candidates: list[OcrTextBox] = []
        for b in boxes:
            if b.box[0] < min_btn_x or b.box[1] < min_y or b.box[1] > max_y:
                continue
            if any(bt in b.text for bt in button_texts):
                candidates.append(b)
        candidates.sort(key=lambda b: b.box[1])

        for btn in candidates:
            btn_cy = btn.box[1] + btn.box[3] // 2
            row_texts = [
                other.text
                for other in boxes
                if other.box[0] < min_btn_x
                and abs((other.box[1] + other.box[3] // 2) - btn_cy) <= row_tol
            ]
            row_summary = " ".join(row_texts)
            if require_row and not any(req in row_summary for req in require_row):
                continue
            if any(bad in row_summary for bad in all_skip):
                continue
            return CustomRecognition.AnalyzeResult(
                box=btn.box,
                detail={"button": btn.text, "row": row_summary},
            )
        return None


class _FailClosedGuardRecognition(CustomRecognition):
    """Triggers whenever screen OCR contains high-risk payment/checkout/auth keywords."""

    def __init__(self, config: AppConfig, state: GuardRuntimeState, ocr_cache: _FrameOcrCache) -> None:
        super().__init__()
        self._config = config
        self._state = state
        self._ocr_cache = ocr_cache

    def analyze(
        self, context: Context, argv: CustomRecognition.AnalyzeArg
    ) -> CustomRecognition.AnalyzeResult | None:
        texts = [b.text for b in self._ocr_cache.get_boxes(context, argv.image)]
        verdict = evaluate_screen_texts(texts, self._config.guards)
        if verdict.status == "fail_closed":
            self._state.stopped_by_guard = True
            self._state.guard_reason = verdict.reason
            return CustomRecognition.AnalyzeResult(
                box=(0, 0, 1, 1),
                detail={"keyword": verdict.matched_keyword, "reason": verdict.reason},
            )
        return None


class _CaptchaGuardRecognition(CustomRecognition):
    """Triggers when screen OCR shows a CAPTCHA/slider challenge (human handoff only)."""

    def __init__(self, config: AppConfig, ocr_cache: _FrameOcrCache) -> None:
        super().__init__()
        self._config = config
        self._ocr_cache = ocr_cache

    def analyze(
        self, context: Context, argv: CustomRecognition.AnalyzeArg
    ) -> CustomRecognition.AnalyzeResult | None:
        texts = [b.text for b in self._ocr_cache.get_boxes(context, argv.image)]
        verdict = evaluate_screen_texts(texts, self._config.guards)
        if verdict.status == "captcha":
            return CustomRecognition.AnalyzeResult(
                box=(0, 0, 1, 1),
                detail={"keyword": verdict.matched_keyword, "reason": verdict.reason},
            )
        return None


class _AbortFlowAction(CustomAction):
    """Stops the current MaaFramework task cleanly on fail-closed triggers."""

    def __init__(self, config: AppConfig, state: GuardRuntimeState) -> None:
        super().__init__()
        self._config = config
        self._state = state

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        reason = self._state.guard_reason or "检测到高危界面，已熔断中止。"
        if self._config.notify.macos_desktop_alert:
            send_macos_alert("cyber-yangmao 安全护栏已触发", reason)
        context.tasker.post_stop()
        return CustomAction.RunResult(success=True)


class _PauseForHumanAction(CustomAction):
    """Pauses automation until the user manually finishes CAPTCHA verification."""

    def __init__(self, config: AppConfig, state: GuardRuntimeState) -> None:
        super().__init__()
        self._config = config
        self._state = state

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        self._state.captcha_pauses += 1
        timeout = self._config.guards.captcha_wait_timeout_sec
        msg = f"检测到人机验证，请在手机上手动完成（等待上限 {timeout} 秒，绝不自动绕过）。"
        if self._config.notify.macos_desktop_alert:
            send_macos_alert("cyber-yangmao 需要人工验证", msg)

        deadline = time.monotonic() + timeout
        controller = context.tasker.controller
        while time.monotonic() < deadline:
            time.sleep(3.0)
            controller.post_screencap().wait()
            image = controller.cached_image
            if image is None:
                continue
            reco = context.run_recognition_direct(
                JRecognitionType.OCR, JOCR(expected=[".*"]), image
            )
            texts = [b.text for b in _extract_ocr_boxes(reco)]
            verdict = evaluate_screen_texts(texts, self._config.guards)
            if verdict.status == "fail_closed":
                self._state.stopped_by_guard = True
                self._state.guard_reason = verdict.reason
                context.tasker.post_stop()
                return CustomAction.RunResult(success=True)
            if verdict.status == "safe":
                return CustomAction.RunResult(success=True)

        self._state.stopped_by_guard = True
        self._state.guard_reason = f"等待人工完成验证码超时（{timeout}s），已安全中止。"
        context.tasker.post_stop()
        return CustomAction.RunResult(success=False)


def _perform_human_swipe(
    controller: AdbController, width: int, height: int, direction: str = "up"
) -> None:
    """Execute a curved, variable-velocity thumb swipe (falls back to post_swipe if needed)."""
    path = humanized_swipe_path(width, height, direction=direction)
    try:
        x0, y0, _ = path[0]
        down_job = controller.post_touch_down(x0, y0).wait()
        if not down_job.succeeded:
            raise RuntimeError("touch_down unsupported")
        for x, y, delay in path[1:]:
            if delay > 0:
                time.sleep(delay)
            controller.post_touch_move(x, y).wait()
        time.sleep(random.uniform(0.03, 0.08))
        controller.post_touch_up().wait()
    except Exception:
        x1, y1, x2, y2, swipe_ms = humanized_swipe_coords(width, height, direction=direction)
        controller.post_swipe(x1, y1, x2, y2, swipe_ms).wait()


class _HumanBrowseAction(CustomAction):
    """Performs humanized curved swipes during timed browse tasks with continuous guard checks."""

    def __init__(
        self, config: AppConfig, state: GuardRuntimeState, ocr_cache: _FrameOcrCache
    ) -> None:
        super().__init__()
        self._config = config
        self._state = state
        self._ocr_cache = ocr_cache

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        params = _parse_custom_param(argv.custom_action_param)
        base_duration = float(params.get("seconds", 16))
        # Natural per-task variance (+0.4s ~ +2.0s) so browse durations feel organic without dragging
        duration = base_duration + random.uniform(0.4, 2.0)
        press_back = bool(params.get("press_back", True))

        controller = context.tasker.controller
        # MaaFramework AdbController touch/swipe APIs operate in scaled screenshot space (e.g. 720x1608),
        # NOT raw physical `controller.resolution` (1440x3216); using raw resolution double-scales off-screen!
        if controller.cached_image is None:
            controller.post_screencap().wait()
        img = controller.cached_image
        if img is not None and len(img.shape) >= 2:
            height, width = int(img.shape[0]), int(img.shape[1])
        else:
            width, height = 720, 1600

        # Natural quick glance when the page opens
        humanized_sleep(0.25, 0.55)

        end_time = time.monotonic() + duration
        step = 0
        refreshed_once = False
        while time.monotonic() < end_time:
            # Check safety guard on landing frame and every 3rd swipe for brisk natural cadence
            if step == 0 or step % 3 == 0:
                controller.post_screencap().wait()
                image = controller.cached_image
                if image is not None:
                    boxes = self._ocr_cache.get_boxes(context, image)
                    texts = [b.text for b in boxes]
                    verdict = evaluate_screen_texts(texts, self._config.guards)
                    if verdict.status == "fail_closed":
                        self._state.stopped_by_guard = True
                        self._state.guard_reason = verdict.reason
                        if self._config.notify.macos_desktop_alert:
                            send_macos_alert("cyber-yangmao 安全护栏已触发", verdict.reason)
                        context.tasker.post_stop()
                        return CustomAction.RunResult(success=True)
                    if verdict.status == "captcha":
                        pause = _PauseForHumanAction(self._config, self._state)
                        res = pause.run(context, argv)
                        if not res.success or self._state.stopped_by_guard:
                            return res
                    # Try "刷新/重试" at most ONCE if an H5 page hits a transient error;
                    # if it persists, stop safely to avoid hammering a rate-limited endpoint.
                    joined_screen = " ".join(texts)
                    if any(
                        err in joined_screen
                        for err in ("系统出了点问题", "系统开小差", "加载失败", "网络异常")
                    ):
                        if refreshed_once:
                            self._state.stopped_by_guard = True
                            self._state.guard_reason = "页面持续报错（疑似短期频控），已主动停止保护账号。"
                            context.tasker.post_stop()
                            return CustomAction.RunResult(success=True)
                        for b in boxes:
                            if any(btn in b.text for btn in ("刷新", "重新加载", "重试")):
                                cx = b.box[0] + b.box[2] // 2
                                cy = b.box[1] + b.box[3] // 2
                                controller.post_click(cx, cy).wait()
                                refreshed_once = True
                                humanized_sleep(0.8, 1.4)
                                break

            # Continuously randomized human scroll: varied amplitude/speed + occasional double-flick & back-scroll
            direction = "down" if (step > 1 and random.random() < 0.25) else "up"
            _perform_human_swipe(controller, width, height, direction=direction)
            step += 1
            if direction == "up" and random.random() < 0.18 and (end_time - time.monotonic()) > 1.0:
                time.sleep(random.uniform(0.14, 0.32))
                _perform_human_swipe(controller, width, height, direction="up")
                step += 1
            remaining = end_time - time.monotonic()
            pause_sec = humanized_browse_pause(remaining)
            if pause_sec <= 0.05:
                break
            time.sleep(pause_sec)

        if press_back:
            controller.post_click_key(4).wait()  # Android KEYCODE_BACK
            humanized_sleep(0.25, 0.5)
        return CustomAction.RunResult(success=True)


class _CrossAppQuickVisitAction(CustomAction):
    """Handles cross-app jump tasks (e.g. Taobao -> Alipay mini-programs) with human confirm prompt."""

    CONFIRM_KEYWORDS = ("想要打开", "打开“支付宝”", "打开支付宝", "允许打开")

    def __init__(
        self, config: AppConfig, state: GuardRuntimeState, ocr_cache: _FrameOcrCache
    ) -> None:
        super().__init__()
        self._config = config
        self._state = state
        self._ocr_cache = ocr_cache

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        params = _parse_custom_param(argv.custom_action_param)
        stay_sec = float(params.get("stay_sec", 4.0))
        confirm_wait_sec = float(params.get("confirm_wait_sec", 35.0))
        return_package = str(
            params.get("return_package", "com.taobao.taobao/com.taobao.tao.welcome.Welcome")
        )

        controller = context.tasker.controller
        humanized_sleep(0.8, 1.3)

        # Check if Android/ColorOS popped a system "想要打开支付宝小程序" dialog -> prompt human!
        controller.post_screencap().wait()
        image = controller.cached_image
        if image is not None:
            texts = [b.text for b in self._ocr_cache.get_boxes(context, image)]
            joined = " ".join(texts)
            if any(kw in joined for kw in self.CONFIRM_KEYWORDS):
                msg = (
                    "检测到跨 App 跳转确认框，请在手机或投屏窗口手动点击「打开」"
                    "（可勾选「始终允许打开」），等待最长 35 秒..."
                )
                print(f"\n⚠️  [需要人工确认] {msg}", flush=True)
                if self._config.notify.macos_desktop_alert:
                    send_macos_alert("cyber-yangmao 需要手动点击确认", msg)

                deadline = time.monotonic() + confirm_wait_sec
                while time.monotonic() < deadline:
                    time.sleep(1.5)
                    controller.post_screencap().wait()
                    cur_img = controller.cached_image
                    if cur_img is None:
                        continue
                    cur_texts = [b.text for b in self._ocr_cache.get_boxes(context, cur_img)]
                    cur_joined = " ".join(cur_texts)
                    if not any(kw in cur_joined for kw in self.CONFIRM_KEYWORDS):
                        break

        # Brief natural stay on the destination mini-program so the visit reward registers
        actual_stay = stay_sec + random.uniform(0.4, 1.6)
        time.sleep(actual_stay)

        # Safety check before returning
        controller.post_screencap().wait()
        end_img = controller.cached_image
        if end_img is not None:
            end_texts = [b.text for b in self._ocr_cache.get_boxes(context, end_img)]
            verdict = evaluate_screen_texts(end_texts, self._config.guards)
            if verdict.status == "fail_closed":
                self._state.stopped_by_guard = True
                self._state.guard_reason = verdict.reason
                context.tasker.post_stop()
                return CustomAction.RunResult(success=True)

        # Switch cleanly back to the source app (e.g. Taobao)
        if return_package:
            controller.post_start_app(return_package).wait()
            humanized_sleep(1.0, 1.6)
        return CustomAction.RunResult(success=True)


class _HumanDelayAction(CustomAction):
    """Randomized sleep node for anti-robotic cadence inside pipelines."""

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._config = config

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        params = _parse_custom_param(argv.custom_action_param)
        low = float(params.get("min_sec", self._config.guards.delay_min_sec))
        high = float(params.get("max_sec", self._config.guards.delay_max_sec))
        humanized_sleep(low, high)
        return CustomAction.RunResult(success=True)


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

    # Shared per-frame OCR cache eliminates redundant OCR passes across guards & pickers
    ocr_cache = _FrameOcrCache()

    # Register safety, smart-OCR & humanized hooks before running tasks
    resource.register_custom_recognition("CachedOcrText", _CachedOcrTextRecognition(ocr_cache))
    resource.register_custom_recognition("SubstringOcr", _SubstringOcrRecognition(ocr_cache))
    resource.register_custom_recognition("SafeTaskButton", _SafeTaskButtonRecognition(ocr_cache))
    resource.register_custom_recognition(
        "FailClosedGuard", _FailClosedGuardRecognition(config, state, ocr_cache)
    )
    resource.register_custom_recognition(
        "CaptchaGuard", _CaptchaGuardRecognition(config, ocr_cache)
    )
    resource.register_custom_action("AbortFlow", _AbortFlowAction(config, state))
    resource.register_custom_action("PauseForHuman", _PauseForHumanAction(config, state))
    resource.register_custom_action("HumanBrowse", _HumanBrowseAction(config, state, ocr_cache))
    resource.register_custom_action(
        "CrossAppQuickVisit", _CrossAppQuickVisitAction(config, state, ocr_cache)
    )
    resource.register_custom_action("HumanDelay", _HumanDelayAction(config))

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


def check_gkd_installed(controller: AdbController) -> bool:
    """Check if recommended companion app GKD (li.songe.gkd) is installed on device."""
    try:
        job = controller.post_shell("pm list packages li.songe.gkd").wait()
        if job.succeeded:
            return "li.songe.gkd" in (controller.shell_output or "")
    except Exception:
        pass
    return False


def inspect_screen(config: AppConfig) -> ScreenInspectResult:
    """Capture one live screenshot in memory and dump all offline OCR boxes + safety verdict."""
    state = GuardRuntimeState()
    device, controller, _resource, tasker = _build_session(config, state)
    controller.post_screencap().wait()
    image = controller.cached_image
    if image is None:
        raise RuntimeError("截屏失败（当前界面可能开启了禁止截屏保护，例如银行/支付密码页）。")

    reco_job = tasker.post_recognition(JRecognitionType.OCR, JOCR(expected=[".*"]), image).wait()
    detail = reco_job.get()
    boxes = _extract_ocr_boxes(detail)
    # Sort top-to-bottom, left-to-right for human-friendly reading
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
) -> list[TaskOutcome]:
    """Execute enabled (or selected) offline MaaFramework life-app flows."""
    targets: list[AndroidFlowConfig] = []
    for name, flow in config.android.flows.items():
        if selected_flows is not None:
            if name in selected_flows:
                targets.append(flow)
        elif flow.enabled:
            targets.append(flow)

    if not targets:
        return []

    state = GuardRuntimeState()
    try:
        _device, _controller, _resource, tasker = _build_session(config, state, on_step=on_step)
    except Exception as exc:
        return [
            TaskOutcome(
                category="android",
                name="maaframework-init",
                status="failed",
                summary=str(exc),
            )
        ]

    outcomes: list[TaskOutcome] = []
    for flow in targets:
        state.stopped_by_guard = False
        state.guard_reason = ""
        state.captcha_pauses = 0

        start = time.monotonic()
        try:
            job = tasker.post_task(flow.entry)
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
                        summary=f"流程未完全命中或超时（可运行 `cym inspect` 查看当前屏幕 OCR 文字）",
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
