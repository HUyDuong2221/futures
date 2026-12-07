import time

import pytest

from app.paper.engine import MAX_HOLD_S


def test_pending_expires(make_strat, make_engine):
    s = make_strat(valid_until=int(time.time()) - 1)
    e = make_engine(s)
    assert e.on_price(100.0) is True
    assert s["status"] == "expired" and s["result"] == "EXPIRED" and e.active == []


def test_fill_when_price_crosses_zone_between_ticks(make_strat, make_engine):
    s = make_strat()
    e = make_engine(s)
    e.on_price(101.0)
    assert s["status"] == "pending"
    e.on_price(99.0)  # nhảy qua cả vùng 99.9–100.1
    assert s["status"] == "open" and s["entry_price"] == 99.9


def test_short_market_entry_slips_down(make_strat, make_engine):
    s = make_strat(side="short", etype="market", entry_low=99.95, entry_high=100.05, sl=102.0, tp1=98.0, tp2=96.0)
    e = make_engine(s)
    e.on_price(100.0)
    assert s["entry_price"] == pytest.approx(99.98)


def test_tp1_then_tp2_closes_with_profit(make_strat, make_engine):
    s = make_strat()
    e = make_engine(s)
    for p in (100.0, 102.5, 104.5):
        e.on_price(p)
    assert s["status"] == "closed" and s["result"] == "TP2" and s["exit_price"] == 104.0
    assert s["realized"] > 0 and s["remaining"] == 0


def test_tp1_then_back_to_entry_is_breakeven(make_strat, make_engine):
    s = make_strat()
    e = make_engine(s)
    for p in (100.0, 102.5, 99.9):
        e.on_price(p)
    assert s["status"] == "closed" and s["result"] == "BE"
    assert abs(s["realized"]) < 5  # TP1 đã chốt lời, phần còn lại ~hoà vốn trừ phí/trượt giá


def test_liquidation_loses_remaining_margin(make_strat, make_engine):
    s = make_strat(leverage=20, sl=80.0)  # SL xa hơn giá thanh lý để thanh lý xảy ra trước
    e = make_engine(s)
    e.on_price(100.0)
    e.on_price(94.0)  # thanh lý long x20 ~ 94.6
    assert s["result"] == "LIQ"
    assert s["realized"] == pytest.approx(-(100 * 20 * 0.0005) - 100, abs=0.5)


def test_timeout_closes_at_market(make_strat, make_engine):
    s = make_strat()
    e = make_engine(s)
    e.on_price(100.0)
    s["opened_at"] = int(time.time()) - MAX_HOLD_S["15m"] - 10
    e.on_price(100.5)
    assert s["status"] == "closed" and s["result"] == "TIMEOUT"
    assert s["exit_price"] == pytest.approx(100.5 * 0.9998)


def test_no_funds_keeps_pending(make_strat, make_engine):
    s = make_strat()
    e = make_engine(s, free=0.5)
    e.on_price(100.0)
    assert s["status"] == "pending"


def test_partial_funds_scales_margin_and_risk(make_strat, make_engine):
    s = make_strat(margin=100.0, risk_usdt=10.0)
    e = make_engine(s, free=50.0)
    e.on_price(100.0)
    assert s["status"] == "open" and s["margin"] == 50.0 and s["risk_usdt"] == pytest.approx(5.0)


def test_unrealized_pnl_sign(make_strat, make_engine):
    long_ = make_strat(status="open", entry_price=100.0)
    short = make_strat(status="open", entry_price=100.0, side="short")
    e = make_engine(long_, short)
    assert e.unrealized(long_, 101.0) == pytest.approx(5.0)  # 500 danh nghĩa x 1%
    assert e.unrealized(short, 101.0) == pytest.approx(-5.0)
    assert e.unrealized(make_strat(), 101.0) == 0.0  # lệnh chờ không có PnL


def test_funding_ignored_for_position_opened_after_settlement(make_strat, make_engine):
    s = make_strat(status="open", entry_price=100.0)
    e = make_engine(s)
    t0 = 3 * 8 * 3600 + 100
    e.funding_tick(0.0001, t0)
    s["opened_at"] = 4 * 8 * 3600 + 50  # mở sau mốc funding kế tiếp
    assert e.funding_tick(0.0001, t0 + 8 * 3600) is False
    assert s["funding"] == 0.0


def test_funding_none_rate_is_noop(make_engine):
    assert make_engine().funding_tick(None) is False


def test_replay_fills_pending_from_candle(make_strat, make_engine):
    now = int(time.time())
    start = (now - 1200) - (now - 1200) % 300
    s = make_strat(created_at=start - 100, valid_until=now + 9999)
    e = make_engine(s)
    e.last_tick_ts = start + 10
    assert e.replay_gap([[start + 300, 101, 101.5, 99.8, 100.5, 1]]) is True
    assert s["status"] == "open" and 99.9 <= s["entry_price"] <= 100.1


def test_replay_noop_without_tick_history(make_strat, make_engine):
    e = make_engine(make_strat(status="open", entry_price=100.0, opened_at=1))
    assert e.replay_gap([[0, 1, 1, 1, 1, 1]]) is False
