"""A look at the candidate moment as VIDEO: a model that sees every second and hears the sound writes an event log.

The judge used to get six stills out of forty seconds, which is why a round with five kills could be scored as 'just talking'.
The log is what the judge works from now; every event carries its evidence and how sure the model is."""
import asyncio
import base64
import json
import logging
import re
from pathlib import Path

import httpx

from .config import Settings

log = logging.getLogger(__name__)

PROMPT = """Ты видишь и слышишь фрагмент трансляции по теме «{topic}» (стример: {name}, название стрима: «{stream_title}»).
Что в этом проекте считается сильным моментом: {moments}.{glossary}{knowledge}
{speech_line}

Составь журнал событий: только то, что реально видно на экране и слышно в звуке. Верни строго JSON:
{{"events": [{{"t": секунда_от_начала, "what": "что произошло в игре или на экране", "evidence": "чем это подтверждается: панель игроков, счёт, лента убийств, голос комментатора", "sure": "видно" | "слышно" | "догадка"}}],
 "state": "счёт, карта, стадия раунда, кто с кем играет, если видно; иначе пустая строка",
 "speech": [{{"t": секунда, "text": "дословная фраза, которую реально слышно"}}],
 "broadcast": "official" (официальная трансляция турнира: графика и логотипы организатора, студия, официальные комментаторы, повторы) | "spectator" (игровой клиент или спектатор без студийной графики) | "creator" (в кадре главное сам стример или комментатор крупным планом, игра на втором плане) | "other",
 "caster": "как звучит комментатор или стример: спокойно, оживлён, кричит, смеётся",
 "gameplay_share": доля фрагмента, где идёт настоящая игра, число от 0 до 1}}

Правила:
- Не называй эйс, клатч, 1vX, овертайм или решающий раунд, если это не видно явно по панели игроков и счёту. Вместо этого пиши «несколько убийств подряд» и чьей командой. Если сомневаешься, ставь «догадка».
- Если в кадре разговор, студия, пауза, выбор карт, реклама или интерфейс без игры, так и пиши, не придумывай события.
- Событий не больше 12, самые важные, по порядку времени. В speech не больше 25 фраз; если речи нет, пустой список."""


def _clean(out: dict) -> dict:
    events = []
    for e in out.get("events") if isinstance(out.get("events"), list) else []:
        if len(events) >= 12:
            break
        try:
            events.append({"t": round(float(e.get("t", 0)), 1), "what": str(e.get("what", ""))[:220], "evidence": str(e.get("evidence", ""))[:180],
                           "sure": e.get("sure") if e.get("sure") in ("видно", "слышно", "догадка") else "догадка"})
        except (TypeError, ValueError, AttributeError):
            continue
    speech = []
    for x in out.get("speech") if isinstance(out.get("speech"), list) else []:
        try:
            if len(speech) < 25 and str(x.get("text", "")).strip():
                speech.append({"t": round(float(x.get("t", 0)), 1), "text": str(x["text"]).strip()[:300]})
        except (TypeError, ValueError, AttributeError):
            continue
    try:
        share = max(0.0, min(float(out.get("gameplay_share", 0)), 1.0))
    except (TypeError, ValueError):
        share = None
    broadcast = out.get("broadcast") if out.get("broadcast") in ("official", "spectator", "creator") else "other"
    return {"events": events, "speech": speech, "broadcast": broadcast, "state": str(out.get("state") or "")[:200], "caster": str(out.get("caster") or "")[:160], "gameplay_share": share}


async def describe(client: httpx.AsyncClient, s: Settings, video: Path, ctx: dict, name: str, stream_title: str, speech: str) -> dict | None:
    """{"events", "state", "caster", "gameplay_share", "model", "cost"} or None when unavailable."""
    if not s.openrouter_api_key or not video.exists():
        return None
    prompt = PROMPT.format(
        topic=ctx["topic"], name=name, stream_title=stream_title or "", moments=ctx["moments"],
        speech_line=(f"Речь стримера, распознанная отдельно (может содержать ошибки): {speech[:1500]}" if speech.strip()
                     else "Речь отдельно не распознавалась: запиши её сам в поле speech."),
        glossary=f"\nИмена, команды и термины: {ctx['glossary'][:1200]}." if ctx.get("glossary") else "",
        knowledge=f"\nФакты о теме:\n{ctx['knowledge'][:2500]}\n" if ctx.get("knowledge") else "")
    data = base64.b64encode(video.read_bytes()).decode()
    r = await client.post("https://openrouter.ai/api/v1/chat/completions", timeout=120, headers={"Authorization": f"Bearer {s.openrouter_api_key}"},
                          json={"model": s.video_model, "temperature": 0.1, "response_format": {"type": "json_object"},
                                "messages": [{"role": "user", "content": [{"type": "text", "text": prompt},
                                                                          {"type": "video_url", "video_url": {"url": f"data:video/mp4;base64,{data}"}}]}]})
    r.raise_for_status()
    body = r.json()
    m = re.search(r"\{.*\}", body["choices"][0]["message"]["content"], re.S)
    out = _clean(json.loads(m.group(0)) if m else {})
    out["model"] = s.video_model
    out["cost"] = (body.get("usage") or {}).get("cost")
    return out


async def safe_describe(*args) -> dict | None:
    try:
        return await asyncio.wait_for(describe(*args), 130)
    except Exception:
        log.warning("видео-разбор не удался, судья оценит по кадрам и речи", exc_info=True)
        return None


def as_text(v: dict | None) -> str:
    """The event log in the form the judge prompt carries."""
    if not v:
        return ""
    lines = [f"[{e['t']:.0f} с] {e['what']} (подтверждение: {e['evidence'] or 'нет'}; {e['sure']})" for e in v["events"]] or ["игровых событий не найдено"]
    share = f"{round(v['gameplay_share'] * 100)}%" if v.get("gameplay_share") is not None else "неизвестно"
    return ("\nЖурнал событий по ВИДЕО (составлен отдельной моделью, которая видела каждую секунду и слышала звук; «догадка» не считай фактом):\n"
            + "\n".join(lines) + f"\nСостояние: {v['state'] or 'не видно'}. Комментатор: {v['caster'] or '?'}. Доля настоящей игры в кадре: {share}.\n"
            "Опирайся на этот журнал: если в нём есть игровые события, оценивай их, а не только речь; если он показывает разговор без игры, оценивай как разговор. "
            "Эйс, клатч и решающий раунд принимай, только если это видно в подтверждении.\n")


SCAN_PROMPT = """Ты следишь за трансляцией по теме «{topic}» (стример: {name}, название: «{stream_title}»). Перед тобой последние секунды эфира: картинка и звук.
Что в этом проекте считается сильным моментом: {moments}.
Оцени, есть ли во фрагменте момент, из которого стоит сделать короткое видео прямо сейчас. Верни строго JSON:
{{"highlight": число от 0 до 100 (0 пустой эфир, разговор или пауза; 50 слабая заготовка; 70 и выше явный момент), "what": "что именно происходит, одной фразой", "at": секунда_кульминации_от_начала_фрагмента}}
Не придумывай: только то, что реально видно и слышно. Эйс, клатч и решающий раунд называй, только если это видно на панели игроков и счёте."""


async def scan(client: httpx.AsyncClient, s: Settings, video: Path, ctx: dict, name: str, stream_title: str) -> dict | None:
    """One look at the latest seconds of a stream: is there a moment right now? {"highlight", "what", "at", "cost"} or None."""
    if not s.openrouter_api_key or not video.exists():
        return None
    prompt = SCAN_PROMPT.format(topic=ctx["topic"], name=name, stream_title=stream_title or "", moments=ctx["moments"])
    data = base64.b64encode(video.read_bytes()).decode()
    try:
        r = await client.post("https://openrouter.ai/api/v1/chat/completions", timeout=90, headers={"Authorization": f"Bearer {s.openrouter_api_key}"},
                              json={"model": s.scan_model or s.video_model, "temperature": 0.1, "response_format": {"type": "json_object"},
                                    "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}, {"type": "video_url", "video_url": {"url": f"data:video/mp4;base64,{data}"}}]}]})
        r.raise_for_status()
        body = r.json()
        m = re.search(r"\{.*\}", body["choices"][0]["message"]["content"], re.S)
        out = json.loads(m.group(0)) if m else {}
        return {"highlight": max(0.0, min(float(out.get("highlight", 0)), 100.0)), "what": str(out.get("what") or "")[:200],
                "at": max(0.0, float(out.get("at") or 0)), "cost": (body.get("usage") or {}).get("cost")}
    except Exception:
        log.warning("сканирование не удалось", exc_info=True)
        return None
