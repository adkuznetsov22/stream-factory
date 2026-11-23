"""Subtitle clean-up: a language model repairs what speech recognition gets wrong (missing prepositions, endings, names).

Safe by design: the model sees the whole speech as numbered fragments, must return the same number of fragments, and a
fragment that comes back too different from the original is dropped (the original stays). Word timings are redistributed."""
import difflib
import json
import logging
import re

import httpx

from .config import Settings

log = logging.getLogger(__name__)

PROMPT = """Ты правишь автоматические субтитры русской речи стримера. Распознавание речи ошибается: теряет предлоги, союзы и окончания, путает похожие слова и имена.
Исправь только явные ошибки: добавь пропущенные предлоги и союзы, поставь правильные окончания и падежи, поправь слова по смыслу и по словарю. Если не уверен, оставь как есть.
Нельзя: добавлять новые мысли, пересказывать, менять смысл, смягчать или убирать мат (оставляй слова как есть), выдумывать имена вне словаря.
Контекст: стрим «{stream_title}», тема «{topic}». Имена, команды и термины (пиши точно): {glossary}

Фрагменты речи по порядку:
{fragments}

Верни строго JSON {{"fragments": ["...", ...]}} ровно с {n} элементами, по одному на фрагмент, в том же порядке."""
MIN_SIMILARITY = 0.55


def _spread(old: dict, text: str) -> dict:
    """The corrected text keeps the line's time span; words get time in proportion to their length so highlighting still works."""
    tokens = text.split()
    start, end = old["start"], old["end"] - 0.15 if old["end"] - old["start"] > 0.4 else old["end"]
    weights = [max(len(t), 1) for t in tokens]
    total, cursor, words = sum(weights), start, []
    for t, w in zip(tokens, weights):
        nxt = cursor + (end - start) * w / total
        words.append([round(cursor, 2), round(nxt, 2), t])
        cursor = nxt
    return {**old, "text": text, "words": words}


async def correct_lines(client: httpx.AsyncClient, s: Settings, lines: list[dict], stream_title: str, topic: str, glossary: str) -> tuple[list[dict], float]:
    """(corrected lines, cost in USD). Any failure returns the original lines: subtitles must never be lost to a helper."""
    if not lines or not s.subs_correction or not s.openrouter_api_key:
        return lines, 0.0
    try:
        frags = "\n".join(f"{i + 1}. {ln['text']}" for i, ln in enumerate(lines))
        r = await client.post("https://openrouter.ai/api/v1/chat/completions", headers={"Authorization": f"Bearer {s.openrouter_api_key}"}, timeout=40,
                              json={"model": s.openrouter_model, "temperature": 0.1, "response_format": {"type": "json_object"},
                                    "messages": [{"role": "user", "content": PROMPT.format(stream_title=stream_title or "-", topic=topic or "-",
                                                                                           glossary=glossary[:1500] or "-", fragments=frags, n=len(lines))}]})
        r.raise_for_status()
        body = r.json()
        data = json.loads(re.search(r"\{.*\}", body["choices"][0]["message"]["content"], re.S).group(0))
        fixed = [str(x).strip() for x in data.get("fragments") or []]
        cost = float((body.get("usage") or {}).get("cost") or 0)
        if len(fixed) != len(lines):
            log.warning("коррекция субтитров вернула %d фрагментов вместо %d: оставлены оригиналы", len(fixed), len(lines))
            return lines, cost
        out = []
        for ln, new in zip(lines, fixed):
            ratio = difflib.SequenceMatcher(None, ln["text"].lower(), new.lower()).ratio()
            if new and new != ln["text"] and ratio >= MIN_SIMILARITY and len(new.split()) <= len(ln["text"].split()) + 4:
                out.append(_spread(ln, new))
            else:
                out.append(ln)
        return out, cost
    except Exception:
        log.warning("коррекция субтитров не удалась, остаются оригиналы", exc_info=True)
        return lines, 0.0
