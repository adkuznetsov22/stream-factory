"""Views of TikTok posts from an external data provider (the farm accounts have no official API).

DeadSouls does not return the post link, so the post is found on the account's public profile: the profile's recent videos are fetched,
matched to our publications by time and caption, and the counters are written to the same curve (pub_stats) that the manual import feeds.
The provider is unofficial: its data can lag or miss posts, and the numbers are marked as such in the panel."""
import asyncio
import logging
import re
import time
from typing import TYPE_CHECKING

import httpx

if TYPE_CHECKING:
    from .app import App

log = logging.getLogger(__name__)
WORD = re.compile(r"[^\W_]{3,}", re.U)


def tokens(text: str) -> set[str]:
    return {w.lower() for w in WORD.findall(text or "")}


def clean_url(url: str | None) -> str:
    return (url or "").split("?")[0]


class ScrapeCreators:
    """api.scrapecreators.com: one credit per request, unused credits never expire."""
    BASE = "https://api.scrapecreators.com"

    def __init__(self, client: httpx.AsyncClient, key: str):
        self.client, self.key = client, key

    async def _get(self, path: str, **params) -> dict:
        r = await self.client.get(self.BASE + path, params=params, headers={"x-api-key": self.key}, timeout=60)
        if r.status_code == 401:
            raise PermissionError("ключ провайдера не принят")
        if r.status_code == 402:
            raise PermissionError("на счёте провайдера закончились кредиты")
        r.raise_for_status()
        return r.json()

    async def check(self, handle: str) -> dict:
        body = await self._get("/v1/tiktok/profile", handle=handle.lstrip("@"))
        user = body.get("user") or {}
        stats = body.get("stats") or body.get("statsV2") or {}
        return {"handle": user.get("uniqueId") or handle, "followers": int(stats.get("followerCount") or 0), "videos": int(stats.get("videoCount") or 0),
                "following": int(stats.get("followingCount") or 0), "likes": int(stats.get("heartCount") or stats.get("heart") or 0)}

    async def videos(self, handle: str) -> list[dict]:
        body = await self._get("/v3/tiktok/profile/videos", handle=handle.lstrip("@"), sort_by="latest")
        out = []
        for v in body.get("aweme_list") or []:
            st = v.get("statistics") or {}
            vid = str(v.get("aweme_id") or "")
            if not vid:
                continue
            out.append({"id": vid, "url": clean_url(v.get("share_url")) or f"https://www.tiktok.com/@{handle.lstrip('@')}/video/{vid}",
                        "desc": v.get("desc") or "", "created": float(v.get("create_time") or 0), "views": int(st.get("play_count") or 0),
                        "likes": int(st.get("digg_count") or 0), "comments": int(st.get("comment_count") or 0), "shares": int(st.get("share_count") or 0)})
        return out


PROVIDERS = {"scrapecreators": ScrapeCreators}


def match(pub: dict, videos: list[dict], taken: set[str], strict: bool = False) -> tuple[dict | None, str]:
    """Which public video is this publication? Time window first, then the caption; an unlucky guess is worse than waiting.
    strict: only a caption match counts (used for posts DeadSouls reported as failed, which must not steal another post's video)."""
    start = (pub.get("started_at") or pub.get("created_at") or 0) - 600
    end = (pub.get("done_at") or time.time()) + 3 * 3600
    if pub.get("scheduled_at"):
        start, end = min(start, pub["scheduled_at"] - 900), max(end, pub["scheduled_at"] + 3 * 3600)
    window = [v for v in videos if v["id"] not in taken and start <= v["created"] <= end]
    if not window:
        return None, ""
    mine = tokens(pub.get("text") or "")
    scored = sorted(((len(mine & tokens(v["desc"])) / max(len(mine | tokens(v["desc"])), 1), v) for v in window), key=lambda x: -x[0])
    if scored[0][0] >= 0.25:
        return scored[0][1], f"подпись совпала на {round(scored[0][0] * 100)}%"
    if not strict and len(window) == 1 and window[0]["created"] - (pub.get("done_at") or start) < 1200:
        return window[0], "единственный пост в это время"
    return None, ""


class StatsSync:
    def __init__(self, app: "App"):
        self.app = app
        self.last: dict = {"at": None, "ok": None, "message": "ещё не запускалась", "requests": 0, "matched": 0, "updated": 0}
        self.day = ("", 0)
        self.polled: dict[int, float] = {}

    def provider(self):
        s = self.app.s
        cls = PROVIDERS.get(s.stats_provider or "")
        return cls(self.app.http, s.stats_api_key) if cls and s.stats_api_key else None

    def used_today(self) -> int:
        day = time.strftime("%Y-%m-%d", time.gmtime())
        return self.day[1] if self.day[0] == day else 0

    def _count(self, n: int = 1):
        day = time.strftime("%Y-%m-%d", time.gmtime())
        self.day = (day, (self.day[1] if self.day[0] == day else 0) + n)

    def handle(self, target: dict) -> str:
        cfg = target.get("config") or {}
        return str(cfg.get("handle") or re.sub(r"^TikTok\s+", "", target.get("name") or "")).strip().lstrip("@")

    async def check(self, handle: str) -> dict:
        p = self.provider()
        if not p:
            raise RuntimeError("не выбран провайдер или не задан ключ")
        self._count()
        return await p.check(handle)

    def _pubs(self, target: dict) -> list[dict]:
        since = time.time() - self.app.s.stats_days * 86400
        rows = self.app.store.rows(
            "SELECT p.id, p.clip_id, p.status, p.url, p.post_id, p.created_at, p.done_at, p.scheduled_at, c.meta FROM publications p JOIN clips c ON c.id = p.clip_id "
            "WHERE p.target_id = ? AND (p.status IN ('done', 'publishing') OR (p.status = 'error' AND (p.error LIKE '%job_failed%' OR p.error LIKE '%DeadSouls%'))) "
            "AND COALESCE(p.done_at, p.created_at) > ? ORDER BY CASE p.status WHEN 'error' THEN 1 ELSE 0 END, p.id", target["id"], since)
        for r in rows:
            m = r.get("meta") or {}
            r["text"] = f"{m.get('title', '')} {m.get('description', '')}"
        return rows

    async def sync_target(self, target: dict) -> dict:
        p, store = self.provider(), self.app.store
        pubs = self._pubs(target)
        if not p or not pubs:
            return {"requests": 0, "matched": 0, "updated": 0, "rescued": 0}
        if self.used_today() >= self.app.s.stats_daily_cap:
            raise RuntimeError(f"дневной лимит запросов ({self.app.s.stats_daily_cap}) исчерпан")
        self._count()
        videos = await p.videos(self.handle(target))
        by_id = {v["id"]: v for v in videos}
        taken = {x["post_id"] for x in pubs if x.get("post_id")}
        matched = updated = 0
        rescued = 0
        for pub in pubs:
            v = by_id.get(pub.get("post_id") or "")
            if not v and not pub.get("post_id") and pub["status"] in ("done", "error"):
                v, how = match(pub, videos, taken, strict=pub["status"] == "error")
                if v:
                    taken.add(v["id"])
                    matched += 1
                    if pub["status"] == "error":
                        rescued += 1
                        self._rescue(target, pub, v, how)
                    else:
                        store.add_trace(pub["clip_id"], "stats", f"Пост найден в TikTok: {target['name']}", "ok", url=v["url"], how=how, post=v["id"])
                    store._update("publications", pub["id"], {"post_id": v["id"], "url": v["url"], "posted_at": v["created"] or None})
            if v:
                store._update("publications", pub["id"], {"views": v["views"], "views_at": time.time()})
                store.snapshot(pub["id"], v["views"], v["likes"], v["comments"], v["shares"])
                updated += 1
        if rescued:
            self._unpause(target)
        return {"requests": 1, "matched": matched, "updated": updated, "rescued": rescued}

    def _rescue(self, target: dict, pub: dict, v: dict, how: str):
        """DeadSouls can report 'failed' for a post that did go out (it cannot confirm the Publish button): the public profile is the truth."""
        st = self.app.store
        st._update("publications", pub["id"], {"status": "done", "error": None, "done_at": v["created"], "posted_at": v["created"] or None})
        st.update(pub["clip_id"], status="published")
        st.add_trace(pub["clip_id"], "publish", f"DeadSouls сообщил об ошибке, но пост найден в TikTok: {target['name']}", "ok", url=v["url"], how=how, was=pub.get("error"))
        self.app.publisher.note_outcome(target["id"], True)
        log.info("публикация #%d на %s: DeadSouls сообщил ошибку, но пост есть в TikTok (%s)", pub["id"], target["name"], v["url"])

    def _unpause(self, target: dict):
        t = self.app.store.target(target["id"])
        if t and t.get("acct_state") == "paused" and (t.get("error_streak") or 0) == 0:
            last = self.app.store.row("SELECT text FROM acct_events WHERE target_id = ? AND kind = 'state' ORDER BY id DESC LIMIT 1", t["id"])
            if last and last["text"].startswith("Автопауза"):
                self.app.store.update_target(t["id"], acct_state="ready")
                self.app.account_agent.event(t["id"], "state", "Автопауза снята: посты, которые DeadSouls счёл ошибочными, найдены в TikTok", True)

    def due(self, target: dict) -> bool:
        """Fresh posts are watched closely (the first hours decide the reach), old ones rarely: that is what keeps the bill small."""
        pubs = self._pubs(target)
        if not pubs:
            return False
        now = time.time()
        age_h = (now - max((p.get("posted_at") or p.get("done_at") or p.get("created_at") or 0) for p in pubs)) / 3600
        base = max(self.app.s.stats_interval_min, 15)
        gap = min(base, 60) if age_h < 3 else base if age_h < 24 else base * 2 if age_h < 72 else base * 8
        return now - self.polled.get(target["id"], 0) >= gap * 60 - 30

    async def refresh_accounts(self, p, targets: list[dict]) -> int:
        """Followers, following, likes and video count of every account, about once a day: the growth curve of the account itself."""
        n = 0
        for t in targets:
            last = self.app.store.row("SELECT ts FROM account_stats WHERE target_id = ? ORDER BY ts DESC LIMIT 1", t["id"])
            if last and time.time() - last["ts"] < 20 * 3600 or self.used_today() >= self.app.s.stats_daily_cap:
                continue
            try:
                self._count()
                r = await p.check(self.handle(t))
                self.app.store.execute("INSERT INTO account_stats (target_id, ts, followers, following, likes, videos) VALUES (?, ?, ?, ?, ?, ?)",
                                       t["id"], time.time(), r["followers"], r.get("following"), r.get("likes"), r["videos"])
                n += 1
            except PermissionError:
                raise
            except Exception as e:
                log.warning("профиль %s не получен: %s", t["name"], str(e)[:120])
        return n

    async def run_once(self, force: bool = False) -> dict:
        s = self.app.s
        if not (s.stats_provider and s.stats_api_key):
            self.last = {**self.last, "ok": None, "message": "провайдер статистики не подключён"}
            return self.last
        tot = {"requests": 0, "matched": 0, "updated": 0, "rescued": 0, "accounts": 0}
        errors = []
        targets = [t for t in self.app.store.targets(enabled_only=True) if t["kind"] == "tiktok_bridge"]
        for t in targets:
            if not (force or self.due(t)):
                continue
            try:
                r = await self.sync_target(t)
                self.polled[t["id"]] = time.time()
                for k in ("requests", "matched", "updated", "rescued"):
                    tot[k] += r[k]
            except PermissionError as e:
                errors.append(str(e))
                break
            except Exception as e:
                errors.append(f"{t['name']}: {str(e)[:120]}")
        if not errors:
            try:
                tot["accounts"] = await self.refresh_accounts(self.provider(), targets)
            except PermissionError as e:
                errors.append(str(e))
        self.last = {"at": time.time(), "ok": not errors, "message": "; ".join(errors[:3]) or "готово", **tot}
        if errors:
            self.app.monitor.alert("stats", f"Статистика TikTok: {errors[0]}", every=6 * 3600)
        return self.last

    async def loop(self):
        while True:
            await asyncio.sleep(10 * 60)
            try:
                await self.run_once()
            except Exception:
                log.exception("синхронизация статистики не удалась")
