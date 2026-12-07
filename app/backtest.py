"""Baseline backtest: chạy bộ quy tắc kỹ thuật (EMA/ATR) trên nến lịch sử OKX bằng chính PaperEngine.

Mục đích: có mốc so sánh. Nếu chiến thuật do AI sinh ra không vượt được bộ quy tắc đơn giản này
(tính theo R trung bình mỗi lệnh) thì AI chưa tạo thêm giá trị.

Quy ước (thận trọng):
- Tín hiệu tạo ở thời điểm đóng nến i-1, chỉ dùng dữ liệu đã đóng; mỗi khung chạy riêng, tối đa 1 lệnh cùng lúc.
- Trong một nến, đường giá giả định đi bất lợi trước: long O→L→H→C, short O→H→L→C.
- Dùng cùng phí, trượt giá, thanh lý, TP1/BE, thời gian giữ tối đa như giả lập thật. Chưa tính funding và vĩ mô (điểm 50).
"""
import asyncio
import logging
import time

from .analysis.strategy_ai import DEFAULT_VALID_H, rule_strategies
from .config import BARS, OKX_BAR, settings
from .paper.engine import PaperEngine
from .paper.sizing import size_position

log = logging.getLogger("backtest")

# khung -> (số nến lịch sử, giây/nến)
PLAN = {"5m": (2000, 300), "15m": (2000, 900), "1H": (1500, 3600), "4H": (1000, 14400), "1D": (500, 86400)}
WARMUP = 120
LOOKBACK = 300


class _NullDB:
    def update_strategy(self, s):
        pass

    def active_strategies(self):
        return []


def _metrics(trades: list[dict]) -> dict:
    rs = [t["realized"] / t["risk_usdt"] for t in trades if t.get("risk_usdt")]
    pnls = [t["realized"] for t in trades]
    gw = sum(p for p in pnls if p > 0)
    gl = abs(sum(p for p in pnls if p <= 0))
    cum = peak = dd = 0.0
    for r in rs:
        cum += r
        peak = max(peak, cum)
        dd = max(dd, peak - cum)
    holds = [(t["closed_at"] - t["opened_at"]) / 3600 for t in trades if t.get("opened_at") and t.get("closed_at")]
    results: dict = {}
    for t in trades:
        results[t["result"]] = results.get(t["result"], 0) + 1
    return {
        "n": len(trades),
        "wins": sum(1 for p in pnls if p > 0),
        "win_rate": round(sum(1 for p in pnls if p > 0) / len(trades) * 100, 1) if trades else None,
        "profit_factor": round(gw / gl, 2) if gl else None,
        "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
        "total_r": round(sum(rs), 1),
        "max_dd_r": round(dd, 1),
        "avg_hold_h": round(sum(holds) / len(holds), 1) if holds else None,
        "results": results,
    }


def simulate(tf: str, candles: list[list]) -> list[dict]:
    """Trả danh sách lệnh đã đóng của bộ quy tắc trên chuỗi nến `candles` (cũ -> mới) của khung `tf`."""
    secs = PLAN[tf][1]
    eng = PaperEngine(_NullDB(), free_balance_fn=None, verbose=False)
    eng.active = []
    equity = settings.START_CAPITAL
    all_trades, seq = [], 0
    for i in range(WARMUP, len(candles)):
        c = candles[i]
        if not eng.active:
            hist = candles[max(0, i - LOOKBACK):i]
            price = hist[-1][4]
            _, strats, _ = rule_strategies({tf: hist}, price, None)
            strat = next((s for s in strats if s["timeframe"] == tf), None)
            if strat:
                seq += 1
                strat.update(
                    id=seq, batch_id="bt", created_at=c[0], source="rule", init_sl=strat["sl"], status="pending",
                    remaining=1.0, realized=0.0, fees=0.0, funding=0.0, tp1_hit=0,
                    valid_until=c[0] + DEFAULT_VALID_H[tf] * 3600,
                )
                size_position(strat, equity, equity)
                eng.active.append(strat)
                all_trades.append(strat)
        if not eng.active:
            continue
        s = eng.active[0]
        o, h, lo, cl = c[1], c[2], c[3], c[4]
        path = [o, lo, h, cl] if s["side"] == "long" else [o, h, lo, cl]
        for k, p in enumerate(path):
            t = c[0] + secs * (k + 1) // 4
            # gọi 2 lần: lần 2 xét SL/TP ngay tại mức giá vừa khớp lệnh (không biết thứ tự trong nến -> bất lợi trước)
            eng.on_price(p, t)
            if eng.active:
                eng.on_price(p, t)
    return [t for t in all_trades if t["status"] == "closed"]


async def run(rest, on_progress=None) -> dict:
    per_tf, pool = {}, []
    span = {}
    for i, tf in enumerate(BARS):
        total, secs = PLAN[tf]
        if on_progress:
            on_progress(f"Tải nến {tf} ({i + 1}/{len(BARS)})…")
        candles = await rest.history_candles(OKX_BAR[tf], total)
        if len(candles) <= WARMUP + 10:
            per_tf[tf] = {**_metrics([]), "note": "không đủ dữ liệu lịch sử"}
            continue
        if on_progress:
            on_progress(f"Mô phỏng {tf}…")
        trades = await asyncio.to_thread(simulate, tf, candles)
        m = _metrics(trades)
        m["days"] = round((candles[-1][0] - candles[WARMUP][0]) / 86400, 1)
        m["price_change_pct"] = round((candles[-1][4] / candles[WARMUP][4] - 1) * 100, 1)
        per_tf[tf] = m
        pool += trades
        span[tf] = m["days"]
    return {
        "created_at": int(time.time()),
        "by_tf": per_tf,
        "all": _metrics(pool),
        "config": {
            "fee": settings.FEE_RATE, "slippage": settings.SLIPPAGE, "min_rr": settings.MIN_RR,
            "inst": settings.INST_ID, "sizing": settings.SIZING_MODE, "max_risk_pct": settings.MAX_RISK_PCT,
        },
    }
