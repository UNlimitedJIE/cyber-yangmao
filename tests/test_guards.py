"""Unit tests for primary-phone safety guards and secret redaction."""

from cyber_yangmao.config import GuardConfig
from cyber_yangmao.guards import (
    evaluate_screen_texts,
    humanized_browse_pause,
    humanized_swipe_coords,
    humanized_swipe_path,
    redact_secrets,
)


def _default_guards() -> GuardConfig:
    return GuardConfig(
        fail_closed_keywords=["立即支付", "确认付款", "提交订单", "开通花呗", "确认授权"],
        captcha_keywords=["滑动验证", "拖动滑块", "安全验证"],
    )


def test_safe_browse_texts_pass() -> None:
    verdict = evaluate_screen_texts(["领淘金币", "逛一逛15秒", "去完成"], _default_guards())
    assert verdict.is_safe
    assert verdict.status == "safe"


def test_fail_closed_triggers_on_payment_screen() -> None:
    verdict = evaluate_screen_texts(["商品详情", "总计 ¥99.00", "立即支付"], _default_guards())
    assert not verdict.is_safe
    assert verdict.status == "fail_closed"
    assert verdict.matched_keyword == "立即支付"


def test_fail_closed_takes_priority_over_captcha() -> None:
    verdict = evaluate_screen_texts(["安全验证", "确认付款"], _default_guards())
    assert verdict.status == "fail_closed"


def test_captcha_triggers_human_pause() -> None:
    verdict = evaluate_screen_texts(["请向右拖动滑块完成验证", "拖动滑块"], _default_guards())
    assert verdict.status == "captcha"
    assert verdict.matched_keyword == "拖动滑块"


def test_humanized_swipe_stays_in_bounds() -> None:
    for direction in ("up", "down"):
        for _ in range(30):
            x1, y1, x2, y2, ms = humanized_swipe_coords(1080, 2400, direction=direction)
            assert 20 <= x1 <= 1060
            assert 20 <= x2 <= 1060
            assert 0 < y1 < 2400
            assert 0 < y2 < 2400
            assert 120 <= ms <= 520
            if direction == "up":
                assert y1 > y2
            else:
                assert y1 < y2


def test_humanized_browse_pause_is_non_uniform_and_capped() -> None:
    samples = [humanized_browse_pause(10.0) for _ in range(150)]
    assert all(0.18 <= s <= 4.8 for s in samples)
    # Log-normal distribution yields wide natural variance (short flicks + long dwells)
    assert min(samples) < 0.6
    assert max(samples) > 2.2
    assert humanized_browse_pause(0.5) <= 0.5


def test_humanized_swipe_path_is_curved_and_bounded() -> None:
    path = humanized_swipe_path(1080, 2400, direction="up", steps=10)
    assert len(path) == 11
    assert path[0][2] == 0.0
    assert path[0][1] > path[-1][1]
    for x, y, dt in path:
        assert 10 <= x <= 1070
        assert 10 <= y <= 2390
        assert dt >= 0.0


def test_redact_secrets_masks_sensitive_tokens() -> None:
    raw = "cookie=pt_key=AAJk1234567890abcdef; phone 13800138000 key sk-1234567890abcdefghij"
    redacted = redact_secrets(raw)
    assert "13800138000" not in redacted
    assert "sk-1234567890abcdefghij" not in redacted
    assert "AAJk1234567890abcdef" not in redacted
    assert "[REDACTED]" in redacted
