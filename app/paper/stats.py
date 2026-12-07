import time

from ..config import settings


def _closed_part(db) -> dict:
    """Mọi số liệu chỉ phụ thuộc lệnh đã đóng (đường vốn, drawdown, breakdown...). Được cache tới khi DB đổi."""
    def build():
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
            "closed_pnl": total,
            "total_pnl": round(total, 2),
            "total_pct": round(total / capital * 100, 2) if capital else 0,
            "trades": len(closed),
            "wins": len(wins),
            "losses": len(losses),
            "win_rate": round(len(wins) / len(closed) * 100, 1) if closed else None,
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss else None,
            "max_drawdown": round(mdd, 2),
            "curve": curve,
            "by_source": by_source,
            "breakdown": breakdown(closed),
        }

    return db.memo("closed_part", build, extra=settings.START_CAPITAL)


def compute_stats(db, engine, price: float | None) -> dict:
    part = _closed_part(db)
    opens = engine.open_positions()  # trong bộ nhớ, rẻ
    unreal = sum(engine.unrealized(s, price) for s in opens) if price else 0.0
    bal = balances(db, engine)
    return {
        **{k: v for k, v in part.items() if k != "closed_pnl"},
        "open_count": len(opens),
        "unrealized": round(unreal, 2),
        "used_margin": round(bal["used"], 2),
        "free": round(bal["free"], 2),
    }


def group_stats(trades: list[dict]) -> dict:
    """Thống kê 1 nhóm lệnh. R = lời/lỗ chia số tiền chấp nhận rủi ro của lệnh (không phụ thuộc cỡ vị thế)."""
    pnls = [t["realized"] or 0 for t in trades]
    rs = [(t["realized"] or 0) / t["risk_usdt"] for t in trades if t.get("risk_usdt")]
    gw = sum(p for p in pnls if p > 0)
    gl = abs(sum(p for p in pnls if p <= 0))
    return {
        "n": len(trades),
        "wins": sum(1 for p in pnls if p > 0),
        "pnl": round(sum(pnls), 2),
        "win_rate": round(sum(1 for p in pnls if p > 0) / len(trades) * 100, 1) if trades else None,
        "profit_factor": round(gw / gl, 2) if gl else None,
        "avg_r": round(sum(rs) / len(rs), 2) if rs else None,
    }


def conf_bucket(c) -> str:
    c = c or 0
    return "70+" if c >= 70 else "50-69" if c >= 50 else "<50"


def breakdown(closed: list[dict]) -> dict:
    """Hiệu suất theo khung thời gian / hướng / mức tự tin để biết nhóm nào thực sự có lợi thế."""
    def by(key):
        groups: dict = {}
        for t in closed:
            groups.setdefault(key(t), []).append(t)
        return {k: group_stats(v) for k, v in groups.items()}

    return {
        "all": group_stats(closed),
        "timeframe": by(lambda t: t["timeframe"]),
        "side": by(lambda t: t["side"]),
        "confidence": by(lambda t: conf_bucket(t.get("confidence"))),
    }


def balances(db, engine) -> dict:
    """Số dư khả dụng = vốn + lời/lỗ đã chốt (kể cả phần chốt TP1, phí vào lệnh) − ký quỹ đang dùng."""
    closed_pnl = _closed_part(db)["closed_pnl"]
    opens = engine.open_positions()
    open_realized = sum(s["realized"] or 0 for s in opens)
    used = sum((s["margin"] or 0) * (s["remaining"] or 0) for s in opens)
    free = settings.START_CAPITAL + closed_pnl + open_realized - used
    return {"used": used, "free": max(0.0, free), "equity": settings.START_CAPITAL + closed_pnl}


def perf_summary(stats: dict) -> dict:
    """Tóm tắt ngắn để đưa vào prompt (kèm cỡ mẫu n để AI biết nhóm nào chưa đủ dữ liệu)."""
    bd = stats.get("breakdown") or {}

    def compact(groups: dict) -> dict:
        return {k: {"n": g["n"], "thang_pct": g["win_rate"], "R_tb": g["avg_r"]} for k, g in groups.items() if g["n"]}

    return {
        "so_lenh_da_dong": stats["trades"],
        "ti_le_thang_pct": stats["win_rate"],
        "tong_pnl_usdt": stats["total_pnl"],
        "profit_factor": stats["profit_factor"],
        "von_hien_tai": stats["equity"],
        "so_du_kha_dung": stats["free"],
        "theo_khung": compact(bd.get("timeframe", {})),
        "theo_huong": compact(bd.get("side", {})),
        "theo_confidence": compact(bd.get("confidence", {})),
        "R_trung_binh_moi_lenh": (bd.get("all") or {}).get("avg_r"),
    }
