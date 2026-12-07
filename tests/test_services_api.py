import asyncio

import pytest
from fastapi.testclient import TestClient

from app import main
from app.analysis.gemini import _extract_json
from app.analysis.strategy_ai import _parse_decisions, sanitize
from app.config import settings
from app.schemas import StrategyIn
from app.services import Services


@pytest.fixture
def svc(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", str(tmp_path / "svc.db"))
    s = Services()
    monkeypatch.setattr(main, "svc", s)
    return s


def proposal(tf="15m", side="long", conf=60, lo=99.9, hi=100.1, sl=98.0, tp1=103.0, tp2=105.0):
    st = StrategyIn(name=f"{tf} {side}", timeframe=tf, side=side, entry_low=lo, entry_high=hi,
                    take_profit_1=tp1, take_profit_2=tp2, stop_loss=sl, confidence=conf, risk_pct=1.0)
    s, why = sanitize(st, 100.0, atr=1.5)
    assert s, why
    return s


def merge(svc, strats):
    out, kept = svc._merge_batch(strats, "b1", 1000, "rule", "view")
    svc.engine.reload()
    return out, kept


def test_merge_inserts_then_keeps_similar_pending(svc):
    out, _ = merge(svc, [proposal()])
    assert [c for _, c in out] == ["inserted"] and len(svc.engine.active) == 1
    out, kept = merge(svc, [proposal(lo=99.95, hi=100.15)])
    assert [c for _, c in out] == ["kept"] and kept == 1 and len(svc.engine.active) == 1


def test_merge_replaces_pending_with_different_proposal(svc):
    merge(svc, [proposal()])
    out, _ = merge(svc, [proposal(lo=95.0, hi=95.2, sl=93.0, tp1=98.0, tp2=100.0)])
    assert [c for _, c in out] == ["inserted"]
    assert [s["entry_low"] for s in svc.engine.active] == [95.0]  # lệnh chờ cũ bị huỷ


def test_merge_blocks_timeframe_with_open_position(svc, make_strat):
    svc.db.insert_strategy(make_strat(status="open", entry_price=100.0, timeframe="15m", opened_at=1))
    svc.engine.reload()
    out, _ = merge(svc, [proposal("15m"), proposal("1H")])
    codes = {s["timeframe"]: c for s, c in out}
    assert codes == {"15m": "blocked_open", "1H": "inserted"}


def test_merge_respects_same_side_limit_and_prefers_confidence(svc, monkeypatch):
    monkeypatch.setattr(settings, "MAX_SAME_SIDE", 2)
    strats = [proposal("5m", conf=40), proposal("15m", conf=90), proposal("1H", conf=70)]
    out, _ = merge(svc, strats)
    codes = {s["timeframe"]: c for s, c in out}
    assert codes == {"15m": "inserted", "1H": "inserted", "5m": "blocked_risk"}


def test_merge_scales_down_to_risk_budget(svc, monkeypatch):
    monkeypatch.setattr(settings, "MAX_TOTAL_RISK_PCT", 1.5)  # ngân sách 15 USDT
    out, _ = merge(svc, [proposal("15m", conf=90), proposal("1H", conf=80)])
    risks = [s["risk_usdt"] for s, c in out if c == "inserted"]
    assert sum(risks) <= 15.01 and len(risks) == 2


def test_build_decisions_maps_blocked_risk(svc):
    s = proposal("15m")
    s["_why"] = "tổng rủi ro đã gần chạm trần"
    rows = svc._build_decisions({}, [(s, "blocked_risk")], [], {})
    r = next(x for x in rows if x["timeframe"] == "15m")
    assert r["code"] == "blocked" and "trần" in r["outcome"]


def test_update_settings_validates_and_persists(svc):
    bad = asyncio.run(svc.update_settings(100, 500, 10, "risk", 2.0, False))
    assert bad["ok"] is False
    ok = asyncio.run(svc.update_settings(2000, 200, 10, "fixed", 1.0, False))
    assert ok["ok"] is True and settings.START_CAPITAL == 2000
    assert svc.db.get_settings()["capital"] == 2000


def test_build_state_has_expected_sections(svc):
    st = svc.build_state()
    assert {"stats", "trades", "backtest", "config", "strategies"} <= set(st)
    assert st["stats"]["trades"] == 0 and st["backtest"]["result"] is None


# ------------------------------------------------------------------ API + xác thực
@pytest.fixture
def client(svc):
    return TestClient(main.app)  # không dùng `with` -> không chạy lifespan (không kết nối OKX)


SETTINGS_BODY = {"capital": 1000, "margin": 100, "max_leverage": 10, "sizing_mode": "risk", "max_risk_pct": 2, "reset": False}


def test_auth_disabled_allows_posts(client):
    assert client.get("/api/auth").json() == {"required": False}
    assert client.post("/api/settings", json=SETTINGS_BODY).status_code == 200


@pytest.mark.parametrize("path", ["/api/settings", "/api/strategies/refresh", "/api/macro/refresh", "/api/backtest"])
def test_post_endpoints_require_token_when_enabled(client, monkeypatch, path):
    monkeypatch.setattr(settings, "API_TOKEN", "s3cret")
    assert client.post(path, json=SETTINGS_BODY).status_code == 401
    assert client.post(path, json=SETTINGS_BODY, headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.post(path, json=SETTINGS_BODY, headers={"Authorization": "s3cret"}).status_code == 401  # thiếu 'Bearer'


def test_valid_token_accepted_both_header_styles(client, monkeypatch):
    monkeypatch.setattr(settings, "API_TOKEN", "s3cret")
    assert client.get("/api/auth").json() == {"required": True}
    assert client.post("/api/settings", json=SETTINGS_BODY, headers={"Authorization": "Bearer s3cret"}).status_code == 200
    assert client.post("/api/settings", json=SETTINGS_BODY, headers={"X-API-Token": "s3cret"}).status_code == 200


def test_reads_stay_open_with_token(client, monkeypatch):
    monkeypatch.setattr(settings, "API_TOKEN", "s3cret")
    assert client.get("/api/state").status_code == 200
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/analyses").status_code == 200


def test_settings_validation_after_auth(client, monkeypatch):
    monkeypatch.setattr(settings, "API_TOKEN", "s3cret")
    h = {"Authorization": "Bearer s3cret"}
    assert client.post("/api/settings", json={**SETTINGS_BODY, "capital": -5}, headers=h).status_code == 422
    r = client.post("/api/settings", json={**SETTINGS_BODY, "margin": 5000}, headers=h)
    assert r.status_code == 400 and r.json()["ok"] is False


def test_candles_bar_validation(client):
    assert client.get("/api/candles?bar=2H").status_code == 400
    assert client.get("/api/candles?bar=1H").status_code == 200


# ------------------------------------------------------------------ tiện ích AI
def test_extract_json_variants():
    assert _extract_json('{"a": 1}') == {"a": 1}
    assert _extract_json('```json\n{"a": 2}\n```') == {"a": 2}
    assert _extract_json('Đây là kết quả: {"a": 3} hết') == {"a": 3}
    with pytest.raises(Exception):
        _extract_json("không có json")


def test_parse_decisions_normalizes_timeframes():
    d = _parse_decisions([{"timeframe": "1h", "action": "TRADE", "reason": "ok"},
                          {"timeframe": "bad", "action": "trade"}, "rác", {"timeframe": "4H", "action": "lạ"}])
    assert d == {"1H": {"action": "trade", "reason": "ok"}, "4H": {"action": "no_trade", "reason": ""}}
