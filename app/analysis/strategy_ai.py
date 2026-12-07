"""Chức năng 3: kết hợp nhận định vĩ mô + phân tích nến nhiều khung để tạo chiến thuật futures."""
import json
import logging
import time
from datetime import datetime, timezone

from pydantic import ValidationError

from ..config import BARS, settings
from ..schemas import StrategyIn
from .gemini import generate_json
from .indicators import atr as calc_atr
from .indicators import closed_candles, summarize

log = logging.getLogger("strategy")
DEFAULT_VALID_H = {"5m": 2, "15m": 6, "1H": 24, "4H": 72, "1D": 168}
RECENT_N = {"5m": 12, "15m": 12, "1H": 12, "4H": 10, "1D": 10}

SYSTEM = (
    "Bạn là trader futures BTC chuyên nghiệp, đặt quản trị rủi ro lên hàng đầu. "
    "Bạn kết hợp nhận định vĩ mô với phân tích kỹ thuật đa khung thời gian (xu hướng, EMA, RSI, MACD, ATR, "
    "hỗ trợ/kháng cự từ đỉnh đáy gần nhất) để đề xuất kế hoạch giao dịch cụ thể, có điểm vào, chốt lời, cắt lỗ. "
    "Không giao dịch khi tín hiệu mâu thuẫn. Viết lý do bằng tiếng Việt, ngắn gọn."
)


def build_context(candles: dict[str, list], price: float) -> dict:
    ctx = {}
    for bar in BARS:
        allc = candles.get(bar) or []
        cs = closed_candles(allc, bar)  # chỉ báo tính trên nến ĐÃ ĐÓNG
        s = summarize(cs)
        if not s:
            continue
        if len(allc) > len(cs):  # nến đang chạy: cho AI biết riêng, không đưa vào chỉ báo
            f = allc[-1]
            s["forming"] = [round(f[1], 1), round(f[2], 1), round(f[3], 1), round(f[4], 1)]
        s["recent_ohlc"] = [
            [datetime.fromtimestamp(c[0], timezone.utc).strftime("%m-%d %H:%M"), round(c[1], 1), round(c[2], 1), round(c[3], 1), round(c[4], 1)]
            for c in cs[-RECENT_N[bar]:]
        ]
        ctx[bar] = s
    return ctx


def build_prompt(ctx: dict, price: float, macro: dict | None, open_positions: list[dict], perf: dict,
                 pending: list[dict] | None = None) -> str:
    macro_txt = "Chưa có nhận định vĩ mô."
    if macro and macro.get("source") == "gemini":
        macro_txt = json.dumps(
            {"score": macro["score"], "bias": macro["bias"], "summary": macro["summary"], "factors": macro["factors"]},
            ensure_ascii=False,
        )
    pos_txt = json.dumps(
        [{"side": p["side"], "timeframe": p["timeframe"], "entry": p["entry_price"], "sl": p["sl"], "tp1": p["tp1"], "tp2": p["tp2"]} for p in open_positions],
        ensure_ascii=False,
    ) if open_positions else "Không có"
    pend_txt = json.dumps(
        [{"side": p["side"], "timeframe": p["timeframe"], "entry_low": p["entry_low"], "entry_high": p["entry_high"],
          "sl": p["sl"], "tp1": p["tp1"]} for p in (pending or [])],
        ensure_ascii=False,
    ) if pending else "Không có"
    mode_txt = ""
    if settings.SIZING_MODE == "risk":
        mode_txt += (
            "\n## QUẢN LÝ VỐN THEO RỦI RO\n"
            f"Vốn hiện tại: {perf.get('von_hien_tai')} USDT. Rủi ro tối đa mỗi lệnh: {settings.MAX_RISK_PCT}% vốn.\n"
            f"Với mỗi chiến thuật, đề xuất risk_pct (0.1–{settings.MAX_RISK_PCT}) = % vốn chấp nhận mất nếu dính stop_loss. "
            "Dùng mức cao khi độ tin cậy cao, thuận xu hướng khung lớn và vĩ mô; mức thấp cho lệnh ngược xu hướng, scalp khung nhỏ "
            "hoặc khi đã có nhiều vị thế mở. Hệ thống sẽ tự tính số tiền ký quỹ từ risk_pct, khoảng cách tới stop_loss và đòn bẩy.\n"
        )
    if settings.ENTRY_MODE == "market":
        mode_txt += (
            "\n## CHẾ ĐỘ VÀO LỆNH: MARKET\n"
            f"Mọi lệnh sẽ được vào NGAY theo giá hiện tại ({price}). Luôn đặt entry_type = \"market\", "
            "entry_low = entry_high = giá hiện tại, và tính stop_loss / take_profit từ giá hiện tại. "
            "Chỉ đề xuất ở khung nào thực sự hợp lý để vào ngay bây giờ; khung nào không có thì ghi no_trade kèm lý do.\n"
        )
    return f"""Thời điểm (UTC): {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M')}
Cặp: {settings.INST_ID} — giá hiện tại: {price}

## Nhận định vĩ mô (0 = rất tiêu cực, 100 = rất tích cực)
{macro_txt}

## Phân tích kỹ thuật theo khung. Chỉ báo và recent_ohlc ([thời gian UTC, open, high, low, close], cũ -> mới) tính trên nến ĐÃ ĐÓNG;
## "forming" = [open, high, low, close] của nến đang chạy (chưa đóng), "last" = giá đóng cửa nến đã đóng gần nhất
{json.dumps(ctx, ensure_ascii=False)}

## Vị thế giả lập đang mở
{pos_txt}

## Lệnh chờ khớp hiện có (sẽ được giữ nếu bạn đề xuất lại kèo tương tự cùng khung; kèo mới cùng khung sẽ thay thế)
{pend_txt}

## Hiệu suất các khuyến nghị trước (R = lời/lỗ chia số tiền rủi ro của lệnh; n = số lệnh đã đóng)
{json.dumps(perf, ensure_ascii=False)}
Cách dùng: chỉ rút kết luận ở nhóm có n >= 10. Nhóm (khung/hướng/mức confidence) có n >= 10 và R_tb < 0 thì hạ risk_pct, hạ confidence
hoặc không vào; nhóm n < 10 là mẫu nhỏ — không coi là bằng chứng.
{mode_txt}
Yêu cầu:
- Đánh giá ĐỘC LẬP từng khung 5m, 15m, 1H, 4H, 1D. Mỗi khung tối đa 1 lệnh. Được phép vào nhiều lệnh ở các khung khác nhau
  cùng lúc (kể cả cùng hướng) nếu mỗi khung có setup riêng rõ ràng — chú ý tổng rủi ro khi nhiều lệnh cùng hướng.
- Khung nào ĐÃ có vị thế đang mở thì không đề xuất lệnh mới cho khung đó (decision = "holding").
- Với MỖI khung trong 5 khung, ghi 1 dòng vào "decisions": action "trade" (có đề xuất lệnh), "no_trade" (không vào) hoặc
  "holding" (đang giữ lệnh khung này), kèm "reason" 1 câu cụ thể (vd: "RSI 25 quá bán, giá sát hỗ trợ 55,800 — short lúc này R:R kém").
- entry_type:
  * "market" = vào ngay theo giá hiện tại. Dùng khi giá hiện tại đã ở vị trí vào lệnh hợp lý (đang theo xu hướng, chưa quá xa EMA20, R:R vẫn tốt). Khi đó entry_low = entry_high = giá hiện tại.
  * "limit" = chờ giá chạm vùng. Chỉ dùng khi vùng vào cách giá hiện tại tối đa ~1 ATR của khung đó, đủ khả năng khớp trong valid_hours.
  * Không đặt toàn bộ đề xuất là limit chờ hồi nếu xu hướng đang mạnh — giá có thể chạy luôn mà không hồi.
- Vùng vào lệnh (entry_low..entry_high) rộng không quá 0.6% giá (khung lớn được nới tới 0.4 ATR), nằm trong phạm vi ±5% giá hiện tại.
- valid_hours: thời gian chờ khớp hợp lý theo khung (5m: 1–2h, 15m: 2–6h, 1H: 6–24h, 4H: 24–72h).
- Long: stop_loss < entry_low < entry_high < take_profit_1 <= take_profit_2. Short: ngược lại.
- Cắt lỗ đặt theo cấu trúc giá/ATR, cách giá vào tối thiểu {settings.MIN_SL_ATR:g} ATR của khung đó; tỉ lệ R:R tới take_profit_1 tối thiểu {settings.MIN_RR:g}.
  Đề xuất không đạt sẽ bị hệ thống loại.
- Giới hạn danh mục (hệ thống tự thu nhỏ/loại lệnh vượt mức): tổng rủi ro các lệnh mở + chờ tối đa {settings.MAX_TOTAL_RISK_PCT:g}% vốn,
  tối đa {settings.MAX_SAME_SIDE} lệnh cùng hướng. Đã có nhiều lệnh cùng hướng thì ưu tiên khung có setup tốt nhất, bỏ các khung còn lại.
- Đòn bẩy 1–{settings.MAX_LEVERAGE}, sao cho nếu dính cắt lỗ thì lỗ không quá 30% ký quỹ.
- Lệnh ngược xu hướng khung lớn hoặc ngược vĩ mô phải có confidence thấp (<50).

Trả về JSON đúng dạng:
{{
  "market_view": "<2-3 câu nhận định tổng hợp vĩ mô + kỹ thuật>",
  "decisions": [
    {{"timeframe": "5m|15m|1H|4H|1D", "action": "trade|no_trade|holding", "reason": "<1 câu>"}}
  ],
  "strategies": [
    {{"name": "<vd: Scalp 15m>", "timeframe": "5m|15m|1H|4H|1D", "side": "long|short", "entry_type": "market|limit",
      "entry_low": 0, "entry_high": 0, "take_profit_1": 0, "take_profit_2": 0, "stop_loss": 0,
      "leverage": 5, "confidence": 0, "risk_pct": 1.0, "valid_hours": 6, "reasons": ["<lý do 1>", "<lý do 2>"]}}
  ]
}}"""


def sanitize(s: StrategyIn, price: float, atr: float | None = None) -> tuple[dict | None, str]:
    """Kiểm tra logic giá và giới hạn rủi ro. Trả (chiến thuật, "") hoặc (None, lý do bị loại).
    atr = ATR(14) tuyệt đối của khung thời gian đề xuất (nếu có) để kiểm tra độ rộng vùng vào / khoảng cắt lỗ."""
    if settings.ENTRY_MODE == "market":
        s.entry_type = "market"
    if s.entry_type == "market":
        lo, hi = price * 0.9995, price * 1.0005  # khớp ngay ở tick kế tiếp
    else:
        lo, hi = sorted([s.entry_low, s.entry_high])
    mid = (lo + hi) / 2
    atr_pct = atr / price if atr else 0.0
    if mid <= 0:
        return None, "vùng vào không hợp lệ"
    if s.entry_type != "market":
        max_dist = max(0.05, 1.5 * atr_pct)  # ±5% giá, nới theo ATR cho khung lớn
        if abs(mid - price) / price > max_dist:
            return None, f"vùng vào {lo:,.0f}–{hi:,.0f} cách giá hiện tại quá {max_dist * 100:.1f}%"
        max_width = max(0.006, 0.4 * atr_pct)  # 0.6% giá, nới theo ATR cho khung lớn
        if (hi - lo) / mid > max_width:
            return None, f"vùng vào rộng quá {max_width * 100:.1f}%"
    sl, tp1, tp2 = s.stop_loss, s.take_profit_1, s.take_profit_2
    if s.side == "long":
        if not (sl < lo and tp1 > hi):
            return None, f"sai logic giá Long (SL {sl:,.0f} phải < vùng vào < TP1 {tp1:,.0f})"
        tp2 = max(tp1, tp2)
    else:
        if not (sl > hi and tp1 < lo):
            return None, f"sai logic giá Short (TP1 {tp1:,.0f} phải < vùng vào < SL {sl:,.0f})"
        tp2 = min(tp1, tp2)
    risk = abs(mid - sl) / mid
    if risk < 0.0008:
        return None, "cắt lỗ quá sát giá vào (< 0.08%)"
    if atr and abs(mid - sl) < settings.MIN_SL_ATR * atr:
        return None, f"cắt lỗ quá sát: {abs(mid - sl):,.0f} < {settings.MIN_SL_ATR:g} ATR ({settings.MIN_SL_ATR * atr:,.0f}) — dễ bị quét bởi nhiễu giá"
    rr = abs(tp1 - mid) / abs(mid - sl)
    if rr < settings.MIN_RR - 1e-9:
        return None, f"R:R tới TP1 chỉ {rr:.2f} (< {settings.MIN_RR:g})"
    lev = max(1, min(int(s.leverage), settings.MAX_LEVERAGE, int(0.5 / risk) or 1))
    vh = s.valid_hours or DEFAULT_VALID_H[s.timeframe]
    vh = max(0.5, min(vh, 24 * 14))
    return {
        "name": s.name[:60],
        "timeframe": s.timeframe,
        "side": s.side,
        "entry_type": s.entry_type,
        "entry_low": round(lo, 1),
        "entry_high": round(hi, 1),
        "tp1": round(tp1, 1),
        "tp2": round(tp2, 1),
        "sl": round(sl, 1),
        "leverage": lev,
        "confidence": max(0, min(100, s.confidence)),
        "risk_pct": s.risk_pct,
        "valid_until": int(time.time() + vh * 3600),
        "reasons": [str(r)[:200] for r in s.reasons[:5]],
    }, ""


def _parse_decisions(raw_list) -> dict[str, dict]:
    out = {}
    for d in raw_list or []:
        if not isinstance(d, dict):
            continue
        tf = {"5m": "5m", "15m": "15m", "1h": "1H", "4h": "4H", "1d": "1D"}.get(str(d.get("timeframe", "")).strip().lower())
        if tf:
            act = str(d.get("action", "no_trade")).strip().lower()
            out[tf] = {"action": act if act in ("trade", "no_trade", "holding") else "no_trade",
                       "reason": str(d.get("reason", ""))[:300]}
    return out


async def ai_strategies(candles, price, macro, open_positions, perf, pending=None):
    """Trả (market_view, chiến thuật hợp lệ, danh sách bị loại [{timeframe, side, reason}], quyết định theo khung)."""
    ctx = build_context(candles, price)
    raw = await generate_json(build_prompt(ctx, price, macro, open_positions, perf, pending), system=SYSTEM, temperature=0.4, kind="strategy")
    view = str(raw.get("market_view", ""))[:600]
    decisions = _parse_decisions(raw.get("decisions"))
    out, rejected = [], []
    for item in raw.get("strategies", []) or []:
        tf = str((item or {}).get("timeframe", "?")) if isinstance(item, dict) else "?"
        try:
            st = StrategyIn.model_validate(item)
            tf = st.timeframe
            s, why = sanitize(st, price, calc_atr(closed_candles(candles.get(tf) or [], tf)))
        except (ValidationError, TypeError, ValueError) as e:
            log.warning("Chiến thuật AI sai định dạng: %s", e)
            s, why = None, "AI trả sai định dạng dữ liệu"
        if s:
            if any(o["timeframe"] == s["timeframe"] for o in out):
                rejected.append({"timeframe": tf, "side": s["side"], "reason": "trùng khung với đề xuất khác trong cùng lượt"})
            else:
                out.append(s)
        else:
            side = (item or {}).get("side") if isinstance(item, dict) else None
            rejected.append({"timeframe": tf, "side": side, "reason": why})
    return view, out, rejected, decisions


# ---------------- Bộ quy tắc dự phòng (khi không có Gemini hoặc Gemini lỗi) ----------------
def rule_strategies(candles, price, macro) -> tuple[str, list[dict], dict]:
    mscore = (macro or {}).get("score", 50) if (macro or {}).get("source") == "gemini" else 50
    out, views, decisions = [], [], {}
    for tf, label in (("5m", "Scalp 5m"), ("15m", "Scalp 15m"), ("1H", "Intraday 1H"), ("4H", "Swing 4H"), ("1D", "Swing 1D")):
        s = summarize(closed_candles(candles.get(tf) or [], tf))
        if not s or not s["atr14"]:
            decisions[tf] = {"action": "no_trade", "reason": "chưa đủ dữ liệu nến"}
            continue
        a, e20, e50 = s["atr14"], s["ema20"], s["ema50"]
        up = e20 > e50
        views.append(f"{tf}: xu hướng {s['trend']}, RSI {s['rsi14']}")
        if s["trend"] == "đi ngang/không rõ":
            decisions[tf] = {"action": "no_trade", "reason": f"xu hướng đi ngang/không rõ (giá kẹp giữa EMA20/EMA50), RSI {s['rsi14']}"}
            continue
        side = "long" if up else "short"
        if side == "long":
            mid = min(price, e20)
            lo, hi = mid - 0.2 * a, mid + 0.2 * a
            sl = lo - 1.0 * a
            risk = mid - sl
            tp1, tp2 = mid + 1.5 * risk, mid + 2.5 * risk
        else:
            mid = max(price, e20)
            lo, hi = mid - 0.2 * a, mid + 0.2 * a
            sl = hi + 1.0 * a
            risk = sl - mid
            tp1, tp2 = mid - 1.5 * risk, mid - 2.5 * risk
        conf = 50
        conf += 10 if (side == "long" and mscore >= 60) or (side == "short" and mscore <= 40) else 0
        conf -= 15 if (side == "long" and mscore <= 40) or (side == "short" and mscore >= 60) else 0
        rsi_v = s["rsi14"] or 50
        conf -= 10 if (side == "long" and rsi_v > 72) or (side == "short" and rsi_v < 28) else 0
        lev = max(1, min(settings.MAX_LEVERAGE, int(0.25 / (risk / mid))))
        st = StrategyIn(
            name=label, timeframe=tf, side=side, entry_type="market" if lo <= price <= hi else "limit",
            entry_low=lo, entry_high=hi,
            take_profit_1=tp1, take_profit_2=tp2, stop_loss=sl, leverage=lev, confidence=conf,
            reasons=[
                f"EMA20 {'trên' if up else 'dưới'} EMA50, xu hướng {s['trend']}",
                f"Vào quanh EMA20 ± 0.2 ATR, cắt lỗ 1 ATR (ATR={a:.0f})",
                f"RSI(14) = {rsi_v}",
            ],
        )
        r, why = sanitize(st, price, a)
        if r:
            out.append(r)
            decisions[tf] = {"action": "trade", "reason": f"xu hướng {s['trend']}, EMA20 {'trên' if up else 'dưới'} EMA50"}
        else:
            decisions[tf] = {"action": "no_trade", "reason": f"setup không hợp lệ: {why}"}
    view = "Chế độ quy tắc kỹ thuật (không dùng AI). " + "; ".join(views)
    return view, out, decisions
