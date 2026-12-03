"""Trạng thái dùng chung trong bộ nhớ + phát dữ liệu tới trình duyệt qua WebSocket."""
import json
import logging

from .config import BARS

log = logging.getLogger("hub")
MAX_CANDLES = 600


class Hub:
    def __init__(self):
        self.clients = set()
        self.candles: dict[str, list] = {b: [] for b in BARS}  # [t_sec, o, h, l, c, vol]
        self.ticker: dict = {}
        self.market: dict = {}
        self.macro: dict | None = None
        self.ws_status = {"public": False, "business": False}
        self.pending: dict[str, dict] = {}  # tin nhắn chờ gửi (throttle)
        self.state_dirty = True

    @property
    def price(self) -> float | None:
        return self.ticker.get("last")

    def upsert_candle(self, bar: str, c: list):
        lst = self.candles[bar]
        if lst and lst[-1][0] == c[0]:
            lst[-1] = c
        elif not lst or c[0] > lst[-1][0]:
            lst.append(c)
            if len(lst) > MAX_CANDLES:
                del lst[: len(lst) - MAX_CANDLES]
        else:
            return
        self.pending[f"candle:{bar}"] = {"type": "candle", "bar": bar, "c": c}

    async def send_all(self, msg: dict):
        if not self.clients:
            return
        data = json.dumps(msg, separators=(",", ":"))
        for ws in list(self.clients):
            try:
                await ws.send_text(data)
            except Exception:
                self.clients.discard(ws)

    async def flush(self):
        if not self.pending:
            return
        msgs, self.pending = list(self.pending.values()), {}
        for m in msgs:
            await self.send_all(m)


hub = Hub()
