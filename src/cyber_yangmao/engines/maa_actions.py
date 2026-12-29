"""Humanized MaaFramework CustomAction implementations (browse, cross-app, guard handoff)."""

from __future__ import annotations

import random
import time

from maa.context import Context
from maa.controller import AdbController
from maa.custom_action import CustomAction

from cyber_yangmao.config import AppConfig
from cyber_yangmao.engines.maa_ocr import (
    FrameOcrCache,
    GuardRuntimeState,
    parse_custom_param,
)
from cyber_yangmao.guards import (
    evaluate_screen_texts,
    humanized_browse_pause,
    humanized_sleep,
    humanized_swipe_coords,
    humanized_swipe_path,
)
from cyber_yangmao.notify import send_macos_alert

TRANSIENT_ERROR_KEYWORDS = ("系统出了点问题", "系统开小差", "出了点小问题", "加载失败", "网络异常")
REFRESH_BUTTON_KEYWORDS = ("刷新", "重新加载", "重试", "再试一次")
CROSS_APP_CONFIRM_KEYWORDS = ("想要打开", "打开“支付宝”", "打开支付宝", "允许打开")


def perform_human_swipe(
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


class AbortFlowAction(CustomAction):
    """Stops the current MaaFramework task cleanly on fail-closed triggers."""

    def __init__(self, config: AppConfig, state: GuardRuntimeState) -> None:
        super().__init__()
        self._config = config
        self._state = state

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        reason = self._state.guard_reason or "检测到高危界面，已熔断中止。"
        print(f"\n🛡️  [安全护栏熔断] {reason}", flush=True)
        if self._config.notify.macos_desktop_alert:
            send_macos_alert("cyber-yangmao 安全护栏已触发", reason)
        context.tasker.post_stop()
        return CustomAction.RunResult(success=True)


class PauseForHumanAction(CustomAction):
    """Pauses automation until the user manually finishes CAPTCHA verification."""

    def __init__(
        self, config: AppConfig, state: GuardRuntimeState, ocr_cache: FrameOcrCache
    ) -> None:
        super().__init__()
        self._config = config
        self._state = state
        self._ocr_cache = ocr_cache

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        self._state.captcha_pauses += 1
        timeout = self._config.guards.captcha_wait_timeout_sec
        msg = f"检测到人机验证，请在手机或投屏窗口手动完成（等待上限 {timeout} 秒，绝不自动绕过）。"
        print(f"\n⚠️  [需要人工验证] {msg}", flush=True)
        if self._config.notify.macos_desktop_alert:
            send_macos_alert("cyber-yangmao 需要人工验证", msg)

        deadline = time.monotonic() + timeout
        controller = context.tasker.controller
        while time.monotonic() < deadline:
            time.sleep(2.5)
            controller.post_screencap().wait()
            image = controller.cached_image
            if image is None:
                continue
            texts = [b.text for b in self._ocr_cache.get_boxes(context, image)]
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


class HumanBrowseAction(CustomAction):
    """Continuously randomized curved thumb browsing with safety & anti-rate-limit guards."""

    def __init__(
        self, config: AppConfig, state: GuardRuntimeState, ocr_cache: FrameOcrCache
    ) -> None:
        super().__init__()
        self._config = config
        self._state = state
        self._ocr_cache = ocr_cache

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        params = parse_custom_param(argv.custom_action_param)
        base_duration = float(params.get("seconds", 16))
        duration = base_duration + random.uniform(0.4, 2.0)
        press_back = bool(params.get("press_back", True))

        controller = context.tasker.controller
        # MaaFramework AdbController touch/swipe APIs operate in scaled screenshot space (e.g. 720x1608),
        # NOT raw physical `controller.resolution` (1440x3216); using raw resolution double-scales off-screen.
        if controller.cached_image is None:
            controller.post_screencap().wait()
        img = controller.cached_image
        if img is not None and len(img.shape) >= 2:
            height, width = int(img.shape[0]), int(img.shape[1])
        else:
            width, height = 720, 1600

        humanized_sleep(0.25, 0.55)

        end_time = time.monotonic() + duration
        step = 0
        refreshed_once = False
        while time.monotonic() < end_time:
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
                        pause = PauseForHumanAction(self._config, self._state, self._ocr_cache)
                        res = pause.run(context, argv)
                        if not res.success or self._state.stopped_by_guard:
                            return res
                    joined_screen = " ".join(texts)
                    if any(err in joined_screen for err in TRANSIENT_ERROR_KEYWORDS):
                        if refreshed_once:
                            self._state.stopped_by_guard = True
                            self._state.guard_reason = (
                                "页面持续报错（疑似短期频控），已主动停止保护账号。"
                            )
                            context.tasker.post_stop()
                            return CustomAction.RunResult(success=True)
                        for b in boxes:
                            if any(btn in b.text for btn in REFRESH_BUTTON_KEYWORDS):
                                cx = b.box[0] + b.box[2] // 2
                                cy = b.box[1] + b.box[3] // 2
                                controller.post_click(cx, cy).wait()
                                refreshed_once = True
                                humanized_sleep(0.8, 1.4)
                                break

            direction = "down" if (step > 1 and random.random() < 0.25) else "up"
            perform_human_swipe(controller, width, height, direction=direction)
            step += 1
            if direction == "up" and random.random() < 0.18 and (end_time - time.monotonic()) > 1.0:
                time.sleep(random.uniform(0.14, 0.32))
                perform_human_swipe(controller, width, height, direction="up")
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


class CrossAppQuickVisitAction(CustomAction):
    """Handles cross-app jump tasks (e.g. Taobao -> Alipay) with human confirmation prompt."""

    def __init__(
        self, config: AppConfig, state: GuardRuntimeState, ocr_cache: FrameOcrCache
    ) -> None:
        super().__init__()
        self._config = config
        self._state = state
        self._ocr_cache = ocr_cache

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        params = parse_custom_param(argv.custom_action_param)
        stay_sec = float(params.get("stay_sec", 4.0))
        confirm_wait_sec = float(params.get("confirm_wait_sec", 35.0))
        return_package = str(
            params.get("return_package", "com.taobao.taobao/com.taobao.tao.welcome.Welcome")
        )
        source_markers = tuple(
            params.get("source_screen_keywords", ("赚金币抵钱", "今日累计奖励", "完成进度"))
        )

        controller = context.tasker.controller
        humanized_sleep(0.7, 1.1)

        controller.post_screencap().wait()
        image = controller.cached_image
        cur_joined = ""
        if image is not None:
            texts = [b.text for b in self._ocr_cache.get_boxes(context, image)]
            cur_joined = " ".join(texts)
            if any(kw in cur_joined for kw in CROSS_APP_CONFIRM_KEYWORDS):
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
                    if not any(kw in cur_joined for kw in CROSS_APP_CONFIRM_KEYWORDS):
                        break

        # If the user clicked "取消" (or jump never left the source drawer), skip sleep & app reload
        if any(marker in cur_joined for marker in source_markers):
            return CustomAction.RunResult(success=True)

        time.sleep(stay_sec + random.uniform(0.4, 1.5))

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

        if return_package:
            controller.post_start_app(return_package).wait()
            humanized_sleep(0.9, 1.4)
        return CustomAction.RunResult(success=True)


class HumanDelayAction(CustomAction):
    """Randomized sleep node for anti-robotic cadence inside pipelines."""

    def __init__(self, config: AppConfig) -> None:
        super().__init__()
        self._config = config

    def run(self, context: Context, argv: CustomAction.RunArg) -> CustomAction.RunResult:
        params = parse_custom_param(argv.custom_action_param)
        low = float(params.get("min_sec", self._config.guards.delay_min_sec))
        high = float(params.get("max_sec", self._config.guards.delay_max_sec))
        humanized_sleep(low, high)
        return CustomAction.RunResult(success=True)
