import asyncio
import time

import pytest
from fastapi.testclient import TestClient

from app import main
from app.analysis import gemini
from app.analysis.indicators import closed_candles
from app.analysis.strategy_ai import build_context, rule_strategies
from app.config import settings
from app.services import Services

NOW = 1_700_000_000


def cs(n, secs, start=NOW - 100 * 3600):
    return [[start + i * secs, 100 + i, 101 + i, 99 + i, 100.5 + i, 1.0] for i in range(n)]


# ------------------------------------------------------------------ nến đã đóng
def test_closed_candles_drops_only_forming_candle():
    data = cs(5, 900, start=NOW - 5 * 900)  # nến cuối bắt đầu NOW-900, kết thúc đúng NOW
    assert closed_candles(data, "15m", now=NOW) == data  # đã đóng
    assert closed_candles(data, "15m", now=NOW - 1) == data[:-1]  # còn 1 giây nữa mới đóng
    assert closed_candles([], "1H", now=NOW) == []


def test_build_context_uses_closed_candles_and_reports_forming(monkeypatch):
    now = time.time()
    h = 3600
    start = int(now // h) * h
    closed = [[start - (60 - i) * h, 100 + i, 101 + i, 99 + i, 100 + i, 1.0] for i in range(60)]
    forming = [start, 160.0, 175.0, 159.0, 170.0, 1.0]  # nến 1H đang chạy
    ctx = build_context({"1H": closed + [forming]}, 170.0)
    assert ctx["1H"]["last"] == 159.0  # đóng cửa nến đã đóng gần nhất, không phải 170
    assert ctx["1H"]["forming"] == [160.0, 175.0, 159.0, 170.0]
    assert ctx["1H"]["recent_ohlc"][-1][4] == 159.0


def test_rule_strategies_ignore_forming_candle(monkeypatch):
    now = time.time()
    h = 3600
    start = int(now // h) * h
    base = [[start - (80 - i) * h, 100 + i * 0.1, 101 + i * 0.1, 99 + i * 0.1, 100 + i * 0.1, 1.0] for i in range(80)]
    spike = [start, 108.0, 400.0, 108.0, 400.0, 1.0]  # nến đang chạy có đột biến giả
    _, strats_a, _ = rule_strategies({"1H": base}, 108.0, None)
    _, strats_b, _ = rule_strategies({"1H": base + [spike]}, 108.0, None)
    assert [s["entry_low"] for s in strats_a] == [s["entry_low"] for s in strats_b]


# ------------------------------------------------------------------ ghi log gọi AI
@pytest.fixture
def recorded(monkeypatch):
    rows = []
    monkeypatch.setattr(gemini, "recorder", rows.append)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "k")
    monkeypatch.setattr(settings, "GEMINI_MODEL", "m1")
    monkeypatch.setattr(settings, "GEMINI_FALLBACK_MODELS", ["m2"])
    return rows


def test_generate_json_records_success_with_usage(recorded, monkeypatch):
    async def fake(client, model, body, headers, ctx=None):
        ctx.update(text='{"a": 1}', usage={"prompt_tokens": 100, "output_tokens": 20, "total_tokens": 120})
        return {"a": 1}
    monkeypatch.setattr(gemini, "_try_model", fake)
    assert asyncio.run(gemini.generate_json("hello", system="sys", kind="macro")) == {"a": 1}
    r = recorded[0]
    assert r["ok"] and r["kind"] == "macro" and r["model"] == "m1" and r["total_tokens"] == 120
    assert "hello" in r["prompt"] and "sys" in r["prompt"] and r["response"] == '{"a": 1}'


def test_generate_json_records_fallback_model_and_failure(recorded, monkeypatch):
    async def fail_then_ok(client, model, body, headers, ctx=None):
        return "vượt hạn mức free (429)" if model == "m1" else {"ok": True}
    monkeypatch.setattr(gemini, "_try_model", fail_then_ok)
    asyncio.run(gemini.generate_json("p", kind="strategy"))
    assert recorded[0]["model"] == "m2" and recorded[0]["ok"]

    async def always_fail(client, model, body, headers, ctx=None):
        return f"lỗi {model}"
    monkeypatch.setattr(gemini, "_try_model", always_fail)
    with pytest.raises(gemini.GeminiError):
        asyncio.run(gemini.generate_json("p", kind="strategy"))
    r = recorded[-1]
    assert not r["ok"] and "lỗi m1" in r["error"] and "lỗi m2" in r["error"]


def test_recorder_failure_does_not_break_call(monkeypatch):
    def boom(row):
        raise RuntimeError("disk full")
    monkeypatch.setattr(gemini, "recorder", boom)
    monkeypatch.setattr(settings, "GEMINI_API_KEY", "k")

    async def ok(client, model, body, headers, ctx=None):
        return {"x": 1}
    monkeypatch.setattr(gemini, "_try_model", ok)
    assert asyncio.run(gemini.generate_json("p")) == {"x": 1}


def test_usage_math():
    assert gemini._usage({"usageMetadata": {"promptTokenCount": 10, "totalTokenCount": 25}}) == {
        "prompt_tokens": 10, "output_tokens": 15, "total_tokens": 25}
    assert gemini._usage({})["total_tokens"] is None


# ------------------------------------------------------------------ DB
def row(**kw):
    r = dict(kind="strategy", model="m", ok=True, latency_ms=1200, prompt_tokens=10, output_tokens=5,
             total_tokens=15, error=None, prompt="P" * 50, response="R")
    r.update(kw)
    return r


def test_ai_calls_prune_full_text_but_keep_metrics(db, monkeypatch):
    monkeypatch.setattr(db, "AI_KEEP_FULL", 3)
    ids = [db.add_ai_call(row()) for _ in range(6)]
    calls = {c["id"]: c for c in db.list_ai_calls()}
    assert len(calls) == 6  # số liệu vẫn còn
    assert [bool(calls[i]["has_text"]) for i in ids] == [False, False, False, True, True, True]
    assert db.get_ai_call(ids[0])["prompt"] is None and db.get_ai_call(ids[-1])["prompt"]


def test_ai_calls_old_rows_deleted(db):
    old = db.add_ai_call(row())
    db.conn.execute("UPDATE ai_calls SET created_at=? WHERE id=?", (int(time.time()) - 31 * 86400, old))
    new = db.add_ai_call(row())
    assert [c["id"] for c in db.list_ai_calls()] == [new]


def test_ai_usage_aggregates_last_24h(db):
    db.add_ai_call(row(total_tokens=100, latency_ms=1000))
    db.add_ai_call(row(ok=False, total_tokens=50, latency_ms=3000, error="429"))
    u = db.ai_usage(int(time.time()) - 86400)
    assert u["calls_24h"] == 2 and u["ok_24h"] == 1 and u["tokens_24h"] == 150
    assert u["avg_ms"] == 2000 and u["last_error"] == "429" and u["last_id"] == 2
    assert db.ai_usage(int(time.time()) + 10)["calls_24h"] == 0


# ------------------------------------------------------------------ API
@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "DB_PATH", str(tmp_path / "s.db"))
    svc = Services()
    monkeypatch.setattr(main, "svc", svc)
    monkeypatch.setattr(gemini, "recorder", None)
    return TestClient(main.app), svc


def test_ai_calls_endpoints_and_state(client):
    c, svc = client
    svc._record_ai_call(row(prompt="hello prompt", response='{"r":1}'))
    lst = c.get("/api/ai-calls").json()["calls"]
    assert len(lst) == 1 and "prompt" not in lst[0] and lst[0]["has_text"] == 1
    full = c.get(f"/api/ai-calls/{lst[0]['id']}").json()
    assert full["prompt"] == "hello prompt" and full["response"] == '{"r":1}'
    assert c.get("/api/ai-calls/999").status_code == 404
    ai = c.get("/api/state").json()["ai"]
    assert ai["calls_24h"] == 1 and ai["tokens_24h"] == 15 and ai["last_id"] == lst[0]["id"]


def test_services_wires_recorder(client):
    _, svc = client
    gemini.recorder = None
    svc2 = Services()
    assert gemini.recorder == svc2._record_ai_call
