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
