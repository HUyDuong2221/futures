"""Tính số tiền ký quỹ mỗi lệnh.

- fixed: ký quỹ cố định = MARGIN_PER_TRADE.
- risk : số tiền mất nếu dính SL = vốn hiện tại × risk_pct (AI đề xuất, ≤ MAX_RISK_PCT).
         giá trị vị thế = tiền rủi ro / (khoảng cách tới SL + phí 2 chiều)
         ký quỹ = giá trị vị thế / đòn bẩy, tối đa MARGIN_PER_TRADE và số dư khả dụng.
         Nếu ký quỹ vượt mức tối đa, tăng đòn bẩy (trong giới hạn an toàn) hoặc thu nhỏ vị thế.
"""
import math

from ..config import settings


def default_risk_pct(confidence: int) -> float:
    m = settings.MAX_RISK_PCT
    if confidence >= 70:
        return m
    if confidence >= 50:
        return round(m * 0.6, 2)
    return round(m * 0.3, 2)


def size_position(s: dict, equity: float, free: float) -> dict:
    fee = settings.FEE_RATE
    mid = (s["entry_low"] + s["entry_high"]) / 2
    sl = s.get("init_sl") or s["sl"]
    dist = abs(mid - sl) / mid
    loss_per_notional = dist + 2 * fee

    if settings.SIZING_MODE == "fixed":
        margin = settings.MARGIN_PER_TRADE
        lev = s["leverage"]
    else:
        risk_pct = s.get("risk_pct") or default_risk_pct(s.get("confidence") or 50)
        risk_pct = max(0.1, min(float(risk_pct), settings.MAX_RISK_PCT))
        notional = equity * risk_pct / 100 / loss_per_notional
        lev = s["leverage"]
        lev_cap = max(1, min(settings.MAX_LEVERAGE, int(0.5 / dist) if dist > 0 else 1))
        cap = max(0.0, min(settings.MARGIN_PER_TRADE, free if free > 0 else settings.MARGIN_PER_TRADE))
        margin = notional / lev
        if cap > 0 and margin > cap:
            lev = min(max(lev, math.ceil(notional / cap)), lev_cap)
            margin = notional / lev
            if margin > cap:  # vẫn vượt -> thu nhỏ vị thế (rủi ro thực tế thấp hơn đề xuất)
                margin = cap
    margin = round(max(margin, 0.5), 2)
    risk_usdt = margin * lev * loss_per_notional
    s.update(
        margin=margin,
        leverage=int(lev),
        risk_usdt=round(risk_usdt, 2),
        risk_pct=round(risk_usdt / equity * 100, 2) if equity > 0 else None,
    )
    return s


def risk_of(s: dict) -> float:
    """USDT sẽ mất nếu lệnh dính SL. Lệnh đã chốt TP1 (SL về hoà vốn) coi như không còn rủi ro."""
    if s["status"] == "open":
        return 0.0 if s.get("tp1_hit") else (s.get("risk_usdt") or 0.0) * (s.get("remaining") or 1.0)
    return s.get("risk_usdt") or 0.0


def apply_risk_budget(s: dict, equity: float, others: list[dict]) -> str | None:
    """Giữ tổng rủi ro danh mục trong giới hạn. `others` = các lệnh đang mở + đang chờ được tính.
    Trả None nếu chấp nhận (có thể đã thu nhỏ lệnh `s`), hoặc chuỗi lý do nếu phải loại."""
    same = sum(1 for o in others if o["side"] == s["side"] and (o["status"] == "pending" or not o.get("tp1_hit")))
    if same >= settings.MAX_SAME_SIDE:
        return f"đã có {same} lệnh {s['side'].upper()} (tối đa {settings.MAX_SAME_SIDE} lệnh cùng hướng)"
    cap = equity * settings.MAX_TOTAL_RISK_PCT / 100
    left = cap - sum(risk_of(o) for o in others)
    risk = s.get("risk_usdt") or 0.0
    if risk <= left or risk <= 0:
        return None
    if left < 0.25 * risk:  # ngân sách còn lại quá nhỏ, vào lệnh teo tóp không đáng
        return f"tổng rủi ro đã gần chạm trần {settings.MAX_TOTAL_RISK_PCT:g}% vốn (còn {max(left, 0):.2f} USDT)"
    ratio = left / risk
    new_margin = round(max(s["margin"] * ratio, 0.5), 2)
    ratio = new_margin / s["margin"]
    s.update(
        margin=new_margin,
        risk_usdt=round(risk * ratio, 2),
        risk_pct=round(risk * ratio / equity * 100, 2) if equity > 0 else None,
    )
    return None
