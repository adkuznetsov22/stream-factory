import asyncio
import re
import random
import logging
import time
from datetime import datetime, timezone, timedelta
from pathlib import Path
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from . import policy, publish

if TYPE_CHECKING:
    from .app import App

log = logging.getLogger(__name__)


BLOCKED_STATES = ('paused', 'limited', 'banned')
AUTO_PAUSE_ERRORS = 3


class Publisher:
    """Per-target publication queue: auto-picks the best fresh clip within each target's rules."""

    def __init__(self, app: "App"):
        self.app = app
        self.store = app.store
        self.busy: set[int] = set()
        self._claimed: dict[int, tuple[float, int]] = {}

    def seed_targets(self):
        if self.store.targets():
            return
        s = self.app.s
        seeds = [
            ("telegram", "Telegram", {"bot_token": s.telegram_bot_token, "chat_id": s.telegram_chat_id},
             dict(daily_limit=100, min_score=8, min_interval_min=5)),
            ("vk", "VK", {"access_token": s.vk_access_token, "group_id": s.vk_group_id},
             dict(daily_limit=50, min_score=9, min_interval_min=10)),
            ("youtube", "YouTube Shorts", {"client_id": s.youtube_client_id, "client_secret": s.youtube_client_secret,
                                           "refresh_token": s.youtube_refresh_token, "privacy": s.youtube_privacy},
             dict(daily_limit=6, min_score=12, min_interval_min=60)),
        ]
        for kind, name, cfg, limits in seeds:
            if any(v for k, v in cfg.items() if k != "privacy"):
                self.store.add_target(kind=kind, name=name, config=cfg, enabled=0, **limits)

    # ---- rules -------------------------------------------------------------------
    def _now_local(self) -> datetime:
        return datetime.now(ZoneInfo(self.app.s.timezone))

    def quiet_until(self, t: dict) -> float | None:
        qf, qt = t.get("quiet_from"), t.get("quiet_to")
        if qf is None or qt is None or qf == qt:
            return None
        now = self._now_local()
        h = now.hour
        quiet = (qf <= h < qt) if qf < qt else (h >= qf or h < qt)
        if not quiet:
            return None
        end = now.replace(hour=qt, minute=0, second=0, microsecond=0)
        if end <= now:
            end += timedelta(days=1)
        return end.timestamp()

    def _stats(self, t: dict) -> dict:
        return self.store.row(
            "SELECT COUNT(*) AS n, MAX(done_at) AS last, MIN(done_at) AS first FROM publications "
            "WHERE target_id = ? AND status = 'done' AND done_at > ?", t["id"], time.time() - 86400)

    def candidates(self, t: dict, limit: int = 1) -> list[dict]:
        rows = self.store.rows(
            "SELECT id, login, score, judge, safety, edit FROM clips c WHERE status IN ('ready', 'published') AND manual = 0 "
            "AND duplicate_of IS NULL AND path IS NOT NULL AND score >= ? AND created_at >= ? "
            "AND COALESCE(c.project_id, 1) = COALESCE(?, 1) AND NOT EXISTS "
            "(SELECT 1 FROM publications p WHERE p.clip_id = c.id AND p.target_id = ?) "
            "AND (SELECT COUNT(*) FROM publications p WHERE p.clip_id = c.id AND p.status IN ('queued', 'publishing', 'done')) < ? "
            "AND NOT EXISTS (SELECT 1 FROM publications p WHERE p.clip_id = c.id AND p.created_at > ?) "
            "ORDER BY score DESC LIMIT 200",
            t["min_score"], time.time() - self.app.s.max_publish_age_min * 60, t.get("project_id"), t["id"],
            self.app.s.max_targets_per_clip, time.time() - self.app.s.clip_stagger_min * 60)
        ok = []
        niche = self.niche(t)
        no_official = self.app.cfg(t.get("project_id")).no_official_auto
        for r in rows:
            if niche and r["login"].lower() not in niche:
                continue
            if no_official and isinstance(r.get("edit"), dict) and r["edit"].get("broadcast") == "official":
                continue   # the official tournament feed: rights risk, a human decides
            d = policy.decide(t.get("policy"), r)
            if d["action"] == "allow":
                ok.append({**r, "rank": d["rank"]})
        ok.sort(key=lambda r: -r["rank"])
        explore = policy.normalize(t.get("policy"))["explore"]
        if len(ok) > 1 and random.random() < explore:
            pick = random.choice(ok[1:])
            ok = [{**pick, "explore": True}] + [r for r in ok if r["id"] != pick["id"]]
        return ok[:limit]

    def plan(self, t: dict) -> dict:
        """Cached for a few seconds: computing it scans candidate clips and the panel asks for it constantly."""
        key = (t["id"], t["enabled"], t["mode"], t.get("acct_state"), t["daily_limit"], t.get("min_score"), t.get("min_interval_min"),
               t.get("quiet_from"), t.get("quiet_to"), self.app.s.publish_paused, t["id"] in self.busy)
        if not hasattr(self, "_plan_cache"):
            self._plan_cache = {}
        hit = self._plan_cache.get(key)
        if hit and time.time() - hit[0] < 5:
            return hit[1]
        out = self._plan(t)
        self._plan_cache[key] = (time.time(), out)
        return out

    def _plan(self, t: dict) -> dict:
        now = time.time()
        queued = self.store.row("SELECT COUNT(*) AS n FROM publications WHERE target_id = ? AND status = 'queued'",
                                t["id"])["n"]
        st = self._stats(t)
        base = {"today": st["n"], "queued": queued, "at": None}
        if not t["enabled"]:
            return {**base, "state": "off", "reason": "площадка выключена"}
        if t.get("acct_state") in BLOCKED_STATES:
            return {**base, "state": "account", "reason": {"paused": "аккаунт на паузе", "limited": "аккаунт ограничен платформой",
                                                           "banned": "аккаунт заблокирован"}[t["acct_state"]]}
        if self.app.s.publish_paused:
            return {**base, "state": "paused", "reason": "вся публикация на паузе"}
        if t["id"] in self.busy:
            return {**base, "state": "publishing", "reason": "идёт загрузка", "at": now}
        q = self.quiet_until(t)
        if q:
            return {**base, "state": "quiet", "reason": "тихие часы", "at": q}
        if queued:
            return {**base, "state": "ready", "reason": f"в очереди {queued}", "at": now}
        if t["mode"] != "auto":
            return {**base, "state": "manual", "reason": "ждёт клипов, отправленных вручную"}
        if st["n"] >= t["daily_limit"]:
            return {**base, "state": "limit", "reason": "дневной лимит исчерпан", "at": st["first"] + 86400}
        if st["last"] and now - st["last"] < t["min_interval_min"] * 60:
            return {**base, "state": "interval", "reason": "пауза между постами",
                    "at": st["last"] + t["min_interval_min"] * 60}
        if not self.candidates(t):
            return {**base, "state": "waiting",
                    "reason": f"нет клипов с баллом ≥ {t['min_score']:g} за {self.app.s.max_publish_age_min} мин"}
        return {**base, "state": "ready", "reason": "есть подходящий клип", "at": now}

    # ---- loop --------------------------------------------------------------------
    def tick(self) -> list[asyncio.Task]:
        tasks = []
        if self.app.s.publish_paused:
            return tasks
        for t in self.store.targets(enabled_only=True):
            if t["id"] in self.busy or self.quiet_until(t) or t["kind"] == "tiktok_bridge" or t.get("acct_state") in BLOCKED_STATES:
                continue
            pub = self.store.row("SELECT id, clip_id FROM publications WHERE target_id = ? AND status = 'queued' "
                                 "ORDER BY id LIMIT 1", t["id"])
            if not pub and t["mode"] == "auto" and self.plan(t)["state"] == "ready":
                c = self.candidates(t)
                pub_id = c and self.store.add_publication(c[0]["id"], t["id"])
                pub = pub_id and {"id": pub_id, "clip_id": c[0]["id"]}
            if pub:
                c0 = self.store.clip(pub["clip_id"])
                if c0 and c0["path"] and self.en_ready(t, pub["id"], c0):
                    continue
                self.busy.add(t["id"])
                tasks.append(asyncio.create_task(self._publish(t, pub["id"], pub["clip_id"])))
        return tasks

    def check_bridge_alive(self):
        """Posts wait for a local bridge: say so, per computer, when it has been silent for 5 minutes while something is queued for its accounts."""
        bridges = self.store.get_settings().get("_bridges") or {}
        owner = {str(a.get("id")): b for b, v in bridges.items() for a in v.get("accounts", [])}
        waiting: dict = {}
        for p in self.store.rows("SELECT t.config FROM publications p JOIN targets t ON t.id = p.target_id "
                                 "WHERE t.kind = 'tiktok_bridge' AND p.status IN ('queued', 'publishing')"):
            bid = owner.get(str((p["config"] or {}).get("account_id")), "")
            waiting[bid] = waiting.get(bid, 0) + 1
        last = (self.store.get_settings().get("_bridge_state") or {}).get("ts")
        for bid, n in waiting.items():
            ts = bridges[bid]["ts"] if bid in bridges else last
            if not ts or time.time() - ts > 300:
                who = f" «{bid}»" if bid else ""
                self.app.monitor.alert(f"bridge:{bid}", f"Мост DeadSouls{who} не на связи, в очереди публикаций: {n}. Запущен ли мост и открыт ли DeadSouls на этом компьютере?")

    async def retry_failed(self):
        """A DeadSouls "job_failed" is not a verdict: the post often did go out (the phone could not close TikTok's "turn on notifications" window afterwards).
        After a pause the account's profile is checked: a found post counts as published; only then, if it is not there, the clip is queued again (while attempts
        remain) or the failure is final and counts towards pausing the account. One account at a time."""
        s = self.app.s
        now = time.time()
        rows = self.store.rows(
            "SELECT p.id, p.clip_id, p.target_id, p.attempts, p.error, c.path FROM publications p JOIN clips c ON c.id = p.clip_id WHERE p.status = 'error' "
            "AND p.error LIKE '%job_failed%' AND p.error NOT LIKE '%повторы исчерпаны%' AND p.error NOT LIKE '%[проверено]%' AND p.done_at IS NOT NULL AND p.done_at < ? AND p.done_at > ? ORDER BY p.id",
            now - s.retry_after_min * 60, now - 6 * 3600)
        seen = set()
        for p in rows:
            t = self.store.target(p["target_id"])
            if not t or t["id"] in seen:
                continue
            seen.add(t["id"])
            if self.app.stats.provider():
                try:
                    await self.app.stats.sync_target(t)
                except Exception:
                    log.debug("проверка профиля после сбоя не удалась", exc_info=True)
                if self.store.row("SELECT status FROM publications WHERE id = ?", p["id"])["status"] != "error":
                    continue   # the post was found on the profile: it did go out
            if (p["attempts"] or 0) >= 1 + max(s.publish_retries, 0) or not p["path"] or not Path(p["path"]).exists():
                self.store.update_publication(p["id"], error=f"{p['error']} [проверено] поста в профиле нет, повторы исчерпаны"[:500])
                self.note_outcome(t["id"], False, p["error"])
                continue
            self.store.update_publication(p["id"], status="queued", error=None)
            self.store.add_trace(p["clip_id"], "publish", f"Повтор публикации {(p['attempts'] or 0) + 1} из {1 + s.publish_retries}: поста в профиле нет", "queue", target=t["id"])

    def expire_stale(self):
        """A queued post whose file is gone (storage period) or that has waited over a day will never go out: say so instead of hanging in the queue."""
        now = time.time()
        for p in self.store.rows("SELECT p.id, p.created_at, c.path FROM publications p JOIN clips c ON c.id = p.clip_id WHERE p.status = 'queued'"):
            if not p["path"] or not Path(p["path"]).exists():
                self.store.update_publication(p["id"], status="error", error="файл клипа уже удалён по сроку хранения, публикация невозможна")
            elif now - p["created_at"] > 24 * 3600:
                self.store.update_publication(p["id"], status="error", error="пробыла в очереди больше суток, клип устарел")

    @staticmethod
    def niche(t: dict) -> set[str]:
        """An account with a niche takes only clips of these streamers (comma separated nicks); empty = any."""
        return {x.strip().lower() for x in re.split(r"[,\s]+", t.get("niche") or "") if x.strip()}

    def last_use(self, target_id: int) -> float:
        r = self.store.row("SELECT MAX(created_at) AS t FROM publications WHERE target_id = ? AND status != 'deleted'", target_id)
        return (r or {}).get("t") or 0.0

    def carousel_pick(self, project_id, n: int = 1, exclude=(), clip_id: int | None = None, login: str | None = None) -> list[int]:
        """The next accounts in the round: the one that posted longest ago goes first, one video per account, then the next.
        Accounts that cannot take a post now (paused, limit reached, quiet hours, off) are skipped."""
        busy_states = {"off", "account", "paused", "quiet", "limit"}
        rows = []
        for t in self.store.targets(enabled_only=True, project_id=project_id or 0):
            if t["kind"] != "tiktok_bridge" or t["id"] in exclude:
                continue
            if clip_id and self.store.row("SELECT 1 AS x FROM publications WHERE clip_id = ? AND target_id = ?", clip_id, t["id"]):
                continue
            state = self.plan(t)["state"]
            if state in busy_states:
                continue
            niche = self.niche(t)
            if niche and login and login.lower() not in niche:
                continue
            rows.append((state == "interval", not (niche and login), self.last_use(t["id"]), t["id"]))
        rows.sort()
        return [r[3] for r in rows[:max(n, 0)]]

    def bridge_next(self, owned: set | None = None) -> dict | None:
        """Next post for the local DeadSouls bridge: one account, one clip. A clip may go to up to max_targets_per_clip accounts, clip_stagger_min apart."""
        if self.app.s.publish_paused:
            return None
        for t in sorted(self.store.targets(enabled_only=True), key=lambda x: self.last_use(x["id"])):
            if t["kind"] != "tiktok_bridge" or t["id"] in self.busy or self.quiet_until(t) or t.get("acct_state") in BLOCKED_STATES:
                continue
            if owned is not None and str(t["config"].get("account_id", "")) not in owned:
                continue
            if self.store.row("SELECT 1 AS x FROM publications WHERE target_id = ? AND status = 'publishing'", t["id"]):
                continue
            queued = self.store.rows("SELECT p.id, p.clip_id FROM publications p WHERE p.target_id = ? AND p.status = 'queued' "
                                     "AND (SELECT COUNT(*) FROM publications q WHERE q.clip_id = p.clip_id AND q.id != p.id "
                                     "AND q.status IN ('publishing', 'done')) < ? ORDER BY p.id LIMIT 20",
                                     t["id"], max(self.app.s.max_targets_per_clip, 1))
            wait = self.app.s.clip_stagger_min * 60
            pub = next((r for r in queued if (self._claimed.get(r["clip_id"]) or (0, r["id"]))[1] == r["id"]
                        or time.time() - self._claimed[r["clip_id"]][0] >= wait), None)
            if not pub and t["mode"] == "auto" and self.plan(t)["state"] == "ready":
                for c in self.candidates(t, limit=20):
                    if not self.store.row("SELECT 1 AS x FROM publications WHERE clip_id = ?", c["id"]):
                        pub_id = self.store.add_publication(c["id"], t["id"])
                        pub = pub_id and {"id": pub_id, "clip_id": c["id"]}
                        break
            clip = pub and self.store.clip(pub["clip_id"])
            if not clip or not clip["path"] or not Path(clip["path"]).exists():
                continue
            if self.en_ready(t, pub["id"], clip):
                continue
            attempts = (self.store.row("SELECT attempts FROM publications WHERE id = ?", pub["id"])["attempts"] or 0) + 1
            self.store.update_publication(pub["id"], status="publishing", attempts=attempts, error=None)
            self._claimed[pub["clip_id"]] = (time.time(), pub["id"])
            self.store.add_trace(pub["clip_id"], "publish", f"Отдан мосту: {t['name']}", None, attempt=attempts, scheduled=bool(self.store.row("SELECT scheduled_at FROM publications WHERE id = ?", pub["id"])["scheduled_at"]))
            variant, clip = self.pick_variant(pub["id"], clip, t.get("lang") or "ru")
            self.store.update_publication(pub["id"], variant=variant)
            post = self.post_for(t, clip)
            prof = self.app.profile(clip["login"])
            tags = self.tags_for(clip, t)
            sched = self.store.row("SELECT scheduled_at FROM publications WHERE id = ?", pub["id"])["scheduled_at"]
            run_at = datetime.fromtimestamp(sched, timezone.utc).isoformat().replace("+00:00", "Z") if sched and sched > time.time() + 60 else None
            return {"pub_id": pub["id"], "attempt": attempts, "device_pool": t["config"].get("device_pool") or None, "lang": t.get("lang") or "ru",
                    "clip_id": clip["id"], "target_id": t["id"], "target": t["name"],
                    "account_id": str(t["config"].get("account_id", "")), "caption": post["caption"],
                    "hashtags": " ".join(x if x.startswith("#") else "#" + x for x in tags)[:480],
                    "title": post["title"], "run_at": run_at}
        return None

    def note_outcome(self, target_id: int, ok: bool, error: str | None = None):
        """Consecutive failures pause the account by themselves; one success resets the count."""
        t = self.store.target(target_id)
        if not t:
            return
        streak = 0 if ok else (t.get("error_streak") or 0) + 1
        fields = {"error_streak": streak}
        if streak >= AUTO_PAUSE_ERRORS and t.get("acct_state") not in BLOCKED_STATES:
            fields["acct_state"] = "paused"
            self.app.account_agent.event(target_id, "state", f"Автопауза: {streak} ошибок публикации подряд ({(error or '')[:160]})", True)
            self.app.monitor.alert(f"pause:{target_id}", f"Аккаунт «{t['name']}» поставлен на паузу: {streak} ошибок подряд ({(error or '')[:200]})")
        self.store.update_target(target_id, **fields)

    def bridge_result(self, pub_id: int, ok: bool, url: str | None, error: str | None, retry: bool = False, job_id: str | None = None):
        pub = self.store.row("SELECT * FROM publications WHERE id = ?", pub_id)
        if not pub or pub["status"] != "publishing":
            raise ValueError("публикация не ожидает результата")
        if job_id:
            self.store.update_publication(pub_id, remote=job_id)
        if retry:
            self.store.update_publication(pub_id, status="queued", error=(error or "DeadSouls недоступен, повтор позже")[:500])
        elif ok:
            self.store.update_publication(pub_id, status="done", url=url, done_at=time.time(), error=None)
            self.store.update(pub["clip_id"], status="published")
            self.store.add_trace(pub["clip_id"], "publish", "Опубликовано", "ok", target=pub["target_id"], url=url)
            self.note_outcome(pub["target_id"], True)
        else:
            self.store.update_publication(pub_id, status="error", error=(error or "ошибка моста")[:500], done_at=time.time())
            self.store.add_trace(pub["clip_id"], "publish", "Публикация не удалась", "error", target=pub["target_id"], error=(error or "")[:300])
            self.note_outcome(pub["target_id"], False, error)
            self.app.monitor.alert(f"pub:{pub['target_id']}", f"Мост не опубликовал: {(error or '')[:300]}")

    async def loop(self):
        for p in self.store.rows("SELECT id FROM publications WHERE status = 'publishing' AND remote IS NULL"):
            self.store.update_publication(p["id"], status="error", error="прервано перезапуском")
        last_check = 0.0
        last_agent = time.time()
        while True:
            try:
                self.tick()
                if time.time() - last_check > 60:
                    last_check = time.time()
                    self.check_bridge_alive()
                    if time.time() - last_agent > 3600:
                        last_agent = time.time()
                        self.app.account_agent.run_once()
            except Exception:
                log.exception("publish loop failed")
            await asyncio.sleep(3)

    def en_ready(self, t: dict, pub_id: int, clip: dict) -> str | None:
        """None when the clip can be posted to this account now; otherwise the reason it waits (and the English rendition is requested)."""
        if (t.get("lang") or "ru") != "en" or (Path(clip["path"]).parent / "clip_en.mp4").exists():
            return None
        err = (clip["meta"] or {}).get("en_error")
        if err:
            self.store.update_publication(pub_id, status="error", error=f"английская версия не собралась: {err}", done_at=time.time())
            return "английская версия не собралась"
        self.app.request_en(clip["id"])
        self.store.update_publication(pub_id, error="собирается английская версия")
        return "собирается английская версия"

    def clip_file(self, t: dict, clip: dict) -> Path:
        d = Path(clip["path"]).parent
        return d / "clip_en.mp4" if (t.get("lang") or "ru") == "en" else Path(clip["path"])

    def pick_variant(self, pub_id: int, clip: dict, lang: str = "ru") -> tuple[int, dict]:
        """A/B headlines: publications of one clip rotate through the original title and the judge's alternatives."""
        meta = dict(clip["meta"] or {})
        if lang == "en" and meta.get("en"):
            return 0, {**clip, "meta": {**meta, **{k: v for k, v in meta["en"].items() if v}}}
        titles = [meta.get("title", "")] + [x for x in meta.get("alt_titles") or [] if x]
        variant = pub_id % len(titles)
        if variant:
            meta["title"] = titles[variant]
            alts = [x for x in meta.get("alt_descriptions") or [] if x]
            if len(alts) >= variant:
                meta["description"] = alts[variant - 1]
        return variant, {**clip, "meta": meta}

    def tags_for(self, clip: dict, t: dict) -> list[str]:
        """Project tags, the streamer's own, the account's rubric; for esports also the streamer's nick and the teams read from the match plaque (minimal set)."""
        prof = self.app.profile(clip["login"])
        tags = list(self.app.cfg(clip.get("project_id")).hashtags) + list(prof.get("hashtags") or []) + list((t.get("rubric") or {}).get("tags") or [])
        if self.app.project_ctx(clip.get("project_id")).get("want_context"):
            tags.append("#" + re.sub(r"\W", "", clip["login"]))
            ctx = ((clip.get("edit") or {}).get("context") or "")
            if not re.search(r"\bvs\b", ctx, re.IGNORECASE):   # the plaque may be missing: the teams are usually named in the text itself ("FaZe vs GOSH", "NAVI против Spirit")
                m = re.search(r"\b([A-Za-z][\w.]{1,19})\s+(?:vs\.?|против)\s+([A-Za-z][\w.]{1,19})", f"{(clip.get('meta') or {}).get('title', '')} {(clip.get('meta') or {}).get('description', '')}", re.IGNORECASE)
                ctx = f"{m.group(1)} vs {m.group(2)}" if m else ""
            for side in re.split(r"\s+vs\.?\s+", ctx, flags=re.IGNORECASE)[:2] if re.search(r"\bvs\b", ctx, re.IGNORECASE) else []:
                name = re.sub(r"[\d:·.,|()\-–—]+$", "", re.sub(r"^[\d:·.,|()\-–—\s]+", "", side)).strip()
                name = re.sub(r"\s*[·|].*$", "", name).strip()
                if 1 < len(name) <= 24:
                    tags.append("#" + re.sub(r"\W", "", name))
        seen, out = set(), []
        for x in tags:
            x = x if x.startswith("#") else "#" + x
            if len(x) > 1 and x.lower() not in seen:
                seen.add(x.lower())
                out.append(x)
        return out

    def post_for(self, t: dict, clip: dict) -> dict:
        prof = self.app.profile(clip["login"])
        name = prof.get("display_name") or clip["login"]
        meta = dict(clip["meta"] or {})
        q = (clip.get("edit") or {}).get("question")
        if q and q not in (meta.get("description") or ""):
            meta["description"] = f"{(meta.get('description') or '').rstrip()}\n\n{q}".strip()
        return publish.build_post(t["kind"], t.get("caption"), meta, clip["login"], name, self.tags_for(clip, t),
                                  self.app.project_ctx(clip.get("project_id"))["topic"])

    async def _publish(self, t: dict, pub_id: int, clip_id: int):
        try:
            clip = self.store.clip(clip_id)
            self.store.update_publication(pub_id, status="publishing")
            if not clip or not clip["path"] or not Path(clip["path"]).exists():
                raise RuntimeError("файл клипа удалён")
            variant, clip = self.pick_variant(pub_id, clip, t.get("lang") or "ru")
            self.store.update_publication(pub_id, variant=variant)
            res = await publish.PUBLISHERS[t["kind"]](self.app.http, t["config"], self.clip_file(t, clip),
                                                      self.post_for(t, clip))
            self.store.update_publication(pub_id, status="done", url=res.get("url"), remote=res.get("remote"),
                                          done_at=time.time(), error=None)
            self.store.update(clip_id, status="published")
            self.note_outcome(t["id"], True)
            log.info("опубликовано #%d → %s: %s", clip_id, t["name"], res.get("url") or "ok")
        except Exception as e:
            log.error("публикация #%d → %s не удалась: %s", clip_id, t["name"], e)
            self.store.update_publication(pub_id, status="error", error=str(e)[:500], done_at=time.time())
            self.note_outcome(t["id"], False, str(e))
            self.app.monitor.alert(f"pub:{t['id']}", f"Публикация в «{t['name']}» не удалась: {str(e)[:300]}")
        finally:
            self.busy.discard(t["id"])

    async def delete(self, pub_id: int):
        p = self.store.row("SELECT * FROM publications WHERE id = ?", pub_id)
        t = self.store.target(p["target_id"]) if p else None
        if not p or not t or p["status"] != "done" or not p["remote"]:
            raise RuntimeError("пост не найден или не опубликован")
        await publish.DELETERS[t["kind"]](self.app.http, t["config"], p["remote"])
        self.store.update_publication(pub_id, deleted=1, status="deleted")
        log.info("пост #%d удалён с «%s»", p["clip_id"], t["name"])

    async def views_loop(self):
        while True:
            await asyncio.sleep(900)
            targets = {t["id"]: t for t in self.store.targets()}
            for p in self.store.rows("SELECT * FROM publications WHERE status = 'done' AND done_at > ?",
                                     time.time() - 3 * 86400):
                t = targets.get(p["target_id"])
                if not t or not p["remote"] or t["kind"] == "telegram":
                    continue
                try:
                    views = await publish.VIEWS[t["kind"]](self.app.http, t["config"], p["remote"])
                    if views is not None:
                        self.store.update_publication(p["id"], views=views, views_at=time.time())
                except Exception as e:
                    log.debug("views %s: %s", p["id"], e)
