import json
import logging
import re

import httpx

from . import profiles
from .config import Settings

log = logging.getLogger(__name__)

PROMPT = """Ты делаешь вирусные шортсы по теме «{topic}» из стримов для {audience}.
Что цепляет в заголовках этого проекта: {titles}.{glossary}{knowledge}
Стример: {name}. Название стрима: {stream_title}
Речь в клипе: {transcript}
Реакция чата: {chat}

Верни строго JSON: {{"overlay": "хук на видео, до 40 символов", "title": "заголовок ролика до 90 символов, с эмодзи", "description": "1-2 предложения"}}"""


PROFANITY = re.compile(r"\b\w*(бля|ху[йяеё]|пизд|еба|ёба|еб[уи]|сук[аи]|сучк|муда|пидор|залуп|дроч)\w*", re.IGNORECASE)


def clean(text: str) -> str:
    text = re.sub(r"\s{2,}", " ", PROFANITY.sub("", text))
    text = re.sub(r"(\w)\s+-(\w)", r"\1-\2", text)
    text = re.sub(r"\s+([,.!?…])", r"\1", text)
    text = re.sub(r"[,.]+([?!…])", r"\1", text)
    text = re.sub(r",{2,}", ",", text)
    text = re.sub(r"(^|[.!?…]\s*),\s*", r"\1", text)
    return re.sub(r"^[\s,.!?…-]+", "", text).strip(" ,-")


TAIL_WORDS = {"и", "а", "но", "да", "или", "в", "на", "с", "со", "к", "ко", "у", "о", "об", "от", "до", "за", "по", "из", "для",
              "что", "чтобы", "как", "ну", "же", "ли", "бы", "не", "ни", "то", "это", "ещё", "еще", "чьи", "чей", "чья", "чьё",
              "мой", "моя", "моё", "твой", "его", "её", "их", "наш", "ваш", "этот", "эта", "эти", "там", "тут", "так", "вот"}


def sentences_of(transcript: str) -> list[str]:
    parts = [x.strip(" ,") for x in re.findall(r"[^.!?…]+[.!?…]*", clean(transcript))]
    return [x for x in parts if len(x.split()) >= 2]


def trim_tail(words: list[str]) -> list[str]:
    while words and words[-1].strip(",.!?…«»\"").lower() in TAIL_WORDS:
        words = words[:-1]
    return words


def shorten(phrase: str, max_words: int = 6, max_chars: int = 34) -> str:
    """A hook that is a complete thought: whole clause if short, otherwise cut at a clause boundary, never on a dangling word."""
    phrase = phrase.strip()
    if len(phrase.split()) <= max_words and len(phrase) <= max_chars:
        return phrase.rstrip(",")
    for clause in re.split(r"(?<=[,;:])\s+", phrase):
        words = trim_tail(clause.split())
        text = " ".join(words).rstrip(",;:")
        if 2 <= len(words) <= max_words and len(text) <= max_chars:
            return text
    words = trim_tail(phrase.split()[:max_words])
    while words and len(" ".join(words)) > max_chars:
        words = trim_tail(words[:-1])
    return " ".join(words).rstrip(",;:") if len(words) >= 2 else ""


def best_phrase(transcript: str) -> str:
    sentences = sentences_of(transcript)
    if not sentences:
        return ""
    def rank(x: str) -> tuple:
        n = len(x.split())
        return (x[-1:] in "!?", 3 <= n <= 12, -abs(n - 7))
    return " ".join(max(sentences, key=rank).split()[:12])


def short_description(transcript: str, phrase: str) -> str:
    """One or two readable sentences instead of the raw transcript."""
    out, size = [], 0
    for sent in sentences_of(transcript):
        if size + len(sent) > 160 and out:
            break
        out.append(sent if sent[-1] in ".!?…" else sent + ".")
        size += len(sent)
        if len(out) == 2:
            break
    return " ".join(out) or phrase


def fallback(name: str, transcript: str, topic: str = "") -> dict:
    phrase = best_phrase(transcript)
    where = f" в {topic}" if topic else ""
    overlay = shorten(phrase) or f"{name}{where}"
    title = f"{name}{where}" + (f": «{shorten(phrase, 12, 70)}»" if phrase else " 😂")
    up = lambda x: x[:1].upper() + x[1:]
    return {"overlay": up(overlay)[:40], "title": title[:95],
            "description": re.sub(r"(^|[.!?…]\s+)(\w)", lambda m: m.group(1) + m.group(2).upper(), short_description(transcript, phrase))}


async def make_meta(client: httpx.AsyncClient, s: Settings, login: str, name: str, stream_title: str,
                    transcript: str, chat: list[str], ctx: dict | None = None) -> dict:
    """overlay (text on video), title and description; links and hashtags are added per platform template."""
    ctx = ctx or profiles.context(None)
    cost = None
    meta = fallback(name, transcript, ctx["topic"])
    if s.openrouter_api_key:
        prompt = PROMPT.format(
            name=name, stream_title=stream_title, transcript=transcript[:1500] or "-",
            chat=" | ".join(chat[:40])[:1500] or "-", topic=ctx["topic"], audience=ctx["audience"], titles=ctx["titles"],
            glossary=f" Имена, команды и термины (пиши точно): {ctx['glossary']}." if ctx["glossary"] else "",
            knowledge=(f"\nФакты о теме (не придумывай ничего сверх них и сверх речи в клипе):\n{ctx['knowledge']}\n") if ctx.get("knowledge") else "")
        for attempt in range(2):
            try:
                r = await client.post(
                    "https://openrouter.ai/api/v1/chat/completions",
                    headers={"Authorization": f"Bearer {s.openrouter_api_key}"},
                    json={"model": s.openrouter_model, "messages": [{"role": "user", "content": prompt}],
                          "temperature": 0.8 if attempt == 0 else 0.3, "response_format": {"type": "json_object"}},
                    timeout=25,
                )
                r.raise_for_status()
                body = r.json()
                cost = (cost or 0) + ((body.get("usage") or {}).get("cost") or 0)
                content = body["choices"][0]["message"]["content"]
                data = json.loads(re.search(r"\{.*\}", content, re.S).group(0))
                meta.update({k: str(v) for k, v in data.items() if k in meta and v})
                break
            except Exception:
                log.warning("заголовок от ИИ не получился (попытка %d)", attempt + 1, exc_info=attempt == 1)
    meta = {k: clean(v) for k, v in meta.items()}
    meta["title"] = meta["title"][:95]
    if cost:
        meta["cost"] = cost
    return meta
