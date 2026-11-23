"""English version of a clip: translated title, on-video text, description and subtitle lines (timings are kept)."""
import json
import logging
import re

import httpx

from .config import Settings

log = logging.getLogger(__name__)

PROMPT = """Translate a Russian short-video package into natural English for a gaming / esports audience.
Keep the meaning and the energy. Player nicknames, team names and game terms stay as they are: {glossary}
Do not add facts. Subtitle lines must stay short and keep their order and count.

Input JSON:
{payload}

Return strictly JSON: {{"title": "...", "overlay": "text on video, up to 40 characters", "description": "...", "lines": ["...", ...]}}
where "lines" has exactly {n} items, one per input line."""


async def translate(client: httpx.AsyncClient, s: Settings, meta: dict, lines: list[dict], glossary: str = "") -> dict:
    """Returns {"title", "overlay", "description", "lines": [...], "cost"}; raises when the model's answer does not fit."""
    if not s.openrouter_api_key:
        raise RuntimeError("для английской версии нужен ключ OpenRouter")
    payload = {"title": meta.get("title", ""), "overlay": meta.get("overlay", ""), "description": meta.get("description", ""),
               "lines": [ln["text"] for ln in lines]}
    r = await client.post("https://openrouter.ai/api/v1/chat/completions", headers={"Authorization": f"Bearer {s.openrouter_api_key}"}, timeout=60,
                          json={"model": s.openrouter_model, "temperature": 0.3, "response_format": {"type": "json_object"},
                                "messages": [{"role": "user", "content": PROMPT.format(glossary=glossary or "-", n=len(lines),
                                                                                        payload=json.dumps(payload, ensure_ascii=False))}]})
    r.raise_for_status()
    body = r.json()
    data = json.loads(re.search(r"\{.*\}", body["choices"][0]["message"]["content"], re.S).group(0))
    out_lines = [str(x).strip() for x in data.get("lines") or []]
    if len(out_lines) != len(lines):
        raise RuntimeError(f"перевод вернул {len(out_lines)} строк субтитров вместо {len(lines)}")
    return {"title": str(data.get("title") or "").strip()[:95], "overlay": str(data.get("overlay") or "").strip()[:40],
            "description": str(data.get("description") or "").strip(), "lines": out_lines, "cost": (body.get("usage") or {}).get("cost")}
