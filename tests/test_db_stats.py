import pytest

from app.config import settings
from app.paper.engine import PaperEngine
from app.paper.stats import balances, compute_stats, perf_summary


def add_closed(db, make_strat, realized, tf="15m", side="long", conf=60, t=1000, risk=10.0):
    s = make_strat(timeframe=tf, side=side, confidence=conf, status="closed", realized=realized,
                   closed_at=t, opened_at=t - 100, created_at=t - 200, risk_usdt=risk, entry_price=100.0)
    db.insert_strategy(s)
    return s


def test_insert_roundtrip_and_update(db, make_strat):
    s = make_strat(reasons=["a", "b"], funding=0.0)
    db.insert_strategy(s)
    row = db.active_strategies()[0]
    assert row["reasons"] == ["a", "b"] and row["funding"] == 0.0 and row["entry_type"] == "limit"
    s.update(status="open", funding=-0.25, realized=-1.0)
    db.update_strategy(s)
    row = db.active_strategies()[0]
    assert row["status"] == "open" and row["funding"] == -0.25


def test_version_bumps_on_every_write(db, make_strat):
    v = db.version
    s = make_strat()
    db.insert_strategy(s)
    assert db.version == v + 1
    db.update_strategy(s)
    assert db.version == v + 2
    db.cancel_pending()
    assert db.version == v + 3
    db.reset_paper()
    assert db.version == v + 4


def test_memo_caches_until_version_or_extra_changes(db, make_strat):
    calls = []
    fn = lambda: calls.append(1) or len(calls)
    assert db.memo("k", fn) == 1 and db.memo("k", fn) == 1
    assert db.memo("k", fn, extra=5) == 2  # extra đổi -> tính lại
    db.insert_strategy(make_strat())
    assert db.memo("k", fn, extra=5) == 3  # dữ liệu đổi -> tính lại


def test_settings_roundtrip(db):
    db.set_settings({"capital": 500, "sizing_mode": "fixed"})
    db.set_settings({"capital": 800})
    assert db.get_settings() == {"capital": 800, "sizing_mode": "fixed"}


def test_compute_stats_numbers(db, make_strat):
    for i, pnl in enumerate([30.0, -10.0, 20.0, -20.0]):
        add_closed(db, make_strat, pnl, t=1000 + i)
    eng = PaperEngine(db)
    st = compute_stats(db, eng, 100.0)
    assert st["trades"] == 4 and st["wins"] == 2 and st["losses"] == 2
    assert st["total_pnl"] == 20.0 and st["equity"] == 1020.0
    assert st["win_rate"] == 50.0 and st["profit_factor"] == pytest.approx(50 / 30, abs=0.01)
    # đường vốn: 1000 -> 1030 -> 1020 -> 1040 -> 1020; sụt giảm lớn nhất = 20/1040
    assert [p["v"] for p in st["curve"]] == [1000, 1030, 1020, 1040, 1020]
    assert st["max_drawdown"] == pytest.approx(20 / 1040 * 100, abs=0.01)
    assert st["breakdown"]["all"]["n"] == 4


def test_balances_include_open_realized_and_used_margin(db, make_strat):
    add_closed(db, make_strat, 50.0)
    op = make_strat(status="open", entry_price=100.0, realized=-2.0, margin=100.0, remaining=0.5)
    db.insert_strategy(op)
    eng = PaperEngine(db)
    b = balances(db, eng)
    assert b["used"] == 50.0 and b["equity"] == 1050.0
    assert b["free"] == pytest.approx(1000 + 50 - 2 - 50)


def test_stats_cache_reused_and_invalidated(db, make_strat, monkeypatch):
    add_closed(db, make_strat, 10.0)
    eng = PaperEngine(db)
    calls = []
    orig = db.closed_trades
    monkeypatch.setattr(db, "closed_trades", lambda *a, **k: calls.append(1) or orig(*a, **k))
    compute_stats(db, eng, 100.0)
    compute_stats(db, eng, 101.0)
    balances(db, eng)
    assert len(calls) == 1  # 3 lần gọi, chỉ truy vấn 1 lần
    add_closed(db, make_strat, -5.0, t=2000)
    st = compute_stats(db, eng, 100.0)
    assert len(calls) == 2 and st["trades"] == 2
    monkeypatch.setattr(settings, "START_CAPITAL", 2000.0)  # đổi vốn -> tính lại
    assert compute_stats(db, eng, 100.0)["equity"] == 2005.0


def test_cache_shows_unrealized_live_even_when_closed_part_cached(db, make_strat):
    add_closed(db, make_strat, 10.0)
    op = make_strat(status="open", entry_price=100.0, id=None)
    db.insert_strategy(op)
    eng = PaperEngine(db)
    a = compute_stats(db, eng, 100.0)["unrealized"]
    b = compute_stats(db, eng, 102.0)["unrealized"]
    assert a == 0.0 and b == pytest.approx(10.0)  # 500 danh nghĩa x 2%


def test_perf_summary_only_lists_groups_with_trades(db, make_strat):
    add_closed(db, make_strat, 10.0, tf="1H")
    p = perf_summary(compute_stats(db, PaperEngine(db), 100.0))
    assert list(p["theo_khung"]) == ["1H"] and p["so_lenh_da_dong"] == 1
