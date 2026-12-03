import time

from ..config import settings


def compute_stats(db, engine, price: float | None) -> dict:
    closed = db.closed_trades()
    capital = settings.START_CAPITAL
    pnls = [t["realized"] or 0 for t in closed]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]
    gross_win, gross_loss = sum(wins), abs(sum(losses))

    eq, peak, mdd = capital, capital, 0.0
    start = (closed[0]["opened_at"] or closed[0]["created_at"]) if closed else int(time.time())
    curve = [{"t": start - 60, "v": round(capital, 2)}]
    for t in closed:
        eq += t["realized"] or 0
        peak = max(peak, eq)
        mdd = max(mdd, (peak - eq) / peak * 100 if peak else 0)
        curve.append({"t": t["closed_at"], "v": round(eq, 2)})

    opens = engine.open_positions()
    unreal = sum(engine.unrealized(s, price) for s in opens) if price else 0.0
    bal = balances(db, engine)
    by_source = {}
    for t in closed:
        b = by_source.setdefault(t["source"], {"n": 0, "pnl": 0.0, "wins": 0})
        b["n"] += 1
        b["pnl"] += t["realized"] or 0
        b["wins"] += 1 if (t["realized"] or 0) > 0 else 0

    total = sum(pnls)
    return {
        "capital": capital,
        "equity": round(eq, 2),
        "total_pnl": round(total, 2),
        "total_pct": round(total / capital * 100, 2) if capital else 0,
        "trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
        "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
        "max_drawdown": round(mdd, 2),
        "open_count": len(opens),
        "unrealized": round(unreal, 2),
        "used_margin": round(bal["used"], 2),
        "free": round(bal["free"], 2),
        "curve": curve,
        "by_source": by_source,
    }


def balances(db, engine) -> dict:
    """Số dư khả dụng = vốn + lời/lỗ đã chốt (kể cả phần chốt TP1, phí vào lệnh) − ký quỹ đang dùng."""
    closed_pnl = db.conn.execute("SELECT COALESCE(SUM(realized), 0) FROM strategies WHERE status='closed'").fetchone()[0]
    opens = engine.open_positions()
    open_realized = sum(s["realized"] or 0 for s in opens)
    used = sum((s["margin"] or 0) * (s["remaining"] or 0) for s in opens)
    free = settings.START_CAPITAL + closed_pnl + open_realized - used
    return {"used": used, "free": max(0.0, free), "equity": settings.START_CAPITAL + closed_pnl}


def perf_summary(stats: dict) -> dict:
    """Tóm tắt ngắn để đưa vào prompt."""
    return {
        "so_lenh_da_dong": stats["trades"],
        "ti_le_thang_pct": stats["win_rate"],
        "tong_pnl_usdt": stats["total_pnl"],
        "profit_factor": stats["profit_factor"],
        "von_hien_tai": stats["equity"],
        "so_du_kha_dung": stats["free"],
    }
