"""Offline unit tests for OCR recognizers, frame cache, and real-device edge-case regressions."""

from types import SimpleNamespace

import numpy as np

from cyber_yangmao.config import load_config
from cyber_yangmao.engines.maa_engine import build_max_tasks_override, run_android_flows
from cyber_yangmao.engines.maa_ocr import FrameOcrCache, OcrTextBox
from cyber_yangmao.engines.maa_recognizers import (
    match_cached_text,
    match_substring_box,
    pick_safe_task_button,
)


def test_substring_ocr_splits_merged_taobao_icon_bar() -> None:
    # Real OCR output observed on OnePlus 11 Taobao homepage
    boxes = [
        OcrTextBox("红包签到领淘金币芭芭农场天猫国际AI试穿", 1.0, (138, 324, 540, 24)),
    ]
    rp = match_substring_box(boxes, ["红包签到"], y_offset=-26, min_y=150, max_y=900)
    coin = match_substring_box(boxes, ["领淘金币"], y_offset=-26, min_y=150, max_y=900)
    assert rp is not None and coin is not None
    # 红包签到 must be to the left of 领淘金币, and shifted upward onto the icon
    assert rp[0][0] < coin[0][0]
    assert rp[0][1] == 298
    assert coin[0][1] == 298


def test_alipay_search_bar_placeholder_is_ignored() -> None:
    boxes = [
        OcrTextBox("惊喜市集", 1.0, (155, 107, 123, 37)),  # search bar placeholder
        OcrTextBox("惊喜市集", 1.0, (308, 410, 103, 30)),  # homepage icon
    ]
    res = match_substring_box(boxes, ["惊喜市集"], min_y=260, max_y=1400)
    assert res is not None
    assert res[0][1] == 410


def test_taobao_milestone_claim_succeeds_next_to_loan_banner() -> None:
    # Real layout where "借用30000淘金币" sits 65px below the milestone chest
    boxes = [
        OcrTextBox("今日累计奖励", 1.0, (31, 408, 174, 34)),
        OcrTextBox("立即领取", 1.0, (418, 455, 99, 29)),
        OcrTextBox("急缺金币吗？你能借用30000淘金币", 1.0, (34, 524, 428, 23)),
    ]
    res = match_cached_text(
        boxes,
        ["立即领取", "可领取"],
        require_screen=["今日累计奖励", "完成进度"],
        min_x=180,
        min_y=390,
        max_y=500,
    )
    assert res is not None
    assert res[0] == (418, 455, 99, 29)


def test_safe_task_button_blocks_order_and_voice_but_allows_payment_gift() -> None:
    boxes = [
        OcrTextBox("做任务赚惊喜币", 1.0, (31, 425, 292, 60)),
        # Row 1: unsafe order task -> must be skipped
        OcrTextBox("本周下1单", 1.0, (143, 920, 150, 30)),
        OcrTextBox("去完成", 1.0, (575, 920, 95, 38)),
        # Row 2: voice task needing human speech -> must be skipped
        OcrTextBox("语音找商品得金币(0/1)", 1.0, (143, 1060, 260, 32)),
        OcrTextBox("去完成", 1.0, (575, 1060, 95, 38)),
        # Row 3: safe browse task containing "支付有礼" -> must be allowed
        OcrTextBox("去抽最高88元红包", 1.0, (143, 1200, 216, 33)),
        OcrTextBox("支付有礼+200", 1.0, (141, 1245, 180, 31)),
        OcrTextBox("去浏览", 1.0, (572, 1215, 99, 47)),
    ]
    res = pick_safe_task_button(
        boxes,
        buttons=["去浏览", "去逛逛", "去完成"],
        require_screen=["做任务赚惊喜币"],
        min_btn_x=460,
        min_y=850,
    )
    assert res is not None
    assert res[0] == (572, 1215, 99, 47)
    assert "支付有礼" in res[1]["row"]


def test_safe_task_button_require_row_picks_only_alipay_jump_tasks() -> None:
    boxes = [
        OcrTextBox("赚金币抵钱", 1.0, (260, 315, 195, 40)),
        OcrTextBox("发现精选好物(2/5)", 1.0, (154, 600, 237, 33)),
        OcrTextBox("去完成", 1.0, (578, 606, 98, 43)),
        OcrTextBox("去神奇海洋逛逛吧(0/1)", 1.0, (154, 740, 294, 34)),
        OcrTextBox("点击去逛+30", 1.0, (154, 780, 173, 28)),
        OcrTextBox("去逛逛", 1.0, (581, 755, 92, 35)),
    ]
    res = pick_safe_task_button(
        boxes,
        buttons=["去逛逛", "逛一逛", "去完成"],
        require_screen=["赚金币抵钱"],
        require_row=["神奇海洋", "蚂蚁庄园", "点击去逛"],
        min_btn_x=460,
        min_y=520,
    )
    assert res is not None
    assert res[0] == (581, 755, 92, 35)


def test_safe_task_button_page_lock_rejects_homepage_coupon_banner() -> None:
    # Homepage has ￥200立即领取 but NOT the task drawer header
    boxes = [
        OcrTextBox("推荐", 1.0, (121, 93, 74, 39)),
        OcrTextBox("￥200立即领取", 0.98, (501, 755, 187, 37)),
    ]
    res = pick_safe_task_button(
        boxes,
        buttons=["领取奖励", "立即领取"],
        require_screen=["赚金币抵钱", "今日累计奖励"],
        min_btn_x=460,
        min_y=510,
    )
    assert res is None


def test_frame_ocr_cache_reuses_same_frame_and_invalidates_on_change() -> None:
    calls = 0

    class FakeContext:
        def run_recognition_direct(self, reco_type, param, image):
            nonlocal calls
            calls += 1
            return SimpleNamespace(
                all_results=[SimpleNamespace(text=f"frame-{calls}", score=0.99, box=(10, 20, 30, 40))]
            )

    cache = FrameOcrCache()
    ctx = FakeContext()
    img1 = np.zeros((320, 160, 3), dtype=np.uint8)
    img2 = np.full((320, 160, 3), 255, dtype=np.uint8)

    b1 = cache.get_boxes(ctx, img1)  # type: ignore[arg-type]
    b2 = cache.get_boxes(ctx, img1)  # type: ignore[arg-type]
    assert calls == 1
    assert b1 == b2
    assert b1[0].text == "frame-1"

    b3 = cache.get_boxes(ctx, img2)  # type: ignore[arg-type]
    assert calls == 2
    assert b3[0].text == "frame-2"


def test_max_tasks_override_and_unknown_flow_handling() -> None:
    assert build_max_tasks_override("taobao_coin", 12) == {"TaobaoCoinDoBrowseTask": {"max_hit": 12}}
    assert build_max_tasks_override("taobao_redpacket", 4) == {
        "TaobaoRedPacketDoBrowseTask": {"max_hit": 4}
    }
    assert build_max_tasks_override("amap_checkin", 5) is None
    assert build_max_tasks_override("taobao_coin", None) is None

    cfg = load_config()
    outcomes = run_android_flows(cfg, selected_flows=["does_not_exist"])
    assert len(outcomes) == 1
    assert outcomes[0].status == "failed"
    assert "does_not_exist" in outcomes[0].summary
