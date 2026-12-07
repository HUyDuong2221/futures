"""OKX REST API công khai (không cần key)."""
import asyncio

import httpx

from ..config import settings


class OkxRest:
    def __init__(self):
        self.client = httpx.AsyncClient(base_url=settings.OKX_REST_URL, timeout=15)

    async def close(self):
        await self.client.aclose()

    async def _get(self, path: str, params: dict) -> list:
        r = await self.client.get(path, params=params)
        r.raise_for_status()
        j = r.json()
        if str(j.get("code")) != "0":
            raise RuntimeError(f"OKX {path}: {j.get('msg')}")
        return j.get("data", [])

    async def candles(self, okx_bar: str, limit: int = 300) -> list:
        data = await self._get(
            "/api/v5/market/candles",
            {"instId": settings.INST_ID, "bar": okx_bar, "limit": limit},
        )
        out = [parse_candle(row) for row in data]
        out.sort(key=lambda c: c[0])
        return out

    async def history_candles(self, okx_bar: str, total: int) -> list:
        """Nến đã đóng, cũ -> mới. Phân trang ngược về quá khứ (tối đa 100 nến/lần gọi)."""
        rows, after = [], None
        while len(rows) < total:
            params = {"instId": settings.INST_ID, "bar": okx_bar, "limit": 100}
            if after:
                params["after"] = after
            for attempt in range(4):
                try:
                    data = await self._get("/api/v5/market/history-candles", params)
                    break
                except (RuntimeError, httpx.HTTPError):
                    if attempt == 3:
                        raise
                    await asyncio.sleep(1.5 * (attempt + 1))  # chạm giới hạn tần suất -> chờ rồi thử lại
            if not data:
                break
            rows += data
            after = data[-1][0]
            await asyncio.sleep(0.15)
        seen, out = set(), []
        for r in rows:
            c = parse_candle(r)
            if len(r) > 8 and str(r[8]) != "1":  # bỏ nến chưa đóng
                continue
            if c[0] not in seen:
                seen.add(c[0])
                out.append(c)
        out.sort(key=lambda c: c[0])
        return out[-total:]

    async def ticker(self) -> dict:
        data = await self._get("/api/v5/market/ticker", {"instId": settings.INST_ID})
        return parse_ticker(data[0]) if data else {}

    async def funding_rate(self) -> float | None:
        data = await self._get("/api/v5/public/funding-rate", {"instId": settings.INST_ID})
        return float(data[0]["fundingRate"]) if data else None

    async def open_interest(self) -> dict:
        data = await self._get(
            "/api/v5/public/open-interest", {"instType": "SWAP", "instId": settings.INST_ID}
        )
        if not data:
            return {}
        d = data[0]
        return {"oi_ccy": _f(d.get("oiCcy")), "oi_usd": _f(d.get("oiUsd"))}

    async def long_short_ratio(self) -> float | None:
        ccy = settings.INST_ID.split("-")[0]
        data = await self._get(
            "/api/v5/rubik/stat/contracts/long-short-account-ratio",
            {"ccy": ccy, "period": "5m"},
        )
        return float(data[0][1]) if data else None


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def parse_candle(row: list) -> list:
    # [ts, o, h, l, c, vol(contracts), volCcy(BTC), volCcyQuote, confirm]
    return [
        int(row[0]) // 1000,
        float(row[1]),
        float(row[2]),
        float(row[3]),
        float(row[4]),
        float(row[6]),
    ]


def parse_ticker(d: dict) -> dict:
    last = float(d["last"])
    open24 = _f(d.get("open24h"))
    return {
        "last": last,
        "open24h": open24,
        "high24h": _f(d.get("high24h")),
        "low24h": _f(d.get("low24h")),
        "vol24h": _f(d.get("volCcy24h")),
        "change24h": (last - open24) / open24 * 100 if open24 else None,
        "ts": int(d.get("ts", 0)) // 1000,
    }
