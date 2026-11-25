"""Content profile of a project: what a strong moment is, how titles sound, what is safe. Feeds the judge and the title writer."""
import json

PRESETS: dict[str, dict] = {
    "gaming": {
        "label": "Игровые реакции (GTA и похожие)",
        "audience": "русскоязычной аудитории",
        "moments": "реакция стримера и чата на неожиданное: фейл, абсурд, смешная фраза, внезапная смерть или спасение, сюжетный поворот",
        "titles": "интрига или недосказанность, живая эмоция, без спойлера развязки, эмодзи по делу",
        "safety": "Игровое насилие — норма для игры, это не violence_real.",
    },
    "esports": {
        "label": "Киберспорт и турниры (CS и подобные)",
        "audience": "русскоязычных болельщиков киберспорта",
        "moments": ("клатч, эйс, решающий раунд, камбэк при большом отставании, неожиданное поражение фаворита, "
                    "крик или срыв голоса комментатора или стримера, реакция чата на счёт; без контекста матча момент "
                    "должен быть понятен по картинке и реакции"),
        "titles": ("коротко и конкретно: игрок, команда, счёт или стадия турнира, что произошло; без вымысла и "
                   "преувеличений, названия команд и ников писать точно"),
        "safety": ("Игровое насилие — норма для игры, это не violence_real. Чужая трансляция турнира: если в кадре "
                   "логотипы и графика организатора без комментатора-стримера, это риск жалобы, учти в safety."),
    },
    "generic": {
        "label": "Универсальный",
        "audience": "русскоязычной аудитории",
        "moments": "яркая реакция, неожиданный поворот, смешная или эмоциональная фраза, понятная без контекста стрима",
        "titles": "интрига, живая эмоция, без кликбейт-лжи",
        "safety": "",
    },
}
PROFILE_TEXT = ("topic", "moments", "titles", "judge_notes", "safety_notes")


def normalize(raw) -> dict:
    """Clean user input: known genre, trimmed texts, glossary as a short list."""
    raw = raw if isinstance(raw, dict) else {}
    out = {"genre": raw.get("genre") if raw.get("genre") in PRESETS else "gaming"}
    for k in PROFILE_TEXT:
        out[k] = str(raw.get(k) or "").strip()[:600]
    out["knowledge"] = str(raw.get("knowledge") or "").strip()[:9000]
    gl = raw.get("glossary") or []
    gl = gl if isinstance(gl, list) else str(gl).split(",")
    out["glossary"] = list(dict.fromkeys(str(x).strip()[:40] for x in gl if str(x).strip()))[:300]
    return out


def context(project: dict | None) -> dict:
    """Everything the prompts need, with preset defaults under the project's own wording."""
    project = project or {}
    raw = project.get("profile")
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    prof = normalize(raw)
    preset = PRESETS[prof["genre"]]
    topic = prof["topic"] or (project.get("name") or "").strip() or "стримы"
    safety = " ".join(x for x in (preset["safety"], prof["safety_notes"]) if x)
    return {
        "topic": topic,
        "audience": preset["audience"],
        "moments": prof["moments"] or preset["moments"],
        "titles": prof["titles"] or preset["titles"],
        "safety_note": safety,
        "judge_notes": prof["judge_notes"],
        "glossary": ", ".join(prof["glossary"]),
        "knowledge": prof["knowledge"],
        "want_context": prof["genre"] == "esports",
    }


OVERRIDES = {
    "trigger_score": (float, 0.5, 100), "cooldown": (float, 10, 3600), "clip_before": (float, 5, 90), "clip_after": (float, 5, 90),
    "process_min_score": (float, 0, 100), "min_speech_words": (int, 0, 200), "min_hook": (float, 0, 10),
    "auto_skip_virality": (float, 0, 100), "trust_detector_score": (float, 0, 100), "cold_open": (bool, 0, 1), "short_ab": (bool, 0, 1), "question_ab": (bool, 0, 1), "sfx": (bool, 0, 1), "video_credit": (bool, 0, 1), "credit_ab": (bool, 0, 1), "no_official_auto": (bool, 0, 1),
}


def clean_overrides(raw, layouts=()) -> dict:
    """Per-project replacements of global settings; anything unknown or empty is dropped (= inherit the global value)."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            raw = None
    raw = raw if isinstance(raw, dict) else {}
    out = {}
    for k, (typ, lo, hi) in OVERRIDES.items():
        v = raw.get(k)
        if v is None or v == "":
            continue
        out[k] = bool(v) if typ is bool else typ(max(lo, min(float(v), hi)))
    if isinstance(raw.get("hashtags"), list) and raw["hashtags"]:
        out["hashtags"] = [str(x).strip()[:40] for x in raw["hashtags"] if str(x).strip()][:20]
    if raw.get("layout") and (not layouts or raw["layout"] in layouts):
        out["layout"] = str(raw["layout"])
    return out
