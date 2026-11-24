"""A "Top N moments" compilation from the best clips of the last day: the list format is the strongest in the short-video studies.
Each segment is the last seconds of a ready clip (the payoff sits at the end), numbered, with soft fades; the best one comes last."""
import logging
import time
from pathlib import Path
from typing import TYPE_CHECKING

from .render import resolve_font, run_ffmpeg

if TYPE_CHECKING:
    from .app import App

log = logging.getLogger(__name__)
SEG = 18.0


def pick(rows: list[dict], n: int) -> list[dict]:
    """The strongest clips, at most two per streamer; returned weakest first so the countdown ends on the best."""
    def rank(r):
        j = r["judge"] if isinstance(r["judge"], dict) else {}
        return float(j.get("virality") if j.get("virality") is not None else (r["score"] or 0) * 5)
    chosen, per = [], {}
    for r in sorted(rows, key=rank, reverse=True):
        if per.get(r["login"], 0) >= 2:
            continue
        per[r["login"]] = per.get(r["login"], 0) + 1
        chosen.append(r)
        if len(chosen) >= n:
            break
    return chosen[::-1]


def filtergraph(durs: list[float], font: str) -> str:
    n, parts = len(durs), []
    for i, d in enumerate(durs):
        seg = min(d, SEG)
        rank = n - i
        parts.append(
            f"[{i}:v]trim=start={max(d - seg, 0):.2f}:duration={seg:.2f},setpts=PTS-STARTPTS,scale=1080:1920:force_original_aspect_ratio=decrease,"
            f"pad=1080:1920:(ow-iw)/2:(oh-ih)/2,setsar=1,fps=30,fade=t=in:st=0:d=0.25,fade=t=out:st={seg - 0.25:.2f}:d=0.25,"
            f"drawtext=fontfile={font}:text='#{rank}':fontsize=150:fontcolor=white:box=1:boxcolor=0xFF3D8B@0.9:boxborderw=24:x=60:y=260:enable='lt(t,2.5)'[v{i}];"
            f"[{i}:a]atrim=start={max(d - seg, 0):.2f}:duration={seg:.2f},asetpts=PTS-STARTPTS,aresample=48000,aformat=channel_layouts=stereo,"
            f"afade=t=in:st=0:d=0.2,afade=t=out:st={seg - 0.25:.2f}:d=0.25[a{i}]")
    return ";".join(parts) + ";" + "".join(f"[v{i}][a{i}]" for i in range(n)) + f"concat=n={n}:v=1:a=1[v][a]"


async def duration(path: str) -> float:
    import asyncio
    p = await asyncio.create_subprocess_exec("ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", path, stdout=asyncio.subprocess.PIPE)
    out, _ = await p.communicate()
    return float(out.strip() or 0)


async def build(app: "App", project_id: int, n: int = 5, hours: float = 24, clip_id: int | None = None) -> int:
    store = app.store
    rows = [r for r in store.rows(
        "SELECT id, login, score, judge, path FROM clips WHERE project_id = ? AND status IN ('ready', 'published') AND path IS NOT NULL AND duplicate_of IS NULL "
        "AND COALESCE(source, '') != 'compilation' AND created_at > ?", project_id, time.time() - hours * 3600) if Path(r["path"]).exists()]
    chosen = pick(rows, n)
    if len(chosen) < 3:
        raise ValueError(f"для подборки нужно хотя бы 3 готовых клипа за {hours:.0f} ч, сейчас {len(chosen)}")
    project = store.project(project_id)
    now = time.time()
    clip_id = clip_id or store.add(chosen[-1]["login"], now - 60, now, 0.0)
    out_dir = app.s.clips_dir / f"compilation_{project_id}_{int(now)}"
    out_dir.mkdir(parents=True, exist_ok=True)
    store.update(clip_id, status="rendering", source="compilation", project_id=project_id)
    try:
        durs = [await duration(r["path"]) for r in chosen]
        font, _ = resolve_font(app.s.font_file)
        args = [x for r in chosen for x in ("-i", r["path"])]
        await run_ffmpeg([*args, "-filter_complex", filtergraph(durs, font), "-map", "[v]", "-map", "[a]", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20",
                          "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-movflags", "+faststart", "clip.mp4"], out_dir, timeout=900)
    except Exception as e:
        store.update(clip_id, status="error", error=f"подборка не собралась: {str(e)[:300]}")
        raise
    names = [r["login"] for r in chosen[::-1]]
    desc = "Лучшие моменты за сутки.\n" + "\n".join(f"{i + 1}. twitch.tv/{l}" for i, l in enumerate(names))
    virality = round(sum((r["judge"] or {}).get("virality") or 0 for r in chosen if isinstance(r["judge"], dict)) / len(chosen))
    store.update(clip_id, status="ready", path=str(out_dir / "clip.mp4"), title=f"Топ-{len(chosen)} моментов {project['name']} за сутки",
                 meta={"title": f"Топ-{len(chosen)} моментов {project['name']} за сутки", "description": desc, "overlay": f"ТОП-{len(chosen)}"},
                 edit={"trim_start": 0, "trim_end": round(sum(min(d, SEG) for d in durs), 1), "subtitles": False}, judge={"virality": virality, "hook": 7, "pros": ["подборка лучших моментов"]},
                 safety={}, reasons={"compilation": [r["id"] for r in chosen]})
    store.add_trace(clip_id, "detect", "Подборка из лучших клипов суток", None, clips=[r["id"] for r in chosen], streamers=names)
    return clip_id
