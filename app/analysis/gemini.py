"""Gọi Gemini REST API (free tier) và nhận về JSON."""
import asyncio
import json
import logging
import re

import httpx

from ..config import settings

log = logging.getLogger("gemini")
API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiError(RuntimeError):
    pass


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


async def generate_json(prompt: str, system: str | None = None, temperature: float = 0.3) -> dict:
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

    errors = []
    async with httpx.AsyncClient(timeout=120) as client:
        for model in models:
            err = await _try_model(client, model, body, headers)
            if not isinstance(err, str):
                if model != settings.GEMINI_MODEL:
                    log.info("Đã dùng model dự phòng %s", model)
                return err
            log.warning("Gemini %s: %s", model, err)
            errors.append(f"{model}: {err}")
    raise GeminiError(" | ".join(errors) or "Gemini thất bại")


def _err_msg(r: httpx.Response) -> str:
    try:
        return r.json()["error"]["message"].split(". ")[0][:160]
    except Exception:
        return r.text[:160]


async def _try_model(client: httpx.AsyncClient, model: str, body: dict, headers: dict):
    """Trả dict JSON nếu thành công, hoặc chuỗi lỗi để thử model kế tiếp."""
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
        try:
            parts = j["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            return _extract_json(text)
        except (KeyError, IndexError, json.JSONDecodeError) as e:
            last_err = f"không đọc được JSON ({e})"
            log.warning("%s — phản hồi: %s", last_err, str(j)[:500])
    return last_err
