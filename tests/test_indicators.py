import pytest

from app.analysis.indicators import atr, ema, macd_hist, rsi, summarize


def candle(i, o, h, l, c, v=1.0):
    return [i * 60, o, h, l, c, v]


def test_ema_constant_and_first_value():
    assert ema([5, 5, 5, 5], 3) == [5, 5, 5, 5]
    assert ema([1, 2, 3], 3)[0] == 1


def test_ema_known_value():
    # k = 2/(3+1) = 0.5 -> 1, 1.5, 2.25
    assert ema([1, 2, 3], 3) == pytest.approx([1, 1.5, 2.25])


def test_rsi_extremes_and_short_input():
    assert rsi([float(i) for i in range(30)]) == 100.0
    assert rsi([float(30 - i) for i in range(30)]) == pytest.approx(0.0)
    assert rsi([1.0, 2.0, 3.0]) is None


def test_atr_constant_range():
    cs = [candle(i, 100, 101, 99, 100) for i in range(40)]
    assert atr(cs) == pytest.approx(2.0)
    assert atr(cs[:10]) is None


def test_macd_needs_enough_data():
    assert macd_hist([1.0] * 20) is None
    assert macd_hist([float(i) for i in range(60)]) is not None


def test_summarize_trend_labels():
    up = [candle(i, 100 + i, 101 + i, 99 + i, 100 + i) for i in range(80)]
    down = [candle(i, 200 - i, 201 - i, 199 - i, 200 - i) for i in range(80)]
    assert summarize(up)["trend"] == "tăng"
    assert summarize(down)["trend"] == "giảm"
    assert summarize(up[:10]) == {}
