import asyncio
import json
import random
import re
import logging
import secrets
import shutil
import time
from collections import deque
from dataclasses import asdict
from pathlib import Path

import httpx
from pydantic import TypeAdapter

from .audio import loudness_per_second
from .auth import hash_password, load_secret
from .brain import Brain
from .chat import ChatMonitor
from .config import EDITABLE, Settings
from .detector import Detector, Moment
from .discovery import discover
from .ingest import Recorder, Segment
from .monitor import Monitor
from .policy import heuristic_safety
from .judge import merge_safety, safe_judge, safe_verify_clean
from .titles import PROFANITY, clean, fallback
from .publisher import Publisher
from .render import LAYOUTS, RenderSpec, profanity_mutes, Transcriber, cut_source, grab_frame, render_clip
from .store import COST_SQL, Store
from . import profiles
from . import analytics
from .accounts import AccountAgent
from .critic import critique
from .quality import leading_silence, snap_to_speech, black_spans, black_total, clean_window
from .titles import make_meta
from .stats_sync import StatsSync
from . import topclips
from .subs import correct_lines
from .video import safe_describe, scan as video_scan
from .translate import translate
from .twitch import LiveStream, live_users


def _iso_ts(iso: str) -> float:
    from datetime import datetime
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).timestamp()

log = logging.getLogger(__name__)


class LogBuffer(logging.Handler):
    def __init__(self, size: int = 2000):
        super().__init__(logging.INFO)
        self.records: deque[dict] = deque(maxlen=size)

    def emit(self, record: logging.LogRecord):
        msg = record.getMessage()
        if record.exc_info and record.levelno >= logging.ERROR:
            msg += f" ({record.exc_info[1]!r})"[:400]
        self.records.append({"ts": record.created, "level": record.levelname, "name": record.name, "msg": msg})


def teaser_at(base: float, hook_at, trim: tuple[float, float]) -> list[float] | None:
    """Cold-open window around the moment the judge named the strongest; None when it is too early to be a teaser."""
    try:
        h = base + float(hook_at)
    except (TypeError, ValueError):
        return None
    return [round(h - 1.0, 2), round(h + 2.0, 2)] if trim[0] + 6 <= h <= trim[1] - 3 else None


class _ProjectView:
    """Settings as seen by one channel: global values with its project's overrides, re-read on every access."""
    def __init__(self, app: "App", project_id):
        self._app, self._project_id = app, project_id

    def __getattr__(self, name):
        return getattr(self._app.cfg(self._project_id()), name)


class Channel:
    def __init__(self, stream: LiveStream, app: "App", project_ids: list[int] | None = None):
        self.stream = stream
        self.project_ids = list(project_ids or [])
        self.misses = 0
        self.started = time.time()
        self.last_preview = 0.0
        self.chat = ChatMonitor(stream.login, keep_seconds=app.s.buffer_seconds)
        self.detector = Detector(stream.login, self.chat, _ProjectView(app, lambda: self.project_id),
                                 sensitivity=lambda: app.profile(stream.login).get("sensitivity") or 1.0)
        self.recorder = Recorder(stream.login, app.s, on_segment=app.on_segment, quality=app.s.quality if stream.viewers >= app.s.hq_min_viewers else app.s.quality_low)
        self.tasks = [asyncio.create_task(self.recorder.run()), asyncio.create_task(self.chat.run())]

    @property
    def project_id(self) -> int | None:
        """The primary project: the one that tunes detection; every project in project_ids gets its own clip of a moment."""
        return self.project_ids[0] if self.project_ids else None

    async def stop(self):
        await self.recorder.stop()
        await self.chat.stop()
        for t in self.tasks:
            t.cancel()


class App:
    def __init__(self, s: Settings):
        self.s = s
        self.channels: dict[str, Channel] = {}
        self._cfg: dict = {}
        self._spent: dict = {}
        self._examples: dict = {}
        self.en_pending: set[int] = set()
        self.queue: asyncio.PriorityQueue = asyncio.PriorityQueue()
        self._seq = 0
        self.render_sem = asyncio.Semaphore(max(1, s.render_parallel))
        self.review_sem = asyncio.Semaphore(2)
        self.seg_sem = asyncio.Semaphore(4)
        self.scan_sem = asyncio.Semaphore(2)
        self.scan_last: dict[str, float] = {}
        self.scan_usd = (0.0, "")
        self.rendering: set[int] = set()
        s.data_dir.mkdir(parents=True, exist_ok=True)
        self.secret = load_secret(s.data_dir, s.secret_key)
        self.store = Store(s.data_dir / "clips.db", self.secret)
        self.transcriber = Transcriber(s)
        self.http = httpx.AsyncClient()
        self.logs = LogBuffer()
        logging.getLogger("live_clipper").addHandler(self.logs)
        self.discovery_kick = asyncio.Event()
        self.previews = s.data_dir / "previews"
        self.previews.mkdir(parents=True, exist_ok=True)
        self._migrate_settings()
        self.apply_settings(self.store.get_settings(), save=False)
        self.default_project_id = self.store.default_project(
            "GTA 6", s.game_name, s.language, s.min_viewers, s.max_streams, s.auto_discover)
        self.reload_profiles()
        self.publisher = Publisher(self)
        self.account_agent = AccountAgent(self)
        self.monitor = Monitor(self)
        self.brain = Brain(self)
        self.stats = StatsSync(self)
        self.publisher.seed_targets()
        self._migrate_legacy()
        self._recover_interrupted()
        self._bootstrap_owner()

    def _recover_interrupted(self):
        """A restart kills the render queue: clips left in 'rendering' would hang forever. Built ones become ready, the rest expire."""
        for c in self.store.rows("SELECT id, path, source, reasons, score FROM clips WHERE status IN ('rendering', 'detected')"):
            if c["path"] and Path(c["path"]).exists():
                self.store.update(c["id"], status="ready")
                continue
            slug = (c["reasons"] or {}).get("twitch_clip") if c["source"] == "twitch_clip" and isinstance(c["reasons"], dict) else None
            vc = slug and self.store.row("SELECT login, title, duration, views FROM viewer_clips WHERE slug = ?", slug)
            if vc:   # a ready-made viewer clip can simply be downloaded again
                self.store.update(c["id"], status="detected")
                self.enqueue(("ext", c["id"], {"slug": slug, "login": vc["login"], "title": vc["title"], "views": vc["views"], "duration": vc["duration"]}, time.time()), 1 - (c["score"] or 0) / 100)
            else:
                self.store.update(c["id"], status="expired", error="сборку прервал перезапуск сервиса, момент потерян")

    # ---- settings / streamer profiles ------------------------------------------
    def apply_settings(self, values: dict, save: bool = True) -> dict:
        clean = {k: TypeAdapter(Settings.model_fields[k].annotation).validate_python(v)
                 for k, v in values.items() if k in EDITABLE}
        if "layout" in clean and clean["layout"] not in LAYOUTS:
            raise ValueError(f"layout: {', '.join(LAYOUTS)}")
        for k, v in clean.items():
            setattr(self.s, k, v)
        if save and clean:
            self.store.set_settings(clean)
            self.discovery_kick.set()
        return clean

    def _migrate_settings(self):
        stored = self.store.get_settings()
        if self.store.streamers() or stored.get("_streamers_migrated"):
            return
        for login in stored.get("whitelist", self.s.whitelist):
            self.store.upsert_streamer(login, list="white")
        for login in stored.get("blacklist", self.s.blacklist):
            self.store.upsert_streamer(login, list="black")
        for login, rect in stored.get("facecam", self.s.facecam).items():
            self.store.upsert_streamer(login, facecam=rect, layout="facecam")
        self.store.set_settings({"_streamers_migrated": True})

    async def ensure_facecam(self, login: str, src: Path, at: float, span: tuple[float, float] | None = None):
        """Without a marked webcam the layout shows slivers of it at the frame edges: find it once a week, from several frames of the real stream.
        The rectangle comes from the overlay's own borders; the face-only guess is kept for small cams and never switches the layout by itself."""
        if self.profile(login).get("facecam") and not self.profile(login).get("facecam_auto"):
            return
        probes = self.store.get_settings().get("_facecam_probe") or {}
        if time.time() - probes.get(login, 0) < 7 * 86400:
            return
        probes[login] = time.time()
        self.store.set_settings({"_facecam_probe": probes})
        frames = []
        try:
            from .facecam import detect_facecam, detect_facecam_multi
            times = [at] if not span else [span[0] + (span[1] - span[0]) * f for f in (0.1, 0.3, 0.5, 0.7, 0.9)]
            for i, t in enumerate(times):
                frame = src.parent / f"probe{i}.jpg"
                await grab_frame(src, frame, 960, max(t, 0.0))
                frames.append(frame)
            rect = await asyncio.to_thread(detect_facecam_multi, frames)
            sure = bool(rect)
            if not rect:
                rect = await asyncio.to_thread(detect_facecam, frames[len(frames) // 2])
                if rect and rect[2] >= 0.22:
                    rect = None   # a big guess without borders is exactly the crop that cuts the match in half
        except Exception:
            log.warning("поиск вебки %s не удался", login, exc_info=True)
            return
        finally:
            for f in frames:
                f.unlink(missing_ok=True)
        if rect:
            self.store.upsert_streamer(login, facecam=rect, facecam_auto=1, **({"layout": "facecam"} if sure and rect[2] >= 0.22 else {}))
            self.reload_profiles()
            log.info("вебка %s найдена автоматически (%s): %s", login, "по границам" if sure else "по лицу", rect)

    def reload_profiles(self):
        self.profiles = {p["login"]: p for p in self.store.streamers()}
        self.memberships = self.store.memberships()
        for login, p in self.profiles.items():
            self.memberships.setdefault(login, {p.get("project_id") or self.default_project_id: p["list"]})
        self.s.whitelist = [k for k, m in self.memberships.items() if "white" in m.values()]
        self.s.blacklist = [k for k, m in self.memberships.items() if m and set(m.values()) == {"black"}]
        self.discovery_kick.set()

    def profile(self, login: str) -> dict:
        return self.profiles.get(login) or {}

    def _migrate_legacy(self):
        for c in self.store.rows("SELECT id, path FROM clips WHERE status = 'rendered'"):
            meta_file = Path(c["path"] or "").parent / "meta.json"
            meta = json.loads(meta_file.read_text()) if c["path"] and meta_file.exists() else None
            if meta:
                transcript = meta.pop("transcript", "")
                meta = {k: meta[k] for k in ("overlay", "title", "description") if k in meta}
                meta["description"] = meta.get("description", "").split("\n\nСтрим:")[0]
                self.store.update(c["id"], status="ready", meta=meta, transcript=transcript)
            else:
                self.store.update(c["id"], status="ready", path=None)

    def _bootstrap_owner(self):
        """The first start creates the owner 'admin' (password: LC_ADMIN_PASSWORD or data/admin_password.txt)."""
        if self.store.users():
            return
        password = self.s.admin_password or self._generated_password()
        self.store.add_user("admin", "Владелец", "owner", hash_password(password))
        log.warning("создан владелец: логин admin")

    async def backup_loop(self):
        while True:
            try:
                path = await asyncio.to_thread(self.store.backup, self.s.backup_keep)
                log.info("бэкап базы: %s", path.name)
            except Exception as e:
                log.exception("backup failed")
                self.monitor.alert("backup", f"Бэкап базы не удался: {str(e)[:200]}")
            await asyncio.sleep(max(self.s.backup_interval_hours, 0.1) * 3600)

    def _generated_password(self) -> str:
        path = self.s.data_dir / "admin_password.txt"
        if not path.exists():
            path.write_text(secrets.token_urlsafe(12))
            path.chmod(0o600)
        log.warning("LC_ADMIN_PASSWORD не задан: пароль админки лежит в %s", path)
        return path.read_text().strip()

    # ---- pipeline --------------------------------------------------------------
    async def on_segment(self, login: str, seg: Segment):
        ch = self.channels.get(login)
        if not ch:
            return
        try:
            try:
                await asyncio.wait_for(self.seg_sem.acquire(), 1.0)
            except asyncio.TimeoutError:
                return   # the box is busy: a missing second of loudness is cheaper than a growing backlog
            try:
                levels = await loudness_per_second(seg.path)
            finally:
                self.seg_sem.release()
            ch.detector.add_audio(seg.wall_start, levels)
            if time.time() - ch.last_preview > 10:
                ch.last_preview = time.time()
                await grab_frame(seg.path, self.previews / f"{login}.jpg")
        except Exception:
            log.debug("[%s] segment analysis failed", login, exc_info=True)

    def cfg(self, project_id) -> Settings:
        """Global settings with the project's own overrides (cached for a few seconds)."""
        pid = project_id or self.default_project_id
        hit = self._cfg.get(pid)
        if hit and time.time() - hit[0] < 5:
            return hit[1]
        project = self.store.project(pid)
        over = profiles.clean_overrides((project or {}).get("overrides"), LAYOUTS)
        if pid != self.default_project_id and "hashtags" not in over:
            over["hashtags"] = ["#shorts"]
        cfg = self.s.model_copy(update=over) if over else self.s
        self._cfg[pid] = (time.time(), cfg)
        return cfg

    def ai_spent_day(self, project_id) -> float:
        """USD the AI judge cost this project over the last 24 hours (cached for a minute)."""
        pid = project_id or self.default_project_id
        hit = self._spent.get(pid)
        if hit and time.time() - hit[0] < 60:
            return hit[1]
        usd = self.store.row(
            "SELECT COALESCE(SUM(%s), 0) AS usd FROM clips "
            "WHERE COALESCE(project_id, ?) = ? AND created_at > ?" % COST_SQL, self.default_project_id, pid, time.time() - 86400)["usd"]
        self._spent[pid] = (time.time(), usd)
        return usd

    def over_ai_budget(self, project_id) -> bool:
        budget = (self.store.project(project_id or self.default_project_id) or {}).get("ai_budget_day")
        return bool(budget) and self.ai_spent_day(project_id) >= budget

    def project_ctx(self, project_id) -> dict:
        pid = project_id or self.default_project_id
        ctx = profiles.context(self.store.project(pid))
        hit = self._examples.get(pid)
        if not hit or time.time() - hit[0] > 900:
            try:
                hit = (time.time(), analytics.examples(self.store, pid))
            except Exception:
                log.warning("примеры лучших заголовков не получены", exc_info=True)
                hit = (time.time(), [])
            self._examples[pid] = hit
        return {**ctx, "examples": hit[1]}

    def project_settings(self, project: dict) -> Settings:
        pid = project["id"]
        members = {login: m[pid] for login, m in self.memberships.items() if pid in m}
        return self.s.model_copy(update={
            "game_name": project["game_name"] or (self.s.game_name if pid == self.default_project_id else ""), "language": project["language"] or self.s.language,
            "min_viewers": project["min_viewers"], "max_streams": project["max_streams"],
            "auto_discover": bool(project["auto_discover"]),
            "whitelist": [login for login, lst in members.items() if lst == "white"],
            "blacklist": [login for login, lst in members.items() if lst == "black"],
        })

    async def discovery_loop(self):
        while True:
            try:
                streams: dict[str, tuple[LiveStream, list[int]]] = {}
                for project in self.store.projects():
                    for st in await discover(self.http, self.project_settings(project)):
                        streams.setdefault(st.login, (st, []))[1].append(project["id"])
                for login, (st, pids) in streams.items():
                    if login in self.profiles:
                        self.store.upsert_streamer(login, display_name=st.display_name, avatar=st.avatar,
                                                   last_live_at=time.time())
                    if login in self.channels:
                        ch = self.channels[login]
                        ch.stream, ch.misses, ch.project_ids = st, 0, pids
                    else:
                        log.info("старт записи %s (%d зрителей, проекты %s)", st.display_name, st.viewers, pids)
                        self.channels[login] = Channel(st, self, pids)
                blocked = set(self.s.blacklist)
                for login in list(self.channels):
                    if login not in streams:
                        ch = self.channels[login]
                        ch.misses += 1
                        if ch.misses >= self.s.drop_after_misses or login in blocked:
                            log.info("стоп записи %s", login)
                            await ch.stop()
                            del self.channels[login]
            except Exception:
                log.exception("discovery failed")
            self.discovery_kick.clear()
            try:
                await asyncio.wait_for(self.discovery_kick.wait(), self.s.discovery_interval)
            except TimeoutError:
                pass

    def _linked(self, a: str, b: str) -> bool:
        def mentions(x: str, y: str) -> bool:
            ch = self.channels.get(x)
            title = (ch.stream.title if ch else "").lower()
            other = self.channels.get(y)
            names = {y, other.stream.display_name.lower()} if other else {y}
            return any(n and n in title for n in names)
        return mentions(a, b) or mentions(b, a)

    def _dedup(self, clip_id: int, m: Moment):
        w = self.s.dedup_window
        for c in self.store.rows(
                "SELECT id, login, score, status FROM clips WHERE id != ? AND login != ? AND duplicate_of IS NULL "
                "AND ABS(moment_start - ?) < ? AND created_at > ?", clip_id, m.login, m.start, w, time.time() - 600):
            if not self._linked(m.login, c["login"]):
                continue
            if c["score"] >= m.score or c["status"] == "published":
                self.store.update(clip_id, duplicate_of=c["id"])
                log.info("момент #%d %s — дубль #%d %s (совместный стрим)", clip_id, m.login, c["id"], c["login"])
            else:
                self.store.update(c["id"], duplicate_of=clip_id)
                log.info("момент #%d %s — дубль #%d %s (совместный стрим)", c["id"], c["login"], clip_id, m.login)
            return

    def submit(self, m: Moment, manual: bool = False, source: str = "detector", project_id: int | None = None) -> int:
        """A moment becomes one clip per project that follows this stream (a streamer may take part in several projects);
        a manual clip goes to the given project or the primary one. Returns the id of the first clip."""
        ch = self.channels.get(m.login)
        chp = list(getattr(ch, "project_ids", None) or [])
        pids = [project_id] if project_id else (chp[:1] if manual else chp) or [self.default_project_id]
        first = 0
        for pid in pids:
            clip_id = self.store.add(m.login, m.start, m.end, m.score, manual=manual)
            self.store.update(clip_id, source="manual" if manual else source)
            reasons = {**m.reasons, "chat_sample": m.chat[-30:]}
            self.store.update(clip_id, reasons=reasons, stream_title=ch.stream.title if ch else None, project_id=pid)
            if not manual:
                self._dedup(clip_id, m)
            self.store.add_trace(clip_id, "detect", "Момент обнаружен", None, source="manual" if manual else source, score=m.score, project=pid,
                                 signals={k: v for k, v in m.reasons.items() if k != "chat_sample"}, chat_messages=len(m.chat), viewers=ch.stream.viewers if ch else None)
            self.enqueue(("new", clip_id, m, time.time()), -1e9 if manual else -m.score)
            log.info("момент #%d %s балл=%.1f проект %s%s", clip_id, m.login, m.score, pid, " (вручную)" if manual else "")
            first = first or clip_id
        return first

    def enqueue(self, item: tuple, priority: float):
        """Strongest moments are processed first; a clip somebody is waiting for goes ahead of all."""
        self._seq += 1
        self.queue.put_nowait((priority, self._seq, item))

    async def _critic_later(self, clip_id: int, video: Path, duration: float, overlay: str, lines: list[dict]):
        """Advisory critic runs after the clip is ready: it must not delay the clip by its own 10-15 seconds."""
        crit = await critique(self.http, self.s, video, duration, overlay, lines)
        c = self.store.clip(clip_id)
        if not crit or not c:
            return
        reasons = {**(c["reasons"] or {}), "critic": {k: crit[k] for k in ("score", "issues", "overlay_ok", "overlay_fix")}}
        self.store.add_trace(clip_id, "critic", "Критик посмотрел готовый ролик", None, score=crit["score"], issues=crit["issues"], overlay_fix=crit["overlay_fix"], note="советует, но не отсеивает")
        meta = {**(c["meta"] or {}), "cost_critic": crit["cost"]} if crit["cost"] else c["meta"]
        self.store.update(clip_id, reasons=reasons, meta=meta)

    def request_en(self, clip_id: int):
        """Queue the English rendition of a clip (once); it is built only when an English account is about to post it."""
        if clip_id not in self.en_pending:
            self.en_pending.add(clip_id)
            self.enqueue(("en", clip_id, None, time.time()), -1e8)

    async def process_en(self, clip_id: int):
        import dataclasses
        c = self.store.clip(clip_id)
        meta = dict(c["meta"] or {})
        src = Path(c["src_path"]) if c["src_path"] else None
        try:
            if not src or not src.exists():
                raise RuntimeError("исходник клипа уже удалён: английскую версию собрать нельзя")
            tr = await translate(self.http, self.s, meta, c["subs"] or [], self.project_ctx(c.get("project_id"))["glossary"])
            meta["en"] = {"title": tr["title"], "overlay": tr["overlay"], "description": tr["description"]}
            meta["cost_en"] = (meta.get("cost_en") or 0) + (tr["cost"] or 0)
            meta.pop("en_error", None)
            self.store.update(clip_id, meta=meta)
            lines = [{"start": ln["start"], "end": ln["end"], "text": t} for ln, t in zip(c["subs"] or [], tr["lines"])]
            spec = dataclasses.replace(self.spec(c), overlay=tr["overlay"], lines=lines)
            async with self.render_sem:
                await render_clip(self.s, src.parent, spec, out="clip_en")
            log.info("клип #%d: английская версия готова", clip_id)
        except Exception as e:
            log.exception("клип #%d: английская версия не собралась", clip_id)
            meta["en_error"] = str(e)[:300]
            self.store.update(clip_id, meta=meta)
        finally:
            self.en_pending.discard(clip_id)

    def manual_clip(self, login: str, seconds: float, project_id: int | None = None) -> int:
        ch = self.channels.get(login)
        if not ch or not ch.recorder.segments:
            raise KeyError(login)
        end = ch.recorder.latest_wall
        start = max(end - seconds, ch.recorder.segments[0].wall_start)
        m = Moment(login, end - 5, end - 2, round(ch.detector.last_score, 2), start, end,
                   ch.chat.messages_between(start, end), {"manual": True})
        return self.submit(m, manual=True, project_id=project_id)

    def rerender(self, clip_id: int, edit: dict):
        self.store.update(clip_id, status="rendering", edit=edit, updated_at=time.time())
        self.enqueue(("edit", clip_id, None, time.time()), -1e9)

    async def detect_loop(self):
        while True:
            for ch in list(self.channels.values()):
                m = ch.detector.tick()
                if time.time() - ch.started > 60:
                    self.brain.log_second(ch, int(time.time()))
                if m:
                    self.submit(m)
            await asyncio.sleep(1)

    async def render_worker(self):
        while True:
            _, _, (kind, clip_id, m, queued_at) = await self.queue.get()
            if kind == "new" and time.time() - queued_at > self.s.max_render_queue_sec:
                self.store.update(clip_id, status="expired", error="момент устарел в очереди рендера, клип не собирался")
                self.store.add_trace(clip_id, "queue", "Момент устарел в очереди", "reject", waited_s=round(time.time() - queued_at), limit_s=self.s.max_render_queue_sec)
                log.info("клип #%d пропущен: ждал рендер %.0f с", clip_id, time.time() - queued_at)
                continue
            if kind == "en":
                await self.process_en(clip_id)
                continue
            row = self.store.clip(clip_id)
            floor = self.cfg(row["project_id"] if row else None).process_min_score
            shadow = False
            if kind == "new" and row and not row["manual"] and (row["source"] or "detector") == "detector" and row["score"] < floor:
                msg = f"слабый сигнал детектора: {row['score']:.1f} ниже {floor:.1f}"
                if self.s.shadow_rate > 0 and random.random() < self.s.shadow_rate and not self.over_ai_budget(row["project_id"]):
                    shadow = True
                    self.store.update(clip_id, reasons={**(row["reasons"] or {}), "shadow": True})
                    self.store.add_trace(clip_id, "gate", "Детектор отсёк момент, но он взят в контрольную проверку", "shadow", score=row["score"], floor=floor,
                                         note="судья оценит его, чтобы понять, не теряем ли мы хорошие моменты; ролик собираться не будет")
                else:
                    self.store.update(clip_id, status="expired", error=msg)
                    self.store.add_trace(clip_id, "gate", "Слабый сигнал детектора", "reject", score=row["score"], floor=floor,
                                         note="чат и звук не дотянули до порога; судья этот момент не оценивал")
                    asyncio.create_task(self._review_only(clip_id, m))
                    continue
            self.rendering.add(clip_id)
            self.store.update(clip_id, status="rendering")
            try:
                if kind == "new":
                    await self.process(clip_id, m, queued_at)
                elif kind == "ext":
                    await self.process_external(clip_id, m, queued_at)
                else:
                    await self.process_edit(clip_id)
            except Exception as e:
                log.exception("клип #%d не собрался", clip_id)
                self.store.update(clip_id, status="error", error=str(e)[:500])
                self.monitor.alert(f"render:{clip_id}", f"Клип #{clip_id} не собрался: {str(e)[:200]}")
            finally:
                self.rendering.discard(clip_id)

    def spec(self, clip: dict) -> RenderSpec:
        e, prof = clip["edit"], self.profile(clip["login"])
        cfg = self.cfg(clip.get("project_id"))
        layout = e.get("layout") or prof.get("layout") or cfg.layout
        return RenderSpec(
            trim_start=e["trim_start"], trim_end=e["trim_end"], overlay=e.get("overlay", ""), context=e.get("context", ""),
            credit="" if e.get("no_credit") else f"twitch.tv/{clip['login']}", layout=layout, question=e.get("question", ""),
            facecam=e.get("facecam") or prof.get("facecam"),
            subtitles=e.get("subtitles", self.s.subtitles), lines=clip["subs"] or [],
            blur=e.get("blur") or [], mute=e.get("mute") or [], teaser=e.get("teaser") if cfg.cold_open else None,
        )

    async def process(self, clip_id: int, m: Moment, detected_at: float):
        ch = self.channels.get(m.login)
        if not ch:
            raise RuntimeError("стрим уже не пишется")
        primary = getattr(ch, "project_id", None)
        pid = (self.store.clip(clip_id) or {}).get("project_id") or primary
        cfg, ctx = self.cfg(pid), self.project_ctx(pid)
        pad = self.s.source_padding
        deadline = time.time() + 90
        while ch.recorder.latest_wall < m.end + 1 and time.time() < deadline:
            await asyncio.sleep(0.5)
        segments = [x for x in ch.recorder.range(m.start - pad, m.end + 1) if x.path.exists()]
        if not segments or segments[-1].wall_end < m.start:
            raise RuntimeError("момент уже вытеснен из буфера (очередь рендера отстала)")
        clip_dir = self.s.clips_dir / f"{m.login}_{int(m.start)}{'' if pid == primary else f'_p{pid}'}"
        t = {"detected": detected_at, "buffered": time.time()}
        src, src_wall, src_dur = await cut_source(segments, clip_dir)
        await self._process_cut(clip_id, m, ch, pid, cfg, ctx, clip_dir, t, src, src_wall, src_dur, len(segments))

    async def _process_cut(self, clip_id: int, m: Moment, ch, pid, cfg, ctx: dict, clip_dir: Path, t: dict, src: Path, src_wall: float, src_dur: float, n_segments: int):
        """Everything after the fragment is cut: shared by moments from live recordings and by ready-made viewer clips."""
        trim = (max(m.start - src_wall, 0.0), min(m.end - src_wall, src_dur))
        row = self.store.clip(clip_id)
        spans = await black_spans(src)
        notes: dict = {}
        shadow = bool((row["reasons"] or {}).get("shadow"))
        tr = lambda stage, title, verdict=None, **d: self.store.add_trace(clip_id, stage, title, verdict, **d)
        tr("cut", "Фрагмент вырезан из записи", None, segments=n_segments, seconds=round(src_dur, 1), window=[round(trim[0], 1), round(trim[1], 1)],
           black_seconds=round(black_total(spans, *trim), 1))
        if black_total(spans, *trim) > 0.2:
            win = clean_window(spans, trim[0], trim[1], self.s.min_clean_seconds)
            if win:
                notes["black_trimmed"] = f"в записи чёрный экран ({black_total(spans, *trim):.0f} с), клип сдвинут в чистую часть"
                tr("black", "В записи чёрный экран, окно сдвинуто в чистую часть", "adjust", was=[round(trim[0], 1), round(trim[1], 1)], now=[round(win[0], 1), round(win[1], 1)])
                trim = win
            elif not row["manual"]:
                self.store.update(clip_id, status="expired", error=f"в записи чёрный экран ({black_total(spans, *trim):.0f} с: реклама или сбой стрима), чистого куска короче {self.s.min_clean_seconds:.0f} с")
                tr("black", "Чёрный экран без чистого куска", "reject", black_seconds=round(black_total(spans, *trim), 1), need_clean_s=self.s.min_clean_seconds)
                await self._review_preview(clip_id, src, trim, clip_dir)
                return
            else:
                notes["black_kept"] = "в записи есть чёрный экран, но клип ручной: оставлен как есть"
        await self.ensure_facecam(m.login, src, (trim[0] + trim[1]) / 2, trim)
        st0 = st = ch.stream
        hint = f"{st0.title}. " + ", ".join(ctx["glossary"].split(", ")[:40]) if ctx["glossary"] else (st0.title or "")
        allowed = {w.lower() for w in re.findall(r"[A-Za-z0-9.+-]+", ctx["glossary"] + " " + (st0.title or "") + " gta ps5 fps dlss pc vi")}

        async def speech(w0: float, w1: float):
            ls = await self.transcriber.lines(src, w0, w1, prompt=hint, allowed=allowed) if self.s.subtitles else []
            return await correct_lines(self.http, self.s, ls, st0.title, ctx["topic"], ctx["glossary"])

        no_judge = self.over_ai_budget(pid)
        if no_judge:
            log.warning("[%s] дневной лимит ИИ проекта исчерпан: клип #%d без оценки судьи", m.login, clip_id)
        titles = [r["title"] for r in self.store.rows("SELECT title FROM viewer_clips WHERE clip_id = ?", clip_id)]
        # Speech recognition is the heaviest step and most moments are rejected anyway: a video model watches first (it hears the sound too),
        # and the precise recognition for subtitles runs only for the moments the judge lets through.
        vid = None
        video_first = bool(self.s.video_judge and not no_judge and self.s.openrouter_api_key and not row["manual"])
        if video_first:
            light = await self._light_copy(clip_id, src, trim, clip_dir)
            vid = await safe_describe(self.http, self.s, light, ctx, st.display_name, st.title, "") if light else None
            if vid:
                tr("video", "Видео-разбор: журнал событий", None, broadcast=vid.get("broadcast"), model=vid["model"], cost=vid["cost"], events=vid["events"], state=vid["state"], caster=vid["caster"],
                   gameplay_share=vid["gameplay_share"])
            else:
                tr("video", "Видео-разбор не получился, обычный порядок: сначала речь", "skip")
                video_first = False
        sub_cost = 0.0
        if video_first:
            t["video"] = time.time()
            lines = [{"start": round(trim[0] + x["t"], 2), "end": round(trim[0] + x["t"] + 2.0, 2), "text": x["text"], "words": []} for x in vid["speech"]]
            transcript = " ".join(x["text"] for x in vid["speech"])
            tr("speech", "Речь по видео-разбору (точное распознавание только у прошедших судью)", None, words=len(transcript.split()), excerpt=transcript[:260])
        else:
            lines, sub_cost = await speech(*trim)
            transcript = " ".join(ln["text"] for ln in lines)
            t["transcribed"] = time.time()
            tr("speech", "Речь распознана", None, words=len(transcript.split()), model=self.s.whisper_model, excerpt=transcript[:260], correction_cost=sub_cost or 0)
        if (self.s.subtitles and not row["manual"] and (row["source"] or "detector") != "crowd"
                and len(transcript.split()) < cfg.min_speech_words):
            self.store.update(clip_id, status="expired", error=f"почти без речи ({len(transcript.split())} слов): не интересно без комментариев")
            tr("speech", "Почти без речи", "reject", words=len(transcript.split()), need_words=cfg.min_speech_words)
            await self._review_preview(clip_id, src, trim, clip_dir)
            return
        meta_task = None
        if video_first:
            meta = {k: clean(v) for k, v in fallback(st.display_name, transcript, ctx["topic"]).items()}
        else:
            meta_task = asyncio.create_task(make_meta(self.http, self.s, m.login, st.display_name, st.title, transcript, m.chat, ctx))
        no_credit = (not cfg.video_credit) or bool(cfg.credit_ab and clip_id % 2 == 0)
        short = bool(cfg.short_ab and clip_id % 2 == 1)
        ctx = {**ctx, "short": short}
        edit = {"trim_start": round(trim[0], 2), "trim_end": round(trim[1], 2), "overlay": "", **({"ab": "short" if short else "long"} if cfg.short_ab else {}), **({"no_credit": True} if no_credit else {}), **({"credit_arm": "без подписи в видео" if no_credit else "с подписью в видео"} if cfg.credit_ab else {}), **({"broadcast": vid["broadcast"]} if vid and vid.get("broadcast") else {}),
                "subtitles": self.s.subtitles, "subs_range": [trim[0], trim[1]], "src_wall": src_wall}
        hype = [[round(sec - src_wall, 1), score] for sec, score, *_ in ch.detector.history
                if src_wall <= sec <= src_wall + src_dur]
        hot = [(sc, sec) for sec, sc in hype if trim[0] + 8 <= sec <= trim[1] - 3]
        if cfg.cold_open and hot:
            top = max(hot)[1]
            edit["teaser"] = [round(top - 1.0, 2), round(top + 2.0, 2)]
        safety = heuristic_safety(transcript, m.chat, titles)
        judge_t0 = trim[0]
        judge_task = None if no_judge else asyncio.create_task(
            safe_judge(self.http, self.s, src, trim[0], trim[1], st.display_name, st.title, lines, m.chat, titles, ctx=ctx, video=vid))
        if meta_task:
            meta = await meta_task
        edit["overlay"] = meta["overlay"]
        verdict = await judge_task if judge_task else None
        t["judged"] = time.time()
        if verdict:
            tr("judge", "Судья оценил фрагмент", None, **{k: verdict.get(k) for k in ("model", "cost", "virality", "hook", "payoff", "standalone", "themes", "pros", "cons", "why", "hook_at", "trim", "overlay")}, clip_title=verdict.get("title"),
               safety={c: i.get("level") for c, i in (verdict.get("safety") or {}).items() if (i or {}).get("level")})
        else:
            tr("judge", "Судья не вызывался" if no_judge else "Судья не ответил", "skip", reason="дневной лимит ИИ проекта" if no_judge else "ошибка запроса к ИИ")
        if verdict:
            safety = merge_safety(safety, verdict)
            meta = {**meta, **{k: verdict[k] for k in ("overlay", "title", "description") if verdict.get(k)}}
            edit["overlay"] = meta["overlay"]
            if verdict.get("alt_titles"):
                meta["alt_titles"] = verdict["alt_titles"]
            if verdict.get("alt_descriptions"):
                meta["alt_descriptions"] = verdict["alt_descriptions"]
            if cfg.question_ab:
                with_q = bool(clip_id % 2 == 1 and verdict.get("question"))
                edit["question_arm"] = "с вопросом зрителям" if with_q else "без вопроса"
                if with_q:
                    edit["question"] = verdict["question"]
            if ctx.get("want_context") and verdict.get("context"):
                edit["context"] = verdict["context"]
            if verdict.get("trim"):
                trim = (trim[0] + verdict["trim"]["start"], min(trim[0] + verdict["trim"]["end"] + 1.0, src_dur))   # a second of air after the payoff: people kept marking clips as cut too early
                edit.update(trim_start=round(trim[0], 2), trim_end=round(trim[1], 2), overlay=meta["overlay"])
            tz = teaser_at(judge_t0, verdict.get("hook_at"), trim) if cfg.cold_open else None
            if tz:
                edit["teaser"] = tz
            banners = self.real_banners(m.login, verdict.get("banners") or [])
            if banners:
                edit["blur"] = banners
        try:
            lead = await leading_silence(src, trim[0])
        except Exception:
            lead = 0.0
        if lead >= 0.6 and trim[1] - (trim[0] + lead - 0.3) >= 14:
            tr("trim", "Тишина в начале убрана", "adjust", seconds=round(lead, 1))
            trim = (trim[0] + lead - 0.3, trim[1])
            edit.update(trim_start=round(trim[0], 2), trim_end=round(trim[1], 2))
        edit["mute"] = profanity_mutes(lines)
        if sub_cost:
            meta["cost_sub"] = sub_cost
        if vid and vid.get("cost"):
            meta["cost_video"] = vid["cost"]
        self.store.update(clip_id, edit=edit, subs=lines, src_path=str(src), src_duration=round(src_dur, 2), safety=safety,
                          judge=verdict)
        skip = None if row["manual"] else self.skip_reason(verdict, cfg, row["score"])
        if not skip and not verdict and not row["manual"] and (self.s.openai_api_key or self.s.openrouter_api_key):
            skip = "нет оценки судьи (ИИ недоступен или исчерпан лимит): клип не пропускаем без неё"   # unjudged clips of the outage were mostly rated weak by people
        tr("decision", "Решение по оценке судьи", "reject" if skip else "pass", rule=skip or ("ручной клип: пороги не применяются" if row["manual"] else "пороги пройдены"),
           virality=(verdict or {}).get("virality"), need_virality=cfg.auto_skip_virality, hook=(verdict or {}).get("hook"), need_hook=cfg.min_hook)
        if shadow:
            v, h = (verdict or {}).get("virality"), (verdict or {}).get("hook")
            self.store.update(clip_id, status="expired", title=meta["title"], meta=meta, transcript=transcript, updated_at=time.time(),
                              error=f"контрольная проверка: детектор отсёк момент, а судья оценил виральность {v} и хук {h}: " + ("прошёл бы пороги" if verdict and not skip else ("не прошёл бы (" + skip + ")" if skip else "судья не ответил")),
                              reasons={**(self.store.clip(clip_id)["reasons"] or {}), "shadow_would_pass": bool(verdict and not skip)})
            tr("outcome", "Контрольная проверка завершена", "shadow", would_pass=bool(verdict and not skip))
            await self._review_preview(clip_id, src, trim, clip_dir)
            return
        if skip:
            self.store.update(clip_id, status="expired", error=skip, title=meta["title"], meta=meta, transcript=transcript, updated_at=time.time())
            tr("outcome", "Клип отсеян", "reject", reason=skip)
            await self._review_preview(clip_id, src, trim, clip_dir)
            return
        if video_first:
            w0, w1 = trim[0], trim[1]
            if edit.get("teaser"):
                w0, w1 = min(w0, edit["teaser"][0]), max(w1, edit["teaser"][1])
            lines, sub_cost = await speech(max(w0, 0.0), min(w1 + 3.0, src_dur))
            transcript = " ".join(ln["text"] for ln in lines)
            t["transcribed"] = time.time()
            tr("speech", "Речь распознана для субтитров", None, words=len(transcript.split()), model=self.s.whisper_model, excerpt=transcript[:260], correction_cost=sub_cost or 0)
            edit["subs_range"] = [round(max(w0, 0.0), 2), round(w1, 2)]
            edit["mute"] = profanity_mutes(lines)
            if sub_cost:
                meta["cost_sub"] = sub_cost
            safety = merge_safety(heuristic_safety(transcript, m.chat, titles), verdict) if verdict else heuristic_safety(transcript, m.chat, titles)
            self.store.update(clip_id, edit=edit, subs=lines, safety=safety, transcript=transcript)
        t0n, t1n = snap_to_speech(lines, trim, src_dur)
        if (round(t0n, 2), round(t1n, 2)) != (round(trim[0], 2), round(trim[1], 2)):
            tr("trim", "Границы подогнаны под фразы: не режем слово пополам", "adjust", was=[round(trim[0], 1), round(trim[1], 1)], now=[round(t0n, 1), round(t1n, 1)])
            trim = (t0n, t1n)
            edit.update(trim_start=round(t0n, 2), trim_end=round(t1n, 2))
            self.store.update(clip_id, edit=edit)
        t_render = time.time()
        async with self.render_sem:
            video = await render_clip(self.cfg((self.store.clip(clip_id) or {}).get("project_id")), clip_dir, self.spec(self.store.clip(clip_id)))
        t["rendered"] = time.time()
        tr("render", "Видео собрано", None, seconds=round(time.time() - t_render, 1), layout=edit.get("layout") or self.profile(m.login).get("layout") or cfg.layout,
           cold_open=bool(edit.get("teaser")), muted_words=len(edit["mute"]), subtitle_lines=len(lines), blurred_banners=len(edit.get("blur") or []))
        final_black = black_total(await black_spans(video))
        if final_black > self.s.max_black_seconds:
            if not row["manual"]:
                self.store.update(clip_id, status="expired", error=f"в готовом ролике остались чёрные кадры ({final_black:.1f} с)", reasons={**(self.store.clip(clip_id)["reasons"] or {}), **notes})
                tr("check", "В готовом ролике остались чёрные кадры", "reject", black_seconds=round(final_black, 1), limit_s=self.s.max_black_seconds)
                return
            notes["black_final"] = f"в ролике есть чёрные кадры ({final_black:.1f} с)"
        t["checked"] = time.time()
        crit_args = (video, edit["trim_end"] - edit["trim_start"], edit.get("overlay", ""), lines)
        if self.s.critic_min_score > 0:
            crit = await critique(self.http, self.s, *crit_args)
            if crit:
                notes["critic"] = {k: crit[k] for k in ("score", "issues", "overlay_ok", "overlay_fix")}
                if crit["cost"]:
                    meta["cost_critic"] = crit["cost"]
                if crit["score"] < self.s.critic_min_score and not row["manual"]:
                    self.store.update(clip_id, status="expired", meta=meta, title=meta["title"], error=f"критик ролика: {crit['score']:.0f} из 5. " + "; ".join(crit["issues"])[:300],
                                      reasons={**(self.store.clip(clip_id)["reasons"] or {}), **notes})
                    return
        else:
            asyncio.create_task(self._critic_later(clip_id, *crit_args))
        t["critiqued"] = time.time()
        if edit.get("blur"):
            safety["blur_check"] = await safe_verify_clean(self.http, self.s, video)
            self.store.update(clip_id, safety=safety)
            t["verified"] = time.time()
        (clip_dir / "meta.json").write_text(
            json.dumps({**meta, "moment": asdict(m), "transcript": transcript}, ensure_ascii=False, indent=2))
        timings = {k: round(v - m.end, 1) for k, v in t.items()}
        timings["ready"] = round(time.time() - m.end, 1)
        reasons = {**(self.store.clip(clip_id)["reasons"] or {}), "hype": hype, **notes,
                   **({"no_judge": "дневной лимит ИИ проекта исчерпан: клип без оценки судьи, публикуйте вручную"} if no_judge else {})}
        status, note = "ready", None
        virality = (verdict or {}).get("virality")
        if virality is not None and virality < cfg.auto_skip_virality and not self.store.clip(clip_id)["manual"]:
            status, note = "expired", f"слабый клип: оценка судьи {virality:.0f} ниже порога {cfg.auto_skip_virality:.0f}"
        self.store.update(clip_id, status=status, title=meta["title"], meta=meta, transcript=transcript,
                          path=str(video), timings=timings, reasons=reasons, updated_at=time.time(), error=note)
        tr("outcome", "Клип готов к решению" if status == "ready" else "Клип отсеян", "pass" if status == "ready" else "reject", ready_after_s=timings["ready"], reason=note)
        log.info("клип #%d %s готов через %.0f с после момента", clip_id, m.login, timings["ready"])
        asyncio.create_task(self._source_preview(clip_dir))

    async def process_external(self, clip_id: int, info: dict, detected_at: float):
        """A ready-made viewer clip: download it, then the same path as any moment (video look, judge, speech, montage)."""
        from types import SimpleNamespace

        from .render import run_ffmpeg
        row = self.store.clip(clip_id)
        pid = row["project_id"] or self.default_project_id
        cfg, ctx = self.cfg(pid), self.project_ctx(pid)
        clip_dir = self.s.clips_dir / f"tc_{info['slug'][:40]}"
        clip_dir.mkdir(parents=True, exist_ok=True)
        await topclips.download(self.http, info["slug"], clip_dir / "orig.mp4")
        await run_ffmpeg(["-i", "orig.mp4", "-c", "copy", "-f", "mpegts", "src.ts"], clip_dir)
        dur = float(info.get("duration") or 30)
        now = time.time()
        m = Moment(info["login"], now - dur, now - 1, row["score"], now - dur, now, [], {"source": "twitch_clip", "views": info["views"], "clip_title": info["title"]})
        stream = LiveStream(info["login"], info.get("display") or info["login"], info["slug"], 0, info.get("game"), info["title"], info.get("avatar"))
        ch = SimpleNamespace(stream=stream, project_id=pid, project_ids=[pid], recorder=None, started=now,
                             detector=SimpleNamespace(history=[], last_score=row["score"]))
        t = {"detected": detected_at, "buffered": time.time()}
        await self._process_cut(clip_id, m, ch, pid, cfg, ctx, clip_dir, t, clip_dir / "src.ts", m.start, dur, 0)

    async def _scan_light(self, ch, start: float, end: float, work: Path) -> Path | None:
        """The last seconds of a stream as a light 360p file for the video model."""
        from .render import run_ffmpeg
        segments = [x for x in ch.recorder.range(start - 2, end + 1) if x.path.exists()]
        if not segments:
            return None
        src, wall, dur = await cut_source(segments, work)
        await run_ffmpeg(["-ss", f"{max(start - wall, 0):.2f}", "-t", f"{end - start:.2f}", "-i", src.name, "-vf", "scale=-2:360,fps=12", "-c:v", "libx264", "-preset", "ultrafast", "-crf", "35",
                          "-c:a", "aac", "-b:a", "40k", "-ac", "1", "-movflags", "+faststart", "look.mp4"], work)
        return work / "look.mp4"

    async def scan_channel(self, login: str):
        ch = self.channels.get(login)
        if not ch or not ch.recorder.segments or ch.recorder.latest_wall - ch.recorder.segments[0].wall_start < 50:
            return
        window = float(max(self.s.scan_interval_s, 30))
        end = ch.recorder.latest_wall - 1
        start = end - window - 10
        pid = ch.project_id
        if self.over_ai_budget(pid) or (self.scan_usd[1] == time.strftime("%Y-%m-%d", time.gmtime()) and self.scan_usd[0] >= self.s.scan_budget_day):
            return
        work = self.s.data_dir / "scan" / login
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(parents=True, exist_ok=True)
        try:
            video = await self._scan_light(ch, start, end, work)
            r = await video_scan(self.http, self.s, video, self.project_ctx(pid), ch.stream.display_name, ch.stream.title) if video else None
        finally:
            shutil.rmtree(work, ignore_errors=True)
        if not r:
            return
        day = time.strftime("%Y-%m-%d", time.gmtime())
        self.scan_usd = (((self.scan_usd[0] if self.scan_usd[1] == day else 0.0) + float(r["cost"] or 0)), day)
        if r["highlight"] < self.s.scan_min_score:
            return
        if self.store.row("SELECT 1 AS x FROM clips WHERE login = ? AND moment_end > ? AND moment_start < ? AND created_at > ?", login, start - 15, end + 15, time.time() - 600):
            return   # the detector or an earlier look already took this moment
        m = Moment(login, start + r["at"], start + r["at"], round(r["highlight"] / 5, 1), start, end, [], {"scan": r["highlight"], "what": r["what"], "cost": r["cost"]})
        log.info("[%s] видео-сканирование нашло момент (%.0f): %s", login, r["highlight"], r["what"][:80])
        self.submit(m, source="scan")

    async def scan_loop(self):
        """Pilot: for the chosen streams a video model looks at the latest seconds every N seconds, whatever the chat does."""
        while True:
            await asyncio.sleep(5)
            try:
                for login in [x.lower() for x in self.s.scan_logins]:
                    if time.time() - self.scan_last.get(login, 0) >= self.s.scan_interval_s and login in self.channels and not self.scan_sem.locked():
                        self.scan_last[login] = time.time()
                        asyncio.create_task(self._scan_guarded(login))
            except Exception:
                log.exception("сканирование: сбой")

    async def _scan_guarded(self, login: str):
        async with self.scan_sem:
            try:
                await self.scan_channel(login)
            except Exception:
                log.warning("[%s] сканирование не удалось", login, exc_info=True)

    async def topclips_loop(self):
        """Every half hour: the best viewer clips of each project's category that we have not seen yet become candidates."""
        await asyncio.sleep(120)
        while True:
            try:
                if self.s.topclips:
                    for project in self.store.projects():
                        if project["game_name"]:
                            await self.ingest_topclips(project)
            except Exception:
                log.exception("клипы зрителей: сбой")
            await asyncio.sleep(max(self.s.topclips_interval_min, 5) * 60)

    async def ingest_topclips(self, project: dict) -> int:
        cfg = self.cfg(project["id"])
        nodes = await topclips.fetch(self.http, project["game_name"], project["language"] or "RU")
        blocked = set(self.s.blacklist)
        new = 0
        for n in nodes:
            if new >= self.s.topclips_per_run:
                break
            login, slug = n["broadcaster"]["login"].lower(), n["slug"]
            if n["viewCount"] < self.s.topclips_min_views or login in blocked or self.store.row("SELECT 1 AS x FROM viewer_clips WHERE slug = ? AND clip_id IS NOT NULL", slug):
                continue
            end = _iso_ts(n["createdAt"])
            start = end - float(n["durationSeconds"])
            ours = self.store.row("SELECT id FROM clips WHERE login = ? AND COALESCE(source, '') != 'twitch_clip' AND moment_start < ? AND moment_end > ? ORDER BY id DESC LIMIT 1", login, end + 5, start - 20)
            self.store.execute("INSERT OR IGNORE INTO viewer_clips (slug, login, title, created, duration, views, curator, seen_at, views_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               slug, login, n["title"], end, n["durationSeconds"], n["viewCount"], None, time.time(), time.time())
            if ours:
                self.store.execute("UPDATE viewer_clips SET clip_id = ? WHERE slug = ?", ours["id"], slug)
                continue
            score = round(min(n["viewCount"] / 40, 30), 1)
            clip_id = self.store.add(login, start, end, score)
            self.store.update(clip_id, source="twitch_clip", project_id=project["id"], stream_title=n["title"],
                              reasons={"twitch_clip": slug, "views": n["viewCount"], "title": n["title"]})
            self.store.execute("UPDATE viewer_clips SET clip_id = ? WHERE slug = ?", clip_id, slug)
            self.store.add_trace(clip_id, "detect", "Готовый клип зрителей Twitch", None, source="twitch_clip", views=n["viewCount"], duration=n["durationSeconds"], clip_title=n["title"], project=project["id"])
            info = {"slug": slug, "login": login, "title": n["title"], "views": n["viewCount"], "duration": n["durationSeconds"], "display": n["broadcaster"].get("displayName"),
                    "avatar": n["broadcaster"].get("profileImageURL"), "game": (n.get("game") or {}).get("name")}
            self.enqueue(("ext", clip_id, info, time.time()), 1 - score / 100)   # after every live moment: fresh content goes first
            new += 1
        if new:
            log.info("клипы зрителей «%s»: новых кандидатов %d", project["name"], new)
        return new

    async def _light_copy(self, clip_id: int, src: Path, trim: tuple, clip_dir: Path) -> Path | None:
        """A light 360p copy of the candidate window: what the video model looks at, and what a human can watch later if the moment is rejected."""
        out = clip_dir / "review.mp4"
        if not out.exists():
            try:
                from .render import run_ffmpeg
                async with self.review_sem:
                    await run_ffmpeg(["-ss", f"{max(trim[0], 0):.2f}", "-t", f"{max(trim[1] - trim[0], 1):.2f}", "-i", src.name, "-vf", "scale=-2:360,fps=24", "-c:v", "libx264",
                                      "-preset", "veryfast", "-crf", "34", "-c:a", "aac", "-b:a", "48k", "-ac", "1", "-movflags", "+faststart", "review.mp4"], clip_dir)
            except Exception:
                log.warning("лёгкая копия момента #%d не сделана", clip_id, exc_info=True)
                return None
        if self.s.review_previews:
            self.store.update(clip_id, review_path=str(out))
        return out

    async def _review_preview(self, clip_id: int, src: Path, trim: tuple, clip_dir: Path):
        """Keep the light copy of a rejected moment so that the scoring can be checked by eye."""
        if self.s.review_previews:
            await self._light_copy(clip_id, src, trim, clip_dir)

    async def _review_only(self, clip_id: int, m: Moment):
        """A moment the detector rejected never gets cut; cut it now (the buffer still holds it) just for the review preview."""
        ch = self.channels.get(m.login)
        if not ch or not self.s.review_previews:
            return
        clip_dir = self.s.clips_dir / f"{m.login}_{int(m.start)}_r{clip_id}"
        try:
            segments = [x for x in ch.recorder.range(m.start - 2, m.end + 1) if x.path.exists()]
            if not segments:
                return
            src, src_wall, src_dur = await cut_source(segments, clip_dir)
            await self._review_preview(clip_id, src, (max(m.start - src_wall, 0.0), min(m.end - src_wall, src_dur)), clip_dir)
            src.unlink(missing_ok=True)
        except Exception:
            log.warning("превью момента #%d не сделано", clip_id, exc_info=True)

    async def _source_preview(self, clip_dir: Path):
        try:
            from .render import run_ffmpeg
            await run_ffmpeg(["-i", "src.ts", "-vf", "scale=-2:360", "-c:v", "libx264", "-preset", "ultrafast",
                              "-crf", "30", "-c:a", "aac", "-b:a", "64k", "-movflags", "+faststart", "source.mp4"],
                             clip_dir)
        except Exception:
            log.warning("не удалось сделать превью исходника %s", clip_dir.name)

    def skip_reason(self, verdict: dict | None, cfg: Settings | None = None, detector_score: float | None = None) -> str | None:
        """Weak or unsafe clips are dropped before the expensive render. A strong detector signal (chat and sound) outweighs the judge's score:
        the human labels agreed with the detector far more often than with the judge."""
        cfg = cfg or self.s
        if not verdict:
            return None
        v, hook = verdict.get("virality"), verdict.get("hook")
        trusted = bool(cfg.trust_detector_score and detector_score is not None and detector_score >= cfg.trust_detector_score)
        if v is not None and v < cfg.auto_skip_virality and not trusted:
            return f"слабый клип: оценка судьи {v:.0f} ниже порога {cfg.auto_skip_virality:.0f}"
        if hook is not None and hook < cfg.min_hook and not trusted:
            return f"слабый хук: {hook:.0f} из 10, начало не цепляет"
        for cat, item in (verdict.get("safety") or {}).items():
            if cat in ("sexual", "minors", "hate", "violence_real") and (item or {}).get("level", 0) >= 3:
                return f"небезопасно для площадок: {cat}"
        return None

    def real_banners(self, login: str, boxes: list) -> list:
        """A region that the judge flags in half of a streamer's clips is their permanent overlay (chat, alerts), not an ad."""
        if not boxes:
            return []
        key = lambda b: tuple(round(float(v) / 0.05) for v in b)
        past = [(r["judge"] or {}).get("banners") or [] for r in self.store.rows(
            "SELECT judge FROM clips WHERE login = ? AND judge IS NOT NULL ORDER BY id DESC LIMIT 40", login)]
        if len(past) < 10:
            return boxes
        counts: dict = {}
        for banners in past:
            for k in {key(b) for b in banners}:
                counts[k] = counts.get(k, 0) + 1
        return [b for b in boxes if counts.get(key(b), 0) / len(past) < 0.5]

    async def process_edit(self, clip_id: int):
        c = self.store.clip(clip_id)
        if not c["src_path"] or not Path(c["src_path"]).exists():
            raise RuntimeError("исходник уже удалён, менять можно только текст")
        e = c["edit"]
        lo, hi = e.get("subs_range") or [0, 0]
        if e.get("subtitles") and (e["trim_start"] < lo - 0.5 or e["trim_end"] > hi + 0.5):
            lines = await self.transcriber.lines(Path(c["src_path"]), e["trim_start"], e["trim_end"])
            e["subs_range"] = [e["trim_start"], e["trim_end"]]
            self.store.update(clip_id, subs=lines, edit=e)
            c = self.store.clip(clip_id)
        async with self.render_sem:
            await render_clip(self.cfg(c.get("project_id")), Path(c["src_path"]).parent, self.spec(c))
        status = "published" if self.store.row(
            "SELECT 1 FROM publications WHERE clip_id = ? AND status = 'done'", clip_id) else "ready"
        self.store.update(clip_id, status=status, version=(c["version"] or 1) + 1, updated_at=time.time(), error=None)
        log.info("клип #%d перерендерен", clip_id)

    # ---- housekeeping ----------------------------------------------------------
    async def retention_loop(self):
        while True:
            try:
                await asyncio.to_thread(self.cleanup)
            except Exception:
                log.exception("cleanup failed")
            await asyncio.sleep(600)

    def expire_review(self) -> int:
        """Clips nobody decided on within review_ttl_min go to 'expired' so the queue stays reviewable."""
        old = self.store.rows("SELECT id FROM clips WHERE status = 'ready' AND created_at < ? AND NOT EXISTS "
                              "(SELECT 1 FROM publications p WHERE p.clip_id = clips.id)", time.time() - self.s.review_ttl_min * 60)
        for c in old:
            self.store.update(c["id"], status="expired", error=f"клип был хорошим, но его не рассмотрели за {self.s.review_ttl_min:.0f} мин: срок ожидания решения истёк")
            self.store.add_trace(c["id"], "outcome", "Срок ожидания решения истёк", "reject", ttl_min=self.s.review_ttl_min)
        return len(old)

    def cleanup(self):
        now = time.time()
        removed = 0
        expired = self.expire_review()
        if expired:
            log.info("очередь: %d клипов просрочено (старше %.0f мин без решения)", expired, self.s.review_ttl_min)
        for c in self.store.rows("SELECT id, status, path, src_path, created_at FROM clips WHERE path IS NOT NULL "
                                 "OR src_path IS NOT NULL"):
            age = now - c["created_at"]
            keep = self.s.retention_published_hours if c["status"] == "published" else self.s.retention_hours
            if keep < 48 and self.store.row("SELECT 1 AS x FROM publications WHERE clip_id = ? AND status IN ('queued', 'error', 'publishing')", c["id"]):
                keep = 48   # a post that did not go out can still be retried: its file must not vanish while it waits
            if c["path"] and age > keep * 3600:
                shutil.rmtree(Path(c["path"]).parent, ignore_errors=True)
                self.store.update(c["id"], path=None, src_path=None)
                removed += 1
            elif c["src_path"] and age > self.s.retention_source_hours * 3600:
                Path(c["src_path"]).unlink(missing_ok=True)
                (Path(c["src_path"]).parent / "source.mp4").unlink(missing_ok=True)
                self.store.update(c["id"], src_path=None)
        review_cut = now - self.s.retention_review_hours * 3600
        for c in self.store.rows("SELECT id, review_path FROM clips WHERE review_path IS NOT NULL AND created_at < ?", review_cut):
            Path(c["review_path"]).unlink(missing_ok=True)
            self.store.update(c["id"], review_path=None)
        referenced = {Path(r["path"]).parent.name for r in self.store.rows("SELECT path FROM clips WHERE path IS NOT NULL")}
        referenced |= {Path(r["review_path"]).parent.name for r in self.store.rows("SELECT review_path FROM clips WHERE review_path IS NOT NULL")}
        if self.s.clips_dir.exists():
            for d in self.s.clips_dir.iterdir():
                if d.name not in referenced and now - d.stat().st_mtime > max(self.s.retention_hours, 1) * 3600:
                    shutil.rmtree(d, ignore_errors=True)
                    removed += 1
        if removed:
            log.info("очистка: удалено %d старых клипов", removed)
        freed = 0
        if self.s.buffer_dir.exists():   # a stream that is no longer recorded leaves its rolling buffer behind: that once filled the whole disk
            for d in self.s.buffer_dir.iterdir():
                if d.is_dir() and d.name not in self.channels:
                    files = [f for f in d.rglob("*") if f.is_file()]
                    if now - max((f.stat().st_mtime for f in files), default=0) > 1800:
                        freed += sum(f.stat().st_size for f in files)
                        shutil.rmtree(d, ignore_errors=True)
        if freed:
            log.info("очистка: убран буфер записи неактивных стримов, %.1f ГБ", freed / 1e9)
        self.store.execute("DELETE FROM features WHERE sec < ?", now - self.s.feature_days * 86400)
        self.monitor.sample_disk()

    async def run(self):
        import uvicorn

        from .admin import create_api

        self.s.data_dir.mkdir(parents=True, exist_ok=True)
        server = uvicorn.Server(uvicorn.Config(create_api(self), host=self.s.admin_host, port=self.s.admin_port,
                                               log_level="warning", lifespan="off"))
        log.info("админка: http://%s:%d", self.s.admin_host, self.s.admin_port)
        workers = [self.render_worker() for _ in range(self.s.render_concurrency)]
        await asyncio.gather(server.serve(), self.discovery_loop(), self.detect_loop(), self.publisher.loop(),
                             self.publisher.views_loop(), self.stats.loop(), self.topclips_loop(), self.scan_loop(), self.monitor.loop(), self.brain.crowd_loop(), self.brain.train_loop(), self.retention_loop(), self.backup_loop(), *workers)

    async def test(self, login: str, record_seconds: int, clip_seconds: int):
        """Record one channel for N seconds, then cut the last clip_seconds into a finished clip."""
        st = next(iter(await live_users(self.http, [login])), None)
        if not st:
            raise SystemExit(f"{login} is offline")
        ch = self.channels[login] = Channel(st, self)
        await asyncio.sleep(record_seconds)
        clip_id = self.manual_clip(login, clip_seconds)
        _, _, (_, _, m, t) = self.queue.get_nowait()
        await self.process(clip_id, m, t)
        await ch.stop()
        print(json.dumps(self.store.clip(clip_id), ensure_ascii=False, indent=2))
