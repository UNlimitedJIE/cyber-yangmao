"""Pure OCR matching helpers and MaaFramework CustomRecognition implementations."""

from __future__ import annotations

from typing import Sequence

from maa.context import Context
from maa.custom_recognition import CustomRecognition

from cyber_yangmao.config import AppConfig
from cyber_yangmao.engines.maa_ocr import (
    FrameOcrCache,
    GuardRuntimeState,
    OcrTextBox,
    parse_custom_param,
)
from cyber_yangmao.guards import evaluate_screen_texts

DEFAULT_SKIP_ROW_KEYWORDS: tuple[str, ...] = (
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


def match_cached_text(
    boxes: Sequence[OcrTextBox],
    expected: Sequence[str],
    *,
    require_screen: Sequence[str] = (),
    min_x: int = 0,
    max_x: int = 99999,
    min_y: int = 0,
    max_y: int = 99999,
) -> tuple[tuple[int, int, int, int], dict[str, str]] | None:
    """Match expected substrings within optional ROI and page-context keywords."""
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
                return b.box, {"matched": target, "text": b.text}
    return None


def match_substring_box(
    boxes: Sequence[OcrTextBox],
    expected: Sequence[str],
    *,
    y_offset: int = 0,
    min_y: int = 0,
    max_y: int = 99999,
) -> tuple[tuple[int, int, int, int], dict[str, str]] | None:
    """Locate a substring inside a merged horizontal OCR line via character interpolation."""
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
            return (sub_x, sub_y, sub_w, max(24, h)), {
                "matched": target,
                "full_text": b.text,
            }
    return None


def pick_safe_task_button(
    boxes: Sequence[OcrTextBox],
    *,
    buttons: Sequence[str] = ("去完成", "去浏览", "去逛逛", "逛一逛", "去看看"),
    skip_row_keywords: Sequence[str] = DEFAULT_SKIP_ROW_KEYWORDS,
    extra_skip_keywords: Sequence[str] = (),
    require_screen: Sequence[str] = (),
    require_row: Sequence[str] = (),
    min_btn_x: int = 460,
    min_y: int = 450,
    max_y: int = 99999,
    row_tolerance: int = 85,
) -> tuple[tuple[int, int, int, int], dict[str, str]] | None:
    """Pair right-side task buttons with same-row left-side descriptions and filter unsafe rows."""
    if require_screen:
        screen_joined = " ".join(b.text for b in boxes)
        if not any(kw in screen_joined for kw in require_screen):
            return None

    all_skip = tuple(skip_row_keywords) + tuple(extra_skip_keywords)
    candidates = [
        b
        for b in boxes
        if b.box[0] >= min_btn_x
        and min_y <= b.box[1] <= max_y
        and any(bt in b.text for bt in buttons)
    ]
    candidates.sort(key=lambda b: b.box[1])

    for btn in candidates:
        btn_cy = btn.box[1] + btn.box[3] // 2
        row_texts = [
            other.text
            for other in boxes
            if other.box[0] < min_btn_x
            and abs((other.box[1] + other.box[3] // 2) - btn_cy) <= row_tolerance
        ]
        row_summary = " ".join(row_texts)
        if require_row and not any(req in row_summary for req in require_row):
            continue
        if any(bad in row_summary for bad in all_skip):
            continue
        return btn.box, {"button": btn.text, "row": row_summary}
    return None


class CachedOcrTextRecognition(CustomRecognition):
    """Fast substring text matcher backed by the shared per-frame OCR cache."""

    def __init__(self, ocr_cache: FrameOcrCache) -> None:
        super().__init__()
        self._ocr_cache = ocr_cache

    def analyze(
        self, context: Context, argv: CustomRecognition.AnalyzeArg
    ) -> CustomRecognition.AnalyzeResult | None:
        params = parse_custom_param(argv.custom_recognition_param)
        expected = params.get("expected", [])
        if isinstance(expected, str):
            expected = [expected]
        boxes = self._ocr_cache.get_boxes(context, argv.image)
        matched = match_cached_text(
            boxes,
            expected,
            require_screen=list(params.get("require_screen_keywords", [])),
            min_x=int(params.get("min_x", 0)),
            max_x=int(params.get("max_x", 99999)),
            min_y=int(params.get("min_y", 0)),
            max_y=int(params.get("max_y", 99999)),
        )
        if matched is None:
            return None
        return CustomRecognition.AnalyzeResult(box=matched[0], detail=matched[1])


class SubstringOcrRecognition(CustomRecognition):
    """Finds a substring inside a merged horizontal OCR line and returns its sub-box."""

    def __init__(self, ocr_cache: FrameOcrCache) -> None:
        super().__init__()
        self._ocr_cache = ocr_cache

    def analyze(
        self, context: Context, argv: CustomRecognition.AnalyzeArg
    ) -> CustomRecognition.AnalyzeResult | None:
        params = parse_custom_param(argv.custom_recognition_param)
        expected = params.get("expected", [])
        if isinstance(expected, str):
            expected = [expected]
        boxes = self._ocr_cache.get_boxes(context, argv.image)
        matched = match_substring_box(
            boxes,
            expected,
            y_offset=int(params.get("y_offset", 0)),
            min_y=int(params.get("min_y", 0)),
            max_y=int(params.get("max_y", 99999)),
        )
        if matched is None:
            return None
        return CustomRecognition.AnalyzeResult(box=matched[0], detail=matched[1])


class SafeTaskButtonRecognition(CustomRecognition):
    """Pairs right-side task buttons with same-row left-side descriptions and filters unsafe rows."""

    def __init__(self, ocr_cache: FrameOcrCache) -> None:
        super().__init__()
        self._ocr_cache = ocr_cache

    def analyze(
        self, context: Context, argv: CustomRecognition.AnalyzeArg
    ) -> CustomRecognition.AnalyzeResult | None:
        params = parse_custom_param(argv.custom_recognition_param)
        boxes = self._ocr_cache.get_boxes(context, argv.image)
        matched = pick_safe_task_button(
            boxes,
            buttons=list(params.get("buttons", ["去完成", "去浏览", "去逛逛", "逛一逛", "去看看"])),
            skip_row_keywords=tuple(params.get("skip_row_keywords", DEFAULT_SKIP_ROW_KEYWORDS)),
            extra_skip_keywords=tuple(params.get("extra_skip_keywords", ())),
            require_screen=list(params.get("require_screen_keywords", [])),
            require_row=list(params.get("require_row_keywords", [])),
            min_btn_x=int(params.get("min_btn_x", 460)),
            min_y=int(params.get("min_y", 450)),
            max_y=int(params.get("max_y", 99999)),
            row_tolerance=int(params.get("row_tolerance", 85)),
        )
        if matched is None:
            return None
        return CustomRecognition.AnalyzeResult(box=matched[0], detail=matched[1])


class FailClosedGuardRecognition(CustomRecognition):
    """Triggers whenever screen OCR contains high-risk payment/checkout/auth keywords."""

    def __init__(
        self, config: AppConfig, state: GuardRuntimeState, ocr_cache: FrameOcrCache
    ) -> None:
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


class CaptchaGuardRecognition(CustomRecognition):
    """Triggers when screen OCR shows a CAPTCHA/slider challenge (human handoff only)."""

    def __init__(self, config: AppConfig, ocr_cache: FrameOcrCache) -> None:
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
