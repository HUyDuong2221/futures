"""Chỉ báo kỹ thuật viết thuần Python (không cần pandas)."""
import time

from ..config import BAR_SECS


def closed_candles(candles: list[list], bar: str, now: float | None = None) -> list[list]:
    """Bỏ nến đang chạy dở (chưa hết giờ) để chỉ báo không "repaint" giữa các lần chạy."""
    if not candles:
        return candles
    now = time.time() if now is None else now
    return candles if candles[-1][0] + BAR_SECS[bar] <= now else candles[:-1]


def ema(vals: list[float], n: int) -> list[float]:
    k = 2 / (n + 1)
    out, e = [], None
    for v in vals:
        e = v if e is None else v * k + e * (1 - k)
        out.append(e)
    return out


def rsi(closes: list[float], n: int = 14) -> float | None:
    if len(closes) < n + 1:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
    return 100.0 if al == 0 else 100 - 100 / (1 + ag / al)


def atr(candles: list[list], n: int = 14) -> float | None:
    if len(candles) < n + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        _, _, h, l, _, _ = candles[i]
        pc = candles[i - 1][4]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def macd_hist(closes: list[float]) -> float | None:
    if len(closes) < 35:
        return None
    line = [a - b for a, b in zip(ema(closes, 12), ema(closes, 26))]
    signal = ema(line, 9)
    return line[-1] - signal[-1]


def summarize(candles: list[list]) -> dict:
    """Tóm tắt trạng thái kỹ thuật của 1 khung thời gian."""
    if len(candles) < 30:
        return {}
    closes = [c[4] for c in candles]
    last = closes[-1]
    e20, e50 = ema(closes, 20)[-1], ema(closes, 50)[-1]
    e200 = ema(closes, 200)[-1] if len(closes) >= 200 else None
    a = atr(candles)
    recent = candles[-20:]
    vols = [c[5] for c in candles[-21:-1]]
    if last > e20 > e50:
        trend = "tăng"
    elif last < e20 < e50:
        trend = "giảm"
    else:
        trend = "đi ngang/không rõ"
    r = lambda v, d=1: None if v is None else round(v, d)
    return {
        "last": r(last),
        "ema20": r(e20),
        "ema50": r(e50),
        "ema200": r(e200),
        "rsi14": r(rsi(closes), 1),
        "macd_hist": r(macd_hist(closes), 2),
        "atr14": r(a),
        "atr_pct": r(a / last * 100 if a else None, 3),
        "swing_high_20": r(max(c[2] for c in recent)),
        "swing_low_20": r(min(c[3] for c in recent)),
        "change_20_pct": r((last - closes[-21]) / closes[-21] * 100, 2),
        "vol_vs_avg": r(candles[-1][5] / (sum(vols) / len(vols)) if vols and sum(vols) else None, 2),
        "trend": trend,
    }
