import time

import pytest

from app.analysis.strategy_ai import sanitize
from app.config import settings
from app.paper.engine import PaperEngine
from app.paper.sizing import apply_risk_budget
from app.schemas import StrategyIn


class FakeDB:
    def update_strategy(self, s): pass
    def active_strategies(self): return []


@pytest.fixture(autouse=True)
def cfg(monkeypatch):
    monkeypatch.setattr(settings, "SLIPPAGE", 0.0002)
    monkeypatch.setattr(settings, "FEE_RATE", 0.0005)
    monkeypatch.setattr(settings, "MIN_RR", 1.2)
    monkeypatch.setattr(settings, "MAX_TOTAL_RISK_PCT", 5.0)
    monkeypatch.setattr(settings, "MAX_SAME_SIDE", 3)


def strat(side="long", etype="limit", **kw):
    now = int(time.time())
    s = dict(id=1, side=side, status="pending", entry_type=etype, timeframe="15m", name="t",
             entry_low=99.9, entry_high=100.1, tp1=102.0, tp2=104.0, sl=98.0, init_sl=98.0,
             leverage=5, margin=100.0, remaining=1.0, realized=0.0, fees=0.0, funding=0.0, tp1_hit=0,
             valid_until=now + 9999, created_at=now - 10000, opened_at=None, risk_usdt=10.0, risk_pct=1.0)
    s.update(kw)
    return s


def engine(*ss):
    e = PaperEngine(FakeDB())
    e.active = list(ss)
    return e


def test_limit_fill_no_slippage_market_fill_slips():
    e = engine(strat())
    e.on_price(100.0)
    assert e.open_positions()[0]["entry_price"] == 100.0
    m = strat(etype="market", entry_low=99.95, entry_high=100.05)
    e = engine(m)
    e.on_price(100.0)
    assert m["entry_price"] == pytest.approx(100.02)


def test_tp1_fills_at_level_and_moves_sl_to_be():
    s = strat()
    e = engine(s)
    e.on_price(100.0)
    e.on_price(102.5)  # giá chạy quá TP1 -> vẫn khớp đúng 102.0
    assert s["tp1_hit"] == 1 and s["sl"] == 100.0
    # lời = 5*100*0.5*(2/100) = 5 USDT trừ phí
    assert s["realized"] == pytest.approx(5.0 - 500 * 0.0005 - 500 * 0.5 * 1.02 * 0.0005, abs=1e-6)


def test_stop_loss_slips_adverse():
    s = strat()
    e = engine(s)
    e.on_price(100.0)
    e.on_price(97.9)
    assert s["status"] == "closed" and s["result"] == "SL"
    assert s["exit_price"] == pytest.approx(97.9 * 0.9998)


def test_funding_long_pays_short_receives():
    lo, sh = strat(side="long", id=1), strat(side="short", id=2, sl=102.0, tp1=98.0, tp2=96.0)
    e = engine(lo, sh)
    e.on_price(100.0)
    for s in (lo, sh):
        s["opened_at"] = 0
    t0 = 8 * 3600 * 1000 + 100
    e.funding_tick(0.0001, t0)
    assert lo["funding"] == 0
    assert e.funding_tick(0.0002, t0 + 8 * 3600)
    assert lo["funding"] == pytest.approx(500 * 0.0001)
    assert sh["funding"] == pytest.approx(-500 * 0.0001)


def test_replay_gap_catches_missed_sl_and_pessimistic_order():
    s = strat(opened_at=1000, status="open", entry_price=100.0)
    e = engine(s)
    e.last_tick_ts = 1000 + 300
    now = int(time.time())
    base = e.last_tick_ts - e.last_tick_ts % 300
    # nến có cả đáy chạm SL lẫn đỉnh chạm TP -> phải coi như SL trước
    assert e.replay_gap([[base + 300, 100, 103, 97, 100, 1]]) is True
    assert s["result"] == "SL"


def test_replay_skips_candle_before_position_existed():
    now = int(time.time())
    s = strat(opened_at=now - 100, status="open", entry_price=100.0)
    e = engine(s)
    e.last_tick_ts = now - 200
    start = (now - 200) - (now - 200) % 300
    assert e.replay_gap([[start, 100, 100, 90, 100, 1]]) is False  # đáy xảy ra trước khi mở lệnh
    assert s["status"] == "open"


def test_sanitize_rr_and_atr():
    ok = StrategyIn(name="x", timeframe="1H", side="long", entry_low=99.9, entry_high=100.1,
                    take_profit_1=103.0, take_profit_2=105.0, stop_loss=98.0)
    assert sanitize(ok, 100.0, atr=2.0)[0] is not None
    bad_rr = ok.model_copy(update={"take_profit_1": 101.0})
    assert "R:R" in sanitize(bad_rr, 100.0, atr=2.0)[1]
    tight = ok.model_copy(update={"stop_loss": 99.5, "take_profit_1": 101.5})
    assert "quá sát" in sanitize(tight, 100.0, atr=2.0)[1]
    wide = ok.model_copy(update={"entry_low": 99.0, "entry_high": 101.0})
    assert "rộng" in sanitize(wide, 100.0, atr=0.5)[1]


def test_risk_budget_scales_and_blocks():
    equity = 1000.0  # trần 50 USDT
    others = [strat(id=i, status="open", risk_usdt=15.0, entry_price=100.0) for i in (10, 11)]
    others[1]["side"] = "short"
    new = strat(risk_usdt=40.0, margin=100.0, risk_pct=4.0)
    assert apply_risk_budget(new, equity, others) is None
    assert new["risk_usdt"] == pytest.approx(20.0) and new["margin"] == pytest.approx(50.0)
    full = [strat(id=i, status="open", risk_usdt=48.0) for i in (20,)]
    assert "trần" in apply_risk_budget(strat(risk_usdt=40.0), equity, full)
    three = [strat(id=i, status="open", risk_usdt=1.0) for i in (30, 31, 32)]
    assert "cùng hướng" in apply_risk_budget(strat(risk_usdt=1.0), equity, three)
    be = [strat(id=i, status="open", risk_usdt=40.0, tp1_hit=1) for i in (40,)]  # đã hoà vốn -> không tính
    assert apply_risk_budget(strat(risk_usdt=40.0), equity, be) is None


def test_breakdown_groups_and_r():
    from app.paper.stats import breakdown, perf_summary
    mk = lambda tf, side, conf, pnl: dict(timeframe=tf, side=side, confidence=conf, realized=pnl, risk_usdt=10.0)
    bd = breakdown([mk("15m", "long", 80, 20), mk("15m", "long", 60, -10), mk("1H", "short", 30, -10)])
    assert bd["all"]["n"] == 3 and bd["timeframe"]["15m"]["n"] == 2
    assert bd["timeframe"]["15m"]["avg_r"] == pytest.approx(0.5)
    assert bd["timeframe"]["15m"]["win_rate"] == 50.0
    assert set(bd["confidence"]) == {"70+", "50-69", "<50"}
    summ = perf_summary({"trades": 3, "win_rate": 33.3, "total_pnl": 0, "profit_factor": 1, "equity": 1000, "free": 900, "breakdown": bd})
    assert summ["theo_khung"]["15m"] == {"n": 2, "thang_pct": 50.0, "R_tb": 0.5}


def test_backtest_simulate_runs_and_closes_trades():
    import math
    from app.backtest import PLAN, simulate
    secs = PLAN["15m"][1]
    candles, p = [], 60000.0
    for i in range(600):  # sóng sin + xu hướng để có tín hiệu
        o, p = p, 60000 + i * 8 + 1500 * math.sin(i / 20)
        candles.append([1_700_000_000 + i * secs, o, max(o, p) * 1.001, min(o, p) * 0.999, p, 10.0])
    trades = simulate("15m", candles)
    assert trades and all(t["status"] == "closed" and t["risk_usdt"] for t in trades)
