"""Ready-made viewer clips of a Twitch category: the crowd has already picked these moments, they are a supply of content that does not depend on
which streams we happen to record. They go through the same judge, subtitles and montage as our own moments."""
import asyncio
import json
import logging
from pathlib import Path

import httpx

from .twitch import gql

log = logging.getLogger(__name__)


async def fetch(client: httpx.AsyncClient, game: str, language: str, first: int = 100, period: str = "LAST_DAY") -> list[dict]:
    q = ('{ game(name:%s){ clips(first:%d, criteria:{period:%s, sort:VIEWS_DESC, languages:[%s]}){ edges{ node{ slug title viewCount durationSeconds createdAt '
         'broadcaster{ login displayName profileImageURL(width: 70) } game{ name } } } } } }') % (json.dumps(game), first, period, (language or "RU").upper())
    try:
        d = await gql(client, q)
    except RuntimeError:   # Twitch answers "service error" now and then: one more try
        await asyncio.sleep(5)
        d = await gql(client, q)
    return [e["node"] for e in (((d.get("game") or {}).get("clips") or {}).get("edges") or []) if (e["node"].get("broadcaster") or {}).get("login")]


async def download(client: httpx.AsyncClient, slug: str, dest: Path) -> Path:
    """The best quality up to 1080p: the clip's own playback token goes into the file URL."""
    d = await gql(client, '{ clip(slug:%s){ playbackAccessToken(params:{platform:"web", playerType:"site"}){ signature value } videoQualities{ quality sourceURL } } }' % json.dumps(slug))
    clip = d.get("clip") or {}
    tok, qs = clip.get("playbackAccessToken"), [x for x in clip.get("videoQualities") or [] if x.get("sourceURL")]
    if not tok or not qs:
        raise RuntimeError("клип недоступен для скачивания")
    best = max(qs, key=lambda x: int(float(x.get("quality") or 0)))
    r = await client.get(best["sourceURL"], params={"sig": tok["signature"], "token": tok["value"]}, timeout=90, follow_redirects=True)
    r.raise_for_status()
    dest.write_bytes(r.content)
    return dest
