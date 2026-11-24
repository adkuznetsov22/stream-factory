"""Checks on the picture itself: black frames in the recording (Twitch ad breaks, stream glitches) and in the finished clip."""
import asyncio
import logging
import re
from pathlib import Path

log = logging.getLogger(__name__)

BLACK = re.compile(r"black_start:([\d.]+)\s+black_end:([\d.]+)")
EDGE_PAD = 0.2   # stay this far from a black span: fades and the first dark frames are not clean either


async def black_spans(path: Path, timeout: int = 90) -> list[tuple[float, float]]:
    """Black stretches of at least 0.2 s as (start, end) in seconds of the file; empty when the check itself fails."""
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-vf", "fps=4,scale=160:-2,blackdetect=d=0.2:pic_th=0.90:pix_th=0.15",
        "-an", "-f", "null", "-", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    try:
        _, err = await asyncio.wait_for(proc.communicate(), timeout)
    except asyncio.TimeoutError:
        proc.kill()
        log.warning("проверка чёрных кадров %s не уложилась в %d с", path.name, timeout)
        return []
    return [(float(a), float(b)) for a, b in BLACK.findall(err.decode(errors="ignore"))]


def clean_window(spans: list[tuple[float, float]], start: float, end: float, min_len: float) -> tuple[float, float] | None:
    """The longest stretch of [start, end] without black frames, or None when no stretch is at least min_len long."""
    pieces, cur = [], start
    for s, e in sorted((max(s, start), min(e, end)) for s, e in spans if e > start and s < end):
        if s - cur > 0:
            pieces.append((cur, s - EDGE_PAD if s > start else s))
        cur = max(cur, e + EDGE_PAD)
    if end - cur > 0:
        pieces.append((cur, end))
    pieces = [(a, b) for a, b in pieces if b - a >= min_len]
    return max(pieces, key=lambda p: p[1] - p[0]) if pieces else None


def black_total(spans: list[tuple[float, float]], start: float = 0.0, end: float = 1e9) -> float:
    return sum(max(0.0, min(e, end) - max(s, start)) for s, e in spans)


def parse_leading_silence(stderr: str) -> float:
    """From ffmpeg silencedetect output: how long the window starts in silence (0 when it does not)."""
    import re
    start = re.search(r"silence_start: (-?[\d.]+)", stderr)
    end = re.search(r"silence_end: ([\d.]+)", stderr)
    return round(float(end.group(1)), 2) if start and end and float(start.group(1)) < 0.2 else 0.0


async def leading_silence(src, start: float, window: float = 6.0) -> float:
    """Seconds of silence at the start of the clip window: a short that opens with dead air loses viewers in the first second."""
    import asyncio
    p = await asyncio.create_subprocess_exec("nice", "-n", "10", "ffmpeg", "-nostdin", "-v", "info", "-ss", f"{max(start, 0):.2f}", "-t", f"{window:.1f}", "-i", str(src), "-vn",
                                             "-af", "silencedetect=n=-45dB:d=0.5", "-f", "null", "-", stdout=asyncio.subprocess.DEVNULL, stderr=asyncio.subprocess.PIPE)
    _, err = await asyncio.wait_for(p.communicate(), 60)
    return parse_leading_silence(err.decode(errors="ignore"))


def snap_to_speech(lines: list[dict], trim: tuple[float, float], src_dur: float, max_extend: float = 3.0) -> tuple[float, float]:
    """Do not cut a phrase in half: the end waits for a phrase that is already running, the start moves back to the start of one."""
    t0, t1 = trim
    for ln in lines:
        if ln["start"] < t1 < ln["end"] <= t1 + max_extend:
            t1 = min(ln["end"] + 0.4, src_dur)
        if ln["start"] < t0 < ln["end"] and t0 - ln["start"] <= 2.0:
            t0 = max(ln["start"] - 0.2, 0.0)
    return t0, t1
