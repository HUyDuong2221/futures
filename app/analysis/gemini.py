"""Gọi Gemini REST API (free tier) và nhận về JSON."""
import asyncio
import json
import logging
import re
import time

import httpx

from ..config import settings

log = logging.getLogger("gemini")
API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiError(RuntimeError):
    pass


# hàm ghi nhật ký gọi AI (do services gán): recorder(dict) — không bao giờ làm hỏng luồng chính
recorder = None


def _record(**row):
    if recorder:
        try:
            recorder(row)
        except Exception:
            log.exception("không ghi được nhật ký gọi AI")


def _usage(j: dict) -> dict:
    u = (j or {}).get("usageMetadata") or {}
    p, tot = u.get("promptTokenCount"), u.get("totalTokenCount")
    out = (tot - p) if (tot is not None and p is not None) else u.get("candidatesTokenCount")
    return {"prompt_tokens": p, "output_tokens": out, "total_tokens": tot}


def _extract_json(text: str):
    text = text.strip()
    m = re.search(r"```(?:json)?\s*(.*?)```", text, re.S)
    if m:
        text = m.group(1).strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        start, end = text.find("{"), text.rfind("}")
        if start >= 0 and end > start:
            return json.loads(text[start : end + 1])
        raise


async def generate_json(prompt: str, system: str | None = None, temperature: float = 0.3, kind: str = "") -> dict:
    if not settings.ai_enabled:
        raise GeminiError("Chưa cấu hình GEMINI_API_KEY")
    body = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json", "temperature": temperature},
    }
    if system:
        body["systemInstruction"] = {"parts": [{"text": system}]}
    headers = {"x-goog-api-key": settings.GEMINI_API_KEY, "Content-Type": "application/json"}
    models = [settings.GEMINI_MODEL] + [m for m in settings.GEMINI_FALLBACK_MODELS if m != settings.GEMINI_MODEL]
    full_prompt = (f"[system]\n{system}\n\n[user]\n" if system else "") + prompt

    t0, errors, ctx = time.perf_counter(), [], {}
    async with httpx.AsyncClient(timeout=120) as client:
        for model in models:
            ctx.clear()
            res = await _try_model(client, model, body, headers, ctx)
            ms = int((time.perf_counter() - t0) * 1000)
            if not isinstance(res, str):
                if model != settings.GEMINI_MODEL:
                    log.info("Đã dùng model dự phòng %s", model)
                _record(kind=kind, model=model, ok=True, latency_ms=ms, error=None,
                        prompt=full_prompt, response=ctx.get("text"), **ctx.get("usage", {}))
                return res
            log.warning("Gemini %s: %s", model, res)
            errors.append(f"{model}: {res}")
    msg = " | ".join(errors) or "Gemini thất bại"
    _record(kind=kind, model=models[0], ok=False, latency_ms=int((time.perf_counter() - t0) * 1000), error=msg[:500],
            prompt=full_prompt, response=ctx.get("text"), **ctx.get("usage", {}))
    raise GeminiError(msg)


def _err_msg(r: httpx.Response) -> str:
    try:
        return r.json()["error"]["message"].split(". ")[0][:160]
    except Exception:
        return r.text[:160]


async def _try_model(client: httpx.AsyncClient, model: str, body: dict, headers: dict, ctx: dict | None = None):
    """Trả dict JSON nếu thành công, hoặc chuỗi lỗi để thử model kế tiếp. `ctx` nhận usage + văn bản thô để ghi log."""
    ctx = {} if ctx is None else ctx
    url = API.format(model=model)
    last_err = "thất bại"
    for attempt in range(2):
        try:
            r = await client.post(url, json=body, headers=headers)
        except httpx.HTTPError as e:
            last_err = f"lỗi mạng/timeout ({type(e).__name__})"
            await asyncio.sleep(3)
            continue
        if r.status_code == 429:
            return f"vượt hạn mức free (429): {_err_msg(r)}"
        if r.status_code in (404, 400, 403):
            return f"HTTP {r.status_code}: {_err_msg(r)}"
        if r.status_code >= 500:
            last_err = f"máy chủ quá tải ({r.status_code})"
            await asyncio.sleep(4 * (attempt + 1))
            continue
        j = r.json()
        ctx["usage"] = _usage(j)
        try:
            parts = j["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            ctx["text"] = text
            return _extract_json(text)
        except (KeyError, IndexError, json.JSONDecodeError) as e:
            last_err = f"không đọc được JSON ({e})"
            ctx.setdefault("text", str(j)[:2000])
            log.warning("%s — phản hồi: %s", last_err, str(j)[:500])
    return last_err
