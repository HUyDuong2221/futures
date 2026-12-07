import time

import pytest

from app.config import settings
from app.paper.engine import PaperEngine


@pytest.fixture(autouse=True)
def base_settings(monkeypatch):
    """Cấu hình xác định cho mọi test (không phụ thuộc .env của máy)."""
    for k, v in dict(
        SLIPPAGE=0.0002, FEE_RATE=0.0005, MIN_RR=1.2, MIN_SL_ATR=0.5, MAX_TOTAL_RISK_PCT=5.0, MAX_SAME_SIDE=3,
        START_CAPITAL=1000.0, MARGIN_PER_TRADE=100.0, MAX_LEVERAGE=20, SIZING_MODE="risk", MAX_RISK_PCT=2.0,
        ENTRY_MODE="ai", API_TOKEN="",
    ).items():
        monkeypatch.setattr(settings, k, v)


class FakeDB:
    def update_strategy(self, s):
        pass

    def active_strategies(self):
        return []


@pytest.fixture
def make_strat():
    def _make(side="long", etype="limit", **kw):
        now = int(time.time())
        s = dict(
            id=1, side=side, status="pending", entry_type=etype, timeframe="15m", name="t", confidence=60,
            entry_low=99.9, entry_high=100.1, tp1=102.0, tp2=104.0, sl=98.0, init_sl=98.0,
            leverage=5, margin=100.0, remaining=1.0, realized=0.0, fees=0.0, funding=0.0, tp1_hit=0,
            valid_until=now + 9999, created_at=now - 10000, opened_at=None, risk_usdt=10.0, risk_pct=1.0,
            reasons=["x"], source="rule", batch_id="b", market_view="", result=None,
        )
        s.update(kw)
        return s

    return _make


@pytest.fixture
def make_engine():
    def _make(*ss, free=None):
        e = PaperEngine(FakeDB(), free_balance_fn=(lambda: free) if free is not None else None)
        e.active = list(ss)
        return e

    return _make


@pytest.fixture
def db(tmp_path):
    from app.db import DB
    return DB(str(tmp_path / "t.db"))
