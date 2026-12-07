"""Chức năng 4: giả lập việc làm theo chiến thuật AI theo giá realtime (paper trading).

Quy tắc:
- pending: chờ giá chạm vùng vào lệnh; hết hạn valid_until thì huỷ.
- open: chạm TP1 -> chốt 50% và dời SL về giá vào (hoà vốn); chạm TP2 -> chốt phần còn lại;
  chạm SL -> đóng hết; chạm giá thanh lý -> mất ký quỹ còn lại; giữ quá lâu -> đóng theo giá thị trường.
- Phí giao dịch tính trên giá trị danh nghĩa mỗi lần vào/ra.
- Trượt giá (SLIPPAGE) áp dụng cho lệnh market, cắt lỗ, thanh lý và đóng do hết hạn giữ; TP khớp đúng mức limit.
- Funding: mỗi mốc 00:00/08:00/16:00 UTC, vị thế đang mở trả/nhận funding theo tỉ lệ đã quan sát ở chu kỳ trước.
- Khi mất dữ liệu giá (rớt kết nối/khởi động lại), `replay_gap` dò lại bằng nến 5m để không bỏ sót SL/TP/khớp lệnh;
  trong một nến luôn giả định điểm bất lợi xảy ra trước (thận trọng).
"""
import logging
import time

from ..config import settings

log = logging.getLogger("paper")
_quiet = logging.getLogger("paper.backtest")
_quiet.setLevel(logging.WARNING)
MMR = 0.004  # tỉ lệ ký quỹ duy trì ước tính
FUNDING_PERIOD = 8 * 3600
MAX_HOLD_S = {"5m": 4 * 3600, "15m": 12 * 3600, "1H": 2 * 86400, "4H": 6 * 86400, "1D": 21 * 86400}


class PaperEngine:
    def __init__(self, db, free_balance_fn=None, verbose: bool = True):
        self.db = db
        self.log = log if verbose else _quiet  # backtest chạy im lặng
        self.free_balance_fn = free_balance_fn  # trả về số dư khả dụng (USDT)
        self.last_price: float | None = None
        self.last_tick_ts: int | None = None  # lần cuối engine nhận được giá
        self._fund_slot: int | None = None
        self._fund_rate: float | None = None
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

    @staticmethod
    def _slip(price: float, buying: bool) -> float:
        """Giá thực khớp sau trượt giá: mua thì cao hơn, bán thì thấp hơn."""
        k = settings.SLIPPAGE
        return price * (1 + k) if buying else price * (1 - k)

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
        self.log.info("Đóng lệnh #%s %s %s: %s PnL=%.2f", s["id"], s["name"], s["side"], result, s["realized"])

    def on_price(self, price: float, now: float | None = None) -> bool:
        """`now` chỉ dùng cho backtest (thời gian mô phỏng); chạy thật để trống."""
        now = int(time.time() if now is None else now)
        prev, self.last_price = self.last_price, price
        self.last_tick_ts = now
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
                    changed |= self._fill(s, price, now)
            elif s["status"] == "open":
                changed |= self._manage(s, price, now)
        self.active = [s for s in self.active if s["status"] in ("pending", "open")]
        return changed

    def _fill(self, s, price: float, now: int, replay: bool = False) -> bool:
        """Khớp lệnh chờ. Trả True nếu đã vào lệnh."""
        lo, hi = s["entry_low"], s["entry_high"]
        long = s["side"] == "long"
        # giống tài khoản thật: chỉ vào lệnh khi còn đủ số dư khả dụng
        if self.free_balance_fn:
            free = self.free_balance_fn()
            if free < 1:
                return False  # không đủ tiền -> tiếp tục chờ (hoặc hết hạn)
            if s["margin"] > free:
                ratio = free / s["margin"]
                s["margin"] = round(free, 2)
                for k in ("risk_usdt", "risk_pct"):
                    if s.get(k):
                        s[k] = round(s[k] * ratio, 2)
        if s.get("entry_type") == "market":
            fill = self._slip(price, buying=long)  # market: ăn trượt giá
        else:
            fill = min(max(price, lo), hi)  # limit: khớp trong vùng, không trượt giá
        fee = s["margin"] * s["leverage"] * settings.FEE_RATE
        s.update(status="open", entry_price=fill, opened_at=now, remaining=1.0, realized=-fee, fees=fee, funding=0.0)
        self._save(s)
        self.log.info("Khớp lệnh #%s %s %s @ %.1f%s", s["id"], s["name"], s["side"], fill, " (dò lại nến)" if replay else "")
        return True

    def _manage(self, s, price, now, replay: bool = False) -> bool:
        """Quản lý lệnh đang mở tại mức giá `price`.
        replay=True: price là đỉnh/đáy của nến trong khoảng mất dữ liệu -> SL/thanh lý khớp tại đúng mức đặt."""
        long = s["side"] == "long"
        e, lev = s["entry_price"], s["leverage"]
        liq = e * (1 - 1 / lev + MMR) if long else e * (1 + 1 / lev - MMR)
        if (long and price <= liq) or (not long and price >= liq):
            s["realized"] -= s["margin"] * s["remaining"]
            s["remaining"] = 0.0
            self._finish(s, liq if replay else price, "LIQ", now)
            return True
        if (long and price <= s["sl"]) or (not long and price >= s["sl"]):
            # lệnh dừng là lệnh market khi bị kích hoạt: khớp ở giá thực tế (có thể xấu hơn SL) + trượt giá
            base = s["sl"] if replay else price
            fill = self._slip(base, buying=not long)
            self._close_part(s, s["remaining"], fill)
            self._finish(s, fill, "BE" if s["tp1_hit"] else "SL", now)
            return True
        changed = False
        # TP là lệnh limit: khớp đúng mức TP, không hưởng phần giá chạy quá
        if not s["tp1_hit"] and ((long and price >= s["tp1"]) or (not long and price <= s["tp1"])):
            self._close_part(s, 0.5, s["tp1"])
            s["tp1_hit"] = 1
            s["sl"] = e  # dời SL về hoà vốn
            self._save(s)
            changed = True
        if s["tp1_hit"] and ((long and price >= s["tp2"]) or (not long and price <= s["tp2"])):
            self._close_part(s, s["remaining"], s["tp2"])
            self._finish(s, s["tp2"], "TP2", now)
            return True
        if now - (s["opened_at"] or now) > MAX_HOLD_S.get(s["timeframe"], 86400):
            fill = self._slip(price, buying=not long)
            self._close_part(s, s["remaining"], fill)
            self._finish(s, fill, "TIMEOUT", now)
            return True
        return changed

    # ------------------------------------------------------------------ funding
    def funding_tick(self, rate: float | None, now: float | None = None) -> bool:
        """Gọi định kỳ cùng funding rate hiện tại. Khi sang mốc funding mới (00/08/16h UTC), tính funding cho các vị thế
        đang mở theo tỉ lệ quan sát được ở chu kỳ trước (tỉ lệ hiện tại đã là của kỳ kế tiếp)."""
        if rate is None:
            return False
        now = now or time.time()
        slot = int(now // FUNDING_PERIOD)
        changed = False
        if self._fund_slot is not None and slot > self._fund_slot and self._fund_rate is not None:
            settle_ts = slot * FUNDING_PERIOD
            for s in self.open_positions():
                if (s["opened_at"] or 0) >= settle_ts:
                    continue  # mở sau mốc tính funding
                notional = s["margin"] * s["leverage"] * s["remaining"]
                pay = notional * self._fund_rate * (1 if s["side"] == "long" else -1)  # rate>0: long trả, short nhận
                s["realized"] -= pay
                s["funding"] = (s.get("funding") or 0.0) + pay
                self._save(s)
                log.info("Funding #%s %s: %+.4f USDT (rate %.5f%%)", s["id"], s["side"], -pay, self._fund_rate * 100)
                changed = True
        self._fund_slot = slot
        self._fund_rate = rate
        return changed

    # ------------------------------------------------------------------ dò lại khoảng mất dữ liệu
    def replay_gap(self, candles_5m: list[list]) -> bool:
        """Dùng nến 5m để xử lý SL/TP/khớp lệnh có thể đã xảy ra trong lúc không nhận được giá."""
        if not self.last_tick_ts or not candles_5m or not self.active:
            return False
        now = int(time.time())
        start = self.last_tick_ts - self.last_tick_ts % 300
        gap = [c for c in candles_5m if c[0] >= start]
        if not gap:
            return False
        changed = False
        for s in list(self.active):
            born = s["opened_at"] if s["status"] == "open" else s["created_at"]
            long = s["side"] == "long"
            for c in gap:
                if s["status"] not in ("pending", "open"):
                    break
                t_end = min(c[0] + 300, now)
                if c[0] < (born or 0):
                    continue  # nến bắt đầu trước khi lệnh tồn tại: phần đầu nến không thuộc lệnh này
                _, _, hi, lo = c[0], c[1], c[2], c[3]
                if s["status"] == "pending":
                    if t_end > s["valid_until"]:
                        break  # on_price sẽ xử lý hết hạn
                    if lo <= s["entry_high"] and hi >= s["entry_low"]:
                        mid = min(max(c[4], s["entry_low"]), s["entry_high"])
                        # vừa khớp ở nến này: chưa xét SL/TP trong cùng nến (không biết thứ tự); opened_at = t_end
                        changed |= self._fill(s, mid, t_end, replay=True)
                    continue
                # đang mở: thử mức bất lợi trước, rồi mức có lợi
                for px in ((lo, hi) if long else (hi, lo)):
                    if s["status"] != "open":
                        break
                    changed |= self._manage(s, px, t_end, replay=True)
        self.active = [s for s in self.active if s["status"] in ("pending", "open")]
        if changed:
            log.info("Đã dò lại khoảng mất dữ liệu bằng nến 5m")
        return changed
