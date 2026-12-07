"""Chức năng 2: phân tích kinh tế / chính trị ảnh hưởng tới BTC bằng Gemini."""
import time
from datetime import datetime, timezone

from ..schemas import MacroOut
from .gemini import generate_json

SYSTEM = (
    "Bạn là chuyên gia phân tích kinh tế vĩ mô và thị trường tiền mã hoá. "
    "Nhiệm vụ: đánh giá tác động của tin tức kinh tế, chính trị, chính sách tiền tệ, quy định pháp lý "
    "và dòng tiền tổ chức lên giá Bitcoin trong 1–7 ngày tới. "
    "Chỉ dựa trên dữ liệu được cung cấp, không bịa thêm sự kiện. Nếu tin tức ít hoặc mâu thuẫn, nói rõ và giữ điểm gần 50. "
    "Viết bằng tiếng Việt, ngắn gọn, khách quan."
)


def _fmt_ts(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M") if ts else "?"


def build_prompt(headlines: list[dict], market: dict) -> str:
    lines = "\n".join(
        f"{i + 1}. [{_fmt_ts(h['ts'])} UTC] ({h['source']}) {h['title']}" for i, h in enumerate(headlines)
    ) or "(không lấy được tin tức)"
    return f"""Thời điểm hiện tại (UTC): {_fmt_ts(time.time())}

Dữ liệu thị trường BTC perpetual (OKX):
- Giá: {market.get('price')}
- Thay đổi 24h: {market.get('change24h')}%
- Funding rate 8h: {market.get('funding')}
- Tỉ lệ tài khoản Long/Short: {market.get('ls_ratio')}

Tin tức gần đây (mới nhất trước):
{lines}

Hãy trả về JSON đúng dạng sau:
{{
  "score": <số nguyên 0-100; 0 = giảm rất mạnh, 50 = trung lập, 100 = tăng rất mạnh>,
  "bias": "bullish" | "bearish" | "neutral",
  "summary": "<2-3 câu tóm tắt nhận định>",
  "factors": [
    {{"name": "<tên yếu tố, vd: Fed & lãi suất>", "note": "<1 câu, dẫn tin cụ thể>", "direction": "up" | "down", "weight": "strong" | "medium" | "weak"}}
  ]
}}
Liệt kê 4–7 yếu tố quan trọng nhất (chính sách Fed/lãi suất, lạm phát, đồng USD, dòng tiền ETF/tổ chức, quy định, địa chính trị/thương mại, sự kiện sàn/on-chain...). "direction" là tác động lên giá BTC."""


async def analyze_macro(headlines: list[dict], market: dict) -> dict:
    raw = await generate_json(build_prompt(headlines, market), system=SYSTEM, kind="macro")
    m = MacroOut.model_validate(raw)
    return {
        "created_at": int(time.time()),
        "score": m.score,
        "bias": m.bias,
        "summary": m.summary,
        "factors": [f.model_dump() for f in m.factors[:8]],
        "headlines": headlines[:12],
        "source": "gemini",
    }


def neutral_macro(headlines: list[dict], reason: str) -> dict:
    return {
        "created_at": int(time.time()),
        "score": 50,
        "bias": "neutral",
        "summary": reason,
        "factors": [],
        "headlines": headlines[:12],
        "source": "none",
    }
