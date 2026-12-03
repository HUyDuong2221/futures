"""Chức năng 4: giả lập việc làm theo chiến thuật AI theo giá realtime (paper trading).

Quy tắc:
- pending: chờ giá chạm vùng vào lệnh; hết hạn valid_until thì huỷ.
- open: chạm TP1 -> chốt 50% và dời SL về giá vào (hoà vốn); chạm TP2 -> chốt phần còn lại;
  chạm SL -> đóng hết; chạm giá thanh lý -> mất ký quỹ còn lại; giữ quá lâu -> đóng theo giá thị trường.
- Phí giao dịch tính trên giá trị danh nghĩa mỗi lần vào/ra.
"""
import logging
import time

from ..config import settings

log = logging.getLogger("paper")
MMR = 0.004  # tỉ lệ ký quỹ duy trì ước tính
MAX_HOLD_S = {"5m": 4 * 3600, "15m": 12 * 3600, "1H": 2 * 86400, "4H": 6 * 86400, "1D": 21 * 86400}


class PaperEngine:
    def __init__(self, db, free_balance_fn=None):
        self.db = db
        self.free_balance_fn = free_balance_fn  # trả về số dư khả dụng (USDT)
        self.last_price: float | None = None
        self.active: list[dict] = []
        self.reload()

    def reload(self):
        self.active = self.db.active_strategies()

    def open_positions(self) -> list[dict]:
        return [s for s in self.active if s["status"] == "open"]

    @staticmethod
    def unrealized(s: dict, price: float) -> float:
        if s["status"] != "open" or not s.get("entry_price"):
            return 0.0
        d = 1 if s["side"] == "long" else -1
        notional = s["margin"] * s["leverage"]
        return notional * s["remaining"] * (price - s["entry_price"]) / s["entry_price"] * d

    def _save(self, s):
        self.db.update_strategy(s)

    def _close_part(self, s, fraction: float, price: float):
        d = 1 if s["side"] == "long" else -1
        notional = s["margin"] * s["leverage"]
        gross = notional * fraction * (price - s["entry_price"]) / s["entry_price"] * d
        fee = notional * fraction * (price / s["entry_price"]) * settings.FEE_RATE
        s["realized"] += gross - fee
        s["fees"] += fee
        s["remaining"] = max(0.0, round(s["remaining"] - fraction, 6))

    def _finish(self, s, price, result, now):
        s.update(status="closed", closed_at=now, exit_price=price, result=result)
        self._save(s)
        log.info("Đóng lệnh #%s %s %s: %s PnL=%.2f", s["id"], s["name"], s["side"], result, s["realized"])

    def on_price(self, price: float) -> bool:
        now = int(time.time())
        prev, self.last_price = self.last_price, price
        changed = False
        for s in self.active:
            if s["status"] == "pending":
                if now > s["valid_until"]:
                    s.update(status="expired", closed_at=now, result="EXPIRED")
                    self._save(s)
                    changed = True
                    continue
                lo, hi = s["entry_low"], s["entry_high"]
                inside = lo <= price <= hi
                crossed = prev is not None and min(prev, price) <= hi and max(prev, price) >= lo
                if inside or crossed:
                    # giống tài khoản thật: chỉ vào lệnh khi còn đủ số dư khả dụng
                    if self.free_balance_fn:
                        free = self.free_balance_fn()
                        if free < 1:
                            continue  # không đủ tiền -> tiếp tục chờ (hoặc hết hạn)
                        if s["margin"] > free:
                            ratio = free / s["margin"]
                            s["margin"] = round(free, 2)
                            for k in ("risk_usdt", "risk_pct"):
                                if s.get(k):
                                    s[k] = round(s[k] * ratio, 2)
                    fill = min(max(price, lo), hi)
                    fee = s["margin"] * s["leverage"] * settings.FEE_RATE
                    s.update(status="open", entry_price=fill, opened_at=now, remaining=1.0, realized=-fee, fees=fee)
                    self._save(s)
                    log.info("Khớp lệnh #%s %s %s @ %.1f", s["id"], s["name"], s["side"], fill)
                    changed = True
            elif s["status"] == "open":
                changed |= self._manage(s, price, now)
        self.active = [s for s in self.active if s["status"] in ("pending", "open")]
        return changed

    def _manage(self, s, price, now) -> bool:
        long = s["side"] == "long"
        e, lev = s["entry_price"], s["leverage"]
        liq = e * (1 - 1 / lev + MMR) if long else e * (1 + 1 / lev - MMR)
        if (long and price <= liq) or (not long and price >= liq):
            s["realized"] -= s["margin"] * s["remaining"]
            s["remaining"] = 0.0
            self._finish(s, price, "LIQ", now)
            return True
        if (long and price <= s["sl"]) or (not long and price >= s["sl"]):
            self._close_part(s, s["remaining"], price)
            self._finish(s, price, "BE" if s["tp1_hit"] else "SL", now)
            return True
        changed = False
        if not s["tp1_hit"] and ((long and price >= s["tp1"]) or (not long and price <= s["tp1"])):
            self._close_part(s, 0.5, price)
            s["tp1_hit"] = 1
            s["sl"] = e  # dời SL về hoà vốn
            self._save(s)
            changed = True
        if s["tp1_hit"] and ((long and price >= s["tp2"]) or (not long and price <= s["tp2"])):
            self._close_part(s, s["remaining"], price)
            self._finish(s, price, "TP2", now)
            return True
        if now - (s["opened_at"] or now) > MAX_HOLD_S.get(s["timeframe"], 86400):
            self._close_part(s, s["remaining"], price)
            self._finish(s, price, "TIMEOUT", now)
            return True
        return changed
