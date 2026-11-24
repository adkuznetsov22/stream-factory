import asyncio
import logging
import os
import re
import shutil
import textwrap
import threading
import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .config import Settings
from .ingest import Segment
from .titles import PROFANITY

log = logging.getLogger(__name__)

NICE = shutil.which("nice") is not None
W, H = 1080, 1920
LAYOUTS = ("blur", "facecam", "full", "wide")


FFMPEG_TIMEOUT = 600


async def run_ffmpeg(args: list[str], cwd: Path, timeout: float = FFMPEG_TIMEOUT):
    proc = await asyncio.create_subprocess_exec(
        *(["nice", "-n", "10"] if NICE else []), "ffmpeg", "-nostdin", "-y", "-hide_banner", "-loglevel", "error", *args,
        cwd=cwd, stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE,
    )
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        await proc.wait()
        raise RuntimeError(f"ffmpeg завис и был остановлен через {timeout:.0f} с")
    if proc.returncode != 0:
        text = err.decode(errors="ignore")[-800:].strip()
        raise RuntimeError(f"ffmpeg failed: {text}" if text else
                           f"ffmpeg завершился с кодом {proc.returncode} без сообщения (обычно его убила система из-за нехватки памяти)")


async def grab_frame(src: Path, out: Path, width: int = 960, at: float = 0.0):
    tmp = out.with_suffix(".tmp.jpg")
    await run_ffmpeg(["-ss", f"{at:.2f}", "-i", str(src.resolve()), "-frames:v", "1", "-vf", f"scale={width}:-2",
                      "-q:v", "5", str(tmp.resolve())], out.parent)
    os.replace(tmp, out)


async def make_preview(video: Path, out: Path):
    """Light 240p copy for the panel: a few hundred KB instead of megabytes over a slow link."""
    tmp = out.with_name("preview.tmp.mp4")
    await run_ffmpeg(["-i", str(video.resolve()), "-vf", "scale=-2:426", "-c:v", "libx264", "-preset", "veryfast", "-crf", "34",
                      "-r", "24", "-c:a", "aac", "-b:a", "32k", "-ac", "1", "-movflags", "+faststart", str(tmp.resolve())], out.parent)
    os.replace(tmp, out)


async def best_thumb(video: Path, out: Path, duration: float):
    """Thumbnail from the most detailed of a few frames (the first second is often black or a fade)."""
    best, best_size = None, -1
    for i, at in enumerate(t for t in (1.0, 3.0, 5.0, 8.0, 11.0) if t < max(duration - 0.5, 1.5)):
        tmp = out.with_name(f"thumb{i}.tmp.jpg")
        try:
            await grab_frame(video, tmp, width=200, at=at)
        except Exception:
            continue
        size = tmp.stat().st_size
        if size > best_size:
            best, best_size = tmp, size
    for f in out.parent.glob("thumb*.tmp.jpg"):
        if f != best:
            f.unlink(missing_ok=True)
    if best:
        os.replace(best, out)


class Transcriber:
    def __init__(self, s: Settings):
        self.s = s
        self._model = None
        self._sem: asyncio.Semaphore | None = None
        self._lock = threading.Lock()

    def _load(self):
        with self._lock:
            if self._model is None:
                from faster_whisper import WhisperModel

                self._model = WhisperModel(
                    self.s.whisper_model, device=self.s.whisper_device, compute_type=self.s.whisper_compute_type,
                    cpu_threads=self.s.whisper_cpu_threads
                )
        return self._model

    def words(self, wav: Path, prompt: str = "") -> list[tuple[float, float, str]]:
        with wave.open(str(wav)) as f:
            pcm = np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16).astype(np.float32) / 32768.0
        segments, _ = self._load().transcribe(
            pcm, language="ru", word_timestamps=True, beam_size=self.s.whisper_beam, condition_on_previous_text=False,
            initial_prompt=prompt[:600] or None, vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 700, "speech_pad_ms": 300, "threshold": 0.4})
        return [(w.start, w.end, w.word.strip()) for seg in segments for w in (seg.words or []) if w.word.strip()]

    async def lines(self, src: Path, t0: float, t1: float, prompt: str = "", allowed: set[str] | None = None) -> list[dict]:
        """Subtitle lines (<=3 words) for src[t0:t1], timestamps in src time."""
        wav = src.parent / "audio.wav"
        await run_ffmpeg(["-ss", f"{t0:.2f}", "-t", f"{t1 - t0:.2f}", "-i", src.name, "-vn", "-ac", "1", "-ar", "16000",
                          wav.name], src.parent)
        if self._sem is None:
            self._sem = asyncio.Semaphore(max(1, self.s.whisper_parallel))
        async with self._sem:   # each run already uses several cores: more at once only makes everything slower
            words = await asyncio.to_thread(self.words, wav, prompt)
        wav.unlink(missing_ok=True)
        return group_lines([(a + t0, b + t0, w) for a, b, w in drop_foreign(words, allowed or set())])


def drop_foreign(words: list[tuple[float, float, str]], allowed: set[str]) -> list[tuple[float, float, str]]:
    """Speech recognition invents English words over game music and noise: keep Russian words, numbers and known names only."""
    keep = lambda w: bool(re.search(r"[а-яёА-ЯЁ]", w)) or w[:1].isdigit() or not re.search(r"[A-Za-z]", w) or w.strip(".,!?:;\"'()").lower() in allowed
    return [x for x in words if keep(x[2])]


def group_lines(words: list[tuple[float, float, str]]) -> list[dict]:
    groups: list[list[tuple[float, float, str]]] = []
    for w in words:
        if groups and len(groups[-1]) < 3 and w[0] - groups[-1][-1][1] < 0.6:
            groups[-1].append(w)
        else:
            groups.append([w])
    return [{"start": round(g[0][0], 2), "end": round(g[-1][1] + 0.15, 2), "text": " ".join(x[2] for x in g),
             "words": [[round(x[0], 2), round(x[1], 2), x[2]] for x in g]} for g in groups]


def profanity_mutes(lines: list[dict]) -> list[list[float]]:
    """Silence only the profane words (by word timings); a line without word timings falls back to the whole line."""
    spans = []
    for ln in lines:
        words = ln.get("words") or []
        if words and " ".join(w[2] for w in words) == ln["text"]:
            spans += [[w[0] - 0.08, w[1] + 0.12] for w in words if PROFANITY.search(w[2])]
        elif PROFANITY.search(ln["text"]):
            spans.append([ln["start"] - 0.1, ln["end"] + 0.1])
    merged: list[list[float]] = []
    for a, b in sorted(spans):
        if merged and a <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return merged


def mask_profanity(text: str) -> str:
    return PROFANITY.sub(lambda m: m.group(0)[0] + "*" * (len(m.group(0)) - 1), text)


FONT_FALLBACKS = (
    "/usr/share/fonts/opentype/montserrat/Montserrat-ExtraBold.otf", "/usr/share/fonts/truetype/montserrat/Montserrat-ExtraBold.ttf",
    "/usr/share/fonts/opentype/montserrat/Montserrat-Bold.otf", "/usr/share/fonts/truetype/montserrat/Montserrat-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
)


def resolve_font(configured: str) -> tuple[str, str]:
    """(font file for drawtext, family name for subtitles): the configured font, else the best one that is installed."""
    for path in (configured, *FONT_FALLBACKS):
        if Path(path).exists():
            name = Path(path).stem
            family = "Montserrat ExtraBold" if "Montserrat-ExtraBold" in name else "Montserrat" if "Montserrat" in name else "DejaVu Sans"
            return path, family
    return configured, "DejaVu Sans"


def _ass_time(t: float) -> str:
    t = max(t, 0.0)
    return f"{int(t // 3600)}:{int(t % 3600 // 60):02d}:{t % 60:05.2f}"


def no_overlap(lines: list[dict]) -> list[dict]:
    """Two captions on screen at once get stacked by the renderer: each one ends before the next begins."""
    ordered = sorted((dict(ln) for ln in lines if ln["end"] - ln["start"] >= 0.12), key=lambda x: x["start"])
    for cur, nxt in zip(ordered, ordered[1:]):
        if cur["end"] > nxt["start"] - 0.02:
            cur["end"] = round(nxt["start"] - 0.02, 2)
    return [ln for ln in ordered if ln["end"] - ln["start"] >= 0.12]


def build_ass(lines: list[dict], path: Path, t0: float, t1: float, margin_v: int, mask: bool, family: str = "DejaVu Sans"):
    """Word-by-word captions: the spoken word lights up yellow, each phrase pops in. Falls back to plain text if edited."""
    out = [
        "[Script Info]", "ScriptType: v4.00+", f"PlayResX: {W}", f"PlayResY: {H}", "",
        "[V4+ Styles]",
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, "
        "Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding",
        f"Style: Sub,{family},88,&H0000E5FF,&H00FFFFFF,&H00000000,&H96000000,-1,0,0,0,100,100,1,0,1,8,4,8,40,40,{margin_v},1",
        "", "[Events]", "Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text",
    ]
    pop = r"{\fscx118\fscy118\t(0,140,\fscx100\fscy100)}"
    for ln in no_overlap(lines):
        if ln["end"] <= t0 or ln["start"] >= t1 or not ln["text"].strip():
            continue
        clean = lambda x: (mask_profanity(x) if mask else x).upper().replace("{", "(").replace("}", ")").replace("\n", " ")
        words = ln.get("words") or []
        if words and " ".join(w[2] for w in words) == ln["text"]:
            parts, cursor = [], ln["start"]
            for ws, we, w in words:
                gap = max(ws - cursor, 0)
                if gap > 0.02:
                    parts.append(r"{\k%d}" % round(gap * 100))
                parts.append(r"{\k%d}%s " % (max(round((we - ws) * 100), 1), clean(w)))
                cursor = we
            text = pop + "".join(parts).strip()
        else:
            text = pop + r"{\1c&H00FFFFFF&}" + clean(ln["text"])
        out.append(f"Dialogue: 0,{_ass_time(ln['start'] - t0)},{_ass_time(ln['end'] - t0)},Sub,,0,0,0,,{text}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


async def cut_source(segments: list[Segment], clip_dir: Path) -> tuple[Path, float, float]:
    """Concatenate buffer segments into clip_dir/src.ts; returns (path, wall-clock start, duration)."""
    clip_dir.mkdir(parents=True, exist_ok=True)
    (clip_dir / "concat.txt").write_text("".join(f"file '{seg.path.resolve()}'\n" for seg in segments))
    await run_ffmpeg(["-f", "concat", "-safe", "0", "-i", "concat.txt", "-c", "copy", "src.ts"], clip_dir)
    (clip_dir / "concat.txt").unlink(missing_ok=True)
    return clip_dir / "src.ts", segments[0].wall_start, segments[-1].wall_end - segments[0].wall_start


@dataclass
class RenderSpec:
    trim_start: float
    trim_end: float
    overlay: str
    credit: str
    layout: str = "blur"
    facecam: list[float] | None = None
    subtitles: bool = True
    lines: list[dict] = field(default_factory=list)
    blur: list[list[float]] = field(default_factory=list)
    mute: list[list[float]] = field(default_factory=list)
    teaser: list[float] | None = None
    cut_at: float | None = None
    context: str = ""
    question: str = ""


def _blur_prefix(fps: int, boxes: list[list[float]]) -> str:
    """Blur normalized [x, y, w, h] regions of the source frame (ads, promo codes) before layout."""
    if not boxes:
        return f"[0:v]fps={fps},"
    out = f"[0:v]fps={fps}[s0];"
    for i, (x, y, w, h) in enumerate(boxes):
        out += (f"[s{i}]split=2[m{i}][c{i}];[c{i}]crop=iw*{w:.4f}:ih*{h:.4f}:iw*{x:.4f}:ih*{y:.4f},boxblur=luma_radius='min(25,min(w,h)/2-1)':luma_power=4:chroma_radius='min(12,min(cw,ch)/2-1)':chroma_power=4[b{i}];"
                f"[m{i}][b{i}]overlay=main_w*{x:.4f}:main_h*{y:.4f}[s{i + 1}];")
    return out + f"[s{len(boxes)}]"


def _crop_x(cam: list[float] | None, win: float) -> str:
    """Centered crop of a 16:9 frame shows `win` of its width; when a webcam sticks into that window, slide the window away from it."""
    if not cam or win >= 1:
        return ""
    pad = 0.05   # the detected rectangle is a guess: real overlays are usually a bit wider
    x, _, w, _ = cam
    lo, hi = x - pad, x + w + pad
    start = (1 - win) / 2
    if hi <= start or lo >= start + win:
        return ""
    start = hi + 0.01 if x + w / 2 < 0.5 else lo - 0.01 - win
    start = min(max(start, 0.0), 1 - win)
    return f":x='min(iw*{start:.4f},iw-{W})':y=0"


def _video_filter(s: Settings, spec: RenderSpec, clip_dir: Path) -> tuple[str, int]:
    fps = s.output_fps
    dur = max(spec.trim_end - spec.trim_start, 1.0)
    pre = _blur_prefix(fps, spec.blur)
    cam = spec.facecam if spec.layout == "facecam" and spec.facecam else None
    if cam:
        x, y, w, h = cam
        chain = (
            f"{pre}split=2[a][b];"
            f"[a]crop=iw*{w}:ih*{h}:iw*{x}:ih*{y},scale={W}:640:force_original_aspect_ratio=increase,crop={W}:640[cam];"
            f"[b]scale=-2:1280,crop={W}:1280[game];[cam][game]vstack[base];"
        )
        title_y, sub_margin = H - 360, 560
    elif spec.layout == "wide":
        chain = (
            f"{pre}split=2[a][b];"
            f"[a]scale=-2:480,crop=270:480,boxblur=10:1,scale={W}:{H},eq=brightness=0.04:gamma=1.3:saturation=1.45[bg];"
            f"[b]scale={W}:-2[fg];[bg][fg]overlay=0:(H-h)/2[base];"
        )
        title_y, sub_margin = 300, (H + W * 9 // 16) // 2 + 50
    elif spec.layout == "full":
        chain = f"{pre}scale=-2:{H},crop={W}:{H}[base];"
        title_y, sub_margin = 220, 1150
    else:
        gh = s.gameplay_height
        cx = _crop_x(spec.facecam, W / (gh * 16 / 9))
        chain = (
            f"{pre}split=2[a][b];"
            f"[a]scale=-2:480,crop=270:480,boxblur=10:1,scale={W}:{H},eq=brightness=0.04:gamma=1.3:saturation=1.45[bg];"
            f"[b]scale=-2:{gh},crop={W}:{gh}{cx},zoompan=z='1+0.09*on/{int(dur * fps)}':x='iw/2-(iw/zoom/2)':y='ih/2-(ih/zoom/2)':d=1:s={W}x{gh}:fps={fps}"
            f"[fg];[bg][fg]overlay=0:(H-h)/2[base];"
        )
        title_y, sub_margin = max((H - gh) // 2 - 330, 60), (H - gh) // 2 + gh + 40
    font, family = resolve_font(s.font_file)
    filters = []
    if spec.overlay.strip():
        text = re.sub(r"[^\w\s.,!?…:;«»\"'()+%№-]", "", spec.overlay).strip()
        lines = textwrap.wrap(text.upper(), 18, break_long_words=False)[:3] or [""]
        (clip_dir / "title.txt").write_text("\n".join(lines), encoding="utf-8")
        size = min(68, int(960 / (0.66 * max(len(x) for x in lines))))
        title_y = max(60, min(title_y, H - 175 - (len(lines) * (size + 12) + 52)))   # never over the channel credit at the bottom
        filters.append(f"drawtext=fontfile={font}:textfile=title.txt:fontsize={size}:fontcolor=white:line_spacing=12:"
                       f"box=1:boxcolor=black@0.62:boxborderw=26:x=(w-text_w)/2:y={title_y}:enable='lt(t,4.5)'")
    if spec.context.strip():
        (clip_dir / "context.txt").write_text(spec.context.strip(), encoding="utf-8")
        filters.append(f"drawtext=fontfile={font}:textfile=context.txt:fontsize=38:fontcolor=white:box=1:boxcolor=0x1d4ed8@0.85:"
                       f"boxborderw=14:x=(w-text_w)/2:y=64")
    if spec.question.strip():
        q = textwrap.wrap(re.sub(r"[^\w\s.,!?…:;«»\"'()+%№-]", "", spec.question).strip(), 24, break_long_words=False)[:2]
        (clip_dir / "question.txt").write_text("\n".join(q), encoding="utf-8")
        filters.append(f"drawtext=fontfile={font}:textfile=question.txt:fontsize=52:fontcolor=white:line_spacing=10:box=1:boxcolor=0xFF3D8B@0.92:boxborderw=20:"
                       f"x=(w-text_w)/2:y=300:enable='gte(t,{max(spec.trim_end - spec.trim_start - 5.0, 5.0):.2f})'")
    if spec.credit:
        (clip_dir / "credit.txt").write_text(spec.credit, encoding="utf-8")
        filters.append(f"drawtext=fontfile={font}:textfile=credit.txt:fontsize=40:fontcolor=white@0.85:"
                       f"shadowcolor=black:shadowx=3:shadowy=3:x=(w-text_w)/2:y=h-150")
    if spec.subtitles and spec.lines:
        build_ass(spec.lines, clip_dir / "subs.ass", spec.trim_start, spec.trim_end, sub_margin, s.mask_subtitles, family)
        filters.append(f"ass=subs.ass:fontsdir={Path(font).parent}")
    grade = "eq=contrast=1.05:saturation=1.18"
    bar = f"color=c=0xFF3D8B:s={W}x14:r={fps}:d={dur:.2f}[bar]"
    return (chain + f"[base]{grade}," + ",".join(filters) + "[v0];" + bar +
            f";[v0][bar]overlay=x='-w+w*t/{dur:.2f}':y={H}-14:shortest=1[v]"), sub_margin


def _encoder_args(s: Settings) -> list[str]:
    if "nvenc" in s.video_encoder:
        return ["-c:v", s.video_encoder, "-preset", "p4", "-cq", "23", "-b:v", "0"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "21"]


async def build_cold_open(clip_dir: Path, spec: RenderSpec) -> RenderSpec | None:
    """Teaser of the peak first, then the whole clip: viewers see the payoff in second one and stay for the setup.
    Returns a spec on the new timeline (cold.ts), or None when the source cannot be joined."""
    a, b = spec.teaser
    d, main = b - a, spec.trim_end - spec.trim_start
    try:
        t0, t1 = spec.trim_start, spec.trim_end
        # two seeks into the same file instead of split+trim: trimming a late segment made ffmpeg hold every earlier frame in memory
        graph = ("[0:v]setpts=PTS-STARTPTS[v0];[0:a]asetpts=PTS-STARTPTS[a0];[1:v]setpts=PTS-STARTPTS[v1];[1:a]asetpts=PTS-STARTPTS[a1];"
                 "[v0][a0][v1][a1]concat=n=2:v=1:a=1[v][a]")
        await run_ffmpeg(["-ss", f"{a:.2f}", "-t", f"{d:.2f}", "-i", "src.ts", "-ss", f"{t0:.2f}", "-t", f"{t1 - t0:.2f}", "-i", "src.ts",
                          "-filter_complex", graph, "-map", "[v]", "-map", "[a]",
                          "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-c:a", "aac", "-ar", "48000", "cold.ts"], clip_dir)
    except Exception:
        log.warning("холодный старт не собрался, клип без него", exc_info=True)
        return None

    def shift(ln: dict, base: float, lo: float, hi: float) -> dict | None:
        if ln["end"] <= lo or ln["start"] >= hi:
            return None
        out = {**ln, "start": round(max(ln["start"], lo) - base, 2), "end": round(min(ln["end"], hi) - base, 2)}
        if ln.get("words"):
            out["words"] = [[round(x - base, 2), round(y - base, 2), w] for x, y, w in ln["words"]]
        return out
    lines = [x for ln in spec.lines if (x := shift(ln, a, a, b))]
    lines += [x for ln in spec.lines if (x := shift(ln, spec.trim_start - d, spec.trim_start, spec.trim_end))]
    mute = [[max(m0, a) - a, min(m1, b) - a] for m0, m1 in spec.mute if m1 > a and m0 < b]
    mute += [[max(m0, spec.trim_start) - spec.trim_start + d, min(m1, spec.trim_end) - spec.trim_start + d]
             for m0, m1 in spec.mute if m1 > spec.trim_start and m0 < spec.trim_end]
    return RenderSpec(trim_start=0.0, trim_end=d + main, overlay=spec.overlay, credit=spec.credit, layout=spec.layout,
                      facecam=spec.facecam, subtitles=spec.subtitles, lines=lines, blur=spec.blur, mute=mute, cut_at=d, context=spec.context, question=spec.question)


SFX = {
    # low thump + short noise burst: the "hit" on the first frame
    "impact.wav": ["-f", "lavfi", "-i", "sine=f=52:d=1.0", "-f", "lavfi", "-i", "anoisesrc=d=0.18:c=brown:a=0.9",
                   "-filter_complex", "[0]afade=t=out:st=0.03:d=0.95,volume=2.2[a];[1]lowpass=f=900,afade=t=out:st=0.02:d=0.16[b];"
                                      "[a][b]amix=inputs=2:duration=longest:normalize=0,alimiter=limit=0.9"],
    # filtered noise rising and falling: the "whoosh" over the cut into the story
    "whoosh.wav": ["-f", "lavfi", "-i", "anoisesrc=d=0.8:c=pink:a=0.8", "-af",
                   "highpass=f=400,lowpass=f=5200,afade=t=in:st=0:d=0.45,afade=t=out:st=0.45:d=0.35,volume=1.6,alimiter=limit=0.9"],
}


async def ensure_sfx(s: Settings) -> Path:
    """Synthesised sound effects (no third-party audio, so nothing for Content ID to claim); built once per data dir."""
    folder = s.data_dir / "sfx"
    folder.mkdir(parents=True, exist_ok=True)
    for name, args in SFX.items():
        if not (folder / name).exists():
            await run_ffmpeg([*args, "-ar", "44100", "-ac", "2", name + ".tmp.wav"], folder)
            os.replace(folder / (name + ".tmp.wav"), folder / name)
    return folder


def _audio_graph(spec: RenderSpec, sfx: bool = True) -> str:
    """Stream audio (profanity muted) + impact on the first frame + whoosh over the cut, then loudness to -14 LUFS."""
    mutes = ",".join(f"volume=enable='between(t,{a - spec.trim_start:.2f},{b - spec.trim_start:.2f})':volume=0" for a, b in spec.mute)
    fade = f"afade=t=out:st={max(spec.trim_end - spec.trim_start - 0.3, 0):.2f}:d=0.3"   # no click at the cut
    if not sfx:
        return f"[0:a]{mutes + ',' if mutes else ''}loudnorm=I=-14:TP=-1.5:LRA=18,{fade},aresample=48000[aout]"
    parts = [f"[0:a]{mutes + ',' if mutes else ''}anull[a0]", "[1:a]volume=0.8[s1]"]
    mix = ["[a0]", "[s1]"]
    if spec.cut_at:
        delay = max(int((spec.cut_at - 0.45) * 1000), 0)
        parts.append(f"[2:a]adelay={delay}|{delay},volume=0.55[s2]")
        mix.append("[s2]")
    parts.append(f"{''.join(mix)}amix=inputs={len(mix)}:duration=first:normalize=0,loudnorm=I=-14:TP=-1.5:LRA=18,{fade},aresample=48000[aout]")
    return ";".join(parts)


async def render_clip(s: Settings, clip_dir: Path, spec: RenderSpec, out: str = "clip") -> Path:
    source = "src.ts"
    if spec.teaser and 1.0 <= spec.teaser[1] - spec.teaser[0] <= 6.0:
        cold = await build_cold_open(clip_dir, spec)
        if cold:
            spec, source = cold, "cold.ts"
    vf, _ = _video_filter(s, spec, clip_dir)
    head = ["-ss", f"{spec.trim_start:.2f}", "-t", f"{spec.trim_end - spec.trim_start:.2f}", "-i", source]
    tail = [*_encoder_args(s), "-pix_fmt", "yuv420p", "-c:a", "aac", "-ar", "48000", "-b:a", "192k", "-movflags", "+faststart", f"{out}.tmp.mp4"]
    plain_af = ",".join([f"volume=enable='between(t,{a - spec.trim_start:.2f},{b - spec.trim_start:.2f})':volume=0"
                         for a, b in spec.mute] + ["loudnorm=I=-14:TP=-1.5:LRA=18", f"afade=t=out:st={max(spec.trim_end - spec.trim_start - 0.3, 0):.2f}:d=0.3"])
    done = False
    if s.sfx:
        try:
            sfx = await ensure_sfx(s)
            extra = ["-i", str(sfx / "impact.wav"), *(["-i", str(sfx / "whoosh.wav")] if spec.cut_at else [])]
            await run_ffmpeg([*head, *extra, "-filter_complex", vf + ";" + _audio_graph(spec), "-map", "[v]", "-map", "[aout]", *tail], clip_dir)
            done = True
        except Exception:
            log.warning("звуковое оформление не собралось, клип без эффектов", exc_info=True)
    if not done:
        await run_ffmpeg([*head, "-filter_complex", vf + ";" + _audio_graph(spec, sfx=False), "-map", "[v]", "-map", "[aout]", *tail], clip_dir)
    (clip_dir / "cold.ts").unlink(missing_ok=True)
    os.replace(clip_dir / f"{out}.tmp.mp4", clip_dir / f"{out}.mp4")
    if out != "clip":
        return clip_dir / f"{out}.mp4"
    await best_thumb(clip_dir / "clip.mp4", clip_dir / "thumb.jpg", spec.trim_end - spec.trim_start)
    try:
        await make_preview(clip_dir / "clip.mp4", clip_dir / "preview.mp4")
    except Exception:
        log.warning("не удалось сделать лёгкое превью %s", clip_dir.name)
    return clip_dir / "clip.mp4"
