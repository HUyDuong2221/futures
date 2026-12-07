import math

import pytest

from app.config import settings
from app.paper.sizing import default_risk_pct, size_position


def base(**kw):
    s = dict(entry_low=99.9, entry_high=100.1, sl=98.0, init_sl=98.0, leverage=5, confidence=70, risk_pct=1.0)
    s.update(kw)
    return s


def test_default_risk_pct_by_confidence():
    assert default_risk_pct(80) == 2.0
    assert default_risk_pct(55) == pytest.approx(1.2)
    assert default_risk_pct(30) == pytest.approx(0.6)


def test_fixed_mode_uses_configured_margin(monkeypatch):
    monkeypatch.setattr(settings, "SIZING_MODE", "fixed")
    s = size_position(base(), 1000, 1000)
    assert s["margin"] == 100.0 and s["leverage"] == 5


def test_risk_mode_risks_requested_percent():
    s = size_position(base(risk_pct=1.0), 1000, 1000)
    # dist 2% + 2*fee 0.1% = 2.1% mất mát trên giá trị vị thế
    assert s["risk_usdt"] == pytest.approx(10.0, abs=0.05)
    assert s["margin"] == pytest.approx(10 / 0.021 / 5, abs=0.05)
    assert s["leverage"] == 5


def test_risk_mode_raises_leverage_when_margin_capped():
    s = size_position(base(risk_pct=2.0), 1000, 1000)
    assert s["leverage"] == 10 and s["margin"] <= settings.MARGIN_PER_TRADE
    assert s["risk_usdt"] == pytest.approx(20.0, abs=0.1)


def test_risk_mode_shrinks_position_when_leverage_capped(monkeypatch):
    monkeypatch.setattr(settings, "MAX_LEVERAGE", 5)
    s = size_position(base(risk_pct=2.0), 1000, 1000)
    assert s["leverage"] == 5 and s["margin"] == 100.0
    assert s["risk_usdt"] < 20.0  # rủi ro thực tế thấp hơn đề xuất


def test_margin_limited_by_free_balance():
    s = size_position(base(risk_pct=2.0), 1000, 30)
    assert s["margin"] <= 30


def test_risk_pct_clamped_to_max():
    s = size_position(base(risk_pct=50.0), 1000, 1000)
    assert s["risk_pct"] <= settings.MAX_RISK_PCT + 0.01


def test_minimum_margin_floor():
    s = size_position(base(risk_pct=0.1), 10, 10)
    assert s["margin"] >= 0.5 and not math.isnan(s["risk_usdt"])
