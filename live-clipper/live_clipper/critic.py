"""A strict second look at the finished clip: frames, on-screen text and subtitles are rated before anyone sees the clip."""
import asyncio
import base64
import json
import logging
import re
import tempfile
from pathlib import Path

import httpx

from .config import Settings
from .render import run_ffmpeg

log = logging.getLogger(__name__)

PROMPT = """Ты строгий редактор вертикальных клипов (Shorts, Reels, TikTok). Перед тобой {n} кадров готового ролика по порядку (длительность {dur:.0f} с).
Устройство наших роликов (это норма, не дефект): кадр 9:16, геймплей по центру, а сверху и снизу намеренно размытый фон того же кадра. Вверху первые секунды показывается плашка (крупный белый текст на тёмной подложке), внизу крупные жёлто-белые субтитры по словам, ещё ниже подпись канала и тонкая розовая полоса прогресса. Кадр может начинаться с короткого «холодного старта» из кульминации. Игровые надписи внутри кадра (диалоги, интерфейс) принадлежат игре и не считаются нашими субтитрами.
Плашка на видео: «{overlay}». Субтитры по порядку: {subs}

Ты не знаешь игру и событие и не проверяешь факты: не оценивай, правдива ли плашка, вышла ли игра, есть ли в кадре то, о чём говорится, и не придирайся к смыслу происходящего. Оценивай только форму ролика. Если в клипе нет речи, пустые субтитры это нормально.
Оцени ролик по шкале 1-5: 5 — можно публиковать без правок, 4 — хорошо, 3 — заметные недочёты, 1-2 — брак. Большинство клипов получают 3-4, пятёрка только если не к чему придраться.
Проверь:
1. Картинка: нет чёрных и пустых кадров в центральной части, главное действие читается, кадр не обрезан неудачно. Размытые полосы сверху и снизу штатные, их не штрафуй.
2. Текст на экране: плашка и субтитры читаются, не закрывают лица и действие, буквы не обрезаны.
3. Плашка и субтитры грамотные: законченные фразы, без грубых ошибок и пропущенных предлогов и окончаний (смысл и факты не проверяй).
4. Наши тексты (плашка, субтитры, подпись) не наложены друг на друга и не закрывают лица и действие. Плашка вверху и субтитры внизу — штатное расположение.
5. В тексте на экране нет мата, сексуальных и оскорбительных слов (маскированные звёздочками допустимы).
6. Первый кадр визуально понятен: в центре есть читаемое действие, а не пустота.

Верни строго JSON: {{"score": 1-5, "issues": ["коротко, что не так"], "overlay_ok": true или false, "overlay_fix": "исправленная плашка до 40 символов или пустая строка"}}"""


async def _frames(video: Path, duration: float, n: int = 6) -> list[str]:
    out = []
    with tempfile.TemporaryDirectory() as tmp:
        for i in range(n):
            at = max(duration * (i + 0.5) / n, 0.2)
            f = Path(tmp) / f"f{i}.jpg"
            await run_ffmpeg(["-ss", f"{at:.2f}", "-i", str(video.resolve()), "-frames:v", "1", "-vf", "scale=432:-2", "-q:v", "6", str(f)], Path(tmp))
            if f.exists():
                out.append(base64.b64encode(f.read_bytes()).decode())
    return out


async def critique(client: httpx.AsyncClient, s: Settings, video: Path, duration: float, overlay: str, lines: list[dict]) -> dict | None:
    """{"score", "issues", "overlay_ok", "overlay_fix", "cost"} or None when the critic is off or unavailable (never blocks a clip)."""
    if not s.critic or not s.openrouter_api_key:
        return None
    try:
        imgs = await _frames(video, duration)
        if not imgs:
            return None
        subs = " | ".join(ln["text"] for ln in lines)[:900] or "(речи нет)"
        content = [{"type": "text", "text": PROMPT.format(n=len(imgs), dur=duration, overlay=overlay or "-", subs=subs)}] + [
            {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b}"}} for b in imgs]
        r = await client.post("https://openrouter.ai/api/v1/chat/completions", headers={"Authorization": f"Bearer {s.openrouter_api_key}"}, timeout=50,
                              json={"model": s.openrouter_model, "temperature": 0.1, "response_format": {"type": "json_object"},
                                    "messages": [{"role": "user", "content": content}]})
        r.raise_for_status()
        body = r.json()
        data = json.loads(re.search(r"\{.*\}", body["choices"][0]["message"]["content"], re.S).group(0))
        return {"score": max(1.0, min(float(data["score"]), 5.0)), "issues": [str(x)[:160] for x in (data.get("issues") or [])][:6],
                "overlay_ok": bool(data.get("overlay_ok", True)), "overlay_fix": str(data.get("overlay_fix") or "").strip()[:40],
                "cost": float((body.get("usage") or {}).get("cost") or 0)}
    except Exception:
        log.warning("критик ролика недоступен", exc_info=True)
        return None
