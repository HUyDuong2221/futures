import asyncio
import hmac
import json
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from .config import BARS, settings
from .hub import hub
from .schemas import SettingsIn
from .services import Services

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [%(name)s] %(message)s")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"

svc: Services | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global svc
    if not settings.API_TOKEN:
        logging.getLogger("auth").warning(
            "API_TOKEN trống: ai truy cập được cổng 8000 đều có thể đổi cài đặt / xoá lịch sử. Đặt API_TOKEN nếu mở ra ngoài localhost.")
    svc = Services()
    await svc.start()
    yield
    await svc.stop()


app = FastAPI(title="BTC Futures AI", lifespan=lifespan)


def _bearer(request: Request) -> str:
    h = request.headers.get("authorization", "")
    return h[7:].strip() if h.lower().startswith("bearer ") else request.headers.get("x-api-token", "").strip()


async def require_auth(request: Request):
    """Bảo vệ API thay đổi dữ liệu. Chỉ đọc (GET, WebSocket) vẫn mở để xem dashboard."""
    token = settings.API_TOKEN
    if token and not hmac.compare_digest(_bearer(request).encode(), token.encode()):
        raise HTTPException(401, "Cần API token hợp lệ")


@app.get("/api/auth")
async def auth_info():
    return {"required": bool(settings.API_TOKEN)}


@app.get("/api/health")
async def health():
    return {"ok": True, "ws": hub.ws_status, "price": hub.price}


@app.get("/api/candles")
async def candles(bar: str = "1H"):
    if bar not in BARS:
        raise HTTPException(400, f"bar phải là một trong {BARS}")
    return {"bar": bar, "candles": hub.candles[bar]}


@app.get("/api/analyses")
async def analyses(limit: int = 50, before_id: int | None = None):
    return {"runs": svc.db.list_runs(max(1, min(limit, 200)), before_id)}


@app.get("/api/ai-calls")
async def ai_calls(limit: int = 30):
    return {"calls": svc.db.list_ai_calls(max(1, min(limit, 200)))}


@app.get("/api/ai-calls/{call_id}")
async def ai_call(call_id: int):
    row = svc.db.get_ai_call(call_id)
    if not row:
        raise HTTPException(404, "Không có lượt gọi AI này")
    return row


@app.get("/api/state")
async def state():
    return svc.build_state()


@app.post("/api/settings", dependencies=[Depends(require_auth)])
async def save_settings(body: SettingsIn):
    res = await svc.update_settings(body.capital, body.margin, body.max_leverage,
                                    body.sizing_mode, body.max_risk_pct, body.reset)
    return JSONResponse(res, status_code=200 if res["ok"] else 400)


@app.post("/api/strategies/refresh", dependencies=[Depends(require_auth)])
async def refresh_strategies():
    left = svc.cooldown_left("strategy")
    if left or svc.strat_lock.locked():
        return JSONResponse({"ok": False, "message": f"Vui lòng đợi {left or 'vài'} giây nữa"}, status_code=429)
    asyncio.create_task(svc.run_strategies("manual"))
    return {"ok": True, "message": "Đang phân tích lại chiến thuật…"}


@app.post("/api/macro/refresh", dependencies=[Depends(require_auth)])
async def refresh_macro():
    left = svc.cooldown_left("macro")
    if left or svc.macro_lock.locked():
        return JSONResponse({"ok": False, "message": f"Vui lòng đợi {left or 'vài'} giây nữa"}, status_code=429)

    async def job():
        await svc.run_macro()
        await svc.run_strategies("macro-refresh")

    asyncio.create_task(job())
    return {"ok": True, "message": "Đang cập nhật tin tức & nhận định vĩ mô…"}


@app.post("/api/backtest", dependencies=[Depends(require_auth)])
async def run_backtest():
    if svc.bt_lock.locked():
        return JSONResponse({"ok": False, "message": "Backtest đang chạy…"}, status_code=429)
    asyncio.create_task(svc.run_backtest())
    return {"ok": True, "message": "Đang chạy backtest bộ quy tắc trên dữ liệu lịch sử (khoảng 30–60 giây)…"}


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    hub.clients.add(ws)
    try:
        await ws.send_text(json.dumps(svc.build_state()))
        while True:
            await ws.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        hub.clients.discard(ws)


app.mount("/", StaticFiles(directory=WEB_DIR, html=True), name="web")
