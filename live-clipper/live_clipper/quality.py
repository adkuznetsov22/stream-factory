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
