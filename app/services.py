"""Điều phối: dữ liệu OKX, lịch chạy AI, bộ giả lập lệnh, phát trạng thái."""
import asyncio
import logging
import time
import uuid

from . import backtest
from .analysis import macro_ai, news, strategy_ai
from .analysis import gemini
from .analysis.gemini import GeminiError
from .config import BARS, OKX_BAR, WS_CHANNEL_TO_BAR, settings
from .db import DB
from .hub import hub
from .okx.rest import OkxRest, parse_candle, parse_ticker
from .okx.ws import run_ws
from .paper.engine import PaperEngine
from .paper.sizing import apply_risk_budget, size_position
from .paper.stats import balances, compute_stats, perf_summary

log = logging.getLogger("services")

STRATEGY_COOLDOWN_S = 60
MACRO_COOLDOWN_S = 120


class Services:
    def __init__(self):
        self.db = DB(settings.DB_PATH)
        self._apply_saved_settings()
        self.rest = OkxRest()
        self.engine = PaperEngine(self.db, free_balance_fn=lambda: balances(self.db, self.engine)["free"])
        self.engine.last_tick_ts = self.db.get_settings().get("last_tick_ts")
        self.tasks: list[asyncio.Task] = []
        self.strat_lock = asyncio.Lock()
        self.macro_lock = asyncio.Lock()
        self.candles_ready = asyncio.Event()
        self.last_run = {"strategy": 0.0, "macro": 0.0}
        self._saved_tick_at = 0.0
        self._ai_usage = (0.0, {})
        gemini.recorder = self._record_ai_call
        self.backtest = self.db.get_settings().get("backtest")
        self.bt_meta = {"running": False, "progress": "", "error": None}
        self.bt_lock = asyncio.Lock()
        self.meta = {
            "strategy": {"running": False, "error": None, "rejected": 0},
            "macro": {"running": False, "error": None},
        }

    # ------------------------------------------------------------------ settings (người dùng nhập trên web)
    def _apply_saved_settings(self):
        saved = self.db.get_settings()
        if "capital" in saved:
            settings.START_CAPITAL = float(saved["capital"])
        if "margin" in saved:
            settings.MARGIN_PER_TRADE = float(saved["margin"])
        if "max_leverage" in saved:
            settings.MAX_LEVERAGE = int(saved["max_leverage"])
        if saved.get("sizing_mode") in ("fixed", "risk"):
            settings.SIZING_MODE = saved["sizing_mode"]
        if "max_risk_pct" in saved:
            settings.MAX_RISK_PCT = float(saved["max_risk_pct"])

    async def update_settings(self, capital: float, margin: float, max_leverage: int,
                              sizing_mode: str, max_risk_pct: float, reset: bool) -> dict:
        if margin > capital:
            return {"ok": False, "message": "Tiền mỗi lệnh không được lớn hơn vốn"}
        async with self.strat_lock:  # không đổi giữa lúc AI đang tạo chiến thuật
            settings.START_CAPITAL = capital
            settings.MARGIN_PER_TRADE = margin
            settings.MAX_LEVERAGE = max_leverage
            settings.SIZING_MODE = sizing_mode
            settings.MAX_RISK_PCT = max_risk_pct
            self.db.set_settings({
                "capital": capital, "margin": margin, "max_leverage": max_leverage,
                "sizing_mode": sizing_mode, "max_risk_pct": max_risk_pct,
            })
            if reset:
                self.db.reset_paper()
            else:
                # tính lại tiền cho các lệnh đang chờ (lệnh đã mở giữ nguyên như tài khoản thật)
                self.engine.reload()
                bal = balances(self.db, self.engine)
                for s in self.engine.active:
                    if s["status"] == "pending":
                        s["leverage"] = min(s["leverage"], max_leverage)
                        size_position(s, bal["equity"], bal["free"])
                        self.db.update_strategy(s)
            self.engine.reload()
        hub.state_dirty = True
        log.info("Cập nhật vốn=%s, mỗi lệnh=%s, đòn bẩy tối đa=%s, sizing=%s %s%%, reset=%s",
                 capital, margin, max_leverage, sizing_mode, max_risk_pct, reset)
        how = (f"rủi ro tối đa {max_risk_pct:g}%/lệnh, ký quỹ tối đa {margin:g} USDT"
               if sizing_mode == "risk" else f"{margin:g} USDT/lệnh")
        if reset:
            asyncio.create_task(self.run_strategies("reset"))
            return {"ok": True, "message": f"Đã đặt vốn {capital:g} USDT ({how}) và xoá lịch sử. AI đang phân tích lại…"}
        return {"ok": True, "message": f"Đã lưu: vốn {capital:g} USDT, {how}, đòn bẩy tối đa {max_leverage}x"}

    # ------------------------------------------------------------------ lifecycle
    async def start(self):
        hub.macro = self.db.latest_macro()
        spawn = lambda c: self.tasks.append(asyncio.create_task(c))
        spawn(self._bootstrap())
        spawn(run_ws(
            "public", settings.OKX_WS_PUBLIC,
            [{"channel": "tickers", "instId": settings.INST_ID}],
            self._on_public, on_status=lambda ok: self._set_ws("public", ok),
        ))
        spawn(run_ws(
            "business", settings.OKX_WS_BUSINESS,
            [{"channel": f"candle{OKX_BAR[b]}", "instId": settings.INST_ID} for b in BARS],
            self._on_business, on_status=lambda ok: self._set_ws("business", ok),
            on_connect=self._load_all_candles,
        ))
        spawn(self._flush_loop())
        spawn(self._market_loop())

    async def stop(self):
        for t in self.tasks:
            t.cancel()
        await self.rest.close()

    def _set_ws(self, name, ok):
        hub.ws_status[name] = ok
        hub.state_dirty = True

    async def _bootstrap(self):
        while True:
            if await self._load_all_candles():
                break
            await asyncio.sleep(10)
        self.tasks.append(asyncio.create_task(self._macro_loop()))
        self.tasks.append(asyncio.create_task(self._strategy_loop()))

    async def _load_all_candles(self) -> bool:
        try:
            for bar in BARS:
                hub.candles[bar] = await self.rest.candles(OKX_BAR[bar], 300)
            if not hub.ticker:
                hub.ticker = await self.rest.ticker()
            self.candles_ready.set()
            # nếu vừa mất kết nối / khởi động lại: dò lại SL/TP/khớp lệnh có thể đã bị bỏ sót
            try:
                if self.engine.replay_gap(hub.candles["5m"]):
                    hub.state_dirty = True
            except Exception:
                log.exception("dò lại khoảng mất dữ liệu lỗi")
            log.info("Đã tải nến lịch sử %s", {b: len(hub.candles[b]) for b in BARS})
            return True
        except Exception as e:
            log.warning("Không tải được dữ liệu OKX REST: %s", e)
            return False

    # ------------------------------------------------------------------ OKX streams
    async def _on_public(self, msg):
        for d in msg["data"]:
            hub.ticker = parse_ticker(d)
            hub.pending["ticker"] = {"type": "ticker", **hub.ticker}
            if self.engine.on_price(hub.ticker["last"]):
                hub.state_dirty = True

    async def _on_business(self, msg):
        bar = WS_CHANNEL_TO_BAR.get(msg.get("arg", {}).get("channel"))
        if not bar:
            return
        for row in msg["data"]:
            hub.upsert_candle(bar, parse_candle(row))

    async def _market_loop(self):
        while True:
            try:
                fr = await self.rest.funding_rate()
                hub.market["funding"] = fr
                if self.engine.funding_tick(fr):
                    hub.state_dirty = True
            except Exception as e:
                log.debug("funding: %s", e)
            try:
                hub.market.update(await self.rest.open_interest())
            except Exception as e:
                log.debug("oi: %s", e)
            try:
                hub.market["ls_ratio"] = await self.rest.long_short_ratio()
            except Exception as e:
                log.debug("ls: %s", e)
            if not hub.ws_status["public"]:
                try:
                    hub.ticker = await self.rest.ticker()
                    self.engine.on_price(hub.ticker["last"])
                    hub.pending["ticker"] = {"type": "ticker", **hub.ticker}
                except Exception as e:
                    log.debug("ticker: %s", e)
            hub.state_dirty = True
            if self.engine.last_tick_ts and time.time() - self._saved_tick_at >= 60:
                self._saved_tick_at = time.time()
                self.db.set_settings({"last_tick_ts": self.engine.last_tick_ts})
            await asyncio.sleep(60 if hub.ws_status["public"] else 5)

    async def _flush_loop(self):
        last_state = 0.0
        while True:
            await asyncio.sleep(0.5)
            try:
                await hub.flush()
                now = time.time()
                # trạng thái đầy đủ: ngay khi có thay đổi, hoặc mỗi 2s (để cập nhật PnL tạm tính)
                if hub.clients and (hub.state_dirty or now - last_state >= 2):
                    hub.state_dirty = False
                    last_state = now
                    await hub.send_all(self.build_state())
            except Exception:
                log.exception("flush lỗi")

    # ------------------------------------------------------------------ AI jobs
    def _market_snapshot(self) -> dict:
        t = hub.ticker
        return {
            "price": t.get("last"),
            "change24h": round(t["change24h"], 2) if t.get("change24h") is not None else None,
            "funding": hub.market.get("funding"),
            "ls_ratio": hub.market.get("ls_ratio"),
        }

    async def run_macro(self) -> bool:
        async with self.macro_lock:
            self.meta["macro"].update(running=True, error=None)
            hub.state_dirty = True
            self.last_run["macro"] = time.time()
            ok = True
            try:
                headlines = await news.fetch_headlines()
                if settings.ai_enabled:
                    try:
                        m = await macro_ai.analyze_macro(headlines, self._market_snapshot())
                        self.db.save_macro(m)
                    except (GeminiError, Exception) as e:
                        log.warning("Phân tích vĩ mô thất bại: %s", e)
                        self.meta["macro"]["error"] = str(e)
                        ok = False
                        if hub.macro and hub.macro.get("source") == "gemini":
                            return False  # giữ báo cáo cũ
                        m = macro_ai.neutral_macro(headlines, f"Không phân tích được bằng AI: {e}")
                else:
                    m = macro_ai.neutral_macro(
                        headlines, "Chưa cấu hình GEMINI_API_KEY — chỉ hiển thị tin tức, điểm vĩ mô mặc định 50 (trung lập)."
                    )
                hub.macro = m
                log.info("Vĩ mô: %s điểm (%s)", m["score"], m["source"])
                return ok
            finally:
                self.meta["macro"]["running"] = False
                hub.state_dirty = True

    async def run_strategies(self, reason: str = "schedule") -> bool:
        await self.candles_ready.wait()
        async with self.strat_lock:
            price = hub.price
            if not price:
                return False
            self.meta["strategy"].update(running=True, error=None, rejected=0)
            hub.state_dirty = True
            self.last_run["strategy"] = time.time()
            try:
                source, error, rejected, decisions = "rule", None, [], {}
                stats = compute_stats(self.db, self.engine, price)
                pending_now = [s for s in self.engine.active if s["status"] == "pending"]
                opens_before = {o["timeframe"]: o for o in self.engine.open_positions()}
                if settings.ai_enabled:
                    try:
                        view, strats, rejected, decisions = await strategy_ai.ai_strategies(
                            hub.candles, price, hub.macro, self.engine.open_positions(), perf_summary(stats), pending_now
                        )
                        source = "gemini"
                    except Exception as e:
                        log.warning("Gemini tạo chiến thuật lỗi, dùng bộ quy tắc: %s", e)
                        error = str(e)
                if source == "rule":
                    view, strats, decisions = strategy_ai.rule_strategies(hub.candles, price, hub.macro)
                    if error:
                        view = f"[AI lỗi: {error}] " + view

                batch = uuid.uuid4().hex[:12]
                now = int(time.time())
                outcomes, kept = self._merge_batch(strats, batch, now, source, view)
                inserted = sum(1 for _, code in outcomes if code == "inserted")
                if not inserted:
                    # vẫn lưu 1 bản ghi đánh dấu để cập nhật market_view / thời điểm phân tích
                    self.db.insert_strategy({
                        "batch_id": batch, "created_at": now, "source": source, "market_view": view,
                        "name": "Đứng ngoài", "timeframe": "1H", "side": "none", "status": "skipped",
                        "reasons": [], "result": "NO_TRADE",
                    })
                self.engine.reload()
                if hub.price:
                    self.engine.on_price(hub.price)

                rows = self._build_decisions(decisions, outcomes, rejected, opens_before)
                entered = [r for r in rows if r["code"] == "entered"]
                placed = [r for r in rows if r["code"] == "pending"]
                holding = [r for r in rows if r["code"] == "holding"]
                if entered:
                    summary = "Vào " + str(len(entered)) + " lệnh: " + ", ".join(
                        f"{r['side'].capitalize()} {r['timeframe']}" for r in entered)
                elif placed:
                    summary = "Đặt " + str(len(placed)) + " lệnh chờ: " + ", ".join(
                        f"{r['side'].capitalize()} {r['timeframe']}" for r in placed)
                else:
                    summary = "Không vào lệnh mới"
                if holding:
                    summary += f" · đang giữ {len(holding)} lệnh"
                self.db.add_run({
                    "created_at": now, "trigger": reason, "source": source, "price": price,
                    "macro_score": (hub.macro or {}).get("score") if (hub.macro or {}).get("source") == "gemini" else None,
                    "market_view": view, "decisions": rows, "summary": summary,
                    "entered": len(entered), "error": error,
                })
                self.meta["strategy"].update(error=error, rejected=len(rejected))
                log.info("Phân tích (%s, %s): %s | mới %d, giữ %d lệnh chờ cũ, loại %d",
                         source, reason, summary, inserted, kept, len(rejected))
                return True
            finally:
                self.meta["strategy"]["running"] = False
                hub.state_dirty = True

    def _build_decisions(self, decisions: dict, outcomes: list, rejected: list, opens_before: dict) -> list[dict]:
        """Ghép quyết định của AI với kết quả thực tế của app cho từng khung."""
        live = {s["id"]: s for s in self.engine.active}
        free = balances(self.db, self.engine)["free"]
        rows = {}
        for tf in BARS:
            d = decisions.get(tf) or {}
            rows[tf] = {
                "timeframe": tf, "action": d.get("action") or "no_trade", "side": None,
                "reason": d.get("reason") or "AI không nêu lý do riêng cho khung này",
                "outcome": "Không vào lệnh", "code": "no_trade",
            }
        for s, code in outcomes:
            r = rows[s["timeframe"]]
            r.update(action="trade", side=s["side"])
            if not decisions.get(s["timeframe"]) and s.get("reasons"):
                r["reason"] = "; ".join(s["reasons"][:2])
            if code == "blocked_open":
                o = opens_before.get(s["timeframe"])
                r.update(code="blocked", outcome=f"Không vào: khung {s['timeframe']} đang có lệnh {o['side'] if o else ''} mở")
            elif code == "blocked_risk":
                r.update(code="blocked", outcome=f"Không vào: {s['_why']}")
            elif code == "kept":
                r.update(code="pending", outcome="Giữ lệnh chờ cũ có vùng vào tương tự")
            else:
                cur = live.get(s.get("id"))
                if cur and cur["status"] == "open":
                    risk = f" · rủi ro {cur['risk_usdt']:.2f} USDT" if cur.get("risk_usdt") else ""
                    r.update(code="entered", outcome=(
                        f"Đã vào {s['side'].upper()} @ {cur['entry_price']:,.1f} · ký quỹ {cur['margin']:.2f} USDT"
                        f" x{cur['leverage']}{risk}"))
                elif s.get("entry_type") == "market" and free < 1:
                    r.update(code="no_funds", outcome="Chưa vào: số dư khả dụng không đủ")
                else:
                    r.update(code="pending", outcome=f"Đặt lệnh chờ vùng {s['entry_low']:,.0f}–{s['entry_high']:,.0f}")
        for rj in rejected:
            tf = rj.get("timeframe")
            if tf in rows and rows[tf]["code"] == "no_trade":
                rows[tf].update(action="trade", side=rj.get("side"), code="rejected",
                                outcome=f"App loại đề xuất của AI: {rj['reason']}")
        for tf, o in opens_before.items():
            if tf in rows and rows[tf]["code"] == "no_trade":
                rows[tf].update(action="holding", side=o["side"], code="holding",
                                outcome=f"Đang giữ lệnh {o['side'].upper()} @ {o['entry_price']:,.1f}")
        return list(rows.values())

    def _merge_batch(self, strats: list[dict], batch: str, now: int, source: str, view: str) -> tuple[list, int]:
        """Gộp đề xuất mới với lệnh đang có. Trả ([(chiến thuật, inserted|kept|blocked_open)], số lệnh chờ giữ lại):
        - mỗi khung tối đa 1 vị thế: bỏ đề xuất ở khung đang có vị thế mở; các khung khác vẫn vào được;
        - nếu đề xuất giống lệnh chờ cũ (cùng khung, cùng hướng, vùng vào gần nhau) -> giữ lệnh cũ;
        - lệnh chờ cũ chỉ bị huỷ khi có đề xuất mới khác cho cùng khung thời gian;
        - lệnh chờ ở khung khác được giữ tới khi hết hạn.
        """
        pending = [s for s in self.engine.active if s["status"] == "pending"]
        opens = self.engine.open_positions()
        keep_ids, new_tfs, outcomes = set(), set(), []
        # các lệnh được tính vào ngân sách rủi ro: vị thế đang mở + lệnh chờ sẽ còn tồn tại sau lượt này
        planned_tfs = {s["timeframe"] for s in strats}
        others = list(opens)
        if settings.ENTRY_MODE != "market":
            others += [p for p in pending if p["timeframe"] not in planned_tfs]

        def similar(p, s):
            tol = s["entry_high"] * 0.0015
            return p["entry_low"] <= s["entry_high"] + tol and s["entry_low"] <= p["entry_high"] + tol

        # ưu tiên kèo tự tin nhất khi ngân sách rủi ro không đủ cho tất cả
        for s in sorted(strats, key=lambda x: -(x.get("confidence") or 0)):
            if any(o["timeframe"] == s["timeframe"] for o in opens):
                outcomes.append((s, "blocked_open"))
                continue
            new_tfs.add(s["timeframe"])
            dup = next((p for p in pending if p["timeframe"] == s["timeframe"] and p["side"] == s["side"]
                        and s.get("entry_type") != "market" and similar(p, s)), None)
            if dup:
                keep_ids.add(dup["id"])
                others.append(dup)
                outcomes.append((s, "kept"))
                continue
            s.update(
                batch_id=batch, created_at=now, source=source, market_view=view,
                init_sl=s["sl"], status="pending",
                remaining=1.0, realized=0.0, fees=0.0, tp1_hit=0,
            )
            bal = balances(self.db, self.engine)
            size_position(s, bal["equity"], bal["free"])
            why = apply_risk_budget(s, bal["equity"], others)
            if why:
                s["_why"] = why
                others += [p for p in pending if p["timeframe"] == s["timeframe"]]  # lệnh chờ cũ ở khung này vẫn còn
                new_tfs.discard(s["timeframe"])
                outcomes.append((s, "blocked_risk"))
                continue
            s["funding"] = 0.0
            self.db.insert_strategy(s)
            others.append(s)
            outcomes.append((s, "inserted"))
        for p in pending:
            obsolete = settings.ENTRY_MODE == "market" or p["timeframe"] in new_tfs
            if obsolete and p["id"] not in keep_ids:
                p.update(status="cancelled", result="CANCELLED", closed_at=now)
                self.db.update_strategy(p)
        return outcomes, len(keep_ids)

    async def _macro_loop(self):
        iv = settings.MACRO_INTERVAL_MIN * 60
        while True:
            last = (hub.macro or {}).get("created_at", 0)
            due = max(last, self.last_run["macro"]) + iv - time.time()
            if due > 0:
                await asyncio.sleep(min(due, 60))
                continue
            ok = await self.run_macro()
            if not ok:
                await asyncio.sleep(300)

    async def _strategy_loop(self):
        iv = settings.STRATEGY_INTERVAL_MIN * 60
        # chờ vĩ mô lần đầu (tối đa 90s) để chiến thuật đầu tiên có dữ liệu vĩ mô
        for _ in range(90):
            if hub.macro:
                break
            await asyncio.sleep(1)
        # khi khởi động: chạy ngay nếu lần phân tích gần nhất đã quá 1 chu kỳ
        last = (self.db.latest_batch() or {}).get("created_at") or 0
        if time.time() - last >= iv:
            try:
                await self.run_strategies("startup")
            except Exception:
                log.exception("run_strategies lỗi")
        # sau đó: LUÔN chạy đúng mỗi mốc 15 phút (ngay sau khi nến đóng), bất kể có bấm phân tích tay hay không
        while True:
            nxt = (int(time.time() // iv) + 1) * iv + 5
            await asyncio.sleep(max(1, nxt - time.time()))
            try:
                await self.run_strategies("schedule")
            except Exception:
                log.exception("run_strategies lỗi")

    async def run_backtest(self):
        async with self.bt_lock:
            self.bt_meta.update(running=True, progress="Bắt đầu…", error=None)
            hub.state_dirty = True

            def progress(msg):
                self.bt_meta["progress"] = msg
                hub.state_dirty = True

            try:
                self.backtest = await backtest.run(self.rest, progress)
                self.db.set_settings({"backtest": self.backtest})
                log.info("Backtest xong: %s", {k: (v.get("n"), v.get("avg_r")) for k, v in self.backtest["by_tf"].items()})
            except Exception as e:
                log.exception("Backtest lỗi")
                self.bt_meta["error"] = str(e)[:200]
            finally:
                self.bt_meta.update(running=False, progress="")
                hub.state_dirty = True

    def _record_ai_call(self, row: dict):
        self.db.add_ai_call(row)
        self._ai_usage = (0.0, {})  # buộc tính lại số liệu
        hub.state_dirty = True

    def ai_usage(self) -> dict:
        ts, val = self._ai_usage
        if time.time() - ts > 10:
            val = self.db.ai_usage(int(time.time()) - 86400)
            self._ai_usage = (time.time(), val)
        return val

    def cooldown_left(self, kind: str) -> int:
        cd = STRATEGY_COOLDOWN_S if kind == "strategy" else MACRO_COOLDOWN_S
        return max(0, int(self.last_run[kind] + cd - time.time()))

    # ------------------------------------------------------------------ state
    def build_state(self) -> dict:
        price = hub.price
        strategies = self.db.visible_strategies()
        live = {s["id"]: s for s in self.engine.active}
        for s in strategies:
            if s["id"] in live:
                s.update(live[s["id"]])
            s["unrealized"] = round(self.engine.unrealized(s, price), 2) if price else 0
        batch = self.db.latest_batch()
        trades = self.db.memo("recent_trades", lambda: self.db.closed_trades(limit=100, newest_first=True))
        return {
            "type": "state",
            "ts": int(time.time()),
            "ticker": hub.ticker,
            "market": hub.market,
            "ws": hub.ws_status,
            "macro": hub.macro,
            "batch": batch,
            "strategies": [s for s in strategies if s["status"] != "skipped"],
            "trades": trades,
            "stats": compute_stats(self.db, self.engine, price),
            "meta": self.meta,
            "backtest": {"result": self.backtest, **self.bt_meta},
            "ai": self.ai_usage(),
            "last_run_id": self.db.last_run_id(),
            "next": {
                "strategy_in": self.cooldown_left("strategy"),
                "macro_in": self.cooldown_left("macro"),
            },
            "config": {
                "ai_enabled": settings.ai_enabled,
                "model": settings.GEMINI_MODEL,
                "inst": settings.INST_ID,
                "margin": settings.MARGIN_PER_TRADE,
                "capital": settings.START_CAPITAL,
                "fee": settings.FEE_RATE,
                "macro_interval": settings.MACRO_INTERVAL_MIN,
                "strategy_interval": settings.STRATEGY_INTERVAL_MIN,
                "entry_mode": settings.ENTRY_MODE,
                "max_leverage": settings.MAX_LEVERAGE,
                "sizing_mode": settings.SIZING_MODE,
                "max_risk_pct": settings.MAX_RISK_PCT,
            },
        }
