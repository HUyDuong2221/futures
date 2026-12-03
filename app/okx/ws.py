"""Kết nối WebSocket công khai của OKX, tự ping và tự kết nối lại."""
import asyncio
import json
import logging

import websockets

log = logging.getLogger("okx.ws")


async def run_ws(name: str, url: str, args: list, on_data, on_status=None, on_connect=None):
    backoff = 1
    while True:
        try:
            async with websockets.connect(url, ping_interval=None, open_timeout=15, max_size=2**22) as ws:
                await ws.send(json.dumps({"op": "subscribe", "args": args}))
                log.info("[%s] đã kết nối %s", name, url)
                backoff = 1
                if on_status:
                    on_status(True)
                if on_connect:
                    asyncio.create_task(on_connect())
                while True:
                    try:
                        raw = await asyncio.wait_for(ws.recv(), timeout=25)
                    except asyncio.TimeoutError:
                        await ws.send("ping")
                        continue
                    if raw == "pong":
                        continue
                    msg = json.loads(raw)
                    if "data" in msg:
                        try:
                            await on_data(msg)
                        except Exception:
                            log.exception("[%s] lỗi xử lý dữ liệu", name)
                    elif msg.get("event") == "error":
                        log.error("[%s] OKX báo lỗi: %s", name, msg)
        except asyncio.CancelledError:
            raise
        except Exception as e:
            log.warning("[%s] mất kết nối: %s — thử lại sau %ss", name, e, backoff)
        if on_status:
            on_status(False)
        await asyncio.sleep(backoff)
        backoff = min(backoff * 2, 30)
